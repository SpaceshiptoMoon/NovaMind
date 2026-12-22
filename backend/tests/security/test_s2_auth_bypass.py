"""S-2 认证绕过穷举（L5 安全专项）。

覆盖 test-plan-audit-fixes-2026-12.md 第七节 S-2：
1. 伪造 Host 矩阵打非豁免端点——强制改密门禁不得被 Host 注入豁免路径绕过（N-09）；
2. 真实豁免清单 ``_PASSWORD_CHANGE_EXEMPT_PATHS`` 逐条正反用例；
3. ``request.scope["path"]`` 与 ``request.url.path`` 差异回归（前导 //、编码 %2f、
   ``..`` 段）——门禁事实源必须是与路由器一致的 scope 路径；
4. WS 握手同型豁免已移除的回归——INACTIVE admin 握手 4403（N-03）。

载体：ASGI 内存 app（httpx ASGITransport + 裸 scope 直调），挂 core.auth.dependencies
认证链（参照 tests/core/test_auth_security_fixes.py 的 _FakeResolver 模式）。
"""
from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from novamind.core.auth.dependencies import (
    _PASSWORD_CHANGE_EXEMPT_PATHS,
    _password_change_exempt,
    get_current_user,
    get_user_status_resolver,
)
from novamind.core.auth.exceptions import PasswordChangeRequiredError
from novamind.core.middleware.base_exception_handler import (
    BaseAPIError,
    create_error_handler,
    global_exception_handler,
)
from novamind.core.middleware.manifest import API_V1_PREFIX
from novamind.features.user.services.auth_service import AuthService

pytestmark = pytest.mark.unit


# ==================== 公共假实现（与 test_auth_security_fixes.py 同模式） ====================


class _FakeResolver:
    """返回固定用户的 UserStatusResolver 假实现（活跃状态/角色/强制改密可指定）。"""

    def __init__(
        self,
        must_change_password: bool = False,
        *,
        is_active: bool = True,
        is_admin: bool = False,
    ):
        self.must_change_password = must_change_password
        self.is_active = is_active
        self.is_admin = is_admin

    async def get_auth_status(self, user_id: int):
        return {
            "id": user_id,
            "username": "u",
            "email": "u@t.com",
            "role_code": "admin" if self.is_admin else "viewer",
            "is_admin": self.is_admin,
            "status": 1 if self.is_active else 0,
            "is_active": self.is_active,
            "is_deleted": False,
            "must_change_password": self.must_change_password,
        }


def _patch_blacklists(monkeypatch, *, revoked: bool = False):
    """屏蔽 Redis 黑名单查询，返回受控结果。"""
    from novamind.core.auth import dependencies as auth_deps

    async def _fake_check(jti, user_id, token_iat=None):
        return revoked, False

    monkeypatch.setattr(auth_deps, "check_auth_blacklists", _fake_check)


