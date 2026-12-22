"""logout_all_sessions 大键分批回归测试。

背景：全量吊销原实现先把 scan_iter 命中的全部键收进内存再一次性 pipeline
拉黑 + 整表 DELETE，会话极多的用户（Redis 大键）下内存驻留与单命令体积
无界。修复后边扫描边分批（每 LOGOUT_ALL_BATCH_SIZE 个 jti 一批）。

验证核心不变量：
1. 1200 个会话键 → 全部拉黑 + 全部删除，pipeline 恰好 ceil(1200/500)=3 批，
   每次 DELETE 键数不超批大小（内存/往返有界）；
2. 小量会话（<批大小）不回归：仍单批完成，行为与修复前一致；
3. 零会话不触发任何 pipeline/DELETE（空集不假成功也不空跑）。
"""

import fnmatch

import pytest
from novamind.features.user.services.auth_service import AuthService

pytestmark = pytest.mark.unit

USER_ID = 7
USER_TOKENS_PREFIX = "user_tokens:7:"
TOKEN_BLACKLIST_PREFIX = "token_blacklist:"


class _RecordingPipeline:
    """pipeline 假实现：记录宿主的 execute 调用次数（批次计数的观测点）。"""

    def __init__(self, owner: "_FakeBatchRedis"):
        self._owner = owner
        self._ops: list[tuple] = []

    def setex(self, key, ttl, value):
        self._ops.append(("setex", key, ttl, value))

    async def execute(self):
        self._owner.pipeline_executes += 1
        for op in self._ops:
            if op[0] == "setex":
                await self._owner.setex(op[1], op[2], op[3])

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeBatchRedis:
    """裸 redis-py 假实现：记录 pipeline 批次与每次 DELETE 的键数（bytes 键）。"""

    def __init__(self):
        self.kv: dict[bytes, str] = {}
        self.ttls: dict[bytes, int] = {}
        self.pipeline_executes = 0
        self.delete_calls: list[list[bytes]] = []

    async def setex(self, key, ttl, value):
        key_b = key if isinstance(key, bytes) else key.encode("utf-8")
        self.kv[key_b] = value if isinstance(value, str) else str(value)
        self.ttls[key_b] = ttl

    async def delete(self, *keys):
        self.delete_calls.append(list(keys))
        n = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                n += 1
        return n

    async def scan_iter(self, match=None, count=None):
        for k in list(self.kv):
            if fnmatch.fnmatchcase(k.decode("utf-8"), match):
                yield k

    def pipeline(self, transaction=False):
        return _RecordingPipeline(self)


def _install_fake_redis(monkeypatch) -> _FakeBatchRedis:
    """把 blacklist 模块的 get_raw_redis 打桩为内存假库（方法内懒 import 命中）。"""
    import novamind.core.auth.blacklist as blacklist_mod

    fake = _FakeBatchRedis()

    async def _fake_raw_redis():
        return fake

    monkeypatch.setattr(blacklist_mod, "get_raw_redis", _fake_raw_redis)
    monkeypatch.setattr(blacklist_mod, "_raw_redis", _fake_raw_redis)
    return fake


def _seed_sessions(fake: _FakeBatchRedis, count: int) -> list[str]:
    """预置 count 个会话键（bytes，模拟 decode_responses=False 裸客户端）。"""
    jtis = []
    for i in range(count):
        jti = f"jti-{i:06d}"
        jtis.append(jti)
        fake.kv[f"{USER_TOKENS_PREFIX}{jti}".encode()] = "3600"
    return jtis


@pytest.mark.asyncio
async def test_large_key_revoked_in_batches(monkeypatch):
    """正例：1200 个会话键全量撤销，分 3 批 pipeline，单批 DELETE 有界。"""
    fake = _install_fake_redis(monkeypatch)
    jtis = _seed_sessions(fake, 1200)

    revoked = await AuthService.logout_all_sessions(USER_ID)

    assert revoked == 1200, "返回值语义不变：撤销总数"
    # 全部拉黑且 TTL 为黑名单默认值
    for jti in jtis:
        key = f"{TOKEN_BLACKLIST_PREFIX}{jti}".encode()
        assert fake.kv.get(key) == "1", f"{jti} 应已拉黑"
        assert fake.ttls.get(key) == AuthService.BLACKLIST_DEFAULT_TTL
    # 全部 user_tokens 键删除
    assert not [k for k in fake.kv if k.startswith(USER_TOKENS_PREFIX.encode("utf-8"))]
    # 批次数 ≥3：ceil(1200/500)=3，分批确实发生
    assert fake.pipeline_executes >= 3
    assert fake.pipeline_executes == 3, "1200 个 jti 恰好 3 批（500/500/200）"
    # 每次 DELETE 键数不超批大小（单命令体积有界）
    for call in fake.delete_calls:
        assert len(call) <= AuthService.LOGOUT_ALL_BATCH_SIZE


@pytest.mark.asyncio
async def test_small_session_set_single_batch_no_regression(monkeypatch):
    """回归：小量会话（<批大小）仍单批完成，全部撤销且不误伤。"""
    fake = _install_fake_redis(monkeypatch)
    jtis = _seed_sessions(fake, 3)

    revoked = await AuthService.logout_all_sessions(USER_ID)

    assert revoked == 3
    for jti in jtis:
        assert fake.kv.get(f"{TOKEN_BLACKLIST_PREFIX}{jti}".encode()) == "1"
    assert not [k for k in fake.kv if k.startswith(USER_TOKENS_PREFIX.encode("utf-8"))]
    assert fake.pipeline_executes == 1, "小量会话不应拆多批（修复前单 pipeline 语义保持）"
    assert len(fake.delete_calls) == 1


@pytest.mark.asyncio
async def test_no_sessions_returns_zero_without_writes(monkeypatch):
    """反例：零会话返回 0，不触发任何 pipeline/DELETE（空集不空跑）。"""
    fake = _install_fake_redis(monkeypatch)

    revoked = await AuthService.logout_all_sessions(USER_ID)

    assert revoked == 0
    assert fake.pipeline_executes == 0
    assert fake.delete_calls == []
