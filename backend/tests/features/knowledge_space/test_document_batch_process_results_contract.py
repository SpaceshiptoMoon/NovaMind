"""D-15 回归：批量处理 202 响应必须携带逐文档 results 数组。

回归背景：service 层 process_kb_documents 一直返回逐文档 results，
但 DocumentBatchProcessResponse schema 未声明该字段——Pydantic 静默丢弃，
前端 BatchProcessResponse 类型声明 results[] 并调 .filter/.find → TypeError，
成功 toast 不弹、轮询不启动，列表卡「待处理」。修复后 schema 补齐 results。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from novamind.core.database.base import Base
from novamind.core.database.database import get_db
from novamind.features.knowledge_space.api import document_routes
from novamind.features.knowledge_space.api.dependencies import (
    get_current_user_id,
    get_document_task_service,
    validate_space_editor,
)
from novamind.features.knowledge_space.api.document_routes import router as document_router
from novamind.features.knowledge_space.schemas.document_schema import (
    DocumentBatchProcessResponse,
)
from novamind.features.knowledge_space.services.document_task_service import (
    DocumentTaskService,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

pytestmark = pytest.mark.unit

SPACE_ID, KB_ID, USER_ID, DOC_A, DOC_B = 1, 2, 7, 11, 12
API = f"/api/v1/spaces/{SPACE_ID}/knowledge-bases/{KB_ID}/documents/process"


@pytest_asyncio.fixture
async def empty_db():
    """内存库占位（端点依赖全部打桩，不实际触表）。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=[]))
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


def _service_result() -> dict:
    """process_kb_documents 的典型成功返回（两文档受理 + 一文档跳过形态见反用例）。"""
    return {
        "task_id": 55,
        "total": 2,
        "success": 2,
        "failed": 0,
        "skipped": 0,
        "results": [
            {
                "document_id": DOC_A,
                "task_id": 55,
                "task_item_id": 501,
                "job_id": "job-a",
                "status": "processing",
                "message": "已触发处理",
            },
            {
                "document_id": DOC_B,
                "task_id": 55,
                "task_item_id": 502,
                "job_id": "job-b",
                "status": "processing",
                "message": "已触发处理",
            },
        ],
    }


def _make_app(session: AsyncSession, service_result: dict, monkeypatch) -> FastAPI:
    """最小应用：批量端点 + 服务桩（逐文档 results 由桩按 service 真实形状返回）。"""
    stub_service = SimpleNamespace(
        process_kb_documents=AsyncMock(return_value=service_result),
    )
    app = FastAPI()
    app.include_router(
        document_router,
        prefix="/api/v1/spaces/{space_id}/knowledge-bases",
    )
    app.dependency_overrides[get_current_user_id] = lambda: USER_ID
    app.dependency_overrides[validate_space_editor] = lambda: SimpleNamespace(
        id=0, is_admin=lambda: True, is_editor_or_above=lambda: True
    )
    app.dependency_overrides[get_document_task_service] = lambda: stub_service
    app.dependency_overrides[get_db] = lambda: session
    # validate_kb_writable 在路由体内直接调用（非 Depends），须替换模块面引用
    monkeypatch.setattr(
        document_routes, "validate_kb_writable",
        AsyncMock(return_value=SimpleNamespace(id=KB_ID)),
    )
    return app


@pytest.mark.asyncio
async def test_batch_process_response_contains_results(empty_db, monkeypatch):
    """正用例：202 响应含逐文档 results 数组，前端 .filter/.find 契约成立。"""
    transport = ASGITransport(app=_make_app(empty_db, _service_result(), monkeypatch))
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.post(API, json={"document_ids": [DOC_A, DOC_B]})

    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["task_id"] == 55
    assert body["success"] == 2
    results = body["results"]
    assert isinstance(results, list) and len(results) == 2
    by_id = {item["document_id"]: item for item in results}
    assert set(by_id) == {DOC_A, DOC_B}
    for item in by_id.values():
        assert item["status"] == "processing"
        assert item["message"]
        assert item["task_item_id"]
    # 前端实际消费路径：filter 出失败项 / find 定位单文档——字段齐备才不抛 TypeError
    assert [r for r in results if r["status"] == "failed"] == []
    assert next(r for r in results if r["document_id"] == DOC_A)


@pytest.mark.asyncio
async def test_batch_process_skipped_items_surface_in_results(empty_db, monkeypatch):
    """反用例不误伤：跳过/失败逐文档条目同样透出（幂等重入队形态）。"""
    result = {
        "task_id": None,
        "total": 1,
        "success": 0,
        "failed": 0,
        "skipped": 1,
        "results": [
            {"document_id": DOC_A, "status": "skipped", "message": "文档正在处理中，跳过"},
        ],
    }
    transport = ASGITransport(app=_make_app(empty_db, result, monkeypatch))
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.post(API, json={"document_ids": [DOC_A]})

    assert resp.status_code == 202
    body = resp.json()
    assert body["skipped"] == 1
    assert body["results"][0]["status"] == "skipped"


def test_schema_backward_compatible_without_results():
    """反用例：schema 直构时不传 results 仍合法（默认空列表，不破坏既有调用）。"""
    resp = DocumentBatchProcessResponse(task_id=None, total=0, success=0, failed=0, skipped=0)
    assert resp.results == []


def test_service_returns_results_in_every_path():
    """守卫：service 各返回路径都带 results 键（schema 消费的前提，防再漂移）。"""
    import inspect

    source = inspect.getsource(DocumentTaskService.process_kb_documents)
    assert source.count('"results":') >= 4, "process_kb_documents 每个返回路径必须携带 results"
