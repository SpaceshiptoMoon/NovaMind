"""模型实例服务：厂商接入点（凭据容器）的 CRUD 与实例下模型注册。

实例是 Provider→实例→模型 三层的中间层：一份 API Key/Base URL 供多个
模型行共享。凭据验证与维度探测复用 ModelConfigService 的既有链路
（实例本身无模型可验，验证发生在模型注册/测试时）。
"""
from novamind.core.middleware.structured_logging import get_logger
from novamind.features.user.exceptions import (
    ModelInstanceAlreadyExistsError,
    ModelInstanceDeleteConflictError,
    ModelInstanceNotFoundError,
    ModelInstanceValidationError,
    ModelProviderTypeMismatchError,
    ModelProviderUnknownError,
)
from novamind.features.user.model_provider_catalog import (
    ModelProviderSpec,
    get_provider_spec,
    list_provider_specs,
)
from novamind.features.user.repository.model_config_repository import (
    ModelConfigRepository,
    model_type_int_to_str,
)
from novamind.features.user.repository.model_instance_repository import ModelInstanceRepository
from novamind.features.user.schemas.model_config_schema import (
    AddInstanceModelRequest,
    ModelConfigCreate,
    ModelConfigResponse,
    ModelInstanceCreate,
    ModelInstanceListResponse,
    ModelInstanceResponse,
    ModelInstanceUpdate,
    ModelProviderInfo,
    ModelProviderListResponse,
)
from novamind.features.user.services.model_config_service import ModelConfigService
from novamind.features.user.models.user_model_instance import UserModelInstance
from novamind.shared.utils.crypto import decrypt_api_key_async, encrypt_api_key_async
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)


