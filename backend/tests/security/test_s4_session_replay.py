"""S-4 会话固定/重放（L5 安全专项）。

覆盖 test-plan-audit-fixes-2026-12.md 第七节 S-4：
1. 已轮换的旧 refresh 重放 → 拒绝（API 层 401）且触发 family 连坐——同族其余
   jti 全部失效（含盗贼手里最新的 token）；
2. 连坐幂等（重复重放无害、结果不变）；
3. 不同族（其他用户/其他会话）的 refresh 不受牵连；
4. 全真实现模式（黑名单走生产代码 + 内存 Redis 桩）复验重放→连坐语义。

载体：tests/features/user/test_refresh_token_family.py 的假 store 模式
（_FakeFamilyStore）+ _FakeRawRedis 全真模式，不依赖活 Redis。
"""
from __future__ import annotations

import pytest
from novamind.features.user.services.auth_service import AuthService

pytestmark = pytest.mark.unit


# ==================== 假实现（与 test_refresh_token_family.py 同模式） ====================


class _FakeFamilyStore:
    """auth_service 命名空间内四个黑名单原语的内存假实现（含 jti 黑名单）。"""

    def __init__(self):
        self.family_current: dict[str, str] = {}
        self.family_revoked: set[str] = set()
        self.revoked_jtis: set[str] = set()
        self.user_blacklist: dict[int, int] = {}

    async def get_current(self, fam):
        return self.family_current.get(fam)

    async def set_current(self, fam, jti, ttl):
        self.family_current[fam] = jti

    async def is_family_revoked(self, fam):
        return fam in self.family_revoked

    async def mark_family_revoked(self, fam, ttl):
        self.family_revoked.add(fam)

    async def is_jti_revoked(self, jti):
        return jti in self.revoked_jtis

    async def revoke_jti(self, jti, expires_seconds=None):
        if jti:
            self.revoked_jtis.add(jti)


# 模块导入期捕获原始 classmethod 描述符，供全真实现用例还原
_REAL_REVOKE_TOKEN = AuthService.__dict__["revoke_token"]
_REAL_ADD_USER_TOKEN = AuthService.__dict__["_add_user_token"]
import novamind.core.auth.blacklist as _blacklist_mod

_REAL_SET_FAMILY_CURRENT = _blacklist_mod.set_token_family_current_jti


def _install(monkeypatch) -> _FakeFamilyStore:
    """把 auth_service 命名空间内的黑名单原语替换为内存假库。"""
    import novamind.core.auth.blacklist as blacklist_mod
    import novamind.features.user.services.auth_service as auth_mod

    store = _FakeFamilyStore()

    async def check_blacklists(jti, user_id, token_iat=None):
        token_revoked = jti in store.revoked_jtis
        wall = store.user_blacklist.get(user_id)
        if wall is None:
            user_blacklisted = False
        elif token_iat is None:
            user_blacklisted = True
        else:
            user_blacklisted = token_iat < wall
        return token_revoked, user_blacklisted

    monkeypatch.setattr(auth_mod, "_core_family_current_jti", store.get_current)
    monkeypatch.setattr(auth_mod, "_core_is_family_revoked", store.is_family_revoked)
    monkeypatch.setattr(auth_mod, "_core_mark_family_revoked", store.mark_family_revoked)
    monkeypatch.setattr(auth_mod, "_core_is_token_revoked", store.is_jti_revoked)
    monkeypatch.setattr(auth_mod, "_core_check_auth_blacklists", check_blacklists)
    monkeypatch.setattr(blacklist_mod, "set_token_family_current_jti", store.set_current)
    monkeypatch.setattr(AuthService, "revoke_token", store.revoke_jti)

    async def _noop_add_user_token(user_id, jti, ttl):
        return None

    monkeypatch.setattr(AuthService, "_add_user_token", _noop_add_user_token)
    store.user_blacklist = {}
    return store


