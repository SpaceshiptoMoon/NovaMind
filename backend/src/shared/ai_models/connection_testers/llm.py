"""LLM 连通性探针（quirks 声明驱动梯子 + reactive 回退），shared 层公共设施。

原实现是 user ModelConfigService._test_llm（与 ModelTestRequest schema 耦合）；
2026-11-12 下沉为原始参数入口，供两个消费方共用：
- 用户「模型管理页测试连接」（mcs._test_llm 转薄调用，client_factory 传模块级
  引用以保持既有测试的 monkeypatch 兼容）；
- KB 配置保存预检（knowledge_space，按 creator_id 凭证在保存时提前暴露
  「模型名在所选 Base URL 下不存在」类配置错误）。

探针梯子：声明 stream_only → 直接流式探针（免付必败的第一次 400）；
声明 force_thinking → 直带 enable_thinking=True；未声明 → 非流式探针，
失败后按错误特征 reactive 回退（thinking 强制 / stream-only）；两层回退
仍失败 → 最末档流式+thinking 组合探针（异常直接翻译抛出，防循环）。
"""
from __future__ import annotations

from typing import Any

from novamind.shared.ai_models.base_model import BaseLLM
from novamind.shared.ai_models.errors import translate_provider_error
from novamind.shared.ai_models.llm import create_llm_client
from novamind.shared.ai_models.llm.quirks import LLMQuirks, is_stream_only_error, resolve_quirks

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
        organization=(extra_config or {}).get("organization"),
        project=(extra_config or {}).get("project"),
        websocket_base_url=(extra_config or {}).get("websocket_base_url"),
        default_headers=(extra_config or {}).get("default_headers"),
        default_query=(extra_config or {}).get("default_query"),
    )
    content = await probe_with_ladder(client, quirks)
    # 空 content 视为失败：thinking 强制模型可能把 max_tokens 全部耗在思考上
    # （generate_text 只打 warning 返回空串），报成功会让用户带着坏配置上线
    if not (content or "").strip():
        raise ValueError(
            "模型返回了空内容——可能启用了 thinking 且思考耗尽了输出预算，"
            "请在扩展配置中调整或更换非思考模型"
        )


async def _probe_stream_with_thinking(client: BaseLLM) -> str:
    """组合探针：流式 + thinking 同时开启（二维联合约束的最末档）。

    服务商要求「流式且 thinking」时，单维回退各必败；本档两特征同时携带。
    异常由调用方直接翻译抛出，不再回退（防循环）。
    """
    chunks: list[str] = []
    async for chunk in client.generate_text_stream(
        prompt="Hello", max_tokens=_PROBE_THINKING_MAX_TOKENS, temperature=0.1,
        enable_thinking=True,
    ):
        chunks.append(chunk)
    return "".join(chunks)


async def probe_with_ladder(client: BaseLLM, quirks: LLMQuirks) -> str:
    """quirks 声明驱动探针梯子 + reactive 回退（llm/vlm 两线共用核心）。

    梯子：直探失败后按错误特征单维回退（thinking 强制 / stream-only）；
    回退仍失败进入最末档组合探针（流式+thinking），组合档异常直接翻译抛出。

    Args:
        client: 已构造的客户端（llm 或 vlm 线工厂产物）。
        quirks: 客户端构造时同源的怪癖声明。

    Returns:
        探针响应内容（可为空串，空串语义由调用方裁决）。

    Raises:
        Exception: 请求失败（已 translate_provider_error 翻译为中文人话）。
    """
    try:
        if quirks.stream_only:
            # 声明命中：直接流式探针，收到任意内容块即视为可达
            return await probe_llm_stream(client)
        if quirks.force_thinking:
            return await client.generate_text(
                prompt="Hello", max_tokens=_PROBE_THINKING_MAX_TOKENS, temperature=0.1,
                enable_thinking=True,
            )
        return await client.generate_text(
            prompt="Hello", max_tokens=_PROBE_MAX_TOKENS, temperature=0.1
        )
    except Exception as e:
        error_msg = str(e)
        try:
            if "enable_thinking" in error_msg.lower():
                try:
                    # thinking 回退（2048：512 + thinking 会造违约请求体）
                    return await client.generate_text(
                        prompt="Hello", max_tokens=_PROBE_THINKING_MAX_TOKENS,
                        temperature=0.1, enable_thinking=True,
                    )
                except Exception:
                    # 回退仍失败 → 最末档组合探针（补对方维度：流式）
                    return await _probe_stream_with_thinking(client)
            if is_stream_only_error(error_msg):
                try:
                    # reactive 兜底：声明漏了 stream-only 时的运行时回退
                    return await probe_llm_stream(client)
                except Exception:
                    # 回退仍失败 → 最末档组合探针（补对方维度：thinking）
                    return await _probe_stream_with_thinking(client)
        except Exception as fallback_err:
            # 组合档失败不再回退（防循环），统一翻译抛出
            raise translate_provider_error(fallback_err, model=client.model) from fallback_err
        # 统一错误翻译：403/404 等得到中文人话（未开通/模型不存在/额度耗尽）
        raise translate_provider_error(e, model=client.model) from e


__all__ = ["probe_llm_connection", "probe_llm_stream", "probe_with_ladder"]
