"""L-10 回归：额度误判收紧后，权限类 4xx 不再被文档任务首败终判。

任务侧契约（document_tasks 终判分流）：仅 PermanentProcessingError 与
ModelQuotaError 跳过重试直接终判 FAILED；其余（含普通 ModelProviderError）
走自动重试分支。本文件用真实 process_document_task + sqlite 验证：
- "insufficient permissions"（403）翻译为普通 ModelProviderError → raise arq.Retry，
  任务行 PENDING 带「[自动重试」标记（重试分支被走到）；
- 真额度错误（"insufficient balance"）仍是 ModelQuotaError → 终判 FAILED 不烧重试
  （收紧不误伤原有分流语义）。
"""
import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

pytest.importorskip("aiosqlite")

from novamind.core.database import database as database_module
from novamind.core.database.base import Base
from novamind.features.knowledge_space.models.document import Document
from novamind.features.knowledge_space.models.document_task import (
    DocumentTask,
    TaskStatus,
)
from novamind.features.knowledge_space.models.document_task_batch import (
    DocumentTaskBatch,  # noqa: F401
)
from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBase  # noqa: F401
from novamind.features.knowledge_space.models.knowledge_space import KnowledgeSpace  # noqa: F401
from novamind.features.user.models.user import User  # noqa: F401
from novamind.shared.ai_models.errors import ModelQuotaError, translate_provider_error
from sqlalchemy import BigInteger, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

pytestmark = pytest.mark.unit


@compiles(BigInteger, "sqlite")
def _bigint_to_integer_on_sqlite(type_, compiler, **kw):
    return "INTEGER"


class _FakeSDKError(Exception):
    """模拟 OpenAI SDK 异常形态：status_code 属性 + "Error code: NNN" 文本。"""

    def __init__(self, status_code: int, body: str):
        super().__init__(f"Error code: {status_code} - {body}")
        self.status_code = status_code


async def _setup_sqlite():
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


class _FakeMinio:
    async def download_document_to_file(self, bucket_name, object_name, dest_path):
        return 128


def _wire_common(monkeypatch):
    """公共桩：MinIO 客户端、管道入口（按 error 抛错）。"""
    import novamind.shared.storage.client_factory as client_factory_module
    from novamind.features.knowledge_space.services import document_pipeline

    class _StubClientFactory:
        @staticmethod
        async def get_minio_client():
            return _FakeMinio()

    monkeypatch.setattr(
        client_factory_module.ClientFactory,
        "get_minio_client",
        _StubClientFactory.get_minio_client,
    )
    return document_pipeline


def _seed(engine):
    """建文档 + PROCESS 任务行（batch_id=1 满足 NOT NULL，无批次行时刷新降级为 None）。"""
    return Document(
        id=903,
        space_id=2,
        kb_id=4,
        uploader_id=1,
        filename="quota-misjudge.txt",
        file_type="txt",
        file_size=1,
        file_hash="d" * 64,
        storage={"minio_bucket": "kb", "minio_object_name": "o.txt"},
    )


def _run_task_with_pipeline_error(monkeypatch, pipeline_error: Exception):
    """跑 process_document_task 至 pipeline 抛指定异常，返回 (抛出的异常, 任务行)。"""
    from novamind.features.knowledge_space.tasks.document_tasks import process_document_task

    document_pipeline = _wire_common(monkeypatch)

    async def _boom(*args, **kwargs):
        raise pipeline_error

    monkeypatch.setattr(document_pipeline, "execute_document_pipeline", _boom)

    async def _run():
        engine = await _setup_sqlite()
        Session = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with Session() as session:
                session.add(_seed(engine))
                session.add(
                    DocumentTask(
                        id=3,
                        batch_id=1,
                        document_id=903,
                        kb_id=4,
                        space_id=2,
                        status=TaskStatus.PENDING,
                        job_id="job-quota-misjudge",
                    )
                )
                await session.commit()

                @asynccontextmanager
                async def _fake_get_db_session():
                    yield session

                monkeypatch.setattr(database_module, "get_db_session", _fake_get_db_session)

                ctx = {
                    "job_id": "job-quota-misjudge",
                    "job_try": 1,
                    "task_queue_max_tries": 3,
                    "retry_delay_seconds": 60,
                }
                raised = None
                try:
                    await process_document_task(ctx, document_id=903, kb_id=4, space_id=2)
                except Exception as exc:
                    raised = exc

                task = (
                    await session.execute(
                        select(DocumentTask).where(DocumentTask.id == 3)
                    )
                ).scalars().one()
                return raised, task
        finally:
            await engine.dispose()

    return asyncio.run(_run())


def test_permission_error_goes_to_retry_not_terminal(monkeypatch):
    """反例：403 insufficient permissions → 普通模型错误，任务走重试分支非首败终判。"""
    from arq import Retry

    translated = translate_provider_error(
        _FakeSDKError(403, "insufficient permissions to access this model"), model="m1"
    )
    # 前提：收紧后它不再是额度错误
    assert not isinstance(translated, ModelQuotaError)

    raised, task = _run_task_with_pipeline_error(monkeypatch, translated)

    assert isinstance(raised, Retry), "普通模型错误必须走 arq 自动重试分支（不再首败终判）"
    assert task.status == TaskStatus.PENDING
    assert "[自动重试" in (task.error_message or "")
    assert task.status != TaskStatus.FAILED


def test_true_quota_error_still_terminal_failed(monkeypatch):
    """正例对照：真额度错误（insufficient balance）仍 ModelQuotaError → 终判 FAILED 不烧重试。"""
    translated = translate_provider_error(
        _FakeSDKError(400, "insufficient balance"), model="m1"
    )
    assert isinstance(translated, ModelQuotaError)

    raised, task = _run_task_with_pipeline_error(monkeypatch, translated)

    assert raised is None, "额度错误经永久分流吞异常直接终判"
    assert task.status == TaskStatus.FAILED
    assert "[自动重试" not in (task.error_message or "")
    assert "insufficient balance" in (task.error_message or "")
