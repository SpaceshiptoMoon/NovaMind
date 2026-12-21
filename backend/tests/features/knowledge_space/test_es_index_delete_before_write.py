"""ES 索引 delete-before-write + 部分失败即抛（2026-09 链路审计 P1#4/P1#5 回归）。

P1#4：bulk_index_chunks 是按 chunk_id 的 upsert，指纹失效重建后分块数变少时，
旧 {doc}_{高序号} chunk 永久残留进检索（只有 REPROCESS/删除/取消清 ES，
RETRY 成功路径不清）。run_post_parse_tail 索引步骤前必须按文档 delete 一次。

P1#5：bulk 内部失败只计成功数不抛错，此前 indexed_count != 0 即 COMPLETED
（1000 块失败 10 块照样成功，缺失块永久无感知）。现在 indexed_count <
len(es_chunks) 必须抛 RuntimeError 让任务进失败/重试路径。
"""
from types import SimpleNamespace

import pytest
from novamind.features.knowledge_space.schemas.enums import ChunkType
from novamind.features.knowledge_space.services import pipeline_steps
from novamind.features.knowledge_space.services.pipeline_steps import TailInputs


class _FakeSession:
    async def commit(self):
        return None


def _make_document():
    return SimpleNamespace(
        id=42,
        space_id=7,
        kb_id=3,
        uploader_id=1,
        filename="a.md",
        file_type="md",
        file_hash="h" * 32,
        storage={},
    )


def _make_task():
    task = SimpleNamespace(
        start_step=lambda name: None,
        finish_step=lambda name, metrics=None: None,
    )
    return task


def _patch_common(monkeypatch, es_stub):
    async def _no_cancel(doc_id):
        return None

    async def _fake_embed(texts, emb_cfg, *, session, user_id, model_config_port=None):
        return [b"\x00"] * len(texts)

    async def _fake_es():
        return es_stub

    monkeypatch.setattr(pipeline_steps, "check_document_cancelled", _no_cancel)
    monkeypatch.setattr(pipeline_steps, "generate_embeddings", _fake_embed)
    monkeypatch.setattr(pipeline_steps, "get_es_client", _fake_es)


def _make_es_stub(delete_calls, bulk_success_count_fn):
    async def _pre_delete(*, space_id, document_id):
        delete_calls.append((space_id, document_id))
        return 0

    async def _bulk(*, space_id, chunks, embedding_dim):
        return bulk_success_count_fn(chunks)

    return SimpleNamespace(bulk_index_chunks=_bulk, delete_document_chunks=_pre_delete)


@pytest.mark.asyncio
async def test_index_step_deletes_old_chunks_before_write(monkeypatch):
    """索引前必须按 document_id delete-before-write（幂等防孤儿 chunk）。"""
    delete_calls: list = []
    es_stub = _make_es_stub(delete_calls, lambda chunks: len(chunks))
    _patch_common(monkeypatch, es_stub)

    await pipeline_steps.run_post_parse_tail(
TailInputs(
        document=_make_document(),
        session=_FakeSession(),
        task=_make_task(),
        model_config_port=None,
        logger=None,
        chunk_type=ChunkType.TEXT,
        embedding_config={"model": "test-embed-model", "dimension": 4},
        pipeline_config={"question_generation": {"enabled": False}},
        splitting_config={"strategy": "fixed_size", "chunk_size": 50, "chunk_overlap": 0},
        full_text="内容甲。" * 30,
        user_id=1,
    ))
    assert delete_calls == [(7, 42)], "索引前未按 (space_id, document_id) 清旧分块"


@pytest.mark.asyncio
async def test_partial_bulk_failure_raises_instead_of_silent_success(monkeypatch):
    """bulk 部分失败（indexed < total）必须抛错，不得静默 COMPLETED。"""
    delete_calls: list = []
    # 3 块中只有 2 块成功
    es_stub = _make_es_stub(delete_calls, lambda chunks: max(0, len(chunks) - 1))
    _patch_common(monkeypatch, es_stub)

    with pytest.raises(RuntimeError, match="部分写入失败"):
        await pipeline_steps.run_post_parse_tail(
TailInputs(
            document=_make_document(),
            session=_FakeSession(),
            task=_make_task(),
            model_config_port=None,
            logger=None,
            chunk_type=ChunkType.TEXT,
            embedding_config={"model": "test-embed-model", "dimension": 4},
            pipeline_config={"question_generation": {"enabled": False}},
            splitting_config={"strategy": "fixed_size", "chunk_size": 50, "chunk_overlap": 0},
            full_text="内容乙。" * 30,
            user_id=1,
    ))


