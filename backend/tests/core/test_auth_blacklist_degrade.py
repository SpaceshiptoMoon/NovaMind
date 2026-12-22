"""认证黑名单 Redis 故障降级（D-8）：HTTP 认证依赖 fail-open，WS 握手维持 fail-close。

不变量：
1. HTTP 认证依赖（_resolve_user_from_token）在黑名单查询 Redis 故障时记
   warning 并继续——拒绝判定回落 DB 用户状态直查（已删/停用仍被拒），
   绝不因缓存故障 5xx 阻断业务路径（与登录节流 fail-open 同语义）。
2. 黑名单原语自身契约不变：check_auth_blacklists 带 jti 异常仍上抛、
   用户级黑名单查询异常仍 fail-close（RedisError → True）。
3. WS 握手（ws_authenticate）维持 fail-close：黑名单查询失败原样上抛拒握手。
"""
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytest.importorskip("aiosqlite")

from novamind.core.auth import blacklist as bl
from novamind.core.auth import dependencies as auth_deps
from novamind.core.auth.exceptions import AuthenticationRevokedError, AuthorizationError
from novamind.core.database.base import Base
from novamind.features.user.models.role import Permission, Role, RolePermission
from novamind.features.user.models.user import User
from novamind.features.user.repository.user_repository import UserRepository
from novamind.features.user.services.user_service import UserService

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class _Recorder:
    """模块 logger 替身：记录 (level, event) 供断言（structlog 直写 stdout，
    caplog 捕获不可靠，见 test_database_commit_error_contract.py 同款）。"""

    def __init__(self):
        self.events: list[tuple[str, str]] = []

    def warning(self, event, **kw):
        self.events.append(("warning", event))

    def error(self, event, **kw):
        self.events.append(("error", event))

    def info(self, event, **kw):
        self.events.append(("info", event))

    def debug(self, event, **kw):
        self.events.append(("debug", event))


class _FailingRedis:
    """黑名单原语依赖的裸 Redis 替身：pipeline 一律抛 ConnectionError。"""

    def pipeline(self, transaction=True):
        return self

    def __getattr__(self, name):
        # pipeline 命令注册（exists/get 等）返回 self 以便链式调用
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *a, **k: self

    async def execute(self):
        raise ConnectionError("redis down")


@pytest.fixture
def raw_redis(monkeypatch):
    fake = _FailingRedis()

    async def _get():
        return fake

    monkeypatch.setattr(bl, "_raw_redis", _get)
    return fake


@pytest.fixture
def recorder(monkeypatch):
    rec = _Recorder()
    # raising=False：修复前的模块无 logger 属性也允许注入（红态展示真实信号）
    monkeypatch.setattr(auth_deps, "logger", rec, raising=False)
    return rec


@pytest_asyncio.fixture
async def user_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(
            c, tables=[Role.__table__, Permission.__table__, RolePermission.__table__, User.__table__]
        ))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        role = Role(id=1, code="user", name="普通用户")
        session.add(role)
        session.add(User(
            id=7, username="alice", email="alice@test.dev",
            password_hash="x", role_id=1, status=1,
        ))
        await session.commit()
        yield session
    await engine.dispose()


async def _resolve(session, recorder):
    """带故障注入的认证链解析：黑名单 Redis 故障 → 依赖层降级。"""
    resolver = UserService(UserRepository(session))
    return await auth_deps._resolve_user_from_token(
        "any-token", resolver, request=None,
    )


async def test_http_auth_degrades_on_blacklist_redis_failure(
    monkeypatch, user_session, recorder
):
    """D-8：HTTP 认证依赖黑名单查询 Redis 故障 → warning + 放行（DB 状态仍校验）。

    黑名单原语带 jti 时异常上抛（原语契约不变），认证依赖层 catch 后降级
    fail-open：活跃用户正常解析通过，业务路径不再 5xx。
    """
    # decode_access_token 需要真实 token 才走到黑名单；这里直接把解码桩掉，
    # 聚焦黑名单故障分支（解码行为由 test_auth_security_fixes 覆盖）
    from types import SimpleNamespace

    def _decode(token):
        return SimpleNamespace(user_id=7, jti="jti-1", iat=1000)

    monkeypatch.setattr(auth_deps, "decode_access_token", _decode)
    user = await _resolve(user_session, recorder)
    assert user["id"] == 7
    assert user["username"] == "alice"
    # 降级留痕：warning 日志存在
    assert ("warning", "认证黑名单查询失败，降级直查 DB 用户状态（fail-open）") in recorder.events