async def _active_user(user_id=1):
    return {
        "id": user_id,
        "username": "u",
        "email": "u@t.com",
        "role_code": "viewer",
        "is_admin": False,
        "status": 1,
    }


async def _login_pair(user_id: int = 1) -> tuple[str, str]:
    return await AuthService.create_token_pair(
        user_id=user_id, username="u", email="u@t.com", role_code="viewer"
    )


def _jti_of(refresh_token: str) -> str:
    return AuthService._decode_token(refresh_token)["jti"]


def _fam_of(refresh_token: str) -> str:
    return AuthService._decode_token(refresh_token)["fam"]


# ==================== ① 已轮换旧 refresh 重放 → family 连坐 ====================


@pytest.mark.asyncio
async def test_replayed_rotated_refresh_revokes_whole_family(monkeypatch):
    """重放已轮换旧 token → 拒绝 + family 作废 + 族内全部 jti 失效。

    族链演化为 t0 →(轮换)→ t1 →(轮换)→ t2：重放 t0 连坐后，t1（轮换时已拉黑）
    与 t2（盗贼手里最新）都必须全部不可再用。
    """
    store = _install(monkeypatch)
    _, t0 = await _login_pair()
    fam = _fam_of(t0)

    # 正常轮换两次：t0 → t1 → t2
    result1 = await AuthService.refresh_access_token(t0, get_user_func=_active_user)
    assert result1 is not None
    _, t1, _ = result1
    result2 = await AuthService.refresh_access_token(t1, get_user_func=_active_user)
    assert result2 is not None
    _, t2, _ = result2

    # 攻击者重放已轮换的 t0 → 拒绝（API 层映射 401）且连坐
    replay = await AuthService.refresh_access_token(t0, get_user_func=_active_user)
    assert replay is None, "已轮换旧 refresh 重放必须被拒"
    assert fam in store.family_revoked, "重放必须触发 family 连坐"
    assert _jti_of(t2) in store.revoked_jtis, "连坐必须拉黑客贼手里的最新 jti"

    # 同族其余 jti 全失效：t1 与 t2 再刷新都被拒
    assert await AuthService.refresh_access_token(t1, get_user_func=_active_user) is None
    assert await AuthService.refresh_access_token(t2, get_user_func=_active_user) is None


@pytest.mark.asyncio
async def test_replay_cascade_rejects_stolen_newest_token(monkeypatch):
    """最小族（t0 → t1）重放：连坐后盗贼手里最新的 t1 也被拒（重放收益为零）。"""
    store = _install(monkeypatch)
    _, t0 = await _login_pair()
    _, t1, _ = await AuthService.refresh_access_token(t0, get_user_func=_active_user)
    fam = _fam_of(t1)
    assert _fam_of(t0) == fam, "轮换透传同一 family"

    assert await AuthService.refresh_access_token(t0, get_user_func=_active_user) is None
    assert await AuthService.refresh_access_token(t1, get_user_func=_active_user) is None, \
        "连坐后最新 token 不得续期——被盗链整体作废"


@pytest.mark.asyncio
async def test_replay_is_idempotent_and_no_error(monkeypatch):
    """连坐幂等：同一旧 token 反复重放、family 重复标记均无害且结果不变。"""
    store = _install(monkeypatch)
    _, t0 = await _login_pair()
    _, t1, _ = await AuthService.refresh_access_token(t0, get_user_func=_active_user)

    for _ in range(3):
        assert await AuthService.refresh_access_token(t0, get_user_func=_active_user) is None
        assert await AuthService.refresh_access_token(t1, get_user_func=_active_user) is None


