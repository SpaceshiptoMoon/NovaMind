"""crypto 默认密钥解析链回归测试（正反两用例）。

不变量：
1. 正例：解析器返回密钥时，无需显式 configure 即可完成加解密往返；
2. 反例：解析器缺失/返回空、且无显式注入 → 报错信息指向官方引导入口；
3. 优先级：显式 configure 覆盖解析器。
"""
import pytest

from novamind.shared.utils import crypto
from novamind.shared.utils.crypto import (
    configure_encryption_key,
    decrypt_api_key,
    encrypt_api_key,
    set_default_key_resolver,
)


@pytest.fixture(autouse=True)
def _reset_key_state():
    """每个用例独立：清空模块级密钥状态，防跨用例污染。"""
    configure_encryption_key("")  # 显式清空
    set_default_key_resolver(None)
    yield
    configure_encryption_key("")
    set_default_key_resolver(None)


def test_resolver_provides_key_without_explicit_configure():
    """正例：解析器供钥 → 未显式 configure 也能加解密往返。"""
    set_default_key_resolver(lambda: "resolver-key-123")
    token = encrypt_api_key("secret-abc")
    assert token
    assert decrypt_api_key(token) == "secret-abc"


def test_missing_everywhere_raises_with_bootstrap_hint():
    """反例：无注入无解析器 → 报错指向 novamind.core.bootstrap 官方引导。"""
    with pytest.raises(ValueError, match="ensure_crypto_key"):
        encrypt_api_key("secret-abc")


def test_explicit_configure_overrides_resolver():
    """优先级：显式 configure 的密钥生效（往返一致），解析器被忽略。"""
    calls = []
    set_default_key_resolver(lambda: calls.append(1) or "resolver-key")
    configure_encryption_key("explicit-key")
    token = encrypt_api_key("payload")
    assert decrypt_api_key(token) == "payload"
    assert calls == []  # 解析器未被触达
