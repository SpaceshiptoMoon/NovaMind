"""用户模块启动装配：feature 注册、异常映射与预置角色初始化。"""
from novamind.core.authorization.permission_codes import PRESET_ROLE_PERMISSIONS, SystemPermission
from novamind.core.database.database import get_db_session
from novamind.core.middleware.structured_logging import get_logger
from novamind.core.security.config_validator import TEMPLATE_PLACEHOLDER_VALUES
from novamind.features.user.models.role import Permission, Role, RolePermission
from novamind.features.user.models.user import UserStatus
from novamind.features.user.repository.user_repository import UserRepository
from novamind.features.user.schemas.user_schema import UserUpdate
from novamind.features.user.services.auth_service import AuthService
from novamind.features.user.services.user_service import UserService
from novamind.setting.yaml_config import get_config

logger = get_logger(__name__)


def _is_missing_column_error(exc: Exception) -> bool:
    """判断异常是否为「列不存在」（幂等 DDL 探测的预期分支，按方言消息识别）。

    列不存在时各方言报错：SQLite ``no such column``、MySQL ``Unknown column``
    (1054)、PostgreSQL ``does not exist`` (42703)。其余异常（连接故障等）返回
    False，由调用方补 warning 留痕——既有「不阻断启动、幂等重试」设计保留。
    """
    msg = str(exc).lower()
    return (
        "no such column" in msg
        or "unknown column" in msg
        or "does not exist" in msg and "column" in msg
    )


async def create_admin_user() -> None:
    """在应用启动时创建默认管理员账户"""
    # 从 YAML 配置读取管理员信息
    config = get_config()
    admin_config = config.admin

    # 检查是否需要创建管理员账户
    if not admin_config.create_on_startup:
        logger.info("跳过创建管理员账户（配置设置）")
        return

    # 占位密码守卫（M-05）：照模板部署时 ADMIN_PASSWORD 是仓库公开值，
    # 以它创建/重置管理员等同公开凭据，必须拒绝（fail-fast 阻断启动）
    admin_password = admin_config.password or ""
    if not admin_password or admin_password in TEMPLATE_PLACEHOLDER_VALUES:
        raise ValueError(
            "ADMIN_PASSWORD 为空或为模板占位值，拒绝以公开密码创建/重置管理员；"
            "请在仓库根 .env 设置强密码（8-30 位，含大小写字母/数字/特殊字符）"
        )

    try:
        async with get_db_session() as db:
            user_repo = UserRepository(db)
            user_service = UserService(user_repo)

            # 检查管理员是否已存在
            existing_admin = await user_service.get_user_by_username(
                admin_config.username
            )
            if existing_admin:
                # 已删除的用户不能被恢复
                if existing_admin.status == UserStatus.DELETED:
                    logger.warning("管理员账户已被删除，跳过创建", username=admin_config.username)
                    return
                # 检查是否需要重置密码
                if admin_config.reset_password_if_exists:
                    # 仅重置管理员密码，不改角色（首次创建时 role 已绑 admin）
                    admin_user_update = UserUpdate(
                        password=admin_config.password,
                    )
                    await user_service.update_user(
                        user_id=existing_admin.id,
                        user_update=admin_user_update,
                        allow_super_admin_reset=True,  # YAML 授权通道，不受超管保护拦截
                    )
                    # 重置密码后走统一会话吊销入口撤销所有已有会话（含 refresh）
                    await AuthService.revoke_all_user_sessions(existing_admin.id)
                    logger.info("管理员账户密码已重置并清除旧会话", username=admin_config.username)
                    logger.warning("管理员邮箱", email=admin_config.email)
                    logger.warning("请及时修改默认管理员密码！")
                else:
                    logger.info("管理员账户已存在", username=admin_config.username)
                # 幂等置位最高管理员标记（三级模型：超管 = YAML 配置的初始账号）
                from novamind.features.user.models.user import User as UserModel
                from sqlalchemy import update as sa_update
                async with db.begin_nested():
                    await db.execute(
                        sa_update(UserModel)
                        .where(UserModel.username == admin_config.username)
                        .where(UserModel.is_super_admin.is_(False))
                        .values(is_super_admin=True)
                    )
                return

            # 创建管理员账户（保留调用以触发建库副作用；返回值未使用）
            await user_service.create_user(
                username=admin_config.username,
                email=admin_config.email,
                password=admin_config.password,
                phone=admin_config.phone,
                role_code="admin",
            )
            # 新建后置位最高管理员标记
            from novamind.features.user.models.user import User as UserModel
            from sqlalchemy import update as sa_update
            async with db.begin_nested():
                await db.execute(
                    sa_update(UserModel)
                    .where(UserModel.username == admin_config.username)
                    .values(is_super_admin=True)
                )

            logger.info("管理员账户创建成功", username=admin_config.username)
            logger.info("管理员邮箱", email=admin_config.email)
            logger.warning("首次启动后请及时修改默认管理员密码！")
            logger.warning("生产环境中请修改默认管理员账户信息")

    except Exception as e:
        logger.error("创建管理员账户失败", error=str(e))
        raise


