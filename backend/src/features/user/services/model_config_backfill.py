"""存量内联凭据行 → 模型实例的启动期回填（幂等，失败安全）。

把历史单表 user_model_configs（凭据在行内）归组绑定为实例层结构：
按 (user_id, protocol, base_url, 解密后 api_key) 分组，每组建一个
user_model_instances 实例，行置 instance_id 并清空内联凭据列。

失败方向安全：任何一行/一组失败只告警跳过（该行保持内联凭据可用），
绝不阻断启动；解密失败的行视为不可归组，保持原状。幂等性由
``instance_id IS NULL`` 过滤天然保证——已绑定的行不再进入处理集。
"""
from novamind.core.middleware.structured_logging import get_logger
from novamind.features.user.model_provider_catalog import (
    ModelProviderSpec,
    list_provider_specs,
)
from novamind.features.user.models.user_model_config import UserModelConfig
from novamind.features.user.models.user_model_instance import UserModelInstance
from novamind.features.user.repository.model_instance_repository import ModelInstanceRepository
from novamind.shared.utils.crypto import decrypt_api_key_async, encrypt_api_key_async
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

# 协议 → 无 base_url 目录匹配时的兜底厂商键（保证实例总在目录内、侧栏可见）
_PROTOCOL_FALLBACK_PROVIDER: dict[str, str] = {
    "openai": "openai_compatible",
    "qwen_video": "openai_compatible",
    "anthropic": "anthropic",
    "ollama": "ollama",
    # rerank 行经启动期协议迁移改名为 cohere（schema 定义者）；无公共端点，
    # 回落到自定义 OpenAI 兼容分组
    "cohere": "openai_compatible",
    "local": "asr_local_whisper",
    "dashscope": "asr_dashscope_paraformer",
}

# 目录键 → 规格（模块级查表，回填与重名后缀生成都要用）
_SPEC_MAP = {spec.provider: spec for spec in list_provider_specs()}

# 同名实例重试上限（label / label-2 / label-3 ...）
_MAX_NAME_TRIES = 20


def _match_provider(protocol: str, base_url: str | None) -> ModelProviderSpec:
    """按 base_url 精确匹配目录厂商，未命中按协议回落。

    base_url 匹配优先于协议（qwen_video 行挂在 OpenAI 端点上时归 OpenAI
    而非自定义兼容）；两个目录条目共享同一 base_url（OpenAI 与 Whisper 同端点）
    时取声明顺序第一个。

    Args:
        protocol: 模型行协议。
        base_url: 模型行 Base URL（可为 None）。

    Returns:
        目录中的厂商规格（必然命中：协议回落表覆盖全部已知协议，
        真正未知的协议最终回落到 openai_compatible）。
    """
    if base_url:
        for spec in list_provider_specs():
            if spec.base_url and spec.base_url == base_url:
                return spec
    fallback_key = _PROTOCOL_FALLBACK_PROVIDER.get(protocol, "openai_compatible")
    return _SPEC_MAP[fallback_key]


async def _unique_instance_name(
    instance_repo: ModelInstanceRepository,
    user_id: int,
    provider: str,
    label: str,
) -> str:
    """生成同用户同厂商下未占用的实例名（label / label-2 / ...）。

    Args:
        instance_repo: 实例仓储（查名占用）。
        user_id: 用户 ID。
        provider: 厂商键。
        label: 首选名（厂商展示名或协议标签）。

    Returns:
        未被占用的实例名。
    """
    candidate = label
    for suffix in range(2, _MAX_NAME_TRIES + 1):
        if not await instance_repo.exists_name(user_id, provider, candidate):
            return candidate
        candidate = f"{label}-{suffix}"
    return candidate


async def backfill_inline_configs_to_instances(db: AsyncSession) -> tuple[int, int]:
    """执行存量内联凭据行 → 实例的回填。

    Args:
        db: 数据库会话（启动期独立会话）。

    Returns:
        (成功绑定的行数, 跳过的行数)。
    """
    result = await db.execute(
        select(UserModelConfig).where(UserModelConfig.instance_id.is_(None))
    )
    rows = list(result.scalars().all())
    if not rows:
        return (0, 0)

    instance_repo = ModelInstanceRepository(db)

    # 解密 + 分组：解密失败的行视为不可归组，保持内联可用
    groups: dict[tuple[int, str, str, str], list[UserModelConfig]] = {}
    skipped = 0
    for row in rows:
        try:
            plain_key = await decrypt_api_key_async(row.api_key) if row.api_key else ""
        except Exception as e:
            logger.warning(
                "回填跳过：模型行 api_key 解密失败，保持内联凭据",
                config_id=row.id,
                error=str(e),
            )
            skipped += 1
            continue
        group_key = (row.user_id, row.protocol, row.base_url or "", plain_key)
        groups.setdefault(group_key, []).append(row)

    bound = 0
    for (user_id, protocol, base_url, plain_key), group_rows in groups.items():
        try:
            spec = _match_provider(protocol, base_url or None)
            name = await _unique_instance_name(instance_repo, user_id, spec.provider, spec.label)
            encrypted_key = await encrypt_api_key_async(plain_key) if plain_key else None

            async with db.begin_nested():
                instance = UserModelInstance(
                    user_id=user_id,
                    provider=spec.provider,
                    protocol=protocol,
                    name=name,
                    base_url=base_url or None,
                    api_key=encrypted_key,
                    extra_config=None,
                )
                db.add(instance)
                await db.flush()
                for row in group_rows:
                    row.instance_id = instance.id
                    row.base_url = None
                    row.api_key = None
                await db.flush()

            bound += len(group_rows)
            logger.info(
                "回填：内联凭据组已绑定为实例",
                user_id=user_id,
                provider=spec.provider,
                instance_name=name,
                models=len(group_rows),
            )
        except Exception as e:
            # 组级失败（如并发启动撞唯一约束）：整组保持内联，下次启动重试
            logger.warning(
                "回填跳过：凭据组建实例失败，保持内联凭据",
                user_id=user_id,
                protocol=protocol,
                models=len(group_rows),
                error=str(e),
            )
            skipped += len(group_rows)

    logger.info(
        "模型配置实例化回填完成",
        bound=bound,
        skipped=skipped,
        total_rows=len(rows),
    )
    return (bound, skipped)
