"""
OpenAI 兼容 Embedding 客户端

基于 OpenAI SDK，覆盖所有兼容 OpenAI API 的服务商：
OpenAI、智谱 AI、阿里云 DashScope、硅基流动等
"""

import asyncio
import traceback

import httpx
import openai
from openai import AsyncOpenAI

# openai SDK 会把底层 httpx 异常包装为自有类型（如超时 → APITimeoutError），
# tenacity 重试名单必须包含这些包装类型，否则超时/连接错误会直接穿透重试。
try:
    from openai import APIConnectionError, APITimeoutError, RateLimitError

    OPENAI_RETRY_EXCEPTIONS: tuple[type[Exception], ...] = (
        APIConnectionError,
        APITimeoutError,
        RateLimitError,
    )
except ImportError:  # pragma: no cover - openai 未安装时降级
    OPENAI_RETRY_EXCEPTIONS = ()
import re

from novamind.shared.ai_models.base_model import (
    BaseEmbedding,
    InstanceRetryStop,
    build_openai_http_client,
)
from novamind.shared.logging import get_logger
from tenacity import (
    retry,
    retry_if_exception_type,
    wait_exponential,
)

logger = get_logger(__name__)

# 服务商对单批条数的硬限制报错（如 DashScope: "batch size is invalid, it should
# not be larger than 20"）。对这类确定性 400 重试无意义，必须自适应缩小批次重发。
_BATCH_LIMIT_PATTERNS = (
    re.compile(r"batch size is invalid", re.IGNORECASE),
    re.compile(r"batch.{0,20}(too|exceed|larger than)", re.IGNORECASE),
    re.compile(r"(too many|maximum).{0,20}input", re.IGNORECASE),
)


def _parse_batch_limit_error(error_text: str) -> int | None:
    """从批量超限报错文本中解析服务商允许的最大批条数；解析不出返回 None。

    示例：DashScope 报 "it should not be larger than 20" → 返回 20。
    """
    m = re.search(r"larger than\s+(\d+)", error_text, re.IGNORECASE) or re.search(
        r"maximum[^0-9]{0,20}(\d+)", error_text, re.IGNORECASE
    )
    return int(m.group(1)) if m else None


def sanitize_text_for_embedding(text: str) -> str:
    """清洗文本中的乱码/控制字符后再送 embedding 服务商。

    背景（doc 574，2026-09-07）：DeepDoc 解析 PDF 数学公式时会把方程组大括号等
    排版符号编码到 PUA 私用区（如 U+F8F1-F8F4），并在分块中残留 NUL、C0 控制
    字符、孤立 （431 块中 75 块含异类字符）。曾据此怀疑控制/PUA 字符导致
    DashScope embedding 请求 60s 读超时，该假设已被对照实验证伪：清洗后同批请求
    在后端进程内依旧超时，而相同内容、相同客户端构造在独立进程（含本地代理
    路径）全部 <2s 成功——差异在后端进程自身状态，与文本内容无关。清洗仍保留
    为防御措施，避免控制字符进入向量/索引污染下游检索。

    清洗范围对齐 DeepDoc _is_garbled_char（pdf.py:158-174）乱码标准：
    - \r\n 与孤立 \r 统一归为 \n（保留换行语义）
    - \n、\t 保留（换行/缩进语义）
    - 其余 C0 控制字符、DEL、C1（0x80-0x9F）、孤立代理段、U+FFFD 替换符、
      PUA（0xE000-0xF8FF、0xF0000-0x10FFFF）替换为空格
    """
    if not text:
        return text
    chars: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        code = ord(ch)
        if ch == "\r":
            # \r\n 折叠为 \n，孤立 \r 同样归一为 \n
            if i + 1 < n and text[i + 1] == "\n":
                i += 1
            chars.append("\n")
        elif code in (0x09, 0x0A):  # \t \n 保留
            chars.append(ch)
        elif (
            code < 0x20                                  # C0 控制字符
            or code == 0x7F                              # DEL
            or 0x80 <= code <= 0x9F                      # C1 控制字符
            or 0xD800 <= code <= 0xDFFF                  # 孤立代理段
            or code == 0xFFFD                            # 替换符
            or 0xE000 <= code <= 0xF8FF                  # PUA 平面0
            or 0xF0000 <= code <= 0x10FFFF               # PUA 平面15-16
        ):
            chars.append(" ")
        else:
            chars.append(ch)
        i += 1
    return "".join(chars)


