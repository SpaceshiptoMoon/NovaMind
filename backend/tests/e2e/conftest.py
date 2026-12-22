"""e2e 目录级 conftest：注册 e2e 标记（pytest.ini 未入库该标记时兜底）。"""
import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "e2e: 运行时端到端（需本地栈在跑，缺栈自动整文件 skip）"
    )
