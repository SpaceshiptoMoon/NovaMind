"""
通知模块初始化和异常注册
"""
from fastapi import FastAPI
from novamind.core.middleware.structured_logging import get_logger

logger = get_logger(__name__)


async def init_notification_components(app: FastAPI) -> None:
    """初始化通知模块组件（当前仅记日志占位，供 startup_manager 注册调用）。

    Args:
        app: FastAPI 应用实例。
    """
    logger.info("通知模块初始化完成")

