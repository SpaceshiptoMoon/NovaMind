"""用户查询/管理路径 DB 异常不得吞成 400 泄露 SQL，业务异常语义保持（D-2 同型治理回归）。

覆盖 user_service 四处同型 catch-all（get_user_by_username/get_users/
toggle_user_status/soft_delete_user）与 create_user 业务拒绝二次包装的消除。

不变量：
1. SQLAlchemyError 在上述四方法原样上抛——str(e) 含完整 SQL/绑定参数，包进
   UserOperationError 会经 400 响应直出泄露面；上抛后由全局 500 脱敏分支接管；
2. 非 DB 的普通异常仍包成 UserOperationError（400 语义不回退）；
3. UserError 业务异常（超管守卫等）保持原样穿透，不被 DB 分支误伤；
4. create_user 的 UserCreationError（角色不存在）显式重抛，消息不再被
   catch-all 二次包装加「创建用户失败」前缀。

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
    PermissionDeniedError,
    UserCreationError,
    UserOperationError,
)
from novamind.features.user.services.user_service import UserService
from sqlalchemy.exc import OperationalError, SQLAlchemyError

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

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
        "get_user_by_username": AsyncMock(return_value=None),
        "get_users": AsyncMock(return_value=[]),
        "get_user_by_id": AsyncMock(
            return_value=SimpleNamespace(id=5, username="alice", is_super_admin=False)
        ),
        "get_user_by_email": AsyncMock(return_value=None),
        "get_user_by_phone": AsyncMock(return_value=None),
        "get_role_by_code": AsyncMock(return_value=SimpleNamespace(id=1)),
        "create_user": AsyncMock(return_value=SimpleNamespace(id=9)),
        "toggle_user_status": AsyncMock(return_value=(True, 0)),
        "soft_delete": AsyncMock(return_value=True),
    }
    defaults.update(repo_methods)
    return UserService(SimpleNamespace(**defaults))


# ===== 正例：四处 catch-all 的 DB 异常原样上抛，不吞成 UserOperationError =====


async def test_get_user_by_username_db_error_propagates():
    """按用户名查询遇 OperationalError 上抛 SQLAlchemyError，不包成 400。"""
    svc = _svc(get_user_by_username=AsyncMock(side_effect=_db_error()))

    with pytest.raises(SQLAlchemyError) as exc_info:
        await svc.get_user_by_username("alice")

    assert "SELECT" in str(exc_info.value)  # 完整信息保留在异常内（入日志用）


async def test_get_users_db_error_propagates():
    """用户列表查询遇 DB 异常上抛，不包成 UserOperationError。"""
    svc = _svc(get_users=AsyncMock(side_effect=_db_error()))

    with pytest.raises(SQLAlchemyError):
        await svc.get_users(skip=0, limit=100)


async def test_toggle_user_status_db_error_propagates():
    """状态切换的目标查询遇 DB 异常上抛，不包成 UserOperationError。"""
    svc = _svc(get_user_by_id=AsyncMock(side_effect=_db_error()))

    with pytest.raises(SQLAlchemyError):
        await svc.toggle_user_status(5)


async def test_soft_delete_user_db_error_propagates():
    """软删除的删库操作遇 DB 异常上抛，不包成 UserOperationError。"""
    svc = _svc(soft_delete=AsyncMock(side_effect=_db_error()))

    with pytest.raises(SQLAlchemyError):
        await svc.soft_delete_user(5)


# ===== 反例：非 DB 异常仍包成 UserOperationError（400 语义不回退） =====


async def test_get_user_by_username_non_db_error_still_wrapped():
    """非 DB 异常仍包成 UserOperationError，消息前缀语义不变。"""
    svc = _svc(get_user_by_username=AsyncMock(side_effect=RuntimeError("boom")))

    with pytest.raises(UserOperationError) as exc_info:
        await svc.get_user_by_username("alice")

    assert str(exc_info.value) == "获取用户失败: boom"


async def test_get_users_non_db_error_still_wrapped():
    """列表查询的非 DB 异常仍包成 UserOperationError。"""
    svc = _svc(get_users=AsyncMock(side_effect=RuntimeError("boom")))

    with pytest.raises(UserOperationError) as exc_info:
        await svc.get_users()

    assert str(exc_info.value) == "获取用户列表失败: boom"


async def test_toggle_user_status_non_db_error_still_wrapped():
    """状态切换的非 DB 异常仍包成 UserOperationError。"""
    svc = _svc(toggle_user_status=AsyncMock(side_effect=RuntimeError("boom")))

    with pytest.raises(UserOperationError) as exc_info:
        await svc.toggle_user_status(5)

    assert str(exc_info.value) == "切换用户状态失败: boom"


async def test_soft_delete_user_non_db_error_still_wrapped():
    """软删除的非 DB 异常仍包成 UserOperationError。"""
    svc = _svc(soft_delete=AsyncMock(side_effect=RuntimeError("boom")))

    with pytest.raises(UserOperationError) as exc_info:
        await svc.soft_delete_user(5)

    assert str(exc_info.value) == "软删除用户失败: boom"


# ===== 反例：UserError 业务异常保持穿透，不被 DB 分支误伤 =====


async def test_toggle_user_status_super_admin_guard_passthrough():
    """超管守卫的 PermissionDeniedError 原样穿透（403 语义），不被包装。"""
    svc = _svc(
        get_user_by_id=AsyncMock(
            return_value=SimpleNamespace(id=1, username="root", is_super_admin=True)
        )
    )

    with pytest.raises(PermissionDeniedError):
        await svc.toggle_user_status(1)


async def test_soft_delete_user_super_admin_guard_passthrough():
    """软删除的超管守卫同样原样穿透。"""
    svc = _svc(
        get_user_by_id=AsyncMock(
            return_value=SimpleNamespace(id=1, username="root", is_super_admin=True)
        )
    )

    with pytest.raises(PermissionDeniedError):
        await svc.soft_delete_user(1)


# ===== create_user：业务拒绝不再被二次包装 =====


async def test_create_user_missing_role_no_double_wrap():
    """角色不存在是精确业务拒绝，消息不再被 catch-all 加「创建用户失败」前缀。"""
    svc = _svc(get_role_by_code=AsyncMock(return_value=None))

    with pytest.raises(UserCreationError) as exc_info:
        await svc.create_user("alice", "alice@t.com", "Password123!")

    assert str(exc_info.value) == "角色 viewer 不存在"
    assert "创建用户失败" not in str(exc_info.value)


async def test_create_user_non_db_error_still_single_prefix():
    """非 DB 异常仍包成 UserCreationError 且仅一层前缀（catch-all 语义保留）。"""
    svc = _svc(create_user=AsyncMock(side_effect=RuntimeError("boom")))

    with pytest.raises(UserCreationError) as exc_info:
        await svc.create_user("alice", "alice@t.com", "Password123!")

    assert str(exc_info.value) == "创建用户失败: boom"


# ===== app 层：全局 500 脱敏分支接管，响应体不含 SQL =====


def _make_app(svc: UserService) -> FastAPI:
    """最小 app：用户列表路由 + 异常处理器（映射对齐 user feature status_map）。"""
    from novamind.core.middleware.base_exception_handler import create_error_handler

    app = FastAPI()
    # 对齐 features/user/api/exception_handlers.py：UserOperationError → 400
    app.add_exception_handler(
        UserOperationError, create_error_handler(400, "UserOperationError 异常")
    )

    @app.get("/api/v1/users")
    async def list_users(skip: int = 0, limit: int = 100):
        return await svc.get_users(skip, limit)

    app.add_exception_handler(Exception, global_exception_handler)
    return app


async def _get(app: FastAPI, path: str):
    # raise_app_exceptions=False：ServerErrorMiddleware 生成 500 响应后会 re-raise，
    # 关闭透传才能断言真实送达客户端的响应体
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


async def test_get_users_db_error_response_is_sanitized_500():
    """列表查询 DB 异常 → 500 脱敏响应体，不含 SQL/绑定参数（N-04 接管）。"""
    svc = _svc(get_users=AsyncMock(side_effect=_db_error()))
    resp = await _get(_make_app(svc), "/api/v1/users")

    assert resp.status_code == 500
    assert "SELECT" not in resp.text
    assert "super-secret-value" not in resp.text
    assert "服务器内部错误" in resp.text


async def test_get_users_non_db_error_response_still_400():
    """非 DB 异常 → 400 业务语义保留，消息不含 SQL。"""
    svc = _svc(get_users=AsyncMock(side_effect=RuntimeError("boom")))
    resp = await _get(_make_app(svc), "/api/v1/users")

    assert resp.status_code == 400
    assert "获取用户列表失败: boom" in resp.text
    assert "SELECT" not in resp.text
