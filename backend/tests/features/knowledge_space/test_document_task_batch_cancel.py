"""批次取消（cancel_batch / POST document-tasks/{task_id}/cancel）正反用例与 API 契约。

回归背景：批次任务原先只能逐文档取消（或裸 SQL 改状态），缺批次级取消端点。
cancel_batch 与单文档取消同机制（Redis 取消标记 + arq abort + refresh_summary 收敛），
但作用域为整批活跃项，终态项（已完成/失败/已取消）不回滚。
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import pytest
from novamind.features.knowledge_space.exceptions import (
    DocumentNotFoundError,
    InvalidParameterError,
)
from novamind.features.knowledge_space.models.document_task import TaskStatus
from novamind.features.knowledge_space.models.document_task_batch import BatchStatus
from novamind.features.knowledge_space.schemas.document_task_schema import (
    DocumentTaskBatchCancelResponse,
)
from novamind.features.knowledge_space.services.document_task_service import DocumentTaskService

pytestmark = pytest.mark.unit

SPACE_ID, KB_ID, TASK_ID = 1, 2, 55


def _make_item(item_id: int, document_id: int, status: TaskStatus) -> SimpleNamespace:
    """构造带 mark_cancelled 记录器的任务项桩。"""
    return SimpleNamespace(
        id=item_id, document_id=document_id, status=status, mark_cancelled=Mock()
    )


def _make_service():
    """构造带桩仓库的 service（__new__ 绕过构造器，镜像 ownership_guard 模式）。"""
    service = DocumentTaskService.__new__(DocumentTaskService)
    service.session = SimpleNamespace(flush=AsyncMock())  # autoflush=False 会话的显式 flush 桩
    service.logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    service._task_backend = lambda: "stream"
    return service


def test_cancel_batch_cancels_only_active_items():
    """正例：混合批次仅活跃项被取消，完成项不动，Redis 标记只对活跃文档，批次行收敛。"""
    async def _run():
        items = [
            _make_item(1, 11, TaskStatus.PENDING),
            _make_item(2, 12, TaskStatus.PROCESSING),
            _make_item(3, 13, TaskStatus.COMPLETED),
            _make_item(4, 14, TaskStatus.FAILED),
        ]
        batch = SimpleNamespace(id=TASK_ID, space_id=SPACE_ID, kb_id=KB_ID, status=BatchStatus.PROCESSING)
        refresh = AsyncMock(return_value=SimpleNamespace(status=BatchStatus.CANCELLED))

        service = _make_service()
        fake_batch_repo = SimpleNamespace(
            get_by_id=AsyncMock(return_value=batch), refresh_summary=refresh
        )
        fake_task_repo = SimpleNamespace(list_by_batch=AsyncMock(return_value=items))

        import novamind.features.knowledge_space.services.document_task_service as svc_module
        import novamind.features.knowledge_space.services.document_task_tracking as tracking

        with (
            patch.object(svc_module, "DocumentTaskBatchRepository", lambda session: fake_batch_repo),
            patch.object(svc_module, "DocumentTaskRepository", lambda session: fake_task_repo),
            patch.object(tracking, "mark_document_cancelled", AsyncMock()) as mark_cancelled,
            patch.object(tracking, "get_job_id_for_document", AsyncMock(return_value=None)),
        ):
            result = await DocumentTaskService.cancel_batch(
                service, TASK_ID, kb_id=KB_ID, space_id=SPACE_ID
            )

        assert result == {"task_id": TASK_ID, "cancelled": 2, "status": int(BatchStatus.CANCELLED)}
        # 仅 PENDING/PROCESSING 项被置取消，终态项不动
        assert items[0].mark_cancelled.called and items[1].mark_cancelled.called
        assert not items[2].mark_cancelled.called and not items[3].mark_cancelled.called
        # Redis 取消标记只对活跃文档
        marked = {call.args[0] for call in mark_cancelled.await_args_list}
        assert marked == {11, 12}
        refresh.assert_awaited_once_with(TASK_ID)

    asyncio.run(_run())


def test_cancel_batch_rejects_fully_terminal_batch():
    """反例不误伤：全终态批次应拒绝（抛 InvalidParameterError），不写任何状态。"""
    async def _run():
        items = [_make_item(1, 11, TaskStatus.COMPLETED), _make_item(2, 12, TaskStatus.CANCELLED)]
        batch = SimpleNamespace(id=TASK_ID, space_id=SPACE_ID, kb_id=KB_ID, status=BatchStatus.COMPLETED)
        service = _make_service()
        fake_batch_repo = SimpleNamespace(
            get_by_id=AsyncMock(return_value=batch), refresh_summary=AsyncMock()
        )
        fake_task_repo = SimpleNamespace(list_by_batch=AsyncMock(return_value=items))

        import novamind.features.knowledge_space.services.document_task_service as svc_module

        with (
            patch.object(svc_module, "DocumentTaskBatchRepository", lambda session: fake_batch_repo),
            patch.object(svc_module, "DocumentTaskRepository", lambda session: fake_task_repo),
        ):
            raised = False
            try:
                await DocumentTaskService.cancel_batch(
                    service, TASK_ID, kb_id=KB_ID, space_id=SPACE_ID
                )
            except InvalidParameterError:
                raised = True

        assert raised, "全终态批次应拒绝取消"
        assert not fake_batch_repo.refresh_summary.called, "拒绝路径不得触碰批次行"

    asyncio.run(_run())


def test_cancel_batch_rejects_cross_kb_batch():
    """反例：批次不属于路径中的 (kb_id, space_id) 应抛 DocumentNotFoundError（防越权）。"""
    async def _run():
        batch = SimpleNamespace(id=TASK_ID, space_id=2, kb_id=2, status=BatchStatus.PROCESSING)
        service = _make_service()
        fake_batch_repo = SimpleNamespace(get_by_id=AsyncMock(return_value=batch))

        import novamind.features.knowledge_space.services.document_task_service as svc_module

        with patch.object(
            svc_module, "DocumentTaskBatchRepository", lambda session: fake_batch_repo
        ):
            raised = False
            try:
                await DocumentTaskService.cancel_batch(
                    service, TASK_ID, kb_id=1, space_id=1
                )
            except DocumentNotFoundError:
                raised = True

        assert raised, "跨知识库取消应被归属校验拒绝"

    asyncio.run(_run())


def test_cancel_batch_response_schema_defaults():
    """契约：schema 直构时 message 有默认值，响应体三字段齐备（前端消费前提）。"""
    resp = DocumentTaskBatchCancelResponse(task_id=TASK_ID, cancelled=2, status=5)
    assert resp.message == "取消信号已发送"
    assert resp.cancelled == 2 and resp.status == 5


def test_cancel_batch_route_contract():
    """契约：POST document-tasks/{task_id}/cancel 返回 200 且响应体字段齐备。"""
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from novamind.core.database.database import get_db
    from novamind.features.knowledge_space.api import document_routes
    from novamind.features.knowledge_space.api.dependencies import (
        get_current_user_id,
        get_document_task_service,
        validate_space_editor,
    )
    from novamind.features.knowledge_space.api.document_routes import router as document_router

    async def _run():
        stub_service = SimpleNamespace(
            cancel_batch=AsyncMock(
                return_value={"task_id": TASK_ID, "cancelled": 2, "status": 5}
            ),
        )
        app = FastAPI()
        app.include_router(
            document_router,
            # prefix 用占位符字符串（参数注入路由模板），请求 URL 才用具体值
            prefix="/api/v1/spaces/{space_id}/knowledge-bases",
        )
        app.dependency_overrides[get_current_user_id] = lambda: 7
        app.dependency_overrides[validate_space_editor] = lambda: SimpleNamespace(
            id=0, is_admin=lambda: True, is_editor_or_above=lambda: True
        )
        app.dependency_overrides[get_document_task_service] = lambda: stub_service
        app.dependency_overrides[get_db] = lambda: object()
        # validate_kb_writable 在路由体内直接调用（非 Depends），须替换模块面引用
        import novamind.features.knowledge_space.api.document_routes as routes_module
        routes_module.validate_kb_writable = AsyncMock(
            return_value=SimpleNamespace(id=KB_ID)
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://t") as client:
            resp = await client.post(
                f"/api/v1/spaces/{SPACE_ID}/knowledge-bases/{KB_ID}/document-tasks/{TASK_ID}/cancel"
            )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["task_id"] == TASK_ID
        assert body["cancelled"] == 2
        assert body["status"] == 5
        assert body["message"]
        stub_service.cancel_batch.assert_awaited_once_with(
            TASK_ID, kb_id=KB_ID, space_id=SPACE_ID
        )

    asyncio.run(_run())
