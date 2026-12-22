"""WebSocket 认证（subprotocol 子协议传 JWT）。

认证失败返回 (None, close_code) 且不在本函数内 close；调用方必须先 accept() 再 close(code)。
accept 前 close 会被 uvicorn 转成 HTTP 403，close code 无法作为 WS close frame 传到前端。
"""
from __future__ import annotations

from fastapi import WebSocket
from novamind.core.auth.blacklist import check_auth_blacklists
from novamind.core.auth.token import decode_access_token
from novamind.core.middleware.structured_logging import get_logger
from novamind.features.user.services.user_service import UserService

logger = get_logger(__name__)

_BEARER_PREFIX = "bearer."

# WS 认证失败 close code（4401 未认证 / 4403 状态不允许）
WS_CLOSE_UNAUTHENTICATED = 4401
WS_CLOSE_FORBIDDEN = 4403


def bearer_token_from_subprotocols(sub: str) -> str | None:
    """从 ``Sec-WebSocket-Protocol`` 子协议串解析 bearer token（唯一实现点）。

    客户端可传多个子协议（逗号分隔），取首个 ``bearer.`` 前缀的。
    app_gate 中间件对裸 ASGI scope 复用本函数，避免两处解析逻辑漂移。
    """
    for piece in (sub or "").split(","):
        piece = piece.strip()
        if piece.lower().startswith(_BEARER_PREFIX):
            return piece[len(_BEARER_PREFIX):]
    return None


def ws_extract_token(websocket: WebSocket) -> str | None:
    """从 WebSocket 的 ``Sec-WebSocket-Protocol`` 头解析 bearer token。"""
    return bearer_token_from_subprotocols(websocket.headers.get("sec-websocket-protocol") or "")


async def ws_authenticate(
    websocket: WebSocket, resolver: UserService
) -> tuple[dict | None, int | None]:
    """WS 握手认证：subprotocol JWT → 用户状态 → 黑名单。

    返回 ``(user, close_code)``：
    - 成功：``(user_dict, None)``（user dict 字段对齐 HTTP ``get_current_user``）
    - 失败：``(None, close_code)``（4401 未认证 / 4403 状态不允许）

    状态检查先于黑名单检查（D-10）：停用/软删除用户会经会话吊销统一入口
    连带拉黑全部 token，若黑名单先行会以 4401（未认证）返回，违背路由文档
    「停用 → 4403」契约；DB 状态是更权威的拒绝原因，先行返回。真拉黑的
    活跃用户（登出/改密/被盗）仍在黑名单分支以 4401 拒绝。

    **不调 ``websocket.close``**——由调用方 ``accept`` 后 ``close(close_code)``
    确保 close code 作为 WS close frame 传到客户端。
    """
    token = ws_extract_token(websocket)
    claims = decode_access_token(token) if token else None
    if not claims or not claims.user_id:
        return None, WS_CLOSE_UNAUTHENTICATED

    # 经端口取 DB 最新用户状态（core 不碰 user ORM）：停用/删除 → 4403 先行
    user = await resolver.get_auth_status(claims.user_id)
    if not user:
        return None, WS_CLOSE_UNAUTHENTICATED
    if user.get("is_deleted"):
        return None, WS_CLOSE_FORBIDDEN
    # 非活跃一律拒绝（N-03）：不按 admin 角色豁免——超管不可被停用由
    # user_service._ensure_not_super_admin 守卫保证
    if not user.get("is_active"):
        return None, WS_CLOSE_FORBIDDEN

    # token 级黑名单（登出/刷新轮换后该 jti 立即失效）+ 用户级黑名单（用户被
    # 软删除/停用时所有 Token 立即失效，兜底 DB 状态 60s 快照延迟窗口），
    # 合并为一次 Redis 往返
    token_revoked, user_blacklisted = await check_auth_blacklists(
        claims.jti, claims.user_id, token_iat=claims.iat
    )
    if token_revoked or user_blacklisted:
        return None, WS_CLOSE_UNAUTHENTICATED

    return (
        {
            "id": user["id"],
            "username": user["username"],
            "email": user["email"],
            "is_admin": user["is_admin"],
            "status": user.get("status"),
            "jti": claims.jti,
        },
        None,
    )


async def ws_recheck_blacklists(websocket: WebSocket) -> int | None:
    """连接保活 ping 时的黑名单轻量复查（M-02，不含 DB 查询）。

    DB 侧状态变更（停用/删除）由会话吊销统一入口的 ``disconnect_user`` 主动
    断开覆盖；本复查只补黑名单维度的时效性（登出/改密后旧 access token 撑到
    自然过期前仍可维持 WS）。失败方向安全：Redis 故障按命中处理断开连接
    （fail-close，与用户级黑名单查询语义一致）。

    Returns:
        应当断开时返回 close code（4401）；健康返回 None。
    """
    token = ws_extract_token(websocket)
    claims = decode_access_token(token) if token else None
    if not claims or not claims.user_id:
        return WS_CLOSE_UNAUTHENTICATED
    try:
        token_revoked, user_blacklisted = await check_auth_blacklists(
            claims.jti, claims.user_id, token_iat=claims.iat
        )
    except Exception as e:
        logger.warning(
            "WS ping 黑名单复查失败（安全策略：fail-close，断开连接）", error=str(e)
        )
        return WS_CLOSE_UNAUTHENTICATED
    if token_revoked or user_blacklisted:
        return WS_CLOSE_UNAUTHENTICATED
    return None


__all__ = [
    "ws_extract_token",
    "ws_authenticate",
    "ws_recheck_blacklists",
    "WS_CLOSE_UNAUTHENTICATED",
    "WS_CLOSE_FORBIDDEN",
    "bearer_token_from_subprotocols",
]