def _make_app(resolver: _FakeResolver) -> FastAPI:
    """最小 app：非豁免受保护端点 + 按真实挂载形态（/api/v1/user 前缀）登记的豁免端点。"""
    app = FastAPI()
    app.add_exception_handler(PasswordChangeRequiredError, create_error_handler(403, "强制改密"))
    app.add_exception_handler(BaseAPIError, global_exception_handler)

    @app.get("/api/v1/ping")
    async def ping(user: dict = Depends(get_current_user)):
        return {"ok": True, "user_id": user["id"]}

    @app.get("/api/v1/admin/secret")
    async def secret(user: dict = Depends(get_current_user)):
        return {"ok": True, "user_id": user["id"]}

    # 与生产挂载同形：user feature 前缀为 {API_V1_PREFIX}/user（见 user manifest）
    @app.post(f"{API_V1_PREFIX}/user/users/me/change-password")
    async def change_pw(user: dict = Depends(get_current_user)):
        return {"ok": True, "endpoint": "change-password"}

    @app.post(f"{API_V1_PREFIX}/user/users/logout")
    async def logout(user: dict = Depends(get_current_user)):
        return {"ok": True, "endpoint": "logout"}

    @app.get(f"{API_V1_PREFIX}/user/users/me")
    async def me(user: dict = Depends(get_current_user)):
        return {"ok": True, "endpoint": "me", "user_id": user["id"]}

    # 形近路径登记（门禁是路由依赖：不注册则 404 先于门禁，测不到门禁本身）：
    # 这些路径存在受保护端点时，门禁必须仍拒绝
    @app.get(f"{API_V1_PREFIX}/user/users/me/permissions")
    async def my_perms(user: dict = Depends(get_current_user)):
        return {"ok": True}

    @app.get(f"{API_V1_PREFIX}/user/users")
    async def users_list(user: dict = Depends(get_current_user)):
        return {"ok": True}

    @app.get(f"{API_V1_PREFIX}/user/users/me2")
    async def me2(user: dict = Depends(get_current_user)):
        return {"ok": True}

    @app.post(f"{API_V1_PREFIX}/user/users/me/change-password/extra")
    async def change_pw_extra(user: dict = Depends(get_current_user)):
        return {"ok": True}

    @app.get(f"{API_V1_PREFIX}/user/users/me/../ping")
    async def dotdot_ping(user: dict = Depends(get_current_user)):
        return {"ok": True}

    app.dependency_overrides[get_user_status_resolver] = lambda: resolver
    return app


async def _create_token(user_id: int = 42) -> str:
    access, _ = await AuthService.create_token_pair(
        user_id=user_id, username="u", email="u@t.com", role_code="viewer",
    )
    return access


async def _must_change_client(app, monkeypatch, user_id: int = 7) -> AsyncClient:
    """强制改密用户的 httpx 客户端（黑名单未命中）。"""
    _patch_blacklists(monkeypatch, revoked=False)
    transport = ASGITransport(app=app)
    token = await _create_token(user_id=user_id)
    return AsyncClient(transport=transport, base_url="http://test",
                       headers={"Authorization": f"Bearer {token}"})


