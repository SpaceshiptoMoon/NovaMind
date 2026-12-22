"""知识空间模块依赖注入：提供当前用户、多租户会话与空间/知识库访问校验的 Depends 依赖。"""


# ========== 请求级缓存 ==========
import contextvars
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Depends, Path, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from novamind.core.auth import (
    get_current_user,
    get_current_user_media,
    get_current_user_optional,
    get_user_status_resolver,
)
from novamind.core.auth.exceptions import AuthenticationError
from novamind.core.database.database import get_db
from novamind.core.middleware.structured_logging import get_logger
from novamind.engines.rag import RetrievalEngine
from novamind.features.knowledge_space.exceptions import (
    KnowledgeBaseArchivedError,
    KnowledgeBaseNotFoundError,
    MemberNotFoundError,
    SpaceAccessDeniedError,
    SpaceNotFoundError,
)
from novamind.features.knowledge_space.models.knowledge_base import (
    KnowledgeBase,
    KnowledgeBaseStatus,
)
from novamind.features.knowledge_space.models.knowledge_space import (
    KnowledgeSpace,
    SpaceStatus,
    SpaceVisibility,
)
from novamind.features.knowledge_space.models.space_member import (
    MemberStatus,
    SpaceMember,
    SpaceRole,
)
from novamind.features.knowledge_space.repository.knowledge_base_repository import (
    KnowledgeBaseRepository,
)
from novamind.features.knowledge_space.repository.member_repository import MemberRepository
from novamind.features.knowledge_space.repository.space_repository import SpaceRepository
from novamind.features.knowledge_space.services.audit_service import AuditService
from novamind.features.knowledge_space.services.document_query_service import DocumentQueryService
from novamind.features.knowledge_space.services.document_task_service import DocumentTaskService
from novamind.features.knowledge_space.services.document_upload_service import DocumentUploadService
from novamind.features.knowledge_space.services.knowledge_base_service import KnowledgeBaseService
from novamind.features.knowledge_space.services.member_service import MemberService
from novamind.features.knowledge_space.services.search_service import SearchService
from novamind.features.knowledge_space.services.space_service import SpaceService
from novamind.features.user.models.user import User
from novamind.features.user.repository.user_repository import UserRepository
from novamind.features.user.services.model_config_service import ModelConfigService
from novamind.shared.storage.client_factory import (
    get_elasticsearch_client,
    get_minio_client,
)
from novamind.shared.utils.time_utils import now_china
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from novamind.features.knowledge_space.services.document_review_service import (
        DocumentReviewService,
    )
    from novamind.features.knowledge_space.services.global_search_service import (
        GlobalSearchService,
    )
    from novamind.features.knowledge_space.services.lifecycle_service import LifecycleService

# 使用 contextvars 实现请求级别的用户信息缓存
_request_user_cache: contextvars.ContextVar[dict[int, Any]] = contextvars.ContextVar(
    "request_user_cache", default=None
)


async def _get_cached_user(
    user_id: int,
    db: AsyncSession,
) -> User | None:
    """
    获取缓存的用户信息（请求级别）

    在同一请求中多次调用时，只查询一次数据库。
    """
    # 获取当前请求的缓存
    cache = _request_user_cache.get() or {}
    if user_id in cache:
        return cache[user_id]

    # 查询数据库
    user = await db.get(User, user_id)

    # 缓存结果
    new_cache = {**cache, user_id: user}
    _request_user_cache.set(new_cache)

    return user


# 成员与知识库的请求级缓存。只在 API 依赖层使用：这里的生命周期就是一次 HTTP
# 请求，对象与请求会话同生共死。不要下沉到 repository/service——那些层还会被
# 后台任务和长会话调用，在那里缓存会读到被其他进程改过的旧状态。
_request_member_cache: contextvars.ContextVar[dict[tuple[int, int], Any]] = (
    contextvars.ContextVar("request_member_cache", default=None)
)
_request_kb_cache: contextvars.ContextVar[dict[int, Any]] = contextvars.ContextVar(
    "request_kb_cache", default=None
)


