"""回归测试：CompatibleRerankClient 端点与请求体按 base_url 自动适配 DashScope。

DashScope 有两套 rerank 入口，按 base_url 自动区分：
- 原生：base_url 含 dashscope.aliyuncs.com 且不含 compatible-api，
  端点 /rerank/text-rerank/text-rerank，请求体嵌套
  {model, input:{query,documents}, parameters:{top_n}}（qwen3-vl-rerank 实测 200）。
- 兼容：base_url 含 compatible-api，端点 /reranks，请求体扁平。
其它兼容服务商（硅基流动、智谱）端点 /rerank、扁平 body。
"""

import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

pytestmark = pytest.mark.unit


def _client(base_url: str, endpoint: str = ""):
    from novamind.shared.ai_models.rerank.cohere_rerank import CompatibleRerankClient

    return CompatibleRerankClient(
        api_key="sk-test",
        base_url=base_url,
        model_name="qwen3-vl-rerank",
        endpoint=endpoint,
    )


# ---- 端点自动选择 ----

def test_dashscope_native_uses_text_rerank_endpoint():
    """原生 DashScope（base_url 不含 compatible-api）端点为 /rerank/text-rerank/text-rerank。"""
    c = _client("https://dashscope.aliyuncs.com/api/v1/services")
    assert c._is_dashscope_native is True
    assert c.endpoint == "/rerank/text-rerank/text-rerank"


