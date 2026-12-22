"""认证服务：JWT 访问/刷新令牌签发与校验，黑名单走 Redis 支持多实例部署。"""

import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta

import jwt
from novamind.core.auth.blacklist import (
    BLACKLIST_DEFAULT_TTL as _CORE_BLACKLIST_DEFAULT_TTL,
)
from novamind.core.auth.blacklist import (
    TOKEN_BLACKLIST_PREFIX as _CORE_TOKEN_BLACKLIST_PREFIX,
)
from novamind.core.auth.blacklist import (
    USER_BLACKLIST_PREFIX as _CORE_USER_BLACKLIST_PREFIX,
)
from novamind.core.auth.blacklist import (
    USER_TOKENS_PREFIX as _CORE_USER_TOKENS_PREFIX,
)
from novamind.core.auth.blacklist import (
    AuthBlacklistError,
)
from novamind.core.auth.blacklist import (
    check_auth_blacklists as _core_check_auth_blacklists,
)
from novamind.core.auth.blacklist import (
    get_token_family_current_jti as _core_family_current_jti,
)
from novamind.core.auth.blacklist import (
    is_token_family_revoked as _core_is_family_revoked,
)
from novamind.core.auth.blacklist import (
    is_token_revoked as _core_is_token_revoked,
)
from novamind.core.auth.blacklist import (
    is_user_blacklisted as _core_is_user_blacklisted,
)
from novamind.core.auth.blacklist import (
    mark_token_family_revoked as _core_mark_family_revoked,
)

# 认证原语下沉 core/auth：JWT 解码与黑名单查询是横切基础设施，user/AuthService
# 复用 core 实现，公开 API 不变；token 生成 / 撤销等业务仍留本类。
from novamind.core.auth.token import (
    TOKEN_TYPE_ACCESS as _CORE_TOKEN_TYPE_ACCESS,
)
from novamind.core.auth.token import (
    decode_access_token as _core_decode_access_token,
)
from novamind.core.auth.token import (
    decode_token_payload as _core_decode_token_payload,
)
from novamind.core.middleware.structured_logging import get_logger
from novamind.features.user.exceptions import (
    AuthenticationError,
    TokenInvalidError,
    UserError,
)
from novamind.features.user.models.user import UserStatus
from novamind.features.user.schemas.user_schema import TokenData
from novamind.setting.yaml_config import get_config
from novamind.shared.utils.time_utils import now_china