@pytest.mark.asyncio
async def test_full_bulk_success_still_passes(monkeypatch):
    """全量写入成功路径不受影响（回归保护）。"""
    delete_calls: list = []
    es_stub = _make_es_stub(delete_calls, lambda chunks: len(chunks))
    _patch_common(monkeypatch, es_stub)

    result = await pipeline_steps.run_post_parse_tail(
TailInputs(
        document=_make_document(),
        session=_FakeSession(),
        task=_make_task(),
        model_config_port=None,
        logger=None,
        chunk_type=ChunkType.TEXT,
        embedding_config={"model": "test-embed-model", "dimension": 4},
        pipeline_config={"question_generation": {"enabled": False}},
        splitting_config={"strategy": "fixed_size", "chunk_size": 50, "chunk_overlap": 0},
        full_text="内容丙。" * 30,
        user_id=1,
    ))
    assert result["indexed_count"] == result["chunk_count"] >= 1


# ==== N-07：delete_document_chunks 两态语义（索引不存在降级 / 真失败抛出）====


def _make_real_es_client():
    """构造真实 ElasticsearchClient（__init__ 不建连），内层 ES 可注入桩。"""
    from novamind.shared.storage.elasticsearch_client import ElasticsearchClient

    return ElasticsearchClient(hosts=["http://localhost:9200"])


class _InnerES:
    """内层 AsyncElasticsearch 桩：delete_by_query 行为可脚本化。"""

    def __init__(self, deleted: int = 0, failures: list | None = None, raise_exc: Exception | None = None):
        self.deleted = deleted
        self.failures = failures
        self.raise_exc = raise_exc
        self.delete_calls = 0

    async def delete_by_query(self, index, body):
        self.delete_calls += 1
        if self.raise_exc is not None:
            raise self.raise_exc
        return {"deleted": self.deleted, "failures": self.failures or []}


def _not_found_error():
    """构造 ES 9.x NotFoundError（ApiError 要求 meta/body 两个位置参数）。"""
    from types import SimpleNamespace

    from elasticsearch import NotFoundError

    return NotFoundError(
        "index_not_found_exception",
        meta=SimpleNamespace(headers={}, raw={}),
        body={"error": {"type": "index_not_found_exception", "reason": "no such index"}},
    )


@pytest.mark.unit
def test_delete_chunks_not_found_degrades_to_zero():
    """NotFoundError（索引不存在）按无可清理降级返回 0，不抛错。"""
    client = _make_real_es_client()
    client.es_client = _InnerES(raise_exc=_not_found_error())

    import asyncio

    assert asyncio.run(client.delete_document_chunks(space_id=7, document_id=42)) == 0


@pytest.mark.unit
def test_delete_chunks_real_failure_raises():
    """真失败（连接错误）原样抛出，不再折叠成 0——守卫依赖真实异常。"""
    client = _make_real_es_client()
    client.es_client = _InnerES(raise_exc=ConnectionError("ES down"))

    import asyncio

    import pytest as _pytest

    with _pytest.raises(ConnectionError):
        asyncio.run(client.delete_document_chunks(space_id=7, document_id=42))


@pytest.mark.unit
def test_delete_chunks_partial_failures_raise():
    """delete_by_query 响应内 failures（conflicts 部分失败）必须抛错，防假成功。"""
    client = _make_real_es_client()
    client.es_client = _InnerES(
        deleted=2,
        failures=[{"index": "space_7", "type": "version_conflict_engine_exception"}],
    )

    import asyncio

    import pytest as _pytest

    with _pytest.raises(RuntimeError, match="部分失败"):
        asyncio.run(client.delete_document_chunks(space_id=7, document_id=42))


@pytest.mark.unit
def test_delete_chunks_success_returns_deleted():
    """正常删除返回实际删除数（回归保护）。"""
    client = _make_real_es_client()
    client.es_client = _InnerES(deleted=5)

    import asyncio

    assert asyncio.run(client.delete_document_chunks(space_id=7, document_id=42)) == 5


