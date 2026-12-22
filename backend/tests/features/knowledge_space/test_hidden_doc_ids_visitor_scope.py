"""hidden_doc_ids 访客口径回归（2026-12 产品决策）：访客限制集 = 全空间成员并集。

修复前：文档级隐藏清单只作用于显式成员，公开/团队空间访客不受约束，仍可见
隐藏篇全文。修复后：无成员行的访客（平台管理员豁免）受该空间全部 ACTIVE
成员 hidden_doc_ids 并集约束——「任一成员被隐藏的文档，访客一律不可见」。

用例分层：
- 单元层：并集口径 / 无隐藏不误伤 / 成员互不干扰 / 平台管理员豁免 /
  挂起成员不入并集 / fail-closed 不回归 / 全局检索 map 访客并集。
- 路由层（真实 document 路由 + sqlite）：访客列表排除 + 详情 404；
  显式成员与 owner 视角不回归。
"""
import asyncio

import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from novamind.core.database.base import Base
from novamind.core.database.database import get_db
from novamind.core.middleware.base_exception_handler import register_module_exceptions
from novamind.features.knowledge_space.api.dependencies import (
    get_current_user_id,
    get_document_query_service,
)
from novamind.features.knowledge_space.api.document_routes import (
    router as document_router,
)
from novamind.features.knowledge_space.exceptions import (
    DocumentNotFoundError,
    KnowledgeBaseNotFoundError,
    MemberNotFoundError,
    SpaceAccessDeniedError,
    SpaceNotFoundError,
)
from novamind.features.knowledge_space.models.document import Document
from novamind.features.knowledge_space.models.document_task import DocumentTask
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
from novamind.features.knowledge_space.services.document_permission_filter import (
    apply_document_permission_filter,
    get_hidden_doc_ids_map,
    get_hidden_doc_ids_strict,
)
from novamind.features.knowledge_space.services.document_query_service import (
    DocumentQueryService,
)
from novamind.features.user.models.role import Permission, Role, RolePermission
from novamind.features.user.models.user import User
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

SPACE_ID, KB_ID = 1, 2
OWNER_ID, VISITOR_ID, ADMIN_UID = 10, 20, 13
MEMBER_A_ID, MEMBER_B_ID = 31, 32  # 显式成员 A（设隐藏）/ B（不设）
DOC_VISIBLE_ID, DOC_HIDDEN_ID = 101, 102

_TEST_TABLES = [
    Role.__table__,
    Permission.__table__,
    RolePermission.__table__,
    User.__table__,
    KnowledgeSpace.__table__,
    SpaceMember.__table__,
    KnowledgeBase.__table__,
    Document.__table__,
    DocumentTask.__table__,
]


