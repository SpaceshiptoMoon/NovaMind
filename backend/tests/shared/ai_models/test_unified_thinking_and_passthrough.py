"""统一思考控制（R2）与参数透传（R3/R8）的三线映射测试。

正反两用例基线：
- ollama：请求级 thinking 覆盖 quirks.think；档位降级为布尔；enable_thinking
  旧参忽略（防止误传 True 对非思考模型 400）；stop/seed/num_ctx → options。
- openai：第三方恒发 enable_thinking（默认 False 保持既有行为）；官方端点
  （use_max_completion_tokens）布尔省略、档位转 reasoning_effort；stop/seed
  顶层透传；4xx 含参数名 → 剥参重试一轮（R8）。
- anthropic：None/False 省略 thinking 字段；True/档位 → 预算映射（1/4、1/2、
  3/4，下限 1024）；stop→stop_sequences；seed 静默忽略；tool_choice 原生转换。
"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from novamind.shared.ai_models.errors import ModelRateLimitError
from novamind.shared.ai_models.llm.anthropic_llm import AnthropicLLM
from novamind.shared.ai_models.llm.openai_compatible import OpenAICompatibleLLM
from novamind.shared.ai_models.llm.ollama_llm import OllamaLLM
from novamind.shared.ai_models.llm.quirks import LLMQuirks, normalize_thinking, resolve_quirks


# ========== quirks 层：normalize_thinking 与 num_ctx ==========

def test_normalize_thinking_levels_degrade_to_bool():
    """正例：档位按 R2 降级（low→False，medium/high→True），bool 原样。"""
    assert normalize_thinking("low") is False
    assert normalize_thinking("medium") is True
    assert normalize_thinking("HIGH") is True
    assert normalize_thinking(True) is True
    assert normalize_thinking(False) is False


def test_normalize_thinking_unknown_returns_none():
    """反例：未知档位与 None 返回 None（未声明），不抛错。"""
    assert normalize_thinking(None) is None
    assert normalize_thinking("extreme") is None


def test_num_ctx_int_override_resolves():
    """num_ctx 整型声明进 quirks（ollama 上下文窗口物理属性）。"""
    quirks = resolve_quirks("http://localhost:11435", "qwen3.5:0.8b", {"num_ctx": 16384})
    assert quirks.num_ctx == 16384


def test_num_ctx_non_int_silently_ignored():
    """反例：bool/字符串数字静默忽略（bool 是 int 子类，必须排除）。"""
    assert resolve_quirks(None, "", {"num_ctx": True}).num_ctx is None
    assert resolve_quirks(None, "", {"num_ctx": "16384"}).num_ctx is None


# ========== ollama 线 ==========

def _make_ollama(extra_config: dict | None = None) -> OllamaLLM:
    llm = OllamaLLM.__new__(OllamaLLM)
    llm.api_key = ""
    llm.base_url = "http://localhost:11434"
    llm.model = "qwen3.5:0.8b"
    llm.timeout = 30
    llm.max_retries = 1
    llm._semaphore = None
    llm._max_concurrent = 5
    llm.default_system_prompt = "You are a helpful assistant."
    llm._http_client = None
    llm._http_client_lock = None
    llm.quirks = resolve_quirks(None, "", extra_config)
    return llm


def _mock_ok(payload: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json = MagicMock(return_value=payload)
    resp.text = json.dumps(payload, ensure_ascii=False)
    resp.raise_for_status = MagicMock()
    return resp


def _ollama_post_mock(llm: OllamaLLM) -> MagicMock:
    post = AsyncMock(return_value=_mock_ok({"message": {"content": "好的"}, "eval_count": 1}))
    llm._get_http_client = AsyncMock(return_value=MagicMock(post=post))
    return post


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("thinking", "expected"),
    [(True, True), (False, False), ("low", False), ("medium", True), ("high", True)],
)
async def test_ollama_request_thinking_overrides_payload(thinking, expected):
    """请求级 thinking（含档位降级）直写 payload.think。"""
    llm = _make_ollama()
    post = _ollama_post_mock(llm)
    await llm.generate_text(prompt="hi", thinking=thinking)
    assert post.call_args.kwargs["json"]["think"] is expected


@pytest.mark.asyncio
async def test_ollama_request_thinking_beats_quirks_declaration():
    """正例：请求级 thinking 优先于 quirks.think 模型级默认。"""
    llm = _make_ollama({"think": False})
    post = _ollama_post_mock(llm)
    await llm.generate_text(prompt="hi", thinking=True)
    assert post.call_args.kwargs["json"]["think"] is True


@pytest.mark.asyncio
async def test_ollama_legacy_enable_thinking_still_ignored():
    """反例：旧 enable_thinking=True 不透传（防对非思考模型 400），无请求级
    thinking 时跟随 quirks 声明（此处未声明 → 不发字段）。"""
    llm = _make_ollama()
    post = _ollama_post_mock(llm)
    await llm.generate_text(prompt="hi", enable_thinking=True)
    assert "think" not in post.call_args.kwargs["json"]


@pytest.mark.asyncio
async def test_ollama_stop_seed_num_ctx_into_options():
    """stop/seed/num_ctx → options（stop 字符串归一为单元素列表）。"""
    llm = _make_ollama({"num_ctx": 16384})
    post = _ollama_post_mock(llm)
    await llm.generate_text(prompt="hi", stop=["END"], seed=42)
    options = post.call_args.kwargs["json"]["options"]
    assert options["stop"] == ["END"]
    assert options["seed"] == 42
    assert options["num_ctx"] == 16384


@pytest.mark.asyncio
async def test_ollama_stop_str_normalized_to_list():
    """stop 传字符串 → 归一为单元素列表（Ollama options.stop 期望数组）。"""
    llm = _make_ollama()
    post = _ollama_post_mock(llm)
    await llm.generate_text(prompt="hi", stop="END")
    assert post.call_args.kwargs["json"]["options"]["stop"] == ["END"]


# ========== openai 线 ==========

class _FakeBadRequest(Exception):
    """携带 status_code 的假 400（openai SDK 的 APIStatusError 形状子集）。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.status_code = 400


