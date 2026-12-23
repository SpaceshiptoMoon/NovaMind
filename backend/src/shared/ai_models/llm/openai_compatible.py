"""
OpenAI 兼容 LLM 客户端

基于 OpenAI SDK，覆盖所有兼容 OpenAI API 的服务商：
OpenAI、智谱 AI、阿里云 DashScope、硅基流动、本地 vLLM/Ollama 等
"""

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
    # 不支持的服务商如实报错，经快照声明适配）。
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
        client_options: dict | None = None,
        gen_defaults: dict | None = None,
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
            gen_defaults=gen_defaults,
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
        # 快照透传（2026-12-23）：extra_config.client 整包透传 AsyncOpenAI 构造
        # （organization/project/default_headers/default_query/websocket_base_url
        #  等 SDK 支持的参数全集）。SDK 自身就是校验器：未知参数构造期抛
        # TypeError，fail fast 无需白名单。一等列与托管键不可被快照劫持。
        self.client_options = client_options if isinstance(client_options, dict) else None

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
        # 托管键：凭据/端点/限流走一等列与 tenacity 契约，快照不可劫持
        managed = {"api_key", "base_url", "timeout", "max_retries", "http_client"}
        snapshot_client = {
            k: v for k, v in (self.client_options or {}).items() if k not in managed
        }
        self.client = AsyncOpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            http_client=http_client,
            timeout=httpx.Timeout(timeout, connect=10.0),
            max_retries=0,
            **snapshot_client,
        )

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
        self, thinking: bool | str | None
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
        value: bool | str = thinking if thinking is not None else False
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

    async def generate_text(
        self,
        prompt: str | list,
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        response_format: dict | None = None,
        top_k: int | None = None,
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> str:
        """
        生成文本（带重试和并发控制）

        stream-only 模型（quirks.stream_only，如 DashScope glm-4.5）在方法内部
        改走流式聚合（LiteLLM should_fake_stream 先例）：返回契约不变，调用方无感。
        thinking/stop/seed/top_k: 语义同基类接口（规则 R2/R3）。
        """
        temperature = self._g("temperature", temperature)
        if temperature is None:
            temperature = 0.7
        top_p = self._g("top_p", top_p)
        if top_p is None:
            top_p = 0.8
        max_tokens = self._g("max_tokens", max_tokens)
        if max_tokens is None:
            max_tokens = 16384
        stop = self._g("stop", stop)
        seed = self._g("seed", seed)
        if self.quirks.stream_only:
            chunks: list[str] = []
            async for chunk in self.generate_text_stream(
                prompt=prompt,
                max_tokens=max_tokens,
                temperature=temperature,
                top_p=top_p,
                top_k=top_k,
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
            top_k=top_k,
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
        top_k: int | None = None,
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> str:
        """非流式文本生成主体（tenacity 重试挂在此层，fake-stream 路径不经过）。"""
        async with self._get_semaphore():
            messages = self._build_messages(prompt)
            temperature = self._g("temperature", temperature)
            if temperature is None:
                temperature = 0.7
            top_p = self._g("top_p", top_p)
            if top_p is None:
                top_p = 0.8
            max_tokens = self._g("max_tokens", max_tokens)
            if max_tokens is None:
                max_tokens = 2048
            stop = self._g("stop", stop)
            seed = self._g("seed", seed)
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
            # 声明驱动（快照/注册表）：force_thinking 模型运行时直带 enable_thinking=True
            #（如 DashScope qwen3 系强制思考）；调用级显式 thinking/enable_thinking 参数
            # 优先；未声明的服务商约束如实 400，用户在快照声明即可适配
            quirks = getattr(self, "quirks", None)
            declared_thinking = getattr(quirks, "thinking", None)
            if thinking is None and declared_thinking is not None:
                # 统一思考开关（跨协议同名）：显式声明优先于厂商推断
                thinking = declared_thinking
            elif thinking is None and getattr(quirks, "force_thinking", False):
                thinking = True
            thinking_bool, reasoning_effort = self._resolve_thinking(thinking)
            extra_body: dict[str, Any] = {}
            if thinking_bool is not None:
                extra_body["enable_thinking"] = thinking_bool
            # 统一采样候选数：参数显式 > 快照声明
            top_k = top_k if top_k is not None else getattr(quirks, "top_k", None)
            if top_k is not None:
                extra_body["top_k"] = top_k
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort
            kwargs["extra_body"] = extra_body
            self._prepare_extra_body(kwargs["extra_body"], max_tokens)
            # 统一采样候选数（跨协议同名）：参数显式 > 快照声明 > 服务端默认
            top_k = getattr(getattr(self, "quirks", None), "top_k", None)
            if top_k is None:
                top_k = getattr(quirks, "top_k", None)
            if top_k is not None:
                kwargs["extra_body"]["top_k"] = top_k

            logger.info(
                "LLM 请求开始",
                model=self.model,
                prompt_length=prompt_len,
                max_tokens=max_tokens,
                timeout=self.timeout,
            )
            start_time = time.monotonic()

            try:
                response = await self.client.chat.completions.create(**kwargs)
            except Exception as e:
                elapsed = time.monotonic() - start_time
                logger.warning(
                    "LLM 请求失败",
                    model=self.model,
                    error_type=type(e).__name__,
                    error=str(e)[:200],
                    elapsed_s=round(elapsed, 1),
                    timeout=self.timeout,
                )
                # 未声明的服务商约束（强制 enable_thinking/仅流式等）如实翻译 400，
                # 用户在快照 extra_config 声明即可适配；不做报错文本解析式
                # reactive 重试（兼容性差，2026-12-23 移除）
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
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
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
            temperature = self._g("temperature", temperature)
            if temperature is None:
                temperature = 0.7
            top_p = self._g("top_p", top_p)
            if top_p is None:
                top_p = 0.8
            max_tokens = self._g("max_tokens", max_tokens)
            if max_tokens is None:
                max_tokens = 2048
            stop = self._g("stop", stop)
            seed = self._g("seed", seed)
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
                # 声明驱动（快照/注册表）：force_thinking 模型运行时直带 enable_thinking=True
                #（如 DashScope qwen3 系强制思考）；调用级显式 thinking/enable_thinking 参数
                # 优先；未声明的服务商约束如实 400，用户在快照声明即可适配
                quirks = getattr(self, "quirks", None)
                declared_thinking = getattr(quirks, "thinking", None)
                if thinking is None and declared_thinking is not None:
                    # 统一思考开关（跨协议同名）：显式声明优先于厂商推断
                    thinking = declared_thinking
                elif thinking is None and getattr(quirks, "force_thinking", False):
                    thinking = True
                thinking_bool, reasoning_effort = self._resolve_thinking(thinking)
                create_kwargs["extra_body"] = {}
                if thinking_bool is not None:
                    create_kwargs["extra_body"]["enable_thinking"] = thinking_bool
                if reasoning_effort:
                    create_kwargs["reasoning_effort"] = reasoning_effort
                self._prepare_extra_body(create_kwargs["extra_body"], max_tokens)
                # 统一采样候选数（跨协议同名）：参数显式 > 快照声明 > 服务端默认
                top_k = getattr(getattr(self, "quirks", None), "top_k", None)
                if top_k is None:
                    top_k = getattr(quirks, "top_k", None)
                if top_k is not None:
                    create_kwargs["extra_body"]["top_k"] = top_k
                stream = await self.client.chat.completions.create(**create_kwargs)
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

    # ==================== 结构化生成（提取 reasoning_content） ====================

    async def generate_text_structured(
        self,
        prompt: str | list,
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        response_format: dict | None = None,
        top_k: int | None = None,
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
            thinking/stop/seed: 语义同基类接口。

        Returns:
            LLMResponse，content 为正文，reasoning 为思维链文本（模型未返回时为 None）。
        """
        async with self._get_semaphore():
            messages = self._build_messages(prompt)
            temperature = self._g("temperature", temperature)
            if temperature is None:
                temperature = 0.7
            top_p = self._g("top_p", top_p)
            if top_p is None:
                top_p = 0.8
            max_tokens = self._g("max_tokens", max_tokens)
            if max_tokens is None:
                max_tokens = 2048
            stop = self._g("stop", stop)
            seed = self._g("seed", seed)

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
            # 声明驱动（快照/注册表）：force_thinking 模型运行时直带 enable_thinking=True
            #（如 DashScope qwen3 系强制思考）；调用级显式 thinking/enable_thinking 参数
            # 优先；未声明的服务商约束如实 400，用户在快照声明即可适配
            quirks = getattr(self, "quirks", None)
            declared_thinking = getattr(quirks, "thinking", None)
            if thinking is None and declared_thinking is not None:
                # 统一思考开关（跨协议同名）：显式声明优先于厂商推断
                thinking = declared_thinking
            elif thinking is None and getattr(quirks, "force_thinking", False):
                thinking = True
            thinking_bool, reasoning_effort = self._resolve_thinking(thinking)
            kwargs["extra_body"] = {}
            if thinking_bool is not None:
                kwargs["extra_body"]["enable_thinking"] = thinking_bool
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort
            self._prepare_extra_body(kwargs["extra_body"], max_tokens)
            # 统一采样候选数（跨协议同名）：参数显式 > 快照声明 > 服务端默认
            top_k = getattr(getattr(self, "quirks", None), "top_k", None)
            if top_k is None:
                top_k = getattr(quirks, "top_k", None)
            if top_k is not None:
                kwargs["extra_body"]["top_k"] = top_k

            start_time = time.monotonic()
            try:
                response = await self.client.chat.completions.create(**kwargs)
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
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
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
            thinking/stop/seed: 语义同基类接口。

        Returns:
            异步生成器，逐块产出 StreamChunk（type 为 reasoning 或 content）。
        """
        async with self._get_semaphore():
            messages = self._build_messages(prompt)
            temperature = self._g("temperature", temperature)
            if temperature is None:
                temperature = 0.7
            top_p = self._g("top_p", top_p)
            if top_p is None:
                top_p = 0.8
            max_tokens = self._g("max_tokens", max_tokens)
            if max_tokens is None:
                max_tokens = 2048
            stop = self._g("stop", stop)
            seed = self._g("seed", seed)

            logger.info(
                "LLM 流式请求开始（structured）",
                model=self.model,
                max_tokens=max_tokens,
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
            # 声明驱动（快照/注册表）：force_thinking 模型运行时直带 enable_thinking=True
            #（如 DashScope qwen3 系强制思考）；调用级显式 thinking/enable_thinking 参数
            # 优先；未声明的服务商约束如实 400，用户在快照声明即可适配
            quirks = getattr(self, "quirks", None)
            declared_thinking = getattr(quirks, "thinking", None)
            if thinking is None and declared_thinking is not None:
                # 统一思考开关（跨协议同名）：显式声明优先于厂商推断
                thinking = declared_thinking
            elif thinking is None and getattr(quirks, "force_thinking", False):
                thinking = True
            thinking_bool, reasoning_effort = self._resolve_thinking(thinking)
            create_kwargs["extra_body"] = {}
            if thinking_bool is not None:
                create_kwargs["extra_body"]["enable_thinking"] = thinking_bool
            if reasoning_effort:
                create_kwargs["reasoning_effort"] = reasoning_effort
            self._prepare_extra_body(create_kwargs["extra_body"], max_tokens)
            # 统一采样候选数（跨协议同名）：参数显式 > 快照声明 > 服务端默认
            top_k = getattr(getattr(self, "quirks", None), "top_k", None)
            if top_k is None:
                top_k = getattr(quirks, "top_k", None)
            if top_k is not None:
                create_kwargs["extra_body"]["top_k"] = top_k

            try:
                stream = await self.client.chat.completions.create(**create_kwargs)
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
        temperature: float | None = None,
        top_p: float | None = None,
        tool_choice: str = "auto",
        top_k: int | None = None,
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
            thinking/stop/seed: 语义同基类接口。

        Returns:
            LLMResponseWithTools，含正文、解析后的 tool_calls、finish_reason 与 usage。
        """
        async with self._get_semaphore():
            messages = self._build_messages(prompt)
            temperature = self._g("temperature", temperature)
            if temperature is None:
                temperature = 0.7
            top_p = self._g("top_p", top_p)
            if top_p is None:
                top_p = 0.8
            max_tokens = self._g("max_tokens", max_tokens)
            if max_tokens is None:
                max_tokens = 2048
            stop = self._g("stop", stop)
            seed = self._g("seed", seed)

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
            # 声明驱动（快照/注册表）：force_thinking 模型运行时直带 enable_thinking=True
            #（如 DashScope qwen3 系强制思考）；调用级显式 thinking/enable_thinking 参数
            # 优先；未声明的服务商约束如实 400，用户在快照声明即可适配
            quirks = getattr(self, "quirks", None)
            declared_thinking = getattr(quirks, "thinking", None)
            if thinking is None and declared_thinking is not None:
                # 统一思考开关（跨协议同名）：显式声明优先于厂商推断
                thinking = declared_thinking
            elif thinking is None and getattr(quirks, "force_thinking", False):
                thinking = True
            thinking_bool, reasoning_effort = self._resolve_thinking(thinking)
            kwargs["extra_body"] = {}
            if thinking_bool is not None:
                kwargs["extra_body"]["enable_thinking"] = thinking_bool
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort
            self._prepare_extra_body(kwargs["extra_body"], max_tokens)
            # 统一采样候选数（跨协议同名）：参数显式 > 快照声明 > 服务端默认
            top_k = getattr(getattr(self, "quirks", None), "top_k", None)
            if top_k is None:
                top_k = getattr(quirks, "top_k", None)
            if top_k is not None:
                kwargs["extra_body"]["top_k"] = top_k

            try:
                response = await self.client.chat.completions.create(**kwargs)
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
        temperature: float | None = None,
        top_p: float | None = None,
        tool_choice: str = "auto",
        top_k: int | None = None,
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
            temperature = self._g("temperature", temperature)
            if temperature is None:
                temperature = 0.7
            top_p = self._g("top_p", top_p)
            if top_p is None:
                top_p = 0.8
            max_tokens = self._g("max_tokens", max_tokens)
            if max_tokens is None:
                max_tokens = 2048
            stop = self._g("stop", stop)
            seed = self._g("seed", seed)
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
            # 声明驱动（快照/注册表）：force_thinking 模型运行时直带 enable_thinking=True
            #（如 DashScope qwen3 系强制思考）；调用级显式 thinking/enable_thinking 参数
            # 优先；未声明的服务商约束如实 400，用户在快照声明即可适配
            quirks = getattr(self, "quirks", None)
            declared_thinking = getattr(quirks, "thinking", None)
            if thinking is None and declared_thinking is not None:
                # 统一思考开关（跨协议同名）：显式声明优先于厂商推断
                thinking = declared_thinking
            elif thinking is None and getattr(quirks, "force_thinking", False):
                thinking = True
            thinking_bool, reasoning_effort = self._resolve_thinking(thinking)
            kwargs["extra_body"] = {}
            if thinking_bool is not None:
                kwargs["extra_body"]["enable_thinking"] = thinking_bool
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort
            self._prepare_extra_body(kwargs["extra_body"], max_tokens)
            # 统一采样候选数（跨协议同名）：参数显式 > 快照声明 > 服务端默认
            top_k = getattr(getattr(self, "quirks", None), "top_k", None)
            if top_k is None:
                top_k = getattr(quirks, "top_k", None)
            if top_k is not None:
                kwargs["extra_body"]["top_k"] = top_k

            try:
                stream = await self.client.chat.completions.create(**kwargs)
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
