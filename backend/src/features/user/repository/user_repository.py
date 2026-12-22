"""
用户仓储

处理用户的数据访问操作
支持 Redis 缓存
"""

import asyncio
import time

from novamind.core.auth.hashing import verify_password_async
from novamind.core.middleware.structured_logging import get_logger
from novamind.features.user.models.role import Role
from novamind.features.user.models.user import User, UserStatus
from novamind.features.user.schemas.user_schema import UserUpdate
from novamind.shared.storage.client_factory import get_redis_client
from sqlalchemy import event, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

# 缓存 TTL 常量
USER_CACHE_TTL = 7200  # 2 小时
AUTH_STATUS_CACHE_TTL = 60  # 认证状态快照 TTL（秒）；上限即「禁用/删除用户被踢出的最大延迟」

logger = get_logger(__name__)

# 提交后二次失效任务的强引用：事件循环只弱引用 task，不持有会被中途回收
_post_commit_tasks: set[asyncio.Task] = set()


class UserRepository:
    # 允许通过 update_user 更新的字段白名单
    # 注意：role_id 不从此处开放，角色分配由专用端点/Task 8 负责，防止客户端直接注入提权
    """用户数据访问：查询/更新/状态管理，附 Redis 缓存（角色分配不经此处防提权）。"""
    _UPDATABLE_FIELDS = frozenset({
        "username", "email", "phone", "status",
    })

    def __init__(self, db: AsyncSession = None):
        """绑定数据库会话，缓存客户端懒加载。"""
        self.db = db
        self._cache = None

    async def _get_cache(self):
        """获取 Redis 缓存客户端"""
        if self._cache is None:
            self._cache = await get_redis_client()
        return self._cache

    def _get_user_cache_key(self, user_id: int) -> str:
        """生成用户 ID 缓存键"""
        return f"user:id:{user_id}"

    def _get_username_cache_key(self, username: str) -> str:
        """生成用户名缓存键"""
        return f"user:name:{username}"

    async def _cache_user(self, user: User) -> None:
        """缓存用户信息"""
        try:
            cache = await self._get_cache()
            user_data = {
                "id": user.id,
                "username": user.username,
                "email": user.email,
                "phone": user.phone,
                "role_id": user.role_id,
                "status": user.status,
                "created_at": user.created_at.isoformat() if user.created_at else None,
            }
            # 缓存 ID 索引
            await cache.set(self._get_user_cache_key(user.id), user_data, expire=USER_CACHE_TTL)
            # 缓存用户名索引
            await cache.set(self._get_username_cache_key(user.username), {"id": user.id}, expire=USER_CACHE_TTL)
        except Exception as e:
            logger.warning("缓存用户信息失败", user_id=user.id, error=str(e))

    async def _invalidate_user_cache(self, user_id: int, username: str = None) -> None:
        """失效用户缓存（含认证状态快照）。

        本方法是用户写入口的统一失效点：update_user / toggle_user_status /
        soft_delete / update_login_info / _set_password_hash 均经此处，
        认证快照在此一并删除即可全覆盖，新增写入口只要调本方法即自动覆盖。
        """
        await self._delete_user_cache_keys(user_id, username)
        self._schedule_post_commit_invalidation(user_id, username)

    async def _delete_user_cache_keys(self, user_id: int, username: str | None = None) -> None:
        """删除用户的全部缓存键；Redis 故障只告警，不影响主流程。"""
        try:
            cache = await self._get_cache()
            await cache.delete(self._get_user_cache_key(user_id))
            await cache.delete(self._get_auth_status_cache_key(user_id))
            if username:
                await cache.delete(self._get_username_cache_key(username))
            logger.debug("用户缓存已失效", user_id=user_id)
        except Exception as e:
            logger.warning("失效用户缓存失败", user_id=user_id, error=str(e))

    def _schedule_post_commit_invalidation(
        self, user_id: int, username: str | None = None
    ) -> None:
        """注册事务提交后的二次失效，关闭「失效早于提交」的竞态窗口。

        repository 不提交事务，写入口的失效发生在 commit 之前：并发请求可能在
        失效之后、提交之前 miss，把尚未变更的旧状态回填进缓存。提交之后的回填
        读到的都是新值，所以提交后再删一次即可清掉窗口内的脏回填。

        注册失败（测试桩会话、无事件循环）时退化为只有立即失效，脏读上限仍由
        TTL 兜底。事务回滚时监听器不触发，随请求级会话一起销毁。
        """
        sync_session = getattr(self.db, "sync_session", None)
        if sync_session is None:
            return

        def _after_commit(_session) -> None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            task = loop.create_task(self._delete_user_cache_keys(user_id, username))
            _post_commit_tasks.add(task)
            task.add_done_callback(_post_commit_tasks.discard)

        try:
            event.listen(sync_session, "after_commit", _after_commit, once=True)
        except Exception as e:
            logger.warning("注册提交后失效失败，仅保留立即失效", user_id=user_id, error=str(e))

    def _get_auth_status_cache_key(self, user_id: int) -> str:
        """生成认证状态快照缓存键"""
        return f"auth:status:{user_id}"

    async def create_user(self, user_create: dict) -> User:
        """
        创建新用户

        Args:
            user_create: 用户创建数据字典

        Returns:
            User: 新创建的用户对象

        Raises:
            ValueError: 数据库会话未设置或用户名/邮箱已存在
        """
        if not self.db:
            raise ValueError("数据库会话未设置")

        hashed_password = user_create["password"]  # 密码已在 Service 层完成哈希
        new_user = User(
            username=user_create["username"],
            email=user_create["email"],
            phone=user_create.get("phone"),
            password_hash=hashed_password,
            role_id=user_create.get("role_id"),
            status=user_create.get("status", UserStatus.ACTIVE),
        )
        try:
            # 使用嵌套事务（SAVEPOINT），支持外部已有事务的情况
            async with self.db.begin_nested():
                self.db.add(new_user)
                await self.db.flush()  # 获取自增 ID 但不提交
                await self.db.refresh(new_user)
            # 注意：不在此处 commit，由调用方统一管理事务
            # 这允许调用方在多个操作后统一提交或回滚
            return new_user
        except IntegrityError:
            # 嵌套事务会自动回滚 SAVEPOINT，无需手动 rollback
            raise ValueError("用户名或邮箱已被注册")

    async def get_role_by_code(self, code: str) -> Role | None:
        """根据角色编码获取角色（方法名带缓存字样，实为直查）。

        Args:
            code: 角色唯一编码。

        Returns:
            角色记录，无则 None。

        Raises:
            ValueError: 数据库会话未设置。
        """
        if not self.db:
            raise ValueError("数据库会话未设置")

        stmt = select(Role).where(Role.code == code)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_user_by_username(self, username: str, use_cache: bool = True, include_deleted: bool = False) -> User | None:
        """根据用户名获取用户（带缓存）

        Args:
            username: 用户名
            use_cache: 是否使用缓存
            include_deleted: 是否包含已软删除的用户（用于唯一性检查）
        """
        if not self.db:
            raise ValueError("数据库会话未设置")

        # include_deleted=True 时跳过缓存（缓存只存活跃用户）
        # 尝试从缓存获取
        if use_cache and not include_deleted:
            try:
                cache = await self._get_cache()
                username_cache_key = self._get_username_cache_key(username)
                cached_id = await cache.get(username_cache_key)

                if cached_id is not None:
                    # 通过 ID 缓存获取完整用户信息
                    user_id = cached_id.get("id")
                    if user_id:
                        user_cache_key = self._get_user_cache_key(user_id)
                        cached_user = await cache.get(user_cache_key)
                        if cached_user is not None:
                            logger.debug("用户缓存命中", username=username, user_id=user_id)
                            # 使用 session.get() 优先从 identity map 获取，减少 DB 查询
                            user = await self.db.get(User, user_id)
                            if user is None:
                                return None
                            # 刷新对象以确保获取数据库最新状态，
                            # 避免 expire_on_commit=False 下 identity map 持有过期数据
                            await self.db.refresh(user)
                            if user.deleted_at is not None or user.status == UserStatus.DELETED:
                                return None
                            return user
            except Exception as e:
                logger.warning("读取用户缓存失败", username=username, error=str(e))

        # 从数据库获取
        conditions = [User.username == username]
        if not include_deleted:
            conditions.append(User.deleted_at.is_(None))
        stmt = select(User).where(*conditions)
        result = await self.db.execute(stmt)
        user = result.scalar_one_or_none()

        # 缓存结果（仅活跃用户）
        if user and use_cache and not include_deleted:
            await self._cache_user(user)

        return user

    async def get_user_by_id(self, user_id: int, use_cache: bool = True) -> User | None:
        """根据用户 ID 获取用户（带缓存，已删除用户视为不存在）。

        Args:
            user_id: 用户 ID。
            use_cache: 是否走 Redis 缓存，默认 True；缓存失败自动降级直查。

        Returns:
            用户记录；不存在或已删除返回 None。

        Raises:
            ValueError: 数据库会话未设置。
        """
        if not self.db:
            raise ValueError("数据库会话未设置")

        # 尝试从缓存获取
        if use_cache:
            try:
                cache = await self._get_cache()
                cache_key = self._get_user_cache_key(user_id)
                cached_user = await cache.get(cache_key)

                if cached_user is not None:
                    logger.debug("用户缓存命中", user_id=user_id)
                    # 使用 session.get() 优先从 identity map 获取，减少 DB 查询
                    user = await self.db.get(User, user_id)
                    if user is None:
                        return None
                    # 刷新对象以确保获取数据库最新状态，
                    # 避免 expire_on_commit=False 下 identity map 持有过期数据
                    await self.db.refresh(user)
                    if user.deleted_at is not None or user.status == UserStatus.DELETED:
                        return None
                    return user
            except Exception as e:
                logger.warning("读取用户缓存失败", user_id=user_id, error=str(e))

        # 从数据库获取
        stmt = select(User).where(
            User.id == user_id,
            User.deleted_at.is_(None),
        )
        result = await self.db.execute(stmt)
        user = result.scalar_one_or_none()

        # 缓存结果
        if user and use_cache:
            await self._cache_user(user)

        return user

    async def get_auth_status_cached(self, user_id: int) -> dict | None:
        """认证状态快照（Redis dict，TTL 60s），供每请求认证链使用。

        与 get_user_by_id 的 ORM 对象缓存刻意并存、形状不同：快照是纯
        dict，命中路径不回 identity map、不 refresh、不触发 role 懒加载
        （旧用户缓存命中反而比直查多出 refresh+selectin 两条 SQL，是负
        收益）。已删除用户返回 None 且不缓存，与直查语义一致。

        失效：_invalidate_user_cache 一并删快照（覆盖 update/toggle/
        软删/改密全部写入口）；角色分配变更由 role_service 单独失效。
        两者都在事务提交后再删一次。Redis 故障时降级直查，不阻断认证。

        调用前提：本会话内未修改过该用户。会话工厂 autoflush=False，同会话
        先改 role_id 再调本方法时，identity map 命中的旧对象不重载 role
        关系，会把陈旧 role_code 回填进快照。现有调用方（HTTP/WS 认证链、
        API key 校验）都在请求开头只读调用，满足前提。

        Args:
            user_id: 用户 ID。

        Returns:
            认证所需字段快照 dict；用户不存在/已删除返回 None。
        """
        key = self._get_auth_status_cache_key(user_id)
        try:
            cache = await self._get_cache()
            snap = await cache.get(key)
            if snap is not None:
                logger.debug("认证快照命中", user_id=user_id)
                return snap
        except Exception as e:
            logger.warning("读取认证快照失败，降级直查", user_id=user_id, error=str(e))

        stmt = select(User).where(User.id == user_id, User.deleted_at.is_(None))
        result = await self.db.execute(stmt)
        user = result.scalar_one_or_none()
        if not user:
            return None

        # lazy="selectin"：主查询已随行加载 role，此访问不触发新查询
        role_code = user.role.code if user.role else None
        snap = {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "role_code": role_code,
            "is_admin": role_code == "admin",
            "status": user.status,
            "is_active": user.status == UserStatus.ACTIVE,
            "is_deleted": user.status == UserStatus.DELETED,
            "must_change_password": bool(user.must_change_password),
        }
        try:
            cache = await self._get_cache()
            await cache.set(key, snap, expire=AUTH_STATUS_CACHE_TTL)
        except Exception as e:
            logger.warning("写认证快照失败", user_id=user_id, error=str(e))
        return snap

    async def invalidate_auth_status(self, user_id: int) -> None:
        """主动失效认证快照（供 user_repository 写入口之外的调用方使用，如角色变更）。"""
        try:
            cache = await self._get_cache()
            await cache.delete(self._get_auth_status_cache_key(user_id))
        except Exception as e:
            logger.warning("失效认证快照失败", user_id=user_id, error=str(e))
        # 角色变更没有 token 黑名单兜底，降级后的 is_admin 残留只能靠这里清掉
        self._schedule_post_commit_invalidation(user_id)

    async def get_users(
        self, skip: int = 0, limit: int = 100, keyword: str | None = None
    ) -> list[User]:
        """获取用户列表（排除已删除用户），支持用户名/邮箱模糊过滤。

        Args:
            skip: 偏移量，默认 0。
            limit: 数量上限，默认 100。
            keyword: 模糊匹配用户名或邮箱（大小写不敏感）；空/空白视为不过滤。
                含 ``%``/``_`` 时按字面量匹配（通配符转义），防止过宽匹配
                （审计 D-12：keyword 失效导致全量返回、误停 19 个账号）。

        Returns:
            用户列表，按主键顺序分页。

        Raises:
            ValueError: 数据库会话未设置。
        """
        if not self.db:
            raise ValueError("数据库会话未设置")
        conditions = [
            User.status != UserStatus.DELETED,
            User.deleted_at.is_(None),
        ]
        cleaned = (keyword or "").strip()
        if cleaned:
            # 参数化 ilike + 通配符字面量转义：匹配面只由用户输入的原文决定
            escaped = cleaned.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            conditions.append(
                or_(
                    User.username.ilike(pattern, escape="\\"),
                    User.email.ilike(pattern, escape="\\"),
                )
            )
        stmt = select(User).where(*conditions).offset(skip).limit(limit)
        result = await self.db.execute(stmt)
        return result.scalars().all()

    async def get_usernames_by_ids(self, user_ids: list[int]) -> dict[int, str]:
        """批量查询 user_id 到 username 的映射（不存在的 id 不在结果中）。

        Args:
            user_ids: 用户 ID 列表。

        Returns:
            user_id 到 username 的字典。

        Raises:
            ValueError: 数据库会话未设置。
        """
        if not self.db:
            raise ValueError("数据库会话未设置")
        stmt = select(User.id, User.username).where(User.id.in_(user_ids))
        result = await self.db.execute(stmt)
        return dict(result.all())

    async def update_user(
        self, user_id: int, user_update: UserUpdate
    ) -> User | None:
        """
        更新用户信息（同时失效缓存）

        Args:
            user_id: 用户ID
            user_update: 用户更新数据

        Returns:
            Optional[User]: 更新后的用户对象，用户不存在时返回 None
        """
        if not self.db:
            raise ValueError("数据库会话未设置")

        # 先获取用户（不使用缓存，确保获取最新数据）
        db_user = await self.get_user_by_id(user_id, use_cache=False)
        if not db_user:
            return None

        old_username = db_user.username

        update_data = user_update.model_dump(exclude_unset=True)

        # 构建更新字段字典（仅允许白名单内的字段）
        values_to_update = {}
        for field, value in update_data.items():
            # password 是特殊字段，映射到 User.password_hash
            if field == "password" and value:
                values_to_update["password_hash"] = value  # 密码已在 Service 层完成哈希
            elif field in self._UPDATABLE_FIELDS and hasattr(User, field):
                values_to_update[field] = value

        if values_to_update:
            # 使用嵌套事务（支持外部已有事务的情况）
            async with self.db.begin_nested():
                stmt = update(User).where(User.id == user_id).values(**values_to_update)
                await self.db.execute(stmt)
            # 注意：不在此处 commit，由调用方统一管理事务

        # 失效缓存
        await self._invalidate_user_cache(user_id, old_username)

        # 重新获取更新后的用户（不使用缓存）
        return await self.get_user_by_id(user_id, use_cache=False)

    async def authenticate_user(self, username: str, password: str) -> User | None:
        """
        验证用户身份

        只有 status == ACTIVE 的用户才能登录
        """
        if not self.db:
            raise ValueError("数据库会话未设置")

        user = await self.get_user_by_username(username)
        if not user or not await verify_password_async(password, user.password_hash):
            return None

        # 只有 ACTIVE 状态的用户才能登录
        if user.status != UserStatus.ACTIVE:
            return None

        return user

    async def toggle_user_status(self, user_id: int) -> tuple[bool, int]:
        """
        切换用户状态（ACTIVE ↔ INACTIVE）

        Args:
            user_id: 用户ID

        Returns:
            tuple[bool, int]: (操作是否成功, 新状态值)
        """
        if not self.db:
            raise ValueError("数据库会话未设置")

        # 先查询当前状态
        user = await self.get_user_by_id(user_id)
        if not user:
            return False, 0

        # 仅允许 ACTIVE <-> INACTIVE 切换，BANNED/DELETED 状态不允许通过此接口切换
        if user.status not in (UserStatus.ACTIVE, UserStatus.INACTIVE):
            return False, user.status

        # 切换状态
        new_status = UserStatus.INACTIVE if user.status == UserStatus.ACTIVE else UserStatus.ACTIVE

        async with self.db.begin_nested():
            stmt = (
                update(User)
                .where(User.id == user_id)
                .values(status=new_status)
            )
            result = await self.db.execute(stmt)
        # 注意：不在此处 commit，由调用方统一管理事务

        # 失效用户缓存，确保状态变更立即生效
        if result.rowcount > 0:
            await self._invalidate_user_cache(user_id, user.username)

        return result.rowcount > 0, new_status

    async def get_user_by_phone(self, phone: str, include_deleted: bool = False) -> User | None:
        """
        根据手机号获取用户（排除已删除用户）

        Args:
            phone: 手机号
            include_deleted: 是否包含已软删除的用户（用于唯一性检查）

        Returns:
            用户对象或 None
        """
        if not self.db:
            raise ValueError("数据库会话未设置")

        conditions = [User.phone == phone]
        if not include_deleted:
            conditions.append(User.deleted_at.is_(None))
        stmt = select(User).where(*conditions)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_user_by_email(self, email: str, use_cache: bool = True, include_deleted: bool = False) -> User | None:
        """
        根据邮箱获取用户（排除已删除用户）

        Args:
            email: 用户邮箱
            use_cache: 是否使用缓存
            include_deleted: 是否包含已软删除的用户（用于唯一性检查）

        Returns:
            用户对象或 None
        """
        if not self.db:
            raise ValueError("数据库会话未设置")

        conditions = [User.email == email]
        if not include_deleted:
            conditions.append(User.deleted_at.is_(None))
        stmt = select(User).where(*conditions)
        result = await self.db.execute(stmt)
        user = result.scalar_one_or_none()

        # 缓存结果（仅活跃用户）
        if user and use_cache and not include_deleted:
            await self._cache_user(user)

        return user

    async def soft_delete(self, user_id: int) -> bool:
        """
        软删除用户

        Args:
            user_id: 用户ID

        Returns:
            bool: 软删除成功返回 True，用户不存在返回 False
        """
        if not self.db:
            raise ValueError("数据库会话未设置")

        # 获取用户
        user = await self.get_user_by_id(user_id, use_cache=False)
        if not user:
            return False

        # 调用模型的软删除方法
        user.soft_delete()

        # 追加后缀防止 username/email 冲突，允许新用户注册同名账号
        timestamp = int(time.time())
        user.username = f"{user.username}_deleted_{timestamp}"
        user.email = f"{user.email}_deleted_{timestamp}"

        async with self.db.begin_nested():
            self.db.add(user)
        # 注意：不在此处 commit，由调用方统一管理事务

        # 失效缓存
        await self._invalidate_user_cache(user_id, user.username)

        return True

    async def update_login_info(self, user_id: int, ip_address: str) -> bool:
        """
        更新用户登录信息（最后登录时间、IP、登录次数）

        Args:
            user_id: 用户ID
            ip_address: 登录IP地址

        Returns:
            bool: 更新成功返回 True，用户不存在返回 False
        """
        if not self.db:
            raise ValueError("数据库会话未设置")

        # 获取用户
        user = await self.get_user_by_id(user_id, use_cache=False)
        if not user:
            return False

        # 更新登录信息
        user.update_login_info(ip_address)

        async with self.db.begin_nested():
            self.db.add(user)
        # 注意：不在此处 commit，由调用方统一管理事务

        # 失效缓存
        await self._invalidate_user_cache(user_id, user.username)

        return True
