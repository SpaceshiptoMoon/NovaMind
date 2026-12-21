"""generate_with_tools_stream 特征化快照：桩事件序列 → ToolStreamEvent 逐字段等价。

S-02 压平护栏（先特征化后重构）：桩覆盖全部分支——message_start(usage) /
text_delta / thinking_delta / tool_use 块（start/args/stop）/ 非工具块 stop /
孤儿块事件 / message_delta（tool_use 与非 tool_use、含与不含 usage）/
未知事件类型。重构前后事件序列逐字段一致即为等价证明。
"""
import dataclasses
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from novamind.shared.ai_models.llm.anthropic_llm import AnthropicLLM

pytestmark = pytest.mark.unit


def _make_llm() -> AnthropicLLM:
    """绕过 SDK 初始化构造实例（只测事件流消费逻辑）。"""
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


def _usage(input_tokens=0, output_tokens=0, cache_read=0, cache_write=0):
    """构造 Anthropic usage 桩（四字段全给，防 getattr 缺省歧义）。"""
    return SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_input_tokens=cache_read,
        cache_creation_input_tokens=cache_write,
    )


def _event(etype: str, **kw) -> SimpleNamespace:
    return SimpleNamespace(type=etype, **kw)


class _FakeStream:
    """messages.stream 桩：异步上下文 + 预置事件序列。"""

    def __init__(self, events):
        self._events = events

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def __aiter__(self):
        for e in self._events:
            yield e


def _snapshot(events) -> list[dict]:
    """事件序列 → 逐字段快照（dataclass 全字段，含缺省值）。"""
    return [dataclasses.asdict(e) for e in events]


# ==================== 全分支快照：文本+思考+双工具+孤儿块+usage 合并 ====================


@pytest.mark.asyncio
async def test_tool_stream_full_branch_snapshot():
    """全分支桩序列 → ToolStreamEvent 逐字段快照（顺序与字段双重钉死）。"""
    llm = _make_llm()
    events_in = [
        # usage 初始化（含缓存读写）
        _event("message_start", message=SimpleNamespace(usage=_usage(5, 0, 2, 1))),
        # 非工具块：text/thinking 交替 + 空块 stop（无产出）
        _event("content_block_start", index=0, content_block=SimpleNamespace(type="text")),
        _event("content_block_delta", index=0, delta=SimpleNamespace(type="text_delta", text="你好")),
        _event("content_block_delta", index=0, delta=SimpleNamespace(type="thinking_delta", thinking="思考")),
        _event("content_block_delta", index=0, delta=SimpleNamespace(type="text_delta", text="，世界")),
        _event("content_block_stop", index=0),
        # 工具块 1：参数分两段增量
        _event("content_block_start", index=1,
               content_block=SimpleNamespace(type="tool_use", id="tu_1", name="search")),
        _event("content_block_delta", index=1,
               delta=SimpleNamespace(type="input_json_delta", partial_json='{"q":')),
        _event("content_block_delta", index=1,
               delta=SimpleNamespace(type="input_json_delta", partial_json='"天气"}')),
        _event("content_block_stop", index=1),
        # 工具块 2：参数一段增量
        _event("content_block_start", index=2,
               content_block=SimpleNamespace(type="tool_use", id="tu_2", name="calculator")),
        _event("content_block_delta", index=2,
               delta=SimpleNamespace(type="input_json_delta", partial_json='{"x":1}')),
        _event("content_block_stop", index=2),
        # 孤儿块：无 active_tools 条目 → 无产出（失败方向安全钉死）
        _event("content_block_delta", index=7,
               delta=SimpleNamespace(type="input_json_delta", partial_json='{"orphan":true}')),
        _event("content_block_stop", index=7),
        # 未知 delta 类型 → 无产出
        _event("content_block_delta", index=0,
               delta=SimpleNamespace(type="signature_delta", signature="sig")),
        # message_delta：usage 合并 + stop_reason=tool_use
        _event("message_delta", delta=SimpleNamespace(stop_reason="tool_use"),
               usage=_usage(5, 15)),
        # message_delta：无 usage、非 tool_use → 无变化
        _event("message_delta", delta=SimpleNamespace(stop_reason="end_turn"), usage=None),
        # 未知顶层事件 → 无产出
        _event("message_stop"),
    ]
    llm.client.messages.stream = MagicMock(return_value=_FakeStream(events_in))

    events = [
        e async for e in llm.generate_with_tools_stream(
            prompt="hi",
            tools=[{"type": "function", "function": {"name": "search"}}],
        )
    ]

    assert _snapshot(events) == [
        {"type": "content", "content": "你好", "tool_call_id": None, "tool_name": None,
         "tool_arguments_delta": "", "usage": None, "finish_reason": None},
        {"type": "reasoning", "content": "思考", "tool_call_id": None, "tool_name": None,
         "tool_arguments_delta": "", "usage": None, "finish_reason": None},
        {"type": "content", "content": "，世界", "tool_call_id": None, "tool_name": None,
         "tool_arguments_delta": "", "usage": None, "finish_reason": None},
        {"type": "tool_call_start", "content": "", "tool_call_id": "tu_1",
         "tool_name": "search", "tool_arguments_delta": "", "usage": None, "finish_reason": None},
        {"type": "tool_call_args", "content": "", "tool_call_id": "tu_1", "tool_name": None,
         "tool_arguments_delta": '{"q":', "usage": None, "finish_reason": None},
        {"type": "tool_call_args", "content": "", "tool_call_id": "tu_1", "tool_name": None,
         "tool_arguments_delta": '"天气"}', "usage": None, "finish_reason": None},
        {"type": "tool_call_end", "content": "", "tool_call_id": "tu_1", "tool_name": "search",
         "tool_arguments_delta": '{"q":"天气"}', "usage": None, "finish_reason": None},
        {"type": "tool_call_start", "content": "", "tool_call_id": "tu_2",
         "tool_name": "calculator", "tool_arguments_delta": "", "usage": None, "finish_reason": None},
        {"type": "tool_call_args", "content": "", "tool_call_id": "tu_2", "tool_name": None,
         "tool_arguments_delta": '{"x":1}', "usage": None, "finish_reason": None},
        {"type": "tool_call_end", "content": "", "tool_call_id": "tu_2", "tool_name": "calculator",
         "tool_arguments_delta": '{"x":1}', "usage": None, "finish_reason": None},
        {
            "type": "done", "content": "", "tool_call_id": None, "tool_name": None,
            "tool_arguments_delta": "",
            # message_start 初始化 5/0/2/1，message_delta 合并 completion=15、
            # total=5+15、缓存读写取 delta 值
            "usage": {
                "prompt_tokens": 5, "completion_tokens": 15, "total_tokens": 20,
                "cache_read_tokens": 0, "cache_write_tokens": 0,
            },
            "finish_reason": "tool_calls",
        },
    ]