async def _init_rbac_seed(db) -> None:
    """幂等创建预置角色/权限/映射。"""
    from sqlalchemy import func, select

    is_sqlite = db.bind.dialect.name == "sqlite"

    async def _next_id(model_cls):
        """SQLite 下 BigInteger autoincrement 不工作，手动分配自增 ID。"""
        if not is_sqlite:
            return None
        max_id = (await db.execute(select(func.max(model_cls.id)))).scalar()
        return (max_id or 0) + 1

    # 1. 权限项
    existing_perm_codes = set((await db.execute(select(Permission.code))).scalars().all())
    for code in SystemPermission.ALL:
        if code not in existing_perm_codes:
            perm = Permission(code=code, name=_PERM_META[code]["name"], module=_PERM_META[code]["module"])
            perm_id = await _next_id(Permission)
            if perm_id is not None:
                perm.id = perm_id
            db.add(perm)
    await db.flush()

    # 2. 预置角色（三级全局模型：admin 授权管理员 / viewer 普通用户；最高管理员由 is_super_admin 标记区分）
    existing_role_codes = set((await db.execute(select(Role.code))).scalars().all())
    for code in ("admin", "viewer"):
        if code not in existing_role_codes:
            role = Role(code=code, name=_ROLE_NAMES[code], is_system=True)
            role_id = await _next_id(Role)
            if role_id is not None:
                role.id = role_id
            db.add(role)
    await db.flush()

    # 3. 角色权限映射（仅对系统预置角色按 PRESET 配置，已存在的映射不重复加）
    roles = {r.code: r for r in (await db.execute(select(Role))).scalars().all()}
    perms = {p.code: p for p in (await db.execute(select(Permission))).scalars().all()}
    for role_code, perm_codes in PRESET_ROLE_PERMISSIONS.items():
        role = roles[role_code]
        existing = set((await db.execute(
            select(RolePermission.permission_id).where(RolePermission.role_id == role.id)
        )).scalars().all())
        for pc in perm_codes:
            if perms[pc].id not in existing:
                db.add(RolePermission(role_id=role.id, permission_id=perms[pc].id))
    await db.flush()


_PERM_META = {
    "user.manage": {"name": "用户管理", "module": "user"},
    "role.manage": {"name": "角色管理", "module": "user"},
}

_ROLE_NAMES = {"admin": "管理员", "viewer": "普通用户"}


async def _deprecate_editor_role(db) -> None:
    """废弃 editor 角色并迁移存量用户到 viewer（三级全局模型下无位置）。幂等。

    顺序：editor 用户重绑 viewer → 删 role_permissions 映射 → 删 editor 角色。
    editor 不存在则直接返回（新库或已迁移）。
    """
    from novamind.features.user.models.user import User as UserModel
    from sqlalchemy import delete, select
    from sqlalchemy import update as sa_update

    editor = (await db.execute(select(Role).where(Role.code == "editor"))).scalar_one_or_none()
    if editor is None:
        return

    viewer = (await db.execute(select(Role).where(Role.code == "viewer"))).scalar_one_or_none()
    if viewer is None:
        return

    moved = (
        await db.execute(
            sa_update(UserModel).where(UserModel.role_id == editor.id).values(role_id=viewer.id)
        )
    ).rowcount
    async with db.begin_nested():
        await db.execute(delete(RolePermission).where(RolePermission.role_id == editor.id))
        # core delete 后 ORM 关系快照已过期：先 expire 再删角色，
        # 否则单元工作按旧快照发 DELETE 清 role_permissions 映射，
        # 匹配 0 行抛 StaleDataError（MySQL 实测）
        db.expire(editor)
        await db.delete(editor)
    await db.flush()
    if moved:
        logger.info("editor 角色已废弃，存量用户迁移至 viewer", moved=moved)


