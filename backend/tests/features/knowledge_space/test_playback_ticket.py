"""播放票据（H-03）签发端点与 stream 端点票据鉴权的回归测试。

覆盖：
- /playback-ticket：签发正例（票据落 Redis、TTL/绑定值正确）、非视频 400、
  Redis 不可用 503（拒签不降级长效 token）
- /stream：有效票据 200 且 TTL 内可复用（Range 子请求）、绑定不一致 401、
  过期/不存在/值非法票据 401、无票据回落 ?token=（过渡兼容）
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import novamind.core.auth.dependencies as auth_deps
import novamind.features.knowledge_space.api.document_routes as routes_module
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from novamind.core.auth.dependencies import get_user_status_resolver
from novamind.core.database.database import get_db
from novamind.core.middleware.base_exception_handler import setup_global_exception_handlers
from novamind.features.knowledge_space.api.dependencies import (
    PLAYBACK_TICKET_TTL_SECONDS,
    get_current_user_id,
    get_document_query_service,
    get_redis_cache,
    playback_ticket_key,
)
from novamind.features.knowledge_space.api.document_routes import router

pytestmark = pytest.mark.unit

_PAYLOAD = bytes(range(32))


class _StubCache:
    """RedisCache 形状的桩：dict 存储驱动 get/setex，记录写入供签发断言。"""

    def __init__(self, store: dict[str, str] | None = None):
        self.store = store if store is not None else {}
        self.setex_calls: list[tuple[str, int, str]] = []

    async def get(self, key):
        return self.store.get(key)

    async def setex(self, key, ttl, value):
        self.setex_calls.append((key, ttl, value))
        self.store[key] = value
        return True


def _document(file_type: str = "mp4", doc_id: int = 9):
    return SimpleNamespace(
        id=doc_id, kb_id=1, filename="演示视频.mp4", file_type=file_type, file_size=len(_PAYLOAD),
    )


def _build_app(monkeypatch, document, cache):
    """只挂文档路由的极简 app；成员/KB 校验打桩（路由体内直 await，非 Depends）。"""
    app = FastAPI()
    setup_global_exception_handlers(app)
    app.include_router(router, prefix="/spaces/{space_id}/kb")

    app.dependency_overrides[get_db] = lambda: SimpleNamespace()
    app.dependency_overrides[get_current_user_id] = lambda: 1
    app.dependency_overrides[get_document_query_service] = lambda: SimpleNamespace(
        get_document=AsyncMock(return_value=document),
        open_document_range=lambda doc, start, length: iter([_PAYLOAD[start:start + length]]),
    )
    app.dependency_overrides[get_redis_cache] = lambda: cache
    app.dependency_overrides[get_user_status_resolver] = lambda: object()

    monkeypatch.setattr(
        routes_module, "ensure_space_member",
        AsyncMock(return_value=SimpleNamespace(role="editor")),
    )
    monkeypatch.setattr(routes_module, "validate_kb_access", AsyncMock(return_value=None))
    # 权限模型合并后 stream 路由的读闸门换为 ensure_space_read（内部空间查询走
    # get_db）+ hidden 清单检查（均走 db）——票据测试桩一并覆盖，防 fake session
    # 触发 AttributeError 500
    monkeypatch.setattr(
        routes_module, "ensure_space_read",
        AsyncMock(return_value=SimpleNamespace(role="editor")),
    )
    monkeypatch.setattr(
        routes_module, "get_hidden_doc_ids_strict", AsyncMock(return_value=[]),
    )
    return app


async def _request(app, method: str, url: str):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, url)


# ---------------------------------------------------------------------------
# /playback-ticket 签发
# ---------------------------------------------------------------------------


def test_issue_ticket_writes_redis_with_binding_and_ttl(monkeypatch):
    """签发正例：200 返回票据与 expires_in，Redis 写入键/TTL/user:doc 绑定值。"""
    cache = _StubCache()
    app = _build_app(monkeypatch, _document(), cache)

    resp = asyncio.run(_request(app, "POST", "/spaces/1/kb/1/documents/9/playback-ticket"))

    assert resp.status_code == 200
    body = resp.json()
    assert len(body["ticket"]) >= 32  # token_urlsafe(32) → 43 字符
    assert body["expires_in"] == PLAYBACK_TICKET_TTL_SECONDS
    assert cache.setex_calls == [
        (playback_ticket_key(body["ticket"]), PLAYBACK_TICKET_TTL_SECONDS, "1:9"),
    ]
    assert cache.store[playback_ticket_key(body["ticket"])] == "1:9"


def test_issue_ticket_rejects_non_video_document(monkeypatch):
    """反例：非视频类型签发 → 400 INVALID_PARAMETER，不写 Redis。"""
    cache = _StubCache()
    app = _build_app(monkeypatch, _document(file_type="pdf"), cache)

    resp = asyncio.run(_request(app, "POST", "/spaces/1/kb/1/documents/9/playback-ticket"))

    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "INVALID_PARAMETER"
    assert cache.setex_calls == []


def test_issue_ticket_rejected_when_redis_unavailable(monkeypatch):
    """反例：Redis 不可用 → 503 拒签，不降级为长效 token URL（失败方向安全）。"""
    app = _build_app(monkeypatch, _document(), None)

    resp = asyncio.run(_request(app, "POST", "/spaces/1/kb/1/documents/9/playback-ticket"))

    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "PLAYBACK_TICKET_UNAVAILABLE"


# ---------------------------------------------------------------------------
# /stream 票据鉴权
# ---------------------------------------------------------------------------


def _seed_ticket(cache: _StubCache, document_id: int = 9, user_id: int = 1) -> str:
    ticket = "ticket-" + "a" * 32
    cache.store[playback_ticket_key(ticket)] = f"{user_id}:{document_id}"
    return ticket


def test_stream_with_valid_ticket_returns_full_200(monkeypatch):
    """正例：有效票据（绑定一致）→ 200 全量流；JWT 头与 ?token= 都不需要。"""
    cache = _StubCache()
    ticket = _seed_ticket(cache)
    app = _build_app(monkeypatch, _document(), cache)

    resp = asyncio.run(_request(app, "GET", f"/spaces/1/kb/1/documents/9/stream?ticket={ticket}"))

    assert resp.status_code == 200
    assert resp.content == _PAYLOAD


def test_stream_ticket_reusable_within_ttl(monkeypatch):
    """TTL 内复用：<video> seek 会发多次 Range 子请求，同票据两次请求均 200。"""
    cache = _StubCache()
    ticket = _seed_ticket(cache)
    app = _build_app(monkeypatch, _document(), cache)

    async def _two_range_requests():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first = await client.get(
                f"/spaces/1/kb/1/documents/9/stream?ticket={ticket}",
                headers={"Range": "bytes=0-3"},
            )
            second = await client.get(
                f"/spaces/1/kb/1/documents/9/stream?ticket={ticket}",
                headers={"Range": "bytes=4-7"},
            )
        return first, second

    first, second = asyncio.run(_two_range_requests())

    assert first.status_code == 206 and second.status_code == 206
    assert first.content == _PAYLOAD[0:4] and second.content == _PAYLOAD[4:8]
    # 票据未被消费删除（可复用语义）
    assert playback_ticket_key(ticket) in cache.store


def test_stream_ticket_bound_to_other_document_rejected(monkeypatch):
    """反例：票据绑定别的文档 → 401，不落存储读取。"""
    cache = _StubCache()
    ticket = _seed_ticket(cache, document_id=8)  # 绑定 doc 8，路径请求 doc 9
    app = _build_app(monkeypatch, _document(), cache)

    resp = asyncio.run(_request(app, "GET", f"/spaces/1/kb/1/documents/9/stream?ticket={ticket}"))

    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "AUTHENTICATION_FAILED"


@pytest.mark.parametrize("stored", [None, "not-a-number", "1", ":9", "x:y"])
def test_stream_invalid_ticket_shapes_rejected(monkeypatch, stored):
    """反例矩阵：过期/不存在（None）与值非法（缺分隔/非数字）一律 401。"""
    cache = _StubCache()
    ticket = "ticket-" + "b" * 32
    if stored is not None:
        cache.store[playback_ticket_key(ticket)] = stored
    app = _build_app(monkeypatch, _document(), cache)

    resp = asyncio.run(_request(app, "GET", f"/spaces/1/kb/1/documents/9/stream?ticket={ticket}"))

    assert resp.status_code == 401


def test_stream_without_ticket_falls_back_to_query_token(monkeypatch):
    """过渡兼容：无票据时 ?token= 回落媒体鉴权（校验强度与原语义一致）。"""
    seen: list[str] = []

    async def fake_resolve(token, resolver, *, enforce_password_change=False, request=None):
        seen.append(token)
        return {"id": 7, "username": "u"}

    monkeypatch.setattr(auth_deps, "_resolve_user_from_token", fake_resolve)
    app = _build_app(monkeypatch, _document(), _StubCache())

    resp = asyncio.run(_request(app, "GET", "/spaces/1/kb/1/documents/9/stream?token=query-jwt"))

    assert resp.status_code == 200
    assert resp.content == _PAYLOAD
    assert seen == ["query-jwt"]
