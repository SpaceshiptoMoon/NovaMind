"""U-1/U-2/U-6：anthropic_llm.py 两分支合并后的缝合语义回归。

main 刚完成两分支合并，本文件锁定缝合体的合并后语义不漂移：

- U-1 ``_resolve_thinking_value``：WIP 档位映射（low/medium/high → 1/4、1/2、
  3/4 预算）与 M-15 max_tokens≤1024 钳制共存——档位路径同样受钳制覆盖，
  未知档位 debug 降级中档。
- U-2 ``generate_text`` 参数缝合：thinking/stop 进 kwargs、seed 静默忽略
  （Anthropic 无对应能力）；tool_choice 经 ``_convert_tool_choice`` 映射；
  SDK 异常经 translate_provider_error 翻译为中文（H-06 在合并体生效）；
  源码无 tenacity/@retry（X4 不回潮）。
- U-6 ``_convert_tool_choice`` 五映射（auto/none/required/函数字典/None）。
"""
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import novamind.shared.ai_models.llm.anthropic_llm as anthropic_llm_module
import pytest
from novamind.shared.ai_models.errors import ModelProviderError
from novamind.shared.ai_models.llm.anthropic_llm import AnthropicLLM

pytestmark = pytest.mark.unit


def _make_llm() -> AnthropicLLM:
    """绕过 SDK 初始化构造实例（只测纯解析逻辑，client 按需另挂桩）。"""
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


# ==================== U-1 档位×预算矩阵 ====================


class TestU1ThinkingTierBudgetMatrix:
    """档位映射与 M-15 钳制的缝合矩阵（含边界与未知档位降级）。"""

    def setup_method(self):
        self.llm = _make_llm()

    def test_high_tier_2048_maps_to_budget_1536(self):
        """正例：high 档 3/4 预算——2048×0.75=1536（档位映射在合并体生效）。"""
        assert self.llm._resolve_thinking_value("high", False, 2048) == {
            "type": "enabled",
            "budget_tokens": 1536,
        }

    def test_low_tier_512_clamped_to_none(self):
        """反例：low 档 + max_tokens=512——钳制覆盖档位路径，省略 thinking。"""
        assert self.llm._resolve_thinking_value("low", False, 512) is None

    def test_bool_true_1025_budget_floor_1024(self):
        """边界正例：True 布尔 + 1025——int(1025×0.5)=512 抬到下限 1024。"""
        assert self.llm._resolve_thinking_value(True, False, 1025) == {
            "type": "enabled",
            "budget_tokens": 1024,
        }

    def test_medium_tier_boundary_1024_omitted(self):
        """边界反例：medium 档 + max_tokens=1024 恰在钳制线上——None。"""
        assert self.llm._resolve_thinking_value("medium", False, 1024) is None

    def test_unknown_tier_debug_fallback_to_medium_budget(self, monkeypatch):
        """未知档位：debug 告知降级中档，预算按 0.5 映射（4096→2048）。"""
        debug_calls: list[tuple[str, dict]] = []

        class _RecordingLogger:
            def debug(self, msg, **kw):
                debug_calls.append((msg, kw))

            def info(self, msg, **kw):
                pass

            def warning(self, msg, **kw):
                pass

            def error(self, msg, **kw):
                pass

        monkeypatch.setattr(anthropic_llm_module, "logger", _RecordingLogger())

        assert self.llm._resolve_thinking_value("ultra", False, 4096) == {
            "type": "enabled",
            "budget_tokens": 2048,
        }
        assert any("降级为中档" in msg for msg, _ in debug_calls), (
            "未知档位未打 debug 降级日志"
        )

    def test_known_tier_no_degradation_debug(self, monkeypatch):
        """反例（不误伤）：已知档位不打「降级」debug 日志。"""
        debug_calls: list[str] = []

        class _RecordingLogger:
            def debug(self, msg, **kw):
                debug_calls.append(msg)

            def info(self, msg, **kw):
                pass

            def warning(self, msg, **kw):
                pass

            def error(self, msg, **kw):
                pass

        monkeypatch.setattr(anthropic_llm_module, "logger", _RecordingLogger())

        assert self.llm._resolve_thinking_value("high", False, 4096) == {
            "type": "enabled",
            "budget_tokens": 3072,
        }
        assert not any("降级" in msg for msg in debug_calls)


# ==================== U-2 generate_text 参数缝合 ====================


