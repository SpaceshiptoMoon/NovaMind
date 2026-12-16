"""Wiki 页面热度统计（Redis ZSET，best-effort）：阅读路径埋点自增，lint hot_stale（F1）读 top-N。

键 ``wiki:heat:{kb_id}``，member=slug，score=阅读次数；按 KB 分片、不设 TTL
（长期累积信号）。热度是维护优先级信号而非关键路径：Redis 不可用时静默降级，
绝不阻塞阅读，也不让 lint 误报。
"""
from novamind.core.middleware.structured_logging import get_logger

logger = get_logger(__name__)

HEAT_KEY_PREFIX = "wiki:heat:"


def _heat_key(kb_id: int) -> str:
    """热度 ZSET 的 Redis 键名。"""
    return f"{HEAT_KEY_PREFIX}{kb_id}"


async def record_page_view(kb_id: int, slug: str) -> None:
    """页面阅读埋点：score +1（best-effort，失败仅告警不抛）。"""
    try:
        from novamind.shared.storage.client_factory import get_redis_client

        redis = await get_redis_client()
        await redis.redis_client.zincrby(_heat_key(kb_id), 1, slug)
    except Exception as e:
        logger.warning("wiki 热度埋点失败（忽略）", kb_id=kb_id, slug=slug, error=str(e))


async def top_viewed_slugs(kb_id: int, limit: int = 20) -> list[str]:
    """按热度降序取 top-N slug（Redis 不可用返回空表，调用方按无信号处理）。"""
    try:
        from novamind.shared.storage.client_factory import get_redis_client

        redis = await get_redis_client()
        rows = await redis.redis_client.zrevrange(_heat_key(kb_id), 0, max(limit - 1, 0))
        return [r.decode() if isinstance(r, bytes) else str(r) for r in rows]
    except Exception as e:
        logger.warning("wiki 热度读取失败（返回空）", kb_id=kb_id, error=str(e))
        return []
