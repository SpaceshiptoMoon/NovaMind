"""模板占位值清单同步与占位值判定行为（M-05 回归）。

防清单漂移双向锚点：
1. 仓库根 .env.example 中全部 KEY=your-* 值必须与 TEMPLATE_PLACEHOLDER_VALUES
   一致——模板加占位值而清单不跟进 = 检测失效，清单含模板没有的值 = 误报源。
2. SECRET_KEY/ENCRYPTION_KEY 为空或命中占位值时 validate_security_config
   返回 False（调用方 app_factory 据此阻断启动）；强随机值不命中、返回 True。
"""
from __future__ import annotations

import re
import secrets
from pathlib import Path
from types import SimpleNamespace

import pytest
from novamind.core.security.config_validator import (
    TEMPLATE_PLACEHOLDER_VALUES,
    SecurityConfigValidator,
    validate_security_config,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
ENV_EXAMPLE = REPO_ROOT / ".env.example"

# KEY=value 行提取（跳过注释行；your-* 值全小写连字符）
_PLACEHOLDER_LINE = re.compile(r"^([A-Z_]+)=(your-[a-z0-9-]+)$")


def _read_env_example_placeholders() -> dict[str, str]:
    """解析仓库根 .env.example 的 KEY=value 行，返回值命中 your-* 的键值对。"""
    pairs: dict[str, str] = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("#") or "=" not in line:
            continue
        m = _PLACEHOLDER_LINE.match(line)
        if m:
            pairs[m.group(1)] = m.group(2)
    return pairs


def _make_config(
    *,
    secret_key,
    encryption_key,
    admin_password="Str0ng!AdminPass",
    db_password="x8Kp2vQ9Lm4Rt7Ze",
    minio_access="mnAccess01",
    minio_secret="mnSecret02Pq",
):
    return SimpleNamespace(
        security=SimpleNamespace(secret_key=secret_key, encryption_key=encryption_key),
        admin=SimpleNamespace(password=admin_password),
        database=SimpleNamespace(password=db_password),
        minio=SimpleNamespace(access_key=minio_access, secret_key=minio_secret),
        cors_origins="http://localhost",
    )


def test_env_example_placeholders_match_template_registry() -> None:
    """正例：.env.example 的 your-* 值集合与 TEMPLATE_PLACEHOLDER_VALUES 精确相等。"""
    pairs = _read_env_example_placeholders()
    assert pairs, "未从 .env.example 解析到任何占位值——解析正则或模板结构变化"
    assert set(pairs.values()) == set(TEMPLATE_PLACEHOLDER_VALUES), (
        f"模板与占位值清单漂移：模板={sorted(set(pairs.values()))} "
        f"清单={sorted(TEMPLATE_PLACEHOLDER_VALUES)}"
    )
    # 关键凭据键必须逐项在列（防止改键名后漏检）
    for key in ("SECRET_KEY", "ENCRYPTION_KEY", "ADMIN_PASSWORD", "MYSQL_ROOT_PASSWORD",
                "MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"):
        assert key in pairs, f".env.example 缺少 {key} 的占位行"


def test_placeholder_keys_yield_critical_per_category() -> None:
    """正例：六类占位值逐项落对应 category 的 CRITICAL（公开值语义显性化）。"""
    # 六个占位值全上（按模板键位对号入座）
    config = _make_config(
        secret_key="your-jwt-secret-key",
        encryption_key="your-aes256-encryption-key",
        admin_password="your-admin-password",
        db_password="your-mysql-password",
        minio_access="your-minio-access-key",
        minio_secret="your-minio-secret-key",
    )
    validator = SecurityConfigValidator()
    issues = validator.validate(config)
    assert validator.blocking is True  # SECRET_KEY/ENCRYPTION_KEY 占位 → 阻断

    by_category: dict[str, list[str]] = {}
    for issue in issues:
        if issue.level == "CRITICAL":
            by_category.setdefault(issue.category, []).append(issue.message)

    for category in ("JWT", "ENCRYPTION", "PASSWORD", "DATABASE", "STORAGE"):
        assert by_category.get(category), f"{category} 缺少占位值 CRITICAL"
        assert any("公开" in m for m in by_category[category])


@pytest.mark.parametrize("kwargs", [
    {"secret_key": "", "encryption_key": "x" * 40},
    {"secret_key": "your-jwt-secret-key", "encryption_key": "x" * 40},
    {"secret_key": "x" * 40, "encryption_key": ""},
    {"secret_key": "x" * 40, "encryption_key": "your-aes256-encryption-key"},
])
def test_blocked_shapes_return_false(kwargs) -> None:
    """正例：SECRET_KEY/ENCRYPTION_KEY 为空或占位值的四种组合均返回 (False, issues)。"""
    ok, issues = validate_security_config(_make_config(**kwargs))
    assert ok is False
    assert isinstance(issues, list)


def test_strong_values_return_true_without_placeholder_critical() -> None:
    """反例：强随机值不命中占位值，validate_security_config 返回 True。"""
    config = _make_config(
        secret_key=secrets.token_hex(32),
        encryption_key=secrets.token_hex(32),
        admin_password=f"Admin@1{secrets.token_hex(4)}",
        db_password=secrets.token_hex(8),
        minio_access=f"u{secrets.token_hex(4)}",
        minio_secret=f"s{secrets.token_hex(8)}",
    )
    ok, issues = validate_security_config(config)
    assert ok is True
    criticals = [i for i in issues if i.level == "CRITICAL"]
    assert criticals == [], f"强随机值不应有 CRITICAL: {[i.message for i in criticals]}"


def test_weak_but_non_placeholder_does_not_block() -> None:
    """反例相邻场景：弱值（短密钥/通配 CORS）保持只告警语义，不扩大阻断面。"""
    config = _make_config(
        secret_key="short-but-not-template",  # 22 字符 < 32 → WARNING
        encryption_key="short-but-not-template",
        admin_password="weakpass",  # 低复杂度 → WARNING
        minio_access="minioadmin",  # 默认凭据 → CRITICAL（但非占位值，不阻断）
        minio_secret="minioadmin",
    )
    ok, issues = validate_security_config(config)
    assert ok is True
    assert any(i.level == "WARNING" and i.category == "JWT" for i in issues)
    assert any(i.category == "STORAGE" and i.level == "CRITICAL" for i in issues)
