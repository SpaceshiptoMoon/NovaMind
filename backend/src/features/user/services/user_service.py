"""用户业务服务：创建/认证/更新/软删除编排，密码哈希在此层落地。"""
from typing import Any

from novamind.core.auth.login_throttle import (
    clear_login_failures,
    is_login_throttled,
    register_login_failure,
)
from novamind.core.middleware.structured_logging import get_logger
from novamind.features.user.exceptions import (
    AuthenticationError,
    PasswordSameAsOldError,
    PermissionDeniedError,
    UserAlreadyExistsError,
    UserCreationError,
    UserError,
    UserNotFoundError,
    UserOperationError,
)
from novamind.features.user.models.user import User as UserModel
from novamind.features.user.models.user import UserStatus
from novamind.features.user.repository.user_repository import UserRepository
from novamind.features.user.schemas.user_schema import UserUpdate
from novamind.features.user.services.auth_service import AuthService
from novamind.setting.yaml_config import get_config
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError

# 模块级日志（静态方法用；实例方法走 self.logger，同一底层 logger）
logger = get_logger(__name__)


class UserService:
    """
    用户服务层，负责处理用户相关的业务逻辑
    包括用户创建、查询、认证、更新等功能
    """

    def __init__(self, user_repository: UserRepository):
        """
        初始化用户服务
        Args:
            user_repository: 用户仓库实例，用于数据持久化操作
        """
        self.logger = get_logger(__name__)
        self.user_repository = user_repository

    async def create_user(
        self,
        username: str,
        email: str,
        password: str,
        phone: str | None = None,
        status: int | None = 1,
        role_code: str = "viewer",
    ) -> UserModel | None:
        """
        创建新用户
        Args:
            username: 用户名
            email: 邮箱
            password: 密码
            phone: 电话号码（可选）
            status: 用户状态（可选，默认为1）
            role_code: 角色编码（可选，默认为 viewer）

        Returns:
            User: 创建成功的用户对象，如果创建失败则抛出异常
        Raises:
            UserAlreadyExistsError: 如果用户名已存在
            UserCreationError: 如果创建过程中发生错误
        """
        try:
            # 检查用户名是否已存在（包含软删除用户，防止唯一约束冲突）
            existing_user = await self.check_user_exists(username)
            if existing_user:
                raise UserAlreadyExistsError(f"用户名 {username} 已存在")

            # 检查邮箱是否已存在（包含软删除用户）
            existing_email = await self.user_repository.get_user_by_email(email, use_cache=False, include_deleted=True)
            if existing_email:
                raise UserAlreadyExistsError(f"邮箱 {email} 已被注册", field="email")

            # 检查手机号是否已存在（包含软删除用户）
            if phone:
                existing_phone = await self.user_repository.get_user_by_phone(phone, include_deleted=True)
                if existing_phone:
                    raise UserAlreadyExistsError(f"手机号 {phone} 已被注册", field="phone")

            # 根据角色编码查询角色，绑定 role_id
            role = await self.user_repository.get_role_by_code(role_code)
            if not role:
                raise UserCreationError(f"角色 {role_code} 不存在")

            # 创建新用户（密码哈希在 Service 层处理）
            from novamind.core.auth.hashing import get_password_hash_async
            user_create = {
                "username": username,
                "email": email,
                "password": await get_password_hash_async(password),
                "phone": phone,
                "status": status,
                "role_id": role.id,
            }
            user = await self.user_repository.create_user(user_create)
            # 记录用户创建成功（关键业务事件）
            self.logger.info("用户创建成功", user_id=user.id, role_code=role_code)

            # 公用本地模型供给（失败不阻断注册：启动期还会幂等补供）
            try:
                from novamind.features.user.services.model_config_service import (
                    ModelConfigService,
                )

                mcs = ModelConfigService(self.user_repository.db)
                created = await mcs.provision_local_whisper_models(user.id)
                if created:
                    self.logger.info(
                        "新用户公用本地模型已供给",
                        user_id=user.id,
                        created=created,
                    )
            except Exception as provision_error:
                self.logger.warning(
                    "公用本地模型供给失败（启动期会补供）",
                    user_id=user.id,
                    error=str(provision_error),
                )
            return user
        except UserAlreadyExistsError:
            # 用户已存在，直接重新抛出异常
            raise
        except UserCreationError:
            # 角色不存在等创建期业务拒绝已带精确语义，显式重抛避免被下方
            # catch-all 二次包装成「创建用户失败: 角色 x 不存在」失真前缀
            raise
        except SQLAlchemyError as e:
            # D-2：注册路径的 DB 基础设施异常不得吞成业务错误——str(exc) 含完整
            # SQL/绑定参数，包进 UserCreationError 会经 400 响应直出泄露面；
            # 完整信息入日志后原样上抛，由全局 500 脱敏分支（N-04）接管
            self.logger.error("创建用户数据库访问失败", error=str(e), exc_info=True)
            raise
        except Exception as e:
            self.logger.error("创建用户失败", error=str(e))
            raise UserCreationError(f"创建用户失败: {str(e)}")

    async def register_user(
        self,
        username: str,
        email: str,
        password: str,
        phone: str | None = None,
        status: int | None = 1,
    ) -> UserModel | None:
        """
        用户自注册（强制 viewer 角色）

        Args:
            username: 用户名
            email: 邮箱
            password: 密码
            phone: 电话号码（可选）
            status: 用户状态（可选，默认为1）

        Returns:
            User: 创建成功的用户对象
        """
        return await self.create_user(
            username=username,
            email=email,
            password=password,
            phone=phone,
            status=status,
            role_code="viewer",
        )





    @staticmethod
    async def request_password_reset(email: str) -> None:
        """忘记密码流程：生成重置 token → 发邮件 → 站内审计通知。

        无论邮箱是否存在均静默成功（防邮箱枚举）；邮件/通知/内部异常不暴露给
        用户但必须留痕（warning 日志，N-12——"不向用户暴露"不等于"不记录"）。
        注意：全部日志不带 email，避免加重枚举侧信息。独立短会话执行（路由无
        db 依赖，本方法自开 session）。
        """
        from novamind.core.database.database import get_db_session

        try:
            async with get_db_session() as db:
                repo = UserRepository(db)
                user = await repo.get_user_by_email(email, use_cache=False)
                if not user:
                    return

                token = await AuthService.generate_reset_token(user.id)

                # 发送重置邮件（失败不影响响应，对用户静默；日志不含 email）
                try:
                    from novamind.features.notification.services.email_service import EmailService

                    reset_link = f"/reset-password?token={token}"
                    await EmailService.send_reset_email(email, reset_link, user.username)
                except Exception as e:
                    logger.warning(
                        "忘记密码邮件发送失败（对用户静默，防枚举）", user_id=user.id, error=str(e)
                    )

                # 站内通知记录（用户此刻未登录无 WS 连接，纯审计记录）
                try:
                    from novamind.features.notification.services.notification_service import (
                        NotificationService,
                    )
                    await NotificationService.notify(
                        db,
                        user_id=user.id,
                        type="password_reset",
                        title="密码重置请求已发送",
                        content=(
                            "我们已向您的邮箱发送密码重置链接，链接有效期有限，请尽快处理。"
                            "若非本人操作请忽略本通知。"
                        ),
                    )
                except Exception as e:
                    logger.warning(
                        "忘记密码站内通知记录失败（对用户静默，防枚举）",
                        user_id=user.id,
                        error=str(e),
                    )
        except Exception as e:
            # 含 DB 故障在内的任何异常都不改变对外成功语义（防枚举），但必须留痕；
            # 日志不带 email，防加重枚举侧信息
            logger.warning("忘记密码流程内部失败（对用户静默，防枚举）", error=str(e))

    async def register_and_login(
        self,
        username: str,
        email: str,
        password: str,
        phone: str | None = None,
    ) -> dict:
        """注册并自动登录（批次 4 自路由层下沉；token 组装与 login_user 同模式）。

        Returns:
            dict: access_token / refresh_token / token_type / expires_in /
            must_change_password / user（结构与 login_user 返回一致）
        """
        user = await self.register_user(
            username=username, email=email, password=password, phone=phone
        )
        config = get_config()
        role_code = user.role.code if user.role else "viewer"
        access_token, refresh_token = await AuthService.create_token_pair(
            user_id=user.id,
            username=user.username,
            email=user.email,
            role_code=role_code,
            status=user.status,
        )
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in": config.security.access_token_expire_minutes * 60,
            "must_change_password": user.must_change_password,
        }

    async def get_user_by_id(self, user_id: int) -> UserModel | None:
        """
        根据用户ID获取用户信息
        Args:
            user_id: 用户ID

        Returns:
            User: 匹配的用户对象，如果不存在则抛出异常
        Raises:
            UserNotFoundError: 如果用户不存在
        """
        user = await self.user_repository.get_user_by_id(user_id)
        if not user:
            raise UserNotFoundError(user_id=user_id)
        return user

    async def get_auth_status(self, user_id: int) -> dict | None:
        """认证状态快照（原 UserStatusResolverAdapter 语义上移，core/auth 消费）。

        派生逻辑已下沉到 user_repository.get_auth_status_cached（快照即
        最终 dict，命中零计算）；本方法保持接口不变，core/auth 不感知缓存。
        失效由 _invalidate_user_cache 在全部用户写入口统一触发，TTL 60s
        为漏失效时的脏读上限（用户被禁用/删除最多延迟 60s 生效）。
        """
        return await self.user_repository.get_auth_status_cached(user_id)

    async def get_user_by_username(self, username: str) -> UserModel | None:
        """
        根据用户名获取用户信息
        Args:
            username: 用户名

        Returns:
            User: 匹配的用户对象，如果不存在则抛出异常
        Raises:
            UserNotFoundError: 如果用户不存在
        """
        try:
            user = await self.user_repository.get_user_by_username(username)
            return user

        except UserError:
            raise
        except SQLAlchemyError as e:
            # D-2 同型治理：查询路径的 DB 基础设施异常不得吞成 400 业务错误——
            # str(e) 含完整 SQL/绑定参数，包进 UserOperationError 会经 400 响应
            # 直出泄露面；完整信息入日志后原样上抛，由全局 500 脱敏分支（N-04）接管
            self.logger.error("获取用户数据库访问失败", username=username, error=str(e), exc_info=True)
            raise
        except Exception as e:
            self.logger.error("获取用户失败", username=username, error=str(e))
            raise UserOperationError(f"获取用户失败: {str(e)}")

    async def get_users(
        self, skip: int = 0, limit: int = 100, keyword: str | None = None
    ) -> list[UserModel]:
        """
        获取用户列表
        Args:
            skip: 跳过的记录数，默认为0
            limit: 返回的最大记录数，默认为100
            keyword: 模糊匹配用户名/邮箱的过滤词（D-12）；空/空白返回全量

        Returns:
            List[User]: 用户对象列表
        """
        try:
            users = await self.user_repository.get_users(skip, limit, keyword)
            return users

        except UserError:
            raise
        except SQLAlchemyError as e:
            # D-2 同型治理：列表查询的 DB 基础设施异常不得吞成 400（泄露面考量
            # 同上）；完整信息入日志后原样上抛，由全局 500 脱敏分支接管
            self.logger.error("获取用户列表数据库访问失败", error=str(e), exc_info=True)
            raise
        except Exception as e:
            self.logger.error("获取用户列表失败", error=str(e))
            raise UserOperationError(f"获取用户列表失败: {str(e)}")

    async def get_usernames_by_ids(self, user_ids: list[int]) -> dict[int, str]:
        """批量查询用户名（供跨 feature 展示层回填作者名；R2 公共面）。

        Returns:
            dict: user_id → username；不存在的 id 不出现在结果中
        """
        if not user_ids:
            return {}
        return await self.user_repository.get_usernames_by_ids(user_ids)

    async def authenticate_user(
        self, username: str, password: str
    ) -> UserModel | None:
        """
        认证用户
        Args:
            username: 用户名
            password: 密码

        Returns:
            User: 认证成功的用户对象，如果认证失败则返回None
        Raises:
            AuthenticationError: 如果认证失败
        """

        try:
            user = await self.user_repository.authenticate_user(username, password)
            if not user:
                # 不记录具体用户名，防止用户枚举攻击
                raise AuthenticationError("用户名或密码错误")
            # 记录认证成功（关键业务事件）
            self.logger.info("用户认证成功", user_id=user.id)
            return user
        except AuthenticationError:
            raise
        except SQLAlchemyError as e:
            # D-2：认证路径的 DB 基础设施异常不吞成 401——message 携带完整 SQL
            # 即泄露面；完整信息入日志后原样上抛，由全局 500 脱敏分支接管
            self.logger.error("认证数据库访问失败", username=username, error=str(e), exc_info=True)
            raise
        except Exception as e:
            self.logger.error("认证失败", username=username, error=str(e))
            raise AuthenticationError(f"认证失败: {str(e)}")

    async def login_user(self, username: str, password: str, ip_address: str = None) -> dict | None:
        """
        用户登录

        Args:
            username: 用户名
            password: 密码
            ip_address: 登录IP地址（可选）

        Returns:
            dict: 包含 access_token, refresh_token 和用户信息的字典

        Raises:
            AuthenticationError: 凭证错误，或该账户登录失败次数已达节流阈值（L-07）
        """
        # L-07 账户维度节流：窗口内失败达阈值后，正确密码也拒绝（多 IP 低速爆破防护）
        if await is_login_throttled(username):
            self.logger.warning("登录触发账户节流", username=username)
            raise AuthenticationError("登录失败次数过多，请稍后再试")

        try:
            user = await self.authenticate_user(username, password)
            if user:
                config = get_config()

                # 创建 access token 和 refresh token 对
                role_code = user.role.code if user.role else "viewer"
                access_token, refresh_token = await AuthService.create_token_pair(
                    user_id=user.id,
                    username=user.username,
                    email=user.email,
                    role_code=role_code,
                    status=user.status,
                )

                # 更新登录信息（最后登录时间、IP、登录次数）
                if ip_address:
                    await self.user_repository.update_login_info(user.id, ip_address)

                # 登录成功清零失败计数（窗口内成功即重置爆破进度）
                await clear_login_failures(username)

                # 记录登录成功（关键业务事件）
                self.logger.info("用户登录成功", user_id=user.id)

                return {
                    "access_token": access_token,
                    "refresh_token": refresh_token,
                    "token_type": "bearer",
                    "expires_in": config.security.access_token_expire_minutes * 60,
                    "must_change_password": user.must_change_password,
                    "user": {
                        "id": user.id,
                        "username": user.username,
                        "email": user.email,
                        "role_code": role_code,
                        "is_admin": role_code == "admin",
                    },
                }

        except SQLAlchemyError as e:
            # D-2：登录路径的 DB 基础设施异常不吞成 401——message 携带完整 SQL/
            # 绑定参数即泄露面；不入账户失败计数（与凭证错误区分），完整信息入
            # 日志后原样上抛，由全局 500 脱敏分支（N-04）接管
            self.logger.error("登录数据库访问失败", username=username, error=str(e), exc_info=True)
            raise
        except AuthenticationError:
            # 凭证错误计入账户维度失败计数（仅认证失败计数，基础设施异常不计）
            await register_login_failure(username)
            raise
        except Exception as e:
            self.logger.error("登录失败", username=username, error=str(e))
            raise AuthenticationError(f"登录失败: {str(e)}")

    async def refresh_token(self, refresh_token: str) -> dict[str, Any] | None:
        """
        刷新访问令牌

        Args:
            refresh_token: 刷新令牌

        Returns:
            dict: 包含新的 access_token 和 refresh_token 的字典

        Raises:
            AuthenticationError: 刷新令牌无效
        """
        # 定义获取用户信息的回调函数，用于验证用户状态
        async def _get_user_info(uid: int):
            user = await self.user_repository.get_user_by_id(uid, use_cache=False)
            if user:
                role_code = user.role.code if user.role else None
                return {
                    "id": user.id,
                    "email": user.email,
                    "role_code": role_code,
                    "is_admin": role_code == "admin",
                    "status": user.status,
                }
            return None

        result = await AuthService.refresh_access_token(refresh_token, get_user_func=_get_user_info)
        if not result:
            raise AuthenticationError("刷新令牌无效或已过期")

        new_access_token, new_refresh_token, user_id = result

        self.logger.info("Token 刷新成功", user_id=user_id)

        config = get_config()
        return {
            "access_token": new_access_token,
            "refresh_token": new_refresh_token,
            "token_type": "bearer",
            "expires_in": config.security.access_token_expire_minutes * 60,
        }

    async def logout(self, token: str) -> bool:
        """
        用户登出，撤销令牌

        Args:
            token: Access token 或 Refresh token

        Returns:
            bool: 是否成功
        """
        success = await AuthService.logout(token)
        if success:
            self.logger.info("用户登出成功")
        return success

    async def update_user(
        self,
        user_id: int,
        user_update: UserUpdate,
        *,
        allow_super_admin_reset: bool = False,
        operator_id: int | None = None,
        operator_is_admin: bool = False,
    ) -> UserModel | None:
        """
        更新用户信息
        Args:
            user_id: 用户ID
            user_update: 用户更新数据（Pydantic 模型）
            allow_super_admin_reset: 允许对超管重置密码（启动期 create_admin_user
                的 YAML 授权通道；API 路径不得传 True）
            operator_id: 操作者用户 ID（API 路径传入，供状态变更守卫拦「改自己」；
            启动期 YAML 重置路径不传）
            operator_is_admin: 操作者是否管理员（API 路径传入；管理员经本接口
                重置密码免验旧密码，M-04）

        Returns:
            User: 更新后的用户对象，如果用户不存在则返回None
        Raises:
            UserNotFoundError: 如果用户不存在
            UserAlreadyExistsError: 如果新用户名/邮箱/手机号已被占用
            PermissionDeniedError: 状态变更命中守卫（对超管操作/操作者改自己/已删除用户）
            AuthenticationError: 非管理员修改密码未提供/提供错误的当前密码
        """
        update_data = user_update.model_dump(exclude_unset=True)

        # 唯一性检查：如果更新了用户名、邮箱或手机号，检查是否已被占用（包含软删除用户）
        if "username" in update_data:
            existing = await self.user_repository.get_user_by_username(update_data["username"], use_cache=False, include_deleted=True)
            if existing and existing.id != user_id:
                raise UserAlreadyExistsError(f"用户名 {update_data['username']} 已存在", field="username")
        if "email" in update_data:
            existing = await self.user_repository.get_user_by_email(update_data["email"], use_cache=False, include_deleted=True)
            if existing and existing.id != user_id:
                raise UserAlreadyExistsError(f"邮箱 {update_data['email']} 已被注册", field="email")
        if "phone" in update_data and update_data.get("phone"):
            existing = await self.user_repository.get_user_by_phone(update_data["phone"], include_deleted=True)
            if existing and existing.id != user_id:
                raise UserAlreadyExistsError(f"手机号 {update_data['phone']} 已被注册", field="phone")

        # 安全规则：普通 update_user 接口不允许修改角色（role_code / is_admin 均不接受）
        # 角色分配由 Task 8 专用 PUT /users/{id}/role 端点经 repository 直写，不经此处 schema
        if "role_code" in update_data or "is_admin" in update_data:
            from novamind.features.user.exceptions import PermissionDeniedError
            raise PermissionDeniedError(message="角色字段请使用专用角色分配端点修改")

        # 状态变更守卫：schema 已限 status ∈ {0,1}，此处补状态机与权限双闸——
        # 直写 status 不经 toggle 守卫曾是「半删除」脏状态与锁死超管的旁路
        if "status" in update_data and update_data["status"] is not None:
            from novamind.features.user.exceptions import PermissionDeniedError

            target = await self.user_repository.get_user_by_id(user_id, use_cache=False)
            if not target:
                raise UserNotFoundError(user_id=user_id)
            if target.status == UserStatus.DELETED:
                raise PermissionDeniedError(message="已删除用户不可经更新接口变更状态")
            await self._ensure_status_change_allowed(target, operator_id)

            # 副作用对齐 toggle_user_status：停用走统一会话吊销入口（含 refresh），
            # 启用清黑名单
            if update_data["status"] == UserStatus.INACTIVE:
                await AuthService.revoke_all_user_sessions(user_id)
            elif update_data["status"] == UserStatus.ACTIVE:
                await AuthService.clear_user_blacklist(user_id)

        # 密码哈希在 Service 层处理（不在 Repository 层）
        password_changed = False
        if "password" in update_data and update_data["password"]:
            # 超管保护在前：目标是超管时整体操作直接拒绝（403），不泄露改密守卫细节
            # （本人走 change-password 流程；启动期 YAML 重置走 allow_super_admin_reset）
            target = None
            if not allow_super_admin_reset:
                target = await self.user_repository.get_user_by_id(user_id, use_cache=False)
                await self._ensure_not_super_admin(target)
            # M-04 凭证确认：非管理员经本接口修改密码必须验证当前密码——
            # 「持 token ≠ 本人意愿」，被盗 access token 不得改密锁出原主人。
            # 复核修正：同时豁免 allow_super_admin_reset——startup.py 启动期重置
            # 只传 allow_super_admin_reset 不传 operator_is_admin，守卫若不豁免
            # 会要求 old_password 直接崩。管理员重置他人密码不受影响。
            if not operator_is_admin and not allow_super_admin_reset:
                from novamind.core.auth.hashing import verify_password_async

                if not update_data.get("old_password"):
                    raise AuthenticationError("修改密码需提供当前密码")
                if not target or not await verify_password_async(
                    update_data["old_password"], target.password_hash
                ):
                    raise AuthenticationError("当前密码错误")
            from novamind.core.auth.hashing import get_password_hash_async
            user_update.password = await get_password_hash_async(update_data["password"])
            password_changed = True

        user = await self.user_repository.update_user(user_id, user_update)
        if not user:
            raise UserNotFoundError(user_id=user_id)

        # 密码被修改时：旧 token 全部失效 + 清除强制改密标记，与其他改密路径语义一致
        if password_changed:
            await self._apply_password_changed_effects(user_id)

        return user

    async def _apply_password_changed_effects(self, user_id: int) -> None:
        """密码变更后的联动处理：清除强制改密标记 + 统一吊销该用户全部会话。"""
        from sqlalchemy import update as sa_update
        async with self.user_repository.db.begin_nested():
            stmt = sa_update(UserModel).where(UserModel.id == user_id).values(must_change_password=False)
            await self.user_repository.db.execute(stmt)
        await AuthService.revoke_all_user_sessions(user_id)

    async def _ensure_not_super_admin(self, user: UserModel) -> None:
        """最高管理员保护：不可被其他管理员删除/停用/重置密码/改角色。

        绝对规则，无需操作者上下文——即使是超管本人或另一超管也不经这些
        管理端点操作（超管改自己密码走 change-password 流程）。
        """
        if user is not None and getattr(user, "is_super_admin", False):
            raise PermissionDeniedError(message="最高管理员账户不可执行此操作")

    async def _ensure_status_change_allowed(
        self, target: UserModel, operator_id: int | None
    ) -> None:
        """状态变更公共守卫：最高管理员不可被操作，操作者不得变更自身状态。

        toggle_user_status 与 update_user 的 status 字段共用，防止直写路径
        绕过 toggle 的既有保护。

        Args:
            target: 被操作的目标用户实体。
            operator_id: 操作者用户 ID；None 表示非 API 路径（启动期任务），
                此时仅做超管保护。

        Raises:
            PermissionDeniedError: 目标是最高管理员，或操作者变更自身状态。
        """
        await self._ensure_not_super_admin(target)
        if operator_id is not None and target is not None and operator_id == target.id:
            raise PermissionDeniedError(message="不能修改自己的账户状态")

    async def toggle_user_status(self, user_id: int) -> tuple[bool, int]:
        """
        切换用户状态（ACTIVE ↔ INACTIVE）
        Args:
            user_id: 用户ID

        Returns:
            tuple[bool, int]: (操作是否成功, 新状态值)
        """
        try:
            target = await self.user_repository.get_user_by_id(user_id, use_cache=False)
            await self._ensure_status_change_allowed(target, operator_id=None)
            success, new_status = await self.user_repository.toggle_user_status(user_id)
            if success:
                status_text = "停用" if new_status == UserStatus.INACTIVE else "激活"
                # 停用时将用户所有 Token 纳入黑名单，激活时清除黑名单
                if new_status == UserStatus.INACTIVE:
                    await AuthService.revoke_all_user_sessions(user_id)
                else:
                    await AuthService.clear_user_blacklist(user_id)
                self.logger.info("用户状态切换成功", user_id=user_id, new_status=new_status, status_text=status_text)
            return success, new_status
        except UserError:
            raise
        except SQLAlchemyError as e:
            # D-2 同型治理：状态切换的 DB 基础设施异常不得吞成 400 业务错误——
            # str(e) 含完整 SQL/约束名；完整信息入日志后原样上抛，由全局 500
            # 脱敏分支（N-04）接管
            self.logger.error("切换用户状态数据库访问失败", user_id=user_id, error=str(e), exc_info=True)
            raise
        except Exception as e:
            self.logger.error("切换用户状态失败", user_id=user_id, error=str(e))
            raise UserOperationError(f"切换用户状态失败: {str(e)}")

    async def soft_delete_user(self, user_id: int) -> bool:
        """
        软删除用户账户
        Args:
            user_id: 用户ID

        Returns:
            bool: 如果成功删除返回True，如果用户不存在返回False
        """
        try:
            await self._ensure_not_super_admin(
                await self.user_repository.get_user_by_id(user_id, use_cache=False)
            )
            success = await self.user_repository.soft_delete(user_id)
            if success:
                # 将用户所有 Token 纳入黑名单，使其立即失效
                await AuthService.revoke_all_user_sessions(user_id)
                self.logger.info("用户软删除成功", user_id=user_id)
            return success
        except UserError:
            raise
        except SQLAlchemyError as e:
            # D-2 同型治理：软删除的 DB 基础设施异常不得吞成 400 业务错误
            # （泄露面考量同上）；完整信息入日志后原样上抛，由全局 500 脱敏分支接管
            self.logger.error("软删除用户数据库访问失败", user_id=user_id, error=str(e), exc_info=True)
            raise
        except Exception as e:
            self.logger.error("软删除用户失败", user_id=user_id, error=str(e))
            raise UserOperationError(f"软删除用户失败: {str(e)}")

    async def check_user_exists(self, username: str) -> bool:
        """
        检查用户是否存在
        Args:
            username: 用户名

        Returns:
            bool: 如果用户存在返回True，否则返回False
        """
        try:
            user = await self.user_repository.get_user_by_username(username, use_cache=False, include_deleted=True)
            exists = user is not None
            return exists
        except UserError:
            raise
        except SQLAlchemyError as e:
            # D-2：注册唯一性检查位于认证/注册路径，DB 异常不得包成 400 业务
            # 错误（str(e) 泄露完整 SQL）；上抛走全局 500 脱敏分支
            self.logger.error("检查用户存在性数据库访问失败", username=username, error=str(e), exc_info=True)
            raise
        except Exception as e:
            self.logger.error("检查用户是否存在失败", username=username, error=str(e))
            raise UserOperationError(f"检查用户是否存在失败: {str(e)}")

    async def admin_reset_password(self, user_id: int) -> tuple[str, int]:
        """
        管理员重置用户密码，生成临时密码

        Args:
            user_id: 用户 ID

        Returns:
            (临时密码, user_id)

        Raises:
            UserNotFoundError: 用户不存在
        """
        import secrets

        from novamind.core.auth.hashing import get_password_hash_async

        user = await self.user_repository.get_user_by_id(user_id, use_cache=False)
        if not user:
            raise UserNotFoundError(f"用户 {user_id} 不存在")
        # 最高管理员保护：管理员重置密码端点不可重置超管密码
        await self._ensure_not_super_admin(user)

        # 生成 16 位临时密码
        temp_password = secrets.token_urlsafe(12)
        hashed = await get_password_hash_async(temp_password)

        # 直写密码哈希并设置强制改密标记（不经过 UserUpdate 请求模型——
        # 其 password 字段 max_length=30 + 强度校验针对明文口令，会拒绝 97 字符的 argon2 哈希）
        await self._set_password_hash(user_id, hashed)
        await self._set_must_change_password(user_id, True)

        # 黑名单所有 Token，强制重新登录
        await AuthService.revoke_all_user_sessions(user_id)

        self.logger.info("管理员已重置用户密码", user_id=user_id)
        return temp_password, user_id

    async def _set_password_hash(self, user_id: int, hashed_password: str) -> None:
        """直写密码哈希列（内部路径，绕过请求 schema 的明文口令校验）。"""
        async with self.user_repository.db.begin_nested():
            stmt = update(UserModel).where(UserModel.id == user_id).values(password_hash=hashed_password)
            await self.user_repository.db.execute(stmt)
        await self.user_repository._invalidate_user_cache(user_id)

    async def _set_must_change_password(self, user_id: int, value: bool) -> None:
        """直写强制改密标记（内部路径，绕过 update_user 字段白名单）。"""
        async with self.user_repository.db.begin_nested():
            stmt = update(UserModel).where(UserModel.id == user_id).values(must_change_password=value)
            await self.user_repository.db.execute(stmt)
        # must_change_password 是认证快照字段：不失效则改密后旧标记残留一个 TTL，
        # 用户改完密码仍被强制改密门禁拒绝
        await self.user_repository._invalidate_user_cache(user_id)

    async def change_password(
        self, user_id: int, old_password: str, new_password: str
    ) -> bool:
        """
        用户修改密码

        Args:
            user_id: 用户 ID
            old_password: 当前密码
            new_password: 新密码

        Returns:
            是否修改成功

        Raises:
            AuthenticationError: 当前密码错误
            UserNotFoundError: 用户不存在
            PasswordSameAsOldError: 新密码与当前密码相同
        """
        from novamind.core.auth.hashing import get_password_hash_async, verify_password_async

        if new_password == old_password:
            raise PasswordSameAsOldError()

        user = await self.user_repository.get_user_by_id(user_id, use_cache=False)
        if not user:
            raise UserNotFoundError(f"用户 {user_id} 不存在")

        # 验证旧密码
        if not await verify_password_async(old_password, user.password_hash):
            raise AuthenticationError("当前密码错误")

        # 哈希新密码并直写（不经 UserUpdate 请求模型，理由同 admin_reset_password）
        hashed = await get_password_hash_async(new_password)
        await self._set_password_hash(user_id, hashed)

        # 清除强制改密标记 + 黑名单所有 Token，强制重新登录
        await self._set_must_change_password(user_id, False)
        await AuthService.revoke_all_user_sessions(user_id)

        self.logger.info("用户已修改密码", user_id=user_id)
        return True

    async def reset_password_by_token(self, token: str, new_password: str) -> int:
        """
        通过重置 Token 设置新密码（忘记密码流程）

        业务逻辑归 Service 层：Token 验证、密码落库、一次性失效、强制重新登录。

        Args:
            token: 重置 Token
            new_password: 新密码（明文，强度已在请求 schema 校验）

        Returns:
            user_id: 重置成功的用户 ID

        Raises:
            AuthenticationError: Token 无效或已过期
            UserNotFoundError: 用户不存在
        """
        user_id = await AuthService.verify_reset_token(token)
        if user_id is None:
            raise AuthenticationError("重置链接无效或已过期")

        user = await self.user_repository.get_user_by_id(user_id, use_cache=False)
        if not user:
            raise UserNotFoundError(f"用户 {user_id} 不存在")

        from novamind.core.auth.hashing import get_password_hash_async
        hashed = await get_password_hash_async(new_password)
        await self._set_password_hash(user_id, hashed)

        # 使 Token 失效（一次性使用）
        await AuthService.invalidate_reset_token(token)

        # 黑名单所有 Token，强制重新登录
        await AuthService.revoke_all_user_sessions(user_id)

        self.logger.info("用户通过重置链接修改密码", user_id=user_id)
        return user_id
