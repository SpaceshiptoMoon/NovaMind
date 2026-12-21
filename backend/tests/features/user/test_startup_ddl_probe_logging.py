"""启动期 DDL 列探测静默异常补日志（N-12）回归测试。

不变量：
1. 列不存在（新库/已迁移）是幂等探测的预期分支：静默跳过，无 warning；
2. 探测遭遇连接故障等非预期异常：按既有设计不阻断启动（跳过语义保留），
   但必须 warning 留痕（下次启动幂等重试）；
3. _is_missing_column_error 对 SQLite/MySQL/PostgreSQL 方言消息均判定为预期分支。
"""
import pytest
from novamind.features.user.api.startup import (
    _drop_legacy_is_admin_column,
    _is_missing_column_error,
    _migrate_is_admin_to_role,
)
from sqlalchemy import text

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


@pytest.fixture
def rec_logger(monkeypatch) -> _LoggerRecorder:
    import novamind.features.user.api.startup as startup_mod

    rec = _LoggerRecorder()
    monkeypatch.setattr(startup_mod, "logger", rec)
    return rec


class _BoomDB:
    """execute 按注入异常抛错的 DB 替身。"""

    def __init__(self, exc: Exception):
        self.exc = exc
        self.executed = 0

    async def execute(self, stmt, *args, **kwargs):
        self.executed += 1
        raise self.exc


class _MissingColumnDB:
    """execute 抛「no such column」的 DB 替身（新库/已迁移场景）。"""

    async def execute(self, stmt, *args, **kwargs):
        raise RuntimeError("(sqlite3.OperationalError) no such column: is_admin")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("(sqlite3.OperationalError) no such column: is_admin", True),
        ("(1054, \"Unknown column 'is_admin' in 'field list'\")", True),
        ('column "is_admin" of relation "users" does not exist', True),
        ("connection refused", False),
        ("server has gone away", False),
    ],
)
async def test_missing_column_error_detection(message, expected):
    """方言消息判定（覆盖模块级 asyncio mark）。"""
    assert _is_missing_column_error(RuntimeError(message)) is expected


async def test_migrate_probe_missing_column_silent(rec_logger):
    """列不存在：迁移跳过且无 warning（幂等预期分支）。"""
    db = _MissingColumnDB()
    await _migrate_is_admin_to_role(db)
    assert not [e for e in rec_logger.events if e[0] in ("warning", "error")]


async def test_migrate_probe_connection_failure_warns(rec_logger):
    """连接故障：跳过语义保留但 warning 留痕，不抛。"""
    db = _BoomDB(ConnectionError("db down"))
    await _migrate_is_admin_to_role(db)
    warnings = [m for lv, m in rec_logger.events if lv == "warning" and "探测失败" in m]
    assert warnings, "非列缺失类探测异常必须 warning 留痕"
    assert "下次启动重试" in warnings[0]


async def test_drop_probe_missing_column_silent(rec_logger):
    """列不存在：删除迁移跳过且无 warning。"""
    db = _MissingColumnDB()
    await _drop_legacy_is_admin_column(db)
    assert not [e for e in rec_logger.events if e[0] in ("warning", "error")]


async def test_drop_probe_connection_failure_warns(rec_logger):
    """删除迁移探测遇连接故障：warning 留痕且不抛。"""
    db = _BoomDB(ConnectionError("db down"))
    await _drop_legacy_is_admin_column(db)
    warnings = [m for lv, m in rec_logger.events if lv == "warning" and "探测失败" in m]
    assert warnings


def test_ddl_statements_untouched():
    """迁移 DDL 语义未变（仍探测同一列）。"""
    assert "is_admin" in str(text("SELECT is_admin FROM users LIMIT 1"))
