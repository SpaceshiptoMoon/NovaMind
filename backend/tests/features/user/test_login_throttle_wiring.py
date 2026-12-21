"""login_user 账户维度节流接线（L-07）回归测试。

不变量：
1. 同用户名连续失败达阈值后，正确密码也 401（节流先于凭证校验）；
2. 不同用户名互不影响；
3. 窗口内失败 < 阈值时正确密码登录成功且失败计数清零；
4. Redis 故障 fail-open：节流查询放行，登录链路不因节流基础设施阻断。
"""
from types import SimpleNamespace

import pytest
from novamind.features.user.exceptions import AuthenticationError
from novamind.features.user.services.user_service import UserService

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class _FakeThrottleRedis:
    """节流模块消费的裸 redis 假实现（INCR/EXPIRE pipeline + get/delete）。"""

    def __init__(self):
        self.kv: dict[str, str] = {}

    class _Pipe:
        def __init__(self, owner):
            self._owner = owner
            self._ops = []

        def incr(self, key):
            self._ops.append(("incr", key))
            return self

        def expire(self, key, ttl):
            self._ops.append(("noop",))
            return self

        async def execute(self):
            out = []
            for op in self._ops:
                if op[0] == "incr":
                    cur = int(self._owner.kv.get(op[1], "0")) + 1
                    self._owner.kv[op[1]] = str(cur)
                    out.append(cur)
                else:
                    out.append(True)
            return out

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    def pipeline(self, transaction=False):
        return self._Pipe(self)

    async def get(self, key):
        return self.kv.get(key)

    async def delete(self, *keys):
        n = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                n += 1
        return n


@pytest.fixture
def throttle_redis(monkeypatch):
    """把 user_service 命名空间的节流原语接到内存假库。"""
    import novamind.core.auth.login_throttle as lt

    fake = _FakeThrottleRedis()

    async def _raw():
        return fake

    monkeypatch.setattr(lt, "get_raw_redis", _raw)
    return fake


def _make_service(authenticate):
    """假 repository + 指定 authenticate 行为的 UserService（authenticate 须为 async）。"""

    class _FakeRepo:
        async def update_login_info(self, user_id, ip):
            return None

    svc = UserService(_FakeRepo())
    svc.authenticate_user = authenticate  # 实例级替换，绕开真实 DB 校验
    return svc


async def _ok_auth(username, password):
    """恒成功的 authenticate 替身。"""
    return _fake_user()


def _fake_user():
    return SimpleNamespace(
        id=1,
        username="alice",
        email="alice@t.com",
        role=None,
        status=1,
        must_change_password=False,
    )


@pytest.fixture(autouse=True)
def _stub_tokens(monkeypatch):
    """token 签发不触 Redis/YAML。"""

    async def _pair(**kwargs):
        return "access-x", "refresh-x"

    monkeypatch.setattr(
        "novamind.features.user.services.user_service.AuthService.create_token_pair",
        staticmethod(_pair),
    )


async def _fail(svc, username):
    """触发一次凭证失败（绕过 authenticate 的实例替换直接计数）。"""
    from novamind.core.auth.login_throttle import register_login_failure

    return await register_login_failure(username)


async def test_throttled_correct_password_rejected(throttle_redis):
    """正例：同用户名连续 5 次失败后，正确密码也 401。"""
    calls = {"n": 0}

    async def _always_ok(username, password):
        calls["n"] += 1
        return _fake_user()

    svc = _make_service(_always_ok)
    for _ in range(5):
        await _fail(svc, "alice")

    with pytest.raises(AuthenticationError) as exc_info:
        await svc.login_user("alice", "Right@123")
    assert "登录失败次数过多" in str(exc_info.value)
    assert calls["n"] == 0, "节流命中时不应触达凭证校验"


async def test_other_username_unaffected(throttle_redis):
    """正例：节流按账户隔离，不同用户名不受影响。"""
    svc = _make_service(_ok_auth)
    for _ in range(5):
        await _fail(svc, "alice")

    result = await svc.login_user("bob", "Whatever@1")
    assert result is not None


async def test_below_threshold_success_and_clears(throttle_redis):
    """反例：窗口内 2 次失败 < 阈值 → 正确密码登录成功且计数清零。"""
    from novamind.core.auth.login_throttle import is_login_throttled

    svc = _make_service(_ok_auth)
    await _fail(svc, "alice")
    await _fail(svc, "alice")

    result = await svc.login_user("alice", "Right@123")
    assert result is not None
    assert await is_login_throttled("alice") is False, "成功登录应清零失败计数"


async def test_redis_failure_fail_open(throttle_redis, monkeypatch):
    """反例：Redis 故障 → 节流 fail-open 放行，登录链路不断。"""
    import novamind.core.auth.login_throttle as lt

    async def _broken():
        raise ConnectionError("redis down")

    monkeypatch.setattr(lt, "get_raw_redis", _broken)

    svc = _make_service(_ok_auth)
    result = await svc.login_user("alice", "Right@123")
    assert result is not None, "Redis 故障不得阻断登录"


async def test_auth_failure_registers_counter(throttle_redis):
    """凭证失败经 login_user 抛出时计入失败计数（authenticate 抛 AuthenticationError）。"""
    from novamind.core.auth.login_throttle import is_login_throttled

    async def _bad_credentials(username, password):
        raise AuthenticationError("用户名或密码错误")

    svc = _make_service(_bad_credentials)
    for _ in range(5):
        with pytest.raises(AuthenticationError):
            await svc.login_user("alice", "Wrong@123")

    assert await is_login_throttled("alice") is True, "login_user 抛出的凭证失败必须计数"
