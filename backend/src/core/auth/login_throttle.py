"""登录失败账户维度节流（INCR + 首次 EXPIRE 固定窗口计数）。

IP 维度由 slowapi 限流覆盖；本模块补「多 IP 低速爆破同一账户」的账户轴。
键按 username 归一化（strip + lower）防大小写/空白变体绕过计数。

Redis 故障 fail-open（告警放行）：与 slowapi 的 in_memory 降级语义一致——
Redis 掉线不得演变成全站无法登录，IP 限流仍在。阈值/窗口经 SecurityConfig
（login_fail_limit / login_fail_window_seconds）配置，limit ≤ 0 视为禁用。
"""
from __future__ import annotations

from novamind.core.auth.blacklist import get_raw_redis
from novamind.core.middleware.structured_logging import get_logger
from novamind.setting.yaml_config import get_config

logger = get_logger(__name__)

# Redis 键前缀：login_fail:<normalized_username> -> 窗口内失败次数
LOGIN_FAIL_KEY_PREFIX = "login_fail:"


def _normalize_username(username: str | None) -> str:
    """账户维度键归一化：strip + lower，防大小写/空白变体绕过计数。"""
    return (username or "").strip().lower()


def _key_for(username: str | None) -> str:
    return f"{LOGIN_FAIL_KEY_PREFIX}{_normalize_username(username)}"


async def is_login_throttled(username: str | None) -> bool:
    """该账户窗口内失败次数已达阈值时返回 True（应拒绝本次登录尝试）。

    Redis 故障 fail-open：返回 False 放行并告警（IP 限流仍在）。
    """
    limit = int(get_config().security.login_fail_limit)
    if limit <= 0:
        return False
    try:
        client = await get_raw_redis()
        count = await client.get(_key_for(username))
        if count is None:
            return False
        return int(count) >= limit
    except Exception as e:
        logger.warning(
            "登录节流查询失败（fail-open 放行，IP 限流仍在）",
            error=str(e),
        )
        return False


async def register_login_failure(username: str | None) -> int:
    """记录一次登录失败，返回窗口内累计失败次数（首次失败设置窗口 EXPIRE）。

    Redis 故障 fail-open：返回 0 放行语义（不影响既有 AuthenticationError 抛出）。
    """
    window = int(get_config().security.login_fail_window_seconds)
    try:
        client = await get_raw_redis()
        key = _key_for(username)
        pipe = client.pipeline(transaction=False)
        pipe.incr(key)
        pipe.expire(key, window)
        results = await pipe.execute()
        return int(results[0])
    except Exception as e:
        logger.warning("登录失败计数写入失败（fail-open 忽略）", error=str(e))
        return 0


async def clear_login_failures(username: str | None) -> None:
    """登录成功后清除该账户失败计数（窗口内成功即重置爆破进度）。"""
    try:
        client = await get_raw_redis()
        await client.delete(_key_for(username))
    except Exception as e:
        logger.warning("登录失败计数清除失败", error=str(e))


__all__ = [
    "LOGIN_FAIL_KEY_PREFIX",
    "is_login_throttled",
    "register_login_failure",
    "clear_login_failures",
]
