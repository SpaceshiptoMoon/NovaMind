"""统一思考自适应重试的异常收口回归测试（audit L-16 挂靠）。

背景：``generate_text`` 对服务商强制 enable_thinking 约束的自适应重试原先
裸调第二次请求——不翻译、不记日志。业务侧拿到英文 SDK 原文，文档 worker
的额度归类被旁路（首败终判变照常重试）。修复：重试调用包进 try/except，
与同函数 else 分支同范式（warning + translate_provider_error）。

覆盖：
- 正例：首次 400（强制 True）→ 以 True 重试成功，自适应用例不回归；
- 反例：重试仍失败（429）→ ModelRateLimitError（不再原始 SDK 异常），
  日志含「自适应重试失败」。

注：R2/R8 三线映射基线（ollama/openai/anthropic 的 thinking/透传行为）由
并行修复线维护的同名文件承载，集成时以挂靠说明对齐。
"""
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from novamind.shared.ai_models.errors import ModelRateLimitError
from novamind.shared.ai_models.llm.openai_compatible import OpenAICompatibleLLM

pytestmark = pytest.mark.unit


def _restricted_true_err() -> Exception:
    return Exception(
        "Error code: 400 - {'error': {'message': "
        "'<400> InternalError.Algo.InvalidParameter: The value of the "
        "enable_thinking parameter is restricted to True.'}}"
    )


def _rate_limit_err() -> Exception:
    return Exception("Error code: 429 - Requests too high, please try later")


class _FakeCompletions:
    """按脚本序列返回：先抛指定异常，后续成功。"""

    def __init__(self, script):
        self.script = script
        self.calls = []

    async def create(self, **kwargs):
        import copy

        self.calls.append(copy.deepcopy(kwargs))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _make_client(script):
    client = OpenAICompatibleLLM.__new__(OpenAICompatibleLLM)
    client.model = "test-model"
    client.default_system_prompt = "sys"
    client._prompt_cache_key = None
    client._semaphore = None
    client._max_concurrent = 1
    client.timeout = 120
    client.client = type("C", (), {"chat": type("Chat", (), {"completions": _FakeCompletions(script)})()})()
    return client


def _ok_response(text="ok"):
    from types import SimpleNamespace

    return SimpleNamespace(
        usage=None,
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
    )


@pytest.mark.asyncio
async def test_adaptive_retry_success_path_not_regressed():
    """正例：首次 400 强制 thinking、重试成功 → 正常返回（自适应用例不回归）。"""
    completions = _FakeCompletions([_restricted_true_err(), _ok_response("desc")])
    client = _make_client([])
    client.client.chat.completions = completions

    out = await client.generate_text(prompt="hi", max_tokens=100)
    assert out == "desc"
    assert len(completions.calls) == 2
    assert completions.calls[0]["extra_body"]["enable_thinking"] is False
    assert completions.calls[1]["extra_body"]["enable_thinking"] is True


@pytest.mark.asyncio
async def test_retry_rate_limit_translated_and_logged(monkeypatch):
    """反例：重试抛 429 → ModelRateLimitError（不再原始 SDK 异常）且日志含关键词。

    项目日志走 structlog 直渲染，caplog 捕不到——用捕获桩替换模块 logger 断言。
    """
    warning_events: list[str] = []

    class _CaptureLogger:
        def warning(self, event, **kwargs):
            warning_events.append(str(event))

        def info(self, event, **kwargs):
            pass

        def debug(self, event, **kwargs):
            pass

        def error(self, event, **kwargs):
            pass

    monkeypatch.setattr(
        "novamind.shared.ai_models.llm.openai_compatible.logger", _CaptureLogger()
    )

    completions = _FakeCompletions([_restricted_true_err(), _rate_limit_err()])
    client = _make_client([])
    client.client.chat.completions = completions

    with pytest.raises(ModelRateLimitError) as exc_info:
        await client.generate_text(prompt="hi", max_tokens=100)

    assert exc_info.value.status_code == 429
    assert "限流" in exc_info.value.message
    assert any("自适应重试失败" in event for event in warning_events)
    assert len(completions.calls) == 2  # 不无限重试
