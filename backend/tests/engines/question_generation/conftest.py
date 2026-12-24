"""question_generation 测试包级 fixture。

退避常量默认 2s/8s 会让多轮空响应重试路径的既有单测多等十几秒；
统一收敛到毫秒级。退避序列的指数形状由专项测试显式覆写常量验证，
不依赖本 fixture 的取值。
"""
import pytest


@pytest.fixture(autouse=True)
def fast_retry_backoff(monkeypatch):
    monkeypatch.setattr(
        "novamind.engines.question_generation.service.RETRY_BACKOFF_BASE_SECONDS",
        0.001,
    )
    monkeypatch.setattr(
        "novamind.engines.question_generation.service.RETRY_BACKOFF_MAX_SECONDS",
        0.002,
    )
