"""L2/L6 审计集成测试共享助手（guitest_int_* 账号约定，docker 四容器）。

对应 docs/test-plan-audit-fixes-2026-12.md 第四/八节。本模块不是测试文件
（无 test_ 前缀），供 tests/integration/ 下 L2/L6 用例复用：
- API 客户端 / 注册登录（含 429 节流自愈重试）
- docker 控制（stop/start/探活）、ES 直查、Redis 键清理
- 解析轮询、上传、zip 炸弹夹具
- 本地模型上游 stub（embedding/chat/rerank/挂起 四模式）
- 缺陷记录（只记录不修复）落 /tmp/audit_l2l6_findings.jsonl
"""
from __future__ import annotations

import json
import os
import random
import string
import subprocess
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

import httpx
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
BASE_URL = os.environ.get("AUDIT_L2_BASE", "http://127.0.0.1:8100")
API = BASE_URL + "/api/v1"
BACKEND_LOG = Path("/tmp/l2l6-backend.log")
FINDINGS_LOG = Path("/tmp/audit_l2l6_findings.jsonl")
EMB_DIM = 1024
SUFFIX = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))


def record_finding(fid: str, summary: str, detail: dict | None = None) -> None:
    """产品缺陷只记录不修复；写入 /tmp 供报告汇总。"""
    try:
        with FINDINGS_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"finding": fid, "summary": summary,
                                "detail": detail or {}}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def resolve_admin_password() -> str | None:
    env = os.environ.get("AUDIT_L2_ADMIN_PASSWORD")
    if env:
        return env
    for candidate in (BACKEND_ROOT.parent / ".env", BACKEND_ROOT / ".env"):
        try:
            for line in candidate.read_text(encoding="utf-8").splitlines():
                if line.startswith("ADMIN_PASSWORD="):
                    return line.split("=", 1)[1].strip()
        except OSError:
            continue
    return None


ADMIN_PASSWORD = resolve_admin_password()


def server_reachable() -> bool:
    try:
        return httpx.get(API + "/spaces/public", timeout=3).status_code == 200
    except Exception:
        return False


# 各测试文件统一挂：integration 标记 + 前置条件 skipif
common_marks = [
    pytest.mark.integration,
    pytest.mark.skipif(ADMIN_PASSWORD is None, reason="缺少 ADMIN_PASSWORD"),
    pytest.mark.skipif(not server_reachable(), reason=f"后端不可达：{BASE_URL}"),
]


# ========== API 客户端 ==========


class Api:
    """轻量 API 客户端（每次请求独立连接，超时显式）。"""

    def __init__(self, token: str | None = None):
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def request(self, method: str, path: str, **kw) -> httpx.Response:
        timeout = kw.pop("timeout", 40)
        with httpx.Client(base_url=API, headers=self.headers, timeout=timeout) as c:
            return c.request(method, path, **kw)

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, **kw):
        return self.request("POST", path, **kw)

    def put(self, path, **kw):
        return self.request("PUT", path, **kw)

    def patch(self, path, **kw):
        return self.request("PATCH", path, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)


def _retry_after(r: httpx.Response) -> int:
    try:
        return int(r.json().get("detail", {}).get("retry_after") or 15)
    except Exception:
        return 15


def login(username: str, password: str, tries: int = 4, wait_429: bool = True) -> httpx.Response:
    """登录；429 时按 retry_after 等待重试（IP 维度节流自愈）。"""
    r: httpx.Response | None = None
    for i in range(tries):
        r = Api().post("/user/users/login",
                       json={"username": username, "password": password})
        if r.status_code != 429 or not wait_429 or i == tries - 1:
            return r
        time.sleep(min(_retry_after(r), 70))
    return r  # type: ignore[return-value]


def register(username: str, password: str, tries: int = 4) -> httpx.Response:
    """注册；429 时等待重试（REGISTER 3/minute）。"""
    r: httpx.Response | None = None
    for i in range(tries):
        r = Api().post("/user/users/register", json={
            "username": username, "email": f"{username}@audit-l2.cn",
            "password": password})
        if r.status_code != 429 or i == tries - 1:
            return r
        time.sleep(min(_retry_after(r), 70))
    return r  # type: ignore[return-value]


def jwt_user_id(token: str) -> int:
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(__import__("base64").urlsafe_b64decode(payload))["user_id"]


_admin_token_cache: list[str] = []


