"""stream_chat_completion 特征化快照：桩客户端事件流 → SSE 帧序列逐帧等价。

S-02 压平护栏（先特征化后重构）：桩覆盖 tools 分支全事件类型（content /
reasoning / 空增量过滤 / tool_call_start / tool_call_args / tool_call_end
不产帧 / done+usage）与非 tools 分支（StreamChunk reasoning/content/finish），
外加流中错误帧路径。重构前后 SSE 帧序列一致即为等价证明。
chunk id / created 随机值做归一化（同流共享 id 的语义单独断言）。
"""
import json

import pytest
from novamind.features.agent_api.services.openai_gateway_service import OpenAiGatewayService
from novamind.shared.ai_models.base_model import StreamChunk, ToolStreamEvent
from novamind.shared.ai_models.errors import ModelQuotaError

pytestmark = pytest.mark.unit


def _ctx(client, tools):
    """stream_chat_completion 消费的最小 ctx（prepare_stream 的产物形状）。"""
    return {
        "user_id": 1,
        "model": "gpt-x",
        "client": client,
        "messages": [{"role": "user", "content": "hi"}],
        "tools": tools,
        "tool_choice": "auto",
        "enable_thinking": False,
        "max_tokens": 256,
        "temperature": 0.5,
        "top_p": 0.9,
    }


async def _collect(svc, ctx):
    """消费 SSE 流为归一化快照：chunk id/created 置哨兵，帧序与字段全保留。"""
    ids = set()
    snapshot = []
    async for raw in svc.stream_chat_completion(ctx):
        assert raw.endswith("\n\n"), f"SSE 帧必须以空行结尾：{raw!r}"
        payload = raw[6:-2] if raw.startswith("data: ") else raw
        if payload == "[DONE]":
            snapshot.append("[DONE]")
            continue
        frame = json.loads(payload)
        if frame.get("object") == "chat.completion.chunk":
            ids.add(frame["id"])
            frame["id"] = "<stream_id>"
            frame["created"] = 0
        snapshot.append(frame)
    assert len(ids) == 1, "同一流内所有 chunk 必须共享同一 id（OpenAI 语义）"
    return snapshot


# ==================== tools 分支快照：全事件类型 ====================


@pytest.mark.asyncio
async def test_tool_stream_frames_snapshot():
    """ToolStreamEvent 全类型 → SSE 帧序（含空增量过滤与 tool_call_end 不产帧）。"""
    events = [
        ToolStreamEvent(type="content", content="今天"),
        ToolStreamEvent(type="content", content=""),  # 空增量 → 不产帧
        ToolStreamEvent(type="reasoning", content="想一想"),
        ToolStreamEvent(type="reasoning", content=""),  # 空增量 → 不产帧
        ToolStreamEvent(type="tool_call_start", tool_call_id="c1", tool_name="web_search"),
        ToolStreamEvent(type="tool_call_args", tool_call_id="c1", tool_arguments_delta='{"city"'),
        ToolStreamEvent(type="tool_call_args", tool_call_id="c1", tool_arguments_delta=':"北京"}'),
        # tool_call_end：网关无对应帧（OpenAI 流式惯例由 start+args 表达）——现状钉死
        ToolStreamEvent(type="tool_call_end", tool_call_id="c1", tool_name="web_search",
                        tool_arguments_delta='{"city":"北京"}'),
        # 上游误回 stop + 产出过 tool_call → 网关归一化 tool_calls（DashScope 实测行为）
        ToolStreamEvent(type="done", finish_reason="stop",
                        usage={"input_tokens": 8, "output_tokens": 3, "total_tokens": 11}),
    ]

    class _Stub:
        async def generate_with_tools_stream(self, messages, tools=None, tool_choice="auto", **kwargs):
            self.seen_kwargs = kwargs
            for e in events:
                yield e

    stub = _Stub()
    svc = OpenAiGatewayService(session=None)
    snapshot = await _collect(svc, _ctx(stub, tools=[{"type": "function", "function": {"name": "web_search"}}]))

    assert snapshot == [
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {"content": "今天"}, "finish_reason": None}]},
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {"reasoning_content": "想一想"}, "finish_reason": None}]},
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {"tool_calls": [
             {"index": 0, "id": "c1", "type": "function",
              "function": {"name": "web_search", "arguments": ""}}]}, "finish_reason": None}]},
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {"tool_calls": [
             {"index": 0, "id": "c1", "type": "function",
              "function": {"arguments": '{"city"'}}]}, "finish_reason": None}]},
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {"tool_calls": [
             {"index": 0, "id": "c1", "type": "function",
              "function": {"arguments": ':"北京"}'}}]}, "finish_reason": None}]},
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
         "usage": {"prompt_tokens": 8, "completion_tokens": 3, "total_tokens": 11}},
        "[DONE]",
    ]
    assert stub.seen_kwargs == {
        "max_tokens": 256, "temperature": 0.5, "top_p": 0.9, "enable_thinking": False,
    }