@pytest.mark.asyncio
async def test_pre_index_delete_failure_aborts_before_bulk(monkeypatch):
    """索引前清理真失败 → 抛 RuntimeError 中止索引，bulk 计数为 0（守卫复活）。"""
    from novamind.core.middleware.structured_logging import get_logger

    bulk_calls: list = []

    class _FailingDeleteStub:
        async def delete_document_chunks(self, *, space_id, document_id):
            raise ConnectionError("ES 集群失联")

        async def bulk_index_chunks(self, *, space_id, chunks, embedding_dim):
            bulk_calls.append(len(chunks))
            return len(chunks)

    _patch_common(monkeypatch, _FailingDeleteStub())

    with pytest.raises(RuntimeError, match="索引前清理旧分块失败"):
        await pipeline_steps.run_post_parse_tail(
TailInputs(
            document=_make_document(),
            session=_FakeSession(),
            task=_make_task(),
            model_config_port=None,
            logger=get_logger("test.pre_delete_fail"),
            chunk_type=ChunkType.TEXT,
            embedding_config={"model": "test-embed-model", "dimension": 4},
            pipeline_config={"question_generation": {"enabled": False}},
            splitting_config={"strategy": "fixed_size", "chunk_size": 50, "chunk_overlap": 0},
            full_text="内容丁。" * 30,
            user_id=1,
    ))
    assert bulk_calls == [], "清理失败后 bulk 仍被调用（残留旧 chunk 进检索）"


