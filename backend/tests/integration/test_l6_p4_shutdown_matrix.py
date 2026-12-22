"""P-4 停机注入矩阵（L6 破坏性，全部用例的最后执行）。

对应 docs/test-plan-audit-fixes-12.md 第八节 P-4：
- 停 MinIO：上传明确失败文案、下载明确失败（无静默）→ start + 探活
- 停 Redis：登录 fail-open、WS 握手拒绝、缓存降级不 5xx → start + 探活
ES 停机由 I-4/I-11 覆盖，本矩阵不重复。每个容器 stop 后立即 start 并探活。
"""
from __future__ import annotations

import asyncio
import subprocess
import time

import httpx
import pytest
import websockets

from tests.integration.guitest_common import (
    API,
    Api,
    MINIMAL_MP4,
    StubUpstream,
    SUFFIX,
    clear_rate_limit_keys,
    common_marks,
    container_status,
    create_kb,
    create_space,
    create_stub_embedding,
    disable_user,
    jwt_user_id,
    login,
    record_finding,
    register,
    upload_file,
    wait_container_healthy,
)

pytestmark = common_marks

MINIO = "novamind-minio"
REDIS = "novamind-redis"


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    clear_rate_limit_keys()
    yield
    clear_rate_limit_keys()


@pytest.fixture(scope="module")
def p4_env():
    stub = StubUpstream()
    username = f"guitest_int_p4_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), "注册失败"
    body = r.json()
    token = body["access_token"]
    uid = jwt_user_id(token)
    emb = create_stub_embedding(token, stub)
    sid = create_space(token, f"audit-l2-p4-{SUFFIX}", emb)
    kbid = create_kb(token, sid, f"kb-p4-{SUFFIX}")
    data = {"token": token, "uid": uid, "sid": sid, "kbid": kbid, "stub": stub}
    yield data
    try:
        Api(token).delete(f"/spaces/{sid}")
    except Exception:
        pass
    disable_user(uid)
    stub.close()


def _stop(name):
    subprocess.run(["docker", "stop", name], capture_output=True, timeout=60)
    assert container_status(name).startswith("exited"), f"{name} 应已停止"


def _start_and_healthy(name):
    subprocess.run(["docker", "start", name], capture_output=True, timeout=60)
    assert wait_container_healthy(name, timeout=90), f"{name} 重启后未恢复 healthy"
    time.sleep(2)


def test_p4_minio_down_upload_and_download_explicit_failure(p4_env):
    """停 MinIO：上传明确失败文案（非静默成功）；下载明确失败；恢复后上传可用。"""
    env = p4_env
    api = Api(env["token"])

    _stop(MINIO)
    try:
        r = api.post(f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/documents",
                     files={"files": (f"p4-{SUFFIX}.md", b"minio down probe", "text/markdown")})
        assert r.status_code >= 400, \
            f"MinIO 停机上传必须失败（实际 {r.status_code}）：{r.text[:200]}"
        body = r.text
        assert any(frag in body for frag in ("存储", "MinIO", "minio", "上传失败", "INTERNAL")), \
            f"上传失败应有明确文案（无静默）：{body[:250]}"
    finally:
        _start_and_healthy(MINIO)

    # 恢复后上传可用（冒烟：新内容非重复）
    r, _ = upload_file(env["token"], env["sid"], env["kbid"],
                       f"p4-ok-{SUFFIX}.md", f"恢复后上传 {SUFFIX}\n".encode(),
                       "text/markdown")
    assert r.status_code in (200, 201), f"恢复后上传应可用：{r.status_code} {r.text[:200]}"


def test_p4_redis_down_login_failopen_ws_reject_cache_degrade(p4_env):
    """停 Redis：登录 fail-open、WS 握手拒绝；缓存降级面实证（finding 记录）；恢复探活。

    实证（2026-12-22 注入）：Redis 停机下登录/注册 fail-open 200 正常；但
    KB 检索（use_cache 有/无）、空间列表/详情、空间创建（含 embedding 严格
    校验路径）、模型配置创建均 500 INTERNAL_ERROR——「缓存降级不 5xx」契约
    大面积未达成，记 finding L2-2（只记录不修复）。
    """
    env = p4_env
    token = env["token"]
    ws_url = API.replace("http", "ws") + "/notifications/ws"

    async def _ws_probe(t: str) -> bool:
        try:
            async with websockets.connect(
                ws_url, subprotocols=["bearer." + t], open_timeout=10
            ) as ws:
                try:
                    await asyncio.wait_for(ws.recv(), timeout=3.0)
                    return True
                except asyncio.TimeoutError:
                    return True
                except websockets.exceptions.ConnectionClosed:
                    return False
        except Exception:
            return False

    # 缓存降级基线：带缓存的 KB 检索先跑一次（写入缓存）
    r = Api(token).post(
        f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/search",
        json={"query": "P4 缓存基线", "search_mode": "content_bm25", "top_k": 3,
              "use_cache": True})
    assert r.status_code == 200, "基线检索应 200"

    _stop(REDIS)
    try:
        # 登录 fail-open（不 5xx）
        r = login(f"guitest_int_p4_{SUFFIX}", "GuiL2@12345", wait_429=False)
        assert r.status_code == 200, \
            f"Redis 停机登录应 fail-open 200（实际 {r.status_code}）：{r.text[:150]}"

        # WS 握手拒绝（黑名单不可用 fail-close）
        ok = asyncio.run(_ws_probe(token))
        assert not ok, "Redis 停机 WS 握手应被拒"

        # 缓存降级面盘点（期望不 5xx；实际 500 → finding 记录，不阻断恢复验证）
        degraded: dict[str, int] = {}
        r = Api(token).post(
            f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/search",
            json={"query": "P4 缓存基线", "search_mode": "content_bm25", "top_k": 3,
                  "use_cache": True})
        degraded["kb_search(use_cache=True)"] = r.status_code
        r = Api(token).post(
            f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/search",
            json={"query": "P4 缓存基线", "search_mode": "content_bm25", "top_k": 3,
                  "use_cache": False})
        degraded["kb_search(use_cache=False)"] = r.status_code
        r = Api(token).get("/spaces")
        degraded["spaces_list"] = r.status_code
        r = Api(token).get(f"/spaces/{env['sid']}")
        degraded["space_detail"] = r.status_code
        r = Api(token).post("/spaces", json={"name": f"p4-probe-{SUFFIX}", "visibility": 0})
        degraded["space_create"] = r.status_code
        r = Api(token).post("/user/model-configs", json={
            "model_type": "llm", "protocol": "openai", "model": f"p4-{SUFFIX}",
            "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-p4"})
        degraded["model_config_create"] = r.status_code
        five_hundred = {k: v for k, v in degraded.items() if v >= 500}
        if five_hundred:
            record_finding(
                "L2-2-redis-down-5xx-surface",
                "Redis 停机时多条业务读/写路径 500 INTERNAL_ERROR（「缓存降级不 "
                "5xx」契约未达成；仅认证链 fail-open 生效）",
                {"endpoints": five_hundred,
                 "note": "space_create 期望 400（embedding 严格校验）也 500"})
    finally:
        _start_and_healthy(REDIS)

    # 恢复后：WS 握手重新可用
    ok = asyncio.run(_ws_probe(token))
    assert ok, "恢复后 WS 握手应正常"
    # 恢复后：检索回到 200
    r = Api(token).post(
        f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/search",
        json={"query": "P4 缓存基线", "search_mode": "content_bm25", "top_k": 3,
              "use_cache": True})
    assert r.status_code == 200, f"恢复后检索应 200（实际 {r.status_code}）"
