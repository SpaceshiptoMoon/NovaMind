"""D-17 回归：WikiGenerationError 必须走业务异常通道（400 + 可操作文案，非 500）。

回归背景：wiki_ingest_service 曾自定义同名 ``WikiGenerationError(Exception)``——
与 exceptions.py 里继承 BaseAPIError、已在 status_map 注册 400 的正典类同名
不同体。wiki_tasks.resolve_llm_client（/lint/semantic 共用入口）抛的是前者 →
未被任何模块处理器捕获 → 500 裸崩溃（无 CORS 头），前端误报「网络异常」。
修复：删除重复类，wiki_ingest_service 统一 import 正典类。测试用生产注册
setup_knowledge_space_exception_handlers，保证端到端通道一致。
"""
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from novamind.core.database.base import Base
from novamind.core.database.database import get_db
from novamind.core.middleware.base_exception_handler import BaseAPIError
from novamind.features.knowledge_space.api import wiki_routes
from novamind.features.knowledge_space.api.dependencies import get_current_user_id
from novamind.features.knowledge_space.api.exception_handlers import (
    setup_knowledge_space_exception_handlers,
)
from novamind.features.knowledge_space.api.wiki_routes import router as wiki_router
from novamind.features.knowledge_space.exceptions import WikiGenerationError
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
from novamind.features.knowledge_space.tasks import wiki_tasks
from novamind.features.user.models.role import Permission, Role, RolePermission
from novamind.features.user.models.user import User
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

pytestmark = pytest.mark.unit
_async = pytest.mark.asyncio

SPACE_ID, KB_ID, EDITOR_ID, CREATOR_ID = 1, 2, 7, 10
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


async def _add_space(session) -> None:
    session.add(KnowledgeSpace(
        id=SPACE_ID, name=f"space-{SPACE_ID}", owner_id=CREATOR_ID,
        visibility=SpaceVisibility.PRIVATE, status=SpaceStatus.ACTIVE, config={},
    ))
    await session.commit()


async def _add_editor_member(session) -> None:
    session.add(SpaceMember(
        id=1, space_id=SPACE_ID, user_id=EDITOR_ID, role=SpaceRole.EDITOR,
        status=MemberStatus.ACTIVE,
    ))
    await session.commit()


async def _add_kb(session, wiki_config: dict | None) -> None:
    config = {"wiki": wiki_config} if wiki_config is not None else {}
    session.add(KnowledgeBase(
        id=KB_ID, space_id=SPACE_ID, name="kb", creator_id=CREATOR_ID, config=config,
    ))
    await session.commit()


def _make_app(session: AsyncSession) -> FastAPI:
    """最小应用：真实 EDITOR 闸门 + 生产异常注册器，仅认证身份与 db 会话打桩。"""
    app = FastAPI()
    app.include_router(
        wiki_router,
        prefix="/api/v1/spaces/{space_id}/knowledge-bases/{kb_id}/wiki",
    )
    setup_knowledge_space_exception_handlers(app)
    app.dependency_overrides[get_current_user_id] = lambda: EDITOR_ID
    app.dependency_overrides[get_db] = lambda: session
    return app


@_async
async def test_lint_semantic_missing_model_returns_400_not_500(ks_db):
    """正用例：EDITOR 调 /lint/semantic 且 KB 未配 wiki.llm.model → 400 + 中文文案。"""
    await _add_space(ks_db)
    await _add_editor_member(ks_db)
    await _add_kb(ks_db, wiki_config=None)  # 未配置 wiki 节

    transport = ASGITransport(app=_make_app(ks_db))
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.get(API)

    assert resp.status_code == 400, f"未配模型应走业务异常通道 400，实际 {resp.status_code}"
    body = resp.json()
    assert body["error"]["code"] == "WIKI_GENERATION_ERROR"
    assert "未配置 Wiki LLM 模型" in body["error"]["message"]


@_async
async def test_lint_semantic_with_stubbed_model_returns_200(ks_db, monkeypatch):
    """反用例不误伤：配置了模型（桩客户端）→ 200 正常出报告。"""
    from unittest.mock import AsyncMock

    await _add_space(ks_db)
    await _add_editor_member(ks_db)
    await _add_kb(ks_db, wiki_config={"llm": {"model": "stub-model"}})
    monkeypatch.setattr(wiki_routes, "resolve_llm_client", AsyncMock(return_value=object()))

    transport = ASGITransport(app=_make_app(ks_db))
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.get(API)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["sampled"] == 0
    assert body["issues"] == []


def test_single_class_identity_and_base_channel():
    """守卫：全仓只有一个 WikiGenerationError——wiki_tasks / wiki_ingest_service
    拿到的都是 exceptions.py 正典类且继承 BaseAPIError（防同名类漂移复发）。"""
    from novamind.features.knowledge_space.services.wiki_ingest_service import (
        WikiGenerationError as from_ingest,
    )

    assert wiki_tasks.WikiGenerationError is WikiGenerationError
    assert from_ingest is WikiGenerationError
    assert issubclass(WikiGenerationError, BaseAPIError)
    assert WikiGenerationError("x").message == "x"
