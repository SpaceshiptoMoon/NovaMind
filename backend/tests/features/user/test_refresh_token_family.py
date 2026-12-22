"""refresh token family（轮换链追踪）回归测试。

背景：刷新轮换只拉黑当前旧 jti——被盗用的旧 token 再现时仅拒绝该次请求，
盗贼手里更新的那枚 token 仍可继续换新。family（fam claim + Redis 登记链）
补上「复用连坐」：已轮换 token 复用/家族 jti 不一致 → 整条链作废。

验证核心不变量：
1. 登录/轮换写入 fam claim 且轮换透传同一 fam、family 当前 jti 随轮换推进；
2. 已轮换旧 token 复用 → 连坐（family 作废 + 最新 jti 拉黑），且连坐后
   盗贼手里的最新 token 也被拒；
3. 连坐幂等（重复触发无害）；
4. 显式 logout（带 refresh token）杀整条链；
5. 存量无 fam 旧 token 平滑过渡（走现状逻辑不误拒）。
"""

import time

import pytest
from novamind.features.user.services.auth_service import AuthService

pytestmark = pytest.mark.unit


class _FakeFamilyStore:
    """auth_service 命名空间内四个黑名单原语的内存假实现（含 jti 黑名单）。"""

    def __init__(self):
        self.family_current: dict[str, str] = {}
        self.family_revoked: set[str] = set()
        self.revoked_jtis: set[str] = set()
        self.user_blacklist: dict[int, int] = {}  # user_id -> iat 墙（N-02 用例写）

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


# 模块导入期捕获原始 classmethod 描述符，供全真实现用例还原（N-02 用例）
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
        # 家族用例不涉及用户级黑名单（wall 恒空）；token 级语义与 is_token_revoked 等价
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
    # create_refresh_token 函数体内懒 import（调用时读 blacklist 模块属性）
    monkeypatch.setattr(blacklist_mod, "set_token_family_current_jti", store.set_current)
    # revoke_token/_add_user_token 直连 Redis → 打桩为内存记录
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


async def _login_pair() -> tuple[str, str]:
    return await AuthService.create_token_pair(
        user_id=1, username="u", email="u@t.com", role_code="viewer"
    )


def _jti_of(refresh_token: str) -> str:
    return AuthService._decode_token(refresh_token)["jti"]


def _fam_of(refresh_token: str) -> str:
    return AuthService._decode_token(refresh_token)["fam"]


@pytest.mark.asyncio
async def test_login_and_rotation_share_family(monkeypatch):
    """登录写入 fam；轮换透传同一 fam 且 family 当前 jti 推进到新 token。"""
    store = _install(monkeypatch)
    access, refresh = await _login_pair()

    fam = _fam_of(refresh)
    assert fam and store.family_current[fam] == _jti_of(refresh)

    result = await AuthService.refresh_access_token(refresh, get_user_func=_active_user)
    assert result is not None
    _, new_refresh, _ = result
    assert _fam_of(new_refresh) == fam, "轮换必须透传同一 family"
    assert store.family_current[fam] == _jti_of(new_refresh)
    assert _jti_of(refresh) in store.revoked_jtis, "旧 jti 轮换时拉黑"


@pytest.mark.asyncio
async def test_rotated_token_reuse_revokes_whole_family(monkeypatch):
    """已轮换旧 token 复用 → 连坐：family 作废 + 最新 jti 拉黑，最新 token 也被拒。"""
    store = _install(monkeypatch)
    _, refresh = await _login_pair()
    old_refresh = refresh

    result = await AuthService.refresh_access_token(old_refresh, get_user_func=_active_user)
    _, newest_refresh, _ = result

    # 盗贼用旧 token 复用
    reused = await AuthService.refresh_access_token(old_refresh, get_user_func=_active_user)
    assert reused is None, "复用已轮换 token 必须被拒"
    fam = _fam_of(newest_refresh)
    assert fam in store.family_revoked, "连坐必须标记 family 作废"
    newest_jti = _jti_of(newest_refresh)
    assert newest_jti in store.revoked_jtis, "连坐必须拉黑盗贼手里的最新 jti"

    # 连坐后盗贼手里的最新 token 再刷新也被拒（幂等：再次触发连坐不报错）
    assert await AuthService.refresh_access_token(newest_refresh, get_user_func=_active_user) is None
    assert await AuthService.refresh_access_token(newest_refresh, get_user_func=_active_user) is None