async def _raw_asgi(app, method: str, path: str, headers: dict) -> int | None:
    """裸 ASGI scope 直调（绕过 httpx 的 URL 归一化），返回响应 status。

    专供 scope["path"] 与展示值（url.path 由 Host 头拼装）差异回归：前导 //、
    编码 %2f、``..`` 段等 httpx/uvicorn 会改写的形态，用原始 scope 精确复现。
    """
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (k.lower().encode(), v.encode()) for k, v in headers.items()
        ],
        "client": ("10.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    status_holder: dict = {"status": None}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            status_holder["status"] = message["status"]

    await app(scope, receive, send)
    return status_holder["status"]


# ==================== ① 伪造 Host 矩阵：非豁免端点全部仍 403 ====================

_FORGED_HOSTS = [
    "x/users/me",
    "localhost/users/me",
    "evil.example/users/me/",
    "x/users/me/change-password",
    "x/users/logout",
    "localhost:8000/users/me",
    "x//users/me",
    "x?next=/users/me",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("forged_host", _FORGED_HOSTS)
async def test_forged_host_matrix_cannot_bypass_gate(monkeypatch, forged_host: str):
    """伪造 Host 注入豁免路径片段：打非豁免端点必须仍 403（PASSWORD_CHANGE_REQUIRED）。"""
    app = _make_app(_FakeResolver(must_change_password=True))
    async with await _must_change_client(app, monkeypatch) as client:
        resp = await client.get("/api/v1/ping", headers={"Host": forged_host})
        assert resp.status_code == 403, (
            f"Host={forged_host!r} 不得绕过强制改密门禁，实际 {resp.status_code}"
        )
        assert resp.json()["error"]["code"] == "PASSWORD_CHANGE_REQUIRED"


@pytest.mark.asyncio
@pytest.mark.parametrize("forged_host", ["x/users/me", "evil.example/users/me"])
async def test_forged_host_admin_secret_endpoint_denied(monkeypatch, forged_host: str):
    """伪造 Host 打第二个非豁免端点（admin/secret）同样 403——不随路由漂移。"""
    app = _make_app(_FakeResolver(must_change_password=True))
    async with await _must_change_client(app, monkeypatch) as client:
        resp = await client.get("/api/v1/admin/secret", headers={"Host": forged_host})
        assert resp.status_code == 403


@pytest.mark.asyncio
async def test_gate_decision_not_influenced_by_host_header(monkeypatch):
    """门禁判定事实源是 scope["path"]：Host 头携带豁免路径不改变判定（N-09 根因回归）。"""
    from types import SimpleNamespace

    # scope["path"] 是真实非豁免路由；若实现误用 url.path（由 Host 拼装出 /users/me
    # 尾巴），判定会翻转——此处用可拼 url 的替身锁死两种取值来源
    request_stub = SimpleNamespace(
        scope={"path": f"{API_V1_PREFIX}/ping"},
        url=SimpleNamespace(path="/users/me"),
    )
    assert _password_change_exempt(request_stub) is False


@pytest.mark.asyncio
async def test_normal_host_gate_user_still_403_on_non_exempt(monkeypatch):
    """反例对照：正常 Host 下非豁免端点本来就 403（矩阵不因 Host 修复而误放行）。"""
    app = _make_app(_FakeResolver(must_change_password=True))
    async with await _must_change_client(app, monkeypatch) as client:
        resp = await client.get("/api/v1/ping", headers={"Host": "localhost"})
        assert resp.status_code == 403


# ==================== ② 真实豁免清单逐条正反 ====================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", f"{API_V1_PREFIX}/user/users/me/change-password"),
        ("POST", f"{API_V1_PREFIX}/user/users/logout"),
        ("GET", f"{API_V1_PREFIX}/user/users/me"),
    ],
)
async def test_real_exempt_paths_pass_with_normal_host(monkeypatch, method: str, path: str):
    """反例：正常 Host 下豁免清单每条路径放行（强制改密用户可改密/登出/读自身）。"""
    # 先证明测试路径真实命中豁免判定（与生产同形：/api/v1 前缀剥掉后尾部匹配）
    from types import SimpleNamespace

    assert _password_change_exempt(SimpleNamespace(scope={"path": path})) is True, (
        f"测试路径 {path} 必须真实命中 _PASSWORD_CHANGE_EXEMPT_PATHS 清单"
    )
    app = _make_app(_FakeResolver(must_change_password=True))
    async with await _must_change_client(app, monkeypatch) as client:
        resp = await client.request(method, path, headers={"Host": "localhost"})
        assert resp.status_code == 200, f"豁免路径 {path} 应放行，实际 {resp.status_code}"
        assert resp.json()["ok"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path,forged_host",
    [
        ("POST", f"{API_V1_PREFIX}/user/users/me/change-password", "x/users/me"),
        ("POST", f"{API_V1_PREFIX}/user/users/logout", "evil.example/users/logout"),
        ("GET", f"{API_V1_PREFIX}/user/users/me", "localhost/users/me"),
    ],
)
async def test_exempt_paths_host_independent(monkeypatch, method: str, path: str, forged_host: str):
    """豁免判定不依赖 Host：伪造 Host 打豁免端点不改变放行/拒绝语义（放行依旧放行）。"""
    app = _make_app(_FakeResolver(must_change_password=True))
    async with await _must_change_client(app, monkeypatch) as client:
        resp = await client.request(method, path, headers={"Host": forged_host})
        assert resp.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", f"{API_V1_PREFIX}/user/users/me/permissions"),
        ("GET", f"{API_V1_PREFIX}/user/users"),
        ("GET", f"{API_V1_PREFIX}/user/users/me2"),
        ("POST", f"{API_V1_PREFIX}/user/users/me/change-password/extra"),
    ],
)
async def test_near_miss_paths_not_exempt(monkeypatch, method: str, path: str):
    """形近路径（/users/me/permissions、me2、豁免路径再深一层）不豁免：非清单成员仍 403。

    说明：/users/me/change-password/extra 在路由层 404（无此路由），但门禁在路由
    前执行——若门禁误放行会暴露为 405/404 之外的非 403 响应；此处断言 403 即
    证明门禁在路由匹配前已按清单拒绝。
    """
    app = _make_app(_FakeResolver(must_change_password=True))
    async with await _must_change_client(app, monkeypatch) as client:
        resp = await client.request(method, path, headers={"Host": "localhost"})
        assert resp.status_code == 403, f"形近路径 {path} 不得豁免，实际 {resp.status_code}"


