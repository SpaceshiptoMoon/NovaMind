"""用户列表 keyword 过滤回归（审计 D-12）。

背景：GET /user/users 列表 keyword 参数不生效（后端链路缺参，返回全量），
曾致管理端按用户名检索时误停 19 个历史账号。

不变量：
1. keyword 唯一片段只返回用户名/邮箱匹配的行（大小写不敏感、通配符按字面量）；
2. keyword 空/空白/缺省 → 全量（排除已删除），不误伤；
3. service 层把 keyword 原样透传给 repository（不丢参）。
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from novamind.features.user.models.user import UserStatus
from novamind.features.user.repository.user_repository import UserRepository
from novamind.features.user.services.user_service import UserService

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def _seed_users(db, specs: list[tuple[str, str, int]]) -> list[int]:
    """按 (username, email, status) 建用户；SQLite BigInteger 主键需手动分配。"""
    from novamind.core.auth.hashing import get_password_hash_async
    from novamind.features.user.models.role import Role
    from novamind.features.user.models.user import User
    from sqlalchemy import func, select

    next_role_id = (await db.execute(select(func.max(Role.id)))).scalar() or 0
    next_user_id = (await db.execute(select(func.max(User.id)))).scalar() or 0
    ids = []
    for i, (username, email, status) in enumerate(specs, start=1):
        role = Role(id=next_role_id + i, code=f"r_{username}", name=username, is_system=False)
        db.add(role)
        await db.flush()
        user = User(
            id=next_user_id + i,
            username=username,
            email=email,
            password_hash=await get_password_hash_async("Password123!"),
            role_id=role.id,
            status=status,
        )
        db.add(user)
        await db.flush()
        ids.append(user.id)
    return ids


@pytest_asyncio.fixture
async def seeded_repo(tmp_db):
    """三个不同用户名/邮箱的用户 + 一个已删除用户。"""
    await _seed_users(
        tmp_db,
        [
            ("alice", "alice@corp.com", 1),
            ("bob", "bob@corp.com", 1),
            ("carol", "carol@school.edu", 1),
        ],
    )
    await _seed_users(tmp_db, [("dave_old", "dave_old@corp.com", UserStatus.DELETED)])
    return UserRepository(tmp_db)


async def test_keyword_matches_username_only(seeded_repo):
    """用户名唯一片段只返回匹配行。"""
    users = await seeded_repo.get_users(keyword="ali")
    assert sorted(u.username for u in users) == ["alice"]


async def test_keyword_matches_email_only(seeded_repo):
    """邮箱唯一片段只返回匹配行。"""
    users = await seeded_repo.get_users(keyword="school.edu")
    assert [u.username for u in users] == ["carol"]


async def test_keyword_case_insensitive(seeded_repo):
    """过滤大小写不敏感。"""
    users = await seeded_repo.get_users(keyword="BOB")
    assert [u.username for u in users] == ["bob"]


async def test_empty_keyword_returns_all_active(seeded_repo):
    """keyword 空/空白/缺省 → 全量（排除已删除用户），不误伤。"""
    for kw in (None, "", "   "):
        users = await seeded_repo.get_users(keyword=kw)
        assert sorted(u.username for u in users) == ["alice", "bob", "carol"]


async def test_deleted_user_excluded_even_if_keyword_matches(seeded_repo):
    """已删除用户即使命中 keyword 也不返回。"""
    users = await seeded_repo.get_users(keyword="dave")
    assert users == []


async def test_keyword_percent_escaped_literal(seeded_repo):
    """通配符按字面量匹配：'o%b' 不得当模糊通配命中 bob。"""
    users = await seeded_repo.get_users(keyword="o%b")
    assert users == []
    # 下划线同样按字面量：'o_b' 不含下划线者不命中（bob 无下划线）
    users = await seeded_repo.get_users(keyword="o_b")
    assert users == []
    # 普通字面量片段仍正常工作
    users = await seeded_repo.get_users(keyword="corp.com")
    assert sorted(u.username for u in users) == ["alice", "bob"]


async def test_keyword_with_pagination(seeded_repo):
    """keyword 与分页参数组合正确。"""
    users = await seeded_repo.get_users(skip=0, limit=1, keyword="@corp.com")
    assert len(users) == 1  # corp.com 命中 alice/bob（dave 已删），limit 截为 1


async def test_service_passes_keyword_through(tmp_db):
    """service 层把 keyword 原样透传给 repository（传参不丢失）。"""
    repo = SimpleNamespace(get_users=AsyncMock(return_value=[]))
    svc = UserService(repo)

    await svc.get_users(0, 20, "ali")
    repo.get_users.assert_awaited_once_with(0, 20, "ali")

    await svc.get_users(0, 20)  # 缺省不传 keyword
    repo.get_users.assert_awaited_with(0, 20, None)
