"""快照透传回归测试：extra_config.options / extra_body 整包直达调用。

快照语义（2026-12-23）：用户模型配置里声明的模型原生参数集必须影响最终
调用——ollama 线经 extra_config.options 并入请求 options（top_k/repeat_penalty/
min_p/seed/stop… 原生参数全集），openai 兼容家族经 extra_config.extra_body
并入请求 extra_body（top_k/frequency_penalty/…）。

不变量（正反两用例）：
1. 快照键流入 payload（此前静默忽略，声明与行为相悖）；
2. 调用级显式参数优先：调用方传的 temperature/top_p/seed 与调用侧管理键
   （prompt_cache_key/thinking_budget）不被快照覆盖；
3. 快照 seed/stop 在调用方未传（None）时生效；
4. 非字典声明静默忽略（快照解析永不失败）。
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from novamind.shared.ai_models.llm.ollama_llm import OllamaLLM
from novamind.shared.ai_models.llm.openai_compatible import OpenAICompatibleLLM

pytestmark = pytest.mark.unit


# ========== ollama 线：extra_config.options → payload["options"] ==========


def _make_ollama(model_options) -> OllamaLLM:
    llm = OllamaLLM.__new__(OllamaLLM)
    llm.api_key = ""
    llm.base_url = "http://localhost:11434"
    llm.model = "qwen3.5:0.8b"
    llm.timeout = 30
    llm.max_retries = 1
    llm._semaphore = None
    llm._max_concurrent = 5
    llm.default_system_prompt = "You are a helpful assistant."
    llm.model_options = model_options if isinstance(model_options, dict) else None
    llm.quirks = None
    llm._http_client = None
    llm._http_client_lock = None
    return llm


def _ollama_ok(payload: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json = MagicMock(return_value=payload)
    resp.raise_for_status = MagicMock()
    return resp


@pytest.mark.asyncio
async def test_ollama_snapshot_options_flow_into_payload():
    """快照 options 键（top_k/repeat_penalty）整包并入请求 options。"""
    llm = _make_ollama({"top_k": 20, "repeat_penalty": 1.1})
    llm._get_http_client = AsyncMock(return_value=MagicMock(
        post=AsyncMock(return_value=_ollama_ok(
            {"message": {"content": "你好"}, "eval_count": 2},
        ))
    ))

    await llm.generate_text(prompt="hi")
    payload = llm._get_http_client.return_value.post.call_args.kwargs["json"]
    assert payload["options"]["top_k"] == 20
    assert payload["options"]["repeat_penalty"] == 1.1


@pytest.mark.asyncio
async def test_ollama_managed_keys_beat_snapshot():
    """调用级显式参数优先：快照 temperature/top_p/num_predict 不覆盖调用值。"""
    llm = _make_ollama({"temperature": 0.1, "top_p": 0.1, "num_predict": 1})
    llm._get_http_client = AsyncMock(return_value=MagicMock(
        post=AsyncMock(return_value=_ollama_ok(
            {"message": {"content": "你好"}, "eval_count": 2},
        ))
    ))

    await llm.generate_text(prompt="hi", max_tokens=300, temperature=0.7, top_p=0.8)
    payload = llm._get_http_client.return_value.post.call_args.kwargs["json"]
    assert payload["options"]["temperature"] == 0.7
    assert payload["options"]["top_p"] == 0.8
    assert payload["options"]["num_predict"] == 300


@pytest.mark.asyncio
async def test_ollama_snapshot_seed_applies_when_caller_unset():
    """快照 seed 在调用方未传（None）时生效；调用方传值则调用方优先。"""
    llm = _make_ollama({"seed": 42})
    llm._get_http_client = AsyncMock(return_value=MagicMock(
        post=AsyncMock(return_value=_ollama_ok(
            {"message": {"content": "你好"}, "eval_count": 2},
        ))
    ))

    await llm.generate_text(prompt="hi")
    payload = llm._get_http_client.return_value.post.call_args.kwargs["json"]
    assert payload["options"]["seed"] == 42

    await llm.generate_text(prompt="hi", seed=7)
    payload = llm._get_http_client.return_value.post.call_args.kwargs["json"]
    assert payload["options"]["seed"] == 7


@pytest.mark.asyncio
async def test_ollama_non_dict_options_silently_ignored():
    """非字典声明静默忽略（快照解析永不失败），payload 不被污染。"""
    llm = _make_ollama("top_k=20")
    assert llm.model_options is None
    llm._get_http_client = AsyncMock(return_value=MagicMock(
        post=AsyncMock(return_value=_ollama_ok(
            {"message": {"content": "你好"}, "eval_count": 2},
        ))
    ))

    await llm.generate_text(prompt="hi")
    payload = llm._get_http_client.return_value.post.call_args.kwargs["json"]
    assert set(payload["options"]) == {"num_predict", "temperature", "top_p"}


# ========== openai 兼容家族：extra_config.extra_body → 请求 extra_body ==========


def _make_openai(snapshot_extra_body) -> OpenAICompatibleLLM:
    with patch("novamind.shared.ai_models.llm.openai_compatible.AsyncOpenAI"):
        return OpenAICompatibleLLM(
            api_key="test-key", base_url="http://test", model_name="test-model",
            snapshot_extra_body=snapshot_extra_body,
        )


def _openai_ok(content: str = "ok") -> MagicMock:
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = content
    resp.usage.completion_tokens = 10
    return resp


@pytest.mark.asyncio
async def test_openai_snapshot_extra_body_flows():
    """快照 extra_body 键（top_k）并入请求 extra_body。"""
    client = _make_openai({"top_k": 40})
    captured = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return _openai_ok()

    client.client.chat.completions.create = AsyncMock(side_effect=fake_create)

    await client.generate_text("hi", max_tokens=100)
    assert captured["extra_body"]["top_k"] == 40


@pytest.mark.asyncio
async def test_openai_managed_keys_beat_snapshot():
    """调用侧管理键优先：prompt_cache_key/thinking_budget 不被快照覆盖。"""
    client = _make_openai({
        "prompt_cache_key": "snapshot-key",
        "thinking_budget": 16,
        "top_k": 40,
    })
    captured = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return _openai_ok()

    client._prompt_cache_key = "caller-key"
    client.client.chat.completions.create = AsyncMock(side_effect=fake_create)

    await client.generate_text("hi", max_tokens=2048, thinking=True)
    extra = captured["extra_body"]
    assert extra["prompt_cache_key"] == "caller-key"
    assert extra["thinking_budget"] == max(int(2048 * client.quirks.thinking_budget_ratio), 16)
    assert extra["top_k"] == 40


@pytest.mark.asyncio
async def test_openai_non_dict_extra_body_silently_ignored():
    """非字典声明静默忽略（快照解析永不失败），请求不被污染。"""
    client = _make_openai("top_k=40")
    assert client.snapshot_extra_body is None
    captured = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return _openai_ok()

    client.client.chat.completions.create = AsyncMock(side_effect=fake_create)

    await client.generate_text("hi", max_tokens=100)
    assert "top_k" not in captured.get("extra_body", {})


@pytest.mark.asyncio
async def test_openai_client_options_passthrough():
    """快照 client 键（SDK 构造参数集）整包透传 AsyncOpenAI。"""
    with patch("novamind.shared.ai_models.llm.openai_compatible.AsyncOpenAI") as mock_ctor:
        from novamind.shared.ai_models.llm import create_llm_client

        client = create_llm_client(
            protocol="openai", base_url="http://test", model_name="m",
            client_options={
                "organization": "org-1",
                "default_headers": {"X-Gateway-Token": "t"},
                "websocket_base_url": "wss://rt.example.com",
            },
        )
        ctor_kwargs = mock_ctor.call_args.kwargs
        assert ctor_kwargs["organization"] == "org-1"
        assert ctor_kwargs["default_headers"] == {"X-Gateway-Token": "t"}
        assert ctor_kwargs["websocket_base_url"] == "wss://rt.example.com"


@pytest.mark.asyncio
async def test_openai_managed_keys_not_hijackable():
    """托管键不可被快照劫持：api_key/timeout 恒取一等列与 tenacity 契约。"""
    with patch("novamind.shared.ai_models.llm.openai_compatible.AsyncOpenAI") as mock_ctor:
        import httpx
        from novamind.shared.ai_models.llm import create_llm_client

        client = create_llm_client(
            protocol="openai", base_url="http://test", model_name="m",
            api_key="test-key", timeout=77,
            client_options={"api_key": "hijack", "timeout": 999, "max_retries": 99},
        )
        ctor_kwargs = mock_ctor.call_args.kwargs
        assert ctor_kwargs["api_key"] == "test-key"  # 一等列凭据不可被劫持
        assert ctor_kwargs["timeout"] == httpx.Timeout(77, connect=10.0)  # 快照 999 被剥除
        assert ctor_kwargs["max_retries"] == 0  # tenacity 契约：SDK 内置重试恒禁用


@pytest.mark.asyncio
async def test_openai_client_options_absent_not_sent():
    """未声明时不透传：SDK 对未知参数构造期 TypeError（fail fast），None=零侵入。"""
    with patch("novamind.shared.ai_models.llm.openai_compatible.AsyncOpenAI") as mock_ctor:
        from novamind.shared.ai_models.llm import create_llm_client

        client = create_llm_client(protocol="openai", base_url="http://test", model_name="m")
        ctor_kwargs = mock_ctor.call_args.kwargs
        assert "organization" not in ctor_kwargs
        assert "default_headers" not in ctor_kwargs


# ========== 统一键跨协议翻译：thinking / top_k ==========


@pytest.mark.asyncio
async def test_ollama_unified_thinking_and_top_k_translate_to_native():
    """统一键 thinking/top_k → ollama 线 think 字段与 options.top_k。"""
    llm = _make_ollama({"repeat_penalty": 1.1})  # 口袋原生键
    from novamind.shared.ai_models.llm.quirks import resolve_quirks

    llm.quirks = resolve_quirks(
        None, "", {"thinking": True, "top_k": 20},  # 统一键
    )
    llm._get_http_client = AsyncMock(return_value=MagicMock(
        post=AsyncMock(return_value=_ollama_ok(
            {"message": {"content": "你好"}, "eval_count": 2},
        ))
    ))

    await llm.generate_text(prompt="hi")
    payload = llm._get_http_client.return_value.post.call_args.kwargs["json"]
    assert payload["think"] is True          # 统一 thinking → 原生 think
    assert payload["options"]["top_k"] == 20  # 统一 top_k → options.top_k
    assert payload["options"]["repeat_penalty"] == 1.1  # 口袋原生键并存


@pytest.mark.asyncio
async def test_openai_unified_thinking_and_top_k_translate_to_native():
    """统一键 thinking/top_k → openai 线 enable_thinking 与 extra_body.top_k。"""
    with patch("novamind.shared.ai_models.llm.openai_compatible.AsyncOpenAI"):
        from novamind.shared.ai_models.llm import create_llm_client

        client = create_llm_client(
            protocol="openai", base_url="http://test", model_name="m",
            snapshot_extra_body={"frequency_penalty": 0.2},
        )
    from novamind.shared.ai_models.llm.quirks import resolve_quirks

    client.quirks = resolve_quirks(
        None, "", {"thinking": True, "top_k": 40},
    )
    captured = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return _openai_ok()

    client.client.chat.completions.create = AsyncMock(side_effect=fake_create)

    await client.generate_text("hi", max_tokens=2048)  # 不传 thinking：声明驱动
    extra = captured["extra_body"]
    assert extra["enable_thinking"] is True   # 统一 thinking → enable_thinking
    assert extra["top_k"] == 40               # 统一 top_k → extra_body.top_k
    assert extra["frequency_penalty"] == 0.2  # 口袋原生键并存
    assert "thinking_budget" in extra         # 预算随思考开启注入


@pytest.mark.asyncio
async def test_unified_thinking_false_beats_force_thinking_inference():
    """优先级：显式统一键 > 厂商推断——thinking=false 压过 force_thinking 注册表。"""
    from novamind.shared.ai_models.llm.quirks import LLMQuirks

    llm = _make_ollama(None)
    # 注册表推断 force_thinking=True 的同时，用户显式声明 thinking=false
    llm.quirks = LLMQuirks(force_thinking=True, thinking=False)
    llm._get_http_client = AsyncMock(return_value=MagicMock(
        post=AsyncMock(return_value=_ollama_ok(
            {"message": {"content": "你好"}, "eval_count": 2},
        ))
    ))

    await llm.generate_text(prompt="hi")
    payload = llm._get_http_client.return_value.post.call_args.kwargs["json"]
    assert payload["think"] is False  # 显式统一键胜出


def test_supports_thinking_false_converges_to_unified_thinking():
    """快照收敛升级：supports_thinking=false → 统一 thinking=false（跨协议）。"""
    from novamind.shared.ai_models.llm.quirks import resolve_quirks

    quirks = resolve_quirks(None, "", {"supports_thinking": False})
    assert quirks.thinking is False  # ollama 旧键 think 已随统一键退役


# ========== 生成参数快照默认层：调用显式 > 快照默认 > 类默认 ==========


@pytest.mark.asyncio
async def test_gen_defaults_apply_when_param_omitted():
    """调用省略参数 → 快照默认生效（openai 线 temperature/max_tokens）。"""
    with patch("novamind.shared.ai_models.llm.openai_compatible.AsyncOpenAI"):
        from novamind.shared.ai_models.llm import create_llm_client

        client = create_llm_client(
            protocol="openai", base_url="http://test", model_name="m",
            gen_defaults={"temperature": 0.3, "max_tokens": 512},
        )
    captured = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return _openai_ok()

    client.client.chat.completions.create = AsyncMock(side_effect=fake_create)

    await client.generate_text("hi")  # 全部省略
    assert captured["temperature"] == 0.3
    assert captured["max_tokens"] == 512


@pytest.mark.asyncio
async def test_gen_defaults_param_explicit_wins():
    """调用显式参数优先于快照默认（openai 线）。"""
    with patch("novamind.shared.ai_models.llm.openai_compatible.AsyncOpenAI"):
        from novamind.shared.ai_models.llm import create_llm_client

        client = create_llm_client(
            protocol="openai", base_url="http://test", model_name="m",
            gen_defaults={"temperature": 0.3},
        )
    captured = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return _openai_ok()

    client.client.chat.completions.create = AsyncMock(side_effect=fake_create)

    await client.generate_text("hi", temperature=0.9)
    assert captured["temperature"] == 0.9


@pytest.mark.asyncio
async def test_gen_defaults_ollama_temperature():
    """ollama 线：省略 → 快照默认进 options；无快照 → 类默认 0.7。"""
    with patch("novamind.shared.ai_models.llm.openai_compatible.AsyncOpenAI"):
        pass
    from novamind.shared.ai_models.llm import create_llm_client

    client = create_llm_client(
        protocol="ollama", base_url="http://localhost:11434", model_name="m",
        gen_defaults={"temperature": 0.3},
    )
    llm = _make_ollama(None)
    llm._gen_defaults = client._gen_defaults
    llm._get_http_client = AsyncMock(return_value=MagicMock(
        post=AsyncMock(return_value=_ollama_ok(
            {"message": {"content": "你好"}, "eval_count": 2},
        ))
    ))

    await llm.generate_text(prompt="hi")
    payload = llm._get_http_client.return_value.post.call_args.kwargs["json"]
    assert payload["options"]["temperature"] == 0.3


def _anthropic_ok(content: str = "ok") -> MagicMock:
    resp = MagicMock()
    resp.content = [MagicMock(type="text", text=content)]
    resp.stop_reason = "end_turn"
    resp.usage = MagicMock(input_tokens=10, output_tokens=5)
    return resp


@pytest.mark.asyncio
async def test_gen_defaults_anthropic_temperature():
    """anthropic 线：省略 → 快照默认进 kwargs temperature。"""
    from novamind.shared.ai_models.llm.anthropic_llm import AnthropicLLM

    llm = AnthropicLLM.__new__(AnthropicLLM)
    llm.api_key = "k"
    llm.base_url = "https://api.anthropic.com"
    llm.model = "claude-test"
    llm.timeout = 30
    llm.max_retries = 1
    llm._semaphore = None
    llm._max_concurrent = 5
    llm.default_max_tokens = 1024
    llm.quirks = None
    llm.snapshot_extra_body = None
    llm._gen_defaults = {"temperature": 0.3}
    llm.client = MagicMock()
    llm.client.messages.create = AsyncMock(return_value=_anthropic_ok("ok"))

    await llm.generate_text(prompt="hi")
    kwargs = llm.client.messages.create.call_args.kwargs
    assert kwargs["temperature"] == 0.3
