"""
OpenAI 兼容 LLM 客户端

基于 OpenAI SDK，覆盖所有兼容 OpenAI API 的服务商：
OpenAI、智谱 AI、阿里云 DashScope、硅基流动、本地 vLLM/Ollama 等
"""

import re
import time
from collections.abc import AsyncGenerator
from typing import Any

import httpx
from novamind.shared.ai_models.base_model import (
    BaseLLM,
    InstanceRetryStop,
    LLMCapabilities,
    LLMResponse,
    LLMResponseWithTools,
    StreamChunk,
    ToolCall,
    ToolStreamEvent,
    build_openai_http_client,
)
from novamind.shared.ai_models.embedding.openai_compatible import OPENAI_RETRY_EXCEPTIONS
from novamind.shared.ai_models.errors import translate_provider_error
from novamind.shared.ai_models.llm.quirks import (
    LLMQuirks,
    is_stream_only_error,
    normalize_thinking,
    resolve_quirks,
)
from novamind.shared.logging import get_logger
from openai import AsyncOpenAI
from tenacity import (
    retry,
    retry_if_exception_type,
    wait_exponential,
)

logger = get_logger(__name__)

# 服务商强制 enable_thinking 的错误特征（如 DashScope qwen3.8 系列强制 True，
# 客户端默认 False 会被 400 拒绝）。命中后按服务商要求的值自适应重试一次。
_THINKING_RESTRICTED_PATTERN = "enable_thinking"
_THINKING_RESTRICTED_HINT = "restricted to "

# R8 剥参降级白名单：新透传参数遭 4xx 拒绝（错误文本含参数名）时剥参重试一轮。
# 仅覆盖第三方兼容层支持参差的参数；enable_thinking 由上方 restricted-thinking
# 自适应重试负责，不在此列。
_DROPPABLE_REQUEST_PARAMS = ("stop", "seed", "reasoning_effort")

# thinking 模式的默认思考预算系数已迁至 quirks.LLMQuirks.thinking_budget_ratio
#（依据 2026-10-05 实测 qwen3.8-2.4t-a95b：reasoning 无界时会吃满输出预算导致
# content 为空；0.5 让正文永远有输出空间，DashScope 对 qwen3 系列实测生效）。
# 本文件保留 reactive 自适应重试，作为声明层漏配时的运行时兜底。


def _restricted_thinking_value(exc: BaseException) -> bool | None:
    """从 400 错误信息解析服务商强制要求的 enable_thinking 值。

    Args:
        exc: 服务商返回的异常。

    Returns:
        强制要求的布尔值；非该类约束错误时返回 None（不干预）。
    """
    text = str(exc)
    if _THINKING_RESTRICTED_PATTERN not in text:
        return None
    idx = text.find(_THINKING_RESTRICTED_HINT)
    if idx < 0:
        return None
    tail = text[idx + len(_THINKING_RESTRICTED_HINT):].lstrip()
    if tail.startswith("True"):
        return True
    if tail.startswith("False"):
        return False
    return None


