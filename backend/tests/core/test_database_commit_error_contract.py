"""get_db_session commit 失败契约（N-12）回归测试。

不变量（失败方向安全）：
1. commit 抛 InterfaceError（连接断开）→ 上抛且落 error 日志——不得静默假装成功；
2. commit 期间到达 CancelledError → 上抛且不落 error 日志（取消契约不被污染）；
3. 正常 commit → 无异常、无 error 日志。
"""
import asyncio

import pytest
from sqlalchemy.exc import InterfaceError

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class _LoggerRecorder:
    """structlog 渲染直写 stdout（绕过 stdlib root logger），caplog 捕获不可靠——
    直接替换模块 logger 为录制桩，按 (level, event) 断言。"""

    def __init__(self):
        self.events: list[tuple[str, str]] = []

    def _rec(self, level, event, **kw):
        self.events.append((level, event))

    def debug(self, event, **kw):
        self._rec("debug", event, **kw)

    def info(self, event, **kw):
        self._rec("info", event, **kw)

    def warning(self, event, **kw):
        self._rec("warning", event, **kw)

    def error(self, event, **kw):
        self._rec("error", event, **kw)


class _FakeSession:
    """async CM 形状的会话替身：commit/rollback/close 可控。"""

    def __init__(self, commit_exc: Exception | None = None):
        self.commit_exc = commit_exc
        self.commits = 0
        self.rollbacks = 0

    async def commit(self):
        self.commits += 1
        if self.commit_exc is not None:
            raise self.commit_exc

    async def rollback(self):
        self.rollbacks += 1

    async def close(self):
        return None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _install_session(monkeypatch, session: _FakeSession) -> _LoggerRecorder:
    from novamind.core.database import database as db_mod

    class _Factory:
        def __call__(self):
            return session

    rec = _LoggerRecorder()
    monkeypatch.setattr(db_mod, "get_session_factory", lambda: _Factory())
    monkeypatch.setattr(db_mod, "logger", rec)
    return rec


async def test_interface_error_on_commit_propagates(monkeypatch):
    """commit 抛 InterfaceError → 上抛且 error 日志留痕。"""
    from novamind.core.database.database import get_db_session

    session = _FakeSession(commit_exc=InterfaceError("connection lost", None, None))
    rec = _install_session(monkeypatch, session)

    with pytest.raises(InterfaceError):
        async with get_db_session() as db:
            pass

    assert session.commits == 1
    errors = [(lv, m) for lv, m in rec.events if lv == "error" and "commit 失败" in m]
    assert errors, "连接断开的 commit 失败必须落 error 日志（不得静默假装成功）"


async def test_cancelled_error_on_commit_propagates_without_error_log(monkeypatch):
    """commit 抛 CancelledError → 上抛且不落 error 日志（取消语义不被污染）。"""
    from novamind.core.database.database import get_db_session

    session = _FakeSession(commit_exc=asyncio.CancelledError())
    rec = _install_session(monkeypatch, session)

    with pytest.raises(asyncio.CancelledError):
        async with get_db_session() as db:
            pass

    assert session.commits == 1
    assert not [e for e in rec.events if e[0] in ("error", "warning")], (
        "取消路径不得落 error/warning 日志（取消契约与故障日志分离）"
    )


async def test_normal_commit_no_error_log(monkeypatch):
    """反例（不误伤）：正常 commit 无异常、无 error 日志。"""
    from novamind.core.database.database import get_db_session

    session = _FakeSession()
    rec = _install_session(monkeypatch, session)

    async with get_db_session() as db:
        pass

    assert session.commits == 1
    assert not [e for e in rec.events if e[0] == "error"]
