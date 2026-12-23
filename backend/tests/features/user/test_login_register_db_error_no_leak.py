"""登录/注册路径 DB 异常不得吞成 401/400 泄露完整 SQL（审计 D-2 回归）。

不变量：
1. SQLAlchemyError（含 OperationalError）在认证/注册路径原样上抛，完整语句与
   绑定参数只入日志，由全局 500 脱敏分支接管——响应体不含 SQL 片段；
2. 真正的凭证错误（查无此人/密码不符）保持 AuthenticationError → 401 语义，
   不被误伤；唯一性冲突 UserAlreadyExistsError 语义不变。

服务层用 SimpleNamespace + AsyncMock 伪造 repository（无需 DB）；app 层用最小
FastAPI + global_exception_handler，经 httpx ASGITransport 断言脱敏响应。
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from novamind.core.middleware.base_exception_handler import global_exception_handler
from novamind.features.user.exceptions import (
    AuthenticationError,
    UserAlreadyExistsError,
    UserCreationError,
)
from novamind.features.user.services.user_service import UserService
from pydantic import BaseModel
from sqlalchemy.exc import OperationalError, SQLAlchemyError

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def _no_login_throttle(monkeypatch):
    """登录节流桩：本文件聚焦 401/400/500 响应语义，不含节流行为。

    节流计数走真 Redis（get_raw_redis），键带 TTL 跨 pytest 运行残留——本机
    有 Redis 栈时，先前用例/运行累积的失败计数会把「凭证错误 401」毒化成
    节流拒绝（CI 无 Redis 走 fail-open 恒绿，本地全量跑才随机炸）。桩成
    Redis 不可达即节流 fail-open，与 CI 环境同语义；节流行为由其专项测试覆盖。
    """
    from novamind.core.auth import login_throttle

    async def _no_redis():
        return None

    monkeypatch.setattr(login_throttle, "get_raw_redis", _no_redis)

# 模拟泄露载荷：真实 SQLAlchemyError str() 会携带 [SQL: ...] 与绑定参数
_LEAK_STATEMENT = (
    "SELECT users.id, users.username, users.password_hash, users.role_id "
    "FROM users WHERE users.username = %(username_1)s"
)
_LEAK_PARAMS = {"username_1": "alice", "bind_secret": "super-secret-value"}


def _db_error() -> OperationalError:
    """构造消息内嵌完整 SQL 与绑定参数的 DB 异常（表锁窗口实测的等价形态）。"""
    return OperationalError(_LEAK_STATEMENT, _LEAK_PARAMS, Exception("lock wait timeout"))


def _svc(**repo_methods) -> UserService:
    """构造带假 repository 的 UserService，未指定的方法按需补充空实现。"""
    defaults = {
        "authenticate_user": AsyncMock(return_value=None),
        "get_user_by_username": AsyncMock(return_value=None),
        "get_user_by_email": AsyncMock(return_value=None),
        "get_user_by_phone": AsyncMock(return_value=None),
        "get_role_by_code": AsyncMock(return_value=SimpleNamespace(id=1)),
        "create_user": AsyncMock(return_value=SimpleNamespace(id=9)),
    }
    defaults.update(repo_methods)
    return UserService(SimpleNamespace(**defaults))


# ===== 服务层：DB 异常原样上抛，不吞成业务异常 =====


async def test_login_db_error_propagates_not_401():
    """login_user 遇 OperationalError 上抛 SQLAlchemyError，而非吞成 401。"""
    svc = _svc(authenticate_user=AsyncMock(side_effect=_db_error()))

    with pytest.raises(SQLAlchemyError) as exc_info:
        await svc.login_user("alice", "pw", ip_address="127.0.0.1")

    assert "SELECT" in str(exc_info.value)  # 完整信息保留在异常内（入日志用）


async def test_authenticate_db_error_propagates_not_401():
    """authenticate_user 同型 catch-all 同样放行 DB 异常。"""
    svc = _svc(authenticate_user=AsyncMock(side_effect=_db_error()))

    with pytest.raises(SQLAlchemyError):
        await svc.authenticate_user("alice", "pw")


async def test_register_uniqueness_check_db_error_propagates():
    """注册唯一性检查（check_user_exists）遇 DB 异常上抛，不包成 400。"""
    svc = _svc(get_user_by_username=AsyncMock(side_effect=_db_error()))

    with pytest.raises(SQLAlchemyError):
        await svc.create_user("alice", "alice@t.com", "Password123!")


async def test_register_insert_db_error_propagates():
    """注册插入（repo.create_user）遇 DB 异常上抛，不包成 UserCreationError。"""
    svc = _svc(create_user=AsyncMock(side_effect=_db_error()))

    with pytest.raises(SQLAlchemyError):
        await svc.create_user("alice", "alice@t.com", "Password123!")


# ===== 服务层反例：真凭证错误与非 DB 业务错误语义不变 =====


async def test_wrong_credentials_still_401_semantics():
    """查无此人仍是 AuthenticationError（401 语义），消息不含 SQL。"""
    svc = _svc(authenticate_user=AsyncMock(return_value=None))

    with pytest.raises(AuthenticationError) as exc_info:
        await svc.login_user("alice", "wrong-pw")

    assert "SELECT" not in str(exc_info.value)
    assert "用户名或密码错误" in str(exc_info.value)


async def test_duplicate_username_still_conflict_error():
    """用户名已存在仍是 UserAlreadyExistsError，不被 DB 分支误伤。"""
    existing = SimpleNamespace(id=5, username="alice")
    svc = _svc(get_user_by_username=AsyncMock(return_value=existing))

    with pytest.raises(UserAlreadyExistsError):
        await svc.create_user("alice", "alice@t.com", "Password123!")


async def test_non_db_register_error_still_wrapped_400():
    """非 DB 的注册失败（角色缺失）仍包成 UserCreationError（400 语义）。"""
    svc = _svc(get_role_by_code=AsyncMock(return_value=None))

    with pytest.raises(UserCreationError):
        await svc.create_user("alice", "alice@t.com", "Password123!")


# ===== app 层：全局 500 脱敏分支接管，响应体不含 SQL =====


class _LoginBody(BaseModel):
    username: str
    password: str


def _make_app(svc: UserService) -> FastAPI:
    """最小 app：登录/注册路由 + 异常处理器（映射对齐 user feature status_map）。"""
    from novamind.core.middleware.base_exception_handler import create_error_handler
    from novamind.features.user.exceptions import AuthenticationError

    app = FastAPI()
    # 对齐 features/user/api/exception_handlers.py：AuthenticationError → 401
    app.add_exception_handler(
        AuthenticationError, create_error_handler(401, "AuthenticationError 异常")
    )

    @app.post("/api/v1/users/login")
    async def login(body: _LoginBody):
        return await svc.login_user(body.username, body.password)

    @app.post("/api/v1/users/register")
    async def register(body: _LoginBody):
        return await svc.register_user(body.username, f"{body.username}@t.com", body.password)

    app.add_exception_handler(Exception, global_exception_handler)
    return app


async def _post(app: FastAPI, path: str):
    # raise_app_exceptions=False：ServerErrorMiddleware 生成 500 响应后会 re-raise，
    # 关闭透传才能断言真实送达客户端的响应体
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(path, json={"username": "alice", "password": "pw"})


async def test_login_db_error_response_is_sanitized_500():
    """登录 DB 异常 → 500 脱敏响应体，不含 SQL/绑定参数（N-04 接管）。"""
    svc = _svc(authenticate_user=AsyncMock(side_effect=_db_error()))
    resp = await _post(_make_app(svc), "/api/v1/users/login")

    assert resp.status_code == 500
    assert "SELECT" not in resp.text
    assert "super-secret-value" not in resp.text
    assert "服务器内部错误" in resp.text


async def test_register_db_error_response_is_sanitized_500():
    """注册 DB 异常 → 500 脱敏响应体，不含 SQL。"""
    svc = _svc(get_user_by_username=AsyncMock(side_effect=_db_error()))
    resp = await _post(_make_app(svc), "/api/v1/users/register")

    assert resp.status_code == 500
    assert "SELECT" not in resp.text
    assert "服务器内部错误" in resp.text


async def test_wrong_credentials_response_still_401():
    """凭证错误 → 401 语义保留（正文中不含 SQL）。"""
    svc = _svc(authenticate_user=AsyncMock(return_value=None))
    resp = await _post(_make_app(svc), "/api/v1/users/login")

    assert resp.status_code == 401
    assert "用户名或密码错误" in resp.text
