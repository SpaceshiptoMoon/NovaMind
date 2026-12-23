"""LLM 连接测试：声明驱动分派（stream_only/force_thinking 声明决定探针形态）。

快照语义（2026-12-23）：未声明的服务商约束（仅流式/强制思考）让探针如实
失败并翻译 400，用户在模型快照 extra_config 声明后重测即适配——探针不做
报错文本解析式 reactive 回退（兼容性差，已移除）。
"""
import pytest
from novamind.features.user.schemas.model_config_schema import ModelTestRequest
from novamind.shared.ai_models.connection_testers.llm import probe_llm_stream
from novamind.shared.ai_models.errors import ModelProviderError

# ========== _test_llm 分派行为 ==========


class _StreamOnlyLLM:
    """桩客户端：非流式必抛 stream-only 400，流式返回内容块。"""

    # 探针梯子的错误翻译按 client.model 取模型名（对齐 BaseLLM 契约）
    model = "glm-4.5"

    async def generate_text(self, **kwargs):
        raise Exception(
            "Error code: 400 - This model only support stream mode, "
            "please enable the stream parameter to access the model."
        )

    async def generate_text_stream(self, **kwargs):
        yield "Hi"
        yield "!"


class _RaisingLLM:
    """桩客户端：非流式抛非 stream 错误（403），流式不应被触达。"""

    # 探针梯子的错误翻译按 client.model 取模型名（对齐 BaseLLM 契约）
    model = "glm-4.5"

    stream_called = False

    async def generate_text(self, **kwargs):
        raise Exception("Error code: 403 - Access denied")

    async def generate_text_stream(self, **kwargs):
        _RaisingLLM.stream_called = True
        yield "should not be reached"


@pytest.mark.asyncio
async def test_test_llm_undeclared_stream_only_fails_honestly(monkeypatch):
    """未声明 stream_only 的仅流式模型：探针如实失败翻译（无 reactive 回退）。

    适配路径是在模型快照 extra_config 声明 stream_only=true 后重测——
    已知的 DashScope glm-4.5 由注册表规则自动声明（见下方声明分派用例）。
    """
    from novamind.features.user.services.model_config_service import ModelConfigService

    monkeypatch.setattr(
        "novamind.features.user.services.model_config_service.create_llm_client",
        lambda **kwargs: _StreamOnlyLLM(),
    )
    svc = ModelConfigService(db=None)
    request = ModelTestRequest(
        model_type="llm", protocol="openai", model="glm-4.5", api_key="sk-x"
    )

    with pytest.raises(ModelProviderError, match="stream mode"):
        await svc._test_llm(request)
    # 未声明：流式探针不被触达（诚实失败路径只走非流式一探）


class _NonStreamNeverLLM:
    """桩客户端：非流式调用即失败（应永不被触达），流式正常返回。"""

    non_stream_called = False

    async def generate_text(self, **kwargs):
        _NonStreamNeverLLM.non_stream_called = True
        raise Exception("non-stream path should never be called when declared stream_only")

    async def generate_text_stream(self, **kwargs):
        yield "ok"


@pytest.mark.asyncio
async def test_test_llm_declared_stream_only_skips_non_stream_probe(monkeypatch):
    """声明 stream_only（端点注册表或 extra_config）后探针直接走流式，免付必败 400。"""
    from novamind.features.user.services.model_config_service import ModelConfigService

    captured = {}

    def _fake_create(**kwargs):
        captured.update(kwargs)
        return _NonStreamNeverLLM()

    monkeypatch.setattr(
        "novamind.features.user.services.model_config_service.create_llm_client",
        _fake_create,
    )
    svc = ModelConfigService(db=None)

    # 路径①：DashScope + glm-4.5 端点注册表命中
    _NonStreamNeverLLM.non_stream_called = False
    request = ModelTestRequest(
        model_type="llm",
        protocol="openai",
        model="glm-4.5",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key="sk-x",
    )
    await svc._test_llm(request)
    assert _NonStreamNeverLLM.non_stream_called is False
    assert captured["quirks"].stream_only is True

    # 路径②：任意端点 + extra_config 显式声明
    _NonStreamNeverLLM.non_stream_called = False
    request = ModelTestRequest(
        model_type="llm",
        protocol="openai",
        model="custom-model",
        base_url="https://my-gateway.example.com/v1",
        api_key="sk-x",
        extra_config={"stream_only": True},
    )
    await svc._test_llm(request)
    assert _NonStreamNeverLLM.non_stream_called is False