async def _migrate_is_admin_to_role(db) -> None:
    """迁移现有用户：原 is_admin=True→admin，False→viewer。幂等。
    在删 is_admin 列前调用（若列已删则跳过）。"""
    from sqlalchemy import select, text

    # 检测 is_admin 列是否存在（旧库迁移场景）
    has_col = False
    try:
        await db.execute(text("SELECT is_admin FROM users LIMIT 1"))
        has_col = True
    except Exception as e:
        # 列不存在是幂等探测的预期分支（新库/已迁移），静默跳过；其余异常按
        # 既有设计不阻断启动，但必须留痕——下次启动幂等重试（N-12）
        if not _is_missing_column_error(e):
            logger.warning(
                "is_admin 列存在性探测失败（按列缺失跳过迁移，不阻断启动，下次启动重试）",
                error=str(e),
            )
        has_col = False

    if not has_col:
        return  # 新库或已迁移

    admin_role = (await db.execute(select(Role).where(Role.code == "admin"))).scalar_one_or_none()
    viewer_role = (await db.execute(select(Role).where(Role.code == "viewer"))).scalar_one_or_none()
    if not admin_role or not viewer_role:
        return

    # is_admin=True 且 role_id 为空 → 绑 admin；其余未绑 → 绑 viewer
    # 使用 IS TRUE 兼容 PostgreSQL boolean 与 SQLite；role_id 使用 bindparam 防止注入。
    await db.execute(
        text("UPDATE users SET role_id = :admin_id WHERE is_admin IS TRUE AND role_id IS NULL"),
        {"admin_id": admin_role.id},
    )
    await db.execute(
        text("UPDATE users SET role_id = :viewer_id WHERE role_id IS NULL"),
        {"viewer_id": viewer_role.id},
    )
    await db.flush()


async def _drop_legacy_is_admin_column(db) -> None:
    """幂等删除 users.is_admin 遗留列（新库或已删则跳过）。"""
    from sqlalchemy import text

    try:
        await db.execute(text("SELECT is_admin FROM users LIMIT 1"))
    except Exception as e:
        # 列不存在是幂等探测的预期分支（新库/已迁移），静默跳过；其余异常按
        # 既有设计不阻断启动，但必须留痕——下次启动幂等重试（N-12）
        if not _is_missing_column_error(e):
            logger.warning(
                "users.is_admin 列存在性探测失败（按列缺失跳过删除，不阻断启动，下次启动重试）",
                error=str(e),
            )
        return  # 列已不存在（或探测失败按缺失语义跳过）

    try:
        await db.execute(text("ALTER TABLE users DROP COLUMN is_admin"))
        await db.flush()
        logger.info("schema 迁移：删除遗留列 users.is_admin")
    except Exception as e:
        logger.warning("删除 users.is_admin 列失败", error=str(e))


async def init_user_components() -> None:
    """初始化用户模块：RBAC 预置 seed、editor 废弃迁移、is_admin→role 迁移、删遗留列、协议改名迁移、本地 ASR 档位供给、实例层单表化迁移、默认管理员账户。"""
    async with get_db_session() as db:
        await _init_rbac_seed(db)
        await _deprecate_editor_role(db)
        await _migrate_is_admin_to_role(db)
        await _drop_legacy_is_admin_column(db)
        await _migrate_legacy_protocol_values(db)
        await _migrate_instance_credentials_to_inline(db)
        await _sync_local_whisper_models(db)
    await create_admin_user()


# 协议改名迁移表：(模型类型键, 旧协议值, 新协议值, 说明)。
# 只精确命中 (model_type, protocol) 组合，天然幂等；新值与
# shared/ai_models 各工厂注册表键、厂商目录 type_protocols 对齐。
_PROTOCOL_VALUE_RENAMES: tuple[tuple[str, str, str, str], ...] = (
    # rerank 的 /rerank schema 由 Cohere 定义（行业事实标准），对齐 schema 定义者
    ("rerank", "openai", "cohere", "对齐 /rerank schema 定义者 Cohere"),
    # vlm 视频输入格式由 Qwen 定义（OpenAI 兼容线上的非标扩展），名字归位定义者
    ("vlm_image", "openai_video", "qwen_video", "对齐视频扩展定义者 Qwen"),
)

# 类型重分类表：(旧类型键, 协议值, 新类型键, 说明)。
# vlm 按模态拆分后，存量"VLM+视频协议"行归入视频池；其余 4 号行语义收窄为
# 图片池（编号 4 保留，零写入）。必须在协议改名之后执行（旧 openai_video 行
# 先改名 qwen_video 才能被命中）。
_TYPE_RECLASSIFICATIONS: tuple[tuple[str, str, str, str], ...] = (
    ("vlm_image", "qwen_video", "vlm_video", "vlm 按模态拆分：视频协议行归视频池"),
)


