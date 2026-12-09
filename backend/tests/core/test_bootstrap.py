"""core.bootstrap 引导入口回归测试（正反两用例，幂等）。

不变量：
1. 正例：ensure_crypto_key 从配置装配密钥，加解密即通；重复调用幂等；
2. 反例：配置缺 security.encryption_key → 显式报配置错误（不静默跳过）。
"""
from types import SimpleNamespace

import pytest

from novamind.core import bootstrap
from novamind.core.bootstrap import ensure_crypto_key
from novamind.shared.utils.crypto import (
    configure_encryption_key,
    decrypt_api_key,
    encrypt_api_key,
)


@pytest.fixture(autouse=True)
def _reset_key_state():
    configure_encryption_key("")
    bootstrap._crypto_ready = False
    yield
    configure_encryption_key("")
    bootstrap._crypto_ready = False


def test_ensure_configures_and_idempotent(monkeypatch):
    """正例：装配后加解密即通；重复调用幂等。"""
    calls = []
    real_get_config = __import__(
        "novamind.setting.yaml_config", fromlist=["get_config"]
    ).get_config

    def counting_get_config():
        calls.append(1)
        return real_get_config()

    monkeypatch.setattr("novamind.setting.yaml_config.get_config", counting_get_config)
    ensure_crypto_key()
    token = encrypt_api_key("payload-x")
    assert decrypt_api_key(token) == "payload-x"

    ensure_crypto_key()  # 幂等：第二次直接短路
    assert len(calls) == 1


def test_missing_key_raises_config_error(monkeypatch):
    """反例：配置缺密钥 → 显式配置错误（不静默跳过）。"""
    monkeypatch.setattr(
        "novamind.setting.yaml_config.get_config",
        lambda: SimpleNamespace(security=SimpleNamespace(encryption_key="")),
    )
    with pytest.raises(ValueError, match="缺少 security.encryption_key"):
        ensure_crypto_key()
