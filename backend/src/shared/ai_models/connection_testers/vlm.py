"""VLM 连通性探针（vlm 独立线，与 llm 探针共用梯子核心）。

与 llm 探针分线的价值在工厂/协议集/维护线独立：vlm 探针走 create_vlm_client
（openai 直挂视频超集客户端），探针梯子（stream_only/force_thinking/reactive
回退）复用 llm 包的 probe_with_ladder。

探针载荷暂为文本形态——客户端尚无统一的单图消息面（视频帧模式为 DashScope
私有格式且有 4 帧下限，非通用）；通用视觉探针待图片消息面统一后在本线接入，
不回灌 llm 线。
"""
from __future__ import annotations

from typing import Any

from novamind.shared.ai_models.connection_testers.llm import probe_with_ladder
from novamind.shared.ai_models.llm.quirks import resolve_quirks
from novamind.shared.ai_models.vlm import create_vlm_client


async def probe_vlm_connection(
    *,
    protocol: str,
    api_key: str,
    base_url: str,
    model: str,
    extra_config: dict[str, Any] | None = None,
    client_factory: Any = None,
) -> None:
    """对 (protocol, base_url, model, api_key) 组合做一次轻量连通性试调（vlm 线）。

    Args:
        protocol: 服务商协议（openai/qwen_video/anthropic/ollama）。
        api_key: 已解密的 API Key。
        base_url: 服务商 Base URL。
        model: 模型名（原样进 provider 请求体——模型名拼写/归属错误在此暴露）。
        extra_config: 模型扩展配置（quirks 声明 stream_only/force_thinking 等）。
        client_factory: 客户端工厂；None 用 shared 默认 create_vlm_client。
            传调用方模块级引用以保持测试 monkeypatch 兼容（同 llm 探针约定）。

    Returns:
        None——可达且返回非空内容即通过。

    Raises:
        Exception: 不可达（已 translate_provider_error 翻译为中文人话）或
            返回空内容（thinking 吃满输出预算）。
    """
    factory = client_factory or create_vlm_client
    quirks = resolve_quirks(base_url, model, extra_config)
    client = factory(
        protocol=protocol,
        api_key=api_key,
        base_url=base_url or "",
        model_name=model,
        quirks=quirks,
    )
    content = await probe_with_ladder(client, quirks)
    # 空 content 视为失败（语义同 llm 探针）：报成功会让用户带着坏配置上线
    if not (content or "").strip():
        raise ValueError(
            "模型返回了空内容——可能启用了 thinking 且思考耗尽了输出预算，"
            "请在扩展配置中调整或更换非思考模型"
        )