@pytest.mark.asyncio
async def test_replay_of_two_rotated_tokens_same_family(monkeypatch):
    """双份重放（t0 与 t1 均为已轮换旧 token）：两份都被拒，连坐不冲突。"""
    store = _install(monkeypatch)
    _, t0 = await _login_pair()
    _, t1, _ = await AuthService.refresh_access_token(t0, get_user_func=_active_user)
    _, t2, _ = await AuthService.refresh_access_token(t1, get_user_func=_active_user)
    fam = _fam_of(t2)

    assert await AuthService.refresh_access_token(t0, get_user_func=_active_user) is None
    assert await AuthService.refresh_access_token(t1, get_user_func=_active_user) is None
    assert fam in store.family_revoked
    assert await AuthService.refresh_access_token(t2, get_user_func=_active_user) is None


# ==================== ② 不同族 refresh 不受牵连 ====================


@pytest.mark.asyncio
async def test_other_family_refresh_unaffected_by_replay_cascade(monkeypatch):
    """跨族隔离：用户 A 的链被连坐作废，用户 B 的活跃 refresh 照常可用。"""
    store = _install(monkeypatch)
    _, t0_a = await _login_pair(user_id=1)
    _, refresh_b = await _login_pair(user_id=2)
    fam_a = _fam_of(t0_a)
    fam_b = _fam_of(refresh_b)
    assert fam_a != fam_b, "两次独立登录必须分属不同 family"

    # A 正常轮换后重放旧 token → A 族连坐
    _, newest_a, _ = await AuthService.refresh_access_token(t0_a, get_user_func=_active_user)
    assert await AuthService.refresh_access_token(t0_a, get_user_func=_active_user) is None
    assert fam_a in store.family_revoked

    # B 的 refresh 不受牵连，仍可正常轮换
    result_b = await AuthService.refresh_access_token(refresh_b, get_user_func=_active_user)
    assert result_b is not None, "其他族的 refresh 不得被连坐误伤"
    _, new_refresh_b, _ = result_b
    assert _fam_of(new_refresh_b) == fam_b
    assert fam_b not in store.family_revoked


@pytest.mark.asyncio
async def test_same_user_second_login_family_isolated(monkeypatch):
    """同一用户第二次登录是独立族：A1 链被连坐，A2（新登录）不受影响。"""
    store = _install(monkeypatch)
    _, t0_s1 = await _login_pair(user_id=1)
    _, refresh_s2 = await _login_pair(user_id=1)
    fam_s1 = _fam_of(t0_s1)
    fam_s2 = _fam_of(refresh_s2)
    assert fam_s1 != fam_s2, "同用户新登录必须开新 family"

    await AuthService.refresh_access_token(t0_s1, get_user_func=_active_user)
    assert await AuthService.refresh_access_token(t0_s1, get_user_func=_active_user) is None
    assert fam_s1 in store.family_revoked

    result = await AuthService.refresh_access_token(refresh_s2, get_user_func=_active_user)
    assert result is not None, "同用户其他会话（新 family）不得被连坐误伤"
    assert fam_s2 not in store.family_revoked


# ==================== ③ 全真实现模式（生产黑名单代码 + 内存 Redis 桩） ====================


class _FakePipeline:
    """非事务 pipeline 替身：收集命令，execute 时执行。"""

    def __init__(self, owner: "_FakeRawRedis"):
        self._owner = owner
        self._ops: list[tuple] = []

    def setex(self, key, ttl, value):
        self._ops.append(("setex", key, ttl, value))
        return self

    def exists(self, key):
        self._ops.append(("exists", key))
        return self

    def get(self, key):
        self._ops.append(("get", key))
        return self

    async def execute(self):
        results = []
        for op in self._ops:
            if op[0] == "setex":
                await self._owner.setex(op[1], op[2], op[3])
                results.append(True)
            elif op[0] == "exists":
                results.append(1 if op[1] in self._owner.kv else 0)
            else:
                results.append(self._owner.kv.get(op[1]))
        return results

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeRawRedis:
    """裸 redis-py（asyncio）假实现：黑名单/会话登记全路径在内存中走真实代码。"""

    def __init__(self):
        self.kv: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    async def setex(self, key, ttl, value):
        self.kv[key] = value if isinstance(value, str) else str(value)
        self.ttls[key] = ttl

    async def get(self, key):
        return self.kv.get(key)

    async def exists(self, key):
        return 1 if key in self.kv else 0

    async def delete(self, *keys):
        n = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                n += 1
        return n

    async def scan_iter(self, match=None, count=None):
        import fnmatch

        for k in list(self.kv):
            if fnmatch.fnmatchcase(k, match):
                yield k

    def pipeline(self, transaction=False):
        return _FakePipeline(self)


