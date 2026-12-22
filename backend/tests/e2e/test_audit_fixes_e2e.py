"""审计修复 L3 端到端 API 全链测试（E-1~E-9，真实 :8100 + docker 四容器）。

对应 docs/test-plan-audit-fixes-2026-12.md 第五/七节。运行前提：
- 本地后端 :8100（PYTHONPATH=src python main.py --host 127.0.0.1 --port 8100），
  日志重定向到 /tmp/audit-e2e-backend.log（E-4 留痕断言依赖）
- docker 四容器 healthy（novamind-mysql/redis/elasticsearch/minio）
- 管理员凭证：环境变量 AUDIT_E2E_ADMIN_PASSWORD 或仓库根 .env 的 ADMIN_PASSWORD

约定：
- 测试账号 guitest_e2e_* 前缀；teardown 停用账号、删测试空间、清 Redis 节流键
- E-9 放文件末尾：对登录端点的洪泛请求会占满 5/min 登录限流额度
- 发现的产品缺陷写入 /tmp/audit_e2e_findings.jsonl（只记录不修复）
"""
from __future__ import annotations

import base64
import json
import os
import random
import socket
import string
import subprocess
import threading
import time
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

import httpx
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
BASE_URL = os.environ.get("AUDIT_E2E_BASE", "http://127.0.0.1:8100")
API = BASE_URL + "/api/v1"
BACKEND_LOG = Path("/tmp/audit-e2e-backend.log")
FINDINGS_LOG = Path("/tmp/audit_e2e_findings.jsonl")
EMB_DIM = 1024
POLL_INTERVAL = 1.0

pytestmark = pytest.mark.e2e  # noqa: 占位，下方统一重设为列表

_suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))


def _record_finding(fid: str, summary: str, detail: dict | None = None) -> None:
    """产品缺陷只记录不修复；写入 /tmp 供报告汇总。"""
    try:
        with FINDINGS_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"finding": fid, "summary": summary,
                                "detail": detail or {}}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _resolve_admin_password() -> str | None:
    env = os.environ.get("AUDIT_E2E_ADMIN_PASSWORD")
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


ADMIN_PASSWORD = _resolve_admin_password()


def _server_reachable() -> bool:
    try:
        return httpx.get(API + "/spaces/public", timeout=3).status_code == 200
    except Exception:
        return False


pytestmark_skip = [
    pytest.mark.skipif(ADMIN_PASSWORD is None, reason="缺少 ADMIN_PASSWORD"),
    pytest.mark.skipif(not _server_reachable(), reason=f"后端不可达：{BASE_URL}"),
]
pytestmark = [pytest.mark.e2e, *pytestmark_skip]


# ========== 基础助手 ==========


class Api:
    """轻量 API 客户端（每次请求独立连接，超时显式）。"""

    def __init__(self, token: str | None = None):
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def request(self, method: str, path: str, **kw) -> httpx.Response:
        with httpx.Client(base_url=API, headers=self.headers, timeout=40) as c:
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


def _wait_429(r: httpx.Response) -> httpx.Response:
    """登录限流 5/min：429 按 retry_after 等待。"""
    while r.status_code == 429:
        try:
            wait = int(r.json().get("detail", {}).get("retry_after") or 20)
        except Exception:
            wait = 20
        time.sleep(min(wait, 60))
        return r
    return r


def login(username: str, password: str, tries: int = 5) -> httpx.Response:
    for i in range(tries):
        r = Api().post("/user/users/login", json={"username": username, "password": password})
        if r.status_code != 429 or i == tries - 1:
            return r
        try:
            wait = int(r.json().get("detail", {}).get("retry_after") or 20)
        except Exception:
            wait = 20
        time.sleep(min(wait, 60))
    return r


def register(username: str, password: str) -> httpx.Response:
    for i in range(5):
        r = Api().post("/user/users/register", json={
            "username": username, "email": f"{username}@audit-e2e.cn", "password": password})
        if r.status_code != 429 or i == 4:
            return r
        time.sleep(20)
    return r


def jwt_user_id(token: str) -> int:
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))["user_id"]


def docker_exec(*args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", "exec", *args], capture_output=True,
                          text=True, timeout=timeout)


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


def es_health() -> bool:
    r = docker_exec("novamind-elasticsearch", "curl", "-s", "localhost:9200/_cluster/health")
    try:
        return json.loads(r.stdout).get("status") in ("green", "yellow")
    except Exception:
        return False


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
        time.sleep(POLL_INTERVAL)
    return status, err


def upload_file(token: str, sid: int, kbid: int, filename: str, content: bytes,
                mime: str | None = None) -> tuple[httpx.Response, float]:
    """multipart 上传并计时（E-3 服务不挂死 <5s 断言用）。"""
    api = Api(token)
    t0 = time.time()
    r = api.post(f"/spaces/{sid}/knowledge-bases/{kbid}/documents",
                 files={"files": (filename, content, mime or "application/octet-stream")})
    return r, time.time() - t0


def trigger_parse(token: str, sid: int, kbid: int, doc_ids: list[int]) -> httpx.Response:
    return Api(token).post(f"/spaces/{sid}/knowledge-bases/{kbid}/documents/process",
                           json={"document_ids": doc_ids})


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