async def test_db_status_still_rejects_disabled_user_on_degrade(
    monkeypatch, user_session, recorder, raw_redis
):
    """降级后拒绝判定回落 DB：停用用户即使黑名单不可用仍被拒（401 业务化）。"""
    from types import SimpleNamespace

    user = await user_session.get(User, 7)
    user.status = 0
    await user_session.commit()

    def _decode(token):
        return SimpleNamespace(user_id=7, jti="jti-1", iat=1000)

    monkeypatch.setattr(auth_deps, "decode_access_token", _decode)
    with pytest.raises(AuthorizationError, match="用户已被禁用"):
        await _resolve(user_session, recorder)


async def test_healthy_redis_blacklist_semantics_unchanged(
    monkeypatch, user_session, recorder
):
    """对照：Redis 正常且 jti 已撤销 → 行为不回归（AuthenticationRevokedError）。"""

    class _HealthyRedis:
        def __init__(self):
            self.store = set()

        async def exists(self, key):
            return 1 if key in self.store else 0

        async def get(self, key):
            return None

        def pipeline(self, transaction=True):
            owner = self

            class _Pipe:
                def __init__(self):
                    self.ops = []

                def exists(self, key):
                    self.ops.append(("exists", key))
                    return self

                def get(self, key):
                    self.ops.append(("get", key))
                    return self

                async def execute(self):
                    return [
                        (1 if key in owner.store else 0) if op == "exists" else None
                        for op, key in self.ops
                    ]

            return _Pipe()

    healthy = _HealthyRedis()
    healthy.store.add(f"{bl.TOKEN_BLACKLIST_PREFIX}jti-1")

    async def _get():
        return healthy

    monkeypatch.setattr(bl, "_raw_redis", _get)

    from types import SimpleNamespace

    def _decode(token):
        return SimpleNamespace(user_id=7, jti="jti-1", iat=1000)

    monkeypatch.setattr(auth_deps, "decode_access_token", _decode)
    with pytest.raises(AuthenticationRevokedError):
        await _resolve(user_session, recorder)
    # 正常路径无降级告警
    assert not any("降级" in ev for _, ev in recorder.events)


async def test_ws_handshake_keeps_fail_close(monkeypatch):
    """WS 握手 fail-close 不回归：黑名单查询失败原样上抛拒握手（D-8 不放宽 WS）。"""
    from novamind.core.auth import ws_auth as ws_mod

    async def _boom(jti, user_id, token_iat=None):
        raise bl.AuthBlacklistError("redis down")

    monkeypatch.setattr(ws_mod, "check_auth_blacklists", _boom)

    class _FakeWS:
        headers = {"sec-websocket-protocol": "bearer.token"}

    from types import SimpleNamespace

    def _decode(token):
        return SimpleNamespace(user_id=7, jti="jti-1", iat=1000)

    monkeypatch.setattr(ws_mod, "decode_access_token", _decode)

    # D-10 重排序后：DB 状态检查（get_auth_status）先行，桩需提供活跃用户
    # 让执行到达黑名单检查点——Redis 故障在那里原样上抛（fail-close 不回归）
    async def _get_auth_status(user_id):
        return {
            "id": user_id,
            "username": "u",
            "email": "u@example.com",
            "is_admin": False,
            "is_active": True,
            "status": 1,
        }

    resolver = SimpleNamespace(get_auth_status=_get_auth_status)
    with pytest.raises(bl.AuthBlacklistError):
        await ws_mod.ws_authenticate(_FakeWS(), resolver)