# ==================== tools 分支：done 带 length / usage 缺省 ====================


@pytest.mark.asyncio
async def test_tool_stream_frames_length_and_empty_usage_snapshot():
    """上游显式 length 尊重不覆盖；done 无 usage → 末帧 usage 为空 dict。"""
    events = [
        ToolStreamEvent(type="tool_call_start", tool_call_id="c9", tool_name="lookup"),
        ToolStreamEvent(type="done", finish_reason="length", usage=None),
    ]

    class _Stub:
        async def generate_with_tools_stream(self, messages, tools=None, tool_choice="auto", **kwargs):
            for e in events:
                yield e

    svc = OpenAiGatewayService(session=None)
    snapshot = await _collect(svc, _ctx(_Stub(), tools=[{"type": "function", "function": {"name": "lookup"}}]))
    assert snapshot[-2]["choices"][0]["finish_reason"] == "length"
    assert snapshot[-2]["usage"] == {}
    assert snapshot[-1] == "[DONE]"
    assert len(snapshot) == 4  # role 帧 + start 帧 + finish 帧 + [DONE]


# ==================== 非 tools 分支快照：StreamChunk 映射 ====================


@pytest.mark.asyncio
async def test_text_stream_frames_snapshot():
    """StreamChunk reasoning/content/finish → SSE 帧序（空文本过滤、finish 透传）。"""
    chunks = [
        StreamChunk(type="reasoning", text="推一步"),
        StreamChunk(type="reasoning", text=""),  # 空文本 → 不产帧
        StreamChunk(type="content", text="答案"),
        StreamChunk(type="content", text=""),  # 空文本 → 不产帧
        StreamChunk(type="finish", text="", finish_reason="length"),
    ]

    class _Stub:
        async def generate_text_stream_structured(self, messages, **kwargs):
            for c in chunks:
                yield c

    svc = OpenAiGatewayService(session=None)
    snapshot = await _collect(svc, _ctx(_Stub(), tools=None))
    assert snapshot == [
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {"reasoning_content": "推一步"}, "finish_reason": None}]},
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {"content": "答案"}, "finish_reason": None}]},
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {}, "finish_reason": "length"}], "usage": {}},
        "[DONE]",
    ]


# ==================== 流中错误帧快照：error 信封 + [DONE] ====================


@pytest.mark.asyncio
async def test_tool_stream_error_frame_snapshot():
    """流中 ModelProviderError → data: error 帧（human_message）+ [DONE]，无 finish 帧。"""
    events = [
        ToolStreamEvent(type="content", content="前半句"),
    ]

    class _Stub:
        async def generate_with_tools_stream(self, messages, tools=None, tool_choice="auto", **kwargs):
            for e in events:
                yield e
            raise ModelQuotaError("模型额度不可用（欠费或免费额度耗尽）")

    svc = OpenAiGatewayService(session=None)
    snapshot = await _collect(svc, _ctx(_Stub(), tools=[{"type": "function", "function": {"name": "x"}}]))
    assert snapshot == [
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
        {"id": "<stream_id>", "object": "chat.completion.chunk", "created": 0, "model": "gpt-x",
         "choices": [{"index": 0, "delta": {"content": "前半句"}, "finish_reason": None}]},
        {"error": {"message": "模型额度不可用（欠费或免费额度耗尽）",
                   "type": "invalid_request_error", "param": None, "code": "insufficient_quota"}},
        "[DONE]",
    ]
