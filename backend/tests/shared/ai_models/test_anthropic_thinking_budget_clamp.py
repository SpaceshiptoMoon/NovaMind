"""M-15 回归：anthropic thinking 预算钳制——max_tokens ≤ 1024 时省略 thinking 字段。

历史：budget_tokens 只保证下限 1024，未校验与 max_tokens 的上界关系；
Anthropic 硬约束 budget_tokens ≥ 1024 且 < max_tokens，max_tokens ≤ 1024
（含探针 512 档）时两约束不可能同时成立，组装出必被 400 拒绝的违约请求体。
"""
from novamind.shared.ai_models.llm.anthropic_llm import AnthropicLLM


def _make_llm() -> AnthropicLLM:
    """绕过 SDK 初始化构造实例（只测纯解析逻辑）。"""
    llm = AnthropicLLM.__new__(AnthropicLLM)
    llm.model = "claude-sonnet-4-20250514"
    return llm


def test_thinking_budget_resolved_for_normal_max_tokens():
    """正例：max_tokens=2048 → enabled + budget 1024（既有预算行为保持）。"""
    llm = _make_llm()
    assert llm._resolve_thinking_value(True, False, 2048) == {
        "type": "enabled",
        "budget_tokens": 1024,
    }


def test_thinking_omitted_when_max_tokens_too_small():
    """反例：max_tokens=512 → None（钳制生效，不再组装违约请求体）。"""
    llm = _make_llm()
    assert llm._resolve_thinking_value(True, False, 512) is None


def test_thinking_omitted_boundary_1024():
    """反例（边界）：max_tokens=1024 → budget 恰为 1024，违反 budget < max_tokens → None。"""
    llm = _make_llm()
    assert llm._resolve_thinking_value(True, False, 1024) is None


def test_thinking_resolved_just_above_boundary():
    """正例（边界）：max_tokens=1025 → budget 1024 合规（budget < max_tokens 成立）。"""
    llm = _make_llm()
    assert llm._resolve_thinking_value(True, False, 1025) == {
        "type": "enabled",
        "budget_tokens": 1024,
    }


def test_thinking_omitted_unchanged_when_disabled():
    """反例：thinking/enable_thinking 均未启用 → None（既有省略语义不回归）。"""
    llm = _make_llm()
    assert llm._resolve_thinking_value(None, False, 4096) is None
    assert llm._resolve_thinking_value(False, False, 4096) is None


def test_enable_thinking_alias_still_resolves():
    """正例：enable_thinking=True 布尔别名路径经钳制后照常解析。"""
    llm = _make_llm()
    assert llm._resolve_thinking_value(None, True, 4096) == {
        "type": "enabled",
        "budget_tokens": 2048,
    }
    # 别名路径同样受钳制
    assert llm._resolve_thinking_value(None, True, 512) is None
