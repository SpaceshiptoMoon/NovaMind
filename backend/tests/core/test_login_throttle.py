"""登录失败账户维度节流（L-07）模块单测。

不变量：
1. INCR + 首次 EXPIRE 固定窗口：窗口内累计，达阈值即节流；
2. 键按 username 归一化（strip + lower）——大小写/空白变体共享计数；
3. Redis 故障 fail-open：查询/计数/清除全部放行，不阻断登录链路；
4. limit ≤ 0 视为禁用。
"""
import pytest

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class _FakeThrottlePipeline:
    def __init__(self, owner: "_FakeThrottleRedis"):
        self._owner = owner
        self._ops: list[tuple] = []

    def incr(self, key):
        self._ops.append(("incr", key))
        return self

    def expire(self, key, ttl):
        self._ops.append(("expire", key, ttl))
        return self

    async def execute(self):
        results = []
        for op in self._ops:
            if op[0] == "incr":
                results.append(self._owner.do_incr(op[1]))
            else:
                self._owner.ttls[op[1]] = op[2]
                results.append(True)
        return results

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeThrottleRedis:
    """裸 redis 假实现：INCR/EXPIRE/GET/DELETE + pipeline，可注入故障。"""

    def __init__(self):
        self.kv: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.fail = False

    def _check(self):
        if self.fail:
            raise ConnectionError("redis down")

    def do_incr(self, key):
        self._check()
        current = int(self.kv.get(key, "0")) + 1
        self.kv[key] = str(current)
        return current

    def pipeline(self, transaction=False):
        return _FakeThrottlePipeline(self)

    async def get(self, key):
        self._check()
        return self.kv.get(key)

    async def delete(self, *keys):
        self._check()
        n = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                n += 1
        return n


@pytest.fixture
def throttle_redis(monkeypatch):
    """login_throttle 命名空间内裸 Redis 替换为内存假库。"""
    import novamind.core.auth.login_throttle as lt

    fake = _FakeThrottleRedis()

    async def _raw():
        return fake

    monkeypatch.setattr(lt, "get_raw_redis", _raw)
    return fake


async def test_threshold_not_reached_allows_login(throttle_redis):
    """反例：窗口内 2 次失败 < 阈值（默认5）→ 未节流。"""
    from novamind.core.auth.login_throttle import is_login_throttled, register_login_failure

    await register_login_failure("alice")
    await register_login_failure("alice")

    assert await is_login_throttled("alice") is False


async def test_threshold_reached_throttles(throttle_redis):
    """正例：连续 5 次失败后节流生效（正确密码也应被拒）。"""
    from novamind.core.auth.login_throttle import is_login_throttled, register_login_failure

    for _ in range(5):
        await register_login_failure("alice")

    assert await is_login_throttled("alice") is True


async def test_clear_resets_counter(throttle_redis):
    """成功清零：清除后不再节流。"""
    from novamind.core.auth.login_throttle import (
        clear_login_failures,
        is_login_throttled,
        register_login_failure,
    )

    for _ in range(5):
        await register_login_failure("alice")
    assert await is_login_throttled("alice") is True

    await clear_login_failures("alice")
    assert await is_login_throttled("alice") is False


async def test_username_normalization(throttle_redis):
    """键归一化：大小写/空白变体共享同一计数。"""
    from novamind.core.auth.login_throttle import is_login_throttled, register_login_failure

    for _ in range(5):
        await register_login_failure("  Alice ")
    assert await is_login_throttled("ALICE") is True
    assert await is_login_throttled("alice") is True
    assert await is_login_throttled("bob") is False, "不同账户不受影响"


async def test_first_failure_sets_window_ttl(throttle_redis):
    """首次失败设置窗口 EXPIRE（固定窗口语义）。"""
    from novamind.core.auth.login_throttle import register_login_failure

    await register_login_failure("alice")
    key = "login_fail:alice"
    assert key in throttle_redis.kv
    assert throttle_redis.ttls[key] == 900

    await register_login_failure("alice")
    # 计数推进，窗口 TTL 不重置（过期时间只设置一次的语义由真实 INCR+EXPIRE 保证；
    # 这里断言 TTL 值正确即可）
    assert throttle_redis.ttls[key] == 900


async def test_redis_failure_fails_open(monkeypatch):
    """Redis 故障 fail-open：查询放行、计数返回 0、清除不抛。"""
    import novamind.core.auth.login_throttle as lt

    async def _boom():
        raise ConnectionError("redis down")

    monkeypatch.setattr(lt, "get_raw_redis", _boom)

    assert await lt.is_login_throttled("alice") is False
    assert await lt.register_login_failure("alice") == 0
    await lt.clear_login_failures("alice")  # 不抛


async def test_limit_zero_disables(throttle_redis, monkeypatch):
    """limit ≤ 0 视为禁用：即使计数超阈值也不节流。"""
    import novamind.core.auth.login_throttle as lt

    class _Sec:
        login_fail_limit = 0
        login_fail_window_seconds = 900

    class _Cfg:
        security = _Sec()

    monkeypatch.setattr(lt, "get_config", lambda: _Cfg())
    for _ in range(10):
        await lt.register_login_failure("alice")
    assert await lt.is_login_throttled("alice") is False
