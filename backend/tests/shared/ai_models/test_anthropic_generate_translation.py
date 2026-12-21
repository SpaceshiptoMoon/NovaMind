"""H-06 回归：generate_text/generate_text_stream 裸调 SDK 必须经统一异常翻译。

历史：同文件其余发起 SDK 调用的方法均包了 translate_provider_error，仅这两个
最老的基座方法漏网——调用方拿到英文 SDK 原文，额度类错误保持原始 SDK 异常，
document_tasks 的额度终判被旁路照常重试。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from novamind.shared.ai_models.errors import ModelProviderError, ModelRateLimitError
from novamind.shared.ai_models.llm.anthropic_llm import AnthropicLLM


def _make_llm() -> AnthropicLLM:
    """绕过 SDK 初始化构造实例（client 为 MagicMock 桩）。"""
    llm = AnthropicLLM.__new__(AnthropicLLM)
    llm.api_key = "k"
    llm.base_url = "https://api.anthropic.com"
    llm.model = "claude-sonnet-4-20250514"
    llm.timeout = 30
    llm.max_retries = 1
    llm._semaphore = None
    llm._max_concurrent = 5
    llm.default_max_tokens = 1024
    llm.quirks = None
    llm.client = MagicMock()
    return llm


@pytest.mark.asyncio
async def test_generate_text_translates_403_to_chinese():
    """正例：非流式 403 → ModelProviderError，文案为中文「无权访问」，保因链。"""
    llm = _make_llm()
    original = Exception("Error code: 403 - {'error': {'message': 'Access denied'}}")
    llm.client.messages.create = AsyncMock(side_effect=original)

    with pytest.raises(ModelProviderError, match="无权访问") as exc_info:
        await llm.generate_text("hi")
    assert exc_info.value.__cause__ is original
    assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_generate_text_stream_translates_429():
    """正例：流式 429 → ModelRateLimitError（不再漏英文 SDK 原文）。"""
    llm = _make_llm()
    llm.client.messages.stream = MagicMock(
        side_effect=Exception("Error code: 429 - rate limited")
    )

    chunks = []
    with pytest.raises(ModelRateLimitError):
        async for chunk in llm.generate_text_stream("hi"):
            chunks.append(chunk)
    assert chunks == []


@pytest.mark.asyncio
async def test_generate_text_normal_and_empty_paths_no_regression():
    """反例：正常返回与空 text 告警路径不回归（不抛、不加翻译包装）。"""
    llm = _make_llm()

    # 正常路径：text 块拼接返回
    llm.client.messages.create = AsyncMock(return_value=SimpleNamespace(
        content=[SimpleNamespace(type="text", text="hello")],
        usage=SimpleNamespace(input_tokens=1, output_tokens=2),
        stop_reason="end_turn",
    ))
    assert await llm.generate_text("hi") == "hello"

    # 空 text 路径：只有 thinking 块 → 告警后返回空串，不抛错
    llm.client.messages.create = AsyncMock(return_value=SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking="嗯…")],
        usage=SimpleNamespace(input_tokens=1, output_tokens=9),
        stop_reason="max_tokens",
    ))
    assert await llm.generate_text("hi") == ""


@pytest.mark.asyncio
async def test_generate_text_stream_normal_path_no_regression():
    """反例：流式正常路径产出文本块，不因包裹而回归。"""
    llm = _make_llm()

    class _FakeStream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        @property
        def text_stream(self):
            async def _gen():
                yield "你"
                yield "好"
            return _gen()

    llm.client.messages.stream = MagicMock(return_value=_FakeStream())
    got = [chunk async for chunk in llm.generate_text_stream("hi")]
    assert got == ["你", "好"]