class AuthService:
    """
    认证服务，负责JWT token的生成和验证

    支持：
    - Access Token（短期，30分钟）
    - Refresh Token（长期，7天）
    - Token 黑名单（使用 Redis，支持多实例部署）
    """

    _logger = get_logger(__name__)

    # Token 类型（值来自 core/auth/token 单一来源）
    TOKEN_TYPE_ACCESS = _CORE_TOKEN_TYPE_ACCESS
    TOKEN_TYPE_REFRESH = "refresh"

    # Token 黑名单 Redis 键前缀（值来自 core/auth/blacklist 单一来源）
    TOKEN_BLACKLIST_PREFIX = _CORE_TOKEN_BLACKLIST_PREFIX
    USER_TOKENS_PREFIX = _CORE_USER_TOKENS_PREFIX

    # 黑名单默认过期时间（7天，与 Refresh Token 一致；值来自 core/auth/blacklist）
    BLACKLIST_DEFAULT_TTL = _CORE_BLACKLIST_DEFAULT_TTL

    # 全量吊销分批大小：单批 pipeline 命令数与内存驻留上界。500 取「单批命令
    # 体积远小于 Redis pipeline 缓冲风险线、且每千级会话只需 2-3 次往返」的量级，
    # 与 shared/cache 侧 delete_by_pattern 的百级批处理同一量纲
    LOGOUT_ALL_BATCH_SIZE = 500

    @classmethod
    def _get_redis_client(cls):
        """
        获取 Redis 客户端（延迟导入避免循环依赖）

        Returns:
            Redis 客户端实例
        """
        from novamind.shared.storage.client_factory import get_redis_client
        return get_redis_client

    @classmethod
    async def create_access_token(
        cls,
        user_id: int,
        username: str,
        email: str,
        role_code: str = "viewer",
        status: int = 1,
        expires_delta: timedelta | None = None,
    ) -> str:
        """
        创建访问 token（包含完整用户信息）

        Args:
            user_id: 用户ID
            username: 用户名
            email: 邮箱
            role_code: 角色编码（默认 viewer），用于派生 is_admin
            status: 状态
            expires_delta: 过期时间

        Returns:
            str: JWT token
        """
        config = get_config()

        # role_code 为权威来源，is_admin 严格派生，禁止外部注入不一致值
        is_admin = role_code == "admin"

        # 生成 jti 用于黑名单
        jti = secrets.token_urlsafe(32)

        # 构建 token payload
        to_encode = {
            "sub": username,  # 标准字段：主体（用户名）
            "user_id": user_id,
            "username": username,
            "email": email,
            "role_code": role_code,
            "is_admin": is_admin,
            "status": status,
            "type": cls.TOKEN_TYPE_ACCESS,
            "jti": jti,  # 用于黑名单
        }

        issued_at = now_china()
        if expires_delta:
            expire = issued_at + expires_delta
        else:
            expire = issued_at + timedelta(
                minutes=config.security.access_token_expire_minutes
            )
        to_encode.update({"exp": expire, "iat": issued_at})

        encoded_jwt = jwt.encode(
            to_encode,
            key=config.security.secret_key,
            algorithm=config.security.algorithm,
        )
        return encoded_jwt

    @classmethod
    async def create_refresh_token(
        cls,
        user_id: int,
        username: str,
        email: str | None = None,
        role_code: str | None = None,
        expires_days: int = 7,
        fam: str | None = None,
    ) -> str:
        """
        创建刷新令牌

        Args:
            user_id: 用户ID
            username: 用户名
            email: 邮箱（可选，用于刷新时减少 DB 查询）
            role_code: 角色编码（可选，用于刷新时减少 DB 查询）
            expires_days: 过期天数（默认7天）
            fam: token family 标识（轮换链追踪）；None 生成新 family
                （登录场景），轮换场景透传旧 fam

        Returns:
            str: Refresh token
        """
        config = get_config()

        # 生成唯一标识符
        jti = secrets.token_urlsafe(32)
        fam = fam or secrets.token_urlsafe(16)

        to_encode = {
            "sub": username,
            "user_id": user_id,
            "email": email,
            "role_code": role_code,
            "type": cls.TOKEN_TYPE_REFRESH,
            "jti": jti,  # 用于黑名单
            "fam": fam,  # 轮换链标识（复用连坐检测）
        }

        expire = now_china() + timedelta(days=expires_days)
        issued_at = now_china()
        to_encode.update({"exp": expire, "iat": issued_at})

        encoded_jwt = jwt.encode(
            to_encode,
            key=config.security.secret_key,
            algorithm=config.security.algorithm,
        )

        # 将 token jti 添加到用户的 token 列表（用于批量撤销）
        # Redis 未装配时仅记录警告，不阻塞 token 生成（单元测试/无 Redis 环境可降级）
        try:
            await cls._add_user_token(user_id, jti, expires_days * 24 * 60 * 60)
        except TokenInvalidError as e:
            cls._logger.warning("刷新令牌未记录到用户 token 列表", user_id=user_id, error=str(e))

        # 登记 family 当前有效 jti（复用连坐检测用）；失败不影响签发
        try:
            from novamind.core.auth.blacklist import set_token_family_current_jti

            await set_token_family_current_jti(fam, jti, expires_days * 24 * 60 * 60)
        except Exception as e:
            cls._logger.warning("token family 登记失败（不影响签发）", error=str(e))

        return encoded_jwt

    @classmethod
    async def create_token_pair(
        cls,
        user_id: int,
        username: str,
        email: str,
        role_code: str = "viewer",
        status: int = 1,
    ) -> tuple[str, str]:
        """
        创建 Access Token 和 Refresh Token 对

        Args:
            user_id: 用户ID
            username: 用户名
            email: 邮箱
            role_code: 角色编码（默认 viewer），用于派生 is_admin
            status: 状态

        Returns:
            Tuple[str, str]: (access_token, refresh_token)
        """
        access_token = await cls.create_access_token(
            user_id=user_id,
            username=username,
            email=email,
            role_code=role_code,
            status=status,
        )
        refresh_token = await cls.create_refresh_token(
            user_id=user_id,
            username=username,
            email=email,
            role_code=role_code,
            fam=secrets.token_urlsafe(16),  # 登录签发新 family
        )
        return access_token, refresh_token

    @classmethod
    async def refresh_access_token(
        cls,
        refresh_token: str,
        get_user_func: Callable[[int], Awaitable[dict | None]] | None = None,
    ) -> tuple[str, str, int] | None:
        """
        使用 Refresh Token 刷新 Access Token

        Args:
            refresh_token: 刷新令牌
            get_user_func: 获取用户信息的异步函数（用于验证用户状态）

        Returns:
            Optional[Tuple[str, str, int]]: (新的 access_token, 新的 refresh_token, user_id) 或 None
        """
        # 验证 refresh token
        payload = cls._decode_token(refresh_token)
        if not payload:
            cls._logger.warning("Refresh token 验证失败")
            return None

        # 检查 token 类型
        if payload.get("type") != cls.TOKEN_TYPE_REFRESH:
            cls._logger.warning("Token 类型错误，需要 refresh token")
            return None

        # 检查是否在黑名单中 + token family 复用检测 + 用户级黑名单（N-02）
        jti = payload.get("jti")
        fam = payload.get("fam")  # 存量 token 无 fam 时走现状逻辑（平滑过渡）
        user_id = payload.get("user_id")
        iat = payload.get("iat")
        if jti:
            # 改密/停用拉黑后，签发早于黑名单时刻的 refresh 一并失效（N-02）。
            # 存量无 iat 的 token：黑名单键存在即拒（失败方向安全）；黑名单设置后
            # 重新登录签发的新 refresh（iat 晚于墙）不受影响
            try:
                token_revoked, user_blacklisted = await _core_check_auth_blacklists(
                    jti, user_id, token_iat=iat
                )
            except AuthBlacklistError as e:
                # 复核修正：保持既有 Redis 故障语义（401）——裸 AuthBlacklistError
                # 直抛会落 500，违反 BaseAPIError 异常链硬规则
                cls._logger.error("刷新路径检查 Token 黑名单失败", user_id=user_id, error=str(e))
                raise TokenInvalidError(f"检查 Token 黑名单失败: {str(e)}") from e
            if user_blacklisted:
                cls._logger.warning("用户级黑名单命中，refresh 拒绝", user_id=user_id)
                return None
            if token_revoked:
                # 已轮换掉的 token 再次出现 = 被盗或重放 → 连坐撤销整条轮换链
                # （只拒本次请求挡不住盗贼手里更新的那枚 token）
                if fam:
                    await cls._revoke_token_family(fam, reason="rotated-jti-reuse")
                cls._logger.warning("Refresh token 已被撤销")
                return None
        if fam:
            if await _core_is_family_revoked(fam):
                await cls._revoke_token_family(fam, reason="family-revoked")  # 幂等
                cls._logger.warning("Token family 已被连坐撤销")
                return None
            family_current = await _core_family_current_jti(fam)
            if family_current and family_current != jti:
                # 非当前轮换 token（黑名单条目过期后的兜底复用检测）
                await cls._revoke_token_family(fam, reason="family-jti-mismatch")
                cls._logger.warning("Refresh token 与 family 当前轮换不一致，连坐撤销")
                return None

        # 获取用户信息
        username = payload.get("sub")

        # 初始化用户信息（默认值）
        user = None
        email = ""
        role_code = "viewer"
        is_admin = False
        status = 1

        # 验证用户状态
        # - DELETED 用户：完全拒绝
        # - 非活跃（INACTIVE/BANNED）用户：一律拒绝（N-03，不再按 admin 角色豁免）；
        #   超管不可被停用由 user_service._ensure_not_super_admin 守卫保证，
        #   若未来需「停用的超管处理紧急事务」，按 is_super_admin 标记显式豁免
        if get_user_func:
            user = await get_user_func(user_id)
            if not user:
                cls._logger.warning("用户不存在", user_id=user_id)
                return None
            user_status = user.get("status")
            role_code = user.get("role_code")
            is_admin = user.get("is_admin", False)
            # 兼容未返回 role_code 的旧回调：按 is_admin 推断角色编码
            if role_code is None:
                role_code = "admin" if is_admin else "viewer"
            if user_status == UserStatus.DELETED:
                cls._logger.warning("用户已被删除", user_id=user_id)
                return None
            if user_status != UserStatus.ACTIVE:
                cls._logger.warning("用户非活跃，refresh 拒绝", user_id=user_id)
                return None
            # 从数据库获取最新的用户信息
            email = user.get("email", "")
            status = user.get("status", 1)

        # 将旧的 refresh token 加入黑名单
        if jti:
            await cls.revoke_token(jti)

        # 生成新的 token 对
        new_access_token = await cls.create_access_token(
            user_id=user_id,
            username=username,
            email=email,
            role_code=role_code,
            status=status,
        )
        new_refresh_token = await cls.create_refresh_token(
            user_id=user_id,
            username=username,
            fam=fam,  # 轮换透传 family（None=存量 token 无 fam，平滑过渡）
        )

        return new_access_token, new_refresh_token, user_id

    @classmethod
    def verify_token(cls, token: str) -> TokenData | None:
        """
        验证 token 并提取用户信息（同步版本）

        注意：此方法不检查 Token 黑名单，仅适用于中间件等无法使用异步的场景。
        业务逻辑中请使用 verify_token_async() 替代。

        # 安全提示：此方法仅用于 Token 解析，不应用于权限判断
        # is_admin 等权限字段必须从数据库实时获取，不可信任 JWT payload 中的值

        Args:
            token: JWT token

        Returns:
            TokenData: token 数据，如果无效则 None
        """
        # JWT 解码下沉 core/auth/token（原 jwt.decode 逻辑归位认证基础设施）
        claims = _core_decode_access_token(token)
        if claims is None:
            return None
        return TokenData(
            user_id=claims.user_id,
            username=claims.username,
            email=claims.email,
            role_code=claims.role_code,
            is_admin=claims.is_admin,
            status=claims.status,
            jti=claims.jti,
            iat=claims.iat,
        )

    @classmethod
    def _decode_token(cls, token: str) -> dict | None:
        """
        解码 token（不验证类型）

        # 安全提示：此方法仅用于 Token 解析，不应用于权限判断
        # is_admin 等权限字段必须从数据库实时获取，不可信任 JWT payload 中的值

        Args:
            token: JWT token

        Returns:
            dict: payload 或 None
        """
        # JWT 解码下沉 core/auth/token
        return _core_decode_token_payload(token)

    @classmethod
    async def revoke_token(cls, jti: str, expires_seconds: int = None) -> None:
        """
        撤销 token（加入 Redis 黑名单）

        Args:
            jti: Token 唯一标识符
            expires_seconds: 黑名单过期时间（默认7天）
        """
        if not jti:
            return

        ttl = expires_seconds or cls.BLACKLIST_DEFAULT_TTL

        try:
            # 裸客户端：RedisCache.set 吞 RedisError 返回 False（缓存降级语义），
            # 撤销失败必须报错而非静默成功
            from novamind.core.auth.blacklist import get_raw_redis

            raw_client = await get_raw_redis()
            cache_key = f"{cls.TOKEN_BLACKLIST_PREFIX}{jti}"
            await raw_client.setex(cache_key, ttl, "1")
            cls._logger.debug("Token 已撤销", jti=jti[:8] + "...")
        except Exception as e:
            cls._logger.error("撤销 Token 失败", jti=jti[:8] + "...", error=str(e))
            raise TokenInvalidError(f"撤销 Token 失败: {str(e)}")

    @classmethod
    async def is_token_revoked(cls, jti: str) -> bool:
        """
        检查 token 是否已被撤销

        Args:
            jti: Token 唯一标识符

        Returns:
            bool: 是否已撤销
        """
        # 黑名单查询下沉 core/auth/blacklist
        try:
            return await _core_is_token_revoked(jti)
        except AuthBlacklistError as e:
            cls._logger.error("检查 Token 黑名单失败", jti=(jti or "")[:8] + "...", error=str(e))
            raise TokenInvalidError(f"检查 Token 黑名单失败: {str(e)}") from e

    @classmethod
    async def _revoke_token_family(cls, fam: str, *, reason: str) -> None:
        """连坐撤销整条 token family（幂等）：拉黑 family 当前 jti + 标记 family 作废。

        复用检测（已轮换 token 再现）/显式登出时调用。写失败不阻断拒绝语义
        （触发场景下该 jti 自身已/将在黑名单），记错误便于排查。

        Args:
            fam: token family 标识。
            reason: 连坐原因（复用检测 family-jti-mismatch / logout 等，进日志）。
        """
        if not fam:
            return
        try:
            current = await _core_family_current_jti(fam)
            if current:
                await cls.revoke_token(current)
            await _core_mark_family_revoked(fam, cls.BLACKLIST_DEFAULT_TTL)
            cls._logger.warning(
                "Token family 已连坐撤销", reason=reason, fam=fam[:8] + "..."
            )
        except Exception as e:
            cls._logger.error(
                "Token family 连坐撤销失败", reason=reason, fam=fam[:8] + "...", error=str(e)
            )

    @classmethod
    async def logout(cls, token: str) -> bool:
        """
        用户登出，撤销 token

        refresh token 登出时连坐撤销整条轮换链（family）：rotation 意味着客户端
        只持最新一枚，杀链可让被偷的旧/新副本都无法再换新 token。

        Args:
            token: Access token 或 Refresh token

        Returns:
            bool: 是否成功
        """
        payload = cls._decode_token(token)
        if not payload:
            return False

        jti = payload.get("jti")
        if jti:
            await cls.revoke_token(jti)

        if payload.get("type") == cls.TOKEN_TYPE_REFRESH:
            fam = payload.get("fam")
            if fam:
                await cls._revoke_token_family(fam, reason="logout")

        return True

    @classmethod
    async def logout_all_sessions(cls, user_id: int) -> int:
        """
        撤销用户所有会话（通过撤销所有关联的 token）

        分批处理（每批 LOGOUT_ALL_BATCH_SIZE 个 jti）：pipeline 批量拉黑后
        立即删除该批 user_tokens 键，避免会话极多的用户（Redis 大键场景）
        一次性收集全量键导致内存与单命令体积无界。

        Args:
            user_id: 用户 ID

        Returns:
            int: 撤销的 token 数量
        """
        try:
            # 裸客户端：scan_iter 在 RedisCache 包装下吞 RedisError 静默返回空，
            # 会让「撤销全部会话」在 Redis 故障时假成功
            from novamind.core.auth.blacklist import get_raw_redis

            raw_client = await get_raw_redis()
            pattern = f"{cls.USER_TOKENS_PREFIX}{user_id}:*"

            ttl = cls.BLACKLIST_DEFAULT_TTL
            batch_size = cls.LOGOUT_ALL_BATCH_SIZE

            async def _revoke_batch(jtis: list[str], keys: list) -> None:
                """拉黑一批 jti 并删除对应 user_tokens 键（pipeline 语义不变）。"""
                async with raw_client.pipeline(transaction=False) as pipe:
                    for jti in jtis:
                        blacklist_key = f"{cls.TOKEN_BLACKLIST_PREFIX}{jti}"
                        pipe.setex(blacklist_key, ttl, "1")
                    await pipe.execute()
                await raw_client.delete(*keys)

            # 边扫描边分批（裸客户端 decode_responses=False，键为 bytes）：
            # 每满一批立即拉黑+删除，内存驻留与往返都有界
            batch_jtis: list[str] = []
            batch_keys: list = []
            revoked_count = 0
            async for key in raw_client.scan_iter(match=pattern, count=100):
                key_str = key.decode("utf-8") if isinstance(key, bytes) else key
                batch_jtis.append(key_str.split(":")[-1])
                batch_keys.append(key)
                if len(batch_jtis) < batch_size:
                    continue
                await _revoke_batch(batch_jtis, batch_keys)
                revoked_count += len(batch_jtis)
                batch_jtis = []
                batch_keys = []

            # 不足一批的尾部余量
            if batch_jtis:
                await _revoke_batch(batch_jtis, batch_keys)
                revoked_count += len(batch_jtis)

            if revoked_count:
                cls._logger.info("已撤销用户所有会话", user_id=user_id, count=revoked_count)
            return revoked_count
        except UserError:
            raise
        except Exception as e:
            cls._logger.error("撤销用户所有会话失败", user_id=user_id, error=str(e))
            raise AuthenticationError(f"撤销用户所有会话失败: {str(e)}")

    @classmethod
    async def revoke_all_user_sessions(cls, user_id: int) -> int:
        """会话吊销统一入口：撤全部已登记 refresh jti + 用户级 iat 黑名单墙 + 断开通知 WS。

        改密/管理员重置/忘记密码重置/停用/软删除/强制下线等安全状态变更统一走
        本方法，使「该用户全部凭证失效」不再散落在三套互不感知的机制里：refresh
        侧逐 jti 撤销（连已登记的轮换 token 一并杀掉），iat 时间戳墙兜底未登记的
        存量 token，WS 长连接立即断开（M-02）。返回值语义同 logout_all_sessions
        （撤销的已登记 token 数）。

        Args:
            user_id: 用户 ID

        Returns:
            int: 撤销的已登记 refresh token 数量
        """
        revoked_count = await cls.logout_all_sessions(user_id)
        await cls.blacklist_all_user_tokens(user_id)
        # WS 断开接线（M-02）：被盗 token 建立的长连接在吊销事件后立即失效
        from novamind.core.ws.connection_manager import manager as ws_manager

        await ws_manager.disconnect_user(user_id)
        return revoked_count

    @classmethod
    async def _add_user_token(cls, user_id: int, jti: str, ttl: int) -> None:
        """
        将 token jti 添加到用户的 token 列表（用于批量撤销）

        Args:
            user_id: 用户 ID
            jti: Token 唯一标识符
            ttl: 过期时间（秒）
        """
        try:
            # 裸客户端：写记录失败必须报错（RedisCache.set 静默降级返回 False）
            from novamind.core.auth.blacklist import get_raw_redis

            raw_client = await get_raw_redis()
            key = f"{cls.USER_TOKENS_PREFIX}{user_id}:{jti}"
            await raw_client.setex(key, ttl, "1")
        except Exception as e:
            cls._logger.error("添加用户 token 记录失败", user_id=user_id, error=str(e))
            raise TokenInvalidError(f"添加用户 token 记录失败: {str(e)}")

    # 用户级 Token 黑名单键前缀（值来自 core/auth/blacklist 单一来源）
    USER_BLACKLIST_PREFIX = _CORE_USER_BLACKLIST_PREFIX

    @classmethod
    async def blacklist_all_user_tokens(cls, user_id: int) -> None:
        """
        将用户的所有 Token 纳入黑名单（用户级黑名单）

        通过在 Redis 中存储用户级黑名单时间戳实现：
        - 当用户被软删除或停用时调用此方法
        - get_current_user 中会检查此黑名单，使该用户的所有 Token 立即失效

        Args:
            user_id: 用户 ID
        """
        try:
            # 裸客户端：黑名单写入失败必须报错（停用/删除用户时写失败被吞
            # 等于没拉黑，全部存量 token 继续有效）
            from novamind.core.auth.blacklist import get_raw_redis

            raw_client = await get_raw_redis()
            key = f"{cls.USER_BLACKLIST_PREFIX}{user_id}"
            # 时间戳墙前移 1 秒（D-7）：读侧判定为 token_iat < wall（严格小于），
            # 墙取当前秒时与吊销同秒签发的存量 access（iat == wall）不会被杀，
            # 可撑到自然过期；前移 1 秒保证吊销时刻所在秒内签发的全部 token 被杀。
            # 秒粒度代价：吊销后同一秒内重新登录签发的新 token 也会被杀（改密/
            # 停用后当前会话整体重登一次），即失败方向安全取舍——宁可多杀
            # （重登即可恢复）不可漏杀（改密/停用前凭证存活）；自吊销次秒起
            # 签发的新 token 一律放行。过期时间与 Refresh Token 最长有效期一致（7天）
            await raw_client.setex(key, cls.BLACKLIST_DEFAULT_TTL, str(int(time.time()) + 1))
            cls._logger.info("已将用户所有 Token 纳入黑名单", user_id=user_id)
        except Exception as e:
            cls._logger.error("用户级 Token 黑名单设置失败", user_id=user_id, error=str(e))
            raise TokenInvalidError(f"用户级 Token 黑名单设置失败: {str(e)}")

    @classmethod
    async def clear_user_blacklist(cls, user_id: int) -> None:
        """
        清除用户级黑名单（用户重新激活时调用）

        Args:
            user_id: 用户 ID
        """
        try:
            # 裸客户端：清除失败必须报错（RedisCache.delete 静默降级返回 0）
            from novamind.core.auth.blacklist import get_raw_redis

            raw_client = await get_raw_redis()
            key = f"{cls.USER_BLACKLIST_PREFIX}{user_id}"
            await raw_client.delete(key)
            cls._logger.info("已清除用户级黑名单", user_id=user_id)
        except Exception as e:
            cls._logger.error("清除用户级黑名单失败", user_id=user_id, error=str(e))
            raise

    @classmethod
    async def is_user_blacklisted(cls, user_id: int, token_iat: int | None = None) -> bool:
        """
        检查用户是否在用户级黑名单中

        Args:
            user_id: 用户 ID
            token_iat: Token 的签发时间戳（可选，用于精确判断）

        Returns:
            bool: 是否在黑名单中
        """
        # 用户级黑名单查询下沉 core/auth/blacklist（含 fail-close 与 iat 精确判断）
        return await _core_is_user_blacklisted(user_id, token_iat=token_iat)

    # ==================== 密码重置 Token ====================

    RESET_TOKEN_PREFIX = "password_reset:"
    RESET_TOKEN_TTL = 30 * 60  # 30 分钟

    @classmethod
    async def generate_reset_token(cls, user_id: int) -> str:
        """
        生成密码重置 Token，存入 Redis

        Args:
            user_id: 用户 ID

        Returns:
            重置 Token 字符串
        """
        import secrets
        token = secrets.token_urlsafe(32)
        get_redis = cls._get_redis_client()
        redis_client = await get_redis()
        await redis_client.setex(
            f"{cls.RESET_TOKEN_PREFIX}{token}",
            cls.RESET_TOKEN_TTL,
            str(user_id),
        )
        cls._logger.info("密码重置 Token 已生成", user_id=user_id)
        return token

    @classmethod
    async def verify_reset_token(cls, token: str) -> int | None:
        """
        验证密码重置 Token

        Args:
            token: 重置 Token

        Returns:
            用户 ID 或 None（无效/过期）
        """
        get_redis = cls._get_redis_client()
        redis_client = await get_redis()
        raw_client = redis_client.redis_client
        user_id_str = await raw_client.get(f"{cls.RESET_TOKEN_PREFIX}{token}")
        if user_id_str is None:
            return None
        if isinstance(user_id_str, bytes):
            user_id_str = user_id_str.decode("utf-8")
        return int(user_id_str)

    @classmethod
    async def invalidate_reset_token(cls, token: str) -> None:
        """
        使密码重置 Token 失效（一次性使用）

        Args:
            token: 重置 Token
        """
        get_redis = cls._get_redis_client()
        redis_client = await get_redis()
        raw_client = redis_client.redis_client
        await raw_client.delete(f"{cls.RESET_TOKEN_PREFIX}{token}")