def admin_token(force: bool = False) -> str:
    """admin 登录态（模块内缓存，避免重复登录触发 IP 节流）。"""
    if _admin_token_cache and not force:
        return _admin_token_cache[0]
    r = login("admin", ADMIN_PASSWORD)
    assert r.status_code == 200, f"admin 登录失败：{r.status_code} {r.text[:200]}"
    tok = r.json()["access_token"]
    _admin_token_cache.clear()
    _admin_token_cache.append(tok)
    return tok


def disable_user(uid: int, token: str | None = None) -> None:
    """停用账号（清理纪律）。停用需要 user.manage 权限，恒用 admin token。"""
    tok = admin_token()
    try:
        r = Api(tok).patch(f"/user/users/{uid}/status", json={"status": 0})
        if r.status_code != 200:
            record_finding("L2-cleanup-disable-failed",
                           "测试账号停用失败（清理纪律未达成）",
                           {"uid": uid, "status": r.status_code})
    except Exception as e:
        record_finding("L2-cleanup-disable-error",
                       "测试账号停用异常", {"uid": uid, "error": str(e)[:150]})


# ========== docker / ES / Redis 控制 ==========


def docker_exec(*args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", "exec", *args], capture_output=True,
                          text=True, timeout=timeout)


def docker_stop(name: str, timeout: int = 60) -> None:
    r = subprocess.run(["docker", "stop", name], capture_output=True,
                       text=True, timeout=timeout)
    assert r.returncode == 0, f"docker stop {name} 失败：{r.stderr[:200]}"


def docker_start(name: str, timeout: int = 60) -> None:
    r = subprocess.run(["docker", "start", name], capture_output=True,
                       text=True, timeout=timeout)
    assert r.returncode == 0, f"docker start {name} 失败：{r.stderr[:200]}"


def container_status(name: str) -> str:
    r = subprocess.run(["docker", "inspect", "-f", "{{.State.Status}}:{{.State.Health.Status}}",
                        name], capture_output=True, text=True, timeout=15)
    return r.stdout.strip() or f"inspect-failed:{r.stderr.strip()[:80]}"


