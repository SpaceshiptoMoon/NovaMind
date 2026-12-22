"""权限闸门矩阵回归测试：统一读谓词 / TEAM 兑现 / Wiki 写门 / 禁用管理员阻断 / 隐藏清单 fail-closed。

对应 feat/kb-permission-refactor 重构目标，每条用例对齐权限审计的问题编号：
1. resolve_space_access 判定矩阵（审计 P3/P4：读口径统一 + TEAM 兑现）
2. ensure_space_read（审计 P3：公开空间非成员读闭环的路由体内形态）
3. Wiki 写闸门（审计 P1：写路由从可见性门移到角色门，autofix 挂 ADMIN）
4. 禁用管理员登录阻断（全局审计：禁用是账号级阻断，管理员无豁免）
5. hidden_doc_ids fail-closed（审计 P2：清单判定不可得时拒绝而非放行）
6. 可访问空间集合三口径统一（审计 P8：搜索/全局检索/MCP 同源）
"""
import asyncio
from types import SimpleNamespace

import pytest
import pytest_asyncio
from novamind.core.auth import dependencies as auth_deps
from novamind.core.auth.exceptions import AuthorizationError
from novamind.core.database.base import Base
from novamind.features.knowledge_space.api.dependencies import (
    ensure_space_read,
    resolve_space_access,
    validate_space_access,
    validate_space_admin,
    validate_space_editor,
)
from novamind.features.knowledge_space.exceptions import (
    MemberNotFoundError,
    SpaceAccessDeniedError,
    SpaceNotFoundError,
)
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
from novamind.features.knowledge_space.repository.member_repository import (
    MemberRepository,
)
from novamind.features.knowledge_space.repository.space_repository import (
    SpaceRepository,
)
from novamind.features.knowledge_space.services.document_permission_filter import (
    apply_document_permission_filter,
    get_hidden_doc_ids_strict,
)
from novamind.features.user.models.role import Permission, Role, RolePermission
from novamind.features.user.models.user import User
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