@pytest.mark.asyncio
async def test_test_llm_non_stream_error_still_raises(monkeypatch):
    """403 等非 stream 错误不应触发流式回退，原样抛出。"""
    from novamind.features.user.services.model_config_service import ModelConfigService

    _RaisingLLM.stream_called = False
    monkeypatch.setattr(
        "novamind.features.user.services.model_config_service.create_llm_client",
        lambda **kwargs: _RaisingLLM(),
    )
    svc = ModelConfigService(db=None)
    request = ModelTestRequest(
        model_type="llm", protocol="openai", model="gpt-4o", api_key="sk-x"
    )

    with pytest.raises(Exception, match="Access denied"):
        await svc._test_llm(request)
    assert not _RaisingLLM.stream_called


@pytest.mark.asyncio
async def testprobe_llm_stream_returns_joined_content():
    """流式探针把内容块拼接为完整字符串。"""

    async def _gen():
        yield "A"
        yield "B"

    client = type("_C", (), {"generate_text_stream": staticmethod(lambda **kw: _gen())})()
    assert await probe_llm_stream(client) == "AB"


# ========== force_thinking 直探与 thinking 预算（M-15） ==========


class _ForceThinkingRecorder:
    """桩：force_thinking 声明命中后的直探应带 2048 thinking 预算。"""

    model = "qwen3-32b"
    calls: list = []

    @classmethod
    def reset(cls):
        cls.calls = []

    async def generate_text(self, **kwargs):
        _ForceThinkingRecorder.calls.append(kwargs)
        return "ok"

    async def generate_text_stream(self, **kwargs):  # pragma: no cover - 不应触达
        raise AssertionError("force_thinking direct probe should not stream")


@pytest.mark.asyncio
async def test_force_thinking_direct_probe_uses_thinking_budget_tokens():
    """正例（M-15）：force_thinking 直探 max_tokens == 2048 且带 enable_thinking=True。"""
    from novamind.shared.ai_models.connection_testers.llm import probe_with_ladder
    from novamind.shared.ai_models.llm.quirks import LLMQuirks

    _ForceThinkingRecorder.reset()
    result = await probe_with_ladder(_ForceThinkingRecorder(), LLMQuirks(force_thinking=True))
    assert result == "ok"
    assert len(_ForceThinkingRecorder.calls) == 1
    assert _ForceThinkingRecorder.calls[0]["max_tokens"] == 2048
    assert _ForceThinkingRecorder.calls[0]["enable_thinking"] is True


@pytest.mark.asyncio
async def test_undeclared_thinking_restricted_fails_honestly():
    """未声明 force_thinking 的强制思考模型：探针如实失败翻译，单次调用。"""
    from novamind.shared.ai_models.connection_testers.llm import probe_with_ladder
    from novamind.shared.ai_models.llm.quirks import LLMQuirks

    class _RestrictedLLM:
        model = "qwen3-32b"
        calls = 0

        async def generate_text(self, **kwargs):
            _RestrictedLLM.calls += 1
            raise Exception("Error code: 400 - 'enable_thinking' is restricted to True")

        async def generate_text_stream(self, **kwargs):  # pragma: no cover
            raise AssertionError("plain probe should not stream")
            yield ""  # pragma: no cover - 使本方法成为异步生成器以对齐契约

    _RestrictedLLM.calls = 0
    with pytest.raises(ModelProviderError, match="restricted"):
        await probe_with_ladder(_RestrictedLLM(), LLMQuirks())
    assert _RestrictedLLM.calls == 1  # 单次调用：不解析报错文本回退
