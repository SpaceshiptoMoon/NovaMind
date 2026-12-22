"""I-6 停 Redis fail-open（L6 破坏性，置于非破坏用例之后执行）。

对应 docs/test-plan-audit-fixes-2026-12.md 第四节 I-6 尾段：
docker stop redis → 登录 fail-open 放行（不 5xx）→ docker start redis 探活恢复。

登录节流（login_fail:*）Redis 故障语义 fail-open（login_throttle.py）；
本用例实证端到端行为并核验恢复。本文件自负责恢复容器。
"""
from __future__ import annotations

import asyncio
import subprocess
import time

import pytest
import websockets

from tests.integration.guitest_common import (
    API,
    Api,
    SUFFIX,
    clear_rate_limit_keys,
    common_marks,
    container_status,
    disable_user,
    jwt_user_id,
    login,
    register,
    wait_container_healthy,
)

pytestmark = common_marks

REDIS = "novamind-redis"


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    clear_rate_limit_keys()
    yield
    clear_rate_limit_keys()


def _stop_redis():
    subprocess.run(["docker", "stop", REDIS], capture_output=True, timeout=60)
    assert container_status(REDIS).startswith("exited"), "Redis 应已停止"


def _start_redis_and_wait():
    subprocess.run(["docker", "start", REDIS], capture_output=True, timeout=60)
    assert wait_container_healthy(REDIS, timeout=90), "Redis 重启后未恢复 healthy"
    time.sleep(2)


def test_i6_redis_down_login_failopen_and_recovered():
    """停 Redis：登录不 5xx（fail-open）；恢复后登录与节流记账正常。"""
    username = f"guitest_int_ro_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), "注册失败（停机前）"
    uid = jwt_user_id(r.json()["access_token"])

    _stop_redis()
    try:
        # 正确密码：fail-open 放行，绝不为基础设施故障 5xx
        r = login(username, "GuiL2@12345", wait_429=False)
        assert r.status_code == 200, (
            f"Redis 停机登录应 fail-open 200（实际 {r.status_code}）：{r.text[:200]}")

        # 错误密码：fail-open 下仍按认证语义 401（放行的是节流查询，不是认证）
        r = login(username, "WrongPass@123", wait_429=False)
        assert r.status_code == 401, \
            f"Redis 停机错密码应仍 401（实际 {r.status_code}）：{r.text[:150]}"
    finally:
        _start_redis_and_wait()

    # 恢复后：登录正常
    r = login(username, "GuiL2@12345", wait_429=False)
    assert r.status_code == 200, f"恢复后登录应 200（实际 {r.status_code}）"

    # 恢复后节流记账恢复（错密码 5 次 → login_fail 键落 Redis）
    clear_rate_limit_keys()  # 清 IP 计数：429 在 slowapi 层拦截，不进账户节流
    for _ in range(5):
        login(username, "WrongPass@123", wait_429=False)
    import subprocess
    rr = subprocess.run(
        ["docker", "exec", REDIS, "redis-cli", "GET", f"login_fail:{username}"],
        capture_output=True, text=True, timeout=10)
    assert rr.stdout.strip().strip('"') == "5", \
        f"恢复后节流键应记账 5（实际 {rr.stdout.strip()}）"
    clear_rate_limit_keys()
    disable_user(uid)


def test_i6_redis_down_ws_handshake_rejected():
    """停 Redis：WS 握手拒绝（黑名单查询不可用 fail-close）；恢复后握手正常。"""
    username = f"guitest_int_rws_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), "注册失败"
    token = r.json()["access_token"]
    uid = jwt_user_id(token)
    ws_url = API.replace("http", "ws") + "/notifications/ws"

    async def _probe(t: str) -> tuple[bool, int | None]:
        import websockets
        try:
            async with websockets.connect(
                ws_url, subprotocols=["bearer." + t], open_timeout=10
            ) as ws:
                try:
                    await asyncio.wait_for(ws.recv(), timeout=3.0)
                    return True, None
                except asyncio.TimeoutError:
                    return True, None
                except websockets.exceptions.ConnectionClosed as e:
                    return False, e.rcvd.code if e.rcvd else None
        except Exception as e:
            return False, getattr(getattr(e, "rcvd", None), "code", None)

    # 停机前：握手正常打开
    ok, code = asyncio.run(_probe(token))
    assert ok, f"停机前 WS 应正常（close={code}）"

    _stop_redis()
    try:
        ok, code = asyncio.run(_probe(token))
        assert not ok, (
            f"Redis 停机 WS 握手应被拒（黑名单不可用 fail-close，实际 open={ok} close={code}）")
    finally:
        _start_redis_and_wait()

    # 恢复后：握手重新可用（token 未吊销）
    ok, code = asyncio.run(_probe(token))
    assert ok, f"恢复后 WS 握手应正常（close={code}）"
    disable_user(uid)
