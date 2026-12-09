"""VLM 客户端包：与 LLM 分线维护的独立工厂。

与 llm 包共享线协议客户端类（协议实现是线协议的忠实适配，不重复造类），
但 vlm 拥有独立的注册表/协议集/探针线，独立演化互不牵连。协议→实现映射
与既有 fail-fast 契约对齐：qwen_video 才有视频帧能力（media_processing
以 hasattr(generate_text_from_frames) 守卫），openai 映射纯文本实现类。
"""

from novamind.shared.ai_models.base_model import BaseLLM, LLMCapabilities, resolve_capabilities
from novamind.shared.ai_models.llm import (
    AnthropicLLM,
    OllamaLLM,
    OpenAICompatibleLLM,
    OpenAICompatibleVideoLLM,
)
from novamind.shared.ai_models.llm.quirks import LLMQuirks

# vlm 注册表：qwen_video 承载视频帧/URL 能力；openai 保持纯文本实现类
# （与 llm 线同款映射）——不做超集直挂，避免把帧能力放行给不支持的 provider
_VLM_REGISTRY: dict[str, type[BaseLLM]] = {
    "openai": OpenAICompatibleLLM,
    "qwen_video": OpenAICompatibleVideoLLM,
    "anthropic": AnthropicLLM,
    "ollama": OllamaLLM,
}


def create_vlm_client(
    protocol: str,
    api_key: str = "",
    base_url: str = "",
    model_name: str = "",
    timeout: int = 60,
    max_retries: int = 3,
    max_concurrent: int = 10,
    prompt_cache_key: str | None = None,
    quirks: LLMQuirks | None = None,
    **kwargs,
) -> BaseLLM:
    """根据 protocol 从 vlm 注册表创建对应的 VLM 客户端。

    Args:
        protocol: 协议类型 (openai / qwen_video / anthropic / ollama)。
        api_key: API 密钥。
        base_url: API 基础 URL。
        model_name: 模型名称。
        timeout: 超时时间（秒）。
        max_retries: 最大重试次数。
        max_concurrent: 最大并发数。
        prompt_cache_key: 提示缓存键（OpenAI 兼容客户端消费）。
        quirks: provider/model 怪癖声明；None 时按 base_url+model 自动解析。
        **kwargs: 协议特定的额外参数。

    Returns:
        BaseLLM 实例（vlm 线）。

    Raises:
        ValueError: 不支持的 protocol。
    """
    common_kwargs = {
        "api_key": api_key,
        "base_url": base_url,
        "model_name": model_name,
        "timeout": timeout,
        "max_retries": max_retries,
        "max_concurrent": max_concurrent,
    }
    if prompt_cache_key is not None:
        common_kwargs["prompt_cache_key"] = prompt_cache_key
    if quirks is not None:
        common_kwargs["quirks"] = quirks

    cls = _VLM_REGISTRY.get(protocol or "")
    if cls is None:
        raise ValueError(f"不支持的 VLM 协议: {protocol}")
    client = cls(**common_kwargs, **kwargs)
    # 兜底补设 quirks：Ollama 构造器不透传 quirks（**kwargs 吞掉），用户
    # extra_config 声明会静默失效；已自行设置实例属性的类不覆盖。
    if quirks is not None and not hasattr(client, "quirks"):
        client.quirks = quirks
    return client


__all__ = [
    "BaseLLM",
    "LLMCapabilities",
    "resolve_capabilities",
    "create_vlm_client",
]
