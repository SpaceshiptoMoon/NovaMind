"""M-12 回归：max_concurrent 构造层不变量——非法值兜底 1，连接槽同源兜底。

历史：`"max_concurrent": 0` 直达 asyncio.Semaphore(0)——六条客户端线首步
`async with self._get_semaphore()` 计数 0 永久等待、零请求零日志；openai 两线
另有 `max_connections=max_concurrent*2` 用原始局部参数构造连接槽，Semaphore
兜到 1 后请求仍等不到槽、挂起依旧（复核修正：两处改用兜底后的实例字段）。
"""
import asyncio

import pytest
from novamind.shared.ai_models.base_model import (
    BaseEmbedding,
    BaseLLM,
    BaseRerank,
    _sanitize_max_concurrent,
)
from novamind.shared.ai_models.embedding.openai_compatible import OpenAICompatibleEmbedding
from novamind.shared.ai_models.llm.openai_compatible import OpenAICompatibleLLM


class _DummyLLM(BaseLLM):
    """最小具体化子类（仅用于测基类构造不变量）。"""

    async def generate_text(self, prompt, **kwargs):
        return ""

    async def generate_text_stream(self, prompt, **kwargs):
        yield ""


class _DummyEmbedding(BaseEmbedding):
    """最小具体化子类。"""

    async def generate_embedding(self, text):
        return []

    async def generate_embeddings_batch(self, texts, batch_size=None):
        return [[] for _ in texts]


class _DummyRerank(BaseRerank):
    """最小具体化子类。"""

    async def rerank(self, query, documents, top_k=3):
        return []


def test_sanitize_max_concurrent_passthrough():
    """正例：合法正整数原样保留。"""
    assert _sanitize_max_concurrent(8) == 8
    assert _sanitize_max_concurrent(1) == 1


@pytest.mark.parametrize("bad", [0, -3, None, True, "8", 1.5])
def test_sanitize_max_concurrent_falls_back_to_one(bad):
    """反例：0/负数/None/bool/非 int 一律兜底 1（Semaphore 合法域）。"""
    assert _sanitize_max_concurrent(bad) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [0, -3, None, True])
async def test_semaphore_value_floors_at_one_and_usable(bad):
    """反例（端到端）：非法值 → 信号量计数 1 且 async with 能正常进出（不挂起）。"""
    client = _DummyLLM(api_key="k", base_url="u", model_name="m", max_concurrent=bad)
    sem = client._get_semaphore()
    assert sem._value == 1
    # 能在有限时间内 acquire/release（0 计数信号量会在此永久挂起）
    await asyncio.wait_for(sem.acquire(), timeout=2.0)
    sem.release()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cls", [_DummyLLM, _DummyEmbedding, _DummyRerank], ids=["llm", "embedding", "rerank"]
)
async def test_three_base_classes_share_invariant(cls):
    """正例（三基类统一）：8 → 信号量计数 8；0 → 兜底 1。"""
    good = cls(api_key="k", base_url="u", model_name="m", max_concurrent=8)
    assert good._get_semaphore()._value == 8
    bad = cls(api_key="k", base_url="u", model_name="m", max_concurrent=0)
    assert bad._get_semaphore()._value == 1


@pytest.mark.asyncio
async def test_openai_llm_max_connections_derived_from_sanitized_field():
    """复核修正：连接槽用兜底后实例字段——0 → 槽 2（不再 Limits(0) 挂死）。"""
    client = OpenAICompatibleLLM(
        api_key="k", base_url="http://t", model_name="m", max_concurrent=0,
    )
    assert client._max_concurrent == 1
    pool = client.client._client._transport._pool
    assert pool._max_connections == 2
    await client.close()


@pytest.mark.asyncio
async def test_openai_embedding_max_connections_derived_from_sanitized_field():
    """正例：正常值仍按 max_concurrent*2 放大连接槽（8 → 16）。"""
    client = OpenAICompatibleEmbedding(
        api_key="k", base_url="http://t", model_name="m", max_concurrent=8,
    )
    pool = client.client._client._transport._pool
    assert pool._max_connections == 16
    await client.close()
