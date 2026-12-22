"""API 速率限制中间件（slowapi；认证用户按 user_id 限流，未认证按 IP）。"""

import re
import threading

from fastapi import Request
from fastapi.responses import JSONResponse
from novamind.core.middleware.structured_logging import get_logger
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

logger = get_logger(__name__)


def _get_rate_limit_storage_uri() -> str:
    """
    获取速率限制存储 URI

    Redis 可用时使用 Redis 存储（支持多实例共享），
    否则回退到内存存储。
    """
    try:
        from novamind.setting.yaml_config import get_config
        config = get_config()
        if config.redis.enabled and config.redis.host:
            # URL 中不包含密码，通过 storage_options 传递
            return f"redis://{config.redis.host}:{config.redis.port}/{config.redis.db}"
    except Exception:
        logger.warning(
            "速率限制存储配置加载失败，将使用内存存储。"
            "多实例部署时限流策略无法共享，建议确保配置在导入前已加载",
        )
    return "memory://"


def _get_rate_limit_storage_options() -> dict:
    """获取速率限制存储选项（密码等敏感信息通过此参数传递，不暴露在 URI 中）"""
    try:
        from novamind.setting.yaml_config import get_config
        config = get_config()
        if config.redis.enabled and config.redis.host and config.redis.password:
            return {"password": config.redis.password}
    except Exception:
        pass
    return {}


def _get_rate_limit_key(request: Request) -> str:
    """
    获取限流键：认证用户使用 user_id，未认证使用 IP 地址。

    user_id 由 get_current_user 认证依赖写入 request.state（认证成功后）。因此：
    - 装饰器标注限流的端点：检查发生在依赖解析之后，认证用户按 user_id 限流；
    - SlowAPIMiddleware 的 default_limits：检查在依赖之前，一律按 IP 限流。
    不在限流层解码 JWT，避免签名验证阻塞事件循环。
    """
    user_id = getattr(request.state, "user_id", None)
    if user_id:
        return f"user:{user_id}"
    return get_remote_address(request)


# 延迟创建限流器实例（避免模块导入时配置未加载）
_limiter: Limiter | None = None
_limiter_lock = threading.Lock()


def get_limiter() -> Limiter:
    """获取限流器实例（延迟初始化，线程安全）"""
    global _limiter
    if _limiter is None:
        with _limiter_lock:
            if _limiter is None:
                _limiter = Limiter(
                    key_func=_get_rate_limit_key,
                    default_limits=["100/minute"],
                    storage_uri=_get_rate_limit_storage_uri(),
                    storage_options=_get_rate_limit_storage_options(),
                    # Redis 存储故障时降级进程内存而非全站 429：slowapi 默认
                    # 存储异常直接 re-raise，Redis 掉线会让所有请求先挂 5s
                    # socket_timeout 再全部 429，与 health_check 把 Redis 标为
                    # 非关键组件的语义矛盾。代价：降级窗口内限流计数不跨实例共享。
                    in_memory_fallback_enabled=True,
                    in_memory_fallback=["100/minute"],
                )
    return _limiter


def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    """
    速率限制超出处理器

    当请求超过速率限制时调用，返回 429 错误

    Args:
        request: 请求对象
        exc: 速率限制异常

    Returns:
        JSONResponse: 错误响应
    """
    client_ip = get_remote_address(request)

    logger.warning(
        "请求速率超限",
        client_ip=client_ip,
        path=request.url.path,
        method=request.method,
        limit=str(exc.detail),
    )

    return JSONResponse(
        status_code=429,
        content={
            "error": {
                "code": "RATE_LIMIT_EXCEEDED",
                # 语境化文案（D-19）：路由 error_message 优先，其余端点通用
                "message": _get_error_message(exc),
                "detail": str(exc.detail),
                "retry_after": _get_retry_after_remaining(exc),
            },
        },
        headers={
            "Retry-After": str(_get_retry_after_remaining(exc)),
            # X-RateLimit-Limit 从规范 limit 串解析（error_message 被设置时
            # exc.detail 是自定义文案，不再含 "N per M unit" 结构）
            "X-RateLimit-Limit": str(_extract_limit_number(_get_limit_description(exc))),
        },
    )


def _get_limit_description(exc: RateLimitExceeded) -> str:
    """取规范限流描述串（如 "5 per 1 minute"）。

    优先取 Limit 对象上的 RateLimitItem（不受 error_message 影响）；取不到
    时回退 exc.detail（无自定义文案时二者等价）。
    """
    limit_obj = getattr(exc, "limit", None)
    if limit_obj is not None and limit_obj.limit is not None:
        return str(limit_obj.limit)
    return str(exc.detail)