@pytest.mark.asyncio
async def test_pre_index_delete_not_found_still_indexes(monkeypatch):
    """索引不存在（NotFoundError 降级 0）不阻断索引（正例：首索引场景）。"""
    from unittest.mock import AsyncMock

    client = _make_real_es_client()
    inner = _InnerES(raise_exc=_not_found_error())

    class _BulkInner:
        async def bulk(self, operations):
            return {"items": [{"index": {"status": 201}} for _ in range(len(operations) // 2)]}

    client.es_client = _BulkInner()
    client.ensure_index_exists = AsyncMock(return_value="space_7")
    # delete 走真实两态方法：把内层桩临时换成抛 NotFoundError 的实现
    async def _delete_by_query(index, body):
        inner.delete_calls += 1
        raise inner.raise_exc

    client.es_client.delete_by_query = _delete_by_query

    async def _fake_es():
        return client

    async def _no_cancel(doc_id):
        return None

    async def _fake_embed(texts, emb_cfg, *, session, user_id, model_config_port=None):
        return [b"\x00"] * len(texts)

    monkeypatch.setattr(pipeline_steps, "check_document_cancelled", _no_cancel)
    monkeypatch.setattr(pipeline_steps, "generate_embeddings", _fake_embed)
    monkeypatch.setattr(pipeline_steps, "get_es_client", _fake_es)

    result = await pipeline_steps.run_post_parse_tail(
TailInputs(
        document=_make_document(),
        session=_FakeSession(),
        task=_make_task(),
        model_config_port=None,
        logger=None,
        chunk_type=ChunkType.TEXT,
        embedding_config={"model": "test-embed-model", "dimension": 4},
        pipeline_config={"question_generation": {"enabled": False}},
        splitting_config={"strategy": "fixed_size", "chunk_size": 50, "chunk_overlap": 0},
        full_text="内容戊。" * 30,
        user_id=1,
    ))
    assert result["indexed_count"] == result["chunk_count"] >= 1, "NotFoundError 降级不得阻断索引"


# ==== N-10：REPROCESS ES 清理失败 → PermanentProcessingError 终判（关键字传参）====


def _install_sqlite_schema():
    from sqlalchemy import BigInteger
    from sqlalchemy.ext.compiler import compiles

    @compiles(BigInteger, "sqlite")
    def _bigint_to_integer_on_sqlite(type_, compiler, **kw):  # pragma: no cover - 幂等注册
        return "INTEGER"


async def _setup_sqlite():
    from novamind.core.database.base import Base
    from novamind.features.knowledge_space.models.document import Document
    from novamind.features.knowledge_space.models.document_task import DocumentTask
    from novamind.features.knowledge_space.models.document_task_batch import (
        DocumentTaskBatch,  # noqa: F401
    )
    from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBase  # noqa: F401
    from novamind.features.knowledge_space.models.knowledge_space import (
        KnowledgeSpace,  # noqa: F401
    )
    from novamind.features.user.models.user import User  # noqa: F401
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        tables = [
            User.__table__,
            KnowledgeSpace.__table__,
            KnowledgeBase.__table__,
            Document.__table__,
            DocumentTaskBatch.__table__,
            DocumentTask.__table__,
        ]
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=tables))
    return engine


def test_reprocess_es_cleanup_failure_fails_permanently(monkeypatch):
    """REPROCESS + ES 删除真失败 → 终判 FAILED（非 TypeError 白烧重试）。

    正例断言三点：PermanentProcessingError 以关键字形态构造（document_id
    正确）、任务终态 FAILED 且错误信息含清理失败文案、不进自动重试分支。
    """
    import asyncio
    from contextlib import asynccontextmanager

    pytest.importorskip("aiosqlite")

    _install_sqlite_schema()
    from novamind.core.database import database as database_module
    from novamind.features.knowledge_space import exceptions as ks_exceptions
    from novamind.features.knowledge_space.models.document import Document
    from novamind.features.knowledge_space.models.document_task import (
        DocumentTask,
        TaskProcessMode,
        TaskStatus,
    )
    from novamind.features.knowledge_space.tasks.document_tasks import process_document_task
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    engine = asyncio.run(_setup_sqlite())
    Session = async_sessionmaker(engine, expire_on_commit=False)

    recorded: list = []

    class _RecordingPermanentError(ks_exceptions.PermanentProcessingError):
        """记录构造形态的子类：isinstance 分流与真实类完全兼容。"""

        def __init__(self, document_id, error_message):
            super().__init__(document_id=document_id, error_message=error_message)
            recorded.append(self)

    monkeypatch.setattr(
        ks_exceptions, "PermanentProcessingError", _RecordingPermanentError
    )

    class _BoomEsClient:
        async def delete_document_chunks(self, *, space_id, document_id):
            raise ConnectionError("ES 集群失联")

    class _StubClientFactory:
        @staticmethod
        async def get_elasticsearch_client():
            return _BoomEsClient()

    import novamind.shared.storage.client_factory as client_factory_module

    monkeypatch.setattr(
        client_factory_module.ClientFactory,
        "get_elasticsearch_client",
        _StubClientFactory.get_elasticsearch_client,
    )

    import novamind.features.knowledge_space.tasks.wiki_tasks as wiki_tasks_module

    async def _no_scrub(session, document_id, reason):
        return None

    monkeypatch.setattr(
        wiki_tasks_module, "scrub_pending_wiki_ingest", _no_scrub
    )

    async def _run():
        async with Session() as session:
            session.add(
                Document(
                    id=902,
                    space_id=2,
                    kb_id=4,
                    uploader_id=1,
                    filename="reprocess-es-fail.txt",
                    file_type="txt",
                    file_size=1,
                    file_hash="c" * 64,
                    storage={"minio_bucket": "kb", "minio_object_name": "o.txt"},
                )
            )
            session.add(
                DocumentTask(
                    id=2,
                    batch_id=1,
                    document_id=902,
                    kb_id=4,
                    space_id=2,
                    status=TaskStatus.PENDING,
                    process_mode=TaskProcessMode.REPROCESS,
                    job_id="job-reprocess-es-fail",
                )
            )
            await session.commit()

            @asynccontextmanager
            async def _fake_get_db_session():
                yield session

            monkeypatch.setattr(database_module, "get_db_session", _fake_get_db_session)

            ctx = {
                "job_id": "job-reprocess-es-fail",
                "job_try": 1,
                "task_queue_max_tries": 3,
                "retry_delay_seconds": 60,
            }
            # 修复后：永久错误分流吞异常直接终判，不向外抛（也不抛 TypeError）
            await process_document_task(ctx, document_id=902, kb_id=4, space_id=2)

            task = (
                await session.execute(
                    select(DocumentTask).where(DocumentTask.id == 2)
                )
            ).scalars().one()
            return task

    try:
        task = asyncio.run(_run())
    finally:
        asyncio.run(engine.dispose())

    # N-10 主断言：构造走关键字形态（非 TypeError）、document_id 正确
    assert len(recorded) == 1, "PermanentProcessingError 未被构造（走了别的分支）"
    assert recorded[0].document_id == 902
    assert "重处理前清理旧 ES 分块失败" in recorded[0].error_message
    # 终判 FAILED：没有把永久错误折叠成可自动重试的普通失败
    assert task.status == TaskStatus.FAILED
    assert "重处理前清理旧 ES 分块失败" in (task.error_message or "")
    assert "[自动重试" not in (task.error_message or "")