SPACE_ID, OWNER_ID, MEMBER_ID, OUTSIDER_ID, ADMIN_ID = 1, 10, 11, 12, 13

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
    """SQLite 内存库，只建权限判定用到的四张表。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=_TEST_TABLES))
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


async def _add_space(
    session,
    space_id: int = SPACE_ID,
    visibility: SpaceVisibility = SpaceVisibility.PRIVATE,
    status: SpaceStatus = SpaceStatus.ACTIVE,
) -> KnowledgeSpace:
    space = KnowledgeSpace(
        id=space_id,
        name=f"space-{space_id}",
        owner_id=OWNER_ID,
        visibility=visibility,
        status=status,
        config={},
    )
    session.add(space)
    await session.commit()
    return space


_MEMBER_SEQ = 0


async def _add_member(
    session,
    user_id: int,
    role: SpaceRole = SpaceRole.VIEWER,
    space_id: int = SPACE_ID,
    status: MemberStatus = MemberStatus.ACTIVE,
    custom_permissions: dict | None = None,
) -> None:
    global _MEMBER_SEQ
    _MEMBER_SEQ += 1
    session.add(
        SpaceMember(
            id=_MEMBER_SEQ,  # SQLite 下 BigInteger 主键不自动分配，用序列号防撞
            space_id=space_id,
            user_id=user_id,
            role=role,
            status=status,
            custom_permissions=custom_permissions,
        )
    )
    await session.commit()


async def _in_new_request(coro):
    """独立 task 中执行：隔离 contextvars 请求级缓存（成员/用户缓存）。"""
    return await asyncio.create_task(coro)


# ========== 1. resolve_space_access 判定矩阵 ==========


async def test_resolve_member_roles_pass_with_role(ks_db):
    """成员正用例：VIEWER/EDITOR/ADMIN 均可读且透出角色。"""
    await _add_space(ks_db)
    await _add_member(ks_db, MEMBER_ID, SpaceRole.VIEWER)
    await _add_member(ks_db, 21, SpaceRole.EDITOR)
    await _add_member(ks_db, 22, SpaceRole.ADMIN)

    async def request():
        space = await ks_db.get(KnowledgeSpace, SPACE_ID)
        ctx_v = await resolve_space_access(space, MEMBER_ID, ks_db)
        ctx_e = await resolve_space_access(space, 21, ks_db)
        ctx_a = await resolve_space_access(space, 22, ks_db)
        return ctx_v, ctx_e, ctx_a

    ctx_v, ctx_e, ctx_a = await _in_new_request(request())
    assert ctx_v.can_read and ctx_v.is_member and ctx_v.effective_role == SpaceRole.VIEWER
    assert ctx_e.can_read and ctx_e.effective_role == SpaceRole.EDITOR
    assert ctx_a.can_read and ctx_a.effective_role == SpaceRole.ADMIN


async def test_resolve_private_non_member_denied(ks_db):
    """私有空间非成员反用例：不可读、非成员、无角色（审计 P3 的正确侧）。"""
    await _add_space(ks_db, visibility=SpaceVisibility.PRIVATE)

    async def request():
        space = await ks_db.get(KnowledgeSpace, SPACE_ID)
        return await resolve_space_access(space, OUTSIDER_ID, ks_db)

    ctx = await _in_new_request(request())
    assert not ctx.can_read and not ctx.is_member and ctx.effective_role is None


@pytest.mark.parametrize("visibility", [SpaceVisibility.TEAM, SpaceVisibility.PUBLIC])
async def test_resolve_visibility_grants_read_to_visitor(ks_db, visibility):
    """可见性正用例：TEAM/PUBLIC 非成员可读（TEAM 兑现=审计 P4 修复点）。"""
    await _add_space(ks_db, visibility=visibility)

    async def request():
        space = await ks_db.get(KnowledgeSpace, SPACE_ID)
        return await resolve_space_access(space, OUTSIDER_ID, ks_db)

    ctx = await _in_new_request(request())
    assert ctx.can_read, f"{visibility} 应对登录用户放行读"
    assert not ctx.is_member and ctx.effective_role is None


async def test_resolve_inactive_member_treated_as_non_member(ks_db):
    """反用例：SUSPENDED 成员在 PUBLIC 空间不得借成员身份通过。"""
    await _add_space(ks_db, visibility=SpaceVisibility.PUBLIC)
    await _add_member(ks_db, MEMBER_ID, SpaceRole.ADMIN, status=MemberStatus.SUSPENDED)

    async def request():
        space = await ks_db.get(KnowledgeSpace, SPACE_ID)
        return await resolve_space_access(space, MEMBER_ID, ks_db)

    ctx = await _in_new_request(request())
    assert ctx.can_read  # PUBLIC 可见性放行
    assert not ctx.is_member, "非 ACTIVE 成员行不得作为成员身份生效"
    assert ctx.effective_role is None


async def test_resolve_platform_admin_virtual_admin(ks_db):
    """平台管理员非成员：虚拟 ADMIN 直通（与 ensure_space_member 语义一致）。"""
    await _add_space(ks_db, visibility=SpaceVisibility.PRIVATE)
    ks_db.add(
        Role(id=1, code="admin", name="管理员", is_system=True)
    )
    ks_db.add(
        User(
            id=ADMIN_ID,
            username="adminx",
            email="a@e.com",
            password_hash="h",
            phone=None,
            status=1,
            role_id=1,
        )
    )
    await ks_db.commit()

    async def request():
        space = await ks_db.get(KnowledgeSpace, SPACE_ID)
        return await resolve_space_access(space, ADMIN_ID, ks_db)

    ctx = await _in_new_request(request())
    assert ctx.can_read and ctx.is_member
    assert ctx.effective_role == SpaceRole.ADMIN


# ========== 2. ensure_space_read / validate_space_access ==========


async def test_ensure_space_read_private_non_member_denied(ks_db):
    """读闸门反用例：PRIVATE 非成员抛 SpaceAccessDeniedError。"""
    await _add_space(ks_db, visibility=SpaceVisibility.PRIVATE)

    async def request():
        await ensure_space_read(SPACE_ID, OUTSIDER_ID, ks_db)

    with pytest.raises(SpaceAccessDeniedError):
        await _in_new_request(request())


async def test_ensure_space_read_team_non_member_passes(ks_db):
    """读闸门正用例：TEAM 非成员放行（TEAM 兑现）。"""
    await _add_space(ks_db, visibility=SpaceVisibility.TEAM)

    async def request():
        return await ensure_space_read(SPACE_ID, OUTSIDER_ID, ks_db)

    ctx = await _in_new_request(request())
    assert ctx.can_read and not ctx.is_member


async def test_validate_space_access_archived_space_not_found(ks_db):
    """归档空间按不存在拒绝（不可探测性）。"""
    await _add_space(ks_db, visibility=SpaceVisibility.PUBLIC, status=SpaceStatus.ARCHIVED)

    async def request():
        await validate_space_access(SPACE_ID, OUTSIDER_ID, ks_db)

    with pytest.raises(SpaceNotFoundError):
        await _in_new_request(request())


# ========== 3. Wiki 写闸门（角色门，不再吃可见性红利） ==========


async def test_wiki_editor_gate_rejects_public_visitor(ks_db):
    """审计 P1 反用例：PUBLIC 空间非成员过不了 EDITOR 门（原 L1 门会放行）。"""
    await _add_space(ks_db, visibility=SpaceVisibility.PUBLIC)

    async def request():
        await validate_space_editor(SPACE_ID, OUTSIDER_ID, ks_db)

    with pytest.raises(MemberNotFoundError):
        await _in_new_request(request())


async def test_wiki_editor_gate_rejects_viewer(ks_db):
    """审计 P1 反用例：VIEWER 成员不可写 Wiki。"""
    await _add_space(ks_db)
    await _add_member(ks_db, MEMBER_ID, SpaceRole.VIEWER)

    async def request():
        await validate_space_editor(SPACE_ID, MEMBER_ID, ks_db)

    with pytest.raises(SpaceAccessDeniedError):
        await _in_new_request(request())


async def test_wiki_editor_gate_accepts_editor(ks_db):
    """正用例：EDITOR 成员可写 Wiki（相邻正常场景不误伤）。"""
    await _add_space(ks_db)
    await _add_member(ks_db, MEMBER_ID, SpaceRole.EDITOR)

    async def request():
        return await validate_space_editor(SPACE_ID, MEMBER_ID, ks_db)

    member = await _in_new_request(request())
    assert member.role == SpaceRole.EDITOR


async def test_autofix_admin_gate_rejects_editor(ks_db):
    """审计 P1 反用例：autofix（破坏性批量修复）EDITOR 也不可触发。"""
    await _add_space(ks_db)
    await _add_member(ks_db, MEMBER_ID, SpaceRole.EDITOR)

    async def request():
        await validate_space_admin(SPACE_ID, MEMBER_ID, ks_db)

    with pytest.raises(SpaceAccessDeniedError):
        await _in_new_request(request())


async def test_autofix_admin_gate_accepts_admin(ks_db):
    """正用例：ADMIN 可触发 autofix。"""
    await _add_space(ks_db)
    await _add_member(ks_db, MEMBER_ID, SpaceRole.ADMIN)

    async def request():
        return await validate_space_admin(SPACE_ID, MEMBER_ID, ks_db)

    member = await _in_new_request(request())
    assert member.role == SpaceRole.ADMIN


# ========== 4. 禁用管理员登录阻断 ==========


@pytest.fixture
def no_blacklist(monkeypatch):
    """跳过 token 黑名单检查（单测不依赖 Redis）。"""
    async def _ok(jti, user_id, token_iat=None):
        return False, False

    monkeypatch.setattr(auth_deps, "check_auth_blacklists", _ok)


@pytest.mark.parametrize(
    ("role_code", "is_active", "should_pass"),
    [
        ("admin", False, False),   # 修复点：禁用的 admin 不得通过
        ("admin", True, True),     # 相邻正常场景：活跃 admin 不误伤
        ("viewer", False, False),  # 禁用普通用户照旧拒绝
    ],
)
async def test_disabled_admin_blocked(monkeypatch, no_blacklist, role_code, is_active, should_pass):
    """审计「禁用管理员无效」修复点：状态检查不再豁免 admin 角色。"""

    class _StubResolver:
        async def get_auth_status(self, user_id):
            return {
                "id": user_id,
                "username": "u",
                "email": "u@e.com",
                "role_code": role_code,
                "is_active": is_active,
                "is_deleted": False,
                "status": 1 if is_active else 0,
                "jti": "j",
                "must_change_password": False,
            }

    monkeypatch.setattr(
        auth_deps,
        "decode_access_token",
        lambda token: SimpleNamespace(user_id=1, jti="j", iat=1),
    )

    if should_pass:
        info = await auth_deps._resolve_user_from_token("tok", _StubResolver())
        assert info["role_code"] == role_code
    else:
        with pytest.raises(AuthorizationError):
            await auth_deps._resolve_user_from_token("tok", _StubResolver())


# ========== 5. hidden_doc_ids fail-closed ==========


async def test_hidden_ids_extracted_for_member(ks_db):
    """正用例：成员 custom_permissions 中的 hidden 清单被提取。"""
    await _add_space(ks_db)
    await _add_member(
        ks_db,
        MEMBER_ID,
        SpaceRole.VIEWER,
        custom_permissions={"documents": {"hidden_doc_ids": [3, 5, 7]}},
    )

    async def request():
        return await get_hidden_doc_ids_strict(ks_db, space_id=SPACE_ID, user_id=MEMBER_ID)

    assert await _in_new_request(request()) == [3, 5, 7]


async def test_hidden_ids_visitor_no_restriction_without_members(ks_db):
    """访客口径边界：空间无成员（无人设隐藏）→ 访客全可见（2026-12 访客
    并集口径下的不误伤侧；有成员设隐藏的并集正例见
    test_hidden_doc_ids_visitor_scope.py）。"""
    await _add_space(ks_db, visibility=SpaceVisibility.PUBLIC)

    async def request():
        return await get_hidden_doc_ids_strict(ks_db, space_id=SPACE_ID, user_id=OUTSIDER_ID)

    assert await _in_new_request(request()) == []


class _ExplodingSession:
    """查询即炸的会话桩：模拟权限清单判定不可得。"""

    async def execute(self, *a, **k):
        raise RuntimeError("db down")


async def test_hidden_ids_fail_closed_returns_none():
    """审计 P2 修复点：清单查询失败返回 None（判定不可得），绝不返回全可见。"""
    result = await get_hidden_doc_ids_strict(
        _ExplodingSession(), space_id=SPACE_ID, user_id=MEMBER_ID
    )
    assert result is None


async def test_apply_filter_fail_closed_drops_results():
    """审计 P2 修复点：检索过滤在判定不可得时丢弃全部结果（原实现 fail-open 放行）。"""
    results = [{"document_id": 1}, {"document_id": 2}]
    filtered = await apply_document_permission_filter(
        _ExplodingSession(), space_id=SPACE_ID, user_id=MEMBER_ID, results=results,
    )
    assert filtered == []


async def test_apply_filter_drops_hidden_docs(ks_db):
    """正用例：清单内的文档从检索结果中剔除。"""
    await _add_space(ks_db)
    await _add_member(
        ks_db,
        MEMBER_ID,
        SpaceRole.VIEWER,
        custom_permissions={"documents": {"hidden_doc_ids": [2]}},
    )
    results = [{"document_id": 1}, {"document_id": 2}]

    filtered = await apply_document_permission_filter(
        ks_db, space_id=SPACE_ID, user_id=MEMBER_ID, results=results,
    )
    assert [r["document_id"] for r in filtered] == [1]


# ========== 6. 可访问空间集合三口径统一 ==========


async def test_accessible_spaces_includes_team(ks_db):
    """审计 P8 修复点：可检索集合 = 成员 ∨ TEAM ∨ PUBLIC（原实现漏 TEAM）。"""
    await _add_space(ks_db, space_id=1, visibility=SpaceVisibility.PRIVATE)
    await _add_space(ks_db, space_id=2, visibility=SpaceVisibility.TEAM)
    await _add_space(ks_db, space_id=3, visibility=SpaceVisibility.PUBLIC)
    await _add_space(ks_db, space_id=4, visibility=SpaceVisibility.PRIVATE)
    await _add_member(ks_db, MEMBER_ID, SpaceRole.VIEWER, space_id=1)

    async def request():
        repo = SpaceRepository(ks_db)
        return {s.id for s in await repo.get_accessible_spaces(MEMBER_ID)}

    accessible = await _in_new_request(request())
    assert accessible == {1, 2, 3}, f"应含成员{1}+TEAM{2}+PUBLIC{3}，实际 {accessible}"


async def test_space_keyword_search_reaches_team_and_public(ks_db):
    """审计 P8 修复点：空间名搜索命中 TEAM/PUBLIC（原实现仅成员空间）。"""
    await _add_space(ks_db, space_id=1, visibility=SpaceVisibility.PRIVATE)
    await _add_space(ks_db, space_id=2, visibility=SpaceVisibility.TEAM)
    await _add_space(ks_db, space_id=3, visibility=SpaceVisibility.PUBLIC)
    for s in (1, 2, 3):
        target = await ks_db.get(KnowledgeSpace, s)
        target.name = f"alpha-{s}"
    await ks_db.commit()

    async def request():
        repo = SpaceRepository(ks_db)
        found = await repo.search("alpha", user_id=OUTSIDER_ID)
        total = await repo.count_search("alpha", user_id=OUTSIDER_ID)
        return {s.id for s in found}, total

    found, total = await _in_new_request(request())
    assert found == {2, 3}, "非成员应搜到 TEAM/PUBLIC，搜不到 PRIVATE"
    assert total == 2


async def test_active_role_map(ks_db):
    """get_active_role_map：列表端点批量填充 AccessContext 的数据源。"""
    await _add_space(ks_db, space_id=1)
    await _add_space(ks_db, space_id=2)
    await _add_space(ks_db, space_id=3)
    await _add_member(ks_db, MEMBER_ID, SpaceRole.EDITOR, space_id=1)
    await _add_member(ks_db, MEMBER_ID, SpaceRole.ADMIN, space_id=2)
    await _add_member(
        ks_db, MEMBER_ID, SpaceRole.VIEWER, space_id=3, status=MemberStatus.PENDING
    )

    role_map = await MemberRepository(ks_db).get_active_role_map(MEMBER_ID)
    assert role_map == {1: SpaceRole.EDITOR, 2: SpaceRole.ADMIN}, "PENDING 不入映射"
