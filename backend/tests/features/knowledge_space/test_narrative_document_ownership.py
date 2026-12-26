"""审计 V-1 回归：narrative GET/POST 必须校验文档属于路径 KB（跨空间 IDOR）。

原缺陷：两端点只校验路径空间的访问门与 KB∈空间，从不校验 document.kb_id == kb_id——
外空间文档 ID 可经本空间可读/可写路径越权读叙事记录 / 触发合成任务。
同文件 parsed-text 等端点早有该校验，narrative 补齐到同一口径（404 归义，不暴露存在性）。

附带：playback-ticket 签发端补 hidden_doc_ids 校验（纵深防御，stream 端原有兜底）。

正反两用例原则：跨 KB 拒绝（反）+ 同 KB 放行不误拒（正）。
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

from novamind.features.knowledge_space.api import document_routes as dr
from novamind.features.knowledge_space.exceptions import DocumentNotFoundError

pytestmark = pytest.mark.unit


def _doc(kb_id: int, doc_id: int = 1406):
    return SimpleNamespace(id=doc_id, kb_id=kb_id, space_id=233,
                           file_type="mp4", owner_id=222)  # file_type=扩展名（_VIDEO_MIME_TYPES 键口径）


def _svc(doc):
    """DocumentQueryService 桩：get_document 返回给定文档。"""
    return SimpleNamespace(get_document=AsyncMock(return_value=doc))


def _patch_guards(monkeypatch, hidden: list[int] | None = None):
    """桩掉路由模块级守卫依赖：空间/KB 门放行，hidden 清单可注入。"""
    monkeypatch.setattr(dr, "validate_kb_access", AsyncMock(return_value=None))
    monkeypatch.setattr(dr, "validate_space_access", AsyncMock(return_value=None))
    monkeypatch.setattr(dr, "ensure_space_member", AsyncMock(return_value=None))
    monkeypatch.setattr(dr, "_hidden_doc_ids_or_deny",
                        AsyncMock(return_value=hidden or []))


# ========== narrative GET（读面） ==========


def test_get_narrative_rejects_cross_kb_document(monkeypatch):
    """反例：文档属于 KB 255，路径声称 KB 252 → 404，且不触达叙事查询。"""
    _patch_guards(monkeypatch)
    from novamind.features.knowledge_space.services import video_narrative_service as vns

    spy = AsyncMock(return_value=None)
    monkeypatch.setattr(vns.VideoNarrativeService, "get_by_document", spy)

    raised = False
    try:
        asyncio.run(dr.get_video_narrative(
            space_id=233, kb_id=252, document_id=1406,
            _access=None, user_id=10,
            document_query_service=_svc(_doc(kb_id=255)),
            db=object(),
        ))
    except DocumentNotFoundError:
        raised = True
    assert raised, "跨 KB 文档的叙事读取应被归属校验拒绝（404 归义）"
    spy.assert_not_awaited(), "拒绝路径不得触达叙事记录查询（不泄露存在性）"


def test_get_narrative_allows_same_kb_document(monkeypatch):
    """正例：归属一致时正常放行，未生成返回 not_generated 空对象（不误拒）。"""
    _patch_guards(monkeypatch)
    from novamind.features.knowledge_space.services import video_narrative_service as vns

    monkeypatch.setattr(vns.VideoNarrativeService, "get_by_document",
                        AsyncMock(return_value=None))
    result = asyncio.run(dr.get_video_narrative(
        space_id=233, kb_id=252, document_id=1406,
        _access=None, user_id=10,
        document_query_service=_svc(_doc(kb_id=252)),
        db=object(),
    ))
    assert result["status"] == "not_generated" and result["exists"] is False


def test_get_narrative_hidden_document_404(monkeypatch):
    """hidden 文档按不存在处理（原有语义，防修复回归）。"""
    _patch_guards(monkeypatch, hidden=[1406])
    raised = False
    try:
        asyncio.run(dr.get_video_narrative(
            space_id=233, kb_id=252, document_id=1406,
            _access=None, user_id=10,
            document_query_service=_svc(_doc(kb_id=252)),
            db=object(),
        ))
    except DocumentNotFoundError:
        raised = True
    assert raised, "hidden 文档的叙事读取应按不存在拒绝"


# ========== narrative POST（写面） ==========


def test_post_narrative_rejects_cross_kb_document(monkeypatch):
    """反例：外空间文档 ID 塞进本空间可写路径 → 404，且不入队合成任务。"""
    _patch_guards(monkeypatch)
    from novamind.features.knowledge_space.tasks import video_narrative_task as vnt

    enqueue_spy = AsyncMock(return_value="job-1")
    monkeypatch.setattr(vnt, "enqueue_narrative_synthesis", enqueue_spy)

    raised = False
    try:
        asyncio.run(dr.generate_video_narrative(
            space_id=233, kb_id=252, document_id=1406, llm_model="m1",
            user_id=10, member=None,
            document_query_service=_svc(_doc(kb_id=255)),
            db=object(),
        ))
    except DocumentNotFoundError:
        raised = True
    assert raised, "跨 KB 文档的合成触发应被归属校验拒绝"
    enqueue_spy.assert_not_awaited(), "拒绝路径不得入队合成任务（不消耗他人配额）"


def test_post_narrative_allows_same_kb_document(monkeypatch):
    """正例：归属一致时正常入队（不误拒）。"""
    _patch_guards(monkeypatch)
    from novamind.features.knowledge_space.tasks import video_narrative_task as vnt

    monkeypatch.setattr(vnt, "enqueue_narrative_synthesis",
                        AsyncMock(return_value="job-1"))
    result = asyncio.run(dr.generate_video_narrative(
        space_id=233, kb_id=252, document_id=1406, llm_model="m1",
        user_id=10, member=None,
        document_query_service=_svc(_doc(kb_id=252)),
        db=object(),
    ))
    assert result["status"] == "queued" and result["job_id"] == "job-1"


# ========== playback-ticket hidden（纵深防御） ==========


def test_playback_ticket_hidden_document_not_issued(monkeypatch):
    """反例：对成员隐藏的视频文档签发票据 → 404（签发口即拦，不等 stream）。"""
    _patch_guards(monkeypatch, hidden=[1406])
    cache = SimpleNamespace(setex=AsyncMock(return_value=True))

    raised = False
    try:
        asyncio.run(dr.issue_playback_ticket(
            space_id=233, kb_id=252, document_id=1406,
            user_id=10, document_query_service=_svc(_doc(kb_id=252)),
            cache=cache, db=object(),
        ))
    except DocumentNotFoundError:
        raised = True
    assert raised, "hidden 文档的播放票据应按不存在拒绝"
    cache.setex.assert_not_awaited(), "拒绝路径不得落票据"


def test_playback_ticket_visible_document_issued(monkeypatch):
    """正例：未隐藏的视频文档正常签发（不误伤相邻正常场景）。"""
    _patch_guards(monkeypatch, hidden=[])
    cache = SimpleNamespace(setex=AsyncMock(return_value=True))
    ticket = asyncio.run(dr.issue_playback_ticket(
        space_id=233, kb_id=252, document_id=1406,
        user_id=10, document_query_service=_svc(_doc(kb_id=252)),
        cache=cache, db=object(),
    ))
    assert ticket.ticket and ticket.expires_in > 0
