"""
检索失败多级重放归因（批次 2）回归测试

覆盖 _diagnose_retrieval_failure 判定链的五个类别与异常安全：
L0 权限旁路命中 → permission_boundary；
L1 扩窗命中 → ranking_issue；
L2 换模式命中 → mode_mismatch；
L3 索引存在 → embedding_gap / 索引缺失 → index_missing；
诊断过程任意异常不影响返回（返回 None 由调用方跳过）。
"""

from types import SimpleNamespace

import pytest
from novamind.features.evaluation.schemas.evaluation_schema import EvaluationConfig
from novamind.features.evaluation.services.evaluation_service import (
    EvaluationService,
)
from novamind.features.evaluation.services.retrieval_match import (
    chunk_matches_expected,
)


def _make_svc(replay_results: list[list[dict]]) -> tuple[EvaluationService, list[dict]]:
    """构造带脚本化重放序列的服务实例。

    Args:
        replay_results: 每次重放调用依次返回的结果列表。

    Returns:
        (service, calls)——calls 记录每次重放的关键参数供断言。
    """
    calls: list[dict] = []

    class _ScriptedPort:
        async def search(self, *, space_id, kb_id, user_id, request, bypass_document_permission=False):
            calls.append(
                {
                    "mode": request.search_mode.value,
                    "top_k": request.top_k,
                    "threshold": request.score_threshold,
                    "bypass": bypass_document_permission,
                }
            )
            return {"results": replay_results[len(calls) - 1]} if len(calls) <= len(replay_results) else {"results": []}

    service = EvaluationService.__new__(EvaluationService)
    service.retrieval_port = _ScriptedPort()
    return service, calls


async def _diagnose(service, es_client=None):
    return await service._diagnose_retrieval_failure(
        question="Q",
        expected_sources=["576"],
        test_set_obj=SimpleNamespace(space_id=1, kb_id=1),
        config=EvaluationConfig(search_mode="content_hybrid", top_k=5),
        user_id=1,
        svc=service.retrieval_port,
        es_client=es_client,
    )


def test_chunk_matches_expected_by_doc_and_chunk_id():
    """匹配函数：chunk_id 与 document_id 双通道，source 层透传兼容。"""
    expected = {"576", "chunk_x"}
    assert chunk_matches_expected({"chunk_id": "c1", "document_id": 576}, expected)
    assert chunk_matches_expected({"chunk_id": "chunk_x"}, expected)
    assert chunk_matches_expected({"chunk_id": "c1", "source": {"document_id": "576"}}, expected)
    assert not chunk_matches_expected({"chunk_id": "c1", "document_id": 100}, expected)


@pytest.mark.asyncio
async def test_diagnose_permission_boundary():
    """L0：权限旁路重放（同参数）命中 → 权限边界，且只发生一次重放。"""
    service, calls = _make_svc(
        [[{"chunk_id": "c1", "document_id": 576}]]  # L0 命中
    )
    result = await _diagnose(service)
    assert result["category"] == "permission_boundary"
    assert calls[0]["bypass"] is True
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_diagnose_ranking_issue():
    """L1：旁路不中、扩窗（top_k 扩 3 倍、阈值 0）命中 → 排序问题。"""
    service, calls = _make_svc(
        [
            [],  # L0 不中
            [{"chunk_id": "576_0", "document_id": 576}],  # L1 命中
        ]
    )
    result = await _diagnose(service)
    assert result["category"] == "ranking_issue"
    assert calls[1]["top_k"] == 15
    assert calls[1]["threshold"] == 0.0


@pytest.mark.asyncio
async def test_diagnose_mode_mismatch():
    """L2：旁路/扩窗均不中、question_hybrid 命中 → 模式问题，当前模式被跳过。"""
    service, calls = _make_svc(
        [
            [],  # L0
            [],  # L1
            [{"chunk_id": "576_1", "document_id": 576}],  # question_hybrid 命中
        ]
    )
    result = await _diagnose(service)
    assert result["category"] == "mode_mismatch"
    assert "question_hybrid" in result["evidence"]
    modes = [c["mode"] for c in calls]
    # 当前模式只出现在 L0/L1 两次重放；换模式阶段跳过当前模式
    assert modes.count("content_hybrid") == 2
    assert modes[2] == "question_hybrid"


