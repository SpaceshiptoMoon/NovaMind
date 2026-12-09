"""vlm 独立工厂注册表测试（纯 mock，不打真实 API）。

验证不变量（正反两用例）：
1. 分线独立：同一协议键 openai 在 vlm 工厂与 llm 工厂各自受理、互不影响；
   qwen_video 只在 vlm 工厂受理（llm 工厂显式报错）；
2. 四协议齐：openai/qwen_video/anthropic/ollama 全部可构造；
3. 反例：未知协议 ValueError；quirks 兜底补设（Ollama 构造器吞 quirks）。
"""
import pytest
from novamind.shared.ai_models.llm import (
    AnthropicLLM,
    OllamaLLM,
    OpenAICompatibleLLM,
    OpenAICompatibleVideoLLM,
)
from novamind.shared.ai_models.llm.quirks import LLMQuirks
from novamind.shared.ai_models.vlm import create_vlm_client

pytestmark = pytest.mark.unit


def test_all_four_protocols_constructible() -> None:
    """vlm 协议集四键全部可构造，映射到正确实现类。"""
    base = dict(api_key="k", base_url="https://x.example", model_name="m")
    assert isinstance(create_vlm_client(protocol="openai", **base), OpenAICompatibleLLM)
    assert isinstance(create_vlm_client(protocol="qwen_video", **base), OpenAICompatibleVideoLLM)
    assert isinstance(create_vlm_client(protocol="anthropic", **base), AnthropicLLM)
    assert isinstance(create_vlm_client(protocol="ollama", **base), OllamaLLM)


def test_line_independence_same_key_different_factories() -> None:
    """分线独立：openai 键两线各自受理；qwen_video 仅 vlm 线受理。"""
    from novamind.shared.ai_models.llm import create_llm_client

    vlm_client = create_vlm_client(
        protocol="openai", api_key="k", base_url="https://x.example", model_name="m"
    )
    llm_client = create_llm_client(
        protocol="openai", api_key="k", base_url="https://x.example", model_name="m"
    )
    # 同键各自构造成功，vlm 线不影响 llm 线的实现选择
    assert type(vlm_client) is OpenAICompatibleLLM
    assert type(llm_client) is OpenAICompatibleLLM

    with pytest.raises(ValueError, match="不支持的 LLM 协议"):
        create_llm_client(
            protocol="qwen_video", api_key="k", base_url="https://x.example", model_name="m"
        )


def test_unknown_protocol_rejected() -> None:
    """反例：未知协议显式报错（fail fast）。"""
    with pytest.raises(ValueError, match="不支持的 VLM 协议"):
        create_vlm_client(
            protocol="gemini", api_key="k", base_url="https://x.example", model_name="m"
        )


def test_quirks_fallback_injection() -> None:
    """quirks 兜底补设：构造器吞掉 quirks 的客户端（Ollama）也能拿到声明。"""
    quirks = LLMQuirks(stream_only=True)
    client = create_vlm_client(
        protocol="ollama",
        base_url="http://localhost:11434",
        model_name="llava",
        quirks=quirks,
    )
    assert client.quirks is quirks
