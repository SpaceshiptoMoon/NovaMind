"""PUT /users/{id} 改密凭证确认（M-04）回归测试。

不变量：
1. 非管理员经本接口修改密码必须提供并验证 old_password（被盗 access token
   不得改密锁出原主人）；
2. 管理员重置他人密码、启动期 YAML 重置（allow_super_admin_reset）不受影响；
3. 只改非密码字段不需要 old_password；
4. 路由层把 operator_is_admin 接进 service（401 语义）。
"""
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from novamind.features.user.schemas.user_schema import UserUpdate

pytestmark = pytest.mark.unit


async def _seed_user(tmp_db, username: str, password: str):
    """造一个带角色的普通用户（SQLite 手动分配自增 ID）。"""
    from novamind.core.auth.hashing import get_password_hash_async
    from novamind.features.user.models.role import Role
    from novamind.features.user.models.user import User, UserStatus
    from sqlalchemy import func, select

    next_role_id = (await tmp_db.execute(select(func.max(Role.id)))).scalar() or 0
    role = Role(id=next_role_id + 1, code="viewer", name="普通用户", is_system=True)
    tmp_db.add(role)
    await tmp_db.flush()

    next_uid = (await tmp_db.execute(select(func.max(User.id)))).scalar() or 0
    user = User(
        id=next_uid + 1,
        username=username,
        email=f"{username}@t.com",
        password_hash=await get_password_hash_async(password),
        role_id=role.id,
        status=UserStatus.ACTIVE,
    )
    tmp_db.add(user)
    await tmp_db.flush()
    return user


@pytest.fixture(autouse=True)
def _stub_revoke(monkeypatch):
    """吊销入口不触 Redis（改密副作用在服务层单测中不验证）。"""

    async def _noop(user_id):
        return 0

    monkeypatch.setattr(
        "novamind.features.user.services.user_service.AuthService.revoke_all_user_sessions",
        staticmethod(_noop),
    )


def _svc(tmp_db):
    from novamind.features.user.repository.user_repository import UserRepository
    from novamind.features.user.services.user_service import UserService

    return UserService(UserRepository(tmp_db))


# ==================== Service 层 ====================


@pytest.mark.asyncio
async def test_non_admin_with_correct_old_password_succeeds(tmp_db):
    """正例：非管理员带正确 old_password 改密成功。"""
    from novamind.core.auth.hashing import verify_password_async
    from novamind.features.user.models.user import User

    user = await _seed_user(tmp_db, "selfchg", "Old@1234")
    svc = _svc(tmp_db)

    updated = await svc.update_user(
        user.id,
        UserUpdate(password="New@5678", old_password="Old@1234"),
        operator_id=user.id,
        operator_is_admin=False,
    )

    assert updated is not None
    refreshed = await tmp_db.get(User, user.id)
    assert await verify_password_async("New@5678", refreshed.password_hash)


@pytest.mark.asyncio
async def test_non_admin_without_old_password_rejected(tmp_db):
    """反例：缺 old_password → AuthenticationError（401 语义）。"""
    from novamind.features.user.exceptions import AuthenticationError

    user = await _seed_user(tmp_db, "noold", "Old@1234")
    svc = _svc(tmp_db)

    with pytest.raises(AuthenticationError) as exc_info:
        await svc.update_user(
            user.id,
            UserUpdate(password="New@5678"),
            operator_id=user.id,
            operator_is_admin=False,
        )
    assert "当前密码" in str(exc_info.value)


@pytest.mark.asyncio
async def test_non_admin_with_wrong_old_password_rejected(tmp_db):
    """反例：错 old_password → AuthenticationError。"""
    from novamind.features.user.exceptions import AuthenticationError

    user = await _seed_user(tmp_db, "badold", "Old@1234")
    svc = _svc(tmp_db)

    with pytest.raises(AuthenticationError) as exc_info:
        await svc.update_user(
            user.id,
            UserUpdate(password="New@5678", old_password="Wrong@999"),
            operator_id=user.id,
            operator_is_admin=False,
        )
    assert "当前密码错误" in str(exc_info.value)


@pytest.mark.asyncio
async def test_admin_reset_without_old_password_succeeds(tmp_db):
    """不误伤：管理员不带 old_password 重置他人密码仍成功。"""
    from novamind.core.auth.hashing import verify_password_async
    from novamind.features.user.models.user import User

    target = await _seed_user(tmp_db, "victim", "Old@1234")
    svc = _svc(tmp_db)

    updated = await svc.update_user(
        target.id,
        UserUpdate(password="Admin@Set9"),
        operator_id=999,
        operator_is_admin=True,
    )

    assert updated is not None
    refreshed = await tmp_db.get(User, target.id)
    assert await verify_password_async("Admin@Set9", refreshed.password_hash)


