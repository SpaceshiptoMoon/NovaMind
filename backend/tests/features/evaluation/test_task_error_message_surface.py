"""评测任务 FAILED 落库 error_message 回归：底层异常摘要必须进入任务记录。

背景（L4 GUI 实测，docs/test-report-audit-fixes-2026-12.md）：评测任务失败时
error_message 为空、原因只在服务日志。修复：_summarize_task_error 统一摘要
（str 为空回退类名、SQLAlchemyError 按 N-04 口径脱敏），并给 update_error
落库失败补 rollback 重试（session 被底层异常破坏时不再静默放弃）。
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import pytest
from novamind.features.evaluation.models.evaluation_task import EvaluationStatus
from novamind.features.evaluation.services.evaluation_service import (
    MAX_ERROR_LENGTH,
    EvaluationService,
    _summarize_task_error,
)
from sqlalchemy.exc import SQLAlchemyError

pytestmark = pytest.mark.unit


class TestSummarizeTaskError:
    """摘要函数单元行为：非空保证、敏感面裁剪、截断。"""

    def test_normal_exception_keeps_message(self):
        assert _summarize_task_error(RuntimeError("模型超时炸了")) == "模型超时炸了"

    def test_empty_str_falls_back_to_class_name(self):
        """str 为空的异常回退类名——error_message 保证非空（L4 根因）。"""
        summary = _summarize_task_error(RuntimeError())
        assert summary == "RuntimeError"

    def test_sqlalchemy_error_redacted_per_n04(self):
        """DB 异常按 N-04 口径脱敏：SQL 语句/绑定参数不进任务记录。"""
        exc = SQLAlchemyError(
            "(sqlalchemy.dialects.mysql) SELECT * FROM tasks WHERE id=1 "
            "[parameters: ('1',)]"
        )
        summary = _summarize_task_error(exc)
        assert "SELECT" not in summary
        assert "parameters" not in summary
        assert "数据库访问失败" in summary
        assert "SQLAlchemyError" in summary

    def test_truncated_to_max_length(self):
        summary = _summarize_task_error(RuntimeError("x" * (MAX_ERROR_LENGTH + 500)))
        assert len(summary) <= MAX_ERROR_LENGTH


class _FakeTask:
    def __init__(self, task_id: int, status: EvaluationStatus = EvaluationStatus.PENDING):
        self.id = task_id
        self.status = status
        self.error_message = None
        self.config = {}
        self.test_set_id = 1
        self.result_storage = None
        self.set_result_minio_info = lambda **kw: None


class _FakeTaskRepo:
    def __init__(self, tasks: dict[int, _FakeTask]):
        self._tasks = tasks
        self.errors: dict[int, str] = {}
        self.statuses: dict[int, EvaluationStatus] = {}

    async def get_by_id(self, task_id: int):
        return self._tasks.get(task_id)

    async def update_status(self, task_id: int, status):
        self.statuses[task_id] = status
        self._tasks[task_id].status = status

    async def update_progress(self, task_id: int, progress):
        pass

    async def update_error(self, task_id: int, error_message: str):
        self.errors[task_id] = error_message
        self.statuses[task_id] = EvaluationStatus.FAILED
        self._tasks[task_id].error_message = error_message
        self._tasks[task_id].status = EvaluationStatus.FAILED


class _FakeTestSetRepo:
    def __init__(self, test_set_obj):
        self._test_set = test_set_obj

    async def get_by_id(self, test_set_id: int):
        return self._test_set


class _FakeSession:
    """最小后台会话桩：commit 可编程失败（模拟 pending rollback 场景）。"""

    def __init__(self, fail_commit_on: set[int] | None = None):
        self.committed = 0
        self.rolled_back = 0
        self._fail_on = set(fail_commit_on or ())

    async def commit(self):
        self.committed += 1
        if self.committed in self._fail_on:
            raise RuntimeError("session 处于 pending rollback 状态")

    async def rollback(self):
        self.rolled_back += 1

    async def execute(self, *_args, **_kwargs):
        return SimpleNamespace(all=lambda: [])

    async def flush(self):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def _test_set_obj() -> SimpleNamespace:
    ts = SimpleNamespace()
    ts.space_id = 4
    ts.kb_id = 1
    ts.filename = "cases.json"
    ts.get_minio_bucket = lambda: "bucket"
    ts.get_minio_object_name = lambda: "obj"
    return ts


def _make_service(session: _FakeSession, task_repo: _FakeTaskRepo, minio) -> EvaluationService:
    """装配只跑 _run_evaluation 所需最小依赖的 service 实例。"""
    svc = EvaluationService.__new__(EvaluationService)
    svc._session_factory = lambda: session
    svc.minio_client = minio
    svc._get_llm_client = AsyncMock(return_value=(SimpleNamespace(), "llm-x"))
    svc._get_embedding_client = AsyncMock(return_value=(SimpleNamespace(), "emb-x"))
    svc._run_attribution = AsyncMock(return_value=None)
    return svc


@pytest.fixture()
def _patched_module(monkeypatch):
    """把 repo 构造/解析器/evaluator 替换为桩，隔离真实 DB 与引擎。"""
    import novamind.features.evaluation.services.evaluation_service as es_mod

    class _FakeRetrievalEvaluator:
        def __init__(self, *args, **kwargs):
            pass

        @staticmethod
        def compute_aggregate_metrics(results, *, enable_mrr=False):
            return {}

    holders: dict[str, object] = {}

    def install(tasks: dict[int, _FakeTask], test_set_obj) -> tuple[_FakeTaskRepo, _FakeTestSetRepo]:
        task_repo = _FakeTaskRepo(tasks)
        ts_repo = _FakeTestSetRepo(test_set_obj)
        monkeypatch.setattr(es_mod, "EvaluationTaskRepository", lambda session: task_repo)
        monkeypatch.setattr(es_mod, "EvaluationTestSetRepository", lambda session: ts_repo)
        monkeypatch.setattr(es_mod, "parse_test_set", lambda content, filename: SimpleNamespace(test_cases=[], filename=filename))
        monkeypatch.setattr(es_mod, "flag_modified", lambda obj, attr: None)
        monkeypatch.setattr(es_mod, "EmbeddingEvaluator", lambda client: SimpleNamespace())
        monkeypatch.setattr(es_mod, "ClaimDecomposer", lambda *a, **k: SimpleNamespace())
        monkeypatch.setattr(es_mod, "RetrievalEvaluator", _FakeRetrievalEvaluator)
        monkeypatch.setattr(es_mod, "GenerationEvaluator", lambda *a, **k: SimpleNamespace())
        return task_repo, ts_repo

    holders["install"] = install
    return holders


class TestRunEvaluationErrorSurface:
    """失败路径：任务 FAILED 且 error_message 非空含原因；正常路径语义不回归。"""

    def test_failed_task_writes_nonempty_error_message(self, _patched_module):
        """执行桩抛错（MinIO 拉取失败）→ FAILED + error_message 含原因。"""
        task = _FakeTask(63)
        task_repo, _ = _patched_module["install"]({63: task}, _test_set_obj())
        session = _FakeSession()
        minio = SimpleNamespace(
            download_document=AsyncMock(side_effect=RuntimeError("MinIO 连接中断，测试集拉取失败")),
            upload_document=AsyncMock(),
        )
        svc = _make_service(session, task_repo, minio)

        asyncio.run(svc._run_evaluation(63, user_id=7))

        assert task_repo.statuses.get(63) == EvaluationStatus.FAILED
        assert task.error_message, "error_message 不得为空（L4 缺陷本体）"
        assert "MinIO" in task.error_message

    def test_session_broken_retry_rolls_back_and_rewrites_error(self, _patched_module):
        """落库时 session 已坏（模拟 pending rollback）→ 回滚后重写成功。"""
        task = _FakeTask(64)
        task_repo, _ = _patched_module["install"]({64: task}, _test_set_obj())
        # commit 序列：1)=RUNNING 落库成功；2)=update_error 后失败触发重试；3)=重写后成功
        session = _FakeSession(fail_commit_on={2})
        minio = SimpleNamespace(
            download_document=AsyncMock(side_effect=RuntimeError("MinIO 连接中断")),
            upload_document=AsyncMock(),
        )
        svc = _make_service(session, task_repo, minio)

        asyncio.run(svc._run_evaluation(64, user_id=7))

        assert session.rolled_back == 1
        assert task.error_message and "MinIO" in task.error_message
        assert task_repo.statuses.get(64) == EvaluationStatus.FAILED

    def test_cancelled_task_keeps_no_error_write(self, _patched_module):
        """已取消任务失败不覆盖取消语义（update_error 不被调用）。"""
        task = _FakeTask(65, status=EvaluationStatus.CANCELLED)
        task_repo, _ = _patched_module["install"]({65: task}, _test_set_obj())
        session = _FakeSession()
        minio = SimpleNamespace(
            download_document=AsyncMock(side_effect=RuntimeError("MinIO 连接中断")),
            upload_document=AsyncMock(),
        )
        svc = _make_service(session, task_repo, minio)

        asyncio.run(svc._run_evaluation(65, user_id=7))

        assert 65 not in task_repo.errors
        assert task.status == EvaluationStatus.CANCELLED

    def test_normal_completion_keeps_empty_error_message(self, _patched_module):
        """正常完成（空用例集快速路径）→ COMPLETED 且 error_message 保持为空。"""
        task = _FakeTask(66)
        task_repo, _ = _patched_module["install"]({66: task}, _test_set_obj())
        session = _FakeSession()
        minio = SimpleNamespace(
            download_document=AsyncMock(return_value=b"{}"),
            upload_document=AsyncMock(
                return_value={"bucket": "b", "object_name": "o", "etag": "e"}
            ),
        )
        svc = _make_service(session, task_repo, minio)

        asyncio.run(svc._run_evaluation(66, user_id=7))

        assert task_repo.statuses.get(66) == EvaluationStatus.COMPLETED
        assert task.error_message is None