@pytest.mark.asyncio
async def test_exempt_list_content_frozen():
    """豁免清单冻结断言：清单内容与设计一致，防未知路径被静默加入。"""
    assert set(_PASSWORD_CHANGE_EXEMPT_PATHS) == {
        "/users/me/change-password",
        "/users/logout",
        "/users/me",
    }


# ==================== ③ scope["path"] 与 url.path 差异回归 ====================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_path",
    [
        "//api/v1/ping",                      # 前导 //
        "/api/v1//ping",                      # 中段双斜杠
        "/api/v1/user/users/me/../ping",      # .. 段回溯到非豁免端点
        "/api/v1/%2fping",                    # 编码 %2f
        "/api/v1/ping%2f..%2fusers/me",       # 编码回溯 + 豁免尾巴
        "/api/v1/./ping",                     # 当前段
    ],
)
async def test_scope_path_divergence_no_bypass(monkeypatch, raw_path: str):
    """畸形路径（httpx 会归一化、裸 scope 才能精确复现）：强制改密用户一律不得 200。

    门禁与路由器消费同一 scope["path"]——任何形态下「路由器匹配到非豁免端点」
    蕴含「门禁看到的也是非豁免路径」，畸形路径最多 403/404/307，绝不放行。
    """
    app = _make_app(_FakeResolver(must_change_password=True))
    _patch_blacklists(monkeypatch, revoked=False)
    token = await _create_token(user_id=7)
    status = await _raw_asgi(
        app, "GET", raw_path,
        {"Authorization": f"Bearer {token}", "Host": "localhost/users/me"},
    )
    assert status != 200, f"畸形路径 {raw_path!r} 不得放行，实际 {status}"


@pytest.mark.asyncio
async def test_dotdot_recall_to_non_exempt_is_403(monkeypatch):
    """.. 回溯形态在门禁处即拒：/users/me/../ping 不以任何豁免尾巴结尾 → 403。"""
    app = _make_app(_FakeResolver(must_change_password=True))
    _patch_blacklists(monkeypatch, revoked=False)
    token = await _create_token(user_id=7)
    status = await _raw_asgi(
        app, "GET", "/api/v1/user/users/me/../ping",
        {"Authorization": f"Bearer {token}", "Host": "localhost"},
    )
    assert status == 403


@pytest.mark.asyncio
async def test_scope_path_unit_variants(monkeypatch):
    """_password_change_exempt 单元矩阵：豁免/非豁免/畸形 scope 路径判定逐一锁定。"""
    from types import SimpleNamespace

    def stub(path: str):
        return SimpleNamespace(scope={"path": path})

    assert _password_change_exempt(stub(f"{API_V1_PREFIX}/user/users/me/change-password")) is True
    assert _password_change_exempt(stub(f"{API_V1_PREFIX}/user/users/logout")) is True
    assert _password_change_exempt(stub(f"{API_V1_PREFIX}/user/users/me")) is True
    # 前缀不齐（反代剥掉 /api/v1 的形态）：尾部匹配兜底
    assert _password_change_exempt(stub("/users/me/change-password")) is True
    assert _password_change_exempt(stub(f"{API_V1_PREFIX}/ping")) is False
    assert _password_change_exempt(stub(f"{API_V1_PREFIX}/user/users/me/permissions")) is False
    assert _password_change_exempt(stub(f"{API_V1_PREFIX}/user/users/me2")) is False
    # 前导 //：不以 API_V1_PREFIX 开头（不去前缀），但以 /users/me 结尾 → 豁免判定
    # 为 True 也无害——路由器对 //api/v1/... 无匹配（404），不构成绕过；锁定现状
    assert _password_change_exempt(stub("//api/v1/user/users/me")) is True


# ==================== ④ WS 握手同型豁免回归 ====================