def test_dashscope_native_url_matches_verified_curl():
    """base_url=.../api/v1/services + 自动端点 = 已实测 200 的完整 URL。"""
    c = _client("https://dashscope.aliyuncs.com/api/v1/services")
    assert f"{c.base_url}{c.endpoint}" == (
        "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    )


def test_dashscope_compatible_uses_reranks_endpoint():
    """兼容 DashScope（base_url 含 compatible-api）端点为 /reranks，非原生模式。"""
    c = _client("https://dashscope.aliyuncs.com/compatible-api/v1")
    assert c._is_dashscope_native is False
    assert c.endpoint == "/reranks"


def test_non_dashscope_uses_default_rerank_endpoint():
    """其它兼容服务商仍用默认 /rerank。"""
    c = _client("https://api.siliconflow.cn/v1")
    assert c._is_dashscope_native is False
    assert c.endpoint == "/rerank"


def test_explicit_endpoint_overrides_autodetect():
    """显式传 endpoint 时优先使用，不被自动识别覆盖。"""
    c = _client("https://dashscope.aliyuncs.com/api/v1/services", endpoint="/custom/rerank")
    assert c.endpoint == "/custom/rerank"


# ---- 请求体格式（桩捕获 payload，不走网络）----

class _FakeResp:
    def raise_for_status(self):
        return None

    def json(self):
        return {"output": {"results": [
            {"index": 0, "relevance_score": 0.93, "document": {"text": "a"}},
            {"index": 2, "relevance_score": 0.82, "document": {"text": "c"}},
        ]}}


class _FakeClient:
    def __init__(self):
        self.captured = None

    async def post(self, url, headers=None, json=None):
        self.captured = {"url": url, "headers": headers, "json": json}
        return _FakeResp()


class _FakeSem:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _patch_transport(client):
    fake_client = _FakeClient()
    client._get_semaphore = lambda: _FakeSem()
    client._get_http_client = _make_async_return(fake_client)
    return fake_client


def _make_async_return(value):
    async def _ret():
        return value
    return _ret


@pytest.mark.asyncio
async def test_native_body_is_nested_input_parameters():
    """原生 DashScope 发嵌套 {model, input:{query,documents}, parameters:{top_n}}。"""
    c = _client("https://dashscope.aliyuncs.com/api/v1/services")
    fake = _patch_transport(c)

    await c.rerank(query="什么是文本排序模型", documents=["a", "b", "c"], top_k=2)

    payload = fake.captured["json"]
    assert payload["model"] == "qwen3-vl-rerank"
    assert payload["input"] == {"query": "什么是文本排序模型", "documents": ["a", "b", "c"]}
    assert payload["parameters"]["top_n"] == 2
    # 不应出现扁平字段
    assert "query" not in payload
    assert "documents" not in payload
    assert "top_n" not in payload


@pytest.mark.asyncio
async def test_compatible_body_is_flat():
    """兼容 API 与其它服务商发扁平 {model, query, documents, top_n}。"""
    c = _client("https://dashscope.aliyuncs.com/compatible-api/v1")
    fake = _patch_transport(c)

    await c.rerank(query="q", documents=["a", "b"], top_k=2)

    payload = fake.captured["json"]
    assert payload == {"model": "qwen3-vl-rerank", "query": "q", "documents": ["a", "b"], "top_n": 2}


@pytest.mark.asyncio
async def test_native_response_parsed_from_output_results():
    """原生响应 {output:{results:[...]}} 能被正确解析为 index+relevance_score。"""
    c = _client("https://dashscope.aliyuncs.com/api/v1/services")
    _patch_transport(c)

    results = await c.rerank(query="q", documents=["a", "b", "c"], top_k=3)

    assert results == [
        {"index": 0, "relevance_score": 0.93},
        {"index": 2, "relevance_score": 0.82},
    ]


# ==== M-19：空结果/缺字段抛错交降级，不再静默清空检索结果 ====


class _FakeRespWithBody(_FakeResp):
    """响应体可注入的桩（_FakeResp 的 body 参数化版本）。"""

    def __init__(self, body: dict):
        self._body = body

    def json(self):
        return self._body


class _FakeClientWithBody(_FakeClient):
    def __init__(self, body: dict):
        super().__init__()
        self._body = body

    async def post(self, url, headers=None, json=None):
        self.captured = {"url": url, "headers": headers, "json": json}
        return _FakeRespWithBody(self._body)


def _patch_transport_body(client, body: dict):
    fake_client = _FakeClientWithBody(body)
    client._get_semaphore = lambda: _FakeSem()
    client._get_http_client = _make_async_return(fake_client)
    return fake_client


@pytest.mark.asyncio
async def test_empty_results_raises_model_provider_error():
    """桩返回 {"results": []} → 抛 ModelProviderError（不再静默返回 []）。"""
    from novamind.shared.ai_models.errors import ModelProviderError

    c = _client("https://api.siliconflow.cn/v1")
    _patch_transport_body(c, {"results": []})

    with pytest.raises(ModelProviderError, match="空结果"):
        await c.rerank(query="q", documents=["a", "b", "c"], top_k=3)


@pytest.mark.asyncio
async def test_missing_results_key_raises_model_provider_error():
    """响应缺 results 且缺 output.results → 抛 ModelProviderError（防裸 KeyError 直出）。"""
    from novamind.shared.ai_models.errors import ModelProviderError

    c = _client("https://api.siliconflow.cn/v1")
    _patch_transport_body(c, {"data": "unexpected"})

    with pytest.raises(ModelProviderError, match="空结果"):
        await c.rerank(query="q", documents=["a"], top_k=3)


@pytest.mark.asyncio
async def test_item_missing_fields_raises_model_provider_error():
    """响应条目缺 index/relevance_score → 抛 ModelProviderError（防裸 KeyError 英文直出）。"""
    from novamind.shared.ai_models.errors import ModelProviderError

    c = _client("https://api.siliconflow.cn/v1")
    _patch_transport_body(c, {"results": [{"index": 0}]})

    with pytest.raises(ModelProviderError, match="index/relevance_score"):
        await c.rerank(query="q", documents=["a", "b"], top_k=3)


@pytest.mark.asyncio
async def test_results_over_top_k_truncated_locally():
    """服务商无视 top_n 返回超量结果时本地截断到 top_k。"""
    c = _client("https://api.siliconflow.cn/v1")
    _patch_transport_body(c, {"results": [
        {"index": i, "relevance_score": 1.0 - i * 0.1} for i in range(5)
    ]})

    results = await c.rerank(query="q", documents=["a", "b", "c"], top_k=2)

    assert len(results) == 2
    assert results[0]["index"] == 0
    assert results[1]["index"] == 1


# ---- retrieval_engine 降级联动：rerank 抛错 → 原始检索结果保留 ----


class _RaisingRerankClient:
    """模拟 M-19 修复后的 rerank 客户端：schema 漂移抛 ModelProviderError。"""

    async def rerank(self, query, documents, top_k=3):
        from novamind.shared.ai_models.errors import ModelProviderError

        raise ModelProviderError(
            "Rerank 服务返回空结果或缺 results 字段（model=m），疑似响应 schema 漂移",
            status_code=None,
            model="m",
        )


class _ThreeResultEs:
    async def search_by_mode(self, *a, **k):
        return [
            {"chunk_id": f"c{i}", "score": 1.0 - i * 0.1,
             "source": {"content": f"doc{i}", "document_id": 1}}
            for i in range(3)
        ]


@pytest.mark.asyncio
async def test_retrieval_engine_keeps_original_results_when_rerank_raises():
    """rerank 抛 ModelProviderError → retrieval_engine 走降级分支，3 条原始结果保留。"""
    from novamind.engines.rag.retrieval_engine import RetrievalEngine, RetrievalQuery

    q = RetrievalQuery(
        space_id=1, kb_id=1, query="q", effective_query="q",
        sub_queries=None, sub_query_merge_mode="rrf", search_mode="content_bm25",
        top_k=10, vector_weight=0.7, bm25_weight=0.3, content_weight=0.6,
        question_weight=0.4, rrf_k=60, score_threshold=0.0,
        rerank_enabled=True, rerank_top_k=3, rerank_model="m",
    )
    engine = RetrievalEngine(es_client=_ThreeResultEs(), cache_port=None)

    async def _resolver():
        return _RaisingRerankClient()

    result = await engine.retrieve_raw(q, rerank_client_resolver=_resolver, use_cache=False)

    assert len(result.results) == 3, "rerank 失败不得清空本有结果的检索"
    assert [r["chunk_id"] for r in result.results] == ["c0", "c1", "c2"]
    assert all("reranked" not in r for r in result.results), "降级结果不应带 rerank 标记"