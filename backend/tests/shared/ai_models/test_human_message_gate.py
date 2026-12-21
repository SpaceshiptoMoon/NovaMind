"""L-08 回归：上游错误原文只在 message（内部消费），对外出口走 human_message 裁剪。

正例：translate 后 human_message 不含上游端点/trace_id，内部 message 保留原文；
反例：直构实例（未传 human_message）回退完整 message——连接测试等内部路径
拿到的仍是含原文的完整消息，不回归。
"""
import json

import pytest
from novamind.shared.ai_models.errors import (
    ModelProviderError,
    ModelQuotaError,
    ModelRateLimitError,
    translate_provider_error,
)

pytestmark = pytest.mark.unit

# 模拟上游原文：含内网端点与 trace_id（审计 L-08 的泄露形态）
RAW = "POST https://internal.endpoint.example/v1 failed, trace_id=abc-123: denied"


class _FakeSDKError(Exception):
    """模拟 OpenAI SDK 异常形态：status_code 属性 + "Error code: NNN" 文本。"""

    def __init__(self, status_code: int, body: str):
        super().__init__(f"Error code: {status_code} - {body}")
        self.status_code = status_code


def test_403_human_message_sanitized():
    """正例：403 原文含端点/trace_id → human_message 裁剪且含"无权访问"，message 保留原文。"""
    exc = translate_provider_error(_FakeSDKError(403, RAW), model="m1")
    assert type(exc) is ModelProviderError
    assert "无权访问" in exc.human_message
    assert "internal.endpoint.example" not in exc.human_message
    assert "trace_id" not in exc.human_message
    # 内部消费方（连接测试/任务失败详情）拿到的 message 仍含原文
    assert "internal.endpoint.example" in exc.message
    assert "trace_id" in exc.message


def test_429_human_message_fixed_text():
    """正例：429 构造后补属性（子类签名不动）→ human_message 为固定限流文案。"""
    exc = translate_provider_error(_FakeSDKError(429, RAW), model="m1")
    assert isinstance(exc, ModelRateLimitError)
    assert exc.human_message == "触发服务商限流，请稍后重试或降低调用频率"
    assert "trace_id" not in exc.human_message
    assert "trace_id" in exc.message


def test_quota_human_message_fixed_text():
    """正例：额度类错误 → human_message 为固定中文文案，不带"服务商返回"原文段。"""
    exc = translate_provider_error(_FakeSDKError(400, "Arrearage. trace_id=abc"), model="m1")
    assert isinstance(exc, ModelQuotaError)
    assert exc.human_message.startswith("模型额度不可用")
    assert "服务商返回" not in exc.human_message
    assert "trace_id" not in exc.human_message
    assert "Arrearage" in exc.message


def test_direct_construct_falls_back_to_message():
    """反例：直构实例（human_message=None）回退完整 message，内部路径不回归。"""
    exc = ModelProviderError("完整原文含 trace_id=abc")
    assert exc.human_message == "完整原文含 trace_id=abc"


def test_gateway_envelope_uses_human_message():
    """正例：网关信封 message 取 human_message，不含内部细节。"""
    from novamind.features.agent_api.services.openai_gateway_service import (
        provider_error_to_openai,
    )

    exc = translate_provider_error(_FakeSDKError(403, RAW), model="m1")
    status, body = provider_error_to_openai(exc)
    assert status == 403
    message = body["error"]["message"]
    assert "无权访问" in message
    assert "internal.endpoint.example" not in message
    assert "trace_id" not in message


@pytest.mark.asyncio
async def test_gateway_stream_error_frame_sanitized_and_raw_logged(monkeypatch):
    """正例：流式分支 error 帧用 human_message，原文经 warning 进日志。"""
    from novamind.features.agent_api.services import openai_gateway_service as gw

    service = gw.OpenAiGatewayService(session=None)

    class _BoomClient:
        async def generate_text_stream_structured(self, messages, **kwargs):
            raise translate_provider_error(_FakeSDKError(403, RAW), model="m")
            yield  # pragma: no cover - 使其为异步生成器

    warnings: list[dict] = []

    class _SpyLogger:
        def warning(self, *args, **kwargs):
            warnings.append(kwargs)

        def error(self, *args, **kwargs):
            return None

    monkeypatch.setattr(gw, "logger", _SpyLogger())

    ctx = {
        "client": _BoomClient(),
        "model": "m",
        "messages": [],
        "tools": [],
        "tool_choice": "auto",
        "max_tokens": 10,
        "temperature": 0.5,
        "top_p": 0.9,
        "enable_thinking": False,
    }
    frames = [frame async for frame in service.stream_chat_completion(ctx)]

    error_frames = [
        json.loads(frame.removeprefix("data: ").strip())
        for frame in frames
        if '"error"' in frame
    ]
    assert error_frames, "流式错误必须转 error 帧（OpenAI 流式错误惯例）"
    message = error_frames[-1]["error"]["message"]
    assert "无权访问" in message
    assert "internal.endpoint.example" not in message
    assert "trace_id" not in message
    # 原文进日志（warning 补日志：原文含内部细节）
    assert warnings, "流式 ModelProviderError 分支必须补 warning 日志"
    logged = str(warnings[-1].get("error", ""))
    assert "internal.endpoint.example" in logged
    assert "trace_id" in logged