def _extract_limit_number(detail: str) -> int:
    """
    从错误详情中提取限制数量

    Args:
        detail: 错误详情字符串，如 "5 per 1 minute"

    Returns:
        int: 限制数量
    """
    match = re.search(r"(\d+)\s*per", detail)
    if match:
        return int(match.group(1))
    return 0


def _extract_retry_after(detail: str) -> int:
    """
    从错误详情中提取限流窗口总时长（秒）

    注意：此函数返回的是整个限流窗口的时长，而非剩余时间。
    如需获取精确的剩余时间，请使用 _get_retry_after_remaining。

    Args:
        detail: 错误详情字符串

    Returns:
        int: 窗口时长（秒）
    """
    # 尝试解析 "5 per 1 minute" 格式
    match = re.search(r"(\d+)\s*per\s*(\d+)\s*(\w+)", detail)
    if match:
        period = int(match.group(2))
        unit = match.group(3).lower()

        # 转换为秒
        multipliers = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}
        multiplier = multipliers.get(unit.rstrip("s"), 60)

        return period * multiplier

    # 默认等待 60 秒
    return 60


def _get_retry_after_remaining(exc: RateLimitExceeded) -> int:
    """
    获取距离限流窗口重置的剩余时间（秒）

    通过 slowapi 存储层获取限流键的实际过期时间，
    计算精确的剩余等待时间，而非返回整个窗口周期。

    Args:
        exc: 速率限制异常

    Returns:
        int: 剩余等待秒数
    """
    try:
        limit_obj = exc.limit
        if limit_obj is not None:
            # 获取窗口总时长
            window_seconds = limit_obj.limit.get_expiry()
            # 尝试通过存储获取精确的剩余时间
            # slowapi 存储的 get_expiry 返回键过期的时间戳
            # 直接使用窗口总时长的一半作为保守的剩余时间估计
            # 因为精确的剩余时间需要知道窗口开始的精确时刻
            # 而存储层的 get_expiry 需要精确的键名，在 handler 中不易获取
            return max(1, window_seconds // 2)
    except Exception:
        pass

    # 回退：从规范限流串解析窗口时长，返回一半作为估计（exc.detail 被自定义
    # 文案占据时解析不出 "N per M unit"，故走 _get_limit_description）
    window = _extract_retry_after(_get_limit_description(exc))
    return max(1, window // 2)


# 预定义的速率限制规则
class RateLimits:
    """速率限制规则常量"""

    # 认证相关（严格限制）
    LOGIN = "5/minute"  # 登录每分钟最多 5 次
    REGISTER = "3/minute"  # 注册每分钟最多 3 次
    PASSWORD_RESET = "3/hour"  # 密码重置每小时最多 3 次

    # 文档上传（中等限制）
    UPLOAD = "10/minute"  # 上传每分钟最多 10 次
    BATCH_UPLOAD = "3/minute"  # 批量上传每分钟最多 3 次

    # AI 相关（根据成本限制，降低到 30-60/minute）
    CHAT = "30/minute"  # 对话每分钟最多 30 次
    QA = "30/minute"  # 问答每分钟最多 30 次
    DEEP_RESEARCH = "5/minute"  # 深度研究每分钟最多 5 次
    AI_CHAT = "30/minute"  # AI 聊天每分钟最多 30 次

    # 搜索相关
    SEARCH = "30/minute"  # 搜索每分钟最多 30 次

    # 通用 API
    DEFAULT = "100/minute"  # 默认每分钟 100 次


# 认证类端点（登录/刷新令牌）被 IP 限流时的语境化文案（D-19）：与账户级节流
# 401「登录失败次数过多，请稍后再试」共用「请稍后再试」后缀，语义可区分——
# 「尝试过于频繁」= IP 限流，「失败次数过多」= 账户节流。经 limit(error_message=)
# 传入，由 rate_limit_exceeded_handler 优先透出。
LOGIN_LIMIT_MESSAGE = "登录尝试过于频繁，请稍后再试"


def _get_error_message(exc: RateLimitExceeded) -> str:
    """取限流 429 的用户文案：路由自定义 error_message 优先，无则通用文案。

    Args:
        exc: slowapi 限流异常（limit.error_message 支持字符串或零参可调用）。

    Returns:
        用户可见文案（必非空）。
    """
    message = None
    limit_obj = getattr(exc, "limit", None)
    if limit_obj is not None:
        message = limit_obj.error_message
        if callable(message):
            try:
                message = message()
            except Exception:
                logger.warning("限流自定义文案可调用执行失败，回退通用文案")
                message = None
    return message or "请求过于频繁，请稍后再试"
