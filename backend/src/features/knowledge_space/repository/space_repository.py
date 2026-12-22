"""知识空间仓储：空间的 CRUD 与 Redis 缓存。"""

from typing import Any

from novamind.core.middleware.structured_logging import get_logger
from novamind.features.knowledge_space.models.knowledge_space import (
    KnowledgeSpace,
    SpaceStatus,
    SpaceVisibility,
)
from novamind.features.knowledge_space.models.space_member import MemberStatus, SpaceMember
from novamind.shared.storage.client_factory import get_redis_client
from novamind.shared.utils.time_utils import now_china
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

# 缓存 TTL 常量
SPACE_CACHE_TTL = 7200  # 2 小时
SPACE_STATS_CACHE_TTL = 600  # 10 分钟


class SpaceRepository:
    """
    知识空间仓储

    处理知识空间的 CRUD 操作，支持缓存
    """

    @staticmethod
    def _escape_ilike(keyword: str) -> str:
        """转义 ilike 查询中的通配符（% 和 _）"""
        return keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def __init__(self, session: AsyncSession):
        self.session = session
        self._cache = None
        self.logger = get_logger(__name__)

    async def _get_cache(self):
        """获取 Redis 缓存客户端"""
        if self._cache is None:
            self._cache = await get_redis_client()
        return self._cache

    def _get_space_cache_key(self, space_id: int) -> str:
        """生成空间缓存键"""
        return f"space:{space_id}"

    def _get_space_stats_cache_key(self, space_id: int) -> str:
        """生成空间统计缓存键"""
        return f"space:stats:{space_id}"

    async def _cache_space(self, space: KnowledgeSpace) -> None:
        """缓存空间信息"""
        try:
            cache = await self._get_cache()
            cache_key = self._get_space_cache_key(space.id)
            await cache.set(cache_key, space.to_dict(), expire=SPACE_CACHE_TTL)
        except Exception as e:
            self.logger.warning("缓存空间信息失败", space_id=space.id, error=str(e))

    async def _invalidate_space_cache(self, space_id: int) -> None:
        """失效空间相关缓存"""
        try:
            cache = await self._get_cache()
            # 删除空间基本信息缓存
            await cache.delete(self._get_space_cache_key(space_id))
            # 删除空间统计缓存
            await cache.delete(self._get_space_stats_cache_key(space_id))
            self.logger.debug("空间缓存已失效", space_id=space_id)
        except Exception as e:
            self.logger.warning("失效空间缓存失败", space_id=space_id, error=str(e))

    async def create(self, data: dict[str, Any]) -> KnowledgeSpace:
        """
        创建知识空间

        Args:
            data: 空间数据字典

        Returns:
            创建的知识空间实例
        """
        space = KnowledgeSpace(**data)
        self.session.add(space)
        await self.session.flush()
        await self.session.refresh(space)
        return space

    async def get_by_id(
        self,
        space_id: int,
        use_cache: bool = True,
    ) -> KnowledgeSpace | None:
        """
        根据 ID 获取知识空间（带缓存）

        Args:
            space_id: 空间 ID
            use_cache: 是否使用缓存

        Returns:
            知识空间实例或 None
        """
        # 尝试从缓存获取
        if use_cache:
            try:
                cache = await self._get_cache()
                cache_key = self._get_space_cache_key(space_id)
                cached_data = await cache.get(cache_key)

                if cached_data is not None:
                    self.logger.debug("空间缓存命中", space_id=space_id)
                    # 先尝试从 session identity map 获取
                    space = await self.session.get(KnowledgeSpace, space_id)
                    if space is not None:
                        return space
                    # 缓存命中但 session 中无数据，merge 到 session 以支持后续修改持久化
                    space = KnowledgeSpace(**cached_data)
                    space = await self.session.merge(space)
                    return space
            except Exception as e:
                self.logger.warning("读取空间缓存失败", space_id=space_id, error=str(e))

        # 从数据库获取（排除已软删除的空间）
        query = select(KnowledgeSpace).where(
            KnowledgeSpace.id == space_id,
            KnowledgeSpace.deleted_at.is_(None),
        )

        result = await self.session.execute(query)
        space = result.scalar_one_or_none()

        # 缓存结果
        if space and use_cache:
            await self._cache_space(space)

        return space

    async def get_by_name_and_owner(
        self,
        name: str,
        owner_id: int,
    ) -> KnowledgeSpace | None:
        """
        根据名称和所有者获取知识空间

        Args:
            name: 空间名称
            owner_id: 所有者 ID

        Returns:
            知识空间实例或 None
        """
        result = await self.session.execute(
            select(KnowledgeSpace).where(
                KnowledgeSpace.name == name,
                KnowledgeSpace.owner_id == owner_id,
                KnowledgeSpace.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

    async def get_by_name(
        self,
        name: str,
    ) -> KnowledgeSpace | None:
        """
        根据名称获取知识空间

        Args:
            name: 空间名称

        Returns:
            知识空间实例或 None
        """
        result = await self.session.execute(
            select(KnowledgeSpace).where(
                KnowledgeSpace.name == name,
                KnowledgeSpace.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

    async def get_by_owner(
        self,
        owner_id: int,
        include_deleted: bool = False,
        skip: int = 0,
        limit: int = 100,
    ) -> list[KnowledgeSpace]:
        """
        获取用户创建的空间列表

        Args:
            owner_id: 所有者 ID
            include_deleted: 是否包含已删除的
            skip: 跳过数量
            limit: 返回数量

        Returns:
            知识空间列表
        """
        query = select(KnowledgeSpace).where(
            KnowledgeSpace.owner_id == owner_id
        )

        if not include_deleted:
            query = query.where(KnowledgeSpace.status != SpaceStatus.DELETED)
            query = query.where(KnowledgeSpace.deleted_at.is_(None))

        query = query.order_by(KnowledgeSpace.created_at.desc())
        query = query.offset(skip).limit(limit)

        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def get_user_spaces(
        self,
        user_id: int,
        skip: int = 0,
        limit: int = 100,
    ) -> list[KnowledgeSpace]:
        """
        获取用户的空间列表（通过成员关系）

        Args:
            user_id: 用户 ID
            skip: 跳过数量
            limit: 返回数量

        Returns:
            知识空间列表
        """
        query = (
            select(KnowledgeSpace)
            .join(
                SpaceMember,
                SpaceMember.space_id == KnowledgeSpace.id,
            )
            .where(
                SpaceMember.user_id == user_id,
                SpaceMember.status == MemberStatus.ACTIVE,
                KnowledgeSpace.status != SpaceStatus.DELETED,
                KnowledgeSpace.deleted_at.is_(None),
            )
            .order_by(SpaceMember.joined_at.desc())
            .offset(skip)
            .limit(limit)
        )

        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def get_accessible_spaces(self, user_id: int) -> list[KnowledgeSpace]:
        """获取用户可检索的空间集合（成员 ∨ TEAM ∨ PUBLIC，与统一读谓词同源）。

        与空间内检索闸门（validate_space_access → resolve_space_access）的
        可读性语义严格对齐：ACTIVE 成员空间 ∪ TEAM/PUBLIC 活跃空间。非成员
        空间的文档级清单由 get_hidden_doc_ids_map 按访客口径（成员并集）补全。

        Args:
            user_id: 用户 ID。

        Returns:
            可访问的知识空间列表（创建时间倒序）。
        """
        member_space_ids = (
            select(SpaceMember.space_id)
            .where(
                SpaceMember.user_id == user_id,
                SpaceMember.status == MemberStatus.ACTIVE,
            )
            .scalar_subquery()
        )
        query = (
            select(KnowledgeSpace)
            .where(
                KnowledgeSpace.status == SpaceStatus.ACTIVE,
                KnowledgeSpace.deleted_at.is_(None),
                or_(
                    KnowledgeSpace.id.in_(member_space_ids),
                    KnowledgeSpace.visibility.in_(
                        (SpaceVisibility.TEAM, SpaceVisibility.PUBLIC)
                    ),
                ),
            )
            .order_by(KnowledgeSpace.created_at.desc())
        )

        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def count_user_spaces(self, user_id: int) -> int:
        """
        统计用户所属的空间数量

        Args:
            user_id: 用户 ID

        Returns:
            空间数量
        """
        query = (
            select(func.count(KnowledgeSpace.id))
            .join(
                SpaceMember,
                SpaceMember.space_id == KnowledgeSpace.id,
            )
            .where(
                SpaceMember.user_id == user_id,
                SpaceMember.status == MemberStatus.ACTIVE,
                KnowledgeSpace.status != SpaceStatus.DELETED,
                KnowledgeSpace.deleted_at.is_(None),
            )
        )

        result = await self.session.execute(query)
        return result.scalar() or 0

    async def get_public_spaces(
        self,
        skip: int = 0,
        limit: int = 100,
    ) -> list[KnowledgeSpace]:
        """
        获取公开空间列表

        Args:
            skip: 跳过数量
            limit: 返回数量

        Returns:
            公开知识空间列表
        """
        query = select(KnowledgeSpace).where(
            KnowledgeSpace.visibility == SpaceVisibility.PUBLIC,
            KnowledgeSpace.status == SpaceStatus.ACTIVE,
            KnowledgeSpace.deleted_at.is_(None),
        ).order_by(KnowledgeSpace.created_at.desc())

        query = query.offset(skip).limit(limit)

        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def count_public_spaces(self) -> int:
        """
        统计公开空间数量

        Returns:
            公开空间数量
        """
        query = select(func.count(KnowledgeSpace.id)).where(
            KnowledgeSpace.visibility == SpaceVisibility.PUBLIC,
            KnowledgeSpace.status == SpaceStatus.ACTIVE,
            KnowledgeSpace.deleted_at.is_(None),
        )

        result = await self.session.execute(query)
        return result.scalar() or 0

    async def search(
        self,
        keyword: str,
        user_id: int | None = None,
        skip: int = 0,
        limit: int = 100,
    ) -> list[KnowledgeSpace]:
        """
        搜索知识空间

        Args:
            keyword: 搜索关键词
            user_id: 用户 ID（限制为用户可访问的空间：成员 ∨ TEAM ∨ PUBLIC，
                与 get_accessible_spaces 同源）
            skip: 跳过数量
            limit: 返回数量

        Returns:
            匹配的知识空间列表
        """
        # 转义通配符，防止用户输入的 % 和 _ 被当作通配符
        escaped_keyword = self._escape_ilike(keyword)
        query = select(KnowledgeSpace).where(
            KnowledgeSpace.status == SpaceStatus.ACTIVE,
            KnowledgeSpace.deleted_at.is_(None),
            KnowledgeSpace.name.ilike(f"%{escaped_keyword}%", escape="\\"),
        )

        # 如果指定了用户，只返回用户可访问的空间（可读性谓词同源，不再仅限成员）
        if user_id:
            query = query.where(KnowledgeSpace.id.in_(
                self._accessible_space_ids(user_id)
            ))

        query = query.order_by(KnowledgeSpace.created_at.desc())
        query = query.offset(skip).limit(limit)

        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def count_search(
        self,
        keyword: str,
        user_id: int | None = None,
    ) -> int:
        """
        统计搜索结果数量

        Args:
            keyword: 搜索关键词
            user_id: 用户 ID（限制为用户可访问的空间：成员 ∨ TEAM ∨ PUBLIC）

        Returns:
            匹配的空间数量
        """
        escaped_keyword = self._escape_ilike(keyword)
        query = select(func.count(KnowledgeSpace.id)).where(
            KnowledgeSpace.status == SpaceStatus.ACTIVE,
            KnowledgeSpace.deleted_at.is_(None),
            KnowledgeSpace.name.ilike(f"%{escaped_keyword}%", escape="\\"),
        )

        if user_id:
            query = query.where(KnowledgeSpace.id.in_(
                self._accessible_space_ids(user_id)
            ))

        result = await self.session.execute(query)
        return result.scalar() or 0

    @staticmethod
    def _accessible_space_ids(user_id: int):
        """可访问空间 ID 子查询（ACTIVE 成员 ∨ TEAM ∨ PUBLIC），读谓词同源。

        Args:
            user_id: 用户 ID。

        Returns:
            可用于 ``KnowledgeSpace.id.in_(...)`` 的 scalar 子查询。
        """
        member_space_ids = (
            select(SpaceMember.space_id)
            .where(
                SpaceMember.user_id == user_id,
                SpaceMember.status == MemberStatus.ACTIVE,
            )
            .scalar_subquery()
        )
        return (
            select(KnowledgeSpace.id).where(
                KnowledgeSpace.status == SpaceStatus.ACTIVE,
                KnowledgeSpace.deleted_at.is_(None),
                or_(
                    KnowledgeSpace.id.in_(member_space_ids),
                    KnowledgeSpace.visibility.in_(
                        (SpaceVisibility.TEAM, SpaceVisibility.PUBLIC)
                    ),
                ),
            )
        ).scalar_subquery()

    async def update(
        self,
        space_id: int,
        data: dict[str, Any],
    ) -> KnowledgeSpace | None:
        """
        更新知识空间（同时失效缓存）

        Args:
            space_id: 空间 ID
            data: 更新数据

        Returns:
            更新后的知识空间实例或 None
        """
        space = await self.get_by_id(space_id, use_cache=False)
        if not space:
            return None

        _protected_fields = {"id", "created_at", "deleted_at"}
        for key, value in data.items():
            if key not in _protected_fields and hasattr(space, key):
                setattr(space, key, value)

        await self.session.flush()
        await self.session.refresh(space)

        # 失效缓存
        await self._invalidate_space_cache(space_id)

        return space

    async def soft_delete(self, space_id: int) -> bool:
        """
        软删除知识空间（同时失效缓存）

        Args:
            space_id: 空间 ID

        Returns:
            是否成功
        """
        result = await self.session.execute(
            update(KnowledgeSpace)
            .where(KnowledgeSpace.id == space_id)
            .values(
                status=SpaceStatus.DELETED,
                deleted_at=now_china(),
            )
        )

        # 失效缓存
        if result.rowcount > 0:
            await self._invalidate_space_cache(space_id)

        return result.rowcount > 0

    async def hard_delete(self, space_id: int) -> bool:
        """
        硬删除知识空间

        Args:
            space_id: 空间 ID

        Returns:
            是否成功
        """
        result = await self.session.execute(
            delete(KnowledgeSpace).where(KnowledgeSpace.id == space_id)
        )
        return result.rowcount > 0

    async def update_stats(
        self,
        space_id: int,
        storage_delta_mb: int = 0,
    ) -> bool:
        """
        更新空间统计信息（原子操作，避免并发问题）

        Args:
            space_id: 空间 ID
            storage_delta_mb: 存储空间变化（MB）

        Returns:
            是否成功
        """
        result = await self.session.execute(
            update(KnowledgeSpace)
            .where(KnowledgeSpace.id == space_id)
            .values(
                storage_used_mb=func.greatest(0, KnowledgeSpace.storage_used_mb + storage_delta_mb),
            )
        )

        if result.rowcount > 0:
            await self._invalidate_space_cache(space_id)
            return True

        return False

    async def get_user_spaces_joined(
        self,
        user_id: int,
        skip: int = 0,
        limit: int = 100,
    ) -> list[KnowledgeSpace]:
        """
        获取用户所属的空间列表（使用 JOIN 避免 N+1 查询）

        Args:
            user_id: 用户 ID
            skip: 跳过数量
            limit: 返回数量

        Returns:
            知识空间列表
        """
        query = (
            select(KnowledgeSpace)
            .join(
                SpaceMember,
                SpaceMember.space_id == KnowledgeSpace.id,
            )
            .where(
                SpaceMember.user_id == user_id,
                SpaceMember.status == MemberStatus.ACTIVE,
                KnowledgeSpace.status != SpaceStatus.DELETED,
                KnowledgeSpace.deleted_at.is_(None),
            )
        )

        query = query.order_by(SpaceMember.joined_at.desc())
        query = query.offset(skip).limit(limit)

        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def count_by_creator(
        self,
        creator_id: int,
    ) -> int:
        """
        统计用户创建的空间数量

        Args:
            creator_id: 创建者 ID

        Returns:
            空间数量
        """
        query = select(func.count(KnowledgeSpace.id)).where(
            KnowledgeSpace.owner_id == creator_id,
            KnowledgeSpace.status != SpaceStatus.DELETED,
            KnowledgeSpace.deleted_at.is_(None),
        )

        result = await self.session.execute(query)
        return result.scalar() or 0

    async def invalidate_space_cache(self, space_id: int) -> None:
        """
        失效空间自身相关缓存（空间详情等空间级键）。

        注意：各知识库的检索缓存（``search:{kb_id}:*``）不在此处——检索缓存
        键格式属于检索域，由上层服务经
        ``services.search_cache.invalidate_kb_search_cache`` 逐 KB 失效。

        Args:
            space_id: 空间 ID
        """
        await self._invalidate_space_cache(space_id)

    async def find_spaces_using_embedding(self, model_name: str) -> list[dict]:
        """查未删除且空间配置 ``embedding.model == model_name`` 的空间（批次 4.5 下沉）。

        供 user feature 删除 embedding 模型前的依赖检查（R2 防环：user 经
        repository/models 直查，不 import ks services）。
        返回 [{space_id, space_name}]。
        """
        stmt = select(
            KnowledgeSpace.id, KnowledgeSpace.name, KnowledgeSpace.config
        ).where(KnowledgeSpace.deleted_at.is_(None))
        result = await self.session.execute(stmt)
        usages: list[dict] = []
        for space_id, space_name, space_config in result.all():
            space_config = space_config or {}
            embedding_model = (space_config.get("embedding") or {}).get("model")
            if embedding_model == model_name:
                usages.append({"space_id": space_id, "space_name": space_name})
        return usages
