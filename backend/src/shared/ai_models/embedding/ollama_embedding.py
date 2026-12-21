"""
Ollama 原生 Embedding 客户端

使用 Ollama 原生 /api/embed 端点，支持单条和批量文本向量化。
"""


import httpx
from novamind.shared.ai_models.base_model import BaseEmbedding
from novamind.shared.ai_models.constants import OLLAMA_DEFAULT_BASE_URL
from novamind.shared.logging import get_logger
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = get_logger(__name__)


class OllamaEmbedding(BaseEmbedding):
    """
    Ollama 原生 Embedding 客户端

    通过 Ollama 原生 API (/api/embed) 进行文本向量化。
    默认 base_url: http://localhost:11434
    """

    def __init__(
        self,
        api_key: str = "",
        base_url: str = OLLAMA_DEFAULT_BASE_URL,
        model_name: str = "nomic-embed-text",
        expected_dimension: int | None = None,
        timeout: int = 60,
        max_retries: int = 3,
        max_concurrent: int = 5,
        batch_size: int = 20,
        **kwargs,
    ):
        """
        初始化 Ollama Embedding 客户端

        Args:
            api_key: API 密钥（Ollama 本地部署通常为空）
            base_url: Ollama 服务地址
            model_name: 模型名称
            expected_dimension: 期望的向量维度
            timeout: API 调用超时（秒）
            max_retries: 最大重试次数
            max_concurrent: 最大并发数
            batch_size: 批处理大小（与 openai 线同语义：方法传 None 时回退此值）
        """
        super().__init__(
            api_key=api_key,
            base_url=base_url.rstrip("/"),
            model_name=model_name,
            expected_dimension=expected_dimension,
            timeout=timeout,
            max_retries=max_retries,
            max_concurrent=max_concurrent,
        )
        self.batch_size = batch_size
        self._http_client: httpx.AsyncClient | None = None

    async def _get_http_client(self) -> httpx.AsyncClient:
        """获取 HTTP 客户端（延迟初始化，带锁保护）"""
        async with self._get_lock():
            if self._http_client is None:
                self._http_client = httpx.AsyncClient(
                    timeout=httpx.Timeout(self.timeout, connect=10.0),
                    limits=httpx.Limits(max_connections=10),
                )
        return self._http_client

    def _validate_dimension(self, embedding: list[float]) -> None:
        """验证向量维度"""
        if self.expected_dimension is not None:
            actual_dim = len(embedding)
            if actual_dim != self.expected_dimension:
                logger.error(
                    "向量维度验证失败",
                    expected=self.expected_dimension,
                    actual=actual_dim,
                    model=self.model,
                )
                raise ValueError(
                    f"向量维度不匹配: 期望 {self.expected_dimension} 维, 实际 {actual_dim} 维"
                )

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type((httpx.ConnectError, httpx.TimeoutException, ConnectionError, TimeoutError, OSError)),
        reraise=True,
    )
    async def _embed(self, texts: list[str]) -> list[list[float]]:
        """
        调用 Ollama /api/embed 端点

        Args:
            texts: 输入文本列表

        Returns:
            嵌入向量列表
        """
        async with self._get_semaphore():
            client = await self._get_http_client()

            response = await client.post(
                f"{self.base_url}/api/embed",
                json={
                    "model": self.model,
                    "input": texts,
                },
            )
            response.raise_for_status()
            result = response.json()

            # Ollama 响应格式: {"embeddings": [[...], [...], ...]}
            embeddings = result.get("embeddings", [])

            # /api/embed 按输入列表逐条返回：数量漂移说明服务端 schema 异常，
            # 静默吞掉会让整篇文档分块缺向量入库且无告警（audit L-14）。
            if len(embeddings) != len(texts):
                raise ValueError(
                    f"Ollama Embedding 返回数量与输入不符: "
                    f"输入 {len(texts)} 条, 返回 {len(embeddings)} 条"
                )

            for emb in embeddings:
                self._validate_dimension(emb)

            logger.debug(
                "Ollama Embedding 完成",
                model=self.model,
                input_count=len(texts),
                output_count=len(embeddings),
            )

            return embeddings

    async def generate_embedding(self, text: str) -> list[float]:
        """
        生成单个文本的嵌入向量

        Args:
            text: 输入文本

        Returns:
            嵌入向量
        """
        embeddings = await self._embed([text])
        return embeddings[0]

    async def generate_embeddings_batch(
        self, texts: list[str], batch_size: int | None = None
    ) -> list[list[float]]:
        """
        批量生成文本的嵌入向量

        Ollama 原生支持列表输入，按 batch_size 分批调用。batch_size 为 None
        时使用构造器配置的 self.batch_size（与 openai 线签名语义一致，
        履行基类抽象方法契约，显式传 None 不再 TypeError）。

        Args:
            texts: 输入文本列表
            batch_size: 批次大小；None 用构造器配置的批次大小

        Returns:
            嵌入向量列表

        Raises:
            ValueError: 服务端返回向量数量与输入条数不符（含空返回）。
        """
        if not texts:
            return []

        effective_batch_size = batch_size or self.batch_size
        all_embeddings = []
        for i in range(0, len(texts), effective_batch_size):
            batch = texts[i : i + effective_batch_size]
            embeddings = await self._embed(batch)
            all_embeddings.extend(embeddings)

        return all_embeddings

    async def close(self) -> None:
        """关闭 HTTP 客户端"""
        if self._http_client:
            await self._http_client.aclose()
            self._http_client = None