async def _get_cached_member(
    space_id: int,
    user_id: int,
    db: AsyncSession,
) -> SpaceMember | None:
    """获取空间成员记录（请求级去重）。

    一个端点挂多个空间校验依赖时，同一成员关系只查一次。只缓存查到的成员：
    「不是成员」不缓存，避免同请求内加入空间后仍被判为非成员。
    """
    cache = _request_member_cache.get() or {}
    key = (space_id, user_id)
    if key in cache:
        return cache[key]

    member = await MemberRepository(db).get_by_space_and_user(space_id, user_id)
    if member is not None:
        _request_member_cache.set({**cache, key: member})
    return member


async def _get_cached_kb(kb_id: int, db: AsyncSession) -> KnowledgeBase | None:
    """获取知识库（请求级去重）。

    validate_kb_writable 内部复用 validate_kb_access，路由体内也常再校验一次；
    同一请求内同一知识库只查一次。只缓存查到的知识库。
    """
    cache = _request_kb_cache.get() or {}
    if kb_id in cache:
        return cache[kb_id]

    kb = await KnowledgeBaseRepository(db).get_by_id(kb_id)
    if kb is not None:
        _request_kb_cache.set({**cache, kb_id: kb})
    return kb


# ========== 基础服务依赖 ==========

async def get_space_service(db: AsyncSession = Depends(get_db)) -> SpaceService:
    """获取空间服务（使用单例客户端，注入模型配置服务）。

    Args:
        db: 请求级数据库会话（FastAPI Depends 注入）。

    Returns:
        装配完成的 SpaceService。
    """
    es_client = await get_elasticsearch_client()
    minio_client = await get_minio_client()
    model_config_service = ModelConfigService(db)
    return SpaceService(
        db,
        es_client=es_client,
        minio_client=minio_client,
        model_config_service=model_config_service,
    )


async def get_member_repository(db: AsyncSession = Depends(get_db)) -> MemberRepository:
    """装配成员仓储（列表端点批量填充访问上下文用）。

    Args:
        db: 请求级数据库会话（FastAPI Depends 注入）。

    Returns:
        MemberRepository 实例。
    """
    return MemberRepository(db)


async def get_member_service(db: AsyncSession = Depends(get_db)) -> MemberService:
    """装配成员服务（单例 ES/MinIO 客户端注入）。

    Args:
        db: 请求级数据库会话（FastAPI Depends 注入）。

    Returns:
        装配完成的 MemberService。
    """
    es_client = await get_elasticsearch_client()
    minio_client = await get_minio_client()
    return MemberService(db, es_client=es_client, minio_client=minio_client)


async def get_document_query_service(db: AsyncSession = Depends(get_db)) -> DocumentQueryService:
    """获取文档查询服务（使用单例 MinIO/ES 客户端，查询/下载/删除无需模型配置）。

    Args:
        db: 请求级数据库会话（FastAPI Depends 注入）。

    Returns:
        装配完成的 DocumentQueryService。
    """
    minio_client = await get_minio_client()
    es_client = await get_elasticsearch_client()
    return DocumentQueryService(
        session=db,
        minio_client=minio_client,
        es_client=es_client,
    )


async def get_document_upload_service(db: AsyncSession = Depends(get_db)) -> DocumentUploadService:
    """获取文档上传服务（使用单例 MinIO 客户端）。

    Args:
        db: 请求级数据库会话（FastAPI Depends 注入）。

    Returns:
        装配完成的 DocumentUploadService。
    """
    minio_client = await get_minio_client()
    return DocumentUploadService(session=db, minio_client=minio_client)


async def get_document_task_service(db: AsyncSession = Depends(get_db)) -> DocumentTaskService:
    """获取文档任务/批次服务（任务编排不触碰 MinIO/ES/模型配置）。

    Args:
        db: 请求级数据库会话（FastAPI Depends 注入）。

    Returns:
        装配完成的 DocumentTaskService。
    """
    return DocumentTaskService(session=db)


