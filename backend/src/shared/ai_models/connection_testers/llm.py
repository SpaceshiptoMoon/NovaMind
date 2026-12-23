"""LLM 连通性探针（快照/注册表声明驱动分派），shared 层公共设施。

原实现是 user ModelConfigService._test_llm（与 ModelTestRequest schema 耦合）；
2026-11-12 下沉为原始参数入口，供两个消费方共用：
- 用户「模型管理页测试连接」（mcs._test_llm 转薄调用，client_factory 传模块级
  引用以保持既有测试的 monkeypatch 兼容）；
- KB 配置保存预检（knowledge_space，按 creator_id 凭证在保存时提前暴露
  「模型名在所选 Base URL 下不存在」类配置错误）。

探针梯子：声明 stream_only → 直接流式探针（免付必败的第一次 400）；
声明 force_thinking → 直带 enable_thinking=True；未声明 → 非流式探针，
失败后如实翻译抛出——未声明的服务商约束经模型快照 extra_config 声明适配
仍失败 → 最末档流式+thinking 组合探针（异常直接翻译抛出，防循环）。
"""
from __future__ import annotations

from typing import Any

from novamind.shared.ai_models.base_model import BaseLLM
from novamind.shared.ai_models.errors import translate_provider_error
from novamind.shared.ai_models.llm import create_llm_client
from novamind.shared.ai_models.llm.quirks import LLMQuirks, resolve_quirks

# 探针预算放宽到 512：思考 token 计入 completion 预算（对齐 LiteLLM
# health_check_max_tokens_reasoning 的同类问题），10 会被思考吃满导致
# 正文恒空、连通性被误判为失败。
_PROBE_MAX_TOKENS = 512
# 带 thinking 的探针预算：Anthropic 硬约束 budget_tokens ≥ 1024 且 < max_tokens，
# 512 + thinking 会造违约请求体（探针必败）；2048 下 budget=1024 合规且留正文空间。
_PROBE_THINKING_MAX_TOKENS = 2048


async def probe_llm_stream(client: BaseLLM) -> str:
    """用流式调用探测 LLM 连通性，返回收到的内容（可为空串）。

    Args:
        client: 已构造的 LLM 客户端。

    Returns:
        流式响应拼接的内容；模型可达但 thinking 耗尽预算时为空串。

    Raises:
        Exception: 流式请求本身失败（鉴权/网络/参数错误）时原样抛出。
    """
    chunks: list[str] = []
    async for chunk in client.generate_text_stream(
        prompt="Hello", max_tokens=_PROBE_MAX_TOKENS, temperature=0.1
    ):
        chunks.append(chunk)
    return "".join(chunks)


async def probe_llm_connection(
    *,
    protocol: str,
    api_key: str,
    base_url: str,
    model: str,
    extra_config: dict[str, Any] | None = None,
    client_factory: Any = None,
) -> None:
    """对 (protocol, base_url, model, api_key) 组合做一次轻量连通性试调。

    Args:
        protocol: 服务商协议（openai/anthropic/...）。
        api_key: 已解密的 API Key。
        base_url: 服务商 Base URL。
        model: 模型名（原样进 provider 请求体——模型名拼写/归属错误在此暴露）。
        extra_config: 模型扩展配置（quirks 声明 stream_only/force_thinking 等）。
        client_factory: 客户端工厂；None 用 shared 默认 create_llm_client。
            传调用方模块级引用以保持测试 monkeypatch 兼容。

    Returns:
        None——可达且返回非空内容即通过。

    Raises:
        Exception: 不可达（已 translate_provider_error 翻译为中文人话）或
            返回空内容（thinking 吃满输出预算）。
    """
    factory = client_factory or create_llm_client
    quirks = resolve_quirks(base_url, model, extra_config)
    client = factory(
        protocol=protocol,
        api_key=api_key,
        base_url=base_url or "",
        model_name=model,
        quirks=quirks,
        # 快照透传：探针按用户配置的真实调用形态验证（options/extra_body 整包）
        model_options=(extra_config or {}).get("options"),
        snapshot_extra_body=(extra_config or {}).get("extra_body"),
        client_options=(extra_config or {}).get("client"),
        gen_defaults={
            k: v
            for k, v in (extra_config or {}).items()
            if k in ("temperature", "max_tokens", "top_p", "stop", "seed")
        },
    )
    content = await probe_with_ladder(client, quirks)
    # 空 content 视为失败：thinking 强制模型可能把 max_tokens 全部耗在思考上
    # （generate_text 只打 warning 返回空串），报成功会让用户带着坏配置上线
    if not (content or "").strip():
        raise ValueError(
            "模型返回了空内容——可能启用了 thinking 且思考耗尽了输出预算，"
            "请在扩展配置中调整或更换非思考模型"
        )


async def probe_with_ladder(client: BaseLLM, quirks: LLMQuirks) -> str:
    """quirks 声明驱动探针分派（llm/vlm 两线共用核心）。

    按声明分派调用形态：stream_only → 流式探针；force_thinking → 带思考探针；
    默认 → 普通探针。失败如实翻译抛出（无 reactive 回退）。

    Args:
        client: 已构造的客户端（llm 或 vlm 线工厂产物）。
        quirks: 客户端构造时同源的怪癖声明。

    Returns:
        探针响应内容（可为空串，空串语义由调用方裁决）。

    Raises:
        Exception: 请求失败（已 translate_provider_error 翻译为中文人话）。
    """
    # 声明驱动分派：快照/注册表声明什么，探针就按什么形态调用；失败如实翻译
    # 抛出——未声明的服务商约束（强制 thinking/仅流式）会在模型快照
    # extra_config 声明 stream_only/force_thinking 后适配，不做报错文本解析式
    # reactive 回退（兼容性差，2026-12-23 移除）。
    try:
        if quirks.stream_only:
            # 直接流式探针，收到任意内容块即视为可达
            return await probe_llm_stream(client)
        if quirks.force_thinking:
            return await client.generate_text(
                prompt="Hello", max_tokens=_PROBE_THINKING_MAX_TOKENS, temperature=0.1,
                thinking=True,
            )
        return await client.generate_text(
            prompt="Hello", max_tokens=_PROBE_MAX_TOKENS, temperature=0.1
        )
    except Exception as e:
        # 统一错误翻译：403/404/400 等得到中文人话（未开通/模型不存在/参数约束）
        raise translate_provider_error(e, model=client.model) from e


__all__ = ["probe_llm_connection", "probe_llm_stream", "probe_with_ladder"]
