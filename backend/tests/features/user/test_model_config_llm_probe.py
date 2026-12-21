"""LLM 连接测试的 stream-only 回退：仅支持流式的模型不再被非流式探针误判为连接失败。"""
import pytest
from novamind.features.user.schemas.model_config_schema import ModelTestRequest
from novamind.shared.ai_models.connection_testers.llm import probe_llm_stream
from novamind.shared.ai_models.llm.quirks import is_stream_only_error

# ========== is_stream_only_error 判据（正反两用） ==========


@pytest.mark.parametrize(
    "error_msg,expected",
    [
        # 正例：DashScope glm-4.5 原样报错文本
        (
            "Error code: 400 - {'error': {'message': 'This model only support stream mode, "
            "please enable the stream parameter to access the model. ', "
            "'type': 'invalid_request_error', 'code': 'invalid_parameter_error'}}",
            True,
        ),
        ("This model only supports stream mode.", True),
        # 反例：403 鉴权拒绝、超时、thinking 强制——都不能走流式回退
        (
            "Error code: 403 - {'error': {'message': 'Access denied', 'code': 'access_denied'}}",
            False,
        ),
        ("Request timed out", False),
        ("Model requires enable_thinking parameter", False),
    ],
)
def testis_stream_only_error(error_msg, expected):
    """stream 类错误命中判据；鉴权/超时/thinking 错误不命中。"""
    assert is_stream_only_error(error_msg) is expected


# ========== _test_llm 回退行为 ==========


class _StreamOnlyLLM:
    """桩客户端：非流式必抛 stream-only 400，流式返回内容块。"""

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
async def test_test_llm_falls_back_to_stream_probe(monkeypatch):
    """非流式探针遇 stream-only 400 时应回退流式并判定连接成功。"""
    from novamind.features.user.services.model_config_service import ModelConfigService

    monkeypatch.setattr(
        "novamind.features.user.services.model_config_service.create_llm_client",
        lambda **kwargs: _StreamOnlyLLM(),
    )
    svc = ModelConfigService(db=None)
    request = ModelTestRequest(
        model_type="llm", protocol="openai", model="glm-4.5", api_key="sk-x"
    )

    # 不抛异常即通过
    await svc._test_llm(request)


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


# ========== 探针梯子组合档与 thinking 预算（M-14 / M-15） ==========


class _ThinkingFallbackRecorder:
    """桩：非流式首探抛 thinking 强制 400、thinking 回退抛任意错误，组合档成功。

    调用序列实录（(方法, kwargs) 列表）供断言三档依次尝试与各档 max_tokens。
    """

    model = "qwen3-32b"
    calls: list = []

    @classmethod
    def reset(cls):
        cls.calls = []

    async def generate_text(self, **kwargs):
        _ThinkingFallbackRecorder.calls.append(("text", kwargs))
        if len(_ThinkingFallbackRecorder.calls) == 1:
            raise Exception(
                "Error code: 400 - 'enable_thinking' is restricted to True"
            )
        raise Exception("thinking fallback failed (should go to combined probe)")

    async def generate_text_stream(self, **kwargs):
        _ThinkingFallbackRecorder.calls.append(("stream", kwargs))
        if kwargs.get("enable_thinking"):
            yield "combined-ok"
        else:
            raise Exception("plain stream should not be probed on thinking path")


@pytest.mark.asyncio
async def test_ladder_thinking_fallback_then_stream_thinking_combined():
    """正例：thinking 强制 → 回退失败 → 组合档（流式+thinking）三档依次尝试。"""
    from novamind.shared.ai_models.connection_testers.llm import probe_with_ladder
    from novamind.shared.ai_models.llm.quirks import LLMQuirks

    _ThinkingFallbackRecorder.reset()
    result = await probe_with_ladder(_ThinkingFallbackRecorder(), LLMQuirks())
    assert result == "combined-ok"

    methods = [m for m, _ in _ThinkingFallbackRecorder.calls]
    assert methods == ["text", "text", "stream"]
    # 各档 enable_thinking：首探无、回退 True、组合 True
    flags = [kw.get("enable_thinking") for _, kw in _ThinkingFallbackRecorder.calls]
    assert flags == [None, True, True]
    # M-15：普通探针 512 保持；带 thinking 的回退与组合档一律 2048（违约预算钳制配套）
    tokens = [kw["max_tokens"] for _, kw in _ThinkingFallbackRecorder.calls]
    assert tokens == [512, 2048, 2048]