async def get_knowledge_base_service(db: AsyncSession = Depends(get_db)) -> KnowledgeBaseService:
    """获取知识库服务（使用单例客户端，注入模型配置端口）。

    Args:
        db: 请求级数据库会话（FastAPI Depends 注入）。

    Returns:
        装配完成的 KnowledgeBaseService。
    """
    es_client = await get_elasticsearch_client()
    minio_client = await get_minio_client()
    # 批次 5b：装配点注入 ModelConfigPort
    model_config_service = ModelConfigService(db)
    return KnowledgeBaseService(
        session=db,
        es_client=es_client,
        minio_client=minio_client,
        model_config_service=model_config_service,
    )


async def get_redis_cache():
    """获取检索缓存 RedisCache 实例（原 HostCachePort 惰性语义平移）。

    Redis 未装配/初始化失败时返回 None——引擎侧缓存读写 no-op 降级。
    """
    from novamind.shared.storage.client_factory import get_redis_client

    try:
        return await get_redis_client()
    except Exception:
        return None


# ========== 播放票据（H-03：作用域收窄的媒体播放凭证） ==========

# 票据 TTL：覆盖一次完整播放会话（含拖动进度条触发的多次 Range 子请求），
# 暴露面从 30 分钟全效 access token 收窄到 ≤2 分钟、绑定单文档、仅限 stream 端点
PLAYBACK_TICKET_TTL_SECONDS = 120
_PLAYBACK_TICKET_KEY_PREFIX = "playback_ticket:"


def playback_ticket_key(ticket: str) -> str:
    """构造播放票据的 Redis 键（签发与校验共用，防键格式漂移）。"""
    return f"{_PLAYBACK_TICKET_KEY_PREFIX}{ticket}"

# 媒体端点可选 Bearer 提取（auto_error=False：无 Authorization 头不报错）。
# 与 core.auth 的 _optional_security 同为 HTTPBearer 公共类实例；认证判定逻辑
# 单一来源仍是 core（get_current_user_media），这里只做头提取以便透传。
_playback_bearer = HTTPBearer(auto_error=False)


async def _resolve_playback_ticket_user(
    ticket: str,
    document_id: int,
    cache: Any,
) -> dict | None:
    """校验播放票据并返回绑定用户载荷；一切无效形态一律返回 None。

    失败方向安全：键不存在（过期/伪造）、值格式非法、绑定 document_id 与
    路径不一致、Redis 不可用（get 降级返回 None/读失败）一律 None → 拒绝。

    Args:
        ticket: 票据原值（查询串 ?ticket=）。
        document_id: 路径上的文档 ID，用于核对票据绑定。
        cache: RedisCache 实例（可为 None）。

    Returns:
        ``{"id": user_id}`` 载荷；票据无效时 None。
    """
    if cache is None:
        return None
    try:
        raw = await cache.get(playback_ticket_key(ticket))
    except Exception:
        return None
    if not isinstance(raw, str):
        return None
    user_id_text, sep, document_id_text = raw.partition(":")
    if not sep or not user_id_text.isdigit() or not document_id_text.isdigit():
        return None
    if int(document_id_text) != int(document_id):
        return None
    return {"id": int(user_id_text)}


async def get_playback_stream_user(
    request: Request,
    space_id: Annotated[int, Path(gt=0)],
    kb_id: Annotated[int, Path(gt=0)],
    document_id: Annotated[int, Path(gt=0)],
    ticket: Annotated[str | None, Query(description="播放票据（playback-ticket 端点签发）")] = None,
    token: Annotated[str | None, Query(description="媒体标签兼容 access token（过渡期回落）")] = None,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_playback_bearer)
    ] = None,
    resolver=Depends(get_user_status_resolver),
    cache=Depends(get_redis_cache),
) -> dict:
    """stream 端点认证依赖：播放票据优先，无票据回落媒体鉴权（头 / ?token=）。

    票据路径不碰 JWT——票据是签发时经全量校验后的作用域收窄凭证，运行时
    只核验 Redis 键存在与 document 绑定一致；其余路径透传
    ``get_current_user_media``（Authorization 头优先，?token= 兜底）。

    Raises:
        AuthenticationError: 票据无效/过期/绑定不一致，或缺媒体凭证。
    """
    if ticket:
        user = await _resolve_playback_ticket_user(ticket, document_id, cache)
        if user is None:
            raise AuthenticationError("播放票据无效或已过期")
        # 供限流键使用（语义同 get_current_user）
        request.state.user_id = user["id"]
        return user
    return await get_current_user_media(
        request, token=token, credentials=credentials, resolver=resolver,
    )


