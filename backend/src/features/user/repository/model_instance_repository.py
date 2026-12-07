"""用户模型实例仓储：厂商接入点（凭据容器）的数据访问。"""
from novamind.core.middleware.structured_logging import get_logger
from novamind.features.user.models.user_model_instance import UserModelInstance
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)


class ModelInstanceRepository:
    """用户模型实例仓储"""

    def __init__(self, db: AsyncSession):
        """绑定请求级数据库会话。"""
        self.db = db

    # ========== 基础查询 ==========

    async def get_by_id(self, instance_id: int) -> UserModelInstance | None:
        """按实例 ID 获取。

        Args:
            instance_id: 实例 ID（不限定用户，归属由 service 层校验）。

        Returns:
            实例记录，不存在返回 None。
        """
        stmt = select(UserModelInstance).where(UserModelInstance.id == instance_id)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def list_by_user(self, user_id: int) -> list[UserModelInstance]:
        """获取用户全部实例（按创建时间升序，稳定展示顺序）。

        Args:
            user_id: 用户 ID。

        Returns:
            实例列表。
        """
        stmt = (
            select(UserModelInstance)
            .where(UserModelInstance.user_id == user_id)
            .order_by(UserModelInstance.created_at.asc())
        )
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def count_by_user(self, user_id: int) -> int:
        """统计用户实例总数。

        Args:
            user_id: 用户 ID。

        Returns:
            实例数量。
        """
        stmt = select(func.count(UserModelInstance.id)).where(UserModelInstance.user_id == user_id)
        result = await self.db.execute(stmt)
        return result.scalar() or 0

    async def exists_name(
        self,
        user_id: int,
        provider: str,
        name: str,
        exclude_id: int | None = None,
    ) -> bool:
        """检查同用户同厂商下实例名是否已存在（唯一约束预检）。

        Args:
            user_id: 用户 ID。
            provider: 厂商目录键。
            name: 实例名。
            exclude_id: 排除的实例 ID（更新场景排除自身）。

        Returns:
            已存在返回 True。
        """
        stmt = (
            select(func.count(UserModelInstance.id))
            .where(
                UserModelInstance.user_id == user_id,
                UserModelInstance.provider == provider,
                UserModelInstance.name == name,
            )
        )
        if exclude_id is not None:
            stmt = stmt.where(UserModelInstance.id != exclude_id)
        result = await self.db.execute(stmt)
        return (result.scalar() or 0) > 0

    # ========== 创建/更新/删除 ==========

    async def create(
        self,
        user_id: int,
        *,
        provider: str,
        protocol: str,
        name: str,
        base_url: str | None,
        api_key: str | None,
        extra_config: dict | None,
    ) -> UserModelInstance:
        """创建模型实例（api_key 须已由 service 层加密）。

        Args:
            user_id: 归属用户 ID。
            provider: 厂商目录键。
            protocol: 通信协议（从目录固化）。
            name: 实例名。
            base_url: API Base URL。
            api_key: 已加密的 API Key。
            extra_config: 实例级扩展配置。

        Returns:
            创建的实例对象。
        """
        instance = UserModelInstance(
            user_id=user_id,
            provider=provider,
            protocol=protocol,
            name=name,
            base_url=base_url,
            api_key=api_key,
            extra_config=extra_config,
        )
        async with self.db.begin_nested():
            self.db.add(instance)
            await self.db.flush()
        await self.db.refresh(instance)
        return instance

    async def update(
        self,
        instance: UserModelInstance,
        data: dict,
    ) -> UserModelInstance:
        """按字段字典更新实例（调用方负责排除未设置键与加密）。

        Args:
            instance: 实例对象。
            data: 待更新字段字典（仅包含有变更的键）。

        Returns:
            更新后的实例对象。
        """
        for field, value in data.items():
            setattr(instance, field, value)
        async with self.db.begin_nested():
            await self.db.flush()
        await self.db.refresh(instance)
        return instance

    async def delete(self, instance_id: int) -> bool:
        """删除实例（有绑定模型时由 service 层预检阻断，DB 层 FK RESTRICT 兜底）。

        Args:
            instance_id: 实例 ID。

        Returns:
            删除成功返回 True，不存在返回 False。
        """
        stmt = delete(UserModelInstance).where(UserModelInstance.id == instance_id)
        async with self.db.begin_nested():
            result = await self.db.execute(stmt)
            await self.db.flush()
        return result.rowcount > 0
