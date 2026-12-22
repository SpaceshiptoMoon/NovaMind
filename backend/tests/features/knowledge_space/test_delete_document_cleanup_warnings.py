"""D-9 回归：ES 停机删除文档不得假成功——返回值/响应必须携带清理 warning。

背景（docs/test-report-audit-fixes-2026-12.md D-9）：ES 停机期间删除文档，
DB 删除成功、响应仍 success=true 且无任何清理失败提示，仅日志 warning，
前端与调用方无感知。修复后 delete_document 返回非阻断性警告列表，
路由透传进 MemberActionResponse.warnings；ES 正常时 warnings 保持为空。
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
from novamind.features.knowledge_space.api.document_routes import delete_document
from novamind.features.knowledge_space.schemas.member_schema import MemberActionResponse
from novamind.features.knowledge_space.services.document_query_service import (
    DocumentQueryService,
)

pytestmark = pytest.mark.unit

ES_WARNING_SUBSTR = "ES 分块清理失败"


class _FakeSession:
    """最小 async session 桩：commit 计数；execute 返回空任务行（无活跃任务）。"""

    def __init__(self):
        self.committed = False

    async def commit(self):
        self.committed = True

    async def execute(self, *_args, **_kwargs):
        return SimpleNamespace(scalar_one_or_none=lambda: None)


class _FakeDocRepo:
    def __init__(self, document):
        self._document = document
        self.deleted_ids: list[int] = []

    async def get_by_id(self, document_id: int):
        return self._document

    async def delete(self, document_id: int):
        self.deleted_ids.append(document_id)


class _FakeEsClient:
    def __init__(self, error: Exception | None = None):
        self.error = error
        self.calls: list[dict] = []

    async def delete_document_chunks(self, *, space_id: int, document_id: int):
        self.calls.append({"space_id": space_id, "document_id": document_id})
        if self.error is not None:
            raise self.error


def _document():
    return SimpleNamespace(
        id=63,
        kb_id=1,
        space_id=4,
        uploader_id=7,
        storage={},
        get_storage_info=lambda: {},
    )


def _service(es_client: _FakeEsClient, document) -> DocumentQueryService:
    session = _FakeSession()
    service = DocumentQueryService(session=session, minio_client=None, es_client=es_client)
    doc_repo = _FakeDocRepo(document)
    service.doc_repo = doc_repo
    service.kb_repo = SimpleNamespace(
        get_by_id=AsyncMock(return_value=SimpleNamespace(space_id=4))
    )
    member = SimpleNamespace(id=1)
    member.is_active = lambda: True
    service.member_repo = SimpleNamespace(
        get_by_space_and_user=AsyncMock(return_value=member)
    )
    service.permission_service = SimpleNamespace(
        can_delete_document=lambda member: True,
        can_delete_any_document=lambda member: True,
    )
    return service


@pytest.fixture(autouse=True)
def _patch_side_channels(monkeypatch):
    """隔离删除路径的外部副作用：检索缓存、wiki 墓碑/对账/retract 入队。"""
    import novamind.features.knowledge_space.services.document_query_service as dq_mod
    import novamind.features.knowledge_space.services.wiki_retract_service as wr_mod
    import novamind.features.knowledge_space.tasks.wiki_tasks as wt_mod

    monkeypatch.setattr(dq_mod, "invalidate_kb_search_cache", AsyncMock(return_value=0))
    monkeypatch.setattr(wr_mod, "write_tombstone", AsyncMock(return_value=True))

    class _FakeRetractSvc:
        def __init__(self, *args, **kwargs):
            pass

        async def reconcile_document_removal(self, document_id: int) -> dict:
            return {"deleted": [], "stripped": []}

    monkeypatch.setattr(wr_mod, "WikiRetractService", _FakeRetractSvc)
    monkeypatch.setattr(wt_mod, "enqueue_wiki_retract", AsyncMock(return_value=None))


class TestDeleteDocumentCleanupWarnings:
    """service 级：ES 清理失败 → 删除仍成功且返回 warning；正常 → 无 warning。"""

    def test_es_cleanup_failure_surfaces_warning_and_db_delete_succeeds(self):
        """ES 停机（删除分块抛错）：删除不失败（DB 已删）且返回非空 warning。"""
        document = _document()
        es = _FakeEsClient(error=ConnectionError("connection refused"))
        service = _service(es, document)

        warnings = asyncio.run(service.delete_document(kb_id=1, document_id=63, user_id=7))

        assert service.doc_repo.deleted_ids == [63]
        assert session_committed(service)
        assert warnings and any(ES_WARNING_SUBSTR in w for w in warnings)
        assert es.calls  # ES 清理确实被尝试过

    def test_es_normal_path_returns_no_warnings(self):
        """ES 正常：删除成功且 warnings 为空（不误伤正常路径）。"""
        document = _document()
        es = _FakeEsClient()
        service = _service(es, document)

        warnings = asyncio.run(service.delete_document(kb_id=1, document_id=63, user_id=7))

        assert warnings == []
        assert service.doc_repo.deleted_ids == [63]
        assert es.calls


def session_committed(service: DocumentQueryService) -> bool:
    return service.session.committed


class _Member:
    """可写成员桩：EDITOR 及以上（非 ADMIN，走 uploader 校验分支）。"""

    def is_admin(self):
        return False

    def is_editor_or_above(self):
        return True


class TestDeleteRouteWarningsPassThrough:
    """route 级：service 的 warnings 必须透传进 MemberActionResponse.warnings。"""

    @staticmethod
    async def _call_route(service_warnings: list[str]) -> MemberActionResponse:
        document = SimpleNamespace(id=63, kb_id=1, uploader_id=7, filename="a.txt")
        svc = SimpleNamespace(
            get_document=AsyncMock(return_value=document),
            delete_document=AsyncMock(return_value=service_warnings),
        )
        audit = SimpleNamespace(log_document_delete=AsyncMock(return_value=None))
        return await delete_document(
            request=None,
            space_id=4,
            kb_id=1,
            document_id=63,
            user_id=7,
            member=_Member(),
            document_query_service=svc,
            audit_service=audit,
            db=None,
        )

    def test_route_passes_service_warnings_into_response(self, monkeypatch):
        import novamind.features.knowledge_space.api.document_routes as routes_mod

        monkeypatch.setattr(
            routes_mod, "validate_kb_writable", AsyncMock(return_value=None)
        )
        # hidden_doc_ids 检查需真实 db 会话；本测试直调路由聚焦 warnings 透传，桩掉
        monkeypatch.setattr(
            routes_mod, "_hidden_doc_ids_or_deny", AsyncMock(return_value=[])
        )
        warnings = ["ES 分块清理失败，残留索引将由下次重建索引收敛"]
        response = asyncio.run(self._call_route(warnings))
        assert response.success is True
        assert response.warnings == warnings

    def test_route_normal_path_has_empty_warnings(self, monkeypatch):
        import novamind.features.knowledge_space.api.document_routes as routes_mod

        monkeypatch.setattr(
            routes_mod, "validate_kb_writable", AsyncMock(return_value=None)
        )
        # hidden_doc_ids 检查需真实 db 会话；本测试直调路由聚焦 warnings 透传，桩掉
        monkeypatch.setattr(
            routes_mod, "_hidden_doc_ids_or_deny", AsyncMock(return_value=[])
        )
        response = asyncio.run(self._call_route([]))
        assert response.success is True
        assert response.warnings == []