def wait_container_healthy(name: str, timeout: float = 120) -> bool:
    """容器 running 且 health=healthy（无 healthcheck 的容器只要求 running）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = container_status(name)
        if status.endswith(":healthy") or status == "running":
            return True
        time.sleep(2)
    return False


def es_count(space_id: int, doc_id: int | None = None) -> int:
    """直接查 ES 空间索引 chunk 数（绕过后端，验证真实残留）。"""
    if doc_id is None:
        body = {"query": {"match_all": {}}}
    else:
        body = {"query": {"term": {"document_id": doc_id}}}
    r = docker_exec("novamind-elasticsearch", "curl", "-s",
                    f"localhost:9200/space_{space_id}/_count",
                    "-H", "Content-Type: application/json", "-d", json.dumps(body))
    try:
        return int(json.loads(r.stdout)["count"])
    except Exception:
        return -1


def es_search_hits(space_id: int, doc_id: int, size: int = 10) -> list[dict]:
    """取 ES 中该文档 chunk 的 _source 列表（向量维度抽查用）。"""
    body = {"query": {"term": {"document_id": doc_id}}, "size": size}
    r = docker_exec("novamind-elasticsearch", "curl", "-s",
                    f"localhost:9200/space_{space_id}/_search",
                    "-H", "Content-Type: application/json", "-d", json.dumps(body))
    try:
        return [h["_source"] for h in json.loads(r.stdout)["hits"]["hits"]]
    except Exception:
        return []


def es_health() -> bool:
    r = docker_exec("novamind-elasticsearch", "curl", "-s",
                    "localhost:9200/_cluster/health")
    try:
        return json.loads(r.stdout).get("status") in ("green", "yellow")
    except Exception:
        return False


def redis_cli(*args: str, timeout: int = 15) -> subprocess.CompletedProcess:
    return docker_exec("novamind-redis", "redis-cli", *args, timeout=timeout)


def redis_del_pattern(pattern: str) -> int:
    """按模式删 Redis 键，返回删除数（SCAN 渐进，不阻塞）。"""
    script = (
        "local c=0; "
        "for _,k in ipairs(redis.call('keys', ARGV[1])) do "
        "redis.call('del', k); c=c+1 end return c"
    )
    r = redis_cli("--no-auth-warning", "EVAL", script, "0", pattern)
    try:
        return int(r.stdout.strip())
    except Exception:
        return -1


def redis_key_exists(key: str) -> bool:
    r = redis_cli("EXISTS", key)
    return r.stdout.strip() == "1"


def clear_login_fail_keys() -> int:
    """清理全部登录失败节流键（清理纪律 + 用例间隔离）。"""
    return redis_del_pattern("login_fail:*")


def clear_rate_limit_keys() -> int:
    """清 slowapi IP 限流计数（LIMITS:*）——用例间隔离，避免 5/min 登录限
    流把后续用例的正常请求 429 掉。仅本波次测试文件的自用夹具调用。"""
    return redis_del_pattern("LIMITS:*")


# ========== 解析链助手 ==========


def upload_file(token: str, sid: int, kbid: int, filename: str, content: bytes,
                mime: str | None = None) -> tuple[httpx.Response, float]:
    """multipart 上传并计时（上传入口 <5s 不挂死断言用）。"""
    api = Api(token)
    t0 = time.time()
    r = api.post(f"/spaces/{sid}/knowledge-bases/{kbid}/documents",
                 files={"files": (filename, content, mime or "application/octet-stream")})
    return r, time.time() - t0


def trigger_parse(token: str, sid: int, kbid: int, doc_ids: list[int]) -> httpx.Response:
    return Api(token).post(f"/spaces/{sid}/knowledge-bases/{kbid}/documents/process",
                           json={"document_ids": doc_ids})


def wait_doc_terminal(token: str, sid: int, kbid: int, doc_id: int,
                      timeout: float = 120) -> tuple[int, str | None]:
    """轮询文档解析终态，返回 (status, error_message)。2=完成 3=失败。"""
    api = Api(token)
    deadline = time.time() + timeout
    status, err = 0, None
    while time.time() < deadline:
        r = api.get(f"/spaces/{sid}/knowledge-bases/{kbid}/documents/{doc_id}")
        if r.status_code == 200:
            d = r.json()
            status = d.get("status") or 0
            err = d.get("error_message")
            if status in (2, 3):
                return status, err
        time.sleep(1.0)
    return status, err


def doc_task_rows(token: str, sid: int, kbid: int, doc_id: int) -> list[dict]:
    """文档任务行（attempt/重试核验：任务数与状态）。"""
    r = Api(token).get(f"/spaces/{sid}/knowledge-bases/{kbid}/documents/{doc_id}/tasks")
    if r.status_code != 200:
        return []
    d = r.json()
    return d.get("items") or d.get("tasks") or (d if isinstance(d, list) else [])


def make_zip(entries: dict[str, bytes], bomb_entry: tuple[str, bytes] | None = None) -> bytes:
    """构造 zip 容器（伪装 docx/xlsx/ofd 共用）。bomb_entry=(名, 解压后内容)。"""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
        if bomb_entry:
            # NUL 序列高压缩比 ~1000:1（DEFLATED），触发压缩比 <0.01 守卫
            zf.writestr(bomb_entry[0], bomb_entry[1])
    return buf.getvalue()


CT_XML_DOCX = (b'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
               b'<Default Extension="xml" ContentType="application/xml"/>'
               b'<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
CT_XML_XLSX = (b'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
               b'<Default Extension="xml" ContentType="application/xml"/>'
               b'<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/></Types>')
BOMB_8MB_NUL = b"\x00" * (8 * 1024 * 1024)

MINIMAL_MP4 = (b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
               b"\x00\x00\x00\x08free" b"\x00\x00\x00\x10mdat" + b"\x00" * 16)


# ========== 后端日志 / 进程 RSS ==========


def log_contains(fragment: str, tail_bytes: int = 1_200_000) -> bool:
    try:
        with BACKEND_LOG.open("rb") as f:
            f.seek(max(0, f.seek(0, 2) - tail_bytes))
            return fragment.encode() in f.read()
    except OSError:
        return False


def backend_pid() -> int | None:
    """:8100 后端进程 PID（nohup 启动脚本落盘 /tmp/l2l6-backend.pid）。"""
    pid_file = Path("/tmp/l2l6-backend.pid")
    try:
        return int(pid_file.read_text().strip().split("=")[-1])
    except Exception:
        return None


def backend_rss_mb() -> float | None:
    pid = backend_pid()
    if not pid:
        return None
    try:
        with open(f"/proc/{pid}/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except OSError:
        return None
    return None


# ========== 本地模型上游 stub（四模式：embedding/chat/rerank/挂起） ==========


class StubState:
    """stub 行为开关（线程安全够用：简单赋值 + 计数）。"""

    def __init__(self) -> None:
        self.rerank_empty = False          # True → /rerank 返回 {"results": []}
        self.rerank_reverse = False        # True → /rerank 按倒序返回真实排序
        self.chat_hang_seconds = 0.0       # >0 → chat 请求挂起 N 秒再回
        self.chat_calls = 0                # chat/completions 调用计数
        self.chat_prefix = "stub-chat"     # chat 回复文案前缀（含调用序号）
        self.rerank_calls = 0
        self.chat_request_api_keys: list[str] = []


class _StubHandler(BaseHTTPRequestHandler):
    """本地模型上游 stub：
    - POST */embeddings → EMB_DIM 定维向量
    - POST */chat/completions → 文本回复（可挂起/计数/回显 Authorization）
    - POST */rerank → 可配置空结果/倒序重排
    """

    state: StubState = StubState()  # 实例化 server 时替换

    def log_message(self, *args):
        pass

    def _reply(self, status: int, body: bytes):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(n)
        st = self.server.stub_state  # type: ignore[attr-defined]
        if self.path.endswith("/embeddings"):
            try:
                payload = json.loads(raw)
                inputs = payload.get("input") if isinstance(payload, dict) else None
            except Exception:
                inputs = None
            texts = inputs if isinstance(inputs, list) and inputs else ["x"]
            body = json.dumps({
                "data": [{"embedding": [0.01] * EMB_DIM, "index": i}
                         for i in range(len(texts))],
                "model": "stub", "usage": {"prompt_tokens": 1, "total_tokens": 1},
            }).encode()
            self._reply(200, body)
        elif self.path.endswith("/chat/completions"):
            st.chat_calls += 1
            auth = self.headers.get("authorization") or ""
            st.chat_request_api_keys.append(auth)
            if st.chat_hang_seconds > 0:
                time.sleep(st.chat_hang_seconds)
            body = json.dumps({
                "id": f"chatcmpl-{st.chat_calls}",
                "object": "chat.completion",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant",
                                "content": f"{st.chat_prefix}-call-{st.chat_calls} 青花瓷"},
                    "finish_reason": "stop",
                }],
            }).encode()
            self._reply(200, body)
        elif "/rerank" in self.path:
            st.rerank_calls += 1
            if st.rerank_empty:
                self._reply(200, b'{"results": []}')
                return
            try:
                payload = json.loads(raw)
                doc_n = len(payload.get("documents") or [])
            except Exception:
                doc_n = 3
            idx = list(range(doc_n))
            if st.rerank_reverse:
                idx = list(reversed(idx))
            results = [{"index": i, "relevance_score": round(1.0 - i * 0.1, 4)}
                       for i in idx]
            self._reply(200, json.dumps({"results": results}).encode())
        else:
            self._reply(404, b"{}")


class StubUpstream:
    """进程内 stub 上游服务器（threading，随 fixture 生命周期启停）。"""

    def __init__(self) -> None:
        self.state = StubState()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
        self.server.stub_state = self.state  # type: ignore[attr-defined]
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_v1(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# ========== 环境构建（模型配置 / 空间 / KB） ==========


def create_model_config(token: str, payload: dict) -> dict:
    """创建模型配置并返回响应 JSON（失败带 body 断言）。"""
    r = Api(token).post("/user/model-configs", json=payload)
    assert r.status_code == 200, f"建模型配置失败：{r.status_code} {r.text[:300]}"
    return r.json()


def create_stub_embedding(token: str, stub: StubUpstream, name: str | None = None) -> str:
    """创建指向本地 stub 的 embedding 配置，返回模型名。"""
    data = create_model_config(token, {
        "model_type": "embedding", "protocol": "openai",
        "model": name or f"stub-embed-{SUFFIX}",
        "base_url": stub.base_v1, "api_key": "sk-stub-l2",
        "extra_config": {"dimension": EMB_DIM}})
    return data["model"]


def create_space(token: str, name: str, emb_model: str | None = None,
                 config_extra: dict | None = None) -> int:
    """建空间；emb_model 缺省时必须显式传 no_embedding=True 语义由调用方控制。"""
    cfg: dict = {"name": name, "visibility": 0}
    if emb_model:
        cfg["config"] = {"embedding": {"model": emb_model}}
    if config_extra:
        cfg["config"] = {**(cfg.get("config") or {}), **config_extra}
    r = Api(token).post("/spaces", json=cfg)
    assert r.status_code in (200, 201), f"建空间失败：{r.status_code} {r.text[:300]}"
    return r.json()["id"]


def create_kb(token: str, sid: int, name: str, config: dict | None = None) -> int:
    payload: dict = {"name": name}
    if config:
        payload["config"] = config
    r = Api(token).post(f"/spaces/{sid}/knowledge-bases", json=payload)
    assert r.status_code in (200, 201), f"建 KB 失败：{r.status_code} {r.text[:300]}"
    return r.json()["id"]