async def get_search_service(db: AsyncSession = Depends(get_db)) -> SearchService:
    """获取检索服务（装配单一入口，注入检索引擎与 Redis 缓存）。

    返回带运营埋点的子类：检索页是用户触发的检索消费方，
    query 事件进 kb-ops 事件账本（返回类型仍是父类，调用方无感）。

    Args:
        db: 请求级数据库会话（FastAPI Depends 注入）。

    Returns:
        装配完成的 InstrumentedSearchService；Redis 未装配时缓存降级 no-op。
    """
    from novamind.features.knowledge_space.services.search_factory import (
        build_search_service,
    )

    es_client = await get_elasticsearch_client()
    # 装配点构造 RetrievalEngine + RedisCache 注入（惰性单例，未装配时 None 降级）
    retrieval_engine = RetrievalEngine(
        es_client,
        get_logger("novamind.features.knowledge_space.services.search_service"),
        cache_port=await get_redis_cache(),
    )
    return await build_search_service(
        db,
        es_client=es_client,
        instrumented=True,
        retrieval_engine=retrieval_engine,
    )


async def get_global_search_service(
    db: AsyncSession = Depends(get_db),
) -> "GlobalSearchService":
    """获取跨空间全局检索服务。

    装配与 get_search_service 同源（ES 客户端单例 + 检索引擎含 Redis 缓存），
    仅服务类不同；不套 Instrumented 埋点——其包装只对 search() 入口有意义，
    全局检索走 global_search() 编排入口，审计由路由层逐空间落账。

    Args:
        db: 请求级数据库会话（FastAPI Depends 注入）。

    Returns:
        装配完成的 GlobalSearchService。
    """
    from novamind.features.knowledge_space.services.global_search_service import (
        GlobalSearchService,
    )
    from novamind.features.knowledge_space.services.search_factory import (
        build_search_service,
    )

    es_client = await get_elasticsearch_client()
    retrieval_engine = RetrievalEngine(
        es_client,
        get_logger("novamind.features.knowledge_space.services.search_service"),
        cache_port=await get_redis_cache(),
    )
    return await build_search_service(
        db,
        es_client=es_client,
        instrumented=False,
        retrieval_engine=retrieval_engine,
        service_cls=GlobalSearchService,
    )


async def get_document_review_service(
    db: AsyncSession = Depends(get_db),
) -> "DocumentReviewService":
    """装配文档复审服务（确认复审/设置周期——运营飞轮复审环写入口）。"""
    from novamind.features.knowledge_space.services.document_review_service import (
        DocumentReviewService,
    )

    return DocumentReviewService(db)


async def get_lifecycle_service(db: AsyncSession = Depends(get_db)) -> "LifecycleService":
    """装配文档生命周期服务（归档/恢复手动动作，supersede 走建议队列单一入口）。"""
    from novamind.features.knowledge_space.services.lifecycle_service import LifecycleService

    return LifecycleService(db)


async def get_audit_service(db: AsyncSession = Depends(get_db)) -> AuditService:
    """装配审计服务（独立 DB 会话）。

    Args:
        db: 请求级数据库会话（FastAPI Depends 注入）。

    Returns:
        装配完成的 AuditService。
    """
    return AuditService(db)


async def get_user_repository(db: AsyncSession = Depends(get_db)) -> UserRepository:
    """装配用户仓储（R2 防环：跨 feature 直查 user models 用）。

    Args:
        db: 请求级数据库会话（FastAPI Depends 注入）。

    Returns:
        绑定该会话的 UserRepository。
    """
    return UserRepository(db)


async def get_kb_repository(db: AsyncSession = Depends(get_db)) -> KnowledgeBaseRepository:
    """装配知识库仓储（同一请求内复用 DB 会话）。

    Args:
        db: 请求级数据库会话（FastAPI Depends 注入）。

    Returns:
        绑定该会话的 KnowledgeBaseRepository。
    """
    return KnowledgeBaseRepository(db)