class TestU2GenerateTextStitching:
    """合并体参数缝合：thinking/stop/seed 与异常翻译在 generate_text 生效。"""

    def _stub_text_response(self):
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text="ok")],
            usage=SimpleNamespace(input_tokens=1, output_tokens=2),
            stop_reason="end_turn",
        )

    @pytest.mark.asyncio
    async def test_thinking_stop_stitched_into_kwargs_seed_ignored(self):
        """thinking/stop 进 kwargs；seed 静默忽略（Anthropic 无对应能力）。"""
        llm = _make_llm()
        llm.client.messages.create = AsyncMock(return_value=self._stub_text_response())

        text = await llm.generate_text(
            "hi", max_tokens=2048, thinking="high", stop="END", seed=42,
        )

        assert text == "ok"
        kwargs = llm.client.messages.create.call_args.kwargs
        assert kwargs["thinking"] == {"type": "enabled", "budget_tokens": 1536}
        assert kwargs["stop_sequences"] == ["END"]
        # 接口对齐参数：签名收下但 Anthropic 无对应能力，不进请求体
        assert "seed" not in kwargs

    @pytest.mark.asyncio
    async def test_stop_priority_over_stop_sequences(self):
        """stop 与 stop_sequences 同时传入时 stop 优先；stop=None 时回落原生参数。"""
        llm = _make_llm()
        llm.client.messages.create = AsyncMock(return_value=self._stub_text_response())

        await llm.generate_text("hi", stop=["n1"], stop_sequences=["s1"])
        assert llm.client.messages.create.call_args.kwargs["stop_sequences"] == ["n1"]

        await llm.generate_text("hi", stop=None, stop_sequences=["s1", "s2"])
        assert llm.client.messages.create.call_args.kwargs["stop_sequences"] == ["s1", "s2"]

    @pytest.mark.asyncio
    async def test_tool_choice_wired_through_convert_in_generate_with_tools(self):
        """generate_with_tools 的 tool_choice 经 _convert_tool_choice 进 kwargs。"""
        llm = _make_llm()
        llm.client.messages.create = AsyncMock(return_value=SimpleNamespace(
            content=[SimpleNamespace(type="text", text="picked")],
            usage=None,
            stop_reason="end_turn",
        ))
        tools = [{
            "type": "function",
            "function": {"name": "get_weather", "description": "d", "parameters": {}},
        }]

        await llm.generate_with_tools("hi", tools=tools, tool_choice="required")
        kwargs = llm.client.messages.create.call_args.kwargs
        assert kwargs["tool_choice"] == {"type": "any"}

        await llm.generate_with_tools("hi", tools=tools, tool_choice="auto")
        assert llm.client.messages.create.call_args.kwargs["tool_choice"] == {"type": "auto"}

    @pytest.mark.asyncio
    async def test_sdk_exception_translated_to_chinese(self):
        """SDK 异常经 translate_provider_error 翻译为中文文案（H-06 在合并体生效）。"""
        llm = _make_llm()
        original = Exception("Error code: 403 - {'error': {'message': 'Access denied'}}")
        llm.client.messages.create = AsyncMock(side_effect=original)

        with pytest.raises(ModelProviderError, match="无权访问") as exc_info:
            await llm.generate_text("hi")
        assert exc_info.value.__cause__ is original
        assert exc_info.value.status_code == 403

    def test_source_has_no_tenacity_retry(self):
        """源码级断言：合并体不回潮 tenacity/@retry 第二套重试（X4）。"""
        source = inspect.getsource(anthropic_llm_module)
        assert "tenacity" not in source
        assert "@retry" not in source


# ==================== U-6 _convert_tool_choice 五映射 ====================


class TestU6ConvertToolChoice:
    """OpenAI tool_choice → Anthropic 格式的五条映射。"""

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("auto", {"type": "auto"}),
            (None, {"type": "auto"}),  # None 视同 auto（缺省语义）
            ("none", None),  # Anthropic 无 none 语义：省略字段
            ("required", {"type": "any"}),
            (
                {"function": {"name": "get_weather"}},
                {"type": "tool", "name": "get_weather"},
            ),
        ],
        ids=["auto", "none-sentinel", "none", "required", "function-dict"],
    )
    def test_five_mappings(self, raw, expected):
        assert AnthropicLLM._convert_tool_choice(raw) == expected

    def test_function_dict_without_name_falls_back_to_none(self):
        """反例：函数字典缺 name → 不发送字段（None），不组装违约 tool_choice。"""
        assert AnthropicLLM._convert_tool_choice({"function": {}}) is None
        assert AnthropicLLM._convert_tool_choice({"type": "function"}) is None