class OpenAICompatibleLLM(BaseLLM):
    """
    OpenAI 兼容 LLM 客户端

    通过配置不同的 api_key / base_url / model_name 适配各种 OpenAI 兼容服务商。
    支持文本生成和流式生成。
    """

    # 类级兜底：测试常用 __new__ 绕过 __init__ 构造桩实例，实例属性缺失时
    # 落到全默认怪癖（零行为差异）。
    quirks: LLMQuirks = LLMQuirks()

    # OpenAI 兼容协议：全实现类（工具调用 + thinking 经 extra_body 透传，
    # 不支持的服务商由 reactive 重试兜底）。
    capabilities = LLMCapabilities(tools=True, thinking=True)

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model_name: str,
        timeout: int = 120,
        max_retries: int = 3,
        max_concurrent: int = 10,
        default_system_prompt: str = "You are a helpful assistant.",
        prompt_cache_key: str | None = None,
        quirks: LLMQuirks | None = None,
        snapshot_extra_body: dict | None = None,
        organization: str | None = None,
        project: str | None = None,
        websocket_base_url: str | None = None,
        default_headers: dict | None = None,
        default_query: dict | None = None,
        **kwargs,
    ):
        """
        初始化 OpenAI 兼容 LLM 客户端

        Args:
            api_key: API 密钥
            base_url: API 基础 URL
            model_name: 模型名称
            timeout: API 调用超时（秒）
            max_retries: 最大重试次数
            max_concurrent: 最大并发调用数
            default_system_prompt: 默认系统提示词
            prompt_cache_key: OpenAI prompt caching 路由键，可空。非空时注入请求
                extra_body.prompt_cache_key，引导服务端把同键请求路由到同缓存分片，
                提高 prompt cache 命中率（官方口径：相同前缀 + 相同 cache key 才稳定
                命中；对不支持该字段的自建/第三方网关，多传字段通常被忽略，无害）。
                构造链从用户模型配置 extra_config 读取：布尔 true → 按模型名生成
                稳定键，字符串 → 字面量键（见 model_config_service）。
            quirks: provider/model 怪癖声明；None 时按 base_url+model 自动解析
                （resolve_quirks，未知模型落全默认，永不失败）。
        """
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            timeout=timeout,
            max_retries=max_retries,
            max_concurrent=max_concurrent,
        )
        self.default_system_prompt = default_system_prompt
        self._prompt_cache_key = prompt_cache_key
        # 快照透传（2026-12-23）：extra_config.extra_body 整包并入请求
        # extra_body，用户可声明供应商原生参数（top_k/frequency_penalty/…）；
        # 调用级管理键（prompt_cache_key/thinking_budget）优先不被覆盖
        self.snapshot_extra_body = (
            snapshot_extra_body if isinstance(snapshot_extra_body, dict) else None
        )
        self.quirks = quirks if quirks is not None else resolve_quirks(base_url, model_name)
        # OpenAI SDK 客户端构造参数快照透传（2026-12-23）：组织/项目/默认头/默认查询/
        # Realtime WS 地址——仅非空声明才透传（SDK 对空串与缺省语义不同，空值不改变行为）
        self.organization = organization or None
        self.project = project or None
        self.websocket_base_url = websocket_base_url or None
        self.default_headers = default_headers if isinstance(default_headers, dict) else None
        self.default_query = default_query if isinstance(default_query, dict) else None

        # OpenAI 客户端：禁用 SDK 内置重试，由 tenacity 统一管理重试。
        # 连接槽必须用兜底后的实例字段而非原始参数：max_concurrent=0 时
        # Semaphore 已兜到 1，若此处仍按 0 构造 Limits(max_connections=0)，
        # 请求永远等不到连接槽、挂起依旧（复核修正）。
        max_connections = self._max_concurrent * 2
        assert max_connections >= 2  # _sanitize_max_concurrent 保证 >= 1，结构上恒真
        http_client = build_openai_http_client(
            timeout=timeout,
            max_connections=max_connections,
        )
        client_kwargs: dict = {
            "api_key": self.api_key,
            "base_url": self.base_url,
            "http_client": http_client,
            "timeout": httpx.Timeout(timeout, connect=10.0),
            "max_retries": 0,
        }
        if self.organization:
            client_kwargs["organization"] = self.organization
        if self.project:
            client_kwargs["project"] = self.project
        if self.websocket_base_url:
            client_kwargs["websocket_base_url"] = self.websocket_base_url
        if self.default_headers:
            client_kwargs["default_headers"] = self.default_headers
        if self.default_query:
            client_kwargs["default_query"] = self.default_query
        self.client = AsyncOpenAI(**client_kwargs)

    def _build_messages(self, prompt: str | list) -> list:
        """构建消息列表"""
        if isinstance(prompt, list):
            return prompt
        return [
            {"role": "system", "content": self.default_system_prompt},
            {"role": "user", "content": prompt},
        ]

    def _apply_prompt_cache_key(self, extra_body: dict) -> None:
        """向请求 extra_body 注入 prompt_cache_key（配置了才注入）。

        Args:
            extra_body: 各请求方法已构造的 extra_body dict，原地追加。
        """
        if self._prompt_cache_key:
            extra_body["prompt_cache_key"] = self._prompt_cache_key

    def _max_tokens_kwarg(self, max_tokens: int) -> dict:
        """输出上限参数按 quirks 选名：官方端点 max_completion_tokens，其余 max_tokens。

        两参数名互斥：OpenAI 官方 reasoning 系拒绝 max_tokens（400 Unsupported
        parameter），多数第三方兼容层只认 max_tokens 并静默忽略新参数名（输出
        上限失效、按全量计费）。参数名错误的一方要么报错要么静默失效，不能双发。
        """
        if self.quirks.use_max_completion_tokens:
            return {"max_completion_tokens": max_tokens}
        return {"max_tokens": max_tokens}

    def _apply_thinking_budget(self, extra_body: dict, max_tokens: int) -> None:
        """thinking 模式下注入 thinking_budget（已显式配置则不覆盖）。

        仅在 enable_thinking=True 时生效：reasoning 深度随 prompt 信息密度
        暴涨，无界思考会吃满输出预算使 content 为空。预算按 max_tokens 的
        一半封顶思考长度，正文永远有输出空间。不支持该字段的服务商通常
        忽略多余字段，无害。

        Args:
            extra_body: 请求 extra_body dict，原地追加。
            max_tokens: 本次请求的输出 token 上限。
        """
        if not extra_body.get("enable_thinking"):
            return
        if "thinking_budget" in extra_body:
            return
        ratio = self.quirks.thinking_budget_ratio
        extra_body["thinking_budget"] = max(int(max_tokens * ratio), 16)

    def _prepare_extra_body(self, extra_body: dict, max_tokens: int) -> None:
        """请求发送前的 extra_body 统一整形收口：prompt_cache_key + thinking_budget。

        所有请求方法（text/stream/structured/tools 系列）必须经此处收口，
        禁止各自散调 _apply_prompt_cache_key/_apply_thinking_budget——
        历史上 with_tools 系与 stream_structured 漏调 budget 导致同模型
        不同调用路径行为不一致。

        Args:
            extra_body: 请求 extra_body dict，原地追加。
            max_tokens: 本次请求的输出 token 上限。
        """
        self._apply_prompt_cache_key(extra_body)
        self._apply_thinking_budget(extra_body, max_tokens)
        # 快照透传：extra_body 键 setdefault 并入，管理键（prompt_cache_key/
        # thinking_budget）已先行写入、不被快照覆盖；getattr 兜底与旧测试桩
        # （__new__ 式构造无此属性）兼容
        snapshot = getattr(self, "snapshot_extra_body", None)
        if isinstance(snapshot, dict):
            for key, value in snapshot.items():
                extra_body.setdefault(key, value)

    def _resolve_thinking(
        self, thinking: bool | str | None, enable_thinking: bool
    ) -> tuple[bool | None, str | None]:
        """统一思考参数 → (enable_thinking 布尔或 None, reasoning_effort 或 None)。

        映射规则（规则 R2）：
        - 官方端点（use_max_completion_tokens=True，即 api.openai.com 规则命中）：
          enable_thinking 是未知参数（400 地雷），一律不发送；布尔降级为省略
          （模型默认档，官方 reasoning 系思考关不掉），档位直传 reasoning_effort。
        - 第三方兼容层：布尔恒发 enable_thinking（DashScope 强制思考语义依赖
          显式值，默认 False 是既有行为）；档位经 normalize_thinking 降级为
          布尔（low→False，medium/high→True）。

        Returns:
            (enable_thinking 或 None, reasoning_effort 或 None)；None 表示该线
            不发送该字段。
        """
        value: bool | str = thinking if thinking is not None else bool(enable_thinking)
        official = self.quirks.use_max_completion_tokens
        if isinstance(value, str):
            lowered = value.strip().lower()
            if official:
                if lowered in ("low", "medium", "high"):
                    return None, lowered
                logger.debug(
                    "thinking 档位不受支持，降级为模型默认档",
                    model=self.model, value=value,
                )
                return None, None
            normalized = normalize_thinking(lowered)
            if normalized is None:
                logger.debug(
                    "thinking 档位不受支持，降级为关闭",
                    model=self.model, value=value,
                )
                return False, None
            return normalized, None
        if official:
            return None, None
        return bool(value), None

    async def _chat_create_with_param_fallback(self, kwargs: dict[str, Any]) -> Any:
        """chat.completions.create + 新透传参数剥参降级（规则 R8）。

        第三方兼容层对 stop/seed/reasoning_effort 支持参差：4xx 错误文本含
        参数名时剥掉该参数重试一轮（每参数至多一次），仍失败原样抛出——
        退化行为是「能力缺失」而非「请求失败」。
        """
        dropped: set[str] = set()
        while True:
            try:
                return await self.client.chat.completions.create(**kwargs)
            except Exception as e:
                status = getattr(e, "status_code", None)
                if not isinstance(status, int) or not (400 <= status < 500):
                    raise
                lowered = str(e).lower()
                target = next(
                    (
                        p
                        for p in _DROPPABLE_REQUEST_PARAMS
                        if p not in dropped
                        and re.search(rf"\b{p}\b", lowered)
                        and p in kwargs
                    ),
                    None,
                )
                if target is None:
                    raise
                dropped.add(target)
                kwargs.pop(target)
                logger.warning(
                    "服务商拒绝参数，剥参降级重试",
                    model=self.model,
                    param=target,
                    status=status,
                )

    async def generate_text(
        self,
        prompt: str | list,
        max_tokens: int = 16384,
        temperature: float = 0.7,
        top_p: float = 0.8,
        response_format: dict | None = None,
        enable_thinking: bool = False,
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> str:
        """
        生成文本（带重试和并发控制）

        stream-only 模型（quirks.stream_only，如 DashScope glm-4.5）在方法内部
        改走流式聚合（LiteLLM should_fake_stream 先例）：返回契约不变，调用方无感。
        thinking/stop/seed/enable_thinking: 语义同基类接口（规则 R2/R3）。
        """
        if self.quirks.stream_only:
            chunks: list[str] = []
            async for chunk in self.generate_text_stream(
                prompt=prompt,
                max_tokens=max_tokens,
                temperature=temperature,
                top_p=top_p,
                enable_thinking=enable_thinking,
                thinking=thinking,
                stop=stop,
                seed=seed,
            ):
                chunks.append(chunk)
            return "".join(chunks)

        return await self._generate_text_non_stream(
            prompt=prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            top_p=top_p,
            response_format=response_format,
            enable_thinking=enable_thinking,
            thinking=thinking,
            stop=stop,
            seed=seed,
        )

    @retry(
        stop=InstanceRetryStop(),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(
            (httpx.ConnectError, httpx.TimeoutException, ConnectionError, TimeoutError)
            + OPENAI_RETRY_EXCEPTIONS,
        ),
        reraise=True,
    )
    async def _generate_text_non_stream(
        self,
        prompt: str | list,
        max_tokens: int,
        temperature: float,
        top_p: float,
        response_format: dict | None,
        enable_thinking: bool,
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> str:
        """非流式文本生成主体（tenacity 重试挂在此层，fake-stream 路径不经过）。"""
        async with self._get_semaphore():
            messages = self._build_messages(prompt)
            prompt_len = len(str(prompt)[:500])

            kwargs = {
                "model": self.model,
                "messages": messages,
                **self._max_tokens_kwarg(max_tokens),
                "temperature": temperature,
                "top_p": top_p,
            }
            if response_format:
                kwargs["response_format"] = response_format
            if stop:
                kwargs["stop"] = stop
            if seed is not None:
                kwargs["seed"] = seed
            thinking_bool, reasoning_effort = self._resolve_thinking(thinking, enable_thinking)
            extra_body: dict[str, Any] = {}
            if thinking_bool is not None:
                extra_body["enable_thinking"] = thinking_bool
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort
            kwargs["extra_body"] = extra_body
            self._prepare_extra_body(kwargs["extra_body"], max_tokens)

            logger.info(
                "LLM 请求开始",
                model=self.model,
                prompt_length=prompt_len,
                max_tokens=max_tokens,
                timeout=self.timeout,
            )
            start_time = time.monotonic()

            try:
                response = await self._chat_create_with_param_fallback(kwargs)
            except Exception as e:
                # 双重兜底（quirks 声明漏了新 stream-only 模型时免于永久失败）：
                # ① 服务商强制 enable_thinking 取值：按错误提示的值自适应重试一次
                # ② stream-only 类 400：改走流式聚合重试一次
                # 其余异常翻译为统一异常族后抛出。
                forced = _restricted_thinking_value(e)
                if forced is not None and forced is not thinking_bool:
                    logger.warning(
                        "服务商强制 enable_thinking 取值，自适应重试",
                        model=self.model, forced_value=forced,
                    )
                    kwargs["extra_body"]["enable_thinking"] = forced
                    self._apply_thinking_budget(kwargs["extra_body"], max_tokens)
                    try:
                        response = await self.client.chat.completions.create(**kwargs)
                    except Exception as e2:
                        # 重试支路与 else 主路径同收口：不翻译会让业务侧拿到英文
                        # SDK 原文，且文档 worker 的额度归类被旁路（首败终判）
                        logger.warning(
                            "强制 thinking 自适应重试失败",
                            model=self.model,
                            error_type=type(e2).__name__,
                            error=str(e2)[:200],
                        )
                        raise translate_provider_error(e2, model=self.model) from e2
                elif is_stream_only_error(str(e)):
                    logger.warning(
                        "模型仅支持流式调用（未声明 stream_only），流式聚合重试",
                        model=self.model,
                    )
                    chunks: list[str] = []
                    async for chunk in self.generate_text_stream(
                        prompt=prompt,
                        max_tokens=max_tokens,
                        temperature=temperature,
                        top_p=top_p,
                        enable_thinking=enable_thinking,
                        thinking=thinking,
                        stop=stop,
                        seed=seed,
                    ):
                        chunks.append(chunk)
                    return "".join(chunks)
                else:
                    elapsed = time.monotonic() - start_time
                    logger.warning(
                        "LLM 请求失败",
                        model=self.model,
                        error_type=type(e).__name__,
                        error=str(e)[:200],
                        elapsed_s=round(elapsed, 1),
                        timeout=self.timeout,
                    )
                    raise translate_provider_error(e, model=self.model) from e

            elapsed = time.monotonic() - start_time

            # 记录 Token 用量
            if response.usage:
                logger.info(
                    "LLM 调用统计",
                    model=self.model,
                    prompt_tokens=response.usage.prompt_tokens,
                    completion_tokens=response.usage.completion_tokens,
                    total_tokens=response.usage.total_tokens,
                    elapsed_s=round(elapsed, 1),
                )
            else:
                logger.info(
                    "LLM 请求完成（无 usage）",
                    model=self.model,
                    elapsed_s=round(elapsed, 1),
                )

            content = response.choices[0].message.content
            if not content:
                # 非流式调用 content 为空但预算被吃满：thinking 模型（qwen3 系列
                # 强制 enable_thinking=True）的思考 token 计入 max_completion_tokens，
                # 思考耗尽预算后正文为空。打 warning 带上用量证据，调用方据此缩短
                # 预算重试或换非思考模型；不改变返回值语义（返回空串由调用方兜底）。
                usage = response.usage
                logger.warning(
                    "LLM 响应 content 为空（疑似 thinking 耗尽 max_completion_tokens）",
                    model=self.model,
                    max_tokens=max_tokens,
                    completion_tokens=getattr(usage, "completion_tokens", None),
                    enable_thinking=kwargs.get("extra_body", {}).get("enable_thinking"),
                )
            return content if content is not None else ""

    async def generate_text_stream(
        self,
        prompt: str | list,
        max_tokens: int = 2048,
        temperature: float = 0.7,
        top_p: float | None = 0.8,
        enable_thinking: bool = False,
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> AsyncGenerator[str, None]:
        """
        流式生成文本（带并发控制，不使用自动重试）

        SSE 场景下不允许自动重试，否则会产生重复数据。
        """
        async with self._get_semaphore():
            messages = self._build_messages(prompt)
            prompt_len = len(str(prompt)[:500])

            logger.info(
                "LLM 流式请求开始",
                model=self.model,
                prompt_length=prompt_len,
                max_tokens=max_tokens,
            )
            start_time = time.monotonic()
            content_yielded = False

            try:
                create_kwargs = {
                    "model": self.model,
                    "messages": messages,
                    **self._max_tokens_kwarg(max_tokens),
                    "temperature": temperature,
                    "top_p": top_p,
                    "stream": True,
                }
                if stop:
                    create_kwargs["stop"] = stop
                if seed is not None:
                    create_kwargs["seed"] = seed
                thinking_bool, reasoning_effort = self._resolve_thinking(thinking, enable_thinking)
                create_kwargs["extra_body"] = {}
                if thinking_bool is not None:
                    create_kwargs["extra_body"]["enable_thinking"] = thinking_bool
                if reasoning_effort:
                    create_kwargs["reasoning_effort"] = reasoning_effort
                self._prepare_extra_body(create_kwargs["extra_body"], max_tokens)
                stream = await self._chat_create_with_param_fallback(create_kwargs)
            except Exception as e:
                elapsed = time.monotonic() - start_time
                logger.warning(
                    "LLM 流式请求失败",
                    model=self.model,
                    error_type=type(e).__name__,
                    error=str(e)[:200],
                    elapsed_s=round(elapsed, 1),
                )
                raise translate_provider_error(e, model=self.model) from e

            async with stream:
                async for chunk in stream:
                    if chunk.choices and chunk.choices[0].delta.content:
                        content_yielded = True
                        yield chunk.choices[0].delta.content

            elapsed = time.monotonic() - start_time
            if not content_yielded:
                logger.warning(
                    "LLM 流式响应无内容（可能模型开启了 thinking 模式）",
                    model=self.model,
                    elapsed_s=round(elapsed, 1),
                )

    # ==================== Thinking 模式适配层覆写 ====================

    async def generate_text_structured(
        self,
        prompt: str | list,
        max_tokens: int = 2048,
        temperature: float = 0.7,
        top_p: float = 0.8,
        response_format: dict | None = None,
        enable_thinking: bool = False,
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> LLMResponse:
        """非流式结构化生成——提取 reasoning_content。

        Args:
            prompt: 提示词文本或消息列表。
            max_tokens: 最大生成 token 数。
            temperature: 采样温度。
            top_p: 核采样概率上限。
            response_format: 响应格式约束（如 JSON mode 声明）；None 表示不约束。
            enable_thinking: 旧布尔参数（thinking 的别名，见基类接口 R2）。
            thinking/stop/seed: 语义同基类接口。

        Returns:
            LLMResponse，content 为正文，reasoning 为思维链文本（模型未返回时为 None）。
        """
        async with self._get_semaphore():
            messages = self._build_messages(prompt)

            kwargs = {
                "model": self.model,
                "messages": messages,
                **self._max_tokens_kwarg(max_tokens),
                "temperature": temperature,
                "top_p": top_p,
            }
            if response_format:
                kwargs["response_format"] = response_format
            if stop:
                kwargs["stop"] = stop
            if seed is not None:
                kwargs["seed"] = seed
            thinking_bool, reasoning_effort = self._resolve_thinking(thinking, enable_thinking)
            kwargs["extra_body"] = {}
            if thinking_bool is not None:
                kwargs["extra_body"]["enable_thinking"] = thinking_bool
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort
            self._prepare_extra_body(kwargs["extra_body"], max_tokens)

            start_time = time.monotonic()
            try:
                response = await self._chat_create_with_param_fallback(kwargs)
            except Exception as e:
                elapsed = time.monotonic() - start_time
                logger.warning("LLM 请求失败", model=self.model, error=str(e)[:200], elapsed_s=round(elapsed, 1))
                raise translate_provider_error(e, model=self.model) from e

            msg = response.choices[0].message
            reasoning = getattr(msg, 'reasoning_content', None) or None
            content = msg.content if msg.content is not None else ""

            if response.usage:
                logger.info(
                    "LLM 调用统计",
                    model=self.model,
                    prompt_tokens=response.usage.prompt_tokens,
                    completion_tokens=response.usage.completion_tokens,
                    total_tokens=response.usage.total_tokens,
                    has_reasoning=reasoning is not None,
                )

            # usage/finish_reason 如实透传（消费方：网关计费口径、截断语义）；
            # 上游未返回 usage 时保持 None（缺失=未提供，不猜 0）
            usage = None
            if response.usage:
                usage = {
                    "input_tokens": response.usage.prompt_tokens or 0,
                    "output_tokens": response.usage.completion_tokens or 0,
                    "total_tokens": response.usage.total_tokens or 0,
                }
            return LLMResponse(
                content=content,
                reasoning=reasoning,
                usage=usage,
                finish_reason=response.choices[0].finish_reason,
            )

    async def generate_text_stream_structured(
        self,
        prompt: str | list,
        max_tokens: int = 2048,
        temperature: float = 0.7,
        top_p: float = 0.8,
        enable_thinking: bool = False,
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> AsyncGenerator[StreamChunk, None]:
        """流式结构化生成——分离 reasoning_content 和 content。

        Args:
            prompt: 提示词文本或消息列表。
            max_tokens: 最大生成 token 数。
            temperature: 采样温度。
            top_p: 核采样概率上限。
            enable_thinking: 旧布尔参数（thinking 的别名，见基类接口 R2）。
            thinking/stop/seed: 语义同基类接口。

        Returns:
            异步生成器，逐块产出 StreamChunk（type 为 reasoning 或 content）。
        """
        async with self._get_semaphore():
            messages = self._build_messages(prompt)

            logger.info(
                "LLM 流式请求开始（structured）",
                model=self.model,
                max_tokens=max_tokens,
                enable_thinking=enable_thinking,
            )

            create_kwargs = {
                "model": self.model,
                "messages": messages,
                **self._max_tokens_kwarg(max_tokens),
                "temperature": temperature,
                "top_p": top_p,
                "stream": True,
            }
            if stop:
                create_kwargs["stop"] = stop
            if seed is not None:
                create_kwargs["seed"] = seed
            thinking_bool, reasoning_effort = self._resolve_thinking(thinking, enable_thinking)
            create_kwargs["extra_body"] = {}
            if thinking_bool is not None:
                create_kwargs["extra_body"]["enable_thinking"] = thinking_bool
            if reasoning_effort:
                create_kwargs["reasoning_effort"] = reasoning_effort
            self._prepare_extra_body(create_kwargs["extra_body"], max_tokens)

            try:
                stream = await self._chat_create_with_param_fallback(create_kwargs)
            except Exception as e:
                logger.warning("LLM 流式请求失败", model=self.model, error=str(e)[:200])
                raise translate_provider_error(e, model=self.model) from e

            has_reasoning = False
            has_content = False
            async with stream:
                async for chunk in stream:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    rc = getattr(delta, 'reasoning_content', None)
                    if rc:
                        has_reasoning = True
                        yield StreamChunk(type="reasoning", text=rc)
                    if delta.content:
                        has_content = True
                        yield StreamChunk(type="content", text=delta.content)

            if not has_content and not has_reasoning:
                logger.warning("LLM 流式响应无内容", model=self.model)

    async def close(self) -> None:
        """关闭 OpenAI 客户端连接"""
        await self.client.close()

    @retry(
        stop=InstanceRetryStop(),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(
            (httpx.ConnectError, httpx.TimeoutException, ConnectionError, TimeoutError)
            + OPENAI_RETRY_EXCEPTIONS,
        ),
        reraise=True,
    )
    async def generate_with_tools(
        self,
        prompt: str | list,
        tools: list[dict] | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        top_p: float = 0.8,
        tool_choice: str = "auto",
        enable_thinking: bool = False,
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> LLMResponseWithTools:
        """支持工具调用的非流式文本生成（带重试）。

        Args:
            prompt: 提示词文本或消息列表。
            tools: OpenAI tools 格式的工具定义列表；None 或空表示不启用工具。
            max_tokens: 最大生成 token 数。
            temperature: 采样温度。
            top_p: 核采样概率上限。
            tool_choice: 工具选择策略（auto/none/指定函数名），默认 auto。
            enable_thinking: 旧布尔参数（thinking 的别名，见基类接口 R2）。
            thinking/stop/seed: 语义同基类接口。

        Returns:
            LLMResponseWithTools，含正文、解析后的 tool_calls、finish_reason 与 usage。
        """
        async with self._get_semaphore():
            messages = self._build_messages(prompt)

            kwargs = {
                "model": self.model,
                "messages": messages,
                **self._max_tokens_kwarg(max_tokens),
                "temperature": temperature,
                "top_p": top_p,
            }
            if tools:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = tool_choice
            if stop:
                kwargs["stop"] = stop
            if seed is not None:
                kwargs["seed"] = seed
            thinking_bool, reasoning_effort = self._resolve_thinking(thinking, enable_thinking)
            kwargs["extra_body"] = {}
            if thinking_bool is not None:
                kwargs["extra_body"]["enable_thinking"] = thinking_bool
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort
            self._prepare_extra_body(kwargs["extra_body"], max_tokens)

            try:
                response = await self._chat_create_with_param_fallback(kwargs)
            except Exception as e:
                logger.warning(
                    "LLM 工具调用请求失败",
                    model=self.model,
                    error=str(e)[:200],
                )
                raise translate_provider_error(e, model=self.model) from e

            choice = response.choices[0]

            # 解析工具调用
            tool_calls = None
            if choice.message.tool_calls:
                tool_calls = [
                    ToolCall(
                        id=tc.id,
                        name=tc.function.name,
                        arguments=tc.function.arguments,
                    )
                    for tc in choice.message.tool_calls
                ]

            # 记录 Token 用量
            usage = None
            if response.usage:
                usage = {
                    "prompt_tokens": response.usage.prompt_tokens,
                    "completion_tokens": response.usage.completion_tokens,
                    "total_tokens": response.usage.total_tokens,
                }
                logger.info(
                    "LLM 工具调用统计",
                    model=self.model,
                    has_tool_calls=tool_calls is not None,
                    finish_reason=choice.finish_reason,
                    prompt_tokens=usage["prompt_tokens"],
                    completion_tokens=usage["completion_tokens"],
                    total_tokens=usage["total_tokens"],
                )

            return LLMResponseWithTools(
                content=choice.message.content,
                tool_calls=tool_calls,
                finish_reason=choice.finish_reason or "stop",
                usage=usage,
                reasoning=getattr(choice.message, 'reasoning_content', None),
            )

    async def generate_with_tools_stream(
        self,
        prompt: str | list,
        tools: list[dict] | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        top_p: float = 0.8,
        tool_choice: str = "auto",
        enable_thinking: bool = False,
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> AsyncGenerator[ToolStreamEvent, None]:
        """支持工具调用的原生流式生成（OpenAI SDK stream=True + tools）。

        逐 chunk 解析 content 增量与 tool_calls 增量，自动收集完整工具调用参数，
        以 ToolStreamEvent 形式 yield。上层（AgentLLM）翻译为自有 StreamChunk。
        thinking/stop/seed/enable_thinking: 语义同基类接口（规则 R2/R3）。
        """
        async with self._get_semaphore():
            messages = self._build_messages(prompt)
            kwargs: dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                **self._max_tokens_kwarg(max_tokens),
                "temperature": temperature,
                "top_p": top_p,
                "stream": True,
                "stream_options": {"include_usage": True},
            }
            if tools:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = tool_choice
            if stop:
                kwargs["stop"] = stop
            if seed is not None:
                kwargs["seed"] = seed
            thinking_bool, reasoning_effort = self._resolve_thinking(thinking, enable_thinking)
            kwargs["extra_body"] = {}
            if thinking_bool is not None:
                kwargs["extra_body"]["enable_thinking"] = thinking_bool
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort
            self._prepare_extra_body(kwargs["extra_body"], max_tokens)

            try:
                stream = await self._chat_create_with_param_fallback(kwargs)
            except Exception as e:
                logger.warning(
                    "LLM 工具流式请求失败",
                    model=self.model,
                    error=str(e)[:200],
                )
                raise translate_provider_error(e, model=self.model) from e

            # 收集器：index -> {id, name, arguments}
            active_tool_calls: dict[int, dict] = {}

            async for chunk in stream:
                # usage-only chunk（最后一个 chunk 可能只有 usage）
                if not chunk.choices:
                    if hasattr(chunk, "usage") and chunk.usage:
                        yield ToolStreamEvent(
                            type="done",
                            usage={
                                "prompt_tokens": chunk.usage.prompt_tokens or 0,
                                "completion_tokens": chunk.usage.completion_tokens or 0,
                                "total_tokens": chunk.usage.total_tokens or 0,
                            },
                        )
                    continue

                choice = chunk.choices[0]
                delta = choice.delta

                # 文本内容增量
                if delta.content:
                    yield ToolStreamEvent(type="content", content=delta.content)

                # 工具调用增量
                if delta.tool_calls:
                    for tc_delta in delta.tool_calls:
                        idx = tc_delta.index

                        # 新工具调用开始
                        if idx not in active_tool_calls:
                            call_id = tc_delta.id or f"call_{idx}"
                            active_tool_calls[idx] = {
                                "id": call_id,
                                "name": "",
                                "arguments": "",
                            }

                        tc = active_tool_calls[idx]

                        if tc_delta.id:
                            tc["id"] = tc_delta.id

                        if tc_delta.function:
                            if tc_delta.function.name:
                                tc["name"] = tc_delta.function.name
                                yield ToolStreamEvent(
                                    type="tool_call_start",
                                    tool_call_id=tc["id"],
                                    tool_name=tc["name"],
                                )
                            if tc_delta.function.arguments:
                                tc["arguments"] += tc_delta.function.arguments
                                yield ToolStreamEvent(
                                    type="tool_call_args",
                                    tool_call_id=tc["id"],
                                    tool_arguments_delta=tc_delta.function.arguments,
                                )

                # finish_reason 标记结束
                if choice.finish_reason:
                    for i in sorted(active_tool_calls.keys()):
                        tc = active_tool_calls[i]
                        yield ToolStreamEvent(
                            type="tool_call_end",
                            tool_call_id=tc["id"],
                            tool_name=tc["name"],
                            tool_arguments_delta=tc["arguments"],
                        )

                    yield ToolStreamEvent(
                        type="done",
                        finish_reason=choice.finish_reason,
                    )
