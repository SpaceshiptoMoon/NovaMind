"""登录 429 文案语境化（D-19）回归。

D-19 缺陷：登录端点 IP 限流 429 文案是通用「请求过于频繁，请稍后再试」，与
账户级节流 401「登录失败次数过多，请稍后再试」并存时，快速重试用户先见前者，
无法区分是被限流还是密码错误。修复：slowapi 0.1.9 的 limit(error_message=)
支持 per-route 自定义文案——登录/刷新令牌路由传「登录尝试过于频繁，请稍后再试」，
全局处理器优先透出路由自定义文案，其余被限流端点保持通用文案。

不变量：
1. 登录/刷新路由 429 message = 登录语境文案；
2. 无 error_message 的路由 429 message 保持通用文案（不误伤）；
3. 限流计数/窗口语义不回归（窗口内放行、超限即 429）；
4. Retry-After / X-RateLimit-Limit 头在自定义文案下仍正确（从规范 limit 串解析）。
"""
import json

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from novamind.core.middleware.rate_limit import (
    LOGIN_LIMIT_MESSAGE,
    RateLimits,
    _get_error_message,
    get_limiter,
    rate_limit_exceeded_handler,
)
from slowapi.errors import RateLimitExceeded
from starlette.requests import Request as StarletteRequest

pytestmark = pytest.mark.unit

LOGIN_PATH = "/api/v1/user/users/login"


class _StubUserService:
    """打桩用户服务：登录一律 401（走不到真实 DB，限流检查在依赖解析后触发）。"""

    async def login_user(self, username: str, password: str, ip_address=None):
        raise HTTPException(status_code=401, detail="用户名或密码错误")


@pytest.fixture
def isolated_limiter(monkeypatch):
    """把进程级限流单例的存储重指为一次性内存存储（与真实 Redis 配置隔离，
    计数从零开始）。路由装饰器在 import 时绑定的是同一单例对象，属性替换
    即可让其生效。"""
    import novamind.core.middleware.rate_limit as rl
    from limits.storage import MemoryStorage
    from limits.strategies import STRATEGIES

    limiter = rl.get_limiter()
    storage = MemoryStorage()
    monkeypatch.setattr(limiter, "_storage", storage)
    monkeypatch.setattr(limiter, "_limiter", STRATEGIES["fixed-window"](storage))
    monkeypatch.setattr(limiter, "_storage_dead", False)
    return limiter


def _make_login_app() -> FastAPI:
    """最小应用：真实 user 路由（真实 LOGIN 限流装饰器链）+ 注册限流处理器。"""
    from fastapi.testclient import TestClient  # noqa: F401  仅确保 starlette 就绪
    from novamind.core.middleware.rate_limit import RateLimitExceeded as _RLE
    from novamind.features.user.api import dependencies as user_deps
    from novamind.features.user.api.user_routes import router as user_router

    app = FastAPI()
    app.include_router(user_router, prefix="/api/v1/user")
    app.add_exception_handler(_RLE, rate_limit_exceeded_handler)
    app.dependency_overrides[user_deps.get_user_service] = lambda: _StubUserService()
    return app


@pytest.mark.asyncio
async def test_login_429_message_contextualized(isolated_limiter):
    """核心修复点：同 IP 连续 6 次登录，第 6 次 429 文案为登录语境句。"""
    app = _make_login_app()
    statuses = []
    last_body = None
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        for _ in range(6):
            resp = await client.post(
                LOGIN_PATH,
                json={"username": "someone", "password": "wrong"},
            )
            statuses.append(resp.status_code)
            if resp.status_code == 429:
                last_body = resp.json()

    assert statuses[:5] == [401] * 5, f"窗口内前 5 次应 401（实际 {statuses}）"
    assert statuses[5] == 429, f"第 6 次应 429（实际 {statuses}）"
    assert last_body is not None
    assert last_body["error"]["message"] == LOGIN_LIMIT_MESSAGE, (
        f"登录 429 文案应为「{LOGIN_LIMIT_MESSAGE}」，实际 {last_body['error']['message']}"
    )
    assert last_body["error"]["code"] == "RATE_LIMIT_EXCEEDED"
    assert last_body["error"]["retry_after"] >= 1, "retry_after 语义不回归"


