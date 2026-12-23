"""
Anthropic LLM 客户端

基于 Anthropic SDK，支持 Claude 系列模型。
"""

import json
from collections.abc import AsyncGenerator
from typing import Any

from novamind.shared.ai_models.base_model import (
    BaseLLM,
    LLMCapabilities,
    LLMResponse,
    LLMResponseWithTools,
    StreamChunk,
    ToolCall,
    ToolStreamEvent,
)
from novamind.shared.ai_models.errors import translate_provider_error
from novamind.shared.ai_models.llm.quirks import LLMQuirks
from novamind.shared.logging import get_logger

logger = get_logger(__name__)


class AnthropicLLM(BaseLLM):
    """
    Anthropic LLM 客户端

    使用 anthropic SDK 调用 Claude 系列模型。
    支持 Messages API 的文本生成和流式生成。
    """

    # Anthropic Messages API 原生支持工具调用与 extended thinking。
    capabilities = LLMCapabilities(tools=True, thinking=True)

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.anthropic.com",
        model_name: str = "claude-sonnet-4-20250514",
        timeout: int = 120,
        max_retries: int = 3,
        max_concurrent: int = 10,
        default_max_tokens: int = 4096,
        quirks: LLMQuirks | None = None,
        snapshot_extra_body: dict | None = None,
        client_options: dict | None = None,
        gen_defaults: dict | None = None,
        **kwargs,
    ):
        """
        初始化 Anthropic LLM 客户端

        Args:
            api_key: 凭据本体（API Key 或 Bearer token，按 quirks.auth_type 决定发送头）
            base_url: API 基础 URL（默认官方地址）
            model_name: 模型名称
            timeout: API 调用超时（秒）
            max_retries: 最大重试次数
            max_concurrent: 最大并发调用数
            default_max_tokens: 默认最大生成 token 数（Anthropic 必填）
            quirks: provider 怪癖声明；auth_type 决定凭据走 x-api-key 还是
                Authorization: Bearer 头，None 时按官方语义走 x-api-key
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
        self.default_max_tokens = default_max_tokens
        self.quirks = quirks or LLMQuirks()
        # 快照透传（2026-12-23）：extra_config.extra_body 整包并入请求 kwargs，
        # 用户可声明 anthropic 原生参数（top_k/stop_sequences/metadata…）；
        # 调用级显式参数（model/messages/max_tokens/temperature/top_p/top_k/
        # stop_sequences/thinking/tools/system）先行写入，快照 setdefault 不覆盖
        self.snapshot_extra_body = (
            snapshot_extra_body if isinstance(snapshot_extra_body, dict) else None
        )

        # 延迟导入 anthropic，避免未安装时报错
        try:
            from anthropic import AsyncAnthropic, Omit
        except ImportError:
            raise ImportError(
                "使用 Anthropic 协议需要安装 anthropic 库: pip install anthropic"
            )

        # 凭据只认显式传入的值。不传的槽位必须用 Omit 压头：auth_token/api_key
        # 缺省时 SDK 会自动读宿主环境 ANTHROPIC_AUTH_TOKEN / ANTHROPIC_API_KEY，
        # 双头并发；优先校验 Authorization 的网关（如智谱）会用环境里的无关
        # token 鉴权而 401。
        client_kwargs: dict = {
            # 空串/None 一律落官方默认：传 None 时 SDK 会回读宿主环境
            # ANTHROPIC_BASE_URL，把请求劫持到无关端点
            "base_url": self.base_url or "https://api.anthropic.com",
            "timeout": timeout,
            "max_retries": max_retries,
        }
        if self.quirks.auth_type == "bearer":
            client_kwargs["auth_token"] = self.api_key
            client_kwargs["api_key"] = ""
            client_kwargs["default_headers"] = {"X-Api-Key": Omit()}
        else:
            client_kwargs["api_key"] = self.api_key
            client_kwargs["auth_token"] = ""
            client_kwargs["default_headers"] = {"Authorization": Omit()}
        # SDK 构造透传口袋（extra_config.client）：default_headers/default_query 等
        # 官方支持的构造参数整包并入（快照头与鉴权头并存，快照覆盖同名 Omit 压头）；
        # 托管键（凭据/端点/限流/http_client）不可被快照劫持
        if isinstance(client_options, dict):
            merged_headers = dict(client_kwargs.get("default_headers") or {})
            for key, value in client_options.items():
                if key == "default_headers" and isinstance(value, dict):
                    merged_headers.update(value)
                elif key not in (
                    "api_key", "auth_token", "base_url",
                    "timeout", "max_retries", "http_client",
                ):
                    client_kwargs[key] = value
            client_kwargs["default_headers"] = merged_headers
        self.client = AsyncAnthropic(**client_kwargs)

    def _apply_snapshot_body(self, kwargs: dict) -> None:
        """快照透传：snapshot_extra_body 并入请求 kwargs，调用级显式参数优先。

        用户快照（extra_config.extra_body）声明 anthropic 原生参数
        （top_k/stop_sequences/metadata…）；调用级显式参数（model/messages/
        max_tokens/temperature/top_p/top_k/stop_sequences/thinking/tools/system）
        已先行写入本 kwargs，本方法 setdefault 只补调用方未管理的键。

        Args:
            kwargs: messages.create 调用参数，原地并入快照键。
        """
        # getattr 兜底与 OllamaLLM._apply_snapshot_options 同款：__new__ 式测试桩
        snapshot = getattr(self, "snapshot_extra_body", None)
        if not isinstance(snapshot, dict) or not snapshot:
            return
        for key, value in snapshot.items():
            kwargs.setdefault(key, value)
        # 统一采样候选数（跨协议同名）：调用显式 top_k 优先，其次声明值
        _top_k = getattr(getattr(self, "quirks", None), "top_k", None)
        if _top_k is not None and "top_k" not in kwargs:
            kwargs["top_k"] = _top_k

    def _build_messages(self, prompt: str | list) -> tuple:
        """
        构建 Anthropic 格式的 system_prompt 和 messages

        Anthropic 的 system prompt 是独立参数，不在 messages 中。

        Returns:
            (system_prompt, messages)
        """
        if isinstance(prompt, list):
            # 从消息列表中提取 system 消息
            system_parts = []
            messages = []
            for msg in prompt:
                if msg.get("role") == "system":
                    system_parts.append(msg["content"])
                else:
                    messages.append(msg)
            system_prompt = "\n".join(system_parts) if system_parts else None
            return system_prompt, messages
        else:
            return None, [{"role": "user", "content": prompt}]

    @staticmethod
    def _convert_tools(tools: list[dict]) -> list[dict]:
        """OpenAI function calling 格式 → Anthropic tools 格式。

        {"type":"function","function":{name,description,parameters}} →
        {"name","description","input_schema":parameters}。

        Args:
            tools: OpenAI 格式工具定义列表。

        Returns:
            Anthropic 格式工具定义列表。
        """
        converted = []
        for tool in tools:
            func = tool.get("function") or {}
            converted.append({
                "name": func.get("name") or tool.get("name", ""),
                "description": func.get("description") or tool.get("description", ""),
                "input_schema": func.get("parameters") or {"type": "object", "properties": {}},
            })
        return converted

    @staticmethod
    def _convert_messages(messages: list[dict]) -> list[dict]:
        """OpenAI 内部消息格式 → Anthropic messages 参数格式。

        转换规则：
        - assistant.tool_calls → content 中的 tool_use 块（原 text 内容保留为 text 块）
        - role="tool" 结果消息 → user 消息中的 tool_result 块；连续多条结果消息
          必须合并为一条 user 消息（Anthropic 硬约束：tool_result 须紧跟对应
          tool_use 的 user 回合，引擎正是逐条 append 多个工具结果）。

        Args:
            messages: OpenAI 格式消息列表（不含 system，调用前经 _build_messages 提取）。

        Returns:
            Anthropic 格式消息列表。
        """
        converted: list[dict] = []
        pending_results: list[dict] = []

        def flush_results() -> None:
            """把累积的连续 tool_result 块落成一条 user 消息（Anthropic 硬约束）。"""
            if pending_results:
                converted.append({"role": "user", "content": list(pending_results)})
                pending_results.clear()

        for msg in messages:
            role = msg.get("role")
            if role == "tool":
                content = msg.get("content")
                pending_results.append({
                    "type": "tool_result",
                    "tool_use_id": msg.get("tool_call_id", ""),
                    "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False),
                })
                continue

            flush_results()
            if role == "assistant":
                blocks: list[dict] = []
                text = msg.get("content")
                if text:
                    blocks.append({"type": "text", "text": text})
                for tc in msg.get("tool_calls") or []:
                    func = tc.get("function") or {}
                    raw_args = func.get("arguments") or "{}"
                    try:
                        tool_input = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except json.JSONDecodeError:
                        tool_input = {}
                    blocks.append({
                        "type": "tool_use",
                        "id": tc.get("id", ""),
                        "name": func.get("name", ""),
                        "input": tool_input,
                    })
                if blocks:
                    converted.append({"role": "assistant", "content": blocks})
            else:
                converted.append({"role": role or "user", "content": msg.get("content") or ""})

        flush_results()
        return converted

    @staticmethod
    def _apply_cache_breakpoints(
        system: str | None, tools: list[dict] | None, messages: list[dict]
    ) -> tuple[Any, list[dict] | None, list[dict]]:
        """对 system/tools/messages 打 cache_control 断点（Anthropic 显式缓存标记）。

        三断点：system 块、tools 尾部、末条消息最后 content 块。多轮请求中
        system→tools→历史的公共前缀全部命中缓存，只有新增消息段计入全价；
        Anthropic 上限 4 断点，3 个留 1 余量。

        Returns:
            (system, tools, messages)——system 变块列表（无 system 时 None），
            tools/messages 原位修改后返回。
        """
        marker: dict = {"type": "ephemeral"}
        system_kwarg: Any = None
        if system:
            system_kwarg = [{
                "type": "text",
                "text": system,
                "cache_control": dict(marker),
            }]
        if tools:
            tools[-1] = {**tools[-1], "cache_control": dict(marker)}
        if messages:
            last = messages[-1]
            content = last.get("content")
            if isinstance(content, str):
                last["content"] = [{
                    "type": "text",
                    "text": content,
                    "cache_control": dict(marker),
                }]
            elif isinstance(content, list) and content:
                tail = content[-1]
                if isinstance(tail, dict) and "cache_control" not in tail:
                    tail["cache_control"] = dict(marker)
        return system_kwarg, tools, messages

    @staticmethod
    def _map_stop_reason(stop_reason: str | None) -> str:
        """Anthropic stop_reason → OpenAI finish_reason 语义。

        Anthropic 词汇表（截至 SDK 当前版本）：end_turn / max_tokens /
        stop_sequence / tool_use / refusal / pause_turn / model_context_window_exceeded。
        OpenAI 侧只有 stop / length / tool_calls / content_filter 四个 finish_reason，
        截断类统一归 length，拒绝类归 content_filter，其余正常结束归 stop。
        """
        return {
            "tool_use": "tool_calls",
            "max_tokens": "length",
            "model_context_window_exceeded": "length",
            "stop_sequence": "stop",
            "end_turn": "stop",
            "pause_turn": "stop",
            "refusal": "content_filter",
        }.get(stop_reason or "", "stop")

    @staticmethod
    def _normalize_usage(usage: Any) -> dict[str, int] | None:
        """Anthropic usage → 统一 usage 字典（缓存读写 token 单列）。"""
        if usage is None:
            return None
        return {
            "prompt_tokens": getattr(usage, "input_tokens", 0) or 0,
            "completion_tokens": getattr(usage, "output_tokens", 0) or 0,
            "total_tokens": (getattr(usage, "input_tokens", 0) or 0)
            + (getattr(usage, "output_tokens", 0) or 0),
            "cache_read_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0,
            "cache_write_tokens": getattr(usage, "cache_creation_input_tokens", 0) or 0,
        }

    def _resolve_thinking_value(
        self,
        thinking: bool | str | None,
        max_tokens: int,
    ) -> dict[str, Any] | None:
        """统一思考参数 → anthropic thinking 请求对象；None=省略字段（规则 R2）。

        语义：None/False=省略（不发送 thinking 字段——省略即不开思考；新模型
        省略可能触发服务端自适应思考，属服务端行为，客户端不猜测）；True 与
        档位=enabled + 预算映射：True→1/2（既有行为保持）、low→1/4、
        medium→1/2、high→3/4，下限 1024；未知档位降级为中档预算并打 debug。

        Anthropic 硬约束 budget_tokens ≥ 1024 且 < max_tokens：max_tokens ≤ 1024
        时两约束不可能同时成立，此时省略 thinking（失败方向安全——能力缺失
        优于违约 400）。
        """
        value = thinking if thinking is not None else None
        if not value:
            return None
        ratio = {True: 0.5, "low": 0.25, "medium": 0.5, "high": 0.75}.get(value, 0.5)
        if isinstance(value, str) and value not in ("low", "medium", "high"):
            logger.debug(
                "thinking 档位不受支持，降级为中档预算",
                model=self.model, value=value,
            )
        # M-15：max_tokens ≤ 1024 时 budget_tokens ≥ 1024 与 < max_tokens 两约束
        # 不可能同时成立——省略 thinking 字段（能力缺失方向安全）优于违约 400
        if max_tokens <= 1024:
            logger.debug(
                "max_tokens 不足以容纳 thinking 最小预算（1024），本次请求省略 thinking",
                model=self.model,
                max_tokens=max_tokens,
            )
            return None
        return {"type": "enabled", "budget_tokens": max(1024, int(max_tokens * ratio))}

    @staticmethod
    def _convert_tool_choice(tool_choice: str | dict | None) -> dict[str, Any] | None:
        """OpenAI tool_choice → Anthropic 格式；None 表示不发送 tool_choice 字段。

        auto→{"type":"auto"}；required→{"type":"any"}（Anthropic 语义）；
        指定函数→{"type":"tool","name"}；none→None（Anthropic 无 none 语义，
        不发送该字段，交由服务端默认 auto）。
        """
        if tool_choice in (None, "auto"):
            return {"type": "auto"}
        if tool_choice == "none":
            return None
        if tool_choice == "required":
            return {"type": "any"}
        if isinstance(tool_choice, dict):
            name = (tool_choice.get("function") or {}).get("name")
            if name:
                return {"type": "tool", "name": name}
        return None
    async def generate_text(
        self,
        prompt: str | list,
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        response_format: dict[str, Any] | None = None,
        top_k: int | None = None,
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> str:
        """
        生成文本（带并发控制；重试由 anthropic SDK 按 max_retries 负责）

        Args:
            prompt: 提示词（字符串或消息列表）
            max_tokens: 最大生成 token 数
            temperature: 温度参数
            top_p: top_p 参数
            response_format: 接口对齐参数，Anthropic 无对应能力，静默忽略
                （JSON 约束退化为纯提示词，调用方须配提取容错）。
            top_k: 采样候选数上限。
            thinking: 统一思考控制（规则 R2）：None/False=省略 thinking 字段；
                True=enabled + 预算 max(1024, max_tokens//2)（既有行为保持）；
                档位映射预算 low→1/4、medium→1/2、high→3/4。
            stop: 停机序列（str 或 list[str]）→ 请求 stop_sequences。
            seed: 接口对齐参数，Anthropic 无对应能力，静默忽略。

        Returns:
            生成的文本
        """
        async with self._get_semaphore():
            system_prompt, messages = self._build_messages(prompt)
            temperature = self._g("temperature", temperature)
            if temperature is None:
                temperature = 0.7
            top_p = self._g("top_p", top_p)
            if top_p is None:
                top_p = 0.8
            stop = self._g("stop", stop)
            seed = self._g("seed", seed)

            kwargs = {
                "model": self.model,
                "messages": messages,
                "max_tokens": max_tokens or self.default_max_tokens,
                "temperature": temperature,
            }
            if system_prompt:
                kwargs["system"] = system_prompt
            if top_p is not None:
                kwargs["top_p"] = top_p
            if top_k is not None:
                kwargs["top_k"] = top_k
            if stop:
                kwargs["stop_sequences"] = (
                    [stop] if isinstance(stop, str) else list(stop)
                )
            thinking_obj = self._resolve_thinking_value(thinking, max_tokens)
            if thinking_obj:
                kwargs["thinking"] = thinking_obj

            self._apply_snapshot_body(kwargs)
            # 统一采样候选数（跨协议同名）：调用显式 > 快照声明
            _top_k = getattr(getattr(self, "quirks", None), "top_k", None)
            if _top_k is not None and "top_k" not in kwargs:
                kwargs["top_k"] = _top_k
            try:
                response = await self.client.messages.create(**kwargs)
            except Exception as e:
                logger.warning("Anthropic 文本生成请求失败", model=self.model, error=str(e)[:200])
                raise translate_provider_error(e, model=self.model) from e

            # 记录 Token 用量
            if response.usage:
                logger.info(
                    "Anthropic 调用统计",
                    model=self.model,
                    input_tokens=response.usage.input_tokens,
                    output_tokens=response.usage.output_tokens,
                )

            # 提取文本内容：只取 text 块。思考型模型（如智谱 glm-5.3-flash 经
            # Anthropic 兼容端点）content 首块恒为 thinking 块且不可关闭，取
            # content[0].text 会在 ThinkingBlock 上抛 AttributeError
            text = "".join(
                block.text for block in response.content if getattr(block, "type", None) == "text"
            )
            if not text:
                # 空正文告警：stop_reason=max_tokens 时通常是思考 token 耗尽预算
                # （思考不可关的模型），对齐 openai_compatible 空 content 告警先例，
                # 调用方据此调大预算或换非思考模型。
                usage = response.usage
                logger.warning(
                    "Anthropic 响应无 text 块（疑似思考 token 耗尽 max_tokens）",
                    model=self.model,
                    max_tokens=kwargs["max_tokens"],
                    output_tokens=getattr(usage, "output_tokens", None),
                    stop_reason=response.stop_reason,
                )
            return text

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
        """
        async with self._get_semaphore():
            system_prompt, messages = self._build_messages(prompt)
            temperature = self._g("temperature", temperature)
            if temperature is None:
                temperature = 0.7
            top_p = self._g("top_p", top_p)
            if top_p is None:
                top_p = 0.8
            stop = self._g("stop", stop)
            seed = self._g("seed", seed)

            kwargs = {
                "model": self.model,
                "messages": messages,
                "max_tokens": max_tokens or self.default_max_tokens,
                "temperature": temperature,
            }
            if system_prompt:
                kwargs["system"] = system_prompt
            if top_p is not None:
                kwargs["top_p"] = top_p
            if top_k is not None:
                kwargs["top_k"] = top_k
            if stop:
                kwargs["stop_sequences"] = (
                    [stop] if isinstance(stop, str) else list(stop)
                )
            thinking_obj = self._resolve_thinking_value(thinking, max_tokens)
            if thinking_obj:
                kwargs["thinking"] = thinking_obj

            # async generator 整块包裹安全：except Exception 不吞 GeneratorExit（BaseException）
            try:
                async with self.client.messages.stream(**kwargs) as stream:
                    async for text in stream.text_stream:
                        yield text
            except Exception as e:
                logger.warning("Anthropic 流式文本请求失败", model=self.model, error=str(e)[:200])
                raise translate_provider_error(e, model=self.model) from e

    async def generate_with_tools(
        self,
        prompt: str | list,
        tools: list[dict] | None = None,
        max_tokens: int = 4096,
        temperature: float | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
        tool_choice: str = "auto",
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> LLMResponseWithTools:
        """支持工具调用的非流式文本生成。

        Args:
            prompt: 提示词文本或 OpenAI 格式消息列表。
            tools: OpenAI 格式工具定义列表；空表示不启用工具。
            max_tokens: 最大生成 token 数。
            temperature: 采样温度。
            top_p: 核采样概率上限。
            tool_choice: 工具选择策略（auto/none/required/指定函数名），
                经 _convert_tool_choice 映射为 Anthropic 原生格式。
            thinking/stop/seed: 语义同 generate_text。

        Returns:
            LLMResponseWithTools，reasoning 字段承载 thinking 块文本。

        Raises:
            ModelProviderError: 服务商返回错误（经统一异常翻译）。
        """
        async with self._get_semaphore():
            system_prompt, messages = self._build_messages(prompt)
            temperature = self._g("temperature", temperature)
            if temperature is None:
                temperature = 0.7
            top_p = self._g("top_p", top_p)
            if top_p is None:
                top_p = 0.8
            stop = self._g("stop", stop)
            seed = self._g("seed", seed)
            converted_tools = self._convert_tools(tools) if tools else None
            system_kwarg, converted_tools, converted_messages = self._apply_cache_breakpoints(
                system_prompt, converted_tools, self._convert_messages(messages)
            )
            # 统一思考开关（跨协议同名）：显式声明开 → thinking enabled +
            # 预算（anthropic 思考本身默认关，省略字段即不开）
            _q_think = getattr(getattr(self, "quirks", None), "thinking", None)
            if _q_think is True and thinking is None:
                thinking = True
            kwargs: dict[str, Any] = {
                "model": self.model,
                "messages": converted_messages,
                "max_tokens": max_tokens or self.default_max_tokens,
                "temperature": temperature,
            }
            if system_kwarg:
                kwargs["system"] = system_kwarg
            if top_p is not None:
                kwargs["top_p"] = top_p
            if converted_tools:
                kwargs["tools"] = converted_tools
                converted_choice = self._convert_tool_choice(tool_choice)
                if converted_choice:
                    kwargs["tool_choice"] = converted_choice
            thinking_obj = self._resolve_thinking_value(thinking, max_tokens)
            if thinking_obj:
                kwargs["thinking"] = thinking_obj

            self._apply_snapshot_body(kwargs)
            # 统一采样候选数（跨协议同名）：调用显式 > 快照声明
            _top_k = getattr(getattr(self, "quirks", None), "top_k", None)
            if _top_k is not None and "top_k" not in kwargs:
                kwargs["top_k"] = _top_k
            try:
                response = await self.client.messages.create(**kwargs)
            except Exception as e:
                logger.warning("Anthropic 工具调用请求失败", model=self.model, error=str(e)[:200])
                raise translate_provider_error(e, model=self.model) from e

            text_parts: list[str] = []
            reasoning_parts: list[str] = []
            tool_calls: list[ToolCall] = []
            for block in response.content:
                block_type = getattr(block, "type", None)
                if block_type == "text":
                    text_parts.append(block.text)
                elif block_type == "thinking":
                    reasoning_parts.append(getattr(block, "thinking", ""))
                elif block_type == "tool_use":
                    tool_calls.append(ToolCall(
                        id=block.id,
                        name=block.name,
                        arguments=json.dumps(block.input, ensure_ascii=False),
                    ))

            usage = self._normalize_usage(response.usage)
            if usage:
                logger.info(
                    "Anthropic 工具调用统计",
                    model=self.model,
                    tool_calls=len(tool_calls),
                    stop_reason=response.stop_reason,
                    prompt_tokens=usage["prompt_tokens"],
                    completion_tokens=usage["completion_tokens"],
                )

            return LLMResponseWithTools(
                content="".join(text_parts) or None,
                tool_calls=tool_calls or None,
                finish_reason=self._map_stop_reason(response.stop_reason),
                usage=usage,
                reasoning="".join(reasoning_parts) or None,
            )

    # ==================== 流式工具调用：事件分派表（S-02 压平） ====================
    #
    # 每个 etype 一个 handler 方法：共享状态经 state dict 传递，返回 0/1 个
    # 产出事件（产出收敛到消费循环一处 yield）。新增事件类型 = 定义一个
    # handler 方法并在 _TOOL_STREAM_HANDLERS 注册一行。

    def _on_tool_stream_message_start(self, event, state) -> ToolStreamEvent | None:
        """message_start：usage 初始化（无产出）。"""
        state["usage"] = self._normalize_usage(
            getattr(event.message, "usage", None)
        )
        return None

    def _on_tool_stream_block_start(self, event, state) -> ToolStreamEvent | None:
        """content_block_start：tool_use 块登记 active_tools → tool_call_start。"""
        block = event.content_block
        if getattr(block, "type", None) != "tool_use":
            return None
        state["active_tools"][event.index] = {
            "id": block.id,
            "name": block.name,
            "arguments": "",
        }
        return ToolStreamEvent(
            type="tool_call_start",
            tool_call_id=block.id,
            tool_name=block.name,
        )

    def _on_tool_stream_block_delta(self, event, state) -> ToolStreamEvent | None:
        """content_block_delta：text/thinking 直映射，json 增量累积 → tool_call_args。"""
        delta = event.delta
        delta_type = getattr(delta, "type", None)
        if delta_type == "text_delta":
            return ToolStreamEvent(type="content", content=delta.text)
        if delta_type == "thinking_delta":
            return ToolStreamEvent(type="reasoning", content=delta.thinking)
        if delta_type == "input_json_delta":
            tc = state["active_tools"].get(event.index)
            if tc is None:
                return None
            tc["arguments"] += delta.partial_json
            return ToolStreamEvent(
                type="tool_call_args",
                tool_call_id=tc["id"],
                tool_arguments_delta=delta.partial_json,
            )
        return None

    def _on_tool_stream_block_stop(self, event, state) -> ToolStreamEvent | None:
        """content_block_stop：active_tools 出账 → tool_call_end（携带全量参数）。"""
        tc = state["active_tools"].pop(event.index, None)
        if tc is None:
            return None
        return ToolStreamEvent(
            type="tool_call_end",
            tool_call_id=tc["id"],
            tool_name=tc["name"],
            tool_arguments_delta=tc["arguments"],
        )

    def _on_tool_stream_message_delta(self, event, state) -> ToolStreamEvent | None:
        """message_delta：usage 合并 + stop_reason=tool_use 裁决（无产出）。"""
        delta_usage = self._normalize_usage(event.usage)
        if delta_usage:
            usage_data = state["usage"]
            state["usage"] = {
                **(usage_data or {}),
                "completion_tokens": delta_usage["completion_tokens"],
                "total_tokens": (
                    (usage_data or {}).get("prompt_tokens", 0)
                    + delta_usage["completion_tokens"]
                ),
                "cache_read_tokens": delta_usage.get("cache_read_tokens", 0),
                "cache_write_tokens": delta_usage.get("cache_write_tokens", 0),
            }
        if event.delta.stop_reason == "tool_use":
            state["finish_reason"] = "tool_calls"
        return None

    _TOOL_STREAM_HANDLERS = {
        "message_start": _on_tool_stream_message_start,
        "content_block_start": _on_tool_stream_block_start,
        "content_block_delta": _on_tool_stream_block_delta,
        "content_block_stop": _on_tool_stream_block_stop,
        "message_delta": _on_tool_stream_message_delta,
    }

    async def _iter_tool_stream_events(
        self, kwargs: dict, state: dict
    ) -> AsyncGenerator[ToolStreamEvent, None]:
        """开流消费 SDK 事件并按分派表转换；SDK 异常就地翻译（H-06 语义保持）。"""
        try:
            async with self.client.messages.stream(**kwargs) as stream:
                async for event in stream:
                    handler = self._TOOL_STREAM_HANDLERS.get(event.type)
                    out = handler(self, event, state) if handler else None
                    if out is not None:
                        yield out
        except Exception as e:
            logger.warning("Anthropic 工具流式请求失败", model=self.model, error=str(e)[:200])
            raise translate_provider_error(e, model=self.model) from e

    async def generate_with_tools_stream(
        self,
        prompt: str | list,
        tools: list[dict] | None = None,
        max_tokens: int = 4096,
        temperature: float | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
        tool_choice: str = "auto",
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> AsyncGenerator[ToolStreamEvent, None]:
        """支持工具调用的流式生成（messages.stream 事件流 → ToolStreamEvent）。

        事件映射：text_delta→content、thinking_delta→reasoning、
        tool_use 块的 input_json_delta 累积后→tool_call_start/args/end、
        message_delta 的 stop_reason=tool_use→finish_reason=tool_calls。
        约束：tool_call_end 先于 done 产出。
        """
        async with self._get_semaphore():
            system_prompt, messages = self._build_messages(prompt)
            temperature = self._g("temperature", temperature)
            if temperature is None:
                temperature = 0.7
            top_p = self._g("top_p", top_p)
            if top_p is None:
                top_p = 0.8
            stop = self._g("stop", stop)
            seed = self._g("seed", seed)
            converted_tools = self._convert_tools(tools) if tools else None
            system_kwarg, converted_tools, converted_messages = self._apply_cache_breakpoints(
                system_prompt, converted_tools, self._convert_messages(messages)
            )
            # 统一思考开关（跨协议同名）：显式声明开 → thinking enabled +
            # 预算（anthropic 思考本身默认关，省略字段即不开）
            _q_think = getattr(getattr(self, "quirks", None), "thinking", None)
            if _q_think is True and thinking is None:
                thinking = True
            kwargs: dict[str, Any] = {
                "model": self.model,
                "messages": converted_messages,
                "max_tokens": max_tokens or self.default_max_tokens,
                "temperature": temperature,
            }
            if system_kwarg:
                kwargs["system"] = system_kwarg
            if top_p is not None:
                kwargs["top_p"] = top_p
            if converted_tools:
                kwargs["tools"] = converted_tools
                converted_choice = self._convert_tool_choice(tool_choice)
                if converted_choice:
                    kwargs["tool_choice"] = converted_choice
            thinking_obj = self._resolve_thinking_value(thinking, max_tokens)
            if thinking_obj:
                kwargs["thinking"] = thinking_obj

            state = {"active_tools": {}, "usage": None, "finish_reason": "stop"}
            async for out in self._iter_tool_stream_events(kwargs, state):
                yield out

            yield ToolStreamEvent(
                type="done", usage=state["usage"], finish_reason=state["finish_reason"],
            )

    async def generate_text_structured(
        self,
        prompt: str | list,
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        response_format: dict[str, Any] | None = None,
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> LLMResponse:
        """非流式结构化生成：thinking 块提取为 reasoning 字段。

        thinking/stop/seed: 语义同 generate_text（规则 R2/R3）。
        """
        async with self._get_semaphore():
            system_prompt, messages = self._build_messages(prompt)
            temperature = self._g("temperature", temperature)
            if temperature is None:
                temperature = 0.7
            top_p = self._g("top_p", top_p)
            if top_p is None:
                top_p = 0.8
            stop = self._g("stop", stop)
            seed = self._g("seed", seed)
            # 统一思考开关（跨协议同名）：显式声明开 → thinking enabled +
            # 预算（anthropic 思考本身默认关，省略字段即不开）
            _q_think = getattr(getattr(self, "quirks", None), "thinking", None)
            if _q_think is True and thinking is None:
                thinking = True
            kwargs: dict[str, Any] = {
                "model": self.model,
                "messages": self._convert_messages(messages),
                "max_tokens": max_tokens or self.default_max_tokens,
                "temperature": temperature,
            }
            if system_prompt:
                kwargs["system"] = system_prompt
            if top_p is not None:
                kwargs["top_p"] = top_p
            if stop:
                kwargs["stop_sequences"] = [stop] if isinstance(stop, str) else list(stop)
            thinking_obj = self._resolve_thinking_value(thinking, max_tokens)
            if thinking_obj:
                kwargs["thinking"] = thinking_obj

            self._apply_snapshot_body(kwargs)
            # 统一采样候选数（跨协议同名）：调用显式 > 快照声明
            _top_k = getattr(getattr(self, "quirks", None), "top_k", None)
            if _top_k is not None and "top_k" not in kwargs:
                kwargs["top_k"] = _top_k
            try:
                response = await self.client.messages.create(**kwargs)
            except Exception as e:
                raise translate_provider_error(e, model=self.model) from e

            text_parts: list[str] = []
            reasoning_parts: list[str] = []
            for block in response.content:
                block_type = getattr(block, "type", None)
                if block_type == "text":
                    text_parts.append(block.text)
                elif block_type == "thinking":
                    reasoning_parts.append(getattr(block, "thinking", ""))
            usage = None
            if getattr(response, "usage", None):
                usage = {
                    "input_tokens": response.usage.input_tokens,
                    "output_tokens": response.usage.output_tokens,
                    "total_tokens": response.usage.input_tokens + response.usage.output_tokens,
                }
            return LLMResponse(
                content="".join(text_parts),
                reasoning="".join(reasoning_parts) or None,
                usage=usage,
                finish_reason=self._map_stop_reason(getattr(response, "stop_reason", None)),
            )

    async def generate_text_stream_structured(
        self,
        prompt: str | list,
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        thinking: bool | str | None = None,
        stop: list[str] | str | None = None,
        seed: int | None = None,
    ) -> AsyncGenerator[StreamChunk, None]:
        """流式结构化生成：thinking_delta→reasoning 块、text_delta→content 块。

        thinking/stop/seed: 语义同 generate_text（规则 R2/R3）。
        """
        async with self._get_semaphore():
            system_prompt, messages = self._build_messages(prompt)
            temperature = self._g("temperature", temperature)
            if temperature is None:
                temperature = 0.7
            top_p = self._g("top_p", top_p)
            if top_p is None:
                top_p = 0.8
            stop = self._g("stop", stop)
            seed = self._g("seed", seed)
            # 统一思考开关（跨协议同名）：显式声明开 → thinking enabled +
            # 预算（anthropic 思考本身默认关，省略字段即不开）
            _q_think = getattr(getattr(self, "quirks", None), "thinking", None)
            if _q_think is True and thinking is None:
                thinking = True
            kwargs: dict[str, Any] = {
                "model": self.model,
                "messages": self._convert_messages(messages),
                "max_tokens": max_tokens or self.default_max_tokens,
                "temperature": temperature,
            }
            if system_prompt:
                kwargs["system"] = system_prompt
            if top_p is not None:
                kwargs["top_p"] = top_p
            if stop:
                kwargs["stop_sequences"] = [stop] if isinstance(stop, str) else list(stop)
            thinking_obj = self._resolve_thinking_value(thinking, max_tokens)
            if thinking_obj:
                kwargs["thinking"] = thinking_obj

            try:
                async with self.client.messages.stream(**kwargs) as stream:
                    async for event in stream:
                        if event.type != "content_block_delta":
                            continue
                        delta = event.delta
                        delta_type = getattr(delta, "type", None)
                        if delta_type == "text_delta":
                            yield StreamChunk(type="content", text=delta.text)
                        elif delta_type == "thinking_delta":
                            yield StreamChunk(type="reasoning", text=delta.thinking)
                    # message_delta 事件携带最终 stop_reason；不产出 finish 帧
                    # 时截断语义（max_tokens→length）会在下游被兜底成 stop
                    final_message = getattr(stream, "get_final_message", None)
                    if final_message is not None:
                        # get_final_message 是协程函数（anthropic SDK），漏 await
                        # 只拿到协程对象 → stop_reason 恒 None，截断语义丢失
                        final = await final_message()
                        stop_reason = getattr(final, "stop_reason", None)
                    else:
                        stop_reason = None
                    yield StreamChunk(
                        type="finish", text="",
                        finish_reason=self._map_stop_reason(stop_reason),
                    )
            except Exception as e:
                raise translate_provider_error(e, model=self.model) from e

    async def close(self) -> None:
        """关闭 Anthropic 客户端连接"""
        await self.client.close()
