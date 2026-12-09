"""AES 加解密工具。

格式契约：v2 为 v2:Base64(IV 12B + ciphertext + GCM tag 16B)；v1 旧格式（Base64(IV 16B + ct)）仅解密兼容、不再写入。
"""
import asyncio
import base64
import hashlib
import os
from collections.abc import Callable

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import padding as crypto_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_CIPHER_VERSION = "v2:"

# 宿主装配点注入（configure_encryption_key）。shared 层不得直接读 setting；
# 外部脚本/维护工具请调用 novamind.core.bootstrap.ensure_crypto_key()（core 层官方引导）。
_default_encryption_key: str | None = None
_default_key_resolver: Callable[[], str | None] | None = None


def configure_encryption_key(key: str) -> None:
    """启动期注入 ``security.encryption_key``（显式注入，优先级最高）。"""
    global _default_encryption_key
    _default_encryption_key = key


def set_default_key_resolver(resolver: Callable[[], str | None] | None) -> None:
    """注册默认密钥解析器（依赖倒置：shared 不感知 setting，装配点注入取值函数）。

    仅在显式注入缺失时调用；解析结果会缓存为显式值。
    """
    global _default_key_resolver
    _default_key_resolver = resolver


def _resolve_default_key() -> str | None:
    """取默认密钥：显式注入优先，其次解析器，均缺失返回 None（由调用方报错）。"""
    global _default_encryption_key
    if _default_encryption_key:
        return _default_encryption_key
    if _default_key_resolver:
        key = _default_key_resolver()
        if key:
            _default_encryption_key = key
            return key
    return None


def _raise_missing_key() -> None:
    raise ValueError(
        "未配置加密密钥（security.encryption_key）：应用内由启动装配点注入；"
        "外部脚本请先调用 novamind.core.bootstrap.ensure_crypto_key()"
    )


def _hkdf_derive(raw_key: bytes) -> bytes:
    """HKDF-SHA256 派生 32 字节 AES 密钥"""
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"NovaMind_v1",
        info=b"NovaMind-crypto-v1",
    ).derive(raw_key)


def _get_encryption_key_v1() -> bytes:
    """旧版 SHA-256 派生（仅用于解密旧 CBC 数据）"""
    raw_key = _resolve_default_key()
    if not raw_key:
        _raise_missing_key()
    return hashlib.sha256(raw_key.encode("utf-8")).digest()


def _get_encryption_key() -> bytes:
    """获取当前版本加密密钥（HKDF 派生）"""
    raw_key = _resolve_default_key()
    if not raw_key:
        _raise_missing_key()
    return _hkdf_derive(raw_key.encode("utf-8"))


def _get_aes_key(key: str | None = None, v1_compat: bool = False) -> bytes:
    """
    获取 AES 密钥

    Args:
        key: 外部传入的密钥（可选）。传此参数时用 SHA-256 派生（保持调用方兼容）。
        v1_compat: 是否使用旧版 SHA-256 派生（解密旧 CBC 数据时用）。
    """
    if key:
        return hashlib.sha256(key.encode("utf-8")).digest()
    return _get_encryption_key_v1() if v1_compat else _get_encryption_key()


# ==================== 当前版本加解密（AES-256-GCM） ====================


def encrypt_api_key(plain_text: str, key: str | None = None) -> str:
    """
    AES-256-GCM 加密（当前版本）

    Args:
        plain_text: 明文 API Key
        key: 外部加密密钥（可选，默认从配置读取）

    Returns:
        v2:Base64(IV + 密文 + GCM tag) 格式字符串
    """
    if not plain_text:
        return ""

    aes_key = _get_aes_key(key)

    # GCM 推荐 12 字节 IV
    iv = os.urandom(12)

    cipher = Cipher(algorithms.AES(aes_key), modes.GCM(iv), backend=default_backend())
    encryptor = cipher.encryptor()
    ciphertext = encryptor.update(plain_text.encode("utf-8")) + encryptor.finalize()

    return _CIPHER_VERSION + base64.b64encode(iv + ciphertext + encryptor.tag).decode("utf-8")


def decrypt_api_key(cipher_text: str, key: str | None = None) -> str:
    """
    解密 API Key（自动检测版本：v2 走 GCM，无前缀走旧版 CBC）

    Args:
        cipher_text: 密文字符串（v2:Base64 或 旧 Base64）
        key: 外部加密密钥（可选，默认从配置读取）

    Returns:
        明文 API Key
    """
    if not cipher_text:
        return ""

    is_v2 = cipher_text.startswith(_CIPHER_VERSION)
    raw_data = base64.b64decode(cipher_text[len(_CIPHER_VERSION):] if is_v2 else cipher_text)

    aes_key = _get_aes_key(key, v1_compat=not is_v2)

    if is_v2:
        # === v2: AES-256-GCM ===
        iv, rest = raw_data[:12], raw_data[12:]
        tag, ciphertext = rest[-16:], rest[:-16]
        cipher = Cipher(algorithms.AES(aes_key), modes.GCM(iv, tag), backend=default_backend())
        decryptor = cipher.decryptor()
        return (decryptor.update(ciphertext) + decryptor.finalize()).decode("utf-8")
    else:
        # === v1 兼容：AES-256-CBC ===
        iv = raw_data[:16]
        ciphertext = raw_data[16:]
        cipher = Cipher(algorithms.AES(aes_key), modes.CBC(iv), backend=default_backend())
        decryptor = cipher.decryptor()
        padded_data = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = crypto_padding.PKCS7(128).unpadder()
        plain_data = unpadder.update(padded_data) + unpadder.finalize()
        return plain_data.decode("utf-8")


# ==================== 公共辅助函数 ====================


def mask_api_key(api_key: str) -> str:
    """
    脱敏 API Key

    Args:
        api_key: 明文或密文 API Key

    Returns:
        脱敏后的字符串（如 sk-****xxxx）
    """
    if not api_key:
        return ""

    if len(api_key) <= 8:
        return "****"

    return f"{api_key[:3]}****{api_key[-4:]}"


# ==================== 异步包装器（接口不变） ====================


async def encrypt_api_key_async(plain_text: str, key: str | None = None) -> str:
    """异步加密 API Key（AES-256-GCM，重活下放线程池不阻塞事件循环）。

    Args:
        plain_text: 明文 API Key；空串原样返回空串。
        key: 外部加密密钥；None 时用启动期注入的全局密钥（HKDF-SHA256 派生）。

    Returns:
        v2:Base64(IV 12B + 密文 + GCM tag 16B) 格式密文。
    """
    return await asyncio.to_thread(encrypt_api_key, plain_text, key)


async def decrypt_api_key_async(cipher_text: str, key: str | None = None) -> str:
    """异步解密 API Key（自动识别 v2 GCM 与旧版 CBC 格式，不阻塞事件循环）。

    Args:
        cipher_text: 密文字符串：带 v2: 前缀走 GCM，无前缀走旧版 CBC 兼容解密。
        key: 外部加密密钥；None 时旧格式用全局密钥的 SHA-256 派生（v1 兼容）。

    Returns:
        明文 API Key。

    Raises:
        ValueError: 全局密钥未配置且未传入 key。
    """
    return await asyncio.to_thread(decrypt_api_key, cipher_text, key)