@pytest.mark.asyncio
async def test_startup_super_admin_reset_succeeds(tmp_db):
    """不误伤：启动期 YAML 重置（allow_super_admin_reset）无需 old_password。"""
    from novamind.core.auth.hashing import verify_password_async
    from novamind.features.user.models.role import Role
    from novamind.features.user.models.user import User
    from sqlalchemy import func, select

    # 超管（is_super_admin=True）：启动期重置通道的目标
    next_role_id = (await tmp_db.execute(select(func.max(Role.id)))).scalar() or 0
    role = Role(id=next_role_id + 1, code="viewer", name="普通用户", is_system=True)
    tmp_db.add(role)
    await tmp_db.flush()
    next_uid = (await tmp_db.execute(select(func.max(User.id)))).scalar() or 0
    sa = User(
        id=next_uid + 1,
        username="root",
        email="root@t.com",
        password_hash="x",
        role_id=role.id,
        is_super_admin=True,
    )
    tmp_db.add(sa)
    await tmp_db.flush()

    svc = _svc(tmp_db)
    updated = await svc.update_user(
        sa.id,
        UserUpdate(password="YamlReset@123x"),
        allow_super_admin_reset=True,
    )

    assert updated is not None
    refreshed = await tmp_db.get(User, sa.id)
    assert await verify_password_async("YamlReset@123x", refreshed.password_hash)


@pytest.mark.asyncio
async def test_non_password_fields_need_no_old_password(tmp_db):
    """不误伤：只改非密码字段不需要 old_password。"""
    user = await _seed_user(tmp_db, "profchg", "Old@1234")
    svc = _svc(tmp_db)

    updated = await svc.update_user(
        user.id,
        UserUpdate(email="newmail@t.com"),
        operator_id=user.id,
        operator_is_admin=False,
    )

    assert updated.email == "newmail@t.com"


# ==================== 路由层接线（operator_is_admin 传递 + 401 语义）====================


def _make_route_app(operator: dict, service) -> FastAPI:
    """最小 app：user_routes 的 PUT /users/{id} + 假认证/假 service。"""
    from novamind.core.auth import require_active_user
    from novamind.core.middleware.base_exception_handler import (
        BaseAPIError,
        global_exception_handler,
    )
    from novamind.features.user.api import user_routes
    from novamind.features.user.api.dependencies import get_user_service

    app = FastAPI()
    # 挂载前缀对齐 manifest：/api/v1/user
    app.include_router(user_routes.router, prefix="/api/v1/user")
    app.add_exception_handler(BaseAPIError, global_exception_handler)
    app.dependency_overrides[require_active_user] = lambda: operator
    app.dependency_overrides[get_user_service] = lambda: service
    return app


class _RecordingService:
    """记录 update_user 调用参数的假 service（返回满足 UserResponse 序列化的对象）。"""

    def __init__(self):
        self.calls = []

    async def update_user(self, user_id, user_update, *, operator_id=None, operator_is_admin=False):
        from datetime import datetime
        from types import SimpleNamespace

        self.calls.append(
            {"user_id": user_id, "operator_id": operator_id, "operator_is_admin": operator_is_admin}
        )
        return SimpleNamespace(
            id=user_id,
            username="u",
            email="u@t.com",
            phone=None,
            role=None,
            is_super_admin=False,
            status=1,
            last_login_at=None,
            created_at=datetime.now(),
            updated_at=None,
        )


@pytest.mark.asyncio
async def test_route_passes_operator_is_admin_false():
    """路由把非管理员操作者标记传进 service（守卫生效的前提）。"""
    svc = _RecordingService()
    app = _make_route_app({"id": 7, "is_admin": False}, svc)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.put(
            "/api/v1/user/users/7",
            json={"password": "New@5678"},
        )
    assert resp.status_code == 200
    assert svc.calls[0]["operator_is_admin"] is False
    assert svc.calls[0]["operator_id"] == 7


@pytest.mark.asyncio
async def test_route_passes_operator_is_admin_true():
    """路由把管理员操作者标记传进 service（重置他人免验旧密的前提）。"""
    svc = _RecordingService()
    app = _make_route_app({"id": 1, "is_admin": True}, svc)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.put(
            "/api/v1/user/users/7",
            json={"password": "Admin@Set9"},
        )
    assert resp.status_code == 200
    assert svc.calls[0]["operator_is_admin"] is True