# ========== 用户上下文依赖 ==========

async def get_current_user_id(
    current_user: dict = Depends(get_current_user),
) -> int:
    """获取当前用户 ID。

    Args:
        current_user: get_current_user 解析出的用户载荷字典。

    Returns:
        当前用户 ID。
    """
    return current_user["id"]


async def get_optional_current_user_id(
    current_user: dict | None = Depends(get_current_user_optional),
) -> int | None:
    """
    可选认证：匿名返回 None；携带有效 token 返回 user_id。

    用于公开端点（如公开空间列表）：允许匿名访问，同时识别已登录用户。
    """
    return current_user["id"] if current_user is not None else None


# ========== 空间访问统一判定（单一可读性谓词） ==========

@dataclass
class SpaceAccessContext:
    """空间访问判定结果（全站唯一出口：路由闸门/检索范围/前端摘要同源）。

    Attributes:
        can_read: 是否可读空间内容（一切读端点的唯一准入依据）。
        is_member: 是否为 ACTIVE 成员（含系统管理员虚拟成员）。
        effective_role: 生效空间角色；非成员为 None。
    """

    can_read: bool
    is_member: bool
    effective_role: SpaceRole | None


def _context_from_member(member: SpaceMember | None) -> SpaceAccessContext:
    """由成员行构建访问上下文（None 或非 ACTIVE 一律视为不可读非成员）。"""
    if member is not None and member.is_active():
        return SpaceAccessContext(
            can_read=True, is_member=True, effective_role=SpaceRole(member.role)
        )
    return SpaceAccessContext(can_read=False, is_member=False, effective_role=None)


async def resolve_space_access(
    space: KnowledgeSpace,
    user_id: int,
    db: AsyncSession,
) -> SpaceAccessContext:
    """空间访问唯一判定出口：可读 = ACTIVE 成员 ∨ 系统管理员 ∨ TEAM/PUBLIC 可见性。

    可见性只管读、写权限永远来自成员角色——本函数是全站读判定的单一谓词，
    读闸门（validate_space_access）、可访问空间集合（全局检索/MCP/空间搜索）
    与下发前端的 AccessContext 摘要全部由此派生，不得出现第二实现。

    前提：space 已由调用方查得且通过存在性/软删/ACTIVE 检查；匿名请求不进入
    本函数（所有消费端点均先经 get_current_user_id 强制登录，TEAM/PUBLIC 的
    "登录可读" 由该前提天然保证）。

    Args:
        space: 已加载的空间 ORM 对象。
        user_id: 已认证用户 ID。
        db: 数据库会话。

    Returns:
        SpaceAccessContext（can_read / is_member / effective_role）。
    """
    member = await _get_cached_member(space.id, user_id, db)
    context = _context_from_member(member)
    if context.can_read:
        return context

    # 系统管理员：虚拟 ADMIN 成员（不落库），与 ensure_space_member 语义一致
    user = await _get_cached_user(user_id, db)
    if user is not None and user.is_admin:
        return SpaceAccessContext(
            can_read=True, is_member=True, effective_role=SpaceRole.ADMIN
        )

    # 可见性声明：TEAM/PUBLIC 对登录用户开放读；差异仅在曝光面
    # （TEAM 不进公开目录与搜索曝光，PUBLIC 进）
    if space.visibility in (SpaceVisibility.TEAM, SpaceVisibility.PUBLIC):
        return SpaceAccessContext(can_read=True, is_member=False, effective_role=None)

    return context


