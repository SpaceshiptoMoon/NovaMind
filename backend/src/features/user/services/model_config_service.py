"""用户模型配置服务：模型凭证查询、配置 CRUD 与连接测试。"""
import asyncio
import random
import time
from pathlib import Path
from typing import Any

from novamind.core.middleware.structured_logging import get_logger
from novamind.features.user.exceptions import (
    ModelConfigAlreadyExistsError,
    ModelConfigInstanceBoundError,
    ModelConfigNotFoundError,
    ModelConfigTestFailedError,
)
from novamind.features.user.model_provider_catalog import MODEL_TYPES
from novamind.features.user.models.user_model_config import ModelType, UserModelConfig
from novamind.features.user.models.user_model_instance import UserModelInstance
from novamind.features.user.repository.model_config_repository import (
    ModelConfigRepository,
    model_type_int_to_enum,
    model_type_int_to_str,
)
from novamind.features.user.repository.model_instance_repository import ModelInstanceRepository
from novamind.features.user.schemas.model_config_schema import (
    ModelConfigCreate,
    ModelConfigListResponse,
    ModelConfigResponse,
    ModelConfigUpdate,
    ModelCredentials,
    ModelTestRequest,
    ModelTestResponse,
)
from novamind.shared.ai_models.embedding import BaseEmbedding, create_embedding_client
from novamind.shared.ai_models.llm import BaseLLM, create_llm_client
from novamind.shared.ai_models.llm.quirks import resolve_quirks
from novamind.shared.ai_models.rerank import BaseRerank, create_rerank_client
from novamind.shared.ai_models.vlm import create_vlm_client
from novamind.shared.utils.crypto import decrypt_api_key_async, encrypt_api_key_async
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# 批次 5b 历史：原对 ``knowledge_space.models.KnowledgeSpace`` 的反向依赖已按 R2 防环细则
# 解除（需要空间绑定时 import 对方 models 直查）；ModelConfigPort 协议已随 R4 去 Protocol 删除。


logger = get_logger(__name__)

# 兼容再导出（2026-11-12 探针下沉 shared/ai_models/connection_testers/llm.py）：
# stream-only 判据的权威归属在 shared/ai_models/llm/quirks.py，既有测试仍从
# 本模块 import（保留导入面不变；判据本身已是 shared 公共名，无私有成员跨界）。
from novamind.shared.ai_models.llm.quirks import (  # noqa: E402
    is_stream_only_error,
)

__all__ = ["ModelConfigService", "is_stream_only_error"]