class _FakeEsClient:
    """索引存在性脚本：document_id 计数探针返回预设值，chunk_id 存在性返回预设值。"""

    def __init__(self, doc_total: int = 0, chunk_exists: bool = False):
        self.doc_total = doc_total
        self.chunk_exists_flag = chunk_exists
        self.queries: list[str] = []

    async def count_document_chunks(self, space_id, document_id):
        self.queries.append(f"doc:{document_id}")
        return self.doc_total

    async def get_document_chunks(self, space_id, document_id, skip=0, limit=100):
        self.queries.append(f"doc_pages:{document_id}")
        return {"items": [], "total": self.doc_total}

    async def chunk_exists(self, space_id, chunk_id):
        self.queries.append(f"chunk:{chunk_id}")
        return self.chunk_exists_flag


@pytest.mark.asyncio
async def test_diagnose_embedding_gap_when_source_in_index():
    """L3a：全部重放不中但期望来源在索引中 → 语义缺口。"""
    service, _ = _make_svc([[], [], [], [], [], []])
    es = _FakeEsClient(doc_total=3)
    result = await _diagnose(service, es_client=es)
    assert result["category"] == "embedding_gap"
    assert es.queries == ["doc:576"]


@pytest.mark.asyncio
async def test_diagnose_index_missing():
    """L3b：期望来源不在索引 → 新分类法细分（无任务表可判时兜底 S1 源数据缺失）。

    批次 E1 起 index_missing 拆分为 P1/P4/S1：ES 无 chunk 时先查解析任务表
    （analyzer 未注入 session 时不可判，落到兜底）；chunk_id 型期望源走
    chunk_exists 的 embedding_gap 判定不变。
    """
    service, _ = _make_svc([[], [], [], [], [], []])
    es = _FakeEsClient(doc_total=0)
    result = await _diagnose(service, es_client=es)
    assert result["category"] == "source_missing"
    assert result["stage"] == "S"

    service2, _ = _make_svc([[], [], [], [], [], []])
    es2 = _FakeEsClient(doc_total=0, chunk_exists=True)

    async def _run_chunk_source():
        return await service2._diagnose_retrieval_failure(
            question="Q",
            expected_sources=["576_0"],
            test_set_obj=SimpleNamespace(space_id=1, kb_id=1),
            config=EvaluationConfig(search_mode="content_hybrid", top_k=5),
            user_id=1,
            svc=service2.retrieval_port,
            es_client=es2,
        )

    result2 = await _run_chunk_source()
    assert result2["category"] == "embedding_gap"
    assert es2.queries == ["chunk:576_0"]


@pytest.mark.asyncio
async def test_diagnose_exception_safe_returns_none():
    """重放抛错时诊断静默返回 None，不向用例评估传播异常。"""
    service = EvaluationService.__new__(EvaluationService)

    class _BoomPort:
        async def search(self, **kwargs):
            raise RuntimeError("ES down")

    service.retrieval_port = _BoomPort()
    result = await _diagnose(service)
    assert result is None


# ==== N-13：ES 探测三态（在/不在/探测失败），故障不产生高置信度错误归因 ====


class _BoomEsClient:
    """两条探测路径全部抛 ConnectionError 的 ES 桩（模拟 ES 故障）。"""

    async def count_document_chunks(self, space_id, document_id):
        raise ConnectionError("ES 集群失联")

    async def chunk_exists(self, space_id, chunk_id):
        raise ConnectionError("ES 集群失联")


class _CompletedSession:
    """任务表桩：文档 576 最新任务行全部 COMPLETED（P4 分支的输入形态）。"""

    async def execute(self, stmt):
        from novamind.features.knowledge_space.models.document_task import TaskStatus

        return SimpleNamespace(all=lambda: [(576, TaskStatus.COMPLETED)])


def _make_analyzer(session=None, es_client=None):
    from novamind.features.evaluation.services.attribution_analyzer import (
        AttributionAnalyzer,
    )

    service, _ = _make_svc([[], [], [], [], [], []])
    return AttributionAnalyzer(svc=service.retrieval_port, session=session, es_client=es_client)


async def _run_miss(analyzer, expected_sources):
    from novamind.features.evaluation.schemas.evaluation_schema import EvaluationConfig

    return await analyzer._diagnose_miss(
        {"question": "Q", "retrieval": {"hit": False}},
        {"expected_sources": expected_sources},
        SimpleNamespace(space_id=1, kb_id=1),
        EvaluationConfig(search_mode="content_hybrid", top_k=5),
        1,
    )


@pytest.mark.asyncio
async def test_es_failure_numeric_source_gives_no_p4_verdict():
    """数字来源探测抛 ConnectionError → COMPLETED 任务也不判 index_sync_missing。"""
    analyzer = _make_analyzer(session=_CompletedSession(), es_client=_BoomEsClient())
    result = await _run_miss(analyzer, ["576"])
    assert result["category"] != "index_sync_missing"
    assert result["category"] == "source_missing"
    assert "索引直查不可用" in result["evidence"]
    assert "ES 查询失败" in result["evidence"]