@pytest_asyncio.fixture
async def ks_db():
    """SQLite 内存库，只建访客口径判定与路由主体用到的表。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=_TEST_TABLES))
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


async def _add_space(
    session,
    visibility: SpaceVisibility = SpaceVisibility.PUBLIC,
) -> None:
    session.add(KnowledgeSpace(
        id=SPACE_ID, name=f"space-{SPACE_ID}", owner_id=OWNER_ID,
        visibility=visibility, status=SpaceStatus.ACTIVE, config={},
    ))
    await session.commit()


_MEMBER_SEQ = 0


async def _add_member(
    session,
    user_id: int,
    role: SpaceRole = SpaceRole.VIEWER,
    custom_permissions: dict | None = None,
    status: MemberStatus = MemberStatus.ACTIVE,
    space_id: int = SPACE_ID,
) -> None:
    global _MEMBER_SEQ
    _MEMBER_SEQ += 1
    session.add(SpaceMember(
        id=_MEMBER_SEQ,  # SQLite 下 BigInteger 主键不自动分配，用序列号防撞
        space_id=space_id, user_id=user_id, role=role, status=status,
        custom_permissions=custom_permissions,
    ))
    await session.commit()


async def _add_platform_admin(session, user_id: int = ADMIN_UID) -> None:
    """建平台管理员账号（role.code='admin'，无空间成员行=虚拟 ADMIN）。"""
    session.add(Role(id=1, code="admin", name="管理员", is_system=True))
    session.add(Role(id=2, code="viewer", name="普通用户", is_system=True))
    session.add(User(
        id=user_id, username="adminx", email="a@e.com",
        password_hash="h", status=1, role_id=1,
    ))
    await session.commit()


async def _add_kb(session) -> None:
    session.add(KnowledgeBase(
        id=KB_ID, space_id=SPACE_ID, name="kb", creator_id=OWNER_ID, config={},
    ))
    await session.commit()


async def _add_doc(session, doc_id: int, filename: str) -> None:
    session.add(Document(
        id=doc_id, space_id=SPACE_ID, kb_id=KB_ID, uploader_id=OWNER_ID,
        filename=filename, file_type="txt", file_size=10,
        file_hash=f"hash-{doc_id}", storage={},
    ))
    await session.commit()


def _hidden(_doc_ids: list[int]) -> dict:
    return {"documents": {"hidden_doc_ids": _doc_ids}}


async def _in_new_request(coro):
    """独立 task 中执行：隔离 contextvars 请求级缓存。"""
    return await asyncio.create_task(coro)


# ========== 单元层：访客并集口径 ==========


async def test_visitor_hidden_union_of_all_members(ks_db):
    """核心修复点：访客清单 = 全部 ACTIVE 成员 hidden_doc_ids 并集（升序）。"""
    await _add_space(ks_db)
    await _add_member(ks_db, MEMBER_A_ID, SpaceRole.VIEWER, _hidden([7, 3]))
    await _add_member(ks_db, MEMBER_B_ID, SpaceRole.EDITOR, _hidden([5]))

    union = await get_hidden_doc_ids_strict(ks_db, space_id=SPACE_ID, user_id=VISITOR_ID)
    assert union == [3, 5, 7], "访客应见全体成员隐藏集并集（任一隐藏即不可见）"


async def test_visitor_all_visible_when_no_member_sets_hidden(ks_db):
    """反用例（不误伤）：成员存在但无人设 hidden → 访客全可见。"""
    await _add_space(ks_db)
    await _add_member(ks_db, MEMBER_A_ID, SpaceRole.VIEWER)
    await _add_member(ks_db, MEMBER_B_ID, SpaceRole.EDITOR, custom_permissions={"documents": {}})

    union = await get_hidden_doc_ids_strict(ks_db, space_id=SPACE_ID, user_id=VISITOR_ID)
    assert union == []


async def test_member_lists_isolated_from_each_other(ks_db):
    """反用例（互不干扰）：A 隐藏 X 不影响 B（显式成员）可见 X。"""
    await _add_space(ks_db)
    await _add_member(ks_db, MEMBER_A_ID, SpaceRole.VIEWER, _hidden([42]))
    await _add_member(ks_db, MEMBER_B_ID, SpaceRole.VIEWER)

    own_a = await get_hidden_doc_ids_strict(ks_db, space_id=SPACE_ID, user_id=MEMBER_A_ID)
    own_b = await get_hidden_doc_ids_strict(ks_db, space_id=SPACE_ID, user_id=MEMBER_B_ID)
    assert own_a == [42]
    assert own_b == [], "显式成员 B 不吃访客并集，A 的隐藏集不外溢"


async def test_platform_admin_exempt_from_visitor_union(ks_db):
    """零改动要求：平台管理员（无成员行虚拟 ADMIN）不吃访客并集，保持全见。"""
    await _add_space(ks_db)
    await _add_platform_admin(ks_db)
    await _add_member(ks_db, MEMBER_A_ID, SpaceRole.VIEWER, _hidden([7]))

    hidden = await get_hidden_doc_ids_strict(ks_db, space_id=SPACE_ID, user_id=ADMIN_UID)
    assert hidden == []


async def test_suspended_member_hidden_excluded_from_union(ks_db):
    """边界：SUSPENDED 成员的隐藏集不入访客并集（与 ACTIVE 判定同源）。"""
    await _add_space(ks_db)
    await _add_member(
        ks_db, MEMBER_A_ID, SpaceRole.VIEWER, _hidden([9]),
        status=MemberStatus.SUSPENDED,
    )
    await _add_member(ks_db, MEMBER_B_ID, SpaceRole.VIEWER, _hidden([4]))

    union = await get_hidden_doc_ids_strict(ks_db, space_id=SPACE_ID, user_id=VISITOR_ID)
    assert union == [4], "挂起成员的隐藏集不得计入访客限制集"


class _ExplodingSession:
    """查询即炸的会话桩：模拟权限清单判定不可得。"""

    async def execute(self, *a, **k):
        raise RuntimeError("db down")


async def test_strict_fail_closed_preserved_for_visitor():
    """fail-closed 不回归：访客路径查询失败仍返回 None（绝不放行全可见）。"""
    result = await get_hidden_doc_ids_strict(
        _ExplodingSession(), space_id=SPACE_ID, user_id=VISITOR_ID
    )
    assert result is None


async def test_apply_filter_visitor_drops_union_docs(ks_db):
    """KB 检索链（apply_document_permission_filter）：访客结果剔除并集文档。"""
    await _add_space(ks_db)
    await _add_member(ks_db, MEMBER_A_ID, SpaceRole.VIEWER, _hidden([2]))
    await _add_member(ks_db, MEMBER_B_ID, SpaceRole.EDITOR, _hidden([3]))
    results = [{"document_id": 1}, {"document_id": 2}, {"document_id": 3}]

    filtered = await apply_document_permission_filter(
        ks_db, space_id=SPACE_ID, user_id=VISITOR_ID, results=results,
    )
    assert [r["document_id"] for r in filtered] == [1]


async def test_hidden_ids_map_fills_visitor_union(ks_db):
    """全局检索链：无成员行空间按访客口径补成员并集键。"""
    await _add_space(ks_db)  # SPACE_ID=1：访客空间
    await _add_member(ks_db, MEMBER_A_ID, SpaceRole.VIEWER, _hidden([8]))
    ks_db.add(KnowledgeSpace(
        id=2, name="mine", owner_id=VISITOR_ID,
        visibility=SpaceVisibility.PRIVATE, status=SpaceStatus.ACTIVE, config={},
    ))
    await ks_db.commit()
    # 访客在空间 2 是显式成员（自身清单 [4]），在空间 1 无成员行
    await _add_member(
        ks_db, VISITOR_ID, SpaceRole.ADMIN, _hidden([4]), space_id=2,
    )

    hidden_map = await get_hidden_doc_ids_map(ks_db, VISITOR_ID, [1, 2])
    assert hidden_map[1] == [8], "无成员行空间按访客并集补全"
    assert hidden_map[2] == [4], "有成员行空间按自身清单"


async def test_hidden_ids_map_platform_admin_missing_space_untouched(ks_db):
    """全局检索链零改动：平台管理员无成员行空间不补访客并集键。"""
    await _add_space(ks_db)
    await _add_platform_admin(ks_db)
    await _add_member(ks_db, MEMBER_A_ID, SpaceRole.VIEWER, _hidden([8]))

    hidden_map = await get_hidden_doc_ids_map(ks_db, ADMIN_UID, [SPACE_ID])
    assert SPACE_ID not in hidden_map, "平台管理员缺失键保持缺省（全见）"


# ========== 路由层：真实 document 路由 + sqlite ==========


_STATUS_MAP = {
    SpaceNotFoundError: 404,
    SpaceAccessDeniedError: 403,
    MemberNotFoundError: 404,
    KnowledgeBaseNotFoundError: 404,
    DocumentNotFoundError: 404,
}


def _make_app(session: AsyncSession, user_id: int) -> FastAPI:
    """最小应用：真实空间/KB/文档闸门 + 真实 sqlite 会话，仅认证身份与 db 打桩。"""
    app = FastAPI()
    app.include_router(
        document_router,
        prefix="/api/v1/spaces/{space_id}/knowledge-bases",
    )
    register_module_exceptions(app, status_map=_STATUS_MAP)
    app.dependency_overrides[get_current_user_id] = lambda: user_id
    app.dependency_overrides[get_db] = lambda: session

    async def _query_service(db: AsyncSession = Depends(get_db)):
        """列表/详情读路径只用 session；MinIO/ES 客户端不参与，桩替单例装配。"""
        return DocumentQueryService(session=db, minio_client=None, es_client=None)

    app.dependency_overrides[get_document_query_service] = _query_service
    return app


async def _setup_public_space_with_docs(session):
    """公开空间 + 全体可见文档 101 + 被 A 隐藏的文档 102 + VIEWER 成员 A。"""
    await _add_space(session, visibility=SpaceVisibility.PUBLIC)
    await _add_kb(session)
    await _add_doc(session, DOC_VISIBLE_ID, "visible.txt")
    await _add_doc(session, DOC_HIDDEN_ID, "hidden.txt")
    await _add_member(session, MEMBER_A_ID, SpaceRole.VIEWER, _hidden([DOC_HIDDEN_ID]))


@pytest.mark.parametrize(
    ("user_id", "expect_ids"),
    [
        (VISITOR_ID, [DOC_VISIBLE_ID]),           # 修复点：访客列表剔除并集文档
        (MEMBER_A_ID, [DOC_VISIBLE_ID]),          # 既有语义回归：A 自身清单仍生效
        (MEMBER_B_ID, [DOC_VISIBLE_ID, DOC_HIDDEN_ID]),  # 反用例：无隐藏成员 B 全见
    ],
)
async def test_document_list_by_viewer_perspective(ks_db, user_id, expect_ids):
    """列表端点 exclude_ids 口径：访客并集 / 成员自身清单 / 无隐藏成员不误伤。"""
    await _setup_public_space_with_docs(ks_db)
    await _add_member(ks_db, MEMBER_B_ID, SpaceRole.VIEWER)
    app = _make_app(ks_db, user_id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        resp = await client.get(f"/api/v1/spaces/{SPACE_ID}/knowledge-bases/{KB_ID}/documents")

    assert resp.status_code == 200, resp.text[:300]
    items = resp.json()["items"]
    assert sorted(d["id"] for d in items) == sorted(expect_ids)
    assert resp.json()["total"] == len(expect_ids), "total 与列表同源排除"


async def test_visitor_hidden_document_detail_404(ks_db):
    """核心修复点：访客读并集内文档详情 → 404（按不存在处理）。"""
    await _setup_public_space_with_docs(ks_db)
    app = _make_app(ks_db, VISITOR_ID)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        hidden = await client.get(
            f"/api/v1/spaces/{SPACE_ID}/knowledge-bases/{KB_ID}/documents/{DOC_HIDDEN_ID}"
        )
        visible = await client.get(
            f"/api/v1/spaces/{SPACE_ID}/knowledge-bases/{KB_ID}/documents/{DOC_VISIBLE_ID}"
        )

    assert hidden.status_code == 404, "并集内文档对访客按不存在处理"
    assert visible.status_code == 200, "并集外文档访客仍可读（不误伤）"


async def test_owner_not_affected_by_member_hidden_lists(ks_db):
    """零改动要求：owner（有成员行、无 hidden 清单）不被访客并集波及。"""
    await _setup_public_space_with_docs(ks_db)
    await _add_member(ks_db, OWNER_ID, SpaceRole.ADMIN)  # 建空间流程会给 owner 建成员行
    app = _make_app(ks_db, OWNER_ID)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        detail = await client.get(
            f"/api/v1/spaces/{SPACE_ID}/knowledge-bases/{KB_ID}/documents/{DOC_HIDDEN_ID}"
        )

    assert detail.status_code == 200, "owner 可见性不受成员隐藏清单影响"