def _bounded_knob(value: Any, default: int, lo: int, hi: int) -> int:
    """把 extra_config 数值旋钮收敛到合法闭区间，异常输入回落默认值。

    schema 层 ``_EXTRA_CONFIG_RANGES`` validator 是第一道闸（写入口 fail fast）；
    本函数是读取点二道闸——存量脏数据（validator 上线前入库的 null/字符串/越界
    值）不走 schema，读取时按默认值兜底而不是把毒值传给 httpx/asyncio 构造层：
    ``.get("timeout", 120)`` 在键存在但值为 None 时返回 None（默认值不生效），
    直达 ``httpx.Timeout(None)`` 变无限超时（audit M-11）。

    Args:
        value: extra_config 读到的原始值；None/bool/非整数/越界一律回落 default。
        default: 兜底默认（按线传入：llm/vlm 120、embedding 60、rerank 30）。
        lo: 合法下界（闭区间）；max_retries 的 lo=0 合法（表示禁用重试）。
        hi: 合法上界（闭区间）。

    Returns:
        收敛后的整数旋钮值。
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value if lo <= value <= hi else default


# ---------------------------------------------------------------------------
# 模块级客户端缓存
#
# 设计约定（所有操作必须遵守）：
# 1. 快路径无锁读 _client_cache；构造路径必须经 _get_key_lock() 取 cache_key
#    专属锁，锁内 double-check 后再构造，防止并发重复构造。
# 2. 失效（_clear_client_cache_global）必须拿同一把 key 锁，保证「进行中的
#    构造先完成，失效删除发生在其后」，否则旧凭证写回会存活整个 TTL。
# 3. 这些锁是 asyncio.Lock（协程锁），仅适用于同一事件循环内的并发协程；
#    多进程部署下各进程各有一份缓存，失效不跨进程（以 TTL 为上限兜底）。
# 4. _cleanup_expired_cache() 无锁实现（list 快照 + pop 原子删除），可在
#    任意上下文调用，调用方按 _CLEANUP_PROBABILITY 概率触发。
# ---------------------------------------------------------------------------
_client_cache: dict[str, tuple[float, Any]] = {}  # key -> (timestamp, client)
_CACHE_TTL = 3600  # 客户端缓存 TTL（秒）
_MAX_CACHE_SIZE = 100  # 最大缓存条数
# per-key 锁：只串行化同一 cache_key 的并发构造，不同用户/模型的解析互不阻塞。
# 旧全局单锁把缓存命中的读路径与 miss 的构造路径全部串行化，且锁内做 DB 查询
# + 凭证解密 + 客户端构造，是全进程的并发瓶颈（2026-11-14 重构）。
# 锁表随 (user_id, model_type, model) 组合线性增长；单锁对象字节级开销，
# 千级组合内存可忽略。不做回收：清理「未被持有」的锁存在双锁并存竞态
# （A 取到锁对象未 acquire → 清理删除 → C 建新锁 acquire → 互斥失效）。
_key_locks: dict[str, asyncio.Lock] = {}
_locks_guard = asyncio.Lock()  # 仅保护 _key_locks 字典本身的读写
_CLEANUP_PROBABILITY = 0.02  # 过期清理概率触发频率（原为每次调用全表扫描）




async def _get_key_lock(cache_key: str) -> asyncio.Lock:
    """取 cache_key 专属锁；不存在则创建。

    仅保护 _key_locks 字典操作本身，锁的 acquire 在调用方完成。
    """
    async with _locks_guard:
        lock = _key_locks.get(cache_key)
        if lock is None:
            lock = asyncio.Lock()
            _key_locks[cache_key] = lock
        return lock


async def _clear_client_cache_global(user_id: int, model_type: str, model: str) -> None:
    """清除指定模型的客户端缓存（与构造共用同一把 per-key 锁）。

    若失效只删缓存不持锁，存在构造-失效竞态：构造协程已读出旧凭证 →
    配置变更方删键完成 → 构造协程把旧客户端写回缓存，旧凭证将存活整个
    TTL。持同一把 key 锁保证「进行中的构造先完成，失效删除发生在其后」。
    """
    cache_key = f"{user_id}:{model_type}:{model}"
    lock = await _get_key_lock(cache_key)
    async with lock:
        if cache_key in _client_cache:
            del _client_cache[cache_key]
            logger.debug("客户端缓存已清除", cache_key=cache_key)




async def _cleanup_expired_cache() -> None:
    """清理过期的缓存条目，并关闭旧客户端连接。

    无锁实现：先用 list() 快照键集遍历（dict 迭代中禁止并发修改），
    删除走 pop 原子操作，可在任意上下文调用（含 per-key 锁外）。
    触发方按 _CLEANUP_PROBABILITY 概率调用，避免每次解析都全表扫描。
    """
    now = time.time()
    expired_keys = [
        k for k, (ts, _) in list(_client_cache.items())
        if now - ts > _CACHE_TTL
    ]
    for k in expired_keys:
        entry = _client_cache.pop(k, None)
        if entry is None:
            continue
        _, old_client = entry
        if hasattr(old_client, 'aclose'):
            try:
                await old_client.aclose()
            except Exception:
                pass
    if expired_keys:
        logger.debug("清理过期客户端缓存", count=len(expired_keys))


class ModelConfigService:
    """用户模型配置服务"""

    def __init__(
        self,
        db: AsyncSession,
    ):
        """绑定数据库会话与模型配置仓储（凭证查询入口）。"""
        self.db = db
        self.repo = ModelConfigRepository(db)
        # 实例层仓储：实例绑定行凭据解析的 join 来源
        self.instance_repo = ModelInstanceRepository(db)
        # 删除 embedding 模型配置时的空间绑定查询端口（解 :999 反向依赖）
        # 使用模块级缓存（实例引用）
        # 注意：不再创建新的缓存实例，而是引用模块级缓存

    # ========== 核心方法：根据模型名称获取凭证 ==========

    async def _resolve_config_credentials(
        self,
        config: UserModelConfig,
    ) -> tuple[str, str | None, str | None]:
        """解析配置行的有效凭据 (protocol, base_url, 明文 api_key)。

        protocol 始终取行值——实例有 type_protocols 覆盖（如 OpenAI 系 vlm 行存
        qwen_video），协议是行级快照；base_url/api_key 实例绑定行取实例、
        内联行取本行。实例被外部删除（FK 缺失的脏数据）时回落本行内联值——
        绑定行内联列已清空，此时自然得到空凭据并让上游调用显式失败
        （失败方向安全：宁可报缺凭据，不用错凭据）。

        Args:
            config: 模型配置行。

        Returns:
            (protocol, base_url, 明文 api_key) 三元组。
        """
        if config.instance_id:
            instance = await self.instance_repo.get_by_id(config.instance_id)
            if instance is not None:
                api_key = (
                    await decrypt_api_key_async(instance.api_key) if instance.api_key else None
                )
                return config.protocol, instance.base_url, api_key
            logger.warning(
                "模型行引用的实例不存在，回落内联凭据",
                config_id=config.id,
                instance_id=config.instance_id,
            )
        api_key = await decrypt_api_key_async(config.api_key) if config.api_key else None
        return config.protocol, config.base_url, api_key

    async def get_credentials_by_model(
        self,
        user_id: int,
        model_type: str,
        model: str,
    ) -> ModelCredentials | None:
        """
        根据模型名称获取凭证

        只查找用户配置，不再有系统配置降级。
        实例绑定行的凭据来自实例层，extra_config 按「实例级为底、模型级覆盖」合并，
        保留 dimension/quirks/auth_type 等全部既有语义。

        Args:
            user_id: 用户 ID
            model_type: 模型类型 (llm/embedding/rerank)
            model: 模型名称（如 gpt-4o）

        Returns:
            ModelCredentials 或 None
        """
        config = await self.repo.get_by_user_and_model(user_id, model_type, model)
        if config:
            instance: UserModelInstance | None = None
            if config.instance_id:
                instance = await self.instance_repo.get_by_id(config.instance_id)
                if instance is None:
                    logger.warning(
                        "模型行引用的实例不存在，回落内联凭据",
                        config_id=config.id,
                        instance_id=config.instance_id,
                    )
            if instance is not None:
                # protocol 取行级快照（实例 type_protocols 覆盖后的值）；
                # base_url/密钥取实例；extra_config 实例级为底、模型级覆盖
                base_url = instance.base_url
                api_key = (
                    await decrypt_api_key_async(instance.api_key) if instance.api_key else None
                )
                merged = dict(instance.extra_config or {})
                merged.update(config.extra_config or {})
                extra_config = merged or None
            else:
                base_url = config.base_url
                api_key = (
                    await decrypt_api_key_async(config.api_key) if config.api_key else None
                )
                extra_config = config.extra_config
            return ModelCredentials(
                protocol=config.protocol,
                model=config.model,
                api_key=api_key,
                base_url=base_url,
                extra_config=extra_config,
            )

        # 未找到，返回 None
        logger.debug(
            "未找到模型配置",
            user_id=user_id,
            model_type=model_type,
            model=model,
        )
        return None

    async def list_available_models(
        self,
        user_id: int,
        model_type: str,
    ) -> list[str]:
        """
        获取用户可用的模型名称列表（用于前端下拉框）

        返回：用户自己配置的模型列表
        """
        configs = await self.repo.list_by_user(user_id, model_type)
        return sorted(list(set(c.model for c in configs)))

    # ========== 配置 CRUD ==========

    async def list_configs(
        self,
        user_id: int,
        model_type: str | None = None
    ) -> ModelConfigListResponse:
        """获取用户的模型配置列表（api_key 脱敏）。

        Args:
            user_id: 用户 ID。
            model_type: 模型类型过滤（llm/embedding 等）；None 表示全部。

        Returns:
            含 total 与 items 的列表响应。
        """
        configs = await self.repo.list_by_user(user_id, model_type)
        total = await self.repo.count_by_user(user_id, model_type)

        instance_map = await self._get_user_instances_map(user_id)
        items = [await self._build_response(c, instance_map=instance_map) for c in configs]
        return ModelConfigListResponse(total=total, items=items)

    async def get_config(self, user_id: int, config_id: int) -> ModelConfigResponse:
        """读取单个模型客户端配置（归属校验，密钥不回显明文）。

        Args:
            user_id: 当前用户 ID，用于归属校验。
            config_id: 配置 ID。

        Returns:
            脱敏后的配置响应。

        Raises:
            ModelConfigNotFoundError: 配置不存在或不属于当前用户。
        """
        config = await self.repo.get_by_id(config_id)

        if not config or config.user_id != user_id:
            raise ModelConfigNotFoundError(config_id)

        return await self._build_response(config)

    async def create_config(
        self,
        data: ModelConfigCreate,
        user_id: int,
        instance_id: int | None = None,
    ) -> ModelConfigResponse:
        """创建模型客户端配置（API Key 加密落库）。

        Args:
            data: 创建数据（同用户同 model_type+model 唯一）；实例绑定路径下
                api_key/base_url 携带实例明文凭据仅用于验证，不落模型行。
            user_id: 归属用户 ID。
            instance_id: 所属实例 ID；非 None 时凭据归实例层，行内不存
                base_url/api_key（实例绑定行）。

        Returns:
            脱敏后的配置响应（embedding 类型会自动探测并写入向量维度）。

        Raises:
            ModelConfigAlreadyExistsError: 同用户下相同类型与模型名的配置已存在。
            ModelConfigTestFailedError: 连接验证失败或 embedding 维度探测失败。
        """
        # 检查是否已存在相同模型
        existing = await self.repo.get_by_user_and_model(
            user_id, data.model_type, data.model
        )
        if existing:
            raise ModelConfigAlreadyExistsError(data.model)

        # 强制连接验证 —— 验证失败直接抛异常，不存 DB
        if data.api_key:
            await self._verify_model_connection(data)
            logger.info(
                "模型连接验证通过",
                model_type=data.model_type,
                model=data.model,
            )

        # embedding 类型：自动探测向量维度（需要明文 api_key）
        if data.model_type == "embedding" and data.api_key:
            detected_dim = await self._detect_embedding_dimension(
                protocol=data.protocol,
                api_key=data.api_key,
                base_url=data.base_url,
                model_name=data.model,
            )
            if detected_dim is None:
                raise ModelConfigTestFailedError(
                    data.model_type,
                    f"无法检测模型 {data.model} 的向量维度，请检查模型配置",
                )
            extra_config = dict(data.extra_config or {})
            extra_config["dimension"] = detected_dim
            data = data.model_copy(update={"extra_config": extra_config})
            logger.info(
                "自动探测到向量维度",
                model_type=data.model_type,
                model=data.model,
                dimension=detected_dim,
            )

        # AES 加密 API Key 后存储（避免修改原始 Schema 对象）；
        # 实例绑定行凭据归实例层，行内不落密钥，无需加密
        if data.api_key and instance_id is None:
            data = data.model_copy(update={"api_key": await encrypt_api_key_async(data.api_key)})

        config = await self.repo.create(user_id, data, instance_id=instance_id)

        # 清除客户端缓存
        await self._clear_client_cache(user_id, data.model_type, data.model)

        logger.info(
            "用户模型配置已创建",
            user_id=user_id,
            config_id=config.id,
            model_type=data.model_type,
            model=config.model,
            instance_id=instance_id,
        )

        return await self._build_response(config)

    async def update_config(
        self,
        user_id: int,
        config_id: int,
        data: ModelConfigUpdate
    ) -> ModelConfigResponse:
        """更新模型客户端配置（密钥字段为空则沿用原值）。

        Args:
            user_id: 当前用户 ID，用于归属校验。
            config_id: 配置 ID。
            data: 更新数据（None 字段不改；api_key 传空串视为清空，传值则加密覆盖）。

        Returns:
            脱敏后的配置响应（关键连接字段变更时强制重验连接）。

        Raises:
            ModelConfigNotFoundError: 配置不存在或不属于当前用户。
            ModelConfigAlreadyExistsError: 改名的目标模型名已存在同类型配置。
            ModelConfigTestFailedError: 连接重验失败。
        """
        config = await self.repo.get_by_id(config_id)

        if not config or config.user_id != user_id:
            raise ModelConfigNotFoundError(config_id)

        # 实例绑定行：凭据归实例层管理，行内不允许改 protocol/base_url/api_key
        if config.instance_id:
            bound_fields = [
                f for f in ("protocol", "base_url", "api_key")
                if getattr(data, f) is not None
            ]
            if bound_fields:
                raise ModelConfigInstanceBoundError(fields=bound_fields)

        # 如果要更新模型名称，检查是否重复
        if data.model is not None and data.model != config.model:
            existing = await self.repo.get_by_user_and_model(
                user_id,
                model_type_int_to_str(config.model_type, ""),
                data.model
            )
            if existing:
                raise ModelConfigAlreadyExistsError(data.model)

        old_model = config.model

        # 凭据惰性解析：仅重验/维度重探需要明文时才解密（避免无谓解密，
        # 也避免存量的不可解密占位密文行在纯改名场景被意外炸掉）
        needs_verify = self._connection_fields_changed(data, config)
        is_embedding = model_type_int_to_enum(config.model_type) == ModelType.EMBEDDING
        needs_redetect = is_embedding and (
            (data.model is not None and data.model != config.model)
            or (data.base_url is not None and data.base_url != config.base_url)
        )

        eff_protocol = eff_base_url = eff_api_key = None
        if needs_verify or needs_redetect:
            eff_protocol, eff_base_url, eff_api_key = await self._resolve_config_credentials(config)

        # 如果关键连接字段变更，强制重新验证连接
        if needs_verify:
            effective_api_key = (
                data.api_key if data.api_key
                else eff_api_key or ""
            )
            verify_data = ModelConfigCreate(
                model_type=self._model_type_str(config.model_type),
                protocol=data.protocol or eff_protocol,
                model=data.model or config.model,
                base_url=data.base_url if data.base_url is not None else eff_base_url,
                api_key=effective_api_key,
            )
            await self._verify_model_connection(verify_data)
            logger.info(
                "更新时模型连接验证通过",
                model=verify_data.model,
            )

        # embedding 类型：model 变更时重新检测维度（base_url 变更仅内联行可能发生）
        if needs_redetect:
            # 解密后的明文 api_key 用于调用 embedding API 检测维度
            raw_api_key = data.api_key if data.api_key else eff_api_key or ""
            effective_url = data.base_url or eff_base_url
            effective_model = data.model or config.model
            try:
                detected_dim = await self._detect_embedding_dimension(
                    protocol=data.protocol or eff_protocol,
                    api_key=raw_api_key,
                    base_url=effective_url,
                    model_name=effective_model,
                )
                if detected_dim is not None:
                    extra_config = dict(data.extra_config or config.extra_config or {})
                    extra_config["dimension"] = detected_dim
                    data = data.model_copy(update={"extra_config": extra_config})
                    logger.info(
                        "更新时重新检测到向量维度",
                        model=effective_model,
                        dimension=detected_dim,
                    )
            except Exception as e:
                logger.warning(
                    "更新时维度检测失败，保留原值",
                    model=effective_model,
                    error=str(e),
                )

        # AES 加密 API Key（空串与 None 同义：留空 = 沿用原值，绝不覆盖原密文。
        # 前端编辑态 api_key 初始化为空串原样回传，若把空串当"清空"加密落库，
        # 用户仅改 base_url/模型名保存就会静默洗掉已存密钥，后续调用全部 401。
        # 仅改值不够：显式传入的空串仍在 fields_set 里，会被 repo 的
        # model_dump(exclude_unset=True) setattr 成空串洗掉密文，须一并 discard）
        if data.api_key:
            data = data.model_copy(update={"api_key": await encrypt_api_key_async(data.api_key)})
        elif data.api_key is not None:
            data.__pydantic_fields_set__.discard("api_key")

        config = await self.repo.update(config, data)

        # 清除客户端缓存
        await self._clear_client_cache(
            user_id,
            model_type_int_to_str(config.model_type, ""),
            old_model
        )
        if data.model and data.model != old_model:
            await self._clear_client_cache(
                user_id,
                model_type_int_to_str(config.model_type, ""),
                data.model
            )

        logger.info(
            "用户模型配置已更新",
            user_id=user_id,
            config_id=config.id,
            model=config.model,
        )

        return await self._build_response(config)

    async def delete_config(self, user_id: int, config_id: int) -> None:
        """删除模型客户端配置（引用方后续调用将失败）。

        Args:
            user_id: 当前用户 ID，用于归属校验。
            config_id: 配置 ID。

        Raises:
            ModelConfigNotFoundError: 配置不存在或不属于当前用户。
        """
        config = await self.repo.get_by_id(config_id)

        if not config or config.user_id != user_id:
            raise ModelConfigNotFoundError(config_id)

        model_type = model_type_int_to_str(config.model_type, "")
        model = config.model

        await self.repo.delete(config_id)

        # 清除客户端缓存
        await self._clear_client_cache(user_id, model_type, model)

        logger.info("用户模型配置已删除", user_id=user_id, config_id=config_id)

    async def delete_config_with_check(
        self,
        user_id: int,
        config_id: int,
    ) -> tuple[bool, list[dict] | None]:
        """带影响检查的删除配置

        Args:
            user_id: 用户 ID
            config_id: 配置 ID

        Returns:
            (deleted, impacts) 元组：
            - deleted: 是否执行了删除
            - impacts: 影响列表（非空表示有影响，未删除）

        Raises:
            ModelConfigNotFoundError: 配置不存在或不属于当前用户
        """
        config = await self.repo.get_by_id(config_id)
        if not config or config.user_id != user_id:
            raise ModelConfigNotFoundError(config_id)

        impacts = await self._check_delete_impact(config)
        if impacts:
            return False, impacts

        await self.delete_config(user_id, config_id)
        return True, None

    # ========== 客户端获取（支持凭证查找） ==========

    async def _get_client_by_model(
        self,
        user_id: int,
        model: str,
        model_type: str,
        create_from_credentials,
    ):
        """通用的客户端缓存查找 + 创建逻辑（per-key 锁串行化构造）。

        快路径无锁读缓存；未命中按 cache_key 取专属锁构造，锁内 double-check
        防等待期间已被其他协程构造完成。不同用户/模型的解析互不阻塞。

        Args:
            user_id: 用户ID
            model: 模型名称
            model_type: 模型类型（llm/embedding/rerank）
            create_from_credentials: 从凭据创建客户端的回调函数

        Raises:
            ModelConfigNotFoundError: 未找到模型配置
        """
        cache_key = f"{user_id}:{model_type}:{model}"
        now = time.time()

        # 快路径：无锁读
        entry = _client_cache.get(cache_key)
        if entry is not None and now - entry[0] < _CACHE_TTL:
            return entry[1]

        # 概率触发过期清理（替代旧实现每次调用全表扫描）
        if random.random() < _CLEANUP_PROBABILITY:
            await _cleanup_expired_cache()

        lock = await _get_key_lock(cache_key)
        async with lock:
            # double-check：等待锁期间可能已被其他协程构造完成
            entry = _client_cache.get(cache_key)
            if entry is not None and time.time() - entry[0] < _CACHE_TTL:
                return entry[1]

            credentials = await self.get_credentials_by_model(user_id, model_type, model)

            if credentials:
                client = create_from_credentials(credentials)
            else:
                raise ModelConfigNotFoundError(message=f"{model_type}/{model} 不存在")

            # 覆盖已过期的旧条目前关闭旧客户端，防连接泄漏
            old_entry = _client_cache.get(cache_key)
            if old_entry is not None and hasattr(old_entry[1], 'aclose'):
                try:
                    await old_entry[1].aclose()
                except Exception:
                    pass

            # 写入缓存前检查容量上限，淘汰最旧条目
            if len(_client_cache) >= _MAX_CACHE_SIZE:
                await _cleanup_expired_cache()
            if len(_client_cache) >= _MAX_CACHE_SIZE:
                oldest_key = min(_client_cache, key=lambda k: _client_cache[k][0])
                _, old_client = _client_cache[oldest_key]
                if hasattr(old_client, 'aclose'):
                    try:
                        await old_client.aclose()
                    except Exception:
                        pass
                del _client_cache[oldest_key]

            _client_cache[cache_key] = (time.time(), client)
            return client

    @staticmethod
    def _resolve_prompt_cache_key(extra_config: dict | None, model: str) -> str | None:
        """解析 extra_config.prompt_cache_key → 客户端构造参数。

        三态：缺失/None → 不启用（None，请求不带该字段）；布尔 true → 按模型名
        生成稳定键（"novamind:{model}"，同模型同键跨请求稳定）；非空字符串 →
        字面量键（用户自定义分片，如按会话/按应用维度）。其他类型（false/数字）
        一律视为未启用，不猜测。
        """
        raw = (extra_config or {}).get("prompt_cache_key")
        if raw is True:
            return f"novamind:{model}"
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
        return None

    async def get_llm_client_by_model(
        self,
        user_id: int,
        model: str
    ) -> BaseLLM:
        """根据模型名称获取 LLM 客户端（带进程内缓存）。

        Args:
            user_id: 归属用户 ID。
            model: 模型名称。

        Returns:
            LLM 客户端实例。

        Raises:
            ModelConfigNotFoundError: 该模型配置不存在。
        """
        return await self._get_client_by_model(
            user_id, model, "llm",
            create_from_credentials=lambda c: create_llm_client(
                protocol=c.protocol,
                api_key=c.api_key or "",
                base_url=c.base_url or "",
                model_name=c.model,
                timeout=_bounded_knob((c.extra_config or {}).get("timeout"), 120, 1, 3600),
                max_retries=_bounded_knob((c.extra_config or {}).get("max_retries"), 3, 0, 10),
                max_concurrent=_bounded_knob((c.extra_config or {}).get("max_concurrent"), 5, 1, 100),
                prompt_cache_key=self._resolve_prompt_cache_key(c.extra_config, c.model),
                quirks=resolve_quirks(c.base_url, c.model, c.extra_config),
            ),
        )

    async def resolve_llm_with_model(
        self,
        user_id: int,
        model: str | None = None,
    ) -> tuple[BaseLLM, str]:
        """按指定模型或用户默认模型解析 LLM 客户端，返回 (客户端, 实际模型名)。

        跨 feature 曾各自复制「默认名解析 + 按名构造」两步（5 处 `_get_llm_client`
        薄壳 + ko 变体 1 处），仅异常翻译不同——统一收口到此；软失败语义由调用方
        try/except 决定。

        Args:
            user_id: 归属用户 ID。
            model: 模型名；None 用该用户 llm 类型下的第一个配置（用户默认）。

        Returns:
            (LLM 客户端, 实际使用的模型名)。

        Raises:
            ModelConfigNotFoundError: 指定模型与用户默认模型均未配置。
        """
        if not model:
            model = await self.get_user_default_model_name(user_id, "llm")
        if not model:
            raise ModelConfigNotFoundError(
                message=f"用户 {user_id} 未配置可用的 LLM 模型（指定模型与默认模型均未找到）"
            )
        client = await self.get_llm_client_by_model(user_id, model)
        return client, model

    async def resolve_llm_client(self, user_id: int, model: str | None = None) -> BaseLLM:
        """按指定模型或用户默认模型解析 LLM 客户端（不回传模型名的简版）。

        Args:
            user_id: 归属用户 ID。
            model: 模型名；None 用用户默认模型。

        Returns:
            LLM 客户端实例。

        Raises:
            ModelConfigNotFoundError: 指定模型与用户默认模型均未配置。
        """
        client, _ = await self.resolve_llm_with_model(user_id, model)
        return client

    async def get_vlm_client_by_model(
        self,
        user_id: int,
        model: str,
        model_type: str = "vlm_image",
    ) -> BaseLLM:
        """根据模型名称获取 VLM 客户端（vlm 独立工厂，按模态池查找）。

        Args:
            user_id: 归属用户 ID。
            model: 模型名称。
            model_type: vlm_image（默认）/ vlm_video。vlm_image 池未命中时
                回落 vlm_video 池（视频理解模型通常也懂图片，失败方向安全，
                兼容存量把 qwen_video 模型用于图片解析的部署）；vlm_video
                严格只查视频池（视频能力必须显式声明）。

        Returns:
            VLM 客户端实例。

        Raises:
            ModelConfigNotFoundError: 两个池均未找到该模型配置。
        """
        try:
            return await self._get_client_by_model(
                user_id, model, model_type,
                create_from_credentials=lambda c: create_vlm_client(
                    protocol=c.protocol,
                    api_key=c.api_key or "",
                    base_url=c.base_url or "",
                    model_name=c.model,
                    timeout=_bounded_knob((c.extra_config or {}).get("timeout"), 120, 1, 3600),
                    max_retries=_bounded_knob((c.extra_config or {}).get("max_retries"), 3, 0, 10),
                    max_concurrent=_bounded_knob((c.extra_config or {}).get("max_concurrent"), 5, 1, 100),
                    prompt_cache_key=self._resolve_prompt_cache_key(c.extra_config, c.model),
                    quirks=resolve_quirks(c.base_url, c.model, c.extra_config),
                ),
            )
        except ModelConfigNotFoundError:
            if model_type != "vlm_image":
                raise
            # 图片池回落视频池（单次，不递归）
            return await self._get_client_by_model(
                user_id, model, "vlm_video",
                create_from_credentials=lambda c: create_vlm_client(
                    protocol=c.protocol,
                    api_key=c.api_key or "",
                    base_url=c.base_url or "",
                    model_name=c.model,
                    timeout=_bounded_knob((c.extra_config or {}).get("timeout"), 120, 1, 3600),
                    max_retries=_bounded_knob((c.extra_config or {}).get("max_retries"), 3, 0, 10),
                    max_concurrent=_bounded_knob((c.extra_config or {}).get("max_concurrent"), 5, 1, 100),
                    prompt_cache_key=self._resolve_prompt_cache_key(c.extra_config, c.model),
                    quirks=resolve_quirks(c.base_url, c.model, c.extra_config),
                ),
            )

    async def get_embedding_client_by_model(
        self,
        user_id: int,
        model: str
    ) -> BaseEmbedding:
        """根据模型名称获取 Embedding 客户端（带期望维度校验）。

        Args:
            user_id: 归属用户 ID。
            model: 模型名称。

        Returns:
            Embedding 客户端实例。

        Raises:
            ModelConfigNotFoundError: 该模型配置不存在。
        """
        return await self._get_client_by_model(
            user_id, model, "embedding",
            create_from_credentials=lambda c: create_embedding_client(
                protocol=c.protocol,
                api_key=c.api_key or "",
                base_url=c.base_url or "",
                model_name=c.model,
                expected_dimension=(c.extra_config or {}).get("dimension"),
                timeout=_bounded_knob((c.extra_config or {}).get("timeout"), 60, 1, 3600),
                max_retries=_bounded_knob((c.extra_config or {}).get("max_retries"), 3, 0, 10),
                max_concurrent=_bounded_knob((c.extra_config or {}).get("max_concurrent"), 5, 1, 100),
            ),
        )

    # ========== 公用本地模型供给（预装配，谁都可读可调） ==========

    async def provision_local_whisper_models(self, user_id: int) -> int:
        """为指定用户供给本地 ASR 档位模型行（公用模型，幂等预装配）。

        本地 faster-whisper 档位是基础设施：档位清单由 YAML/部署决定并下载，
        启动期/注册期自动把「磁盘上已有模型文件的档位」注册为该用户的模型行
        （共享"本地 Whisper"端点，无 URL/Key），任何用户都可读可调，无需手动
        添加。已存在的档位行跳过；用户删除的行会随下次启动/注册重新供给
        （预装配语义）。幂等：重复调用零新增。

        Returns:
            新增的模型行数。
        """
        from novamind.engines.document.media.audio import default_faster_whisper_cache_dir
        from novamind.engines.document.media.audio.audio_utils import (
            LOCAL_WHISPER_SUPPORTED_MODELS,
        )

        tiers = [
            slug
            for slug in LOCAL_WHISPER_SUPPORTED_MODELS
            if (Path(default_faster_whisper_cache_dir(slug)) / "model.bin").exists()
        ]
        if not tiers:
            return 0

        # 共享"本地 Whisper"端点（协议 local，无 URL/Key 语义），幂等创建
        local_provider = "asr_local_whisper"
        instance = (
            await self.db.execute(
                select(UserModelInstance).where(
                    UserModelInstance.user_id == user_id,
                    UserModelInstance.provider == local_provider,
                )
            )
        ).scalar_one_or_none()
        if instance is None:
            instance = await self.instance_repo.create(
                user_id,
                provider=local_provider,
                protocol="local",
                name="本地 Whisper",
                base_url=None,
                api_key=None,
                extra_config=None,
            )

        created = 0
        asr_type = ModelType.ASR.value
        for tier in tiers:
            exists = await self.repo.get_by_user_and_model(user_id, "asr", tier)
            if exists is not None:
                continue
            self.db.add(
                UserModelConfig(
                    user_id=user_id,
                    model_type=asr_type,
                    protocol="local",
                    model=tier,
                    base_url=None,
                    api_key=None,
                    extra_config=None,
                    instance_id=instance.id,
                    is_default=False,
                )
            )
            created += 1
        if created:
            await self.db.flush()
            logger.info(
                "公用本地模型已供给",
                user_id=user_id,
                tiers=tiers,
                created=created,
            )
        return created

    async def get_rerank_client_by_model(
        self,
        user_id: int,
        model: str
    ) -> BaseRerank:
        """根据模型名称获取 Rerank 客户端。

        Args:
            user_id: 归属用户 ID。
            model: 模型名称。

        Returns:
            Rerank 客户端实例。

        Raises:
            ModelConfigNotFoundError: 该模型配置不存在。
        """
        return await self._get_client_by_model(
            user_id, model, "rerank",
            create_from_credentials=lambda c: create_rerank_client(
                protocol=c.protocol,
                api_key=c.api_key or "",
                base_url=c.base_url or "",
                model_name=c.model,
                timeout=_bounded_knob((c.extra_config or {}).get("timeout"), 30, 1, 3600),
                max_retries=_bounded_knob((c.extra_config or {}).get("max_retries"), 3, 0, 10),
            ),
        )

    # ========== 连接验证 & 测试 ==========

    async def _verify_model_connection(self, data: ModelConfigCreate) -> None:
        """
        创建/更新前强制验证模型连接，失败则抛 ModelConfigTestFailedError

        复用已有的 _test_llm / _test_embedding / _test_rerank 方法。
        """
        request = ModelTestRequest(
            model_type=data.model_type,
            protocol=data.protocol,
            model=data.model,
            base_url=data.base_url,
            api_key=data.api_key,
            extra_config=data.extra_config,
        )

        try:
            testers = {
                "llm": self._test_llm,
                "vlm_image": self._test_vlm,
                "vlm_video": self._test_vlm,
                "embedding": self._test_embedding,
                "rerank": self._test_rerank,
                "asr": self._test_asr,
            }
            tester = testers.get(data.model_type)
            if tester is not None:
                await tester(request)
        except Exception as e:
            raise ModelConfigTestFailedError(data.model_type, str(e)) from e

    @staticmethod
    def _connection_fields_changed(data: ModelConfigUpdate, config: "UserModelConfig") -> bool:
        """检查是否有关键连接字段（model/base_url/api_key/protocol）变更"""
        key_changed = data.api_key is not None
        model_changed = data.model is not None and data.model != config.model
        url_changed = data.base_url is not None and data.base_url != config.base_url
        protocol_changed = data.protocol is not None and data.protocol != config.protocol
        return key_changed or model_changed or url_changed or protocol_changed

    @staticmethod
    def _model_type_str(model_type_int: int) -> str:
        """ModelType 整数 → 字符串"""
        mapping = {
            ModelType.LLM: "llm",
            ModelType.EMBEDDING: "embedding",
            ModelType.RERANK: "rerank",
            ModelType.VLM_IMAGE: "vlm_image",
            ModelType.VLM_VIDEO: "vlm_video",
            ModelType.ASR: "asr",
        }
        return mapping.get(model_type_int, "llm")

    async def test_connection(
        self,
        user_id: int,
        request: ModelTestRequest
    ) -> ModelTestResponse:
        """测试模型连接（按类型分派 tester，不入库）。

        Args:
            user_id: 当前用户 ID（用于日志上下文）。
            request: 测试请求（含 model_type/protocol/model/api_key）。

        Returns:
            测试结果（成功含延迟毫秒数；embedding 类型附探测到的向量维度）。

        Raises:
            ModelConfigTestFailedError: 连接测试失败。
        """
        start_time = time.time()

        try:
            detected_dimension = None
            testers = {
                "llm": self._test_llm,
                "vlm_image": self._test_vlm,
                "vlm_video": self._test_vlm,
                "embedding": self._test_embedding,
                "rerank": self._test_rerank,
                "asr": self._test_asr,
            }
            tester = testers.get(request.model_type)
            if tester is not None:
                detected_dimension = await tester(request)

            latency = (time.time() - start_time) * 1000

            logger.info(
                "模型连接测试成功",
                user_id=user_id,
                model_type=request.model_type,
                model=request.model,
                latency_ms=round(latency, 2),
                detected_dimension=detected_dimension,
            )

            return ModelTestResponse(
                success=True,
                message="连接成功",
                latency_ms=round(latency, 2),
                detected_dimension=detected_dimension,
            )

        except Exception as e:
            latency = (time.time() - start_time) * 1000
            error_msg = str(e)

            logger.warning(
                "模型连接测试失败",
                user_id=user_id,
                model_type=request.model_type,
                model=request.model,
                error=error_msg,
            )

            raise ModelConfigTestFailedError(request.model_type, error_msg)

    async def test_saved_config(self, user_id: int, config_id: int) -> ModelTestResponse:
        """用已保存凭据测试单个模型配置（ragflow use_saved_credentials 同款语义）。

        前端拿不到明文密钥，无法复用草稿测试端点；本方法在服务端解析
        实例绑定行/内联行的有效凭据后走同一测试链。

        Args:
            user_id: 当前用户 ID，用于归属校验。
            config_id: 配置 ID。

        Returns:
            测试结果（成功含延迟；embedding 附探测维度）。

        Raises:
            ModelConfigNotFoundError: 配置不存在或不属于当前用户。
            ModelConfigTestFailedError: 连接测试失败。
        """
        config = await self.repo.get_by_id(config_id)
        if not config or config.user_id != user_id:
            raise ModelConfigNotFoundError(config_id)

        protocol, base_url, api_key = await self._resolve_config_credentials(config)
        extra_config = config.extra_config
        if config.instance_id:
            instance = await self.instance_repo.get_by_id(config.instance_id)
            if instance is not None:
                merged = dict(instance.extra_config or {})
                merged.update(config.extra_config or {})
                extra_config = merged or None

        request = ModelTestRequest(
            model_type=model_type_int_to_str(config.model_type, "llm"),
            protocol=protocol,
            model=config.model,
            base_url=base_url,
            api_key=api_key or "",
            extra_config=extra_config,
        )
        return await self.test_connection(user_id, request)

    async def _test_llm(self, request: ModelTestRequest) -> None:
        """测试 LLM 连接（探针梯子下沉 shared/connection_testers，本方法做 schema 适配）。

        client_factory 传本模块级引用：既有探针测试 monkeypatch
        ``model_config_service.create_llm_client`` 即可拦截客户端构造。

        Raises:
            ValueError: 请求失败或返回空内容（如 thinking 吃满输出预算）。
        """
        from novamind.shared.ai_models.connection_testers.llm import probe_llm_connection

        await probe_llm_connection(
            protocol=request.protocol,
            api_key=request.api_key,
            base_url=request.base_url or "",
            model=request.model,
            extra_config=request.extra_config,
            client_factory=create_llm_client,
        )

    async def _test_vlm(self, request: ModelTestRequest) -> None:
        """测试 VLM 连接（vlm 独立线探针，工厂接缝同 _test_llm 约定）。

        client_factory 传本模块级引用：探针测试 monkeypatch
        ``model_config_service.create_vlm_client`` 即可拦截客户端构造。

        Raises:
            ValueError: 请求失败或返回空内容（如 thinking 吃满输出预算）。
        """
        from novamind.shared.ai_models.connection_testers.vlm import probe_vlm_connection

        await probe_vlm_connection(
            protocol=request.protocol,
            api_key=request.api_key,
            base_url=request.base_url or "",
            model=request.model,
            extra_config=request.extra_config,
            client_factory=create_vlm_client,
        )

    async def _test_embedding(self, request: ModelTestRequest) -> int:
        """测试 Embedding 连接，返回检测到的维度"""
        client = create_embedding_client(
            protocol=request.protocol,
            api_key=request.api_key,
            base_url=request.base_url or "",
            model_name=request.model,
        )
        embedding = await client.generate_embedding("Hello")
        return len(embedding)

    async def _detect_embedding_dimension(
        self,
        protocol: str,
        api_key: str,
        base_url: str,
        model_name: str,
        fallback: int | None = None,
    ) -> int | None:
        """
        调用 Embedding 模型 API 自动检测向量维度

        Args:
            protocol: 通信协议
            api_key: API Key
            base_url: Base URL
            model_name: 模型名称
            fallback: YAML 中配置的维度（可选兜底值）

        Returns:
            检测到的维度，失败时返回 fallback
        """
        try:
            client = create_embedding_client(
                protocol=protocol,
                api_key=api_key,
                base_url=base_url,
                model_name=model_name,
            )
            vector = await client.generate_embedding("test")
            dim = len(vector)
            logger.info("自动检测 Embedding 维度", model=model_name, dimension=dim)
            return dim
        except Exception as e:
            logger.warning(
                "Embedding 维度自动检测失败，使用 fallback",
                model=model_name,
                fallback=fallback,
                error=str(e),
            )
            return fallback

    async def _test_rerank(self, request: ModelTestRequest) -> None:
        """测试 Rerank 连接"""
        protocol = request.protocol
        if protocol == "openai":
            # 草稿测试带的是厂商主协议（目录 protocol 字段），而 rerank 行的
            # 实际协议是 cohere（/rerank schema 定义者）；按类型归一后再入厂
            protocol = "cohere"
        client = create_rerank_client(
            protocol=protocol,
            api_key=request.api_key,
            base_url=request.base_url or "",
            model_name=request.model,
        )
        await client.rerank(query="test", documents=["Hello", "World"])

    async def _test_asr(self, request: ModelTestRequest) -> None:
        """测试 ASR 连接（三协议实现下沉 shared/ai_models/connection_testers/asr.py）"""
        from novamind.shared.ai_models.connection_testers.asr import ASRConnectionTester

        await ASRConnectionTester().test(
            protocol=request.protocol,
            model=request.model,
            api_key=request.api_key or "",
            base_url=request.base_url,
        )

    # ========== 辅助方法 ==========

    async def _get_user_instances_map(self, user_id: int) -> dict[int, UserModelInstance]:
        """批量取用户全部实例（id → 实例），供列表响应避免逐行查实例。"""
        instances = await self.instance_repo.list_by_user(user_id)
        return {inst.id: inst for inst in instances}

    async def _build_response(
        self,
        config: UserModelConfig,
        instance_map: dict[int, UserModelInstance] | None = None,
    ) -> ModelConfigResponse:
        """构建配置响应（实例绑定行叠加实例的 protocol/provider/base_url）。

        Args:
            config: 模型配置行。
            instance_map: 预取的实例映射（列表场景批量传入避免 N+1）；
                None 时按需单查。
        """
        model_type_str = model_type_int_to_str(config.model_type, "unknown")

        instance: UserModelInstance | None = None
        if config.instance_id:
            if instance_map is not None:
                instance = instance_map.get(config.instance_id)
            else:
                instance = await self.instance_repo.get_by_id(config.instance_id)

        return ModelConfigResponse(
            id=config.id,
            user_id=config.user_id,
            model_type=model_type_str,
            # protocol 是行级快照（实例 type_protocols 覆盖后的值），不从实例取
            protocol=config.protocol,
            model=config.model,
            base_url=instance.base_url if instance else config.base_url,
            api_key="****" if (instance.api_key if instance else config.api_key) else "",
            extra_config=config.extra_config,
            instance_id=config.instance_id,
            provider=instance.provider if instance else None,
            is_default=bool(config.is_default),
            created_at=config.created_at,
            updated_at=config.updated_at,
        )

    async def _clear_client_cache(
        self,
        user_id: int,
        model_type: str,
        model: str
    ) -> None:
        """清除指定模型的客户端缓存（使用全局缓存）"""
        await _clear_client_cache_global(user_id, model_type, model)

    async def list_available_models_with_info(
        self,
        user_id: int
    ) -> "AvailableModelsWithInfoResponse":  # noqa: F821 懒 import schema 名作字符串注解
        """获取可用模型的详细信息（按类型去重分组）。

        Args:
            user_id: 用户 ID。

        Returns:
            五类模型各自的 (模型名, 协议) 信息列表响应。
        """
        from novamind.features.user.schemas.model_config_schema import (
            AvailableModelsWithInfoResponse,
            ModelInfo,
        )

        result = AvailableModelsWithInfoResponse()

        for model_type in MODEL_TYPES:
            configs = await self.repo.list_by_user(user_id, model_type)
            seen = set()
            infos = []

            for config in configs:
                if config.model not in seen:
                    seen.add(config.model)
                    infos.append(ModelInfo(
                        model=config.model,
                        protocol=config.protocol,
                    ))

            setattr(result, model_type, infos)

        return result

    # ========== 默认模型（显式标记优先，回落 created_at 最近一行） ==========

    async def get_user_default_model_name(self, user_id: int, model_type: str) -> str | None:
        """
        获取用户在指定类型下的默认模型名

        显式 is_default 标记优先；无标记时回落 created_at 最近一行（历史行为）。

        Args:
            user_id: 用户ID
            model_type: 模型类型 (llm/embedding/rerank/vlm/asr)

        Returns:
            模型名称或 None
        """
        config = await self.repo.get_default_config(user_id, model_type)
        return config.model if config else None

    async def set_default_model(self, user_id: int, config_id: int, model_type: str) -> ModelConfigResponse:
        """把指定配置设为该模型类型下的显式默认（同类型其余行清标记）。

        Args:
            user_id: 当前用户 ID，用于归属校验。
            config_id: 目标配置 ID。
            model_type: 模型类型（须与配置行类型一致）。

        Returns:
            更新后的配置响应。

        Raises:
            ModelConfigNotFoundError: 配置不存在、不属于当前用户或类型不符。
        """
        config = await self.repo.get_by_id(config_id)
        if not config or config.user_id != user_id:
            raise ModelConfigNotFoundError(config_id)

        config_type_str = model_type_int_to_str(config.model_type, "")
        if config_type_str != model_type.lower():
            raise ModelConfigNotFoundError(
                message=f"配置 {config_id} 的模型类型为 {config_type_str}，与请求类型 {model_type} 不符"
            )

        await self.repo.clear_defaults(user_id, model_type)
        config.is_default = True
        await self.db.flush()

        logger.info(
            "已设置默认模型",
            user_id=user_id,
            config_id=config_id,
            model_type=model_type,
            model=config.model,
        )
        return await self._build_response(config)

    async def _check_delete_impact(
        self,
        config: UserModelConfig,
    ) -> list[dict[str, Any]]:
        """
        检查删除模型配置的影响

        Args:
            config: 要删除的模型配置

        Returns:
            影响列表（空列表表示无影响，可安全删除）
        """
        impacts = []
        model_type = model_type_int_to_enum(config.model_type)

        if model_type == ModelType.EMBEDDING:
            # 检查空间绑定（Embedding 配置由空间级别统一管理）
            # 2026-11-15：改走 ks services 公共面轻查询（repository 直查被门禁禁止）
            try:
                from novamind.features.knowledge_space.services.space_lookup_service import (
                    find_spaces_using_embedding as _find_spaces_using_embedding,
                )

                usages = await _find_spaces_using_embedding(self.db, config.model)
                for usage in usages:
                    impacts.append({
                        "type": "space",
                        "id": usage["space_id"],
                        "name": usage["space_name"],
                        "reason": f"空间 '{usage['space_name']}' 正在使用此 Embedding 模型",
                    })
            except Exception as e:
                # 查询失败按"能力缺失"处理：不阻止删除，但不谎报无影响
                logger.error("检查删除影响失败，可能返回不完整结果", error=str(e))
                impacts.append({
                    "type": "warning",
                    "id": None,
                    "name": None,
                    "reason": "空间绑定检查失败，无法确认是否有空间正在使用此 Embedding 模型",
                })

        elif model_type == ModelType.LLM:
            # LLM 模型仅警告，不阻止删除（会话使用已缓存客户端）
            logger.info(
                "删除 LLM 模型配置",
                model=config.model,
                note="活跃会话可能仍在使用此模型",
            )

        return impacts