@pytest.mark.asyncio
async def test_es_failure_chunk_source_gives_no_p4_verdict():
    """chunk_id 来源探测抛 ConnectionError → 同样不产生索引侧结论（两路径覆盖）。"""
    analyzer = _make_analyzer(session=_CompletedSession(), es_client=_BoomEsClient())
    result = await _run_miss(analyzer, ["chunk_576_0"])
    assert result["category"] != "index_sync_missing"
    assert result["category"] == "source_missing"
    assert "索引直查不可用" in result["evidence"]


@pytest.mark.asyncio
async def test_probe_false_with_completed_task_still_p4():
    """反例：probe=False + 全部 COMPLETED → 仍判 index_sync_missing（现状不误伤）。"""
    analyzer = _make_analyzer(
        session=_CompletedSession(), es_client=_FakeEsClient(doc_total=0)
    )
    result = await _run_miss(analyzer, ["576"])
    assert result["category"] == "index_sync_missing"
    assert result["confidence"] == "high"


@pytest.mark.asyncio
async def test_probe_true_still_embedding_gap():
    """反例：probe=True → embedding_gap（探测改走 count 探针后不回归）。"""
    analyzer = _make_analyzer(
        session=_CompletedSession(), es_client=_FakeEsClient(doc_total=3)
    )
    result = await _run_miss(analyzer, ["576"])
    assert result["category"] == "embedding_gap"
    assert analyzer.es_client.queries == ["doc:576"], "数字来源必须走 count_document_chunks 探针"


# ---- ES 客户端层：chunk_exists / count_document_chunks 两态语义 ----


def _make_real_es_client():
    from novamind.shared.storage.elasticsearch_client import ElasticsearchClient

    return ElasticsearchClient(hosts=["http://localhost:9200"])


def _not_found_error():
    from types import SimpleNamespace

    from elasticsearch import NotFoundError

    return NotFoundError(
        "index_not_found_exception",
        meta=SimpleNamespace(headers={}, raw={}),
        body={"error": {"type": "index_not_found_exception", "reason": "no such index"}},
    )


class _InnerCountES:
    """内层 AsyncElasticsearch count 桩：行为可脚本化。"""

    def __init__(self, count: int = 0, raise_exc=None):
        self._count = count
        self.raise_exc = raise_exc

    async def count(self, index, query):
        if self.raise_exc is not None:
            raise self.raise_exc
        return {"count": self._count}


@pytest.mark.unit
def test_chunk_exists_not_found_degrades_false():
    """chunk_exists：索引不存在（NotFoundError）降级返回 False。"""
    import asyncio

    client = _make_real_es_client()
    client.es_client = _InnerCountES(raise_exc=_not_found_error())
    assert asyncio.run(client.chunk_exists(space_id=1, chunk_id="42_0")) is False


@pytest.mark.unit
def test_chunk_exists_real_failure_raises():
    """chunk_exists：真失败原样抛出，不再折叠成 False。"""
    import asyncio

    import pytest as _pytest

    client = _make_real_es_client()
    client.es_client = _InnerCountES(raise_exc=ConnectionError("ES down"))
    with _pytest.raises(ConnectionError):
        asyncio.run(client.chunk_exists(space_id=1, chunk_id="42_0"))


@pytest.mark.unit
def test_count_document_chunks_not_found_degrades_zero():
    """count_document_chunks：索引不存在降级返回 0（确认不在索引）。"""
    import asyncio

    client = _make_real_es_client()
    client.es_client = _InnerCountES(raise_exc=_not_found_error())
    assert asyncio.run(client.count_document_chunks(space_id=1, document_id=576)) == 0


@pytest.mark.unit
def test_count_document_chunks_real_failure_raises():
    """count_document_chunks：真失败原样抛出（归因探测依赖三态）。"""
    import asyncio

    import pytest as _pytest

    client = _make_real_es_client()
    client.es_client = _InnerCountES(raise_exc=ConnectionError("ES down"))
    with _pytest.raises(ConnectionError):
        asyncio.run(client.count_document_chunks(space_id=1, document_id=576))


@pytest.mark.unit
def test_count_document_chunks_returns_count():
    """count_document_chunks：正常路径返回索引内分块数（回归保护）。"""
    import asyncio

    client = _make_real_es_client()
    client.es_client = _InnerCountES(count=7)
    assert asyncio.run(client.count_document_chunks(space_id=1, document_id=576)) == 7
