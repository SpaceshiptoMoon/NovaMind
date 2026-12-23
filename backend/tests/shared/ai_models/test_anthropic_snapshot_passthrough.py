"""anthropic 快照透传回归测试：extra_config.extra_body 整包并入请求 kwargs。

快照语义（2026-12-23）：用户模型配置声明的 anthropic 原生参数
（top_k/stop_sequences/metadata…）必须影响最终调用——此前 anthropic 线
没有透传口袋，声明静默失效。

不变量（正反两用例）：
1. 快照键流入 messages.create kwargs（top_k/metadata）；
2. 调用级显式参数优先：max_tokens/temperature/messages 等管理键不被覆盖；
3. 非字典声明静默忽略（快照解析永不失败）。
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from novamind.shared.ai_models.llm.anthropic_llm import AnthropicLLM

pytestmark = pytest.mark.unit


def _make_llm(snapshot_extra_body) -> AnthropicLLM:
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
    llm.snapshot_extra_body = (
        snapshot_extra_body if isinstance(snapshot_extra_body, dict) else None
    )
    llm.client = MagicMock()
    return llm


def _anthropic_ok(content: str = "ok") -> MagicMock:
    resp = MagicMock()
    resp.content = [MagicMock(type="text", text=content)]
    resp.stop_reason = "end_turn"
    resp.usage = MagicMock(input_tokens=10, output_tokens=5)
    return resp


@pytest.mark.asyncio
async def test_snapshot_keys_flow_into_create_kwargs():
    """快照键（top_k/metadata）整包并入 messages.create kwargs。"""
    llm = _make_llm({"top_k": 20, "metadata": {"user_id": "u1"}})
    llm.client.messages.create = AsyncMock(return_value=_anthropic_ok())

    await llm.generate_text(prompt="hi")
    kwargs = llm.client.messages.create.call_args.kwargs
    assert kwargs["top_k"] == 20
    assert kwargs["metadata"] == {"user_id": "u1"}


@pytest.mark.asyncio
async def test_managed_keys_beat_snapshot():
    """调用级显式参数优先：快照 temperature/max_tokens 不覆盖调用值。"""
    llm = _make_llm({"temperature": 0.1, "max_tokens": 1})
    llm.client.messages.create = AsyncMock(return_value=_anthropic_ok())

    await llm.generate_text(prompt="hi", max_tokens=2048, temperature=0.7)
    kwargs = llm.client.messages.create.call_args.kwargs
    assert kwargs["temperature"] == 0.7
    assert kwargs["max_tokens"] == 2048


@pytest.mark.asyncio
async def test_non_dict_snapshot_silently_ignored():
    """非字典声明静默忽略（快照解析永不失败），请求不被污染。"""
    llm = _make_llm("top_k=20")
    assert llm.snapshot_extra_body is None
    llm.client.messages.create = AsyncMock(return_value=_anthropic_ok())

    await llm.generate_text(prompt="hi")
    kwargs = llm.client.messages.create.call_args.kwargs
    assert "top_k" not in kwargs


# ========== client 口袋：SDK 构造透传（default_headers 合并 / 托管键防劫持） ==========


def _make_llm_with_pocket(client_options) -> tuple[AnthropicLLM, MagicMock]:
    """完整 __init__ 构造（含 AsyncAnthropic，patch 掉 SDK 避免真连）。"""
    with patch("anthropic.AsyncAnthropic") as mock_ctor:
        llm = AnthropicLLM(
            api_key="sk-real", base_url="https://api.anthropic.com",
            model_name="claude-test", auth_type="api_key",
            client_options=client_options,
        )
    return llm, mock_ctor


class TestClientPocket:
    def test_default_headers_merge_with_auth(self):
        """快照 default_headers 与鉴权压头并存合并（网关路由头场景）。"""
        llm, mock_ctor = _make_llm_with_pocket({"default_headers": {"X-Gateway-Token": "t"}})
        sent = mock_ctor.call_args.kwargs["default_headers"]
        # 鉴权压头保留（auth_type=api_key：Authorization 压制）+ 快照头并入
        assert sent["X-Gateway-Token"] == "t"
        assert "Authorization" in sent

    def test_managed_keys_not_hijackable(self):
        """托管键防劫持：快照 api_key/base_url/timeout 不可覆盖一等列与契约。"""
        llm, mock_ctor = _make_llm_with_pocket({
            "api_key": "hijack", "base_url": "https://hijack",
            "timeout": 999, "max_retries": 99,
            "default_query": {"v": "1"},
        })
        sent = mock_ctor.call_args.kwargs
        assert sent["api_key"] == "sk-real"      # 一等列凭据不可劫持
        assert sent["base_url"] == "https://api.anthropic.com"
        assert sent["default_query"] == {"v": "1"}  # 非托管键正常透传
        # timeout/max_retries 由 __init__ 契约接管（构造器固定值）
