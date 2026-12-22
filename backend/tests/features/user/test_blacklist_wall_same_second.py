"""用户级 iat 时间戳墙同秒边界回归（审计 D-7）。

背景：``blacklist_all_user_tokens`` 原写当前秒为墙，读侧判定
``token_iat < wall``（严格小于）下，与吊销同秒签发的 access（iat == wall）
不被杀，撑到自然过期。

不变量（失败方向安全：宁可多杀不可漏杀）：
1. token 签发与拉黑同秒 → 旧 access 被拒（墙前移 1 秒后 iat < wall 成立）；
2. 墙写入时刻之前签发的 token 一律被拒；
3. 晚于墙 1 秒起签发的新 token 放行（不误伤吊销后的新登录）；
4. 读侧无 token_iat 时仍按命中处理（fail-close 语义不变）。

时间经 monkeypatch ``time.time`` 固定为同秒，Redis 用最小 setex/get 替身。
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from novamind.core.auth import blacklist as bl
from novamind.features.user.services.auth_service import AuthService

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class _FakeRawRedis:
    """最小裸客户端替身：实现墙读写（setex/get）与合并查询 pipeline。"""

    def __init__(self):
        self.store: dict[str, str] = {}
        self.last_setex: tuple[str, int, str] | None = None

    async def setex(self, key: str, ttl: int, value: str) -> None:
        self.last_setex = (key, ttl, value)
        self.store[key] = value

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def exists(self, key: str) -> int:
        return 1 if key in self.store else 0

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                removed += 1
        return removed

    def pipeline(self, transaction: bool = True):
        assert transaction is False, "黑名单查询应使用非事务 pipeline"
        owner = self
        ops: list[tuple[str, str]] = []

        class _Pipe:
            def exists(self, key: str) -> _Pipe:
                ops.append(("exists", key))
                return self

            def get(self, key: str) -> _Pipe:
                ops.append(("get", key))
                return self

            async def execute(self) -> list:
                return [
                    (1 if key in owner.store else 0) if op == "exists" else owner.store.get(key)
                    for op, key in ops
                ]

        return _Pipe()


@pytest.fixture
def raw_redis(monkeypatch):
    fake = _FakeRawRedis()

    async def _get():
        return fake

    monkeypatch.setattr(bl, "get_raw_redis", _get)
    monkeypatch.setattr(bl, "_raw_redis", _get)
    return fake


def _freeze_time(monkeypatch, now: float) -> None:
    """固定 auth_service 写墙时的 time.time（写侧模块级 import time）。"""
    monkeypatch.setattr(
        "novamind.features.user.services.auth_service.time",
        SimpleTime(now),
    )


class SimpleTime:
    """time 模块替身：只暴露 time()（AuthService 写墙仅用此函数）。"""

    def __init__(self, now: float):
        self._now = now

    def time(self) -> float:
        return self._now


async def test_same_second_token_rejected(raw_redis, monkeypatch):
    """签发与拉黑同秒（iat == 原墙）→ 旧 access 被拒。"""
    _freeze_time(monkeypatch, 1000.9)  # 秒内时刻，iat 同为 1000

    await AuthService.blacklist_all_user_tokens(42)

    assert raw_redis.last_setex is not None
    wall = int(raw_redis.last_setex[2])
    assert wall == 1001  # 墙已前移 1 秒
    assert await bl.is_user_blacklisted(42, token_iat=1000) is True
    # 等价性：合并 pipeline 查询同判定
    revoked, user_blacklisted = await bl.check_auth_blacklists("jti-x", 42, token_iat=1000)
    assert (revoked, user_blacklisted) == (False, True)


async def test_pre_revocation_tokens_rejected(raw_redis, monkeypatch):
    """墙前签发的 token 一律被拒。"""
    _freeze_time(monkeypatch, 1000.0)
    await AuthService.blacklist_all_user_tokens(42)

    for iat in (999, 995, 0):
        assert await bl.is_user_blacklisted(42, token_iat=iat) is True


async def test_new_token_after_wall_allowed(raw_redis, monkeypatch):
    """晚于墙 1 秒签发的新 token 放行（不误伤吊销后的新登录）。"""
    _freeze_time(monkeypatch, 1000.0)  # 墙 = 1001
    await AuthService.blacklist_all_user_tokens(42)

    assert await bl.is_user_blacklisted(42, token_iat=1001) is False
    assert await bl.is_user_blacklisted(42, token_iat=1002) is False


async def test_missing_iat_still_fail_closed(raw_redis, monkeypatch):
    """无 token_iat 时命中即拒（原 fail-close 语义不变）。"""
    _freeze_time(monkeypatch, 1000.0)
    await AuthService.blacklist_all_user_tokens(42)

    assert await bl.is_user_blacklisted(42) is True
    _, user_blacklisted = await bl.check_auth_blacklists("jti-x", 42)
    assert user_blacklisted is True


async def test_clear_blacklist_reopens(raw_redis, monkeypatch):
    """清墙后各时刻 token 均放行（重新激活路径不误伤）。"""
    _freeze_time(monkeypatch, 1000.0)
    await AuthService.blacklist_all_user_tokens(42)
    await AuthService.clear_user_blacklist(42)

    assert await bl.is_user_blacklisted(42, token_iat=1000) is False


async def test_write_failure_propagates(raw_redis, monkeypatch):
    """墙写失败必须报错（静默等于没拉黑）——写侧既有语义保持。"""
    broken = _FakeRawRedis()
    broken.setex = AsyncMock(side_effect=ConnectionError("redis down"))

    async def _get():
        return broken

    monkeypatch.setattr(bl, "get_raw_redis", _get)
    _freeze_time(monkeypatch, 1000.0)

    from novamind.features.user.exceptions import TokenInvalidError

    with pytest.raises((ConnectionError, TokenInvalidError)):
        await AuthService.blacklist_all_user_tokens(42)
