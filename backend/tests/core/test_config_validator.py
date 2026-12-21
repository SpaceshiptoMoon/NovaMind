"""SecurityConfigValidator 各检查项的归一化与判定行为。

L-05 回归锚点：admin.password 为 None（YAML ${ADMIN_PASSWORD} 在 env 缺失时
的解析形态）不得抛 AttributeError，须产出 CRITICAL 并短路复杂度检查。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from novamind.core.security.config_validator import SecurityConfigValidator

pytestmark = pytest.mark.unit


def _make_config(
    *,
    secret_key="s3cure-jwt-secret-key-for-tests-0123456789abcdef",
    admin_password="Admin@12345",
    db_password="db-pass",
    minio_access_key="minio-root-user",
    minio_secret_key="minio-root-password",
):
    """构造覆盖各检查项的最小 AppConfig 形状（鸭子类型，避免拉起全局配置）。"""
    return SimpleNamespace(
        security=SimpleNamespace(secret_key=secret_key),
        admin=SimpleNamespace(password=admin_password),
        database=SimpleNamespace(password=db_password),
        minio=SimpleNamespace(access_key=minio_access_key, secret_key=minio_secret_key),
        cors_origins="http://localhost",
    )


def _admin_issues(issues):
    return [i for i in issues if i.category == "PASSWORD"]


def test_admin_password_none_yields_critical_without_raising() -> None:
    """正例：admin.password=None 不抛异常，产出 CRITICAL「管理员密码未配置」。"""
    validator = SecurityConfigValidator()
    issues = validator.validate(_make_config(admin_password=None))

    critical = [i for i in _admin_issues(issues) if i.level == "CRITICAL"]
    assert len(critical) == 1
    assert "未配置" in critical[0].message
    # 空值短路：不叠加复杂度 WARNING（长度/大写字母检查不运行）
    assert all(i.level != "WARNING" for i in _admin_issues(issues))


def test_admin_password_empty_string_yields_critical() -> None:
    """正例（空串形态）：与 None 同判——空密码不进复杂度检查。"""
    validator = SecurityConfigValidator()
    issues = validator.validate(_make_config(admin_password=""))

    critical = [i for i in _admin_issues(issues) if i.level == "CRITICAL"]
    assert len(critical) == 1


def test_admin_password_strong_password_no_critical_and_checks_run() -> None:
    """反例：正常强密码无 CRITICAL，复杂度检查照常运行（无任何 PASSWORD issue）。"""
    validator = SecurityConfigValidator()
    issues = validator.validate(_make_config(admin_password="Str0ng!Pass"))

    assert _admin_issues(issues) == []


def test_admin_password_weak_password_still_flagged() -> None:
    """反例相邻场景：弱密码/低复杂度路径未被归一化改动误伤。"""
    validator = SecurityConfigValidator()
    issues = validator.validate(_make_config(admin_password="admin"))

    assert any(i.level == "CRITICAL" for i in _admin_issues(issues))
    # 复杂度检查在非空弱密码上照常运行（长度不足 + 未含大写）
    assert any("长度" in i.message for i in _admin_issues(issues))
    assert any("大写" in i.message for i in _admin_issues(issues))
