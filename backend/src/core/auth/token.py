"""JWT 解码原语（认证基础设施，归 core/auth）。

只依赖 jwt 库与 setting，不 import 任何 feature / ORM；供认证依赖与 user feature 的 AuthService 复用。
"""
from __future__ import annotations

import jwt
from novamind.core.middleware.structured_logging import get_logger
from novamind.setting.yaml_config import get_config
from pydantic import BaseModel

logger = get_logger(__name__)

# Access token 类型标识（与 user/AuthService.create_access_token 写入的 type 字段一致）
TOKEN_TYPE_ACCESS = "access"


class TokenClaims(BaseModel):
    """Access Token 解码后的载荷声明（字段对齐 user 的 TokenData）。

    安全语义：``is_admin`` / ``status`` 来自 JWT payload，**不可信**——权限判断
    必须以数据库实时状态为准（认证依赖经 ``UserService.get_auth_status`` 补齐，
    原 ``UserStatusResolver`` 端口已随 ragflow 风格迁移上移为 service 方法）。
    """

    user_id: int | None = None
    username: str | None = None
    email: str | None = None
    role_code: str | None = None
    is_admin: bool = False
    status: int = 1
    jti: str | None = None
    iat: int | None = None


def decode_token_payload(token: str) -> dict | None:
    """解码 token 为 payload dict（不校验 token 类型）。

    供 logout / refresh 等需要读取任意类型 token 载荷的业务使用。
    无效或过期返回 None。
    """
    config = get_config()
    try:
        return jwt.decode(
            token,
            config.security.secret_key,
            algorithms=[config.security.algorithm],
        )
    except jwt.PyJWTError as e:
        logger.warning("Token 解码失败", error=str(e))
        return None


def decode_access_token(token: str) -> TokenClaims | None:
    """校验并解码 access token 为 TokenClaims。

    校验项：签名、过期、token 类型为 access、存在 username（sub）。
    不检查黑名单（黑名单由 ``core/auth/blacklist.py`` 的 ``is_token_revoked`` /
    ``is_user_blacklisted`` 在认证依赖中叠加检查）。

    Returns:
        TokenClaims；无效/过期/类型错误返回 None。
    """
    config = get_config()
    try:
        payload = jwt.decode(
            token,
            config.security.secret_key,
            algorithms=[config.security.algorithm],
        )
    except jwt.ExpiredSignatureError:
        logger.warning("Token 已过期")
        return None
    except jwt.PyJWTError as e:
        logger.warning("Token 验证失败", error=str(e))
        return None

    if payload.get("type", TOKEN_TYPE_ACCESS) != TOKEN_TYPE_ACCESS:
        logger.warning("Token 类型错误，需要 access token")
        return None

    username = payload.get("sub")
    if username is None:
        logger.warning("Token 无效: 缺少用户名")
        return None

    return TokenClaims(
        user_id=payload.get("user_id"),
        username=username,
        email=payload.get("email"),
        role_code=payload.get("role_code"),
        is_admin=payload.get("is_admin", payload.get("role_code") == "admin"),  # 兼容旧 Token
        status=payload.get("status", 1),
        jti=payload.get("jti"),
        iat=payload.get("iat"),
    )


__all__ = ["TokenClaims", "decode_access_token", "decode_token_payload", "TOKEN_TYPE_ACCESS"]