@pytest.mark.asyncio
async def test_login_429_headers_survive_custom_message(isolated_limiter):
    """限流头不回归：X-RateLimit-Limit 从规范 limit 串解析（自定义文案不破坏）。"""
    app = _make_login_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        for _ in range(6):
            resp = await client.post(
                LOGIN_PATH,
                json={"username": "someone", "password": "wrong"},
            )
    assert resp.status_code == 429
    assert resp.headers.get("Retry-After", "").isdigit(), "Retry-After 头缺失"
    assert resp.headers.get("X-RateLimit-Limit") == str(
        int(RateLimits.LOGIN.split("/")[0])
    ), f"X-RateLimit-Limit 应为 5，实际 {resp.headers.get('X-RateLimit-Limit')}"


@pytest.mark.asyncio
async def test_generic_route_keeps_default_message(isolated_limiter):
    """反用例（不误伤）：无 error_message 的被限流路由保持通用文案；
    同时验证计数/窗口语义（窗口内放行、超限即 429）。"""
    app = FastAPI()

    @app.get("/generic")
    @get_limiter().limit("3/minute")  # 紧窗口：3 次放行、第 4 次 429
    async def generic(request: StarletteRequest):
        return {"ok": True}

    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)

    statuses = []
    last_body = None
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        for _ in range(4):
            resp = await client.get("/generic")
            statuses.append(resp.status_code)
            if resp.status_code == 429:
                last_body = resp.json()

    assert statuses[:3] == [200] * 3, f"窗口内前 3 次应 200（实际 {statuses}）"
    assert statuses[3] == 429
    assert last_body["error"]["message"] == "请求过于频繁，请稍后再试", (
        f"非登录路由应保持通用文案，实际 {last_body['error']['message']}"
    )


class _FakeLimit:
    """手搓 Limit 桩：只带 error_message / limit 两字段（处理器只读这两个）。"""

    def __init__(self, error_message, limit_str="5 per 1 minute"):
        class _Item:
            def __str__(self):
                return limit_str

            def get_expiry(self):
                return 60

        self.error_message = error_message
        self.limit = _Item()


class _FakeExc(RateLimitExceeded):
    """绕过 slowapi 构造器直接注入 Limit 桩（detail 与真实 RateLimitExceeded
    同构：error_message 设置时 detail 为文案，否则为规范 limit 串）。"""

    def __init__(self, fake_limit):
        self.limit = fake_limit
        self.detail = (
            fake_limit.error_message
            if isinstance(fake_limit.error_message, str)
            else str(fake_limit.limit)
        )


def _fake_request() -> StarletteRequest:
    scope = {
        "type": "http", "method": "POST", "path": "/x",
        "headers": [], "client": ("127.0.0.1", 1234), "query_string": b"",
    }
    return StarletteRequest(scope)


def test_handler_message_prefers_string_error_message():
    """处理器单测：字符串 error_message 优先透出。"""
    body = rate_limit_exceeded_handler(
        _fake_request(), _FakeExc(_FakeLimit("自定义文案")),
    )
    assert body.body is not None
    assert json.loads(body.body)["error"]["message"] == "自定义文案"


def test_handler_message_supports_callable_error_message():
    """处理器单测：可调用 error_message 取返回值。"""
    body = rate_limit_exceeded_handler(
        _fake_request(), _FakeExc(_FakeLimit(lambda: "可调用文案")),
    )
    assert json.loads(body.body)["error"]["message"] == "可调用文案"


def test_handler_message_fallback_generic_when_unset():
    """处理器单测：无 error_message 回退通用文案。"""
    body = rate_limit_exceeded_handler(
        _fake_request(), _FakeExc(_FakeLimit(None)),
    )
    assert json.loads(body.body)["error"]["message"] == "请求过于频繁，请稍后再试"


def test_handler_callable_failure_falls_back_generic():
    """处理器单测：可调用文案抛错时回退通用文案（不炸 429 通道）。"""
    def _boom():
        raise RuntimeError("boom")

    body = rate_limit_exceeded_handler(
        _fake_request(), _FakeExc(_FakeLimit(_boom)),
    )
    assert json.loads(body.body)["error"]["message"] == "请求过于频繁，请稍后再试"


def test_get_error_message_none_limit_safe():
    """异常缺 limit 属性时安全回退通用文案。"""
    class _Bare:
        pass

    assert _get_error_message(_Bare()) == "请求过于频繁，请稍后再试"