class _StreamOnlyCombinedRecorder:
    """桩：非流式抛 stream-only 400、普通流式仍抛，组合档（流式+thinking）成功。"""

    model = "glm-4.5"
    calls: list = []

    @classmethod
    def reset(cls):
        cls.calls = []

    async def generate_text(self, **kwargs):
        _StreamOnlyCombinedRecorder.calls.append(("text", kwargs))
        raise Exception(
            "Error code: 400 - This model only support stream mode, "
            "please enable the stream parameter to access the model."
        )

    async def generate_text_stream(self, **kwargs):
        _StreamOnlyCombinedRecorder.calls.append(("stream", kwargs))
        if kwargs.get("enable_thinking"):
            yield "combined-ok"
        else:
            raise Exception("still only support stream mode without thinking")


@pytest.mark.asyncio
async def test_ladder_stream_fallback_then_stream_thinking_combined():
    """正例：stream-only 回退仍失败 → 组合档补 thinking 维度。"""
    from novamind.shared.ai_models.connection_testers.llm import probe_with_ladder
    from novamind.shared.ai_models.llm.quirks import LLMQuirks

    _StreamOnlyCombinedRecorder.reset()
    result = await probe_with_ladder(_StreamOnlyCombinedRecorder(), LLMQuirks())
    assert result == "combined-ok"

    methods = [m for m, _ in _StreamOnlyCombinedRecorder.calls]
    assert methods == ["text", "stream", "stream"]
    assert _StreamOnlyCombinedRecorder.calls[2][1]["enable_thinking"] is True


class _AlwaysFailsLLM:
    """桩：全档必败——组合档失败后必须翻译抛出，不得无限回退。"""

    model = "qwen3-32b"
    text_calls = 0
    stream_calls = 0

    async def generate_text(self, **kwargs):
        _AlwaysFailsLLM.text_calls += 1
        raise Exception("Error code: 400 - 'enable_thinking' is restricted to True")

    async def generate_text_stream(self, **kwargs):
        _AlwaysFailsLLM.stream_calls += 1
        raise Exception("Error code: 403 - Access denied")
        yield ""  # 不可达：使本方法成为异步生成器以对齐 BaseLLM 契约


@pytest.mark.asyncio
async def test_combined_probe_failure_translates_and_stops():
    """反例：组合档失败 → 中文翻译异常、调用序列有限（无无限回退）。"""
    from novamind.shared.ai_models.connection_testers.llm import probe_with_ladder
    from novamind.shared.ai_models.errors import ModelProviderError
    from novamind.shared.ai_models.llm.quirks import LLMQuirks

    _AlwaysFailsLLM.text_calls = 0
    _AlwaysFailsLLM.stream_calls = 0
    with pytest.raises(ModelProviderError, match="无权访问"):
        await probe_with_ladder(_AlwaysFailsLLM(), LLMQuirks())
    # 恰好三档：非流式、thinking 回退、流式+thinking 组合——不再循环
    assert _AlwaysFailsLLM.text_calls == 2
    assert _AlwaysFailsLLM.stream_calls == 1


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
    """正例（M-15）：force_thinking 直探 max_tokens == 2048（不再是 512 违约组合）。"""
    from novamind.shared.ai_models.connection_testers.llm import probe_with_ladder
    from novamind.shared.ai_models.llm.quirks import LLMQuirks

    _ForceThinkingRecorder.reset()
    result = await probe_with_ladder(_ForceThinkingRecorder(), LLMQuirks(force_thinking=True))
    assert result == "ok"
    assert len(_ForceThinkingRecorder.calls) == 1
    assert _ForceThinkingRecorder.calls[0]["max_tokens"] == 2048
    assert _ForceThinkingRecorder.calls[0]["enable_thinking"] is True
