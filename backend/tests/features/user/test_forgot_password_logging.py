"""忘记密码链路静默异常补日志（N-12）回归测试。

不变量：
1. 防枚举语义保留：邮件失败 / 站内通知失败 / 内部（含 DB）异常时，对外恒成功
   不抛（响应语义不变）；
2. 对内必须留痕：三条 except 路径均产出 warning 日志；
3. 外层日志不带 email（防加重枚举侧信息）；
4. 邮箱不存在（正常提前返回）不产生 warning。
"""
import pytest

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
def reset_env(monkeypatch):
    """打桩 DB 会话 / UserRepository / token 生成 / 邮件 / 站内通知 / 模块日志。"""
    from types import SimpleNamespace

    state = {
        "user": None,
        "email_calls": 0,
        "email_boom": False,
        "notify_calls": 0,
        "notify_boom": False,
        "db_boom": False,
        "token_calls": 0,
    }
    fake_user = SimpleNamespace(id=66, username="alice", email="alice@example.com")
    rec = _LoggerRecorder()

    class _FakeDBCtx:
        async def __aenter__(self):
            if state["db_boom"]:
                raise ConnectionError("db down")
            return SimpleNamespace()

        async def __aexit__(self, *args):
            return False

    class _FakeRepo:
        def __init__(self, db):
            pass

        async def get_user_by_email(self, email, use_cache=False):
            return state["user"]

    class _FakeEmailService:
        @staticmethod
        async def send_reset_email(to_email, reset_link, username=""):
            state["email_calls"] += 1
            if state["email_boom"]:
                raise RuntimeError("smtp down")

    class _FakeNotificationService:
        @staticmethod
        async def notify(db, **kwargs):
            state["notify_calls"] += 1
            if state["notify_boom"]:
                raise RuntimeError("notify down")

    from novamind.features.user.services import user_service as usvc_mod

    async def _fake_token(user_id):
        state["token_calls"] += 1
        return "tok"

    monkeypatch.setattr(
        "novamind.core.database.database.get_db_session", lambda: _FakeDBCtx()
    )
    monkeypatch.setattr(usvc_mod, "UserRepository", _FakeRepo)
    monkeypatch.setattr(usvc_mod.AuthService, "generate_reset_token", staticmethod(_fake_token))
    monkeypatch.setattr(
        "novamind.features.notification.services.email_service.EmailService.send_reset_email",
        staticmethod(_FakeEmailService.send_reset_email),
    )
    monkeypatch.setattr(
        "novamind.features.notification.services.notification_service.NotificationService.notify",
        staticmethod(_FakeNotificationService.notify),
    )
    monkeypatch.setattr(usvc_mod, "logger", rec)
    state["fake_user"] = fake_user
    state["rec"] = rec
    return state


def _warnings(state, keyword: str):
    return [
        (level, msg)
        for level, msg in state["rec"].events
        if level == "warning" and keyword in msg
    ]


async def test_email_failure_logs_warning_and_still_succeeds(reset_env):
    """邮件 stub 抛错 → 不抛且 warning 留痕（对用户静默语义不变）。"""
    from novamind.features.user.services.user_service import UserService

    reset_env["user"] = reset_env["fake_user"]
    reset_env["email_boom"] = True

    await UserService.request_password_reset("alice@example.com")

    assert reset_env["email_calls"] == 1
    warnings = _warnings(reset_env, "邮件发送失败")
    assert warnings, "邮件失败必须留 warning 日志"
    assert "alice@example.com" not in warnings[0][1], "日志不得带 email"


async def test_notify_failure_logs_warning_and_still_succeeds(reset_env):
    """站内通知 stub 抛错 → 不抛且 warning 留痕。"""
    from novamind.features.user.services.user_service import UserService

    reset_env["user"] = reset_env["fake_user"]
    reset_env["notify_boom"] = True

    await UserService.request_password_reset("alice@example.com")

    assert reset_env["notify_calls"] == 1
    assert _warnings(reset_env, "站内通知记录失败"), "通知失败必须留 warning 日志"


async def test_db_failure_logs_warning_and_still_succeeds(reset_env):
    """外层连 DB 故障也吞（现状保持）但补 warning，且日志不带 email。"""
    from novamind.features.user.services.user_service import UserService

    reset_env["db_boom"] = True

    await UserService.request_password_reset("alice@example.com")

    warnings = _warnings(reset_env, "内部失败")
    assert warnings, "外层异常必须留 warning 日志"
    assert "alice@example.com" not in warnings[0][1]


async def test_unknown_email_no_warning(reset_env):
    """反例（不误伤）：邮箱不存在提前返回，无 warning。"""
    from novamind.features.user.services.user_service import UserService

    await UserService.request_password_reset("nobody@example.com")

    assert not [e for e in reset_env["rec"].events if e[0] in ("warning", "error")]
    assert reset_env["email_calls"] == 0


async def test_happy_path_sends_email_and_notify(reset_env):
    """反例（不误伤）：正常路径邮件 + 站内通知都发出，无 warning。"""
    from novamind.features.user.services.user_service import UserService

    reset_env["user"] = reset_env["fake_user"]

    await UserService.request_password_reset("alice@example.com")

    assert reset_env["token_calls"] == 1
    assert reset_env["email_calls"] == 1
    assert reset_env["notify_calls"] == 1
    assert not [e for e in reset_env["rec"].events if e[0] in ("warning", "error")]
