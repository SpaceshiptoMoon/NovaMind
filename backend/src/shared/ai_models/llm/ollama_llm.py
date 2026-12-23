"""
Ollama 原生 LLM 客户端

使用 Ollama 原生 /api/chat 端点，支持文本生成和流式生成。
"""

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any

import httpx
from novamind.shared.ai_models.base_model import (
    BaseLLM,
    InstanceRetryStop,
    LLMCapabilities,
    LLMResponseWithTools,
    ToolCall,
)
from novamind.shared.ai_models.constants import OLLAMA_DEFAULT_BASE_URL
from novamind.shared.ai_models.errors import translate_provider_error
from novamind.shared.ai_models.llm.quirks import normalize_thinking
from novamind.shared.logging import get_logger
from tenacity import (
    retry,
    retry_if_exception_type,
    wait_exponential,
)

logger = get_logger(__name__)


class OllamaLLM(BaseLLM):
    """
    Ollama 原生 LLM 客户端

    通过 Ollama 原生 API (/api/chat) 进行文本生成。
    默认 base_url: http://localhost:11434
    """

    # Ollama /api/chat 支持非流式 tools（0.3+ 模型侧支持不等，缺能力由模型报错），
    # 思考模式仅在 quirks.think 显式声明时透传 think 字段（无条件透传会对
    # 非思考型模型 400）；流式工具不做（上层 AgentLLM 捕获 NotImplementedError
    # 降级非流式）。
    capabilities = LLMCapabilities(tools=True, thinking=False)

    def __init__(
        self,
        api_key: str = "",
        base_url: str = OLLAMA_DEFAULT_BASE_URL,
        model_name: str = "llama3",
        timeout: int = 60,
        max_retries: int = 3,
        max_concurrent: int = 10,
        default_system_prompt: str = "You are a helpful assistant.",
        model_options: dict | None = None,
        gen_defaults: dict | None = None,
        **kwargs,
    ):
        """
        初始化 Ollama LLM 客户端

        Args:
            api_key: API 密钥（Ollama 本地部署通常为空）
            base_url: Ollama 服务地址
            model_name: 模型名称
            timeout: API 调用超时（秒）
            max_retries: 最大重试次数
            max_concurrent: 最大并发调用数
            default_system_prompt: 默认系统提示词
        """
        super().__init__(
            api_key=api_key,
            base_url=base_url.rstrip("/"),
            model_name=model_name,
            timeout=timeout,
            max_retries=max_retries,
            max_concurrent=max_concurrent,
            gen_defaults=gen_defaults,
        )
        self.default_system_prompt = default_system_prompt
        # 快照透传（2026-12-23）：extra_config.options 整包并入请求 options，
        # 用户可声明 Ollama 原生参数全集（top_k/repeat_penalty/min_p/seed…）；
        # 调用级显式参数与 quirks.num_ctx 先行写入、快照 setdefault 不覆盖
        self.model_options = model_options if isinstance(model_options, dict) else None
        self._http_client: httpx.AsyncClient | None = None
        self._http_client_lock: asyncio.Lock | None = None

    def _get_lock(self) -> asyncio.Lock:
        """延迟创建 Lock，确保在事件循环内初始化"""
        if self._http_client_lock is None:
            self._http_client_lock = asyncio.Lock()
        return self._http_client_lock

    def _declared_think(self) -> bool | None:
        """取思考开关声明：统一键 thinking 优先，ollama 旧键 think 向后兼容。

        quirks 由工厂在构造后补设为实例属性（构造器 **kwargs 不透传）；
        未声明或非 ollama 工厂直构时返回 None，payload 不携带 think 字段。
        """
        quirks = getattr(self, "quirks", None)
        return getattr(quirks, "thinking", None)

    def _declared_num_ctx(self) -> int | None:
        """取 quirks 显式声明的 num_ctx（上下文窗口，部署物理属性）。

        未声明返回 None——payload 不带 options.num_ctx，跟随服务端默认
        （常见 2048/4096；RAG 长提示场景应显式声明避免静默截断）。
        """
        return getattr(getattr(self, "quirks", None), "num_ctx", None)

    async def _get_http_client(self) -> httpx.AsyncClient:
        """获取 HTTP 客户端（延迟初始化）"""
        async with self._get_lock():
            if self._http_client is None:
                self._http_client = httpx.AsyncClient(
                    timeout=httpx.Timeout(self.timeout, connect=10.0),
                    limits=httpx.Limits(max_connections=10),
                )
        return self._http_client

    def _build_messages(self, prompt: str | list) -> list:
        """构建消息列表"""
        if isinstance(prompt, list):
            return prompt
        return [
            {"role": "system", "content": self.default_system_prompt},
            {"role": "user", "content": prompt},
        ]

    def _apply_snapshot_options(self, payload: dict) -> None:
        """快照透传：model_options 并入请求 options，调用级显式参数优先。

        用户快照（extra_config.options）声明 Ollama 原生参数全集
        （top_k/repeat_penalty/min_p/seed/stop/num_ctx…）；调用级显式参数
        与 quirks.num_ctx 已先行写入本 payload，本方法 setdefault 只补
        调用方未管理的键，不覆盖任何显式值。

        Args:
            payload: 请求 payload，原地并入快照 options。
        """
        # getattr 兜底与 _declared_think 同款：__new__ 式测试桩/旧构造链无此属性
        options = payload.setdefault("options", {})
        # 统一采样候选数（跨协议同名）：声明层级高于口袋原生同名键
        top_k = getattr(getattr(self, "quirks", None), "top_k", None)
        if top_k is not None:
            options["top_k"] = top_k
        snapshot = getattr(self, "model_options", None)
        if not isinstance(snapshot, dict) or not snapshot:
            return
        for key, value in snapshot.items():
            options.setdefault(key, value)

    @retry(
        stop=InstanceRetryStop(),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type((httpx.ConnectError, httpx.TimeoutException, ConnectionError, TimeoutError, OSError)),
        reraise=True,
    )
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
        生成文本（非流式）

        Args:
            prompt: 提示词（字符串或消息列表）
            max_tokens: 最大生成 token 数
            temperature: 温度参数
            top_p: top_p 参数
            thinking: 统一思考控制（规则 R2）：None=跟随 extra_config.think 声明；
                bool=强制开/关；档位降级为布尔（low→关，medium/high→开）。
                优先级高于 quirks 声明。
            stop: 停机序列 → options.stop。
            seed: 随机种子 → options.seed。

        Returns:
            生成的文本
        """
        async with self._get_semaphore():
            client = await self._get_http_client()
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

            payload: dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                "stream": False,
                "options": {
                    "num_predict": max_tokens,
                    "temperature": temperature,
                    "top_p": top_p,
                },
            }
            # 请求级 thinking 覆盖 quirks 声明（规则 R2）；两者皆缺省则不发字段，
            # 跟随 Ollama 服务端默认。档位经 normalize_thinking 降级为布尔。
            request_think = normalize_thinking(thinking)
            think_value = request_think if request_think is not None else self._declared_think()
            if think_value is not None:
                payload["think"] = think_value
            num_ctx = self._declared_num_ctx()
            if num_ctx is not None:
                payload["options"]["num_ctx"] = num_ctx
            if stop:
                payload["options"]["stop"] = [stop] if isinstance(stop, str) else list(stop)
            if seed is not None:
                payload["options"]["seed"] = seed
            self._apply_snapshot_options(payload)
            # 统一采样候选数：调用显式 > 快照声明
            if top_k is None:
                top_k = getattr(getattr(self, "quirks", None), "top_k", None)
            if top_k is not None:
                payload["options"]["top_k"] = top_k

            response = await client.post(f"{self.base_url}/api/chat", json=payload)
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as e:
                # httpx 异常文本不含响应体，而 Ollama 的错误详情（上下文超长/
                # 计费类词面等）在 body 里——拼接后翻译，专项语义检测才有判据
                body_snippet = (response.text or "")[:300]
                wrapped = type(e)(f"{e}\n{body_snippet}", request=e.request, response=e.response)
                raise translate_provider_error(wrapped, model=self.model) from e
            result = response.json()

            content = result.get("message", {}).get("content", "")

            # 记录统计信息
            eval_count = result.get("eval_count", 0)
            prompt_eval_count = result.get("prompt_eval_count", 0)
            if eval_count or prompt_eval_count:
                logger.info(
                    "Ollama LLM 调用统计",
                    model=self.model,
                    prompt_tokens=prompt_eval_count,
                    completion_tokens=eval_count,
                    total_tokens=prompt_eval_count + eval_count,
                )

            return content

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
        流式生成文本

        通过 Ollama /api/chat 的 stream 模式，读取 NDJSON 响应。

        Args:
            prompt: 提示词（字符串或消息列表）
            max_tokens: 最大生成 token 数
            temperature: 温度参数
            top_p: top_p 参数

        Yields:
            str: 生成的文本片段
        """
        async with self._get_semaphore():
            client = await self._get_http_client()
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

            payload: dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                "stream": True,
                "options": {
                    "num_predict": max_tokens,
                    "temperature": temperature,
                    "top_p": top_p,
                },
            }
            # 请求级 thinking 覆盖 quirks 声明（规则 R2）；两者皆缺省则不发字段，
            # 跟随 Ollama 服务端默认。档位经 normalize_thinking 降级为布尔。
            request_think = normalize_thinking(thinking)
            think_value = request_think if request_think is not None else self._declared_think()
            if think_value is not None:
                payload["think"] = think_value
            num_ctx = self._declared_num_ctx()
            if num_ctx is not None:
                payload["options"]["num_ctx"] = num_ctx
            if stop:
                payload["options"]["stop"] = [stop] if isinstance(stop, str) else list(stop)
            if seed is not None:
                payload["options"]["seed"] = seed
            self._apply_snapshot_options(payload)
            # 统一采样候选数：调用显式 > 快照声明
            if top_k is None:
                top_k = getattr(getattr(self, "quirks", None), "top_k", None)
            if top_k is not None:
                payload["options"]["top_k"] = top_k

            async with client.stream(
                "POST", f"{self.base_url}/api/chat", json=payload
            ) as response:
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as e:
                    # 流式线同样拼响应体（对齐非流式线）：错误详情在 body 里
                    body_snippet = ((await response.aread()).decode("utf-8", "replace") or "")[:300]
                    wrapped = type(e)(f"{e}\n{body_snippet}", request=e.request, response=e.response)
                    raise translate_provider_error(wrapped, model=self.model) from e
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        chunk = json.loads(line)
                        content = chunk.get("message", {}).get("content", "")
                        if content:
                            yield content
                    except json.JSONDecodeError:
                        logger.warning("Ollama 流式响应解析失败", line=line[:100])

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
        """支持工具调用的非流式文本生成（/api/chat 原生 tools）。

        OpenAI 格式工具定义转 Ollama 格式（function 外壳去掉一层）；响应的
        tool_calls[].function.arguments 是 dict，归一为 JSON 字符串。

        Args:
            prompt: 提示词（字符串或消息列表）。
            tools: OpenAI function calling 格式工具定义；空表示不启用。
            max_tokens: 最大生成 token 数。
            temperature: 采样温度。
            top_p: 核采样概率上限。
            tool_choice: Ollama 无此参数，忽略。
            thinking/stop/seed: 语义同 generate_text（规则 R2/R3）。
                或模型行 extra_config.think（经 quirks 下发）。

        Returns:
            LLMResponseWithTools，含正文、归一化 tool_calls、finish_reason 与 usage。

        Raises:
            ModelProviderError: 服务端返回错误（经统一异常翻译）。
        """
        async with self._get_semaphore():
            client = await self._get_http_client()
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

            payload: dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                "stream": False,
                "options": {
                    "num_predict": max_tokens,
                    "temperature": temperature,
                    "top_p": top_p,
                },
            }
            # 请求级 thinking 覆盖 quirks 声明（规则 R2）；两者皆缺省则不发字段，
            # 跟随 Ollama 服务端默认。档位经 normalize_thinking 降级为布尔。
            request_think = normalize_thinking(thinking)
            think_value = request_think if request_think is not None else self._declared_think()
            if think_value is not None:
                payload["think"] = think_value
            num_ctx = self._declared_num_ctx()
            if num_ctx is not None:
                payload["options"]["num_ctx"] = num_ctx
            # 统一采样候选数：调用显式 > 快照声明（with_tools 线此前漏接，补齐）
            if top_k is None:
                top_k = getattr(getattr(self, "quirks", None), "top_k", None)
            if top_k is not None:
                payload["options"]["top_k"] = top_k
            if stop:
                payload["options"]["stop"] = [stop] if isinstance(stop, str) else list(stop)
            if seed is not None:
                payload["options"]["seed"] = seed
            self._apply_snapshot_options(payload)
            # 统一采样候选数：调用显式 > 快照声明
            if top_k is None:
                top_k = getattr(getattr(self, "quirks", None), "top_k", None)
            if top_k is not None:
                payload["options"]["top_k"] = top_k
            if tools:
                payload["tools"] = [
                    (tool.get("function") or tool) for tool in tools
                ]

            response = await client.post(f"{self.base_url}/api/chat", json=payload)
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as e:
                # httpx 异常文本不含响应体，而 Ollama 的错误详情（含计费类词面）
                # 在 body 里——拼接后翻译，额度/欠费类语义检测才有判据
                body_snippet = (response.text or "")[:300]
                wrapped = type(e)(f"{e}\n{body_snippet}", request=e.request, response=e.response)
                raise translate_provider_error(wrapped, model=self.model) from e
            result = response.json()

            message = result.get("message", {})
            tool_calls = [
                ToolCall(
                    id=tc.get("id") or f"call_{idx}",
                    name=(tc.get("function") or {}).get("name", ""),
                    arguments=json.dumps(
                        (tc.get("function") or {}).get("arguments") or {},
                        ensure_ascii=False,
                    ),
                )
                for idx, tc in enumerate(message.get("tool_calls") or [])
            ]

            usage = None
            eval_count = result.get("eval_count", 0)
            prompt_eval_count = result.get("prompt_eval_count", 0)
            if eval_count or prompt_eval_count:
                usage = {
                    "prompt_tokens": prompt_eval_count,
                    "completion_tokens": eval_count,
                    "total_tokens": prompt_eval_count + eval_count,
                }
                logger.info(
                    "Ollama 工具调用统计",
                    model=self.model,
                    tool_calls=len(tool_calls),
                    prompt_tokens=prompt_eval_count,
                    completion_tokens=eval_count,
                )

            return LLMResponseWithTools(
                content=message.get("content") or None,
                tool_calls=tool_calls or None,
                finish_reason="tool_calls" if tool_calls else "stop",
                usage=usage,
            )

    async def close(self) -> None:
        """关闭 HTTP 客户端"""
        if self._http_client:
            await self._http_client.aclose()
            self._http_client = None
