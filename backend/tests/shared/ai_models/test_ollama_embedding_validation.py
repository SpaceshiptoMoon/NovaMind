"""Embedding 返回数量校验回归测试（audit L-14）。

背景：ollama 线 ``_embed`` 对 ``result.get("embeddings", [])`` 零校验——批量
返回空/数量漂移时整篇文档分块缺向量入库且无告警；单条路径裸 ``embeddings[0]``
在空返回时 IndexError。复核修正：openai 线 ``_generate_batch`` 对 schema 合法的
``data: []`` 同样静默返回 []（同孔必改）。另修两线 ``batch_size`` 语义漂移：
ollama 方法签名原为 ``int = 20``（显式传 None 抛 TypeError），改为
``int | None = None`` 回退构造器值（履行基类抽象方法契约形状）。

验证不变量（正反两用例）：
1. N=N 通过；``batch_size=None`` 用构造器默认不抛 TypeError；
2. 空数组 → ValueError（不再 IndexError / 不再静默 []）；
3. 少 1 条 → 显式报错带两侧条数；
4. openai 线 ``data=[]`` 同款显式报错，正常结果不误伤。
"""
import asyncio
from types import SimpleNamespace

import pytest
from novamind.shared.ai_models.embedding.ollama_embedding import OllamaEmbedding
from novamind.shared.ai_models.embedding.openai_compatible import (
    OpenAICompatibleEmbedding,
)

pytestmark = pytest.mark.unit


# ========== ollama 线（桩 httpx.AsyncClient.post） ==========


class _FakeHttp:
    """替身 httpx.AsyncClient：按脚本返回 /api/embed 响应。"""

    def __init__(self, embeddings_payload):
        self._payload = {"embeddings": embeddings_payload}
        self.requests: list[dict] = []

    async def post(self, url, json=None):
        self.requests.append({"url": url, "json": json})
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: self._payload,
        )


def _make_ollama(http_stub) -> OllamaEmbedding:
    client = OllamaEmbedding(model_name="nomic-embed-text", batch_size=20)
    client._http_client = http_stub  # 绕过延迟初始化，直接注入桩
    return client


def test_ollama_embed_equal_count_passes():
    """正例：N=N 逐条返回，正常通过。"""
    vec = [0.1, 0.2, 0.3]
    stub = _FakeHttp([vec, vec, vec])
    client = _make_ollama(stub)
    out = asyncio.run(client._embed(["a", "b", "c"]))
    assert len(out) == 3


def test_ollama_batch_size_none_falls_back_to_constructor():
    """正例：显式传 batch_size=None 用构造器默认（20），不再抛 TypeError。"""
    vec = [0.1, 0.2]
    stub = _FakeHttp([vec] * 3)
    client = _make_ollama(stub)
    out = asyncio.run(client.generate_embeddings_batch(["a", "b", "c"], None))
    assert len(out) == 3
    assert len(stub.requests) == 1  # 3 条 < 默认批 20：单批一次


def test_ollama_embed_empty_array_raises_not_indexerror():
    """反例：空数组 → 显式 ValueError，不再静默 []（单条路径不再 IndexError）。"""
    stub = _FakeHttp([])
    client = _make_ollama(stub)
    with pytest.raises(ValueError, match="数量与输入不符"):
        asyncio.run(client.generate_embedding("a"))


def test_ollama_embed_count_mismatch_raises():
    """反例：少 1 条 → 显式报错并携带输入/返回两侧条数，不再静默缺向量。"""
    vec = [0.1, 0.2]
    stub = _FakeHttp([vec, vec])  # 输入 3 条，返回 2 条
    client = _make_ollama(stub)
    with pytest.raises(ValueError, match="输入 3 条, 返回 2 条"):
        asyncio.run(client._embed(["a", "b", "c"]))


# ========== openai 线（桩 embeddings.create；复核修正同孔） ==========


class _FakeEmbeddingsAPI:
    def __init__(self, data):
        self._data = data

    async def create(self, **kwargs):
        return SimpleNamespace(data=self._data)


def _make_openai(data) -> OpenAICompatibleEmbedding:
    client = OpenAICompatibleEmbedding(
        api_key="sk-test", base_url="https://api.example.com/v1", model_name="embed-v1"
    )
    client.client = SimpleNamespace(embeddings=_FakeEmbeddingsAPI(data))
    return client


def test_openai_generate_batch_empty_data_raises_not_silent():
    """反例：schema 合法的 data=[] → 显式 ValueError，不再静默返回 []。"""
    client = _make_openai([])
    with pytest.raises(ValueError, match="数量与输入不符"):
        asyncio.run(client._generate_batch(["a", "b"]))


def test_openai_generate_batch_count_mismatch_raises():
    """反例：返回条数少于输入 → 显式报错带两侧条数。"""
    vec = [0.1, 0.2]
    client = _make_openai([SimpleNamespace(embedding=vec)])
    with pytest.raises(ValueError, match="输入 2 条, 返回 1 条"):
        asyncio.run(client._generate_batch(["a", "b"]))


def test_openai_generate_batch_equal_count_passes():
    """正例：N=N 正常结果不误伤。"""
    vec = [0.1, 0.2]
    client = _make_openai([SimpleNamespace(embedding=vec), SimpleNamespace(embedding=vec)])
    out = asyncio.run(client._generate_batch(["a", "b"]))
    assert out == [vec, vec]