def _install_fake_redis(monkeypatch) -> _FakeRawRedis:
    """全真模式：黑名单原语还原为生产实现，Redis 走内存假库。"""
    import novamind.core.auth.blacklist as blacklist_mod
    import novamind.features.user.services.auth_service as auth_mod

    fake = _FakeRawRedis()

    async def _fake_raw_redis():
        return fake

    monkeypatch.setattr(blacklist_mod, "get_raw_redis", _fake_raw_redis)
    monkeypatch.setattr(blacklist_mod, "_raw_redis", _fake_raw_redis)
    monkeypatch.setattr(auth_mod, "_core_family_current_jti", blacklist_mod.get_token_family_current_jti)
    monkeypatch.setattr(auth_mod, "_core_is_family_revoked", blacklist_mod.is_token_family_revoked)
    monkeypatch.setattr(auth_mod, "_core_mark_family_revoked", blacklist_mod.mark_token_family_revoked)
    monkeypatch.setattr(auth_mod, "_core_is_token_revoked", blacklist_mod.is_token_revoked)
    monkeypatch.setattr(auth_mod, "_core_check_auth_blacklists", blacklist_mod.check_auth_blacklists)
    monkeypatch.setattr(blacklist_mod, "set_token_family_current_jti", _REAL_SET_FAMILY_CURRENT)
    monkeypatch.setattr(AuthService, "revoke_token", _REAL_REVOKE_TOKEN)
    monkeypatch.setattr(AuthService, "_add_user_token", _REAL_ADD_USER_TOKEN)
    return fake


@pytest.mark.asyncio
async def test_full_impl_replay_revokes_family_via_production_blacklist(monkeypatch):
    """全真模式复验：重放→连坐走生产 blacklist 代码（Redis 键形态核对）。"""
    _install(monkeypatch)
    fake = _install_fake_redis(monkeypatch)
    _, t0 = await _login_pair()
    fam = _fam_of(t0)

    _, t1, _ = await AuthService.refresh_access_token(t0, get_user_func=_active_user)

    # 重放：拒绝且 family 作废
    assert await AuthService.refresh_access_token(t0, get_user_func=_active_user) is None
    assert fake.kv.get(f"token_family_revoked:{fam}") is not None, "family 作废键必须落库"
    assert fake.kv.get(f"token_blacklist:{_jti_of(t1)}") is not None, "最新 jti 拉黑键必须落库"

    # 连坐后最新 token（携带 fam claim）再刷新仍被拒
    assert await AuthService.refresh_access_token(t1, get_user_func=_active_user) is None


@pytest.mark.asyncio
async def test_full_impl_other_family_unaffected(monkeypatch):
    """全真模式复验跨族隔离：A 族连坐键落库，B 族键不受影响。"""
    _install(monkeypatch)
    fake = _install_fake_redis(monkeypatch)
    _, t0_a = await _login_pair(user_id=1)
    _, refresh_b = await _login_pair(user_id=2)
    fam_a = _fam_of(t0_a)
    fam_b = _fam_of(refresh_b)

    await AuthService.refresh_access_token(t0_a, get_user_func=_active_user)
    assert await AuthService.refresh_access_token(t0_a, get_user_func=_active_user) is None

    result_b = await AuthService.refresh_access_token(refresh_b, get_user_func=_active_user)
    assert result_b is not None
    assert fake.kv.get(f"token_family_revoked:{fam_a}") is not None
    assert fake.kv.get(f"token_family_revoked:{fam_b}") is None, "B 族不得被写作废键"
