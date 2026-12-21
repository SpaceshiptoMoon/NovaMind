"""异步数据库引擎与会话管理：engine 单例、会话工厂与 get_db 依赖。"""
import asyncio
import threading
from contextlib import asynccontextmanager
from urllib.parse import urlparse, urlunparse

from novamind.core.middleware.structured_logging import get_logger
from novamind.setting.yaml_config import get_config
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

logger = get_logger(__name__)

# 延迟初始化：避免模块导入时就创建连接
_engine = None
_session_factory = None
_async_engine_lock: asyncio.Lock | None = None
_engine_lock = threading.Lock()  # 同步函数使用的线程锁


def _get_async_lock() -> asyncio.Lock:
    """获取异步锁（延迟初始化）"""
    global _async_engine_lock
    if _async_engine_lock is None:
        _async_engine_lock = asyncio.Lock()
    return _async_engine_lock

# 同步驱动 → 异步驱动映射
ASYNC_DRIVER_MAP = {
    "postgresql": "postgresql+asyncpg",
    "mysql": "mysql+aiomysql",
    "sqlite": "sqlite+aiosqlite",
}


def _build_db_url(config) -> str:
    """
    构造异步数据库 URL

    自动将同步驱动 URL 转换为异步驱动 URL。
    如果 URL 已包含异步驱动前缀，则直接返回。

    Args:
        config: 应用配置对象

    Returns:
        异步数据库连接 URL
    """
    db_url = config.database.url
    parsed = urlparse(db_url)

    # 已包含已知异步驱动的 URL 直接返回（如 mysql+aiomysql://）
    async_schemes = set(ASYNC_DRIVER_MAP.values())
    if parsed.scheme in async_schemes:
        return db_url

    # 同步驱动转异步
    async_scheme = ASYNC_DRIVER_MAP.get(parsed.scheme, parsed.scheme)
    return urlunparse(parsed._replace(scheme=async_scheme))


def get_engine():
    """
    获取数据库引擎（延迟初始化，线程安全双重检查锁定）

    Returns:
        AsyncEngine 实例
    """
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                config = get_config()
                db_url = _build_db_url(config)

                # SSL 配置
                connect_args = {}
                ssl_enabled = getattr(config.database, 'ssl', False)
                if ssl_enabled:
                    connect_args["ssl"] = True
                # 连接建立超时：aiomysql 无查询级 socket 超时（仅 asyncpg 等驱动有），
                # 握手阶段至少不留死等；查询挂死的池级防护见 dispose_engine_safely
                if db_url.startswith("mysql+aiomysql"):
                    connect_args.setdefault("connect_timeout", 10)

                _engine = create_async_engine(
                    db_url,
                    echo=False,
                    future=True,
                    pool_size=config.database.pool_size,
                    max_overflow=config.database.max_overflow,
                    pool_timeout=config.database.pool_timeout,
                    pool_recycle=config.database.pool_recycle,
                    pool_pre_ping=config.database.pool_pre_ping,
                    connect_args=connect_args,
                )
                logger.info("数据库引擎已初始化")
    return _engine


def get_session_factory():
    """
    获取 Session 工厂（延迟初始化，线程安全双重检查锁定）

    Returns:
        async_sessionmaker 实例
    """
    global _session_factory
    if _session_factory is None:
        # 先在锁外取引擎：get_engine 内部也要拿 _engine_lock，若放进下方 with 块，
        # 同线程会对同一把非重入 threading.Lock 二次加锁自死锁（2026-09-07 独立
        # 脚本首次调用实测踩坑；应用启动期 get_engine 先被调用过走快路径故未暴露）。
        engine = get_engine()
        with _engine_lock:
            if _session_factory is None:
                _session_factory = async_sessionmaker(
                    bind=engine,
                    class_=AsyncSession,
                    autocommit=False,
                    autoflush=False,
                    expire_on_commit=False,
                )
    return _session_factory


@asynccontextmanager
async def get_db_session():
    """
    获取数据库会话（自动提交/回滚的上下文管理器）

    正常退出时自动提交，异常时自动回滚并向上抛出。

    commit 阶段的失败方向（N-12，失败安全）：
    - CancelledError：取消语义必须传播（arq 任务/SSE handler 依赖取消契约）；
    - InterfaceError（连接断开）：记 error 后上抛——「数据没写进去」必须让调用方
      知道，不得静默假装成功。HTTP 侧 FastAPI 依赖 teardown 在响应发送之后执行，
      上抛改变不了已发出的 200，但把静默数据丢失变成有日志的数据丢失；对 arq
      后台任务完全闭合失败方向。
    """
    import asyncio

    from sqlalchemy.exc import InterfaceError

    async with get_session_factory()() as session:
        # ── 异常路径：回滚并继续向上抛出 ──
        try:
            yield session
        except asyncio.CancelledError:
            try:
                await session.rollback()
            except Exception:
                pass
            raise
        except Exception:
            try:
                await session.rollback()
            except Exception:
                pass
            raise

        # ── 正常路径：提交事务 ──
        try:
            await session.commit()
        except asyncio.CancelledError:
            # 取消语义必须传播：调用方（arq 任务/SSE handler）依赖取消契约
            raise
        except InterfaceError:
            # 连接已断开（SSE 客户端断开、网络中断等），无法提交——
            # 失败方向安全：不得静默假装成功，记日志后上抛
            logger.error("数据库 commit 失败（连接断开），本次事务未提交")
            raise


async def get_db():
    """
    获取数据库会话（FastAPI Depends 用）

    复用 get_db_session()，包装为 async generator 以兼容 FastAPI 依赖注入。
    """
    async with get_db_session() as session:
        yield session


# ====== 引擎清理函数 ======
async def dispose_engine():
    """清理数据库引擎，释放连接池资源"""
    global _engine, _session_factory
    async with _get_async_lock():
        engine_to_dispose = _engine
        _engine = None
        _session_factory = None
    if engine_to_dispose is not None:
        await engine_to_dispose.dispose()
        logger.info("数据库引擎已清理")


async def dispose_engine_safely() -> bool:
    """重建数据库引擎（尽力而为，绝不抛出）。

    MemoryError 属进程级不可信事件：session.close 可能被 greenlet 中途击穿
    （doc 574 事故三，2026-09-08），把协议状态已损坏的连接留在池内；后续
    会话从池里拿到坏连接后，首个查询会永久挂起（aiomysql 无查询级 socket
    超时，只有 connect_timeout），任务卡"处理中"直到 job_timeout。
    因此捕获 MemoryError 的任务必须在标记终态/重试前重建连接池。
    清理自身可能再抛（含 MemoryError），绝不能阻断调用方既有的
    终态标记/重试路径，失败时返回 False 由调用方告警。
    """
    try:
        await dispose_engine()
        return True
    except Exception as dispose_err:
        logger.warning(
            "数据库引擎清理失败，池内可能残留坏连接",
            error=str(dispose_err),
        )
        return False
