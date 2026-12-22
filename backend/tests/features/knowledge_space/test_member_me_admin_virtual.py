"""D-14 回归：平台管理员调 GET /spaces/{id}/members/me 不得 500。

ensure_space_member 为平台 admin 构造的虚拟成员此前未设 created_at，
MemberResponse.model_validate（created_at 必填 datetime）抛 ValidationError
未捕获 → ASGI 500，admin 每次进空间页面必触发。修复后虚拟成员补齐
created_at/updated_at，且非成员普通用户 404 语义不回归。
"""
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from novamind.core.database.base import Base
from novamind.core.database.database import get_db
from novamind.core.middleware.base_exception_handler import register_module_exceptions
from novamind.features.knowledge_space.api import member_routes
from novamind.features.knowledge_space.api.dependencies import get_current_user_id
from novamind.features.knowledge_space.exceptions import (
    MemberNotFoundError,
    SpaceNotFoundError,
)
from novamind.features.knowledge_space.models.knowledge_space import (
    KnowledgeSpace,
    SpaceStatus,
    SpaceVisibility,
)
from novamind.features.knowledge_space.models.space_member import (
    SpaceMember,
    SpaceRole,
)
from novamind.features.user.models.role import Permission, Role, RolePermission
from novamind.features.user.models.user import User
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

SPACE_ID, ADMIN_ID, OUTSIDER_ID = 1, 13, 12
API = f"/api/v1/spaces/{SPACE_ID}/members/me"

_TEST_TABLES = [
    Role.__table__,
    Permission.__table__,
    RolePermission.__table__,
    User.__table__,
    KnowledgeSpace.__table__,
    SpaceMember.__table__,
]


@pytest_asyncio.fixture
async def ks_db():
    """SQLite 内存库，只建成员判定用到的表。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=_TEST_TABLES))
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


async def _add_space(session) -> None:
    session.add(KnowledgeSpace(
        id=SPACE_ID, name=f"space-{SPACE_ID}", owner_id=999,
        visibility=SpaceVisibility.PRIVATE, status=SpaceStatus.ACTIVE, config={},
    ))
    await session.commit()


async def _add_user(session, user_id: int, *, admin: bool) -> None:
    """建用户；admin=True 走 role.code='admin' 派生 is_admin。"""
    role_id = 1 if admin else 2
    session.add(Role(id=role_id, code="admin" if admin else "editor",
                     name="管理员" if admin else "编辑", is_system=True))
    session.add(User(
        id=user_id, username=f"u{user_id}", email=f"u{user_id}@e.com",
        password_hash="h", phone=None, status=1, role_id=role_id,
    ))
    await session.commit()


def _make_app(session: AsyncSession, user_id: int) -> FastAPI:
    """最小应用：真实成员闸门 + 真实 sqlite 会话，仅认证身份与 db 会话打桩。"""
    app = FastAPI()
    app.include_router(
        member_routes.router,
        prefix="/api/v1/spaces/{space_id}/members",
    )
    # 裸 FastAPI 不带模块异常处理器——手动注册（create_app 内由 startup 挂）
    register_module_exceptions(app, status_map={
        SpaceNotFoundError: 404,
        MemberNotFoundError: 404,
    })
    app.dependency_overrides[get_current_user_id] = lambda: user_id
    app.dependency_overrides[get_db] = lambda: session
    return app


async def test_admin_virtual_member_returns_200(ks_db):
    """正用例：平台 admin 非成员调 members/me 得 200，返回 ADMIN 身份行且时间字段可序列化。"""
    await _add_space(ks_db)
    await _add_user(ks_db, ADMIN_ID, admin=True)

    transport = ASGITransport(app=_make_app(ks_db, ADMIN_ID))
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.get(API)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["user_id"] == ADMIN_ID
    assert body["role"] == int(SpaceRole.ADMIN)
    assert body["space_id"] == SPACE_ID
    # 修复核心：虚拟成员的必填 datetime 字段已补齐且可序列化（此前 created_at 为 None 直接 500）
    assert body["created_at"]
    assert body["joined_at"]


async def test_non_member_normal_user_still_404(ks_db):
    """反用例：非成员普通用户调 members/me 仍 404（防御语义不回归）。"""
    await _add_space(ks_db)
    await _add_user(ks_db, OUTSIDER_ID, admin=False)

    transport = ASGITransport(app=_make_app(ks_db, OUTSIDER_ID))
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.get(API)

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "MEMBER_NOT_FOUND"
