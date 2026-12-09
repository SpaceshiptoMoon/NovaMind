"""
用户模型配置仓储

处理用户模型配置的数据访问操作
每条配置绑定具体用户
"""

from novamind.core.middleware.structured_logging import get_logger
from novamind.features.user.models.user_model_config import ModelType, UserModelConfig
from novamind.features.user.schemas.model_config_schema import (
    ModelConfigCreate,
    ModelConfigUpdate,
)
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)


# 模型类型字符串到枚举的映射（vlm 按模态拆分：vlm_image 图片流 / vlm_video 视频流）
MODEL_TYPE_MAP = {
    "llm": ModelType.LLM,
    "embedding": ModelType.EMBEDDING,
    "rerank": ModelType.RERANK,
    "vlm_image": ModelType.VLM_IMAGE,
    "vlm_video": ModelType.VLM_VIDEO,
    "asr": ModelType.ASR,
}

# 模型类型枚举到字符串的映射
MODEL_TYPE_STR = {
    ModelType.LLM: "llm",
    ModelType.EMBEDDING: "embedding",
    ModelType.RERANK: "rerank",
    ModelType.VLM_IMAGE: "vlm_image",
    ModelType.VLM_VIDEO: "vlm_video",
    ModelType.ASR: "asr",
}


def model_type_int_to_str(value: int, default: str = "unknown") -> str:
    """ORM ``model_type`` 整数 → 字符串，对已废弃编号安全降级。

    DB 可能残留编号 5（原 MULTIMODAL_EMBEDDING，已从枚举移除但旧行未清），
    此时 ``ModelType(value)`` 会抛 ``ValueError``。这里捕获并返回 ``default``，
    避免单条脏数据让整个列表/详情接口 500。
    """
    try:
        return MODEL_TYPE_STR.get(ModelType(value), default)
    except ValueError:
        return default


def model_type_int_to_enum(value: int) -> ModelType | None:
    """ORM ``model_type`` 整数 → 枚举，已废弃编号返回 ``None``。

    供需要按枚举分支（如 EMBEDDING 重探维度、删除影响检查）的调用方使用；
    返回 ``None`` 时后续 ``== ModelType.X`` 比较自然不命中，不会崩。
    """
    try:
        return ModelType(value)
    except ValueError:
        return None