class EmbeddingDimensionError(Exception):
    """向量维度不匹配错误"""

    def __init__(self, expected: int, actual: int, model: str):
        """记录期望维度、实际维度与模型名，并生成用户可读的错误消息。"""
        self.expected = expected
        self.actual = actual
        self.model = model
        super().__init__(
            f"向量维度不匹配: 模型 {model} 期望 {expected} 维, 实际 {actual} 维"
        )


class OpenAICompatibleEmbedding(BaseEmbedding):
    """
    OpenAI 兼容 Embedding 客户端

    通过配置不同的 api_key / base_url / model_name 适配各种 OpenAI 兼容服务商。
    """

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model_name: str,
        expected_dimension: int | None = None,
        timeout: int = 60,
        max_retries: int = 3,
        max_concurrent: int = 5,
        batch_size: int = 32,
        normalize: bool = True,
        **kwargs,
    ):
        """
        初始化 OpenAI 兼容 Embedding 客户端

        Args:
            api_key: API 密钥
            base_url: API 基础 URL
            model_name: 嵌入模型名称
            expected_dimension: 期望的向量维度（用于验证，可选）
            timeout: API 调用超时（秒）
            max_retries: 最大重试次数
            max_concurrent: 最大并发调用数
            batch_size: 批处理大小
            normalize: 是否归一化向量
        """
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            expected_dimension=expected_dimension,
            timeout=timeout,
            max_retries=max_retries,
            max_concurrent=max_concurrent,
        )
        self.batch_size = batch_size
        self.normalize = normalize
        # 归一化开关改变返回向量（进缓存签名，隔离同模型不同归一化配置）
        self._cache_sig_extra["normalize"] = normalize
        # 服务商批量上限的学习值（取历史最小，保守安全——部分服务商上限随请求
        # token 数浮动，如 DashScope 同一模型观测到 20 与 25 两个值）。
        self._learned_batch_limit: int | None = None

        # 连接槽必须用兜底后的实例字段而非原始参数：max_concurrent=0 时
        # Semaphore 已兜到 1，若此处仍按 0 构造 Limits(max_connections=0)，
        # 请求永远等不到连接槽、挂起依旧（复核修正）。
        max_connections = self._max_concurrent * 2
        assert max_connections >= 2  # _sanitize_max_concurrent 保证 >= 1，结构上恒真
        http_client = build_openai_http_client(
            timeout=timeout,
            max_connections=max_connections,
        )
        self.client = AsyncOpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            http_client=http_client,
            timeout=httpx.Timeout(timeout, connect=10.0),
            # 重试统一交给外层 tenacity（名单含 openai 包装异常）；
            # SDK 内部再重试会与 tenacity 相乘（3×3=9 次 HTTP × timeout，
            # doc 574 实测单批最长挂 12 分钟）。与 LLM 客户端语义对齐。
            max_retries=0,
        )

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
                raise EmbeddingDimensionError(
                    expected=self.expected_dimension,
                    actual=actual_dim,
                    model=self.model,
                )

    @retry(
        stop=InstanceRetryStop(),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(
            (httpx.ConnectError, httpx.TimeoutException, ConnectionError, TimeoutError, OSError)
            + OPENAI_RETRY_EXCEPTIONS
        ),
        reraise=True,
    )
    async def generate_embedding(self, text: str) -> list[float]:
        """生成单个文本的嵌入向量（带重试和并发控制）。

        Args:
            text: 待嵌入文本；发送前经乱码清洗（控制/PUA 字符）。

        Returns:
            嵌入向量（浮点列表）。

        Raises:
            EmbeddingDimensionError: 返回向量维度与构造器期望维度不一致。
        """
        async with self._get_semaphore():
            try:
                response = await self.client.embeddings.create(
                    model=self.model,
                    input=sanitize_text_for_embedding(text),
                )
                embedding = response.data[0].embedding
                self._validate_dimension(embedding)
                return embedding
            except Exception as e:
                logger.error(
                    "Embedding 请求失败",
                    model=self.model,
                    base_url=self.base_url,
                    error=str(e),
                    traceback=traceback.format_exc(),
                )
                raise

    async def generate_embeddings_batch(
        self, texts: list[str], batch_size: int | None = None
    ) -> list[list[float]]:
        """批次生成文本嵌入向量（两阶段：首批探针学上限，其余批间并发）。

        batch_size 为 None 时使用构造器配置的 self.batch_size，
        避免方法默认值（10）与构造器默认值（32）语义脱节。

        并发模型（两阶段）：
        1. **首批串行探测**：首批批内消化批量条数超限类 400（自适应缩批重发，
           不重试原批次——确定性参数错误重试同样失败），学到的服务商上限写入
           _learned_batch_limit——一次 400 摊薄全部后续批次的成本；
        2. **其余批次并发**：按已学上限预切固定边界，asyncio.gather 并发执行
           （在飞请求数由 max_concurrent 信号量兜底），各批保留批内缩批兜底。
           任一批非上限类错误直接抛出——文档级失败语义不变。结果按输入顺序
           拼接（gather 保序）。
        """
        if not texts:
            return []

        effective_batch_size = batch_size or self.batch_size
        # 历史学到的上限优先（跨调用/跨文档复用，避免每文档重复付一次 400）
        if self._learned_batch_limit is not None:
            effective_batch_size = min(effective_batch_size, self._learned_batch_limit)

        async def _consume_range(cursor: int, end: int, size: int, *, stop_on_shrink: bool = False) -> tuple[list[list[float]], int]:
            """消费 [cursor, end) 区间：上限类 400 批内自适应缩批重发。

            返回 (embeddings, 消费游标)——游标是下一未消费文本的下标。探针
            stop_on_shrink=True 时缩批后停止，游标可能 < end（剩余交还调用方
            按新学到的上限重新切分）；并发阶段各批耗尽自身切片，游标 == end。
            """
            local_limit = size
            out: list[list[float]] = []
            shrunk = False
            while cursor < end:
                batch_texts = texts[cursor : min(cursor + local_limit, end)]
                try:
                    batch_embeddings = await self._generate_batch(batch_texts)
                except openai.BadRequestError as e:
                    limit = self._batch_limit_from_error(e)
                    if limit is None or limit >= local_limit or limit < 1:
                        raise
                    logger.warning(
                        "批量条数超过服务商上限，自适应缩小批次",
                        model=self.model,
                        old_batch_size=local_limit,
                        new_batch_size=limit,
                        error=str(e),
                    )
                    local_limit = limit
                    self._learned_batch_limit = (
                        limit
                        if self._learned_batch_limit is None
                        else min(self._learned_batch_limit, limit)
                    )
                    shrunk = True
                    continue
                out.extend(batch_embeddings)
                cursor += len(batch_texts)
                if shrunk and stop_on_shrink:
                    break
            return out, cursor

        # 阶段一：首批串行探针（学上限；缩批后立即停，剩余交还阶段二按新上限切分）
        first_end = min(effective_batch_size, len(texts))
        embeddings, probe_cursor = await _consume_range(
            0, first_end, effective_batch_size, stop_on_shrink=True
        )

        # 阶段二：其余文本按已学上限预切，批间并发。起点 = 探针实际消费游标
        # （缩批路径下 < first_end，旧窗口边界内的未消费文本从这里补齐）
        learned = self._learned_batch_limit or effective_batch_size
        rest_tasks = [
            _consume_range(start, min(start + learned, len(texts)), learned)
            for start in range(probe_cursor, len(texts), learned)
        ]
        if rest_tasks:
            rest_results = await asyncio.gather(*rest_tasks)
            # rest_results 每项是 (embeddings, cursor) 元组——展平只取嵌入列表
            embeddings.extend(
                emb for batch_out, _ in rest_results for emb in batch_out
            )
        return embeddings

    @staticmethod
    def _batch_limit_from_error(e: Exception) -> int | None:
        """识别批量条数超限类 400，并解析服务商允许的最大条数；非此类错误返回 None。"""
        text = str(e)
        if not any(p.search(text) for p in _BATCH_LIMIT_PATTERNS):
            return None
        return _parse_batch_limit_error(text)

    @retry(
        stop=InstanceRetryStop(),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type(
            (httpx.ConnectError, httpx.TimeoutException, ConnectionError, TimeoutError, OSError)
            + OPENAI_RETRY_EXCEPTIONS
        ),
        reraise=True,
    )
    async def _generate_batch(self, batch_texts: list[str]) -> list[list[float]]:
        """单批次生成嵌入向量（带重试和并发控制）"""
        async with self._get_semaphore():
            try:
                response = await self.client.embeddings.create(
                    model=self.model,
                    # 控制/PUA 等乱码字符会使部分服务商（DashScope）请求无限挂起，
                    # 发送前必须清洗（doc 574 根因，对齐 DeepDoc 乱码标准）
                    input=[sanitize_text_for_embedding(t) for t in batch_texts],
                )
                batch_embeddings = [data.embedding for data in response.data]
                # schema 合法的空数组/数量漂移必须显式失败：静默返回 [] 会让整篇
                # 文档分块缺向量入库且无告警（audit L-14，与 ollama 线同款校验）。
                if len(batch_embeddings) != len(batch_texts):
                    raise ValueError(
                        f"Embedding 返回数量与输入不符: "
                        f"输入 {len(batch_texts)} 条, 返回 {len(batch_embeddings)} 条"
                    )
                for embedding in batch_embeddings:
                    self._validate_dimension(embedding)
                return batch_embeddings
            except Exception as e:
                # 批量条数超限类 400 会被上层 generate_embeddings_batch 自适应缩批
                # 恢复，不是故障——降为 info 轻量记录，避免误导排障（error 级 +
                # 全堆栈仅保留给真正无法恢复的失败）。
                if self._batch_limit_from_error(e) is not None:
                    logger.info(
                        "批量条数超限，将由自适应缩批处理",
                        model=self.model,
                        base_url=self.base_url,
                        batch_size=len(batch_texts),
                        error=str(e),
                    )
                else:
                    logger.error(
                        "批量 Embedding 请求失败",
                        model=self.model,
                        base_url=self.base_url,
                        batch_size=len(batch_texts),
                        error=str(e),
                        traceback=traceback.format_exc(),
                    )
                raise

    async def embed_batch(self, texts: list[str], batch_size: int | None = None) -> list[list[float]]:
        """批量生成嵌入向量（generate_embeddings_batch 的别名）。

        Args:
            texts: 待嵌入文本列表。
            batch_size: 每批条数；None 用构造器配置的批次大小。

        Returns:
            与输入顺序一一对应的嵌入向量列表。
        """
        return await self.generate_embeddings_batch(texts, batch_size)

    async def generate_embeddings_from_dict_list(
        self, text_dicts: list[dict], text_key: str = "text", batch_size: int | None = None
    ) -> list[dict]:
        """从字典列表生成嵌入向量，保留原始字典结构。

        Args:
            text_dicts: 携带待嵌入文本的字典列表。
            text_key: 取文本的字段名（默认 text）；缺该字段的字典原样保留、不生成向量。
            batch_size: 每批条数；None 用构造器配置的批次大小。

        Returns:
            逐项复制输入字典，并在含 text_key 的项上追加 embedding 字段的新列表。
        """
        if not text_dicts:
            return []

        texts = [item[text_key] for item in text_dicts if text_key in item]
        embeddings = await self.generate_embeddings_batch(texts, batch_size)

        result = []
        emb_idx = 0
        for item in text_dicts:
            item_copy = item.copy()
            if text_key in item:
                item_copy["embedding"] = embeddings[emb_idx]
                emb_idx += 1
            result.append(item_copy)

        return result

    async def close(self) -> None:
        """关闭 OpenAI 客户端连接"""
        await self.client.close()
