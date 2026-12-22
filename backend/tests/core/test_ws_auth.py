"""WebSocket 认证单测：``novamind.core.auth.ws_auth.ws_authenticate`` 与
``ws_recheck_blacklists``（M-02 ping 复查）。

ws_authenticate 返回 ``(user, close_code)``，不在内部 close（由 handler accept 后
close 确保 code 精准传到客户端）。覆盖路径：
1. 有效 token + 活跃用户 → (user_dict, None)，不 close
2. 无 subprotocol token → (None, 4401)
3. 无效 token（解码失败）→ (None, 4401)
4. 用户已删除（is_deleted=True）→ (None, 4403)
5. ws_recheck_blacklists：拉黑/过期 → 4401；有效 → None；Redis 故障 fail-close → 4401

JWT 解码走真实 ``decode_access_token`` —— 通过 monkeypatch ``token.get_config``
注入已知 secret_key，避免依赖 YAML 配置文件。黑名单查询 ``is_user_blacklisted``
经 monkeypatch 短路为 False，避免 Redis。
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import jwt
import pytest
from novamind.core.auth.ws_auth import ws_authenticate, ws_recheck_blacklists

pytestmark = pytest.mark.unit

# 与 fake_config 注入的 secret_key 一致，供 _make_jwt 签发可被 decode_access_token 验通过的 JWT
_TEST_SECRET = "test-secret-key-for-ws-auth"
_TEST_ALGORITHM = "HS256"


@pytest.fixture
def fake_config(monkeypatch):
    """注入已知 secret_key 的 config，让真实 decode_access_token 能解 _make_jwt 签的 token。"""

    class _Security:
        secret_key = _TEST_SECRET
        algorithm = _TEST_ALGORITHM
        access_token_expire_minutes = 30

    class _Config:
        security = _Security()

    import novamind.core.auth.token as token_mod

    monkeypatch.setattr(token_mod, "get_config", lambda: _Config())
    return _Config()


@pytest.fixture
def no_blacklist(monkeypatch):
    """短路黑名单查询（避免 Redis），默认未撤销/未拉黑。"""
    import novamind.core.auth.ws_auth as ws_mod

    monkeypatch.setattr(
        ws_mod, "check_auth_blacklists", AsyncMock(return_value=(False, False))
    )


class FakeWS:
    """最小 WebSocket mock：只暴露 ws_authenticate 用到的 headers + close。

    ws_authenticate 不再内部 close，close 仅用于断言「未被调用」。
    """

    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = headers
        self.close = AsyncMock()


def _make_jwt(
    user_id: int = 1,
    username: str = "tester",
    email: str = "tester@example.com",
    is_admin: bool = False,
    status: int = 1,
) -> str:
    """签发与 AuthService.create_access_token 字段一致的 access token（exp 远未来）。"""
    payload = {
        "sub": username,
        "user_id": user_id,
        "username": username,
        "email": email,
        "is_admin": is_admin,
        "status": status,
        "type": "access",
        "jti": "test-jti",
        "iat": 1000,
        "exp": 9999999999,
    }
    return jwt.encode(payload, _TEST_SECRET, algorithm=_TEST_ALGORITHM)


def _make_resolver(user: dict | None) -> SimpleNamespace:
    return SimpleNamespace(get_auth_status=AsyncMock(return_value=user))


# ===== 用例 1：有效 token + 活跃用户 =====


@pytest.mark.asyncio
async def test_valid_token_active_user(fake_config, no_blacklist):
    token = _make_jwt(user_id=1, username="tester", is_admin=False)
    ws = FakeWS({"sec-websocket-protocol": f"bearer.{token}"})
    resolver = _make_resolver(
        {
            "id": 1,
            "username": "tester",
            "email": "tester@example.com",
            "is_admin": False,
            "status": 1,
            "is_active": True,
            "is_deleted": False,
        }
    )

    user, close_code = await ws_authenticate(ws, resolver)

    assert close_code is None
    assert user is not None
    assert user["id"] == 1
    assert user["username"] == "tester"
    assert user["email"] == "tester@example.com"
    assert user["is_admin"] is False
    assert user["status"] == 1
    assert user["jti"] == "test-jti"
    ws.close.assert_not_called()  # 不在内部 close，由 handler close
    resolver.get_auth_status.assert_awaited_once_with(1)


# ===== 用例 2：无 subprotocol token =====


@pytest.mark.asyncio
async def test_no_subprotocol_token(fake_config, no_blacklist):
    ws = FakeWS({})  # 无 sec-websocket-protocol
    resolver = _make_resolver(None)

    user, close_code = await ws_authenticate(ws, resolver)

    assert user is None
    assert close_code == 4401
    ws.close.assert_not_called()  # 不在内部 close
    resolver.get_auth_status.assert_not_called()


# ===== 用例 3：无效 token =====


@pytest.mark.asyncio
async def test_invalid_token(fake_config, no_blacklist):
    ws = FakeWS({"sec-websocket-protocol": "bearer.invalid-jwt"})
    resolver = _make_resolver(None)

    user, close_code = await ws_authenticate(ws, resolver)

    assert user is None
    assert close_code == 4401
    ws.close.assert_not_called()
    resolver.get_auth_status.assert_not_called()


# ===== 用例 4：用户已删除 =====


@pytest.mark.asyncio
async def test_user_deleted(fake_config, no_blacklist):
    token = _make_jwt(user_id=2, username="ghost")
    ws = FakeWS({"sec-websocket-protocol": f"bearer.{token}"})
    resolver = _make_resolver(
        {
            "id": 2,
            "username": "ghost",
            "email": "ghost@example.com",
            "is_admin": False,
            "status": 0,
            "is_active": False,
            "is_deleted": True,
        }
    )

    user, close_code = await ws_authenticate(ws, resolver)

    assert user is None
    assert close_code == 4403
    ws.close.assert_not_called()


# ===== D-10：close code 契约——状态检查先于黑名单（4403 优先于 4401）=====
# 文档契约（notification-architecture.md / permission-architecture.md）：
# 4401 = token 无效（不重连），4403 = 账号禁用（不重连）。停用/软删除用户
# 会经 revoke_all_user_sessions 连带用户级拉黑，若黑名单分支先行会误报 4401。


def _blacklist_stub(result: tuple[bool, bool]):
    async def _check(jti, user_id, token_iat=None):
        return result

    return _check


_INACTIVE_USER = {
    "id": 7,
    "username": "disabled",
    "email": "disabled@x.com",
    "is_admin": False,
    "status": 0,
    "is_active": False,
    "is_deleted": False,
}


@pytest.mark.asyncio
async def test_inactive_user_with_blacklisted_token_returns_4403(fake_config, monkeypatch):
    """INACTIVE + 已拉黑 → 4403（状态契约优先，不被黑名单分支抢先 4401）。"""
    import novamind.core.auth.ws_auth as ws_mod

    # 停用时 revoke_all_user_sessions 连带用户级拉黑
    monkeypatch.setattr(ws_mod, "check_auth_blacklists", _blacklist_stub((False, True)))
    token = _make_jwt(user_id=7, username="disabled")
    ws = FakeWS({"sec-websocket-protocol": f"bearer.{token}"})
    resolver = _make_resolver(dict(_INACTIVE_USER))

    user, close_code = await ws_authenticate(ws, resolver)

    assert user is None
    assert close_code == 4403


@pytest.mark.asyncio
async def test_deleted_user_with_blacklisted_token_returns_4403(fake_config, monkeypatch):
    """DELETED + 已拉黑 → 4403（软删除同契约）。"""
    import novamind.core.auth.ws_auth as ws_mod

    monkeypatch.setattr(ws_mod, "check_auth_blacklists", _blacklist_stub((False, True)))
    token = _make_jwt(user_id=8, username="ghost")
    ws = FakeWS({"sec-websocket-protocol": f"bearer.{token}"})
    resolver = _make_resolver(
        {**_INACTIVE_USER, "id": 8, "username": "ghost", "status": 3, "is_deleted": True}
    )

    user, close_code = await ws_authenticate(ws, resolver)

    assert user is None
    assert close_code == 4403


@pytest.mark.asyncio
async def test_active_user_with_blacklisted_token_returns_4401(fake_config, monkeypatch):
    """ACTIVE + token 级拉黑（登出/改密/被盗）→ 4401（黑名单分支仍保留）。"""
    import novamind.core.auth.ws_auth as ws_mod

    monkeypatch.setattr(ws_mod, "check_auth_blacklists", _blacklist_stub((True, False)))
    token = _make_jwt(user_id=9, username="revoked-active")
    ws = FakeWS({"sec-websocket-protocol": f"bearer.{token}"})
    resolver = _make_resolver(
        {**_INACTIVE_USER, "id": 9, "username": "revoked-active",
         "status": 1, "is_active": True}
    )

    user, close_code = await ws_authenticate(ws, resolver)

    assert user is None
    assert close_code == 4401


@pytest.mark.asyncio
async def test_active_user_with_user_blacklist_returns_4401(fake_config, monkeypatch):
    """ACTIVE + 用户级拉黑（iat 晚于墙等边缘）→ 4401；正常路径放行见
    test_valid_token_active_user（三态中的通过态）。"""
    import novamind.core.auth.ws_auth as ws_mod

    monkeypatch.setattr(ws_mod, "check_auth_blacklists", _blacklist_stub((False, True)))
    token = _make_jwt(user_id=10, username="wallhit")
    ws = FakeWS({"sec-websocket-protocol": f"bearer.{token}"})
    resolver = _make_resolver(
        {**_INACTIVE_USER, "id": 10, "username": "wallhit",
         "status": 1, "is_active": True}
    )

    user, close_code = await ws_authenticate(ws, resolver)

    assert user is None
    assert close_code == 4401


# ===== M-02：ping 时黑名单轻量复查 =====


@pytest.mark.asyncio
async def test_recheck_healthy_token_returns_none(fake_config, no_blacklist):
    """有效 token 复查返回 None（连接保持）"""
    token = _make_jwt(user_id=3, username="alive")
    ws = FakeWS({"sec-websocket-protocol": f"bearer.{token}"})

    assert await ws_recheck_blacklists(ws) is None


@pytest.mark.asyncio
async def test_recheck_blacklisted_token_returns_4401(fake_config, monkeypatch):
    """token 级或用户级黑名单命中 → 4401"""
    import novamind.core.auth.ws_auth as ws_mod

    token = _make_jwt(user_id=4, username="revoked")
    ws = FakeWS({"sec-websocket-protocol": f"bearer.{token}"})

    for check_result in [(True, False), (False, True)]:
        async def _check(jti, user_id, token_iat=None, _r=check_result):
            return _r

        monkeypatch.setattr(ws_mod, "check_auth_blacklists", _check)
        assert await ws_recheck_blacklists(ws) == 4401


@pytest.mark.asyncio
async def test_recheck_expired_token_returns_4401(fake_config):
    """过期 token 解码失败 → 4401"""
    payload = {
        "sub": "old",
        "user_id": 5,
        "username": "old",
        "email": "old@x.com",
        "is_admin": False,
        "status": 1,
        "type": "access",
        "jti": "expired-jti",
        "iat": 1000,
        "exp": 2000,  # 远早于当前时间
    }
    expired = jwt.encode(payload, _TEST_SECRET, algorithm=_TEST_ALGORITHM)
    ws = FakeWS({"sec-websocket-protocol": f"bearer.{expired}"})

    assert await ws_recheck_blacklists(ws) == 4401


@pytest.mark.asyncio
async def test_recheck_no_token_returns_4401(fake_config):
    """subprotocol 缺失 → 4401"""
    ws = FakeWS({})
    assert await ws_recheck_blacklists(ws) == 4401


@pytest.mark.asyncio
async def test_recheck_redis_failure_fails_closed(fake_config, monkeypatch):
    """Redis 故障 fail-close：返回 4401 断开连接，不吞成放行"""
    import novamind.core.auth.ws_auth as ws_mod

    async def _boom(jti, user_id, token_iat=None):
        raise ConnectionError("redis down")

    monkeypatch.setattr(ws_mod, "check_auth_blacklists", _boom)
    token = _make_jwt(user_id=6, username="any")
    ws = FakeWS({"sec-websocket-protocol": f"bearer.{token}"})

    assert await ws_recheck_blacklists(ws) == 4401