@pytest.mark.asyncio
async def test_family_jti_mismatch_denied(monkeypatch):
    """黑名单条目缺失时的兜底：family 当前 jti 与请求 jti 不一致 → 连坐拒绝。"""
    store = _install(monkeypatch)
    _, refresh = await _login_pair()
    fam = _fam_of(refresh)

    # 伪造：family 登记指向另一枚 jti（模拟黑名单 7 天 TTL 过期后旧 token 复用）
    store.family_current[fam] = "some-other-jti"

    result = await AuthService.refresh_access_token(refresh, get_user_func=_active_user)
    assert result is None
    assert fam in store.family_revoked


@pytest.mark.asyncio
async def test_logout_kills_family_chain(monkeypatch):
    """显式登出（带 refresh token）连坐杀链：同 family 再刷新被拒。"""
    store = _install(monkeypatch)
    _, refresh = await _login_pair()
    fam = _fam_of(refresh)

    await AuthService.logout(refresh)

    assert fam in store.family_revoked
    assert await AuthService.refresh_access_token(refresh, get_user_func=_active_user) is None


@pytest.mark.asyncio
async def test_legacy_token_without_fam_passes_through(monkeypatch):
    """存量无 fam 旧 token 平滑过渡：走现状逻辑不误拒、不写 family。"""
    store = _install(monkeypatch)

    # 直接签发（走当前代码会带 fam）→ 手工构造无 fam 的 payload 模拟存量 token
    access, refresh = await _login_pair()
    payload = AuthService._decode_token(refresh)
    payload.pop("fam")
    real_encode = AuthService._decode_token

    def _fake_decode(token):
        if token == refresh:
            return payload
        return real_encode(token)

    monkeypatch.setattr(AuthService, "_decode_token", staticmethod(_fake_decode))

    result = await AuthService.refresh_access_token(refresh, get_user_func=_active_user)
    assert result is not None, "存量无 fam token 必须平滑通过"
    _, new_refresh, _ = result
    # 新签发的 token 带新 fam（新 family），不影响旧链语义
    assert _fam_of(new_refresh)


# ==================== N-02：刷新路径接入用户级黑名单 ====================


class _FakePipeline:
    """非事务 pipeline 替身：收集命令，execute 时执行（写落库、读出结果）。"""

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
    """N-02 全真实现模式：黑名单原语从家族打桩还原，Redis 走内存假库。

    在 ``_install`` 之后调用；还原 auth_service 命名空间内的原始 classmethod
    与 blacklist 模块函数，使刷新/吊销链路运行生产代码路径。
    """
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
async def test_password_change_blacklist_denies_refresh(monkeypatch):
    """正例：改密拉黑（iat 墙）后，黑名单前签发的 refresh 刷新被拒。"""
    store = _install(monkeypatch)
    _install_fake_redis(monkeypatch)
    _, refresh = await _login_pair()

    # 墙时刻取 iat+3600，规避同秒边界（黑名单必然晚于签发）
    from unittest.mock import patch

    import novamind.features.user.services.auth_service as auth_mod

    with patch.object(auth_mod.time, "time", return_value=time.time() + 3600):
        await AuthService.blacklist_all_user_tokens(1)

    result = await AuthService.refresh_access_token(refresh, get_user_func=_active_user)
    assert result is None, "改密拉黑后旧 refresh 必须被拒（否则可无限续期）"