async def validate_space_access(
    space_id: int,
    user_id: int = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> tuple:
    """读闸门：验证用户对空间的读访问（全站唯一读准入，判定委托 resolve_space_access）。

    ACTIVE 成员 ∨ 系统管理员 ∨ TEAM/PUBLIC 可见性放行；PRIVATE 非成员拒绝。
    非成员（可见性放行）返回 member=None，路由层可据此做访客降级。

    Returns:
        (space, member) 元组，member 可为 None。

    Raises:
        SpaceNotFoundError: 空间不存在/已软删/已归档
        SpaceAccessDeniedError: 无读权限（PRIVATE 且非成员且非管理员）
    """
    space_repo = SpaceRepository(db)

    # 获取空间
    space = await space_repo.get_by_id(space_id)
    if not space:
        raise SpaceNotFoundError(space_id)

    # 检查空间是否已被软删除
    if space.is_deleted():
        raise SpaceNotFoundError(space_id)

    # 检查空间状态（归档空间不允许访问）
    if space.status != SpaceStatus.ACTIVE:
        raise SpaceNotFoundError(space_id)

    context = await resolve_space_access(space, user_id, db)
    if not context.can_read:
        raise SpaceAccessDeniedError(space_id, user_id)

    member = await _get_cached_member(space_id, user_id, db)
    return space, member


async def ensure_space_member(
    space_id: int,
    user_id: int,
    db: AsyncSession,
) -> SpaceMember:
    """校验 user_id 是空间成员并返回成员记录（路由体内复用的共享主体）。

    与 :func:`validate_space_member` 同语义；拆出显式 user_id 入参，供
    query-token 兼容端点（媒体流）在路由体内用 ``get_current_user_media``
    解析出的用户做成员校验——那类端点不能挂 header-only 依赖，否则
    ``<video>`` 等无 Authorization 头的子请求会在成员校验处被 401。

    Args:
        space_id: 空间 ID。
        user_id: 已认证用户 ID。
        db: 数据库会话。

    Returns:
        成员记录。

    Raises:
        SpaceNotFoundError: 空间不存在/已删除/已归档。
        MemberNotFoundError: 不是成员。
    """
    space_repo = SpaceRepository(db)

    # 获取空间
    space = await space_repo.get_by_id(space_id)
    if not space:
        raise SpaceNotFoundError(space_id)

    # 检查空间是否已被软删除
    if space.is_deleted():
        raise SpaceNotFoundError(space_id)

    # 检查空间状态（归档空间不允许访问）
    if space.status != SpaceStatus.ACTIVE:
        raise SpaceNotFoundError(space_id)

    # 系统管理员自动拥有所有空间的成员权限 - 使用请求级缓存
    user = await _get_cached_user(user_id, db)
    if user and user.is_admin:
        member = await _get_cached_member(space_id, user_id, db)
        if member is None:
            # 构造虚拟管理员成员（不持久化，仅供权限判断）。created_at/updated_at
            # 必须显式赋值：未持久化的实例不会触发列默认值，保持 None 会让
            # MemberResponse.model_validate（created_at 为必填 datetime）在
            # GET /members/me 处抛 ValidationError 裸 500（D-14）。
            member = SpaceMember(
                id=0,
                space_id=space_id,
                user_id=user_id,
                role=SpaceRole.ADMIN,
                status=MemberStatus.ACTIVE,
                joined_at=now_china(),
                created_at=now_china(),
                updated_at=now_china(),
            )
        return member

    # 检查成员
    member = await _get_cached_member(space_id, user_id, db)
    if not member:
        raise MemberNotFoundError(space_id, user_id)

    return member


async def validate_space_member(
    space_id: int,
    user_id: int = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> SpaceMember:
    """验证用户是空间成员（依赖注入入口，主体见 :func:`ensure_space_member`）。"""
    return await ensure_space_member(space_id, user_id, db)


async def ensure_space_read(
    space_id: int,
    user_id: int,
    db: AsyncSession,
) -> SpaceAccessContext:
    """校验 user_id 可读空间并返回访问上下文（读闸门的路由体内复用主体）。

    与 :func:`ensure_space_member` 对应的读侧形态：供 query-token 兼容端点
    （媒体流不能挂 header-only 依赖）与 MCP/服务层显式传 user_id 使用，
    判定委托 :func:`resolve_space_access`（成员 ∨ 管理员 ∨ TEAM/PUBLIC）。

    Args:
        space_id: 空间 ID。
        user_id: 已认证用户 ID。
        db: 数据库会话。

    Returns:
        SpaceAccessContext（can_read 恒为 True）。

    Raises:
        SpaceNotFoundError: 空间不存在/已软删/已归档。
        SpaceAccessDeniedError: 无读权限（PRIVATE 且非成员非管理员）。
    """
    space_repo = SpaceRepository(db)
    space = await space_repo.get_by_id(space_id)
    if not space or space.is_deleted() or space.status != SpaceStatus.ACTIVE:
        raise SpaceNotFoundError(space_id)
    context = await resolve_space_access(space, user_id, db)
    if not context.can_read:
        raise SpaceAccessDeniedError(space_id, user_id)
    return context


async def validate_space_admin(
    space_id: int,
    user_id: int = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> SpaceMember:
    """
    验证用户是空间管理员

    使用 SpaceMember.role 枚举字段判断权限。
    系统管理员（is_admin=true）自动拥有所有空间的管理员权限。

    Args:
        space_id: 空间 ID
        user_id: 用户 ID
        db: 数据库会话

    Returns:
        成员记录

    Raises:
        SpaceNotFoundError: 空间不存在
        SpaceAccessDeniedError: 不是管理员
    """
    member = await validate_space_member(space_id, user_id, db)

    # 系统管理员直接放行（使用请求级缓存）
    user = await _get_cached_user(user_id, db)
    if user and user.is_admin:
        return member

    # 基于 SpaceRole 枚举的权限检查
    if member and member.is_admin():
        return member

    raise SpaceAccessDeniedError(space_id, user_id, "需要管理员权限")


async def validate_space_editor(
    space_id: int,
    user_id: int = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> SpaceMember:
    """
    验证用户是空间编辑者或更高权限

    系统管理员（is_admin=true）自动拥有编辑者权限。

    Args:
        space_id: 空间 ID
        user_id: 用户 ID
        db: 数据库会话

    Returns:
        成员记录

    Raises:
        SpaceNotFoundError: 空间不存在
        SpaceAccessDeniedError: 不是编辑者或更高权限
    """
    member = await validate_space_member(space_id, user_id, db)

    # 系统管理员直接放行（使用请求级缓存）
    user = await _get_cached_user(user_id, db)
    if user and user.is_admin:
        return member

    if member and member.is_editor_or_above():
        return member

    raise SpaceAccessDeniedError(space_id, user_id, "需要编辑者或更高权限")


# ========== 知识库访问验证 ==========

async def validate_kb_access(
    kb_id: int,
    space_id: int,
    db: AsyncSession,
) -> KnowledgeBase:
    """
    验证知识库访问权限

    注意：此函数设计为可同时用于依赖注入和直接调用。
    依赖注入场景：使用 Depends 包装
    直接调用场景：传入 db 参数

    Args:
        kb_id: 知识库 ID
        space_id: 空间 ID
        db: 数据库会话（必须传入，不使用 Depends 默认值）

    Returns:
        知识库实例

    Raises:
        KnowledgeBaseNotFoundError: 知识库不存在
    """
    kb = await _get_cached_kb(kb_id, db)

    if not kb:
        raise KnowledgeBaseNotFoundError(kb_id)

    # 验证空间归属
    if kb.space_id != space_id:
        raise KnowledgeBaseNotFoundError(kb_id)

    # 验证知识库状态（仅拒绝已删除的，归档知识库允许读取）
    if kb.status == KnowledgeBaseStatus.DELETED:
        raise KnowledgeBaseNotFoundError(kb_id)

    return kb


async def validate_kb_writable(
    kb_id: Annotated[int, ...],
    space_id: Annotated[int, ...],
    db: AsyncSession = Depends(get_db),
) -> KnowledgeBase:
    """
    验证知识库可写（创建/更新/删除操作）

    在 validate_kb_access 基础上额外检查是否已归档。
    归档的知识库禁止写操作，需先激活。

    Raises:
        KnowledgeBaseNotFoundError: 知识库不存在或已删除
        KnowledgeBaseArchivedError: 知识库已归档
    """
    kb = await validate_kb_access(kb_id, space_id, db)

    if kb.status == KnowledgeBaseStatus.ARCHIVED:
        raise KnowledgeBaseArchivedError(kb_id)

    return kb