async def _sync_local_whisper_models(db) -> None:
    """公用本地 ASR 档位供给：为全部用户补齐本地模型行（幂等，谁都可读可调）。

    本地档位是基础设施供给：由 YAML/部署决定并下载，此处仅负责把已下载档位
    注册为每个用户的模型行。注册/建用户入口也会即时供给新用户。
    """
    from novamind.features.user.models.user import User as UserModel
    from novamind.features.user.services.model_config_service import ModelConfigService
    from sqlalchemy import select

    user_ids = (await db.execute(select(UserModel.id))).scalars().all()
    if not user_ids:
        logger.info("公用本地模型供给跳过：系统中暂无用户")
        return

    mcs = ModelConfigService(db)
    total = 0
    for uid in user_ids:
        total += await mcs.provision_local_whisper_models(uid)
    if total:
        logger.info(
            "公用本地模型供给完成",
            users=len(user_ids),
            created=total,
        )


async def _migrate_legacy_protocol_values(db) -> None:
    """存量模型行协议改名 + 类型重分类（幂等数据迁移，全部命中零行时零写入）。"""
    from novamind.features.user.repository.model_config_repository import (
        MODEL_TYPE_MAP,
    )
    from sqlalchemy import text

    for type_key, old_value, new_value, reason in _PROTOCOL_VALUE_RENAMES:
        model_type = MODEL_TYPE_MAP[type_key].value
        result = await db.execute(
            text(
                "UPDATE user_model_configs SET protocol = :new_v "
                "WHERE model_type = :t AND protocol = :old_v"
            ),
            {"new_v": new_value, "t": model_type, "old_v": old_value},
        )
        await db.flush()
        if result.rowcount:
            logger.info(
                "协议迁移：存量模型行协议改名",
                model_type=type_key,
                old=old_value,
                new=new_value,
                renamed=result.rowcount,
                reason=reason,
            )

    for old_type_key, protocol_value, new_type_key, reason in _TYPE_RECLASSIFICATIONS:
        old_type = MODEL_TYPE_MAP[old_type_key].value
        new_type = MODEL_TYPE_MAP[new_type_key].value
        result = await db.execute(
            text(
                "UPDATE user_model_configs SET model_type = :new_t "
                "WHERE model_type = :old_t AND protocol = :p"
            ),
            {"new_t": new_type, "old_t": old_type, "p": protocol_value},
        )
        await db.flush()
        if result.rowcount:
            logger.info(
                "类型迁移：存量模型行按模态重分类",
                old_type=old_type_key,
                new_type=new_type_key,
                protocol=protocol_value,
                renamed=result.rowcount,
                reason=reason,
            )


async def _migrate_instance_credentials_to_inline(db) -> None:
    """实例层单表化迁移（2026-12-18，幂等）。

    把 `user_model_instances` 的 base_url/api_key（密文原样拷贝，加密格式一致）
    回写到其绑定的 `user_model_configs` 行，instance_id 置空后删列、删实例表。
    失败不阻断启动（行保持实例绑定形态，下次启动重试）。
    """
    from sqlalchemy import text

    # 新库无实例表：UPDATE...JOIN 报 1146 表不存在，即视为迁移完成
    try:
        result = await db.execute(text(
            "UPDATE user_model_configs mc "
            "JOIN user_model_instances i ON mc.instance_id = i.id "
            "SET mc.base_url = i.base_url, mc.api_key = i.api_key, "
            "mc.instance_id = NULL WHERE mc.instance_id IS NOT NULL"
        ))
    except Exception as e:
        if "1146" in str(e) or "doesn't exist" in str(e):
            return
        logger.warning("实例层单表化迁移失败（下次启动重试）", error=str(e))
        return
    migrated = result.rowcount

    # 删列/删表：列或索引可能已不存在，逐条容忍 1090/1091
    for ddl in (
        "ALTER TABLE user_model_configs DROP INDEX ix_user_model_configs_instance_id",
        "ALTER TABLE user_model_configs DROP COLUMN instance_id",
        "DROP TABLE user_model_instances",
    ):
        try:
            await db.execute(text(ddl))
        except Exception:
            pass

    await db.commit()
    logger.info(
        "实例层单表化迁移完成：实例凭据已回写模型行并删除实例表",
        migrated_rows=migrated,
    )
