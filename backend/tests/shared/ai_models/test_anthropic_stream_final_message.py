"""N-05 回归：anthropic 流式结构化路径 stop_reason 取自 await 后的 final_message。

历史：AsyncMessageStream.get_final_message 是协程函数，漏 await 拿到协程对象，
getattr 默认值把属性缺失静默化 → finish_reason 恒兜底 stop，max_tokens 截断
语义（length）丢失，并伴随 "coroutine was never awaited" RuntimeWarning。
"""
import warnings
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from novamind.shared.ai_models.llm.anthropic_llm import AnthropicLLM


def _make_llm() -> AnthropicLLM:
    """绕过 SDK 初始化构造实例（只测流式事件路径）。"""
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


def _mount_stream(llm: AnthropicLLM, get_final_message) -> None:
    """挂一个产出一个 text_delta 事件的假流；stop_reason 由桩函数提供。"""
    events = [
        SimpleNamespace(
            type="content_block_delta",
            delta=SimpleNamespace(type="text_delta", text="hi"),
        ),
    ]

    class _FakeStream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def __aiter__(self):
            async def _gen():
                for event in events:
                    yield event
            return _gen()

    _FakeStream.get_final_message = get_final_message
    llm.client.messages.stream = MagicMock(return_value=_FakeStream())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stop_reason,expected_finish",
    [
        ("max_tokens", "length"),   # 正例：截断语义不再丢失
        ("end_turn", "stop"),       # 反例：正常结束保持 stop
    ],
)
async def test_finish_reason_from_awaited_final_message(stop_reason, expected_finish):
    """get_final_message 被 await，末帧 finish_reason 按真实 stop_reason 映射。"""
    llm = _make_llm()
    _mount_stream(llm, AsyncMock(return_value=SimpleNamespace(stop_reason=stop_reason)))

    with warnings.catch_warnings():
        # 协程漏 await 会在 GC 期触发 RuntimeWarning——直接升级为错误暴露漏 await
        warnings.simplefilter("error", RuntimeWarning)
        chunks = [
            chunk async for chunk in llm.generate_text_stream_structured("hi")
        ]

    assert chunks[-1].type == "finish"
    assert chunks[-1].finish_reason == expected_finish


@pytest.mark.asyncio
async def test_missing_get_final_message_falls_back_to_stop():
    """反例：流对象无 get_final_message 属性时兜底 stop，不炸。"""
    llm = _make_llm()
    _mount_stream(llm, None)
    # 删除属性：getattr 探测须落 None 分支
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        chunks = [
            chunk async for chunk in llm.generate_text_stream_structured("hi")
        ]
    assert chunks[-1].finish_reason == "stop"
