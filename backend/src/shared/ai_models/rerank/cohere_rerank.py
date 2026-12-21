"""Cohere Schema Rerank 客户端：适配 /rerank 事实标准端点（SiliconFlow/智谱/Jina/Cohere 等；OpenAI 官方无 Rerank API）。

协议名 cohere：/rerank 的请求/响应 schema 由 Cohere 定义，是行业事实标准，
各家实现的是 Cohere 兼容端点而非 OpenAI 端点。
"""

from typing import Any

import httpx
from novamind.shared.ai_models.base_model import BaseRerank, InstanceRetryStop
from novamind.shared.ai_models.base_model import BaseRerank
from novamind.shared.ai_models.errors import ModelProviderError, translate_provider_error
from novamind.shared.logging import get_logger
from tenacity import (
    retry,
    retry_if_exception_type,
    wait_exponential,
)

logger = get_logger(__name__)


class CompatibleRerankClient(BaseRerank):
    """
    通用 Rerank 客户端（Cohere Schema）

    注意：OpenAI 官方不提供 Rerank API，/rerank 端点的请求/响应 schema 由
    Cohere 定义并被行业广泛采用（事实标准），此客户端调用各家的 Cohere 兼容
    端点（硅基流动、智谱 AI、阿里云 DashScope 等）。

    API 格式: POST {base_url}{endpoint}
    端点按 base_url 自动选择：
      - DashScope 原生（base_url 含 dashscope.aliyuncs.com 且不含 compatible-mode/compatible-api）：
        endpoint /rerank/text-rerank/text-rerank，请求体嵌套
        {"model", "input": {"query", "documents"}, "parameters": {"top_n", ...}}
      - DashScope 兼容（base_url 含 compatible-api 或 compatible-mode）：endpoint /reranks，请求体扁平
      - 其它兼容服务商（硅基流动、智谱等）：endpoint /rerank，请求体扁平

    请求体（扁平）: {"model", "query", "documents", "top_n"}
    响应体（标准格式）: {"results": [{"index": int, "relevance_score": float}, ...]}
    响应体（阿里云格式）: {"output": {"results": [{"index": int, "relevance_score": float}, ...]}}
    """

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "",
        model_name: str = "",
        timeout: int = 30,
        max_retries: int = 3,
        max_concurrent: int = 5,
        endpoint: str = "",
        **kwargs,
    ):
        """
        初始化 Cohere Schema Rerank 客户端

        Args:
            api_key: API 密钥
            base_url: API 基础 URL
            model_name: 模型名称
            timeout: 超时时间（秒）
            max_retries: 最大重试次数
            max_concurrent: 最大并发数
            endpoint: 端点路径。留空则按 base_url 自动选择：
                DashScope 原生（base_url 含 dashscope.aliyuncs.com 但不含
                ``compatible-api``/``compatible-mode``）用 ``/rerank/text-rerank/text-rerank``，
                base_url 配成 ``https://dashscope.aliyuncs.com/api/v1/services``，
                请求体用嵌套 ``{model, input:{query,documents}, parameters:{top_n}}``；
                DashScope 兼容（base_url 含 ``compatible-api`` 或用户误抄的
                ``compatible-mode``）用 ``/reranks``，
                base_url 配成 ``https://dashscope.aliyuncs.com/compatible-api/v1``，
                请求体扁平，与其它兼容服务商一致；
                其它兼容服务商（硅基流动、智谱等）用默认 ``/rerank``。
        """
        super().__init__(
            api_key=api_key,
            base_url=base_url.rstrip("/"),
            model_name=model_name,
            timeout=timeout,
            max_retries=max_retries,
            max_concurrent=max_concurrent,
        )
        is_dashscope = bool(base_url) and "dashscope.aliyuncs.com" in base_url
        # DashScope 域名下的 OpenAI 兼容路径（compatible-mode = LLM/embedding 用的
        # /compatible-mode/v1，compatible-api = rerank 扁平端点用的）都不是原生端点；
        # 只排除 compatible-api 会把用户照抄 compatible-mode 的 rerank 配置拼成
        # /compatible-mode/v1/rerank/text-rerank/text-rerank 恒 404。
        is_dashscope_compatible = is_dashscope and (
            "compatible-api" in base_url or "compatible-mode" in base_url
        )
        # 原生 DashScope rerank：嵌套 body、端点 /rerank/text-rerank/text-rerank
        # （已用 qwen3-vl-rerank 实测 200 验证路径与 body 格式）。
        self._is_dashscope_native = is_dashscope and not is_dashscope_compatible
        if endpoint:
            self.endpoint = endpoint
        elif self._is_dashscope_native:
            self.endpoint = "/rerank/text-rerank/text-rerank"
        elif is_dashscope:
            # DashScope OpenAI 兼容 rerank：端点 /reranks，请求体扁平。
            self.endpoint = "/reranks"
        else:
            self.endpoint = "/rerank"

    @retry(
        stop=InstanceRetryStop(),
        wait=wait_exponential(min=1, max=10),
        retry=retry_if_exception_type((httpx.ConnectError, httpx.TimeoutException, ConnectionError, TimeoutError)),
        reraise=True,
    )
    async def rerank(
        self,
        query: str,
        documents: list[str],
        top_k: int = 3,
    ) -> list[dict[str, Any]]:
        """
        对文档列表进行重排序

        Args:
            query: 查询文本
            documents: 待排序的文档文本列表
            top_k: 返回前 K 个结果

        Returns:
            [{"index": int, "relevance_score": float}, ...]

        Raises:
            ModelProviderError: HTTP 错误、响应 schema 漂移（缺 results/空结果/
                条目缺字段）经翻译后抛出——空结果必须走异常通道让调用方降级，
                静默返回 [] 会把一次本有结果的检索清空（审计 M-19）。
        """
        try:
            async with self._get_semaphore():
                client = await self._get_http_client()

                headers = {"Content-Type": "application/json"}
                if self.api_key:
                    headers["Authorization"] = f"Bearer {self.api_key}"

                if self._is_dashscope_native:
                    # DashScope 原生 rerank：嵌套 input/parameters 格式
                    # （qwen3-vl-rerank 等模型走该端点，已实测 200）。
                    payload = {
                        "model": self.model,
                        "input": {"query": query, "documents": documents},
                        "parameters": {"top_n": top_k, "return_documents": False},
                    }
                else:
                    # 标准 /rerank 兼容格式（硅基流动、智谱、DashScope 兼容 API）
                    payload = {
                        "model": self.model,
                        "query": query,
                        "documents": documents,
                        "top_n": top_k,
                    }

                response = await client.post(
                    f"{self.base_url}{self.endpoint}",
                    headers=headers,
                    json=payload,
                )

                response.raise_for_status()
                result = response.json()

                # 兼容两种响应格式：
                # 标准格式: {"results": [...]}
                # 阿里云格式: {"output": {"results": [...]}}
                results_data = result.get("results", None)
                if results_data is None:
                    output = result.get("output", {})
                    results_data = output.get("results", [])

                if not results_data:
                    raise ValueError(
                        f"Rerank 服务返回空结果或缺 results 字段（model={self.model}），"
                        "疑似响应 schema 漂移"
                    )

                rerank_results = []
                for item in results_data:
                    index, score = item.get("index"), item.get("relevance_score")
                    if index is None or score is None:
                        raise ValueError(f"Rerank 响应条目缺 index/relevance_score 字段: {item!r}")
                    rerank_results.append({
                        "index": index,
                        "relevance_score": score,
                    })

                # 服务商无视 top_n 时本地截断兜底（防超量结果放大下游开销）
                rerank_results = rerank_results[:top_k]

                logger.debug(
                    "Cohere Rerank 完成",
                    model=self.model,
                    endpoint=self.endpoint,
                    input_count=len(documents),
                    output_count=len(rerank_results),
                )

                return rerank_results
        except ModelProviderError:
            raise
        except httpx.HTTPError as e:
            # 纯网络错误（ConnectError/TimeoutException）经 translate 原样透传，
            # @retry 仍可命中重试；HTTP 状态错误翻译为带状态码的统一异常
            raise translate_provider_error(e, model=self.model) from e
        except ValueError as e:
            raise ModelProviderError(str(e), model=self.model) from e