# ==================== stop 路径快照：max_tokens 不映射、无 usage 透传 ====================


@pytest.mark.asyncio
async def test_tool_stream_stop_path_snapshot():
    """无工具块 + max_tokens 截断：finish_reason 保持 stop（现状钉死）、usage 为 None。"""
    llm = _make_llm()
    events_in = [
        _event("message_start", message=SimpleNamespace(usage=None)),
        _event("content_block_delta", index=0, delta=SimpleNamespace(type="text_delta", text="回答")),
        _event("message_delta", delta=SimpleNamespace(stop_reason="max_tokens"), usage=None),
    ]
    llm.client.messages.stream = MagicMock(return_value=_FakeStream(events_in))

    events = [e async for e in llm.generate_with_tools_stream(prompt="hi")]
    assert _snapshot(events) == [
        {"type": "content", "content": "回答", "tool_call_id": None, "tool_name": None,
         "tool_arguments_delta": "", "usage": None, "finish_reason": None},
        {"type": "done", "content": "", "tool_call_id": None, "tool_name": None,
         "tool_arguments_delta": "", "usage": None, "finish_reason": "stop"},
    ]


# ==================== 空流快照：零事件 → 仅 done ====================


@pytest.mark.asyncio
async def test_tool_stream_empty_stream_snapshot():
    """空事件流只产出 done（usage/finish_reason 均为初始缺省）。"""
    llm = _make_llm()
    llm.client.messages.stream = MagicMock(return_value=_FakeStream([]))
    events = [e async for e in llm.generate_with_tools_stream(prompt="hi")]
    assert _snapshot(events) == [
        {"type": "done", "content": "", "tool_call_id": None, "tool_name": None,
         "tool_arguments_delta": "", "usage": None, "finish_reason": "stop"},
    ]


# ==================== 错误翻译快照：SDK 异常 → ModelProviderError、无 done ====================


@pytest.mark.asyncio
async def test_tool_stream_error_translated_no_done():
    """流中 SDK 异常统一翻译上抛，done 不产出（部分事件不泄漏为正常完成）。"""
    llm = _make_llm()
    events_in = [
        _event("message_start", message=SimpleNamespace(usage=_usage(1, 0))),
        _event("content_block_delta", index=0, delta=SimpleNamespace(type="text_delta", text="半截")),
    ]

    class _BrokenStream(_FakeStream):
        async def __aiter__(self):
            for e in self._events:
                yield e
            err = Exception("Error code: 403 - quota exhausted")
            err.status_code = 403
            raise err

    llm.client.messages.stream = MagicMock(return_value=_BrokenStream(events_in))

    from novamind.shared.ai_models.errors import ModelQuotaError

    with pytest.raises(ModelQuotaError):
        _ = [e async for e in llm.generate_with_tools_stream(prompt="hi")]
