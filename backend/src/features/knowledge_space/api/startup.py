"""知识空间模块启动初始化：模块组件初始化（异常处理器注册已迁 api/exception_handlers.py）。"""

from fastapi import FastAPI
from novamind.core.middleware.structured_logging import get_logger

logger = get_logger(__name__)


async def init_knowledge_space_components(app: FastAPI) -> None:
    """
    初始化知识空间模块组件

    Args:
        app: FastAPI 应用实例
    """
    logger.info("初始化知识空间模块...")
    # Elasticsearch 检索服务按需创建，无需在此初始化
    logger.info("知识空间模块初始化完成")