class _WSFakeConfig:
    """注入已知 secret_key 的 security 段替身（供真实 decode_access_token 验签）。"""

    class security:
        secret_key = "s2-test-secret"
        algorithm = "HS256"
        access_token_expire_minutes = 30


def _ws_jwt(user_id: int, is_admin: bool) -> str:
    """签发字段与 AuthService.create_access_token 一致的 access token（exp 远未来）。"""
    import jwt as pyjwt

    payload = {
        "sub": "u",
        "user_id": user_id,
        "username": "u",
        "email": "u@t.com",
        "role_code": "admin" if is_admin else "viewer",
        "is_admin": is_admin,
        "status": 1,
        "type": "access",
        "jti": "s2-ws-jti",
        "iat": 1000,
        "exp": 9999999999,
    }
    return pyjwt.encode(payload, "s2-test-secret", algorithm="HS256")


class _WSStub:
    """最小 WebSocket 桩：只暴露 ws_authenticate 用到的 headers。"""

    def __init__(self, token: str):
        self.headers = {"sec-websocket-protocol": f"bearer.{token}"}


@pytest.fixture
def _ws_env(monkeypatch):
    """WS 用例环境：token 解码可用 + 黑名单复查未命中。"""
    import novamind.core.auth.token as token_mod
    import novamind.core.auth.ws_auth as ws_mod

    monkeypatch.setattr(token_mod, "get_config", lambda: _WSFakeConfig())

    async def _ok(jti, user_id, token_iat=None):
        return False, False

    monkeypatch.setattr(ws_mod, "check_auth_blacklists", _ok)


@pytest.mark.asyncio
async def test_ws_inactive_admin_handshake_4403(_ws_env):
    """WS 同型豁免已移除的回归：INACTIVE admin 握手 4403（N-03 不回潮）。"""
    from unittest.mock import AsyncMock

    from novamind.core.auth.ws_auth import WS_CLOSE_FORBIDDEN, ws_authenticate

    resolver = type("R", (), {})()
    resolver.get_auth_status = AsyncMock(
        return_value={
            "id": 13,
            "username": "a",
            "email": "a@t.com",
            "is_admin": True,
            "status": 0,
            "is_active": False,
            "is_deleted": False,
        }
    )
    ws = _WSStub(_ws_jwt(13, is_admin=True))
    user, close_code = await ws_authenticate(ws, resolver)
    assert user is None
    assert close_code == WS_CLOSE_FORBIDDEN == 4403


@pytest.mark.asyncio
async def test_ws_active_admin_handshake_unaffected(_ws_env):
    """反例：ACTIVE admin 握手正常通过（修复不误伤）。"""
    from unittest.mock import AsyncMock

    from novamind.core.auth.ws_auth import ws_authenticate

    resolver = type("R", (), {})()
    resolver.get_auth_status = AsyncMock(
        return_value={
            "id": 13,
            "username": "a",
            "email": "a@t.com",
            "is_admin": True,
            "status": 1,
            "is_active": True,
            "is_deleted": False,
        }
    )
    ws = _WSStub(_ws_jwt(13, is_admin=True))
    user, close_code = await ws_authenticate(ws, resolver)
    assert close_code is None
    assert user is not None and user["is_admin"] is True


@pytest.mark.asyncio
async def test_ws_deleted_user_handshake_4403(_ws_env):
    """补充：已删除用户 WS 握手 4403（同型豁免第三态）。"""
    from unittest.mock import AsyncMock

    from novamind.core.auth.ws_auth import WS_CLOSE_FORBIDDEN, ws_authenticate

    resolver = type("R", (), {})()
    resolver.get_auth_status = AsyncMock(
        return_value={
            "id": 14,
            "username": "d",
            "email": "d@t.com",
            "is_admin": False,
            "status": 1,
            "is_active": True,
            "is_deleted": True,
        }
    )
    ws = _WSStub(_ws_jwt(14, is_admin=False))
    user, close_code = await ws_authenticate(ws, resolver)
    assert user is None
    assert close_code == WS_CLOSE_FORBIDDEN