def _make_openai(quirks: LLMQuirks) -> OpenAICompatibleLLM:
    client = OpenAICompatibleLLM.__new__(OpenAICompatibleLLM)
    client.model = "test-model"
    client.quirks = quirks
    client.default_system_prompt = "You are a helpful assistant."
    client._prompt_cache_key = None
    client._semaphore = None
    client._max_concurrent = 10
    client.timeout = 30
    return client


def _fake_sdk_response():
    usage = SimpleNamespace(prompt_tokens=3, completion_tokens=2, total_tokens=5)
    message = SimpleNamespace(content="答案", reasoning_content=None)
    choice = SimpleNamespace(message=message, finish_reason="stop")
    return SimpleNamespace(choices=[choice], usage=usage)


def _openai_create_mock(client: OpenAICompatibleLLM, side_effects=None):
    create = AsyncMock(return_value=_fake_sdk_response())
    if side_effects is not None:
        create.side_effect = side_effects
    client.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    return create


@pytest.mark.asyncio
async def test_openai_third_party_bool_thinking_always_sent():
    """第三方兼容层：布尔恒发 enable_thinking（False 默认保持既有行为）。"""
    llm = _make_openai(LLMQuirks())
    create = _openai_create_mock(llm)
    await llm.generate_text(prompt="hi", thinking=False)
    assert create.call_args.kwargs["extra_body"]["enable_thinking"] is False

    await llm.generate_text(prompt="hi", thinking=True)
    assert create.call_args.kwargs["extra_body"]["enable_thinking"] is True


@pytest.mark.asyncio
async def test_openai_third_party_levels_degrade_to_bool():
    """第三方档位降级：low→False，medium/high→True（不发 reasoning_effort）。"""
    llm = _make_openai(LLMQuirks())
    create = _openai_create_mock(llm)

    await llm.generate_text(prompt="hi", thinking="low")
    assert create.call_args.kwargs["extra_body"]["enable_thinking"] is False
    assert "reasoning_effort" not in create.call_args.kwargs

    await llm.generate_text(prompt="hi", thinking="high")
    assert create.call_args.kwargs["extra_body"]["enable_thinking"] is True


@pytest.mark.asyncio
async def test_openai_official_bool_omits_enable_thinking():
    """官方端点：布尔降级为省略（enable_thinking 是官方未知参数 400 地雷）。"""
    llm = _make_openai(LLMQuirks(use_max_completion_tokens=True))
    create = _openai_create_mock(llm)
    await llm.generate_text(prompt="hi", thinking=False)
    assert "enable_thinking" not in create.call_args.kwargs["extra_body"]
    assert "reasoning_effort" not in create.call_args.kwargs


@pytest.mark.asyncio
async def test_openai_official_level_maps_reasoning_effort():
    """官方端点档位直传 reasoning_effort，且不发 enable_thinking。"""
    llm = _make_openai(LLMQuirks(use_max_completion_tokens=True))
    create = _openai_create_mock(llm)
    await llm.generate_text(prompt="hi", thinking="medium")
    kwargs = create.call_args.kwargs
    assert kwargs["reasoning_effort"] == "medium"
    assert "enable_thinking" not in kwargs["extra_body"]


@pytest.mark.asyncio
async def test_openai_stop_seed_top_level():
    """stop/seed 顶层透传；None/空不发送。"""
    llm = _make_openai(LLMQuirks())
    create = _openai_create_mock(llm)
    await llm.generate_text(prompt="hi", stop=["END", "\n\n"], seed=7)
    kwargs = create.call_args.kwargs
    assert kwargs["stop"] == ["END", "\n\n"]
    assert kwargs["seed"] == 7

    await llm.generate_text(prompt="hi")
    kwargs = create.call_args.kwargs
    assert "stop" not in kwargs
    assert "seed" not in kwargs