@pytest.mark.asyncio
async def test_refresh_issued_after_blacklist_passes(monkeypatch):
    """反例：黑名单墙之后新登录签发的 refresh（iat 晚于墙）刷新不受影响。

    D-7 修复后墙 = 拉黑时刻 +1 秒（宁可多杀不可漏杀）：与拉黑同秒的重登
    token 会被墙杀掉（「改密后当前会话整体重登」的明示取舍）。写墙时刻
    回拨 10 秒，使墙严格早于新登录 iat（PyJWT 解码要求 iat ≤ 当前时间，
    不能前移 iat 模拟「墙后登录」）；同秒/次秒的精确边界由
    test_blacklist_wall_same_second.py 在原语层覆盖。
    """
    import time as time_mod
    from unittest.mock import patch

    import novamind.features.user.services.auth_service as auth_mod

    store = _install(monkeypatch)
    _install_fake_redis(monkeypatch)

    # 写墙时刻回拨 10 秒 → 墙 = 真实当前秒 - 9，新登录 iat 严格晚于墙
    with patch.object(auth_mod.time, "time", return_value=time_mod.time() - 10):
        await AuthService.blacklist_all_user_tokens(1)

    access, refresh = await _login_pair()
    result = await AuthService.refresh_access_token(refresh, get_user_func=_active_user)
    assert result is not None, "拉黑后重新登录（晚于墙）签发的 refresh 不应被 iat 墙误拒"


@pytest.mark.asyncio
async def test_revoke_all_user_sessions_revokes_everything(monkeypatch):
    """统一吊销入口：全部已登记 jti 拉黑、user_tokens 记录删除、iat 墙就位。"""
    store = _install(monkeypatch)
    fake = _install_fake_redis(monkeypatch)
    _, refresh1 = await _login_pair()
    _, refresh2 = await _login_pair()

    revoked = await AuthService.revoke_all_user_sessions(1)

    assert revoked == 2
    assert fake.kv.get(f"token_blacklist:{_jti_of(refresh1)}") == "1"
    assert fake.kv.get(f"token_blacklist:{_jti_of(refresh2)}") == "1"
    assert not [k for k in fake.kv if k.startswith("user_tokens:1:")], "user_tokens 记录应删除"
    assert fake.kv.get("user_blacklist:1") is not None, "iat 黑名单墙应就位"
    assert await AuthService.refresh_access_token(refresh1, get_user_func=_active_user) is None
    assert await AuthService.refresh_access_token(refresh2, get_user_func=_active_user) is None


@pytest.mark.asyncio
async def test_revoke_all_sessions_redis_failure_not_silent(monkeypatch):
    """Redis 故障时统一吊销入口必须报错而非假成功（与 logout_all_sessions 语义一致）。"""
    import novamind.core.auth.blacklist as blacklist_mod

    store = _install(monkeypatch)

    async def _boom():
        raise ConnectionError("redis down")

    monkeypatch.setattr(blacklist_mod, "get_raw_redis", _boom)
    monkeypatch.setattr(blacklist_mod, "_raw_redis", _boom)

    from novamind.features.user.exceptions import AuthenticationError

    with pytest.raises(AuthenticationError):
        await AuthService.revoke_all_user_sessions(1)


@pytest.mark.asyncio
async def test_revoke_all_sessions_disconnects_ws(monkeypatch):
    """M-02 接线：统一吊销入口断开该用户的 WS 长连接，他人连接不受影响。"""
    from novamind.core.ws.connection_manager import manager as ws_manager

    store = _install(monkeypatch)
    _install_fake_redis(monkeypatch)

    class _CloseOnlyWS:
        def __init__(self):
            self.close_calls: list[int] = []

        async def close(self, code=1000):
            self.close_calls.append(code)

    target_ws, other_ws = _CloseOnlyWS(), _CloseOnlyWS()
    ws_manager._connections.clear()
    try:
        ws_manager._connections[1] = {target_ws}
        ws_manager._connections[2] = {other_ws}

        await AuthService.revoke_all_user_sessions(1)

        assert target_ws.close_calls == [4401], "吊销用户的长连接应被断开"
        assert other_ws.close_calls == [], "他人连接不应被误断"
        assert 1 not in ws_manager._connections
    finally:
        ws_manager._connections.clear()