class ModelInstanceService:
    """模型实例服务：实例 CRUD + 厂商目录下发 + 实例下模型注册"""

    def __init__(self, db: AsyncSession):
        """绑定数据库会话，组合配置服务复用验证链。

        Args:
            db: 请求级数据库会话。
        """
        self.db = db
        self.instance_repo = ModelInstanceRepository(db)
        self.config_repo = ModelConfigRepository(db)
        # 复用连接验证/维度探测/客户端缓存清理（同会话，事务一致）
        self.config_service = ModelConfigService(db)

    # ========== 厂商目录 ==========

    async def list_providers(self, user_id: int) -> ModelProviderListResponse:
        """下发厂商目录（附当前用户实例统计，驱动侧栏绿点与表单）。

        Args:
            user_id: 当前用户 ID。

        Returns:
            厂商清单（目录声明顺序，已配置厂商信息内嵌）。
        """
        instances = await self.instance_repo.list_by_user(user_id)
        counts: dict[str, int] = {}
        for inst in instances:
            counts[inst.provider] = counts.get(inst.provider, 0) + 1

        items = []
        for spec in list_provider_specs():
            count = counts.get(spec.provider, 0)
            items.append(ModelProviderInfo(
                provider=spec.provider,
                label=spec.label,
                protocol=spec.protocol,
                model_types=list(spec.model_types),
                base_url=spec.base_url,
                base_url_required=spec.base_url_required,
                api_key_required=spec.api_key_required,
                doc_link=spec.doc_link,
                model_placeholder=spec.model_placeholder,
                type_protocols=dict(spec.type_protocols),
                has_instance=count > 0,
                instance_count=count,
            ))
        return ModelProviderListResponse(items=items)

    # ========== 实例 CRUD ==========

    async def _get_owned_instance(self, user_id: int, instance_id: int) -> UserModelInstance:
        """读取实例并校验归属。

        Args:
            user_id: 当前用户 ID。
            instance_id: 实例 ID。

        Returns:
            实例对象。

        Raises:
            ModelInstanceNotFoundError: 不存在或不属于当前用户。
        """
        instance = await self.instance_repo.get_by_id(instance_id)
        if not instance or instance.user_id != user_id:
            raise ModelInstanceNotFoundError(instance_id)
        return instance

    def _build_instance_response(
        self,
        instance: UserModelInstance,
        models: list[ModelConfigResponse],
    ) -> ModelInstanceResponse:
        """构建实例响应（密钥脱敏，附厂商展示名）。"""
        spec = get_provider_spec(instance.provider)
        label = spec.label if spec else instance.provider
        return ModelInstanceResponse(
            id=instance.id,
            user_id=instance.user_id,
            provider=instance.provider,
            label=label,
            name=instance.name,
            protocol=instance.protocol,
            base_url=instance.base_url,
            api_key="****" if instance.api_key else "",
            api_key_configured=bool(instance.api_key),
            extra_config=instance.extra_config,
            models=models,
            created_at=instance.created_at,
            updated_at=instance.updated_at,
        )

    async def create_instance(
        self,
        data: ModelInstanceCreate,
        user_id: int,
    ) -> ModelInstanceResponse:
        """创建模型实例（API Key 加密落库；实例本身不做连接验证）。

        Args:
            data: 创建数据（provider 须在目录内；同用户同厂商下实例名唯一）。
            user_id: 归属用户 ID。

        Returns:
            脱敏后的实例响应。

        Raises:
            ModelProviderUnknownError: 厂商不在目录内。
            ModelInstanceValidationError: 目录要求必填的 Base URL 缺失。
            ModelInstanceAlreadyExistsError: 实例名已存在。
        """
        spec = self._require_provider(data.provider)

        if spec.base_url_required and not (data.base_url or "").strip():
            raise ModelInstanceValidationError(
                message=f"厂商 '{spec.label}' 为自建/本地接入，Base URL 必填",
                field="base_url",
            )

        if await self.instance_repo.exists_name(user_id, spec.provider, data.name):
            raise ModelInstanceAlreadyExistsError(data.name)

        encrypted_key = (
            await encrypt_api_key_async(data.api_key) if data.api_key else None
        )
        instance = await self.instance_repo.create(
            user_id,
            provider=spec.provider,
            protocol=spec.protocol,
            name=data.name,
            base_url=data.base_url,
            api_key=encrypted_key,
            extra_config=data.extra_config,
        )

        logger.info(
            "模型实例已创建",
            user_id=user_id,
            instance_id=instance.id,
            provider=instance.provider,
            name=instance.name,
        )
        return self._build_instance_response(instance, models=[])

    async def list_instances(self, user_id: int) -> ModelInstanceListResponse:
        """获取用户全部实例（eager 携带其下模型行，密钥脱敏）。

        Args:
            user_id: 当前用户 ID。

        Returns:
            实例列表响应。
        """
        instances = await self.instance_repo.list_by_user(user_id)
        instance_map = await self.config_service._get_user_instances_map(user_id)

        items = []
        for instance in instances:
            rows = await self.config_repo.list_by_instance(instance.id)
            models = [
                await self.config_service._build_response(row, instance_map=instance_map)
                for row in rows
            ]
            items.append(self._build_instance_response(instance, models))

        return ModelInstanceListResponse(total=len(items), items=items)

    async def update_instance(
        self,
        user_id: int,
        instance_id: int,
        data: ModelInstanceUpdate,
    ) -> ModelInstanceResponse:
        """更新实例（api_key 留空 = 沿用原值；变更后清其下全部模型客户端缓存）。

        Args:
            user_id: 当前用户 ID（归属校验）。
            instance_id: 实例 ID。
            data: 更新数据（None 字段不改）。

        Returns:
            脱敏后的实例响应。

        Raises:
            ModelInstanceNotFoundError: 不存在或不属于当前用户。
            ModelInstanceAlreadyExistsError: 改名的目标实例名已存在。
        """
        instance = await self._get_owned_instance(user_id, instance_id)

        if data.name is not None and data.name != instance.name:
            if await self.instance_repo.exists_name(
                user_id, instance.provider, data.name, exclude_id=instance_id
            ):
                raise ModelInstanceAlreadyExistsError(data.name)

        update_fields: dict = {}
        if data.name is not None:
            update_fields["name"] = data.name
        if data.base_url is not None:
            update_fields["base_url"] = data.base_url
        if data.extra_config is not None:
            update_fields["extra_config"] = data.extra_config

        # api_key 空串与 None 同义：留空 = 沿用原值（防止编辑态回传空串洗掉密文）
        if data.api_key:
            update_fields["api_key"] = await encrypt_api_key_async(data.api_key)

        if update_fields:
            await self.instance_repo.update(instance, update_fields)

        # 凭据/端点变更影响实例下全部模型的已缓存客户端，逐个失效
        await self._clear_cache_for_instance_models(user_id, instance_id)

        logger.info(
            "模型实例已更新",
            user_id=user_id,
            instance_id=instance_id,
            updated_fields=list(update_fields),
        )
        rows = await self.config_repo.list_by_instance(instance_id)
        instance_map = {instance_id: instance}
        models = [
            await self.config_service._build_response(row, instance_map=instance_map)
            for row in rows
        ]
        return self._build_instance_response(instance, models)

    async def delete_instance(self, user_id: int, instance_id: int) -> None:
        """删除实例；其下仍有模型行时抛冲突（携模型清单，失败方向安全）。

        Args:
            user_id: 当前用户 ID（归属校验）。
            instance_id: 实例 ID。

        Raises:
            ModelInstanceNotFoundError: 不存在或不属于当前用户。
            ModelInstanceDeleteConflictError: 实例下仍有模型配置。
        """
        instance = await self._get_owned_instance(user_id, instance_id)

        bound_rows = await self.config_repo.list_by_instance(instance_id)
        if bound_rows:
            models = [
                {
                    "type": model_type_int_to_str(row.model_type, "unknown"),
                    "id": row.id,
                    "name": row.model,
                    "reason": "模型仍挂在此实例下",
                }
                for row in bound_rows
            ]
            raise ModelInstanceDeleteConflictError(models=models)

        await self.instance_repo.delete(instance_id)
        logger.info(
            "模型实例已删除",
            user_id=user_id,
            instance_id=instance_id,
            provider=instance.provider,
        )

    # ========== 实例下模型注册 ==========

    async def add_model(
        self,
        user_id: int,
        instance_id: int,
        data: AddInstanceModelRequest,
    ) -> ModelConfigResponse:
        """在实例下注册模型（凭据取自实例，复用验证链与维度探测）。

        Args:
            user_id: 当前用户 ID（归属校验）。
            instance_id: 实例 ID。
            data: 模型注册数据（model_type 须在厂商目录支持范围内）。

        Returns:
            脱敏后的模型配置响应。

        Raises:
            ModelInstanceNotFoundError: 实例不存在或不属于当前用户。
            ModelProviderTypeMismatchError: 模型类型不在厂商支持范围内。
            ModelConfigAlreadyExistsError: 同用户同类型下模型名已存在。
            ModelConfigTestFailedError: 连接验证失败或维度探测失败。
        """
        instance = await self._get_owned_instance(user_id, instance_id)
        spec = self._require_provider(instance.provider)

        if data.model_type not in spec.model_types:
            raise ModelProviderTypeMismatchError(provider=spec.provider, model_type=data.model_type)

        # 协议按类型解析（type_protocols 覆盖，如 OpenAI 系 vlm → qwen_video），
        # 行级快照落库；凭据用实例明文仅做验证，不落模型行
        protocol = spec.resolve_protocol(data.model_type)
        api_key = (
            await decrypt_api_key_async(instance.api_key) if instance.api_key else None
        )
        merged_extra = dict(instance.extra_config or {})
        merged_extra.update(data.extra_config or {})

        create_data = ModelConfigCreate(
            model_type=data.model_type,
            protocol=protocol,
            model=data.model,
            base_url=instance.base_url,
            api_key=api_key,
            extra_config=merged_extra or None,
        )
        response = await self.config_service.create_config(
            create_data, user_id, instance_id=instance.id
        )

        logger.info(
            "实例下模型已注册",
            user_id=user_id,
            instance_id=instance_id,
            model_type=data.model_type,
            model=data.model,
            protocol=protocol,
        )
        return response

    # ========== 内部辅助 ==========

    @staticmethod
    def _require_provider(provider: str) -> ModelProviderSpec:
        """取厂商规格，不在目录内抛错。

        Args:
            provider: 厂商目录键。

        Returns:
            厂商规格。

        Raises:
            ModelProviderUnknownError: 不在目录内。
        """
        spec = get_provider_spec(provider)
        if spec is None:
            raise ModelProviderUnknownError(provider)
        return spec

    async def _clear_cache_for_instance_models(self, user_id: int, instance_id: int) -> None:
        """清空实例下全部模型行的客户端缓存（凭据/端点变更后必须失效）。"""
        rows = await self.config_repo.list_by_instance(instance_id)
        for row in rows:
            await self.config_service._clear_client_cache(
                user_id,
                model_type_int_to_str(row.model_type, ""),
                row.model,
            )