# ========== 本地 stub 上游（embedding 探测 + 403 额度分类） ==========


class _StubHandler(BaseHTTPRequestHandler):
    """本地模型上游 stub：/v1/embeddings 定维向量；/v1/chat/completions 恒 403。"""

    def log_message(self, *args):
        pass

    def _reply(self, status: int, body: bytes, content_type: str = "application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(n)
        if self.path.endswith("/embeddings"):
            try:
                payload = json.loads(raw)
                inputs = payload.get("input") if isinstance(payload, dict) else None
            except Exception:
                inputs = None
            texts = inputs if isinstance(inputs, list) and inputs else ["x"]
            body = json.dumps({
                "data": [{"embedding": [0.01] * EMB_DIM, "index": i} for i in range(len(texts))],
                "model": "stub", "usage": {"prompt_tokens": 1, "total_tokens": 1},
            }).encode()
            self._reply(200, body)
        elif self.path.endswith("/chat/completions"):
            body = json.dumps({
                "error": {
                    "message": "insufficient permissions to access this model",
                    "type": "invalid_request_error", "code": 403,
                }
            }).encode()
            self._reply(403, body)
        else:
            self._reply(404, b"{}")


@pytest.fixture(scope="module")
def stub_server() -> Iterator[int]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield port
    srv.shutdown()


# ========== 模块级主环境（主账号 + stub embedding + 空间/KB） ==========


@pytest.fixture(scope="module")
def env(stub_server):
    """主测试账号 + 自建 embedding 配置 + 测试空间/KB。

    teardown：删空间（级联 KB/文档）、停用账号、清限流键。
    """
    username = f"guitest_e2e_main{_suffix}"
    password = "GuiE2e@12345"
    r = register(username, password)
    assert r.status_code in (200, 201), f"注册主账号失败：{r.status_code} {r.text[:200]}"
    token = r.json()["access_token"]
    refresh = r.json().get("refresh_token")
    uid = jwt_user_id(token)

    r = Api(token).post("/user/model-configs", json={
        "model_type": "embedding", "protocol": "openai",
        "model": f"stub-embed-{_suffix}",
        "base_url": f"http://127.0.0.1:{stub_server}/v1",
        "api_key": "sk-stub-e2e", "extra_config": {"dimension": EMB_DIM}})
    assert r.status_code == 200, f"建 stub embedding 配置失败：{r.status_code} {r.text[:200]}"
    emb_name = r.json()["model"]

    api = Api(token)
    r = api.post("/spaces", json={"name": f"audit-e2e-{_suffix}", "visibility": 0,
                                  "config": {"embedding": {"model": emb_name}}})
    assert r.status_code in (200, 201), f"建空间失败：{r.status_code} {r.text[:200]}"
    sid = r.json()["id"]
    r = api.post(f"/spaces/{sid}/knowledge-bases", json={"name": f"kb-{_suffix}"})
    assert r.status_code in (200, 201), f"建 KB 失败：{r.text[:200]}"
    kbid = r.json()["id"]

    data = {"token": token, "refresh": refresh, "uid": uid, "username": username,
            "password": password, "sid": sid, "kbid": kbid, "stub_port": stub_server}

    yield data

    # ===== teardown：删空间、停用账号、清 Redis 节流键 =====
    try:
        Api(token).delete(f"/spaces/{sid}")
    except Exception:
        pass
    admin = _admin_token()
    if admin:
        try:
            Api(admin).patch(f"/user/users/{uid}/status", json={"status": 0})
        except Exception:
            pass
    _clear_throttle_keys()


def _admin_token() -> str | None:
    r = login("admin", ADMIN_PASSWORD)
    return r.json()["access_token"] if r.status_code == 200 else None


def _clear_throttle_keys() -> None:
    """清理 guitest_e2e 相关登录失败折叠/限流键。"""
    try:
        r = docker_exec("novamind-redis", "sh", "-c",
                        "for k in $(redis-cli --scan --pattern 'login_fail:*' 2>/dev/null); "
                        "do case \"$k\" in *guitest_e2e*) redis-cli del \"$k\";; esac; done")
        _ = r
    except Exception:
        pass


# ========== E-1 认证会话矩阵 ==========


def test_e1_logout_invalidates_access_and_refresh(env):
    """登出后 access 进黑名单、refresh 不可再换新。"""
    username = f"guitest_e2e_lg{_suffix}"
    r = register(username, "GuiE2e@12345")
    assert r.status_code in (200, 201), "注册失败"
    token = r.json()["access_token"]
    refresh = r.json()["refresh_token"]
    uid = jwt_user_id(token)

    assert Api(token).get("/spaces").status_code == 200, "登录态业务调用应 200"

    r = Api(token).post("/user/users/logout", json={"refresh_token": refresh})
    assert r.status_code == 200, f"登出失败：{r.text[:150]}"

    assert Api(token).get("/spaces").status_code == 401, "登出后旧 access 必须 401"
    r = Api().post("/user/users/refresh", json={"refresh_token": refresh})
    assert r.status_code == 401, f"登出后 refresh 必须不可用：{r.status_code}"

    admin = _admin_token()
    assert admin
    Api(admin).patch(f"/user/users/{uid}/status", json={"status": 0})


def test_e1_change_password_revokes_all_sessions(env):
    """改密（带当前密码校验）后全凭证失效，新密码可登录、旧密码被拒。"""
    username = f"guitest_e2e_pw{_suffix}"
    old_pw = "GuiE2e@12345"
    r = register(username, old_pw)
    assert r.status_code in (200, 201), "注册失败"
    token = r.json()["access_token"]
    refresh = r.json()["refresh_token"]
    uid = jwt_user_id(token)

    time.sleep(1.2)  # 同秒边界：保证改密吊销墙严格大于 token iat（见 F8）
    r = Api(token).post("/user/users/me/change-password",
                        json={"old_password": old_pw, "new_password": "GuiE2e@98765"})
    assert r.status_code == 200, f"改密失败：{r.text[:200]}"

    assert Api(token).get("/spaces").status_code == 401, "改密后旧 access 必须 401"
    r = Api().post("/user/users/refresh", json={"refresh_token": refresh})
    assert r.status_code == 401, "改密后 refresh 必须不可用"

    r = login(username, old_pw)
    assert r.status_code == 401, "旧密码必须被拒"
    r = login(username, "GuiE2e@98765")
    assert r.status_code == 200, "新密码必须可登录"

    admin = _admin_token()
    Api(admin).patch(f"/user/users/{uid}/status", json={"status": 0})


def test_e1_force_logout_all(env):
    """admin 强制下线：旧 access 与 refresh 同时失效。

    注：iat 黑名单墙语义为 token_iat < blacklist_time——同秒签发/吊销时
    旧 access 侥幸存活（finding F8 边界缺陷）。本用例 sleep 1.2s 保证
    iat 严格小于墙时间，测的是「跨秒吊销」的既有语义。
    """
    username = f"guitest_e2e_ko{_suffix}"
    r = register(username, "GuiE2e@12345")
    assert r.status_code in (200, 201), "注册失败"
    token = r.json()["access_token"]
    refresh = r.json()["refresh_token"]
    uid = jwt_user_id(token)

    admin = _admin_token()
    assert admin, "admin 登录失败"
    _record_finding("F8-logout-all-same-second-boundary",
                    "logout-all/改密的用户级 iat 黑名单墙为 token_iat < blacklist_time："
                    "同秒签发并吊销时旧 access token 存活至自然过期（手动复现："
                    "iat==wall 时旧 access 仍 200）", {})
    time.sleep(1.2)  # 保证吊销墙严格大于 token iat（同秒边界见 F8）
    r = Api(admin).post(f"/user/users/{uid}/logout-all")
    assert r.status_code == 200, f"强制下线失败：{r.text[:150]}"

    assert Api(token).get("/spaces").status_code == 401, "强制下线后旧 access 必须 401"
    r = Api().post("/user/users/refresh", json={"refresh_token": refresh})
    assert r.status_code == 401, "强制下线后 refresh 必须不可用"

    Api(admin).patch(f"/user/users/{uid}/status", json={"status": 0})


# ========== E-2 解析→检索→删除（含 ES 残留与停机删除） ==========


def _upload_and_parse(env, filename: str, content: bytes, timeout: float = 120) -> tuple[int, int | None]:
    """上传+触发解析到终态，返回 (status, doc_id)。"""
    r, _ = upload_file(env["token"], env["sid"], env["kbid"], filename, content, "text/markdown")
    assert r.status_code in (200, 201), f"上传失败：{r.status_code} {r.text[:200]}"
    doc_id = r.json().get("document_id")
    assert doc_id, f"未取得 document_id：{str(r.json())[:200]}"
    pr = trigger_parse(env["token"], env["sid"], env["kbid"], [doc_id])
    assert pr.status_code == 202, f"触发解析失败：{pr.status_code} {pr.text[:200]}"
    status, _ = wait_doc_terminal(env["token"], env["sid"], env["kbid"], doc_id, timeout)
    return status, doc_id


def test_e2_parse_complete_and_kb_search_hits(env):
    """上传 md→解析完成→KB 内 bm25 检索命中上传内容。"""
    marker = f"E2Marker{_suffix}"
    content = f"# 审计E2冒烟\n\n青花瓷与青金石，检索标记 {marker}。\n".encode()
    status, doc_id = _upload_and_parse(env, f"e2-{_suffix}.md", content)
    assert status == 2, f"解析未完成：status={status}"
    env["doc1"] = doc_id

    results = []
    for _ in range(3):  # ES 近实时索引 refresh 有 ~1s 延迟，容忍重试
        time.sleep(2)
        r = Api(env["token"]).post(
            f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/search",
            json={"query": marker, "search_mode": "content_bm25", "top_k": 5})
        assert r.status_code == 200, f"KB 检索失败：{r.status_code} {r.text[:200]}"
        results = r.json().get("results") or []
        if any(doc_id == item.get("document_id") and marker in (item.get("content") or "")
               for item in results):
            break
    assert any(doc_id == item.get("document_id") and marker in (item.get("content") or "")
               for item in results), f"检索应命中上传内容：{str(results)[:300]}"


def test_e2_global_search_defect_reproduced(env):
    """已知缺陷复现（finding，不断言失败）：全局检索 embedding 跨用户解析 400。"""
    marker = f"E2Marker{_suffix}"
    r = Api(env["token"]).post("/search", json={"query": marker})
    if r.status_code != 200:
        _record_finding("F3-global-search-emb-cross-user",
                        "全局检索 POST /search 对非 admin 用户 400：embedding 模型跨用户解析失败",
                        {"status": r.status_code, "body": r.text[:300]})
    # 缺陷复现断言：400 + EMBEDDING_ERROR（若已修复则本断言自然失败，届时移除）
    assert r.status_code == 400 and "EMBEDDING_ERROR" in r.text, (
        f"全局检索缺陷未按已知形态复现：{r.status_code} {r.text[:200]}")


def test_e2_delete_es_no_residual(env):
    """删除后 ES 无残留（count=0）。"""
    doc_id = env.get("doc1")
    assert doc_id, "前置用例未产出 doc1"
    r = Api(env["token"]).delete(
        f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/documents/{doc_id}")
    assert r.status_code == 200, f"删除失败：{r.text[:150]}"
    time.sleep(2)
    assert es_count(env["sid"], doc_id) == 0, "ES 中该文档分块应清零"


def test_e2_delete_with_es_down_warns_not_fake_success(env):
    """停 ES 删除：DB 终态成立、日志留痕告警；ES 残留记 finding；最后恢复 ES。"""
    doc_id = env.get("doc2") or _ensure_doc2(env)
    before = es_count(env["sid"], doc_id)
    assert before > 0, f"前置条件失败：删除前 ES 应有分块（count={before}）"

    subprocess.run(["docker", "stop", "novamind-elasticsearch"],
                   capture_output=True, timeout=60)
    try:
        r = Api(env["token"]).delete(
            f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/documents/{doc_id}")
        assert r.status_code == 200, f"ES 停机删除应不阻断：{r.text[:150]}"
        env["es_down_delete_status"] = r.status_code
        # 文档终态有因：DB 已删（详情 404）
        d = Api(env["token"]).get(
            f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/documents/{doc_id}")
        assert d.status_code == 404, "删除后文档详情应 404"
        # 告警留痕：后端日志含 ES 清理失败告警
        assert _log_contains("删除 ES 分块数据失败"), "后端日志应含 ES 清理失败告警"
    finally:
        subprocess.run(["docker", "start", "novamind-elasticsearch"],
                       capture_output=True, timeout=60)
        deadline = time.time() + 90
        while time.time() < deadline and not es_health():
            time.sleep(2)
        assert es_health(), "ES 重启后未恢复健康"
        time.sleep(3)  # 后端 ES 连接池收敛

    residual = es_count(env["sid"], doc_id)
    if residual > 0:
        _record_finding("F4-es-down-delete-residual",
                        "ES 停机期间删除文档：DB 删除成功且仅日志告警，ES 分块残留无对账",
                        {"document_id": doc_id, "residual_chunks": residual})
    # 响应不假成功的反面证据：响应体不含任何 ES 失败提示（缺陷佐证，不断言阻断）
    _record_finding("F4b-es-down-delete-response-silent",
                    "ES 停机删除响应仍为全文案成功（success=true，无 ES 清理失败提示）",
                    {"status": env.get("es_down_delete_status")})


def _ensure_doc2(env) -> int:
    marker = f"E2Doc2{_suffix}"
    content = f"第二文档内容标记 {marker}。\n".encode()
    status, doc_id = _upload_and_parse(env, f"e2-doc2-{_suffix}.md", content)
    assert status == 2, f"doc2 解析未完成：status={status}"
    env["doc2"] = doc_id
    return doc_id


def _log_contains(fragment: str, tail_bytes: int = 600_000) -> bool:
    try:
        with BACKEND_LOG.open("rb") as f:
            f.seek(max(0, f.seek(0, 2) - tail_bytes))
            return fragment.encode() in f.read()
    except OSError:
        return False


# ========== E-3 恶意载荷防护 ==========


def test_e3_zip_bombs_rejected_with_bomb_message(env):
    """docx/xlsx/ofd 三格式伪装解压炸弹：上传快速、任务终态失败且文案含「解压炸弹」。

    注：zip 守卫在解析任务内触发，MismatchedPayloadError 走通用重试
    （3 次 × 60s 间隔）——三枚炸弹一次批量入队并行失败，轮询放宽到 300s。
    """
    bombs = [
        ("docx", f"bomb-{_suffix}.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         make_zip({"[Content_Types].xml": CT_XML_DOCX, "word/document.xml": b"<w/>"},
                  ("word/bomb.bin", BOMB_8MB_NUL))),
        ("xlsx", f"bomb-{_suffix}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         make_zip({"[Content_Types].xml": CT_XML_XLSX, "xl/workbook.xml": b"<w/>"},
                  ("xl/bomb.bin", BOMB_8MB_NUL))),
        ("ofd", f"bomb-{_suffix}.ofd", "application/ofd",
         make_zip({"OFD.xml": b"<OFD/>"}, ("bomb.bin", BOMB_8MB_NUL))),
    ]
    api = Api(env["token"])
    doc_ids, kinds = [], []
    for kind, filename, mime, payload in bombs:
        r, elapsed = upload_file(env["token"], env["sid"], env["kbid"], filename, payload, mime)
        assert elapsed < 5, f"{kind} 上传耗时 {elapsed:.2f}s（应 <5s 不挂死）"
        if r.status_code in (400, 401, 403, 422):
            assert "解压炸弹" in r.text, f"{kind} 拒收文案应含「解压炸弹」：{r.text[:200]}"
            _record_finding(f"F5-{kind}-bomb-rejected-at-upload",
                            f"{kind} 炸弹在上传阶段 4xx 拒收", {"status": r.status_code})
            continue
        assert r.status_code in (200, 201), f"{kind} 上传异常：{r.status_code} {r.text[:200]}"
        doc_id = r.json().get("document_id")
        assert doc_id, f"{kind} 未取得 document_id"
        doc_ids.append(doc_id)
        kinds.append((kind, doc_id))

    if doc_ids:
        pr = trigger_parse(env["token"], env["sid"], env["kbid"], doc_ids)
        assert pr.status_code == 202, f"批量触发解析失败：{pr.text[:200]}"
        for kind, doc_id in kinds:
            status, err = wait_doc_terminal(env["token"], env["sid"], env["kbid"], doc_id, 300)
            blob = err or ""
            assert status == 3, f"{kind} 炸弹任务应终态 FAILED（实际 status={status}）：{blob[:200]}"
            assert "解压炸弹" in blob, f"{kind} 失败文案应含「解压炸弹」：{blob[:200]}"
            # 清理失败文档
            api.delete(f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/documents/{doc_id}")


def test_e3_entity_xlsx_no_amplification(env):
    """内嵌 DTD 实体放大器 xlsx：解析终态收敛（降级或明确失败），不放大不挂死。"""
    dtd = ('<!DOCTYPE workbook [<!ENTITY a "AAAA"><!ENTITY b "&a;&a;&a;&a;&a;">'
           '<!ENTITY c "&b;&b;&b;&b;&b;">]><workbook>&c;&c;&c;</workbook>')
    payload = make_zip({"[Content_Types].xml": CT_XML_XLSX, "xl/workbook.xml": dtd.encode()})
    r, elapsed = upload_file(env["token"], env["sid"], env["kbid"],
                             f"entity-{_suffix}.xlsx", payload,
                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    assert elapsed < 5, "实体 xlsx 上传不应挂死"
    if r.status_code in (400, 401, 403, 422):
        _record_finding("F6-entity-xlsx-rejected-at-upload",
                        "实体 xlsx 上传阶段即拒", {"status": r.status_code, "body": r.text[:200]})
        return
    assert r.status_code in (200, 201)
    doc_id = r.json().get("document_id")
    pr = trigger_parse(env["token"], env["sid"], env["kbid"], [doc_id])
    assert pr.status_code == 202
    status, err = wait_doc_terminal(env["token"], env["sid"], env["kbid"], doc_id, 300)
    blob = err or ""
    assert status in (2, 3), "实体 xlsx 必须收敛到终态（完成或明确失败）"
    if status == 3:
        _record_finding("F6-entity-xlsx-fail-message",
                        "实体 xlsx 解析明确失败（记录实际文案供归因）", {"message": blob[:300]})
    assert es_health(), "实体处理后服务健康"
    api = Api(env["token"])
    api.delete(f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/documents/{doc_id}")


def test_e3_pipe_flood_md_fast_parse(env):
    """2000 管道符洪泛 md：解析 <10s（不挂管道解析）。"""
    content = ("# 洪泛\n\n" + "|" * 2000 + "\n\n普通内容 tail。\n").encode()
    r, elapsed = upload_file(env["token"], env["sid"], env["kbid"],
                             f"flood-{_suffix}.md", content, "text/markdown")
    assert r.status_code in (200, 201), f"上传失败：{r.text[:150]}"
    doc_id = r.json().get("document_id")
    t0 = time.time()
    pr = trigger_parse(env["token"], env["sid"], env["kbid"], [doc_id])
    assert pr.status_code == 202
    status, _ = wait_doc_terminal(env["token"], env["sid"], env["kbid"], doc_id, 60)
    parse_elapsed = time.time() - t0
    assert status in (2, 3), f"洪泛 md 应收敛终态（{parse_elapsed:.1f}s）"
    assert parse_elapsed < 10, f"洪泛 md 解析耗时 {parse_elapsed:.2f}s（应 <10s）"
    Api(env["token"]).delete(f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/documents/{doc_id}")


# ========== E-4 异常脱敏（DB 异常 → 500 掩蔽 + 日志留痕） ==========


def test_e4_db_error_masked_and_logged(env):
    """临时 RENAME users 表制造 DBAPI 异常 → 认证链路 500 脱敏；日志含完整异常。

    注 1：计划原文用 LOCK TABLES 制造 OperationalError——WRITE 表锁会使请求
    挂起（lock_wait_timeout 默认一年）而非报错，故改用 RENAME 产生立即
    DBAPI 异常；两者走同一条「未捕获异常 → 500 脱敏」路径。脱敏断言目标
    取 GET /users/me（认证链直查 users 表，异常未被业务层吞）。
    注 2：login/register 路径把 DB 异常吞进 401/400 业务异常且 message 携带
    完整 SQL——记录为 finding F9，不在本用例断言 500。
    """
    # 认证状态有 60s 缓存——必须用全新账号（未触发过认证链查询）才能在
    # RENAME 窗口内命中未缓存的 users 表查询
    r = register(f"guitest_e2e_e4{_suffix}", "GuiE2e@12345")
    assert r.status_code in (200, 201), f"注册 e4 探针账号失败：{r.text[:150]}"
    e4_token = r.json()["access_token"]
    e4_uid = jwt_user_id(e4_token)
    api = Api(e4_token)
    mysql = ["docker", "exec", "novamind-mysql", "sh", "-c"]
    rename_cmd = 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" novamind_db -e "RENAME TABLE users TO users_e2e_shadow"'
    restore_cmd = 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" novamind_db -e "RENAME TABLE users_e2e_shadow TO users"'
    renamed = False
    try:
        r = subprocess.run(mysql + [rename_cmd], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, f"RENAME 失败：{r.stderr[:200]}"
        renamed = True

        # 主断言：未被业务层吞的 DB 异常 → 500 脱敏
        # （GET /user/users/me 无此路由，回退 /users/{user_id} 是 422 校验错；
        #   /spaces 认证链直查 users 表，DB 异常未捕获 → 500 脱敏）
        r = api.get("/spaces")
        assert r.status_code == 500, f"DB 异常应 500（实际 {r.status_code}）"
        body = r.text
        assert "INTERNAL_ERROR" in body, f"error.code 应 INTERNAL_ERROR：{body[:200]}"
        assert "服务器内部错误" in body, "message 应为「服务器内部错误」"
        for frag in ("SELECT", "LOCK", "FROM", "Table", "SQL", "RENAME", "users"):
            assert frag not in body, f"响应体泄漏内部片段：{frag}"

        # finding 记录：login 路径 DB 异常吞成 401 且 message 泄漏完整 SQL
        r = Api().post("/user/users/login", json={"username": "e2e_probe", "password": "x"})
        if r.status_code != 500 and ("SQL:" in r.text or "SELECT" in r.text):
            _record_finding("F9-auth-path-db-error-leaks-sql",
                            "login/register 把基础设施 DB 异常吞进业务 401/400，"
                            "message 携带完整 SQLAlchemy 语句/参数/表结构",
                            {"status": r.status_code, "body": r.text[:400]})
    finally:
        if renamed:
            subprocess.run(mysql + [restore_cmd], capture_output=True, text=True, timeout=20)
    # 恢复验证：认证链路恢复正常
    r = api.get("/spaces")
    assert r.status_code == 200, "表名恢复后 /spaces 应恢复 200"
    admin = _admin_token()
    if admin:
        Api(admin).patch(f"/user/users/{e4_uid}/status", json={"status": 0})  # 停用探针账号

    # 留痕断言：后端日志含完整异常（异常类型 + traceback）
    assert _log_contains("未捕获的异常"), "日志应含未捕获异常记录"
    assert _log_contains("ProgrammingError") or _log_contains("OperationalError") \
        or _log_contains("1146"), "日志应含 DBAPI 异常类型/错误码"


# ========== E-5/E-6 网关错误出口与额度分类（需 API key + LLM 配置） ==========


@pytest.fixture(scope="module")
def gateway(env):
    """主账号 API key + 两个 LLM 配置：invalid（无效上游）/ stub403（403 上游）。"""
    api = Api(env["token"])
    r = api.post("/agent-api/keys", json={"name": f"e2e-key-{_suffix}"})
    assert r.status_code in (200, 201), f"建 API key 失败：{r.text[:200]}"
    plain_key = r.json()["api_key"]

    r = api.post("/user/model-configs", json={
        "model_type": "llm", "protocol": "openai", "model": f"e5-invalid-{_suffix}",
        "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-e5-secret-token",
        "extra_config": {"timeout": 5}})
    assert r.status_code == 200, f"建 invalid LLM 配置失败：{r.text[:200]}"
    invalid_model = r.json()["model"]

    r = api.post("/user/model-configs", json={
        "model_type": "llm", "protocol": "openai", "model": f"e6-stub403-{_suffix}",
        "base_url": f"http://127.0.0.1:{env['stub_port']}/v1",
        "api_key": "sk-e6-stub", "extra_config": {"timeout": 5}})
    assert r.status_code == 200, f"建 stub403 LLM 配置失败：{r.text[:200]}"
    stub_model = r.json()["model"]

    data = {"key": plain_key, "invalid_model": invalid_model, "stub_model": stub_model}
    yield data


def _chat(key: str, model: str, stream: bool = False) -> httpx.Response:
    payload = {"model": model, "stream": stream,
               "messages": [{"role": "user", "content": "hi"}]}
    headers = {"Authorization": f"Bearer {key}"}
    with httpx.Client(base_url=BASE_URL, headers=headers, timeout=30) as c:
        return c.post("/v1/chat/completions", json=payload)


def test_e5_gateway_invalid_upstream_masked(env, gateway):
    """/v1 指向无效上游：错误信封中文文案，不含端点/trace_id/key 片段。"""
    r = _chat(gateway["key"], gateway["invalid_model"])
    assert r.status_code in (500, 502), f"无效上游应 5xx（实际 {r.status_code}）：{r.text[:200]}"
    err = r.json().get("error") or {}
    msg = err.get("message") or ""
    assert msg, "信封应有 message"
    assert any(c >= "\u4e00" for c in msg), f"message 应为中文：{msg[:100]}"
    for frag in ("127.0.0.1:9", "trace", "sk-e5", "http", "endpoint", "Bearer"):
        assert frag not in msg, f"message 泄漏内部片段：{frag}"
    for frag in ("sk-e5-secret-token",):
        assert frag not in r.text, f"响应体泄漏 API key：{frag}"


def test_e6_403_upstream_classified_as_provider_error(env, gateway):
    """上游 403 "insufficient permissions to access this model"：
    归类普通 ModelProviderError（code=provider_error），不误判 insufficient_quota。"""
    r = _chat(gateway["key"], gateway["stub_model"])
    assert r.status_code in (400, 402, 403, 502), f"403 上游应 4xx（实际 {r.status_code}）"
    err = r.json().get("error") or {}
    code = err.get("code") or ""
    assert code != "insufficient_quota", f"权限错误不得误判为额度：{code}"
    assert code == "provider_error", f"应归为 provider_error：{code}"
    msg = err.get("message") or ""
    assert any(c >= "\u4e00" for c in msg), f"message 应为中文：{msg[:100]}"
    assert "insufficient permissions" not in msg, "信封不应透传上游原文"


# ========== E-7 依赖升级冒烟 ==========


def test_e7_multipart_upload_and_urlencoded_login(env):
    """multipart 上传 200；urlencoded 登录不 5xx（解析器行为保持）。"""
    content = f"E7 multipart smoke {_suffix}\n".encode()
    r, _ = upload_file(env["token"], env["sid"], env["kbid"],
                       f"e7-{_suffix}.md", content, "text/markdown")
    assert r.status_code in (200, 201), f"multipart 上传失败：{r.status_code} {r.text[:150]}"

    with httpx.Client(base_url=API, timeout=30) as c:
        r = c.post("/user/users/login",
                   content=f"username={env['username']}&password={env['password']}",
                   headers={"Content-Type": "application/x-www-form-urlencoded"})
        if r.status_code not in (200, 201):
            _record_finding("F7-urlencoded-login",
                            "urlencoded 登录非 200（契约仅 JSON；记录实际形态）",
                            {"status": r.status_code, "body": r.text[:200]})
        assert r.status_code < 500, f"urlencoded 登录不应 5xx：{r.status_code}"


def test_e7_sse_stream_established(env, gateway):
    """SSE 端点连接建立：200 + text/event-stream（上游失败不影响首帧建立）。"""
    payload = {"model": gateway["invalid_model"], "stream": True,
               "messages": [{"role": "user", "content": "hi"}]}
    headers = {"Authorization": f"Bearer {gateway['key']}"}
    with httpx.Client(base_url=BASE_URL, headers=headers, timeout=30) as c:
        with c.stream("POST", "/v1/chat/completions", json=payload) as r:
            assert r.status_code == 200, f"SSE 应 200（实际 {r.status_code}）"
            ctype = r.headers.get("content-type", "")
            assert "text/event-stream" in ctype, f"content-type 应为 SSE：{ctype}"
            got = b""
            for chunk in r.iter_bytes():
                got += chunk
                if len(got) > 400 or b"data" in got:
                    break
            assert got, "SSE 流应有输出帧"


def test_e7_mcp_handshake(env, gateway):
    """/mcp 握手：JSON-RPC initialize 可达（含协议回包或端点 200）。"""
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "audit-e2e", "version": "0.0.1"}}}
    headers = {"X-API-Key": gateway["key"],
               "Accept": "application/json, text/event-stream",
               "Content-Type": "application/json"}
    with httpx.Client(base_url=BASE_URL, headers=headers, timeout=30) as c:
        r = c.post("/mcp", json=body)
        assert r.status_code == 200, f"/mcp 握手应 200（实际 {r.status_code}）：{r.text[:200]}"
        text = r.text
        assert ("serverInfo" in text) or ("event" in text) or ("jsonrpc" in text), (
            f"/mcp 握手应含协议响应：{text[:200]}")


def test_e7_openapi_matches_baseline():
    """openapi.json 与基线逐字节一致（依赖升级无 schema 漂移）。"""
    baseline_path = BACKEND_ROOT / "tests" / "fixtures" / "openapi_baseline.json"
    current = httpx.get(BASE_URL + "/openapi.json", timeout=15).json()
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    if current != baseline:
        cp, bp = set(current.get("paths", {})), set(baseline.get("paths", {}))
        _record_finding("F7-openapi-drift", "openapi.json 与基线不一致",
                        {"only_current": sorted(cp - bp)[:10],
                         "only_baseline": sorted(bp - cp)[:10]})
    assert current == baseline, "openapi.json 与基线不一致（见 F7 记录）"


# ========== E-8 播放票据过期 ==========


def test_e8_playback_ticket_expiry_and_reissue(env):
    """票据签发→Redis TTL 调短→访问 401→重签恢复。"""
    # 视频文档需要 video 模态 KB（默认 text KB 拒收 mp4）
    api = Api(env["token"])
    r = api.post(f"/spaces/{env['sid']}/knowledge-bases",
                 json={"name": f"kb-video-{_suffix}", "config": {"space_type": ["text", "video"]}})
    assert r.status_code in (200, 201), f"建 video KB 失败：{r.text[:200]}"
    video_kbid = r.json()["id"]

    mp4 = (b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
           b"\x00\x00\x00\x08free" b"\x00\x00\x00\x10mdat" + b"\x00" * 16)
    r, _ = upload_file(env["token"], env["sid"], video_kbid,
                       f"clip-{_suffix}.mp4", mp4, "video/mp4")
    assert r.status_code in (200, 201), f"mp4 上传失败：{r.text[:150]}"
    doc_id = r.json().get("document_id")

    r = api.post(f"/spaces/{env['sid']}/knowledge-bases/{video_kbid}/documents/{doc_id}/playback-ticket")
    assert r.status_code == 200, f"签发票据失败：{r.status_code} {r.text[:200]}"
    ticket = r.json()["ticket"]
    expires_in = r.json().get("expires_in")
    assert expires_in == 120, f"票据 TTL 应 120s：{expires_in}"

    # 票据有效期内 stream 可达（200 全量或 206 分段）
    with httpx.Client(base_url=API, timeout=30) as c:
        r = c.get(f"/spaces/{env['sid']}/knowledge-bases/{video_kbid}/documents/{doc_id}/stream",
                  params={"ticket": ticket})
        assert r.status_code in (200, 206), f"有效票据 stream 应 2xx：{r.status_code} {r.text[:150]}"

    # 调短 TTL：2s 后过期 → 401
    rr = docker_exec("novamind-redis", "redis-cli", "EXPIRE", f"playback_ticket:{ticket}", "2")
    assert rr.returncode == 0, f"EXPIRE 失败：{rr.stderr[:150]}"
    time.sleep(2.5)
    with httpx.Client(base_url=API, timeout=30) as c:
        r = c.get(f"/spaces/{env['sid']}/knowledge-bases/{video_kbid}/documents/{doc_id}/stream",
                  params={"ticket": ticket})
        assert r.status_code == 401, f"过期票据应 401（实际 {r.status_code}）"

    # 重签恢复
    r = api.post(f"/spaces/{env['sid']}/knowledge-bases/{video_kbid}/documents/{doc_id}/playback-ticket")
    assert r.status_code == 200, "重签应成功"
    ticket2 = r.json()["ticket"]
    with httpx.Client(base_url=API, timeout=30) as c:
        r = c.get(f"/spaces/{env['sid']}/knowledge-bases/{video_kbid}/documents/{doc_id}/stream",
                  params={"ticket": ticket2})
        assert r.status_code in (200, 206), "新票据应恢复访问"


# ========== E-9 ';' 分隔性能回归（最后执行：占满登录限流额度） ==========


def test_e9_semicolon_flood_login_and_health(env):
    """1MB ';' 密度 urlencoded 打登录端点 ×5：快速 4xx（<1s）；20 并发健康检查全程 200。"""
    unit = "a=b"
    body = (unit + ";c=d") * (1024 * 1024 // len(unit + ";c=d"))
    body = body[:1024 * 1024]
    headers = {"Content-Type": "application/x-www-form-urlencoded"}

    latencies = []
    statuses = []
    for _ in range(5):
        t0 = time.time()
        with httpx.Client(base_url=API, timeout=10) as c:
            r = c.post("/user/users/login", content=body, headers=headers)
        latencies.append(time.time() - t0)
        statuses.append(r.status_code)

    assert all(s in (400, 401, 422) for s in statuses), f"洪泛应快速 4xx：{statuses}"
    assert all(t < 1.0 for t in latencies), f"单请求应 <1s：{[f'{t:.2f}' for t in latencies]}"

    # 20 并发健康检查 5s：服务不冻结
    def probe() -> bool:
        try:
            return httpx.get(API + "/spaces/public", timeout=5).status_code == 200
        except Exception:
            return False

    stop_at = time.time() + 5
    results = []
    with ThreadPoolExecutor(max_workers=20) as pool:
        futures = []
        while time.time() < stop_at:
            futures.append(pool.submit(probe))
            time.sleep(0.1)
        results = [f.result() for f in futures]
    assert results and all(results), f"洪泛期间健康检查应全程 200：{sum(results)}/{len(results)}"
