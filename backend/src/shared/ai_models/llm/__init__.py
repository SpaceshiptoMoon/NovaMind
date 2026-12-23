"""LLM 客户端包：多协议统一构造入口。

R5 工厂自注册：client 类挂 _FACTORY_PROTOCOL 属性入注册表，create_llm_client 查表构造，新增协议不改分支链。
"""

from novamind.shared.ai_models.base_model import BaseLLM, LLMCapabilities, resolve_capabilities
from novamind.shared.ai_models.llm.anthropic_llm import AnthropicLLM
from novamind.shared.ai_models.llm.ollama_llm import OllamaLLM
from novamind.shared.ai_models.llm.openai_compatible import OpenAICompatibleLLM
from novamind.shared.ai_models.llm.openai_compatible_video import (
    OpenAICompatibleVideoLLM,
    VideoInputNotSupportedError,
)
from novamind.shared.ai_models.llm.quirks import LLMQuirks, resolve_quirks

AnthropicLLM._FACTORY_PROTOCOL = "anthropic"
OllamaLLM._FACTORY_PROTOCOL = "ollama"
OpenAICompatibleLLM._FACTORY_PROTOCOL = "openai"

# 注意：qwen_video（含视频输入的超集客户端）归 vlm 工厂注册表——vlm 与 llm
# 分线维护，llm 线不再受理该协议键（传 qwen_video 到本工厂会显式报错）
_LLM_REGISTRY: dict[str, type[BaseLLM]] = {
    cls._FACTORY_PROTOCOL: cls  # type: ignore[attr-defined]
    for cls in (OpenAICompatibleLLM, AnthropicLLM, OllamaLLM)
}


def create_llm_client(
    protocol: str,
    api_key: str = "",
    base_url: str = "",
    model_name: str = "",
    timeout: int = 60,
    max_retries: int = 3,
    max_concurrent: int = 10,
    quirks: LLMQuirks | None = None,
    model_options: dict | None = None,
    snapshot_extra_body: dict | None = None,
    organization: str | None = None,
    project: str | None = None,
    websocket_base_url: str | None = None,
    default_headers: dict | None = None,
    default_query: dict | None = None,
    **kwargs,
) -> BaseLLM:
    """
    根据 protocol 从注册表创建对应的 LLM 客户端

    Args:
        protocol: 协议类型 (openai / qwen_video / anthropic / ollama)
        api_key: API 密钥
        base_url: API 基础 URL
        model_name: 模型名称
        timeout: 超时时间（秒）
        max_retries: 最大重试次数
        max_concurrent: 最大并发数
        quirks: provider/model 怪癖声明；None 时 OpenAI 兼容客户端按
            base_url+model 自动解析，其他协议客户端忽略。
        model_options: Ollama 快照透传（extra_config.options 整包），并入请求
            options，调用级显式参数优先；其他协议忽略。
        snapshot_extra_body: openai 兼容家族快照透传（extra_config.extra_body
            整包），并入请求 extra_body，管理键优先；其他协议忽略。
        **kwargs: 协议特定的额外参数

    Returns:
        BaseLLM 实例

    Raises:
        ValueError: 不支持的 protocol
    """
    common_kwargs = {
        "api_key": api_key,
        "base_url": base_url,
        "model_name": model_name,
        "timeout": timeout,
        "max_retries": max_retries,
        "max_concurrent": max_concurrent,
    }
    if quirks is not None:
        common_kwargs["quirks"] = quirks
    if model_options is not None:
        common_kwargs["model_options"] = model_options
    if snapshot_extra_body is not None:
        common_kwargs["snapshot_extra_body"] = snapshot_extra_body
    # OpenAI SDK 客户端构造参数快照透传：仅 openai 兼容家族消费，
    # 其他协议类 **kwargs 吸收（无副作用）
    if organization:
        common_kwargs["organization"] = organization
    if project:
        common_kwargs["project"] = project
    if websocket_base_url:
        common_kwargs["websocket_base_url"] = websocket_base_url
    if default_headers is not None:
        common_kwargs["default_headers"] = default_headers
    if default_query is not None:
        common_kwargs["default_query"] = default_query

    cls = _LLM_REGISTRY.get(protocol or "")
    if cls is None:
        raise ValueError(f"不支持的 LLM 协议: {protocol}")
    client = cls(**common_kwargs, **kwargs)
    # 兜底补设 quirks：Ollama 构造器不透传 quirks（**kwargs 吞掉），
    # 用户 extra_config 声明（stream_only/supports_tools 等）在 Ollama 上会
    # 静默失效；已自行设置实例属性的类（OpenAI/Anthropic）不覆盖。
    if quirks is not None and not hasattr(client, "quirks"):
        client.quirks = quirks
    return client


__all__ = [
    "BaseLLM",
    "OpenAICompatibleLLM",
    "OpenAICompatibleVideoLLM",
    "VideoInputNotSupportedError",
    "AnthropicLLM",
    "OllamaLLM",
    "LLMQuirks",
    "LLMCapabilities",
    "resolve_quirks",
    "resolve_capabilities",
    "create_llm_client",
]
