"""Wiki 语义质检路由门控回归（审计遗留①）：GET /lint/semantic 收权 EDITOR。

语义质检以 KB 创建者凭证调用 LLM（消耗真实配额），故虽是读形态的 GET 也必须
走 validate_space_editor：VIEWER 成员拒 403、非成员访客拒 404（可见性红利不放行）、
EDITOR 放行 200 且 LLM 客户端按 kb.creator_id 解析（配额归属创建者）。
正反两用例原则：每个拒绝档都验证 LLM 未被触发（零配额消耗）。
"""
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from novamind.core.database.base import Base
from novamind.core.database.database import get_db
from novamind.core.middleware.base_exception_handler import register_module_exceptions
from novamind.features.knowledge_space.api import wiki_routes
from novamind.features.knowledge_space.api.dependencies import get_current_user_id
from novamind.features.knowledge_space.api.wiki_routes import router as wiki_router
from novamind.features.knowledge_space.exceptions import (
    KnowledgeBaseNotFoundError,
    MemberNotFoundError,
    SpaceAccessDeniedError,
    SpaceNotFoundError,
    WikiGenerationError,
)
from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBase
from novamind.features.knowledge_space.models.knowledge_space import (
    KnowledgeSpace,
    SpaceStatus,
    SpaceVisibility,
)
from novamind.features.knowledge_space.models.space_member import (
    MemberStatus,
    SpaceMember,
    SpaceRole,
)
from novamind.features.knowledge_space.models.wiki import WikiPage
from novamind.features.user.models.role import Permission, Role, RolePermission
from novamind.features.user.models.user import User
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

SPACE_ID, KB_ID, EDITOR_ID, OUTSIDER_ID, CREATOR_ID = 1, 2, 7, 12, 10
API = f"/api/v1/spaces/{SPACE_ID}/knowledge-bases/{KB_ID}/wiki/lint/semantic"

_TEST_TABLES = [
    Role.__table__,
    Permission.__table__,
    RolePermission.__table__,
    User.__table__,
    KnowledgeSpace.__table__,
    SpaceMember.__table__,
    KnowledgeBase.__table__,
    WikiPage.__table__,
]


@pytest_asyncio.fixture
async def ks_db():
    """SQLite 内存库，只建闸门判定与路由主体用到的表。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=_TEST_TABLES))
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


async def _add_space(
    session,
    visibility: SpaceVisibility = SpaceVisibility.PRIVATE,
) -> None:
    session.add(KnowledgeSpace(
        id=SPACE_ID, name=f"space-{SPACE_ID}", owner_id=CREATOR_ID,
        visibility=visibility, status=SpaceStatus.ACTIVE, config={},
    ))
    await session.commit()


_MEMBER_SEQ = 0


async def _add_member(session, user_id: int, role: SpaceRole) -> None:
    global _MEMBER_SEQ
    _MEMBER_SEQ += 1
    session.add(SpaceMember(
        id=_MEMBER_SEQ,  # SQLite 下 BigInteger 主键不自动分配，用序列号防撞
        space_id=SPACE_ID, user_id=user_id, role=role, status=MemberStatus.ACTIVE,
    ))
    await session.commit()


async def _add_kb(session) -> None:
    session.add(KnowledgeBase(
        id=KB_ID, space_id=SPACE_ID, name="kb", creator_id=CREATOR_ID,
        config={"wiki": {"llm": {"model": "stub-model"}}},
    ))
    await session.commit()


def _patch_resolver(monkeypatch) -> AsyncMock:
    """把 wiki_routes 模块面的 resolve_llm_client 换成桩（质检需要 LLM，单测不真调）。"""
    mock = AsyncMock(return_value=object())
    monkeypatch.setattr(wiki_routes, "resolve_llm_client", mock)
    return mock


def _make_app(session: AsyncSession, user_id: int) -> FastAPI:
    """最小应用：真实 EDITOR 闸门 + 真实 sqlite 会话，仅认证身份与 db 会话打桩。"""
    app = FastAPI()
    app.include_router(
        wiki_router,
        prefix="/api/v1/spaces/{space_id}/knowledge-bases/{kb_id}/wiki",
    )
    # 裸 FastAPI 不带模块异常处理器——手动注册权限族错误码（create_app 内由 startup 挂）
    register_module_exceptions(app, status_map={
        SpaceNotFoundError: 404,
        SpaceAccessDeniedError: 403,
        MemberNotFoundError: 404,
        KnowledgeBaseNotFoundError: 404,
        WikiGenerationError: 400,
    })
    app.dependency_overrides[get_current_user_id] = lambda: user_id
    app.dependency_overrides[get_db] = lambda: session
    return app


async def test_semantic_lint_rejects_viewer(ks_db, monkeypatch):
    """反用例：VIEWER 成员调语义质检拒 403，且 LLM 桩零调用（不消耗创建者配额）。"""
    await _add_space(ks_db)
    await _add_member(ks_db, EDITOR_ID, SpaceRole.VIEWER)
    await _add_kb(ks_db)
    mock = _patch_resolver(monkeypatch)

    transport = ASGITransport(app=_make_app(ks_db, EDITOR_ID))
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.get(API)

    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "SPACE_ACCESS_DENIED"
    assert mock.await_count == 0, "VIEWER 不得触发任何 LLM 调用"


async def test_semantic_lint_rejects_public_visitor(ks_db, monkeypatch):
    """反用例：PUBLIC 空间非成员（访客）拒 404——读可见性红利不再放行质检。"""
    await _add_space(ks_db, visibility=SpaceVisibility.PUBLIC)
    await _add_kb(ks_db)
    mock = _patch_resolver(monkeypatch)

    transport = ASGITransport(app=_make_app(ks_db, OUTSIDER_ID))
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.get(API)

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "MEMBER_NOT_FOUND"
    assert mock.await_count == 0, "访客不得触发任何 LLM 调用"


async def test_semantic_lint_accepts_editor_and_charges_creator(ks_db, monkeypatch):
    """正用例：EDITOR 放行 200，且 LLM 凭证按 KB 创建者解析（配额归属不变）。"""
    await _add_space(ks_db)
    await _add_member(ks_db, EDITOR_ID, SpaceRole.EDITOR)
    await _add_kb(ks_db)
    mock = _patch_resolver(monkeypatch)

    transport = ASGITransport(app=_make_app(ks_db, EDITOR_ID))
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.get(API)

    assert resp.status_code == 200
    body = resp.json()
    assert body["sampled"] == 0  # 空库：零抽样零问题
    assert body["issues"] == []
    assert mock.await_count == 1
    assert mock.call_args.args[2] == CREATOR_ID, "LLM 凭证必须归属 KB 创建者"