class ModelConfigRepository:
    """用户模型配置仓储"""

    def __init__(self, db: AsyncSession):
        """绑定请求级数据库会话。"""
        self.db = db

    # ========== 基础查询 ==========

    async def get_by_id(self, config_id: int) -> UserModelConfig | None:
        """根据配置 ID 获取。

        Args:
            config_id: 配置 ID（不限定用户，归属由 service 层校验）。

        Returns:
            模型配置记录，不存在返回 None。
        """
        stmt = select(UserModelConfig).where(UserModelConfig.id == config_id)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    # ========== 按模型名称查询 ==========

    async def get_by_user_and_model(
        self,
        user_id: int,
        model_type: str,
        model: str
    ) -> UserModelConfig | None:
        """
        获取用户的指定模型配置

        Args:
            user_id: 用户 ID
            model_type: 模型类型 (llm/embedding/rerank)
            model: 模型名称（如 gpt-4o）

        Returns:
            用户配置，不存在返回 None
        """
        type_enum = MODEL_TYPE_MAP.get(model_type.lower())
        if not type_enum:
            return None

        stmt = select(UserModelConfig).where(
            UserModelConfig.user_id == user_id,
            UserModelConfig.model_type == type_enum.value,
            UserModelConfig.model == model,
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def list_available_configs(
        self,
        user_id: int,
        model_type: str
    ) -> list[UserModelConfig]:
        """
        获取用户的可用配置

        Args:
            user_id: 用户 ID
            model_type: 模型类型

        Returns:
            配置列表
        """
        type_enum = MODEL_TYPE_MAP.get(model_type.lower())
        if not type_enum:
            return []

        stmt = select(UserModelConfig).where(
            UserModelConfig.user_id == user_id,
            UserModelConfig.model_type == type_enum.value,
        ).order_by(UserModelConfig.model)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def list_by_instance(self, instance_id: int) -> list[UserModelConfig]:
        """获取实例下的全部模型行（实例删除预检/级联清缓存用）。

        Args:
            instance_id: 实例 ID。

        Returns:
            该实例下的模型配置列表。
        """
        stmt = (
            select(UserModelConfig)
            .where(UserModelConfig.instance_id == instance_id)
            .order_by(UserModelConfig.created_at.asc())
        )
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def get_default_config(
        self,
        user_id: int,
        model_type: str,
    ) -> UserModelConfig | None:
        """获取用户在指定类型下的默认配置（显式标记优先，回落 created_at 最近一行）。

        Args:
            user_id: 用户 ID。
            model_type: 模型类型（llm/embedding 等）。

        Returns:
            默认配置，无任何配置返回 None。
        """
        type_enum = MODEL_TYPE_MAP.get(model_type.lower())
        if not type_enum:
            return None

        stmt = (
            select(UserModelConfig)
            .where(
                UserModelConfig.user_id == user_id,
                UserModelConfig.model_type == type_enum.value,
            )
            .order_by(UserModelConfig.is_default.desc(), UserModelConfig.created_at.desc())
            .limit(1)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def clear_defaults(self, user_id: int, model_type: str) -> int:
        """清除用户指定类型下的全部默认标记（设新默认前调用）。

        Args:
            user_id: 用户 ID。
            model_type: 模型类型。

        Returns:
            被清除标记的行数。
        """
        type_enum = MODEL_TYPE_MAP.get(model_type.lower())
        if not type_enum:
            return 0

        stmt = (
            select(UserModelConfig)
            .where(
                UserModelConfig.user_id == user_id,
                UserModelConfig.model_type == type_enum.value,
                UserModelConfig.is_default.is_(True),
            )
        )
        result = await self.db.execute(stmt)
        rows = list(result.scalars().all())
        if rows:
            for row in rows:
                row.is_default = False
            async with self.db.begin_nested():
                await self.db.flush()
        return len(rows)

    async def list_by_user(
        self,
        user_id: int,
        model_type: str | None = None
    ) -> list[UserModelConfig]:
        """
        获取用户的模型配置列表

        Args:
            user_id: 用户 ID
            model_type: 可选，筛选模型类型

        Returns:
            配置列表
        """
        stmt = select(UserModelConfig).where(UserModelConfig.user_id == user_id)

        if model_type:
            type_enum = MODEL_TYPE_MAP.get(model_type.lower())
            if type_enum:
                stmt = stmt.where(UserModelConfig.model_type == type_enum.value)

        stmt = stmt.order_by(UserModelConfig.created_at.desc())
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def count_by_user(self, user_id: int, model_type: str | None = None) -> int:
        """统计用户配置数量。

        Args:
            user_id: 用户 ID。
            model_type: 模型类型过滤（llm/embedding 等）；None 表示统计全部。

        Returns:
            配置数量。
        """
        stmt = select(func.count(UserModelConfig.id)).where(UserModelConfig.user_id == user_id)

        if model_type:
            type_enum = MODEL_TYPE_MAP.get(model_type.lower())
            if type_enum:
                stmt = stmt.where(UserModelConfig.model_type == type_enum.value)

        result = await self.db.execute(stmt)
        return result.scalar() or 0

    # ========== 创建/更新/删除 ==========

    async def create(
        self,
        user_id: int,
        data: ModelConfigCreate,
        instance_id: int | None = None,
    ) -> UserModelConfig:
        """
        创建模型配置

        Args:
            user_id: 用户 ID
            data: 配置数据
            instance_id: 所属实例 ID；非 None 时凭据归实例层（行内 base_url/api_key 置空，
                protocol 存实例协议快照，满足 NOT NULL 约束）

        Returns:
            创建的配置对象
        """
        type_enum = MODEL_TYPE_MAP.get(data.model_type.lower(), ModelType.LLM)

        bound = instance_id is not None
        config = UserModelConfig(
            user_id=user_id,
            model_type=type_enum.value,
            protocol=data.protocol,
            model=data.model,
            base_url=None if bound else data.base_url,
            api_key=None if bound else data.api_key,
            extra_config=data.extra_config,
            instance_id=instance_id,
            is_default=False,
        )

        self.db.add(config)
        await self.db.flush()
        await self.db.refresh(config)
        return config

    async def update(
        self,
        config: UserModelConfig,
        data: ModelConfigUpdate
    ) -> UserModelConfig:
        """
        更新模型配置

        Args:
            config: 配置对象
            data: 更新数据

        Returns:
            更新后的配置对象
        """
        update_data = data.model_dump(exclude_unset=True)

        for field, value in update_data.items():
            setattr(config, field, value)

        await self.db.flush()
        await self.db.refresh(config)
        return config

    async def delete(self, config_id: int) -> bool:
        """
        删除配置

        Returns:
            删除成功返回 True，配置不存在返回 False
        """
        stmt = delete(UserModelConfig).where(UserModelConfig.id == config_id)
        result = await self.db.execute(stmt)
        await self.db.flush()
        return result.rowcount > 0

    async def delete_by_user(self, user_id: int) -> int:
        """
        删除用户的所有配置

        Returns:
            删除的记录数
        """
        stmt = delete(UserModelConfig).where(UserModelConfig.user_id == user_id)
        result = await self.db.execute(stmt)
        await self.db.flush()
        return result.rowcount
