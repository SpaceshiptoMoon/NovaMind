"""FastAPI 认证依赖项（归 core/auth）。

依赖链：Bearer 凭证 → token 解码 → token 级黑名单 → 用户级黑名单 → DB 最新用户状态。
用户状态解析懒 import user feature 的 UserService 直构，防 core 启动链成环。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from novamind.core.auth.blacklist import AuthBlacklistError, check_auth_blacklists
from novamind.core.auth.exceptions import (
    AuthenticationError,
    AuthenticationRevokedError,
    AuthorizationError,
    PasswordChangeRequiredError,
)
from novamind.core.auth.token import decode_access_token
from novamind.core.database.database import get_db
from novamind.core.middleware.manifest import API_V1_PREFIX
from novamind.core.middleware.structured_logging import get_logger
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

if TYPE_CHECKING:
    from novamind.features.user.services.user_service import UserService

# 必选认证 bearer：缺 Authorization 头时抛 401（AuthenticationError 语义）。
# auto_error=True 的 FastAPI 默认行为是 403，与认证失败的 401 语义不一致
# （前端按 401 触发静默刷新/跳登录），改为 auto_error=False + 显式抛错。
security = HTTPBearer(auto_error=False)
# 可选认证 bearer：缺 token 不报错（由依赖自行决定匿名放行）
_optional_security = HTTPBearer(auto_error=False)

# 强制改密状态下仍可访问的路径（改密本身 + 登出 + 自身信息读取）
# 比对用尾部匹配：剥掉 /api/v1 后，路径等于清单项或以 清单项/ 或 清单项 结尾
# （不依赖 feature 挂载前缀，/user/users/me/change-password 与 /users/me/change-password 均命中）
_PASSWORD_CHANGE_EXEMPT_PATHS = (
    "/users/me/change-password",
    "/users/logout",
    "/users/me",
)


def _password_change_exempt(request: Request) -> bool:
    """判断当前请求路径是否属于强制改密豁免清单。

    事实源用 ``request.scope["path"]``（路由实际匹配用的路径），不用
    ``request.url.path``——后者由 Host 头拼装，伪造 ``Host: <host>/users/me``
    可把豁免路径注入展示值绕过门禁（N-09）。
    """
    path = request.scope["path"]
    if path.startswith(API_V1_PREFIX):
        path = path[len(API_V1_PREFIX):]
    for p in _PASSWORD_CHANGE_EXEMPT_PATHS:
        if path == p or path.startswith(p + "/") or path.endswith(p):
            return True
    return False


async def get_user_status_resolver(
    db: AsyncSession = Depends(get_db),
) -> UserService:
    """认证用户状态服务（R1 下 core→features 合法，懒 import 防启动链成环）。

    用户状态快照走 ``UserService.get_auth_status``（原 UserStatusResolverAdapter
    语义上移；枚举语义留在 user 侧计算）。
    """
    from novamind.features.user.repository.user_repository import UserRepository
    from novamind.features.user.services.user_service import UserService

    return UserService(UserRepository(db))


async def _resolve_user_from_token(
    token: str, resolver: UserService, *, enforce_password_change: bool = False, request: Request | None = None
) -> dict:
    """校验 token 并返回用户信息（共享核心，供必选/可选认证复用）。

    Raises:
        AuthenticationError/AuthenticationRevokedError/AuthorizationError: 认证授权失败
        PasswordChangeRequiredError: 强制改密状态访问非豁免端点
    """
    # 1. 解码 + 校验 access token
    claims = decode_access_token(token)
    if not claims or not getattr(claims, "user_id", None):
        raise AuthenticationError("无效的认证凭证")

    # 2. token 级黑名单（登出/刷新轮换后该 jti 立即失效）
    # 3. 用户级黑名单（用户被软删除/停用时所有 Token 立即失效）
    # 两项合并为一次 Redis 往返，语义与依次检查等价。
    # Redis 故障降级 fail-open（D-8）：黑名单是不可回查 DB 的即时撤销信号，
    # 缓存不可用≠撤销成立，按「未能判定」放行并记 warning，把拒绝判定交给
    # 下方第 4 步的 DB 用户状态直查（已删/停用仍被拒）——与登录节流的
    # fail-open 同语义，绝不因缓存故障 5xx 阻断业务路径。故障窗口内撤销
    # 时效放宽至 JWT 自然过期，恢复即复原。黑名单原语自身契约不变（仍上抛/
    # fail-close），WS 握手沿用原语上抛拒握手（fail-close 不放宽）。
    try:
        token_revoked, user_blacklisted = await check_auth_blacklists(
            claims.jti, claims.user_id, token_iat=claims.iat
        )
    except AuthBlacklistError as e:
        logger.warning(
            "认证黑名单查询失败，降级直查 DB 用户状态（fail-open）",
            user_id=claims.user_id,
            error=str(e),
        )
        token_revoked, user_blacklisted = False, False
    if token_revoked:
        raise AuthenticationRevokedError("登录凭证已撤销，请重新登录")
    if user_blacklisted:
        raise AuthenticationRevokedError("用户凭证已失效，请重新登录")

    # 4. 从 DB 取最新用户状态（user 侧 service，core 不碰 ORM）
    user = await resolver.get_auth_status(claims.user_id)
    if not user:
        raise AuthenticationError("用户不存在")

    # 5. 状态检查（is_active/is_deleted 由 user adapter 按 UserStatus 枚举计算）
    #    - 已删除：一律拒绝
    #    - 非活跃：一律拒绝（N-03，不再按 admin 角色豁免——「保护超管」曾被错误
    #      实现成豁免所有 admin 角色账号，停用账号经 refresh/access 复活管理权限；
    #      超管不可被停用由 user_service._ensure_not_super_admin 守卫保证，若未来
    #      需「停用的超管处理紧急事务」，按 is_super_admin 标记显式豁免，不按角色码）
    if user.get("is_deleted"):
        raise AuthorizationError("用户已被删除")
    role_code = user.get("role_code")
    is_admin = role_code == "admin"
    if not user.get("is_active"):
        raise AuthorizationError("用户已被禁用")

    # 6. 强制改密门禁：管理员重置过密码的用户，除豁免端点外一律拒绝
    #    （豁免端点由 request 路径判断；enforce 由依赖层控制，供可选认证跳过）
    if (
        enforce_password_change
        and user.get("must_change_password")
        and not (request is not None and _password_change_exempt(request))
    ):
        raise PasswordChangeRequiredError()

    # 7. 返回完整用户信息（status 透传 user adapter 提供的 UserStatus 枚举值）
    return {
        "id": user["id"],
        "username": user["username"],
        "email": user["email"],
        "role_code": role_code,
        "is_admin": is_admin,
        "status": user.get("status"),
        "jti": claims.jti,
        "must_change_password": user.get("must_change_password", False),
    }


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    resolver=Depends(get_user_status_resolver),
) -> dict:
    """获取当前用户（带数据库状态验证）。

    Returns:
        dict: 用户信息（id/username/email/role_code/is_admin/status/jti/must_change_password）

    Raises:
        AuthenticationError/AuthorizationError: 认证授权失败
        PasswordChangeRequiredError: 强制改密状态访问非豁免端点
    """
    if credentials is None:
        # 缺 Authorization 头：401（而非 FastAPI HTTPBearer 默认的 403）
        raise AuthenticationError("缺少认证凭证")
    user = await _resolve_user_from_token(
        credentials.credentials, resolver,
        enforce_password_change=True, request=request,
    )
    # 供限流键使用（认证用户按 user_id 限流，见 core/middleware/rate_limit.py）；
    # 在认证成功后设置，失败路径不设置（限流层回退到按 IP）
    request.state.user_id = user["id"]
    return user


async def get_current_user_optional(
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_security),
    resolver=Depends(get_user_status_resolver),
) -> dict | None:
    """可选认证：匿名（无 token）返回 None；携带 token 则校验并返回用户。

    用于公开端点：允许匿名访问，同时识别已登录用户以便审计/限流/个性化。
    携带无效/过期 token 仍按 get_current_user 语义抛 401（显式带 token 应被校验）。
    强制改密门禁对可选认证不生效（公开端点不该被 403 拦截）。
    """
    if credentials is None:
        return None
    return await _resolve_user_from_token(credentials.credentials, resolver)


async def get_current_user_media(
    request: Request,
    token: Annotated[str | None, Query(description="媒体标签专用的 access token")] = None,
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_security),
    resolver=Depends(get_user_status_resolver),
) -> dict:
    """媒体流端点认证：Authorization 头优先，``?token=`` 查询串兜底。

    ``<video>``/``<audio>``/``<img>`` 标签发起的子请求无法自定义请求头，query
    传 token 是其通行鉴权方式（与 MinIO 预签名 URL 同机制）。头与查询串都在时
    优先头；都不在按缺凭证 401。校验强度与 get_current_user 完全一致（解码 +
    双黑名单 + DB 状态 + 强制改密门禁）——不是弱化的公开端点。
    """
    raw = credentials.credentials if credentials is not None else token
    if not raw:
        raise AuthenticationError("缺少认证凭证")
    user = await _resolve_user_from_token(
        raw, resolver, enforce_password_change=True, request=request,
    )
    # 供限流键使用（语义同 get_current_user）
    request.state.user_id = user["id"]
    return user


def require_active_user(current_user: dict = Depends(get_current_user)) -> dict:
    """活跃用户检查（状态检查已在 get_current_user 中完成）。

    保留用于语义明确的路由声明。
    """
    return current_user


__all__ = [
    "get_current_user",
    "get_current_user_optional",
    "get_current_user_media",
    "require_active_user",
    "get_user_status_resolver",
]