@pytest.mark.asyncio
async def test_openai_strip_param_retry_on_400():
    """R8 正例：400 文本含参数名 → 剥参重试一轮并成功。"""
    llm = _make_openai(LLMQuirks())
    calls: list[dict] = []

    async def _flaky_create(**kwargs):
        calls.append(dict(kwargs))
        if len(calls) == 1:
            raise _FakeBadRequest("Invalid parameter: 'stop' is not supported by this model")
        return _fake_sdk_response()

    llm.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_flaky_create))
    )
    answer = await llm.generate_text(prompt="hi", stop=["END"], seed=7)
    assert answer == "答案"
    assert len(calls) == 2
    assert "stop" in calls[0]
    assert "stop" not in calls[1]
    assert calls[1]["seed"] == 7  # 其他参数不受牵连


@pytest.mark.asyncio
async def test_openai_no_strip_on_server_error():
    """R8 反例：非 4xx 错误（含参数名字样）不剥参、不重试，直接抛出。"""
    llm = _make_openai(LLMQuirks())
    calls: list[dict] = []

    async def _always_fail(**kwargs):
        calls.append(dict(kwargs))
        exc = Exception("upstream stream stopped unexpectedly")
        exc.status_code = 500
        raise exc

    llm.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_always_fail))
    )
    with pytest.raises(Exception):
        await llm.generate_text(prompt="hi", stop=["END"])
    assert len(calls) == 1  # 5xx 不触发剥参重试


# ========== anthropic 线 ==========

def _make_anthropic() -> AnthropicLLM:
    llm = AnthropicLLM.__new__(AnthropicLLM)
    llm.api_key = ""
    llm.base_url = "https://api.anthropic.com"
    llm.model = "claude-test"
    llm.timeout = 30
    llm.max_retries = 1
    llm._semaphore = None
    llm._max_concurrent = 5
    llm.default_max_tokens = 4096
    llm.quirks = LLMQuirks()
    return llm


def _anthropic_create_mock(llm: AnthropicLLM) -> AsyncMock:
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="答案")],
        usage=SimpleNamespace(input_tokens=3, output_tokens=2),
        stop_reason="end_turn",
    )
    create = AsyncMock(return_value=response)
    llm.client = SimpleNamespace(messages=SimpleNamespace(create=create))
    return create


@pytest.mark.asyncio
async def test_anthropic_default_omits_thinking_field():
    """默认（无参数）省略 thinking 字段——既有行为保持（opt-in 语义）。"""
    llm = _make_anthropic()
    create = _anthropic_create_mock(llm)
    await llm.generate_text(prompt="hi")
    assert "thinking" not in create.call_args.kwargs


@pytest.mark.asyncio
async def test_anthropic_true_keeps_half_budget():
    """thinking=True → enabled + 预算 1/2（既有行为保持，下限 1024）。"""
    llm = _make_anthropic()
    create = _anthropic_create_mock(llm)
    await llm.generate_text(prompt="hi", max_tokens=2048, thinking=True)
    assert create.call_args.kwargs["thinking"] == {
        "type": "enabled", "budget_tokens": 1024,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("level", "expected_ratio"),
    [("low", 0.25), ("medium", 0.5), ("high", 0.75)],
)
async def test_anthropic_levels_map_budget_ratio(level, expected_ratio):
    """档位 → 预算比例映射（max_tokens 的 1/4、1/2、3/4，下限 1024 钳底）。"""
    llm = _make_anthropic()
    create = _anthropic_create_mock(llm)
    await llm.generate_text(prompt="hi", max_tokens=4000, thinking=level)
    assert create.call_args.kwargs["thinking"]["budget_tokens"] == max(
        1024, int(4000 * expected_ratio)
    )


@pytest.mark.asyncio
async def test_anthropic_stop_and_seed_handling():
    """stop → stop_sequences（字符串归一列表）；seed 无对应能力被静默忽略。"""
    llm = _make_anthropic()
    create = _anthropic_create_mock(llm)
    await llm.generate_text(prompt="hi", stop="END", seed=42)
    kwargs = create.call_args.kwargs
    assert kwargs["stop_sequences"] == ["END"]
    assert "seed" not in kwargs


@pytest.mark.asyncio
async def test_anthropic_tool_choice_converted():
    """tool_choice 映射：required→any；auto→auto；none→不发送字段。"""
    llm = _make_anthropic()
    tools = [{"type": "function", "function": {"name": "search", "parameters": {}}}]

    create = _anthropic_create_mock(llm)
    await llm.generate_with_tools(prompt="hi", tools=tools, tool_choice="required")
    assert create.call_args.kwargs["tool_choice"] == {"type": "any"}

    create = _anthropic_create_mock(llm)
    await llm.generate_with_tools(prompt="hi", tools=tools, tool_choice="auto")
    assert create.call_args.kwargs["tool_choice"] == {"type": "auto"}

    create = _anthropic_create_mock(llm)
    await llm.generate_with_tools(prompt="hi", tools=tools, tool_choice="none")
    assert "tool_choice" not in create.call_args.kwargs


# ========== L-16：thinking 自适应重试异常收口（audit 挂靠） ==========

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
