"""文档管理路由：上传/列表/详情/下载/删除等操作。

路由前缀 /api/v1/spaces/{space_id}/knowledge-bases（另含空间级扁平路由）。
"""
import asyncio
import mimetypes
import os
import secrets
from datetime import datetime
from pathlib import Path as FilePath
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, File, Path, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from novamind.core.database.database import get_db
from novamind.core.middleware.rate_limit import RateLimits, get_limiter
from novamind.features.knowledge_ops.services.ops_action_service import OpsActionService
from novamind.features.knowledge_space.api.dependencies import (
    PLAYBACK_TICKET_TTL_SECONDS,
    ensure_space_member,
    ensure_space_read,
    get_audit_service,
    get_current_user_id,
    get_document_query_service,
    get_document_review_service,
    get_document_task_service,
    get_document_upload_service,
    get_lifecycle_service,
    get_playback_stream_user,
    get_redis_cache,
    playback_ticket_key,
    validate_kb_access,
    validate_kb_writable,
    validate_space_access,
    validate_space_editor,
    validate_space_member,
)
from novamind.features.knowledge_space.exceptions import (
    ChunkUploadChecksumMismatchError,
    ChunkUploadConflictError,
    ChunkUploadSessionError,
    DocumentInvalidTypeError,
    DocumentNotFoundError,
    DocumentProcessingError,
    DocumentSizeExceededError,
    InvalidParameterError,
    KnowledgeBaseNotFoundError,
    ParsedTextNotFoundError,
    PlaybackTicketUnavailableError,
    SpaceAccessDeniedError,
)
from novamind.features.knowledge_space.models.document import Document
from novamind.features.knowledge_space.models.space_member import SpaceMember, SpaceRole
from novamind.features.knowledge_space.repository.knowledge_base_repository import (
    KnowledgeBaseRepository,
)
from novamind.features.knowledge_space.repository.wiki_repository import WikiPageRepository
from novamind.features.knowledge_space.schemas.document_schema import (
    ChunkListResponse,
    ChunkResponse,
    ChunkUploadAbortResponse,
    ChunkUploadCompleteRequest,
    ChunkUploadInitRequest,
    ChunkUploadInitResponse,
    ChunkUploadStatusResponse,
    DocumentBatchProcessRequest,
    DocumentBatchProcessResponse,
    DocumentBatchUploadResponse,
    DocumentCancelResponse,
    DocumentDetailResponse,
    DocumentLifecycleActionRequest,
    DocumentLifecycleActionResponse,
    DocumentListResponse,
    DocumentProcessResponse,
    DocumentResponse,
    DocumentReviewResponse,
    DocumentReviewSettingsUpdateRequest,
    DocumentTagsUpdateRequest,
    DocumentUploadResponse,
    FailedFileItem,
    PlaybackTicketResponse,
)
from novamind.features.knowledge_space.schemas.document_task_schema import (
    DocumentTaskBatchCancelResponse,
    DocumentTaskItemListResponse,
    DocumentTaskItemResponse,
    DocumentTaskListResponse,
    DocumentTaskResponse,
)
from novamind.features.knowledge_space.schemas.member_schema import MemberActionResponse
from novamind.features.knowledge_space.services.audit_service import AuditService
from novamind.features.knowledge_space.services.chunk_upload_service import (
    ChunkUploadLimits,
    ChunkUploadSessionService,
)
from novamind.features.knowledge_space.services.document_file_types import SUPPORTED_FILE_TYPES
from novamind.features.knowledge_space.services.document_permission_filter import (
    get_hidden_doc_ids_strict,
)
from novamind.features.knowledge_space.services.document_query_service import DocumentQueryService
from novamind.features.knowledge_space.services.document_review_service import DocumentReviewService
from novamind.features.knowledge_space.services.document_task_service import DocumentTaskService
from novamind.features.knowledge_space.services.document_upload_service import DocumentUploadService
from novamind.features.knowledge_space.services.lifecycle_service import LifecycleService
from novamind.features.knowledge_space.services.tag_service import DocumentTagService
from sqlalchemy.ext.asyncio import AsyncSession


# 文件大小限制：读取层上限取全部模态的最大值。逐模态权威校验在
# DocumentUploadService._get_max_file_size——读取层硬编码值先于模态闸生效会让
# 模态上限配置不可达（审计 P2），故读取层上限从 YAML
# knowledge_base.parsing.max_upload_size_mb 读取（默认 2048，须 >= video 模态
# 上限 2000MB），与 nginx NGINX_MAX_BODY_SIZE 联动。
def _get_global_upload_read_limit() -> int:
    from novamind.setting.yaml_config import get_config

    return max(1, int(get_config().knowledge_base.parsing.max_upload_size_mb)) * 1024 * 1024


# 允许上传的文件类型白名单（从 document_file_types.SUPPORTED_FILE_TYPES 派生，无需手动维护）
ALLOWED_FILE_EXTENSIONS = {f".{t}" for t in SUPPORTED_FILE_TYPES}

# 批量上传最大文件数（支持文件夹整体上传，放宽到 200）
MAX_BATCH_FILE_COUNT = 200

router = APIRouter(tags=["文档管理"])

async def _hidden_doc_ids_or_deny(
    db: AsyncSession, *, space_id: int, user_id: int,
) -> list[int]:
    """fail-closed 获取当前用户的文档隐藏清单（文档读路径专用）。

    判定不可得（清单查询失败）时抛访问拒绝——宁可少给不给错；无成员行按
    访客口径取全空间成员 hidden_doc_ids 并集（平台管理员豁免，全见）。

    Args:
        db: 数据库会话。
        space_id: 空间 ID。
        user_id: 当前请求用户 ID。

    Returns:
        隐藏文档 ID 清单（可能为空）。

    Raises:
        SpaceAccessDeniedError: 权限清单判定不可得（fail-closed）。
    """
    hidden = await get_hidden_doc_ids_strict(db, space_id=space_id, user_id=user_id)
    if hidden is None:
        raise SpaceAccessDeniedError(space_id, user_id)
    return hidden


# 扁平路由（挂 spaces/{space_id} 前缀）：文档详情页裸链接（URL 无 kbId query）反查归属知识库用。
# 文档路由主体仍挂 spaces/{space_id}/knowledge-bases 前缀，kb 级权限校验在对应路由内完成。
flat_router = APIRouter(tags=["文档管理"])


@flat_router.get(
    "/documents/{document_id}/kb-id",
    summary="查文档归属知识库 ID",
    description="按空间与文档 ID 反查文档归属的知识库 ID（用于无 kbId 上下文的入口，如外部链接直达详情页）",
)
async def get_document_kb_id(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    user_id: int = Depends(get_current_user_id),
    _access: tuple = Depends(validate_space_access),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """按 space_id + document_id 返回 kb_id；文档不存在或不属于该空间时 404。"""
    document = await document_query_service.get_document(document_id)
    if not document or document.space_id != space_id or document.deleted_at is not None:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id, user_id=user_id):
        raise DocumentNotFoundError(document_id)
    return {"kb_id": document.kb_id, "document_id": document.id}


async def _build_chunk_response(c: dict) -> ChunkResponse:
    """从 ES 分块字典构建 ChunkResponse（媒体 presign 委托 query service）。

    调用前视频帧图应已由 ``presign_frame_urls`` 写回 metadata.frame_urls
    （本函数对 metadata 原样透传）。
    """
    media_url = await DocumentQueryService.presign_media_url(
        c.get("chunk_type"), c.get("media_url", "") or c.get("image_url", "")
    )
    return ChunkResponse(
        chunk_id=c.get("chunk_id", ""),
        document_id=c.get("document_id", 0),
        chunk_index=c.get("chunk_index", 0),
        content=c.get("content", ""),
        score=c.get("score"),
        # ES 9.2+ 向量不随 _source 返回，has_embedding 由查询侧命名子句打标；
        # 缺省时（8.x 旧路径）回退 _source 直读判定。
        has_embedding=c.get("has_embedding", c.get("embedding") is not None),
        metadata=c.get("metadata"),
        file_info=c.get("file_info"),
        questions=c.get("questions"),
        created_at=c.get("created_at"),
        chunk_type=c.get("chunk_type"),
        image_url=media_url,  # 向后兼容
        media_url=media_url,
    )


@router.post(
    "/{kb_id}/documents",
    summary="上传文档",
    description="上传文档到知识库（仅存储，不触发解析）。支持单文件、多文件及文件夹批量上传（最多200个）",
)
async def upload_document(
    request: Request,
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    files: list[UploadFile] = File(..., description="文档文件（支持多文件）"),
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_editor),
    document_upload_service: DocumentUploadService = Depends(get_document_upload_service),
    audit_service: AuditService = Depends(get_audit_service),
    db: AsyncSession = Depends(get_db),
) -> DocumentUploadResponse | DocumentBatchUploadResponse:
    """上传文档（支持单文件和多文件批量上传）"""
    # 验证知识库访问权限
    await validate_kb_writable(kb_id, space_id, db)

    # 单文件：流式路径（文件不进内存，大视频可至模态上限）
    if len(files) == 1:
        file = files[0]

        # 校验文件类型白名单
        if file.filename:
            safe_filename = os.path.basename(file.filename)
            _, ext = os.path.splitext(safe_filename.lower())
            if ext not in ALLOWED_FILE_EXTENSIONS:
                raise DocumentInvalidTypeError(
                    ext=ext,
                    allowed=sorted(ALLOWED_FILE_EXTENSIONS),
                )
        else:
            raise DocumentInvalidTypeError(
                ext="",
                allowed=sorted(ALLOWED_FILE_EXTENSIONS),
            )

        # Content-Length 预检：超全局读取上限直接拒（防无谓的流式读取）
        global_read_limit = _get_global_upload_read_limit()
        content_length = request.headers.get("content-length")
        try:
            content_length_int = int(content_length) if content_length else 0
        except (ValueError, OverflowError):
            content_length_int = 0
        if content_length_int > global_read_limit:
            raise DocumentSizeExceededError(
                size=int(content_length),
                limit=global_read_limit,
            )

        # 上传文档（仅存 MinIO，不触发解析）：流式哈希+multipart 上传，
        # 内存峰值与文件大小解耦；全局 read_limit 在流式计数层兜底
        # （Content-Length 缺失/chunked encoding 时仍被拦截）
        uploaded = await document_upload_service.upload_document_streamed(
            kb_id=kb_id,
            uploader_id=user_id,
            file=file,
            read_limit=global_read_limit,
        )

        # 记录审计日志
        await audit_service.log_document_upload(
            space_id=space_id,
            user_id=user_id,
            document_id=uploaded.document_id,
            filename=uploaded.filename,
            file_size=uploaded.file_size,
            request=request,
        )

        return DocumentUploadResponse(
            document_id=uploaded.document_id,
            filename=uploaded.filename,
            status="uploaded",
            message="文档上传成功，等待拆分解析",
        )

    # 多文件：批量上传（校验预处理下沉 document_upload_service.read_and_validate_uploads）
    # 读取层用全局上限；逐模态权威校验在 service 层
    file_data_list, failed_list = await DocumentUploadService.read_and_validate_uploads(
        files,
        allowed_extensions=ALLOWED_FILE_EXTENSIONS,
        max_size=_get_global_upload_read_limit(),
        max_batch_count=MAX_BATCH_FILE_COUNT,
    )

    # 批量上传（如果所有文件都未通过校验则跳过服务调用）
    if file_data_list:
        result = await document_upload_service.upload_documents(
            kb_id=kb_id,
            uploader_id=user_id,
            files=file_data_list,
        )
    else:
        result = {"success": [], "failed": []}

    # 批量审计日志
    for doc in result["success"]:
        await audit_service.log_document_upload(
            space_id=space_id,
            user_id=user_id,
            document_id=doc.document_id,
            filename=doc.filename,
            file_size=doc.file_size,
            request=request,
        )

    # 合并路由层失败（类型/大小校验）与服务层失败
    all_failed = [
        FailedFileItem(**f) for f in failed_list
    ] + [FailedFileItem(**f) for f in result["failed"]]

    return DocumentBatchUploadResponse(
        total=len(files),
        success=[
            DocumentUploadResponse(
                document_id=doc.document_id,
                filename=doc.filename,
                status="uploaded",
                message="文档上传成功，等待拆分解析",
            )
            for doc in result["success"]
        ],
        failed=all_failed,
    )


# ==================== 分片上传（大文件） ====================


def _get_chunk_session_service() -> ChunkUploadSessionService:
    """分片会话服务无状态依赖（Redis 客户端内部懒取），直接构造。"""
    return ChunkUploadSessionService()


@router.post(
    "/{kb_id}/documents/chunk-upload/init",
    response_model=ChunkUploadInitResponse,
    summary="初始化分片上传会话",
    description="申报文件名/总大小/分片数/整文件 sha256，服务端建 Redis 会话并返回 upload_id 与建议分片大小",
)
@get_limiter().limit(RateLimits.UPLOAD)
async def init_chunk_upload(
    request: Request,
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    payload: ChunkUploadInitRequest,
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_editor),
    document_upload_service: DocumentUploadService = Depends(get_document_upload_service),
    db: AsyncSession = Depends(get_db),
):
    """初始化分片上传会话（会话绑定 user_id+kb_id，后续每次分片写入校验归属）。"""
    await validate_kb_writable(kb_id, space_id, db)

    # 扩展名白名单预检（把明显非法的请求挡在会话创建前；完整魔数校验在 complete）
    filename = os.path.basename(payload.filename)
    _, ext = os.path.splitext(filename.lower())
    if ext not in ALLOWED_FILE_EXTENSIONS:
        raise DocumentInvalidTypeError(ext=ext, allowed=sorted(ALLOWED_FILE_EXTENSIONS))

    # 会话累计字节硬顶：模态上限与全局读取上限取小（防声明超配）
    kb = await KnowledgeBaseRepository(db).get_by_id(kb_id)
    if not kb:
        raise KnowledgeBaseNotFoundError(kb_id)
    modality_cap = document_upload_service._get_max_file_size(kb, ext.lstrip("."))
    global_cap = _get_global_upload_read_limit()
    max_total_bytes = min(modality_cap, global_cap)

    result = await _get_chunk_session_service().init_session(
        user_id=user_id,
        kb_id=kb_id,
        space_id=space_id,
        filename=filename,
        total_size=payload.total_size,
        total_chunks=payload.total_chunks,
        max_total_bytes=max_total_bytes,
    )
    return ChunkUploadInitResponse(**result)


@router.get(
    "/{kb_id}/documents/{document_id}/wiki-references",
    summary="查询文档被哪些 Wiki 页引用",
    description="按来源文档反查引用它的存活 Wiki 页（文档详情页「已纳入 Wiki」反向条数据源）。"
    "声明在 /{document_id} 系列路由之前，避免路径参数吞噬字面量 tags 类路径。",
)
async def list_document_wiki_references(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """按来源文档反查引用它的存活 Wiki 页（复用 retract 的反查，含二次防御）。"""
    await validate_kb_access(kb_id, space_id, db)

    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=user_id):
        raise DocumentNotFoundError(document_id)

    pages = await WikiPageRepository(db).list_by_source_document(kb_id, document_id)
    # list_by_source_document 用 JSON cast LIKE 预筛（可能误命中前缀相近的
    # document_id），沿用 retract 的二次防御：逐页核对 source_refs 精确项
    prefix = f"{document_id}|"
    items = [
        {"slug": p.slug, "title": p.title, "page_type": p.page_type}
        for p in pages
        if any(ref.startswith(prefix) for ref in (p.source_refs or []))
    ]
    return {"document_id": document_id, "total": len(items), "items": items}


@router.get(
    "/{kb_id}/documents/tags",
    summary="聚合知识库标签",
    description="知识库内全部活跃文档 chunk 的标签计数（标签云/检索筛选器数据源）。"
    "声明在 /{document_id} 系列路由之前，避免 'tags' 被 document_id 路径参数吞噬。",
)
async def aggregate_kb_tags(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """KB 级标签聚合：terms agg 统计 metadata.doc_tags（仅 active chunk）。"""
    await validate_kb_access(kb_id, space_id, db)
    service = DocumentTagService(db)
    items = await service.aggregate_kb_tags(space_id, kb_id)
    return {"kb_id": kb_id, "total": len(items), "items": items}


@router.put(
    "/{kb_id}/documents/{document_id}/tags",
    summary="设置文档标签",
    description="整体替换文档标签（以本次提交为准）。标签规范化后落库并即时同步"
    "该文档全部 chunk 的 ES metadata.doc_tags（检索过滤即时生效）；ES 同步失败自动回滚 DB。",
)
async def set_document_tags(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    body: DocumentTagsUpdateRequest,
    member: SpaceMember = Depends(validate_space_editor),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """打标（编辑者及以上权限）：规范化 → DB → ES chunk 同步 → 失败回滚。"""
    await validate_kb_access(kb_id, space_id, db)

    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限：对该成员隐藏的文档按不存在处理（hidden 是读收窄，写同样不可达）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id, user_id=user_id):
        raise DocumentNotFoundError(document_id)

    service = DocumentTagService(db)
    tags = await service.set_document_tags(document, body.tags)
    return {"document_id": document_id, "kb_id": kb_id, "tags": tags}


@router.put(
    "/{kb_id}/documents/chunk-upload/{upload_id}/chunks/{chunk_index}",
    response_model=ChunkUploadStatusResponse,
    summary="写入一个分片",
    description="按固定 offset 定位写 .part 暂存文件；重复片幂等返回，乱序可写；每次调用校验会话归属",
)
@get_limiter().limit(RateLimits.UPLOAD)
async def put_chunk(
    request: Request,
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    upload_id: Annotated[str, Path(description="会话 ID")],
    chunk_index: Annotated[int, Path(ge=0, description="分片序号（0 起）")],
    chunk: UploadFile = File(..., description="分片二进制数据"),
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_editor),
):
    """写入一片（归属校验在服务层每次执行；单分片体积与会话累计硬顶在服务层）。"""
    data = await chunk.read()
    result = await _get_chunk_session_service().put_chunk(
        upload_id=upload_id,
        user_id=user_id,
        kb_id=kb_id,
        chunk_index=chunk_index,
        data=data,
    )
    return ChunkUploadStatusResponse(**result)


@router.post(
    "/{kb_id}/documents/chunk-upload/{upload_id}/complete",
    response_model=DocumentUploadResponse,
    summary="完成分片上传",
    description="校验分片收齐+整文件 sha256 比对（不符 400 不入 MinIO），通过后走与单文件一致的校验/查重/落库链路",
)
@get_limiter().limit(RateLimits.UPLOAD)
async def complete_chunk_upload(
    request: Request,
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    upload_id: Annotated[str, Path(description="会话 ID")],
    payload: ChunkUploadCompleteRequest,
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_editor),
    document_upload_service: DocumentUploadService = Depends(get_document_upload_service),
    audit_service: AuditService = Depends(get_audit_service),
    db: AsyncSession = Depends(get_db),
):
    """完成上传：收齐校验→sha256 比对→复用流式上传语义落库→清理 .part。"""
    await validate_kb_writable(kb_id, space_id, db)

    session_service = _get_chunk_session_service()
    # 归属校验（complete 同样不放过）：会话必须属于当前 user+kb
    sess = await session_service.load_session(upload_id)
    if not sess:
        raise ChunkUploadSessionError(f"上传会话不存在或已过期: {upload_id}")
    if int(sess["user_id"]) != user_id or int(sess["kb_id"]) != kb_id:
        raise ChunkUploadSessionError("无权操作该上传会话")

    # 收齐校验（片数+字节数守恒）
    await session_service.verify_ready(upload_id)

    # complete 幂等锁：防并发 complete 双写 MinIO（SETNX，TTL 与会话同量级）
    limits = ChunkUploadLimits.from_config()
    if not await session_service.complete_lock(upload_id, limits.session_ttl_sec):
        raise ChunkUploadConflictError(upload_id)

    try:
        # 端到端完整性：流式算 .part 全文件 sha256，与申报比对（不符抛 400 且不入 MinIO）
        actual_sha = await session_service.compute_file_sha256(
            upload_id, int(sess["total_size"])
        )
        if actual_sha != payload.file_sha256.lower():
            raise ChunkUploadChecksumMismatchError(
                expected_size=int(sess["total_size"]),
                actual_size=int(sess["total_size"]),
            )

        uploaded = await document_upload_service.upload_document_from_part(
            kb_id=kb_id,
            uploader_id=user_id,
            filename=sess["filename"],
            part_path=session_service._part_path(upload_id),
            expected_size=int(sess["total_size"]),
            expected_sha256=actual_sha,
        )
    except Exception:
        # 失败方向安全：废弃会话（状态置 CORRUPT）+清 .part，不留可重放残骸
        await session_service.finalize_state(upload_id, "CORRUPT")
        await session_service.cleanup_part(upload_id)
        raise

    # 成功：终态 DONE + 清理 .part
    await session_service.finalize_state(upload_id, "DONE")
    await session_service.cleanup_part(upload_id)

    await audit_service.log_document_upload(
        space_id=space_id,
        user_id=user_id,
        document_id=uploaded.document_id,
        filename=uploaded.filename,
        file_size=uploaded.file_size,
        request=request,
    )
    return DocumentUploadResponse(
        document_id=uploaded.document_id,
        filename=uploaded.filename,
        status="uploaded",
        message="文档分片上传成功，等待拆分解析",
    )


@router.post(
    "/{kb_id}/documents/chunk-upload/{upload_id}/abort",
    response_model=ChunkUploadAbortResponse,
    summary="取消分片上传",
    description="删除会话与暂存 .part 文件（幂等：会话不存在也返回成功）",
)
async def abort_chunk_upload(
    request: Request,
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    upload_id: Annotated[str, Path(description="会话 ID")],
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_editor),
):
    """取消分片上传会话。"""
    await _get_chunk_session_service().abort(upload_id=upload_id, user_id=user_id, kb_id=kb_id)
    return ChunkUploadAbortResponse(upload_id=upload_id, aborted=True)


@router.get(
    "/{kb_id}/documents",
    response_model=DocumentListResponse,
    summary="获取文档列表",
    description="获取知识库的文档列表",
)
async def get_documents(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    status: Annotated[int | None, Query(ge=0, description="状态过滤: 0-待处理 1-处理中 2-已完成 3-失败 4-已取消")] = None,
    keyword: Annotated[str | None, Query(max_length=100, description="按文件名模糊搜索（子串匹配，不区分大小写）")] = None,
    uploaded_from: Annotated[datetime | None, Query(description="上传时间范围起点（ISO8601，含边界）")] = None,
    uploaded_to: Annotated[datetime | None, Query(description="上传时间范围终点（ISO8601，含边界）")] = None,
    completed_from: Annotated[datetime | None, Query(description="处理完成时间范围起点（ISO8601，含边界；仅含成功完成的文档，失败/取消/未完成被排除）")] = None,
    completed_to: Annotated[datetime | None, Query(description="处理完成时间范围终点（ISO8601，含边界；仅含成功完成的文档，失败/取消/未完成被排除）")] = None,
    file_type: Annotated[str | None, Query(max_length=50, description="文件格式过滤（扩展名，如 pdf/docx/mp4，不区分大小写）")] = None,
    skip: Annotated[int, Query(ge=0, description="跳过的记录数")] = 0,
    limit: Annotated[int, Query(ge=1, le=1000, description="返回的最大记录数")] = 100,
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """分页列出知识库内文档，支持文件名搜索与状态/时间范围/文件格式过滤。"""
    # 验证知识库访问权限
    await validate_kb_access(kb_id, space_id, db)

    # 归一化：全空格视为未过滤，避免 ilike '%%' 全表扫
    keyword = (keyword or "").strip() or None
    # 格式归一：file_type 列存小写扩展名，入参统一小写等值匹配
    file_type = (file_type or "").strip().lower() or None

    # 文档级权限（hidden_doc_ids）：查询层排除对该成员隐藏的文档（fail-closed）
    hidden_doc_ids = await _hidden_doc_ids_or_deny(db, space_id=space_id, user_id=user_id)

    documents = await document_query_service.get_kb_documents(
        kb_id=kb_id,
        status=status,
        keyword=keyword,
        uploaded_from=uploaded_from,
        uploaded_to=uploaded_to,
        completed_from=completed_from,
        completed_to=completed_to,
        file_type=file_type,
        exclude_ids=hidden_doc_ids or None,
        skip=skip,
        limit=limit,
    )

    # 获取符合条件的总数（用于分页；与列表同源排除隐藏文档）
    total = await document_query_service.count_kb_documents(
        kb_id=kb_id, status=status, keyword=keyword,
        uploaded_from=uploaded_from, uploaded_to=uploaded_to,
        completed_from=completed_from, completed_to=completed_to,
        file_type=file_type, exclude_ids=hidden_doc_ids or None,
    )

    return DocumentListResponse(
        items=[DocumentResponse.model_validate(d) for d in documents],
        total=total,
        skip=skip,
        limit=limit,
    )


@router.get(
    "/{kb_id}/documents/{document_id}",
    response_model=DocumentDetailResponse,
    summary="获取文档详情",
    description="获取指定文档的详细信息（分块请走 /chunks 分页接口，不在详情内返回全量分块）",
)
async def get_document(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """获取文档详情（不含分块，分块由 /chunks 分页接口提供）"""
    # 验证知识库访问权限
    await validate_kb_access(kb_id, space_id, db)

    document = await document_query_service.get_document(document_id)

    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)

    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id, user_id=user_id):
        raise DocumentNotFoundError(document_id)

    # 分块不在详情接口返回，前端通过 /chunks 分页接口按需加载
    return DocumentDetailResponse.model_validate(document)


@router.get(
    "/{kb_id}/documents/{document_id}/chunks",
    response_model=ChunkListResponse,
    summary="获取文档分块",
    description="分页获取文档的分块列表（返回 total/page/size）",
)
async def get_document_chunks(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    skip: Annotated[int, Query(ge=0, description="跳过的记录数")] = 0,
    limit: Annotated[int, Query(ge=1, le=1000, description="返回的最大记录数")] = 10,
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """获取文档分块（分页）"""
    # 验证知识库访问权限
    await validate_kb_access(kb_id, space_id, db)

    # 先验证文档存在
    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=user_id):
        raise DocumentNotFoundError(document_id)

    data = await document_query_service.get_document_chunks(
        space_id, document_id, skip=skip, limit=limit
    )
    raw_items = data.get("items", [])
    # 视频抽帧预签名：metadata.frame_paths（MinIO 未签名路径）批量换签写回
    # metadata.frame_urls（与检索端点同约定；响应层派生字段，不回写 ES）
    await DocumentQueryService.presign_frame_urls(
        [c.get("metadata") for c in raw_items], document_query_service.minio_client
    )
    items = [await _build_chunk_response(c) for c in raw_items]
    # chunk content 里的 figure 短文件名 → 即时预签名（与 parsed-text 视图同一策略；
    # <img> 无法带 Authorization 头，必须在已鉴权端点内换好签名）
    for item in items:
        if item.content:
            item.content = await document_query_service.presign_figure_links(
                document, item.content
            )
    size = limit if limit > 0 else 1
    page = skip // size + 1
    return ChunkListResponse(
        items=items,
        total=int(data.get("total", 0)),
        page=page,
        size=limit,
    )


@router.get(
    "/{kb_id}/document-tasks",
    response_model=DocumentTaskListResponse,
    summary="获取文档处理批次",
    description="获取知识库的文档处理批次列表（含子任务明细）",
)
async def get_document_tasks_overview(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    skip: Annotated[int, Query(ge=0, description="跳过的记录数")] = 0,
    limit: Annotated[int, Query(ge=1, le=100, description="返回的最大记录数")] = 20,
    status: Annotated[
        str | None,
        Query(
            description="批次内子项状态筛选：failed=含失败子项 / active=含待处理或处理中子项 / completed=全部完成；缺省=全部",
            pattern="^(failed|active|completed)$",
        ),
    ] = None,
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_task_service: DocumentTaskService = Depends(get_document_task_service),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """获取知识库批次任务列表"""
    await validate_kb_access(kb_id, space_id, db)
    # 文档级权限：剔除对当前用户隐藏文档的任务项（文件名不外泄；批次计数不回改，
    # 仅明细条目收口）
    hidden_doc_ids = await _hidden_doc_ids_or_deny(db, space_id=space_id, user_id=user_id)
    hidden_set = set(hidden_doc_ids)

    # 批次概览为只读聚合（实时计数经 overlay 覆盖，无写副作用）
    total, entries, status_counts = await document_task_service.list_batch_overview(
        kb_id=kb_id, skip=skip, limit=limit, status_filter=status
    )

    items: list[DocumentTaskResponse] = []
    for batch, tasks, overlay in entries:
        item = DocumentTaskResponse.model_validate(batch)
        item.total_count = overlay["total_count"]
        item.processed_count = overlay["processed_count"]
        item.task_summary = overlay["task_summary"]
        item.status = overlay["status"]
        item.items = [DocumentTaskItemResponse.model_validate(t) for t in tasks]
        items.append(item)

    # 关联文档名：批量按 document_id 查 Documents.filename，回填到每个任务项，
    # 供前端「文档」列展示真实文件名而非占位符（如「文档 24」）。
    if hidden_set:
        for task in items:
            task.items = [t for t in task.items if t.document_id not in hidden_set]
    document_ids = {item.document_id for task in items for item in task.items}
    filename_map = await document_query_service.get_filename_map(list(document_ids))
    for task in items:
        for task_item in task.items:
            task_item.document_name = filename_map.get(task_item.document_id)

    return DocumentTaskListResponse(
        items=items,
        total=total,
        status_counts=status_counts,
    )


@router.get(
    "/{kb_id}/documents/{document_id}/tasks",
    response_model=DocumentTaskItemListResponse,
    summary="获取文档处理任务",
    description="获取指定文档的所有处理任务记录（按时间倒序）",
)
async def get_document_task_items(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    document_task_service: DocumentTaskService = Depends(get_document_task_service),
    db: AsyncSession = Depends(get_db),
):
    """获取文档处理任务列表"""
    # 验证知识库访问权限
    await validate_kb_access(kb_id, space_id, db)

    # 先验证文档存在
    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=user_id):
        raise DocumentNotFoundError(document_id)

    tasks = await document_task_service.list_tasks_by_document(document_id)
    task_items = [DocumentTaskItemResponse.model_validate(t) for t in tasks]
    # 回填文档名（document 已在上文校验存在）
    for task_item in task_items:
        task_item.document_name = document.filename
    return DocumentTaskItemListResponse(
        items=task_items,
        total=len(tasks),
    )


@router.post(
    "/{kb_id}/document-tasks/{task_id}/cancel",
    response_model=DocumentTaskBatchCancelResponse,
    summary="取消处理批次",
    description=(
        "取消整个处理批次：待处理任务项直接置为已取消，处理中的任务项经协作式取消"
        "检查点终止（Redis 标记 + arq abort），已完成/失败项保留原状"
    ),
)
async def cancel_document_task_batch(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    task_id: Annotated[int, Path(gt=0, description="批次ID")],
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_editor),
    document_task_service: DocumentTaskService = Depends(get_document_task_service),
    db: AsyncSession = Depends(get_db),
):
    """取消处理批次（可写成员）"""
    await validate_kb_writable(kb_id, space_id, db)
    result = await document_task_service.cancel_batch(task_id, kb_id=kb_id, space_id=space_id)
    return DocumentTaskBatchCancelResponse(**result)


@router.get(
    "/{kb_id}/documents/{document_id}/download",
    summary="下载文档",
    description="下载文档原始文件",
)
async def download_document(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """下载文档"""
    # 验证知识库访问权限
    await validate_kb_access(kb_id, space_id, db)

    # 获取文档
    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=user_id):
        raise DocumentNotFoundError(document_id)

    # 下载文件内容
    file_content = await document_query_service.download_document(
        document_id=document_id,
    )

    # 对中文文件名进行 URL 编码，兼容 RFC 5987
    encoded_filename = quote(document.filename)
    ascii_fallback = "download"

    # 端到端完整性凭证：file_hash 即上传时计算的 sha256（DB 权威值，零额外
    # 计算）。ETag 供 HTTP 缓存语义，X-Checksum-SHA256 供客户端显式校验
    # 传输完整性（大视频经 nginx/代理链路后的防静默损坏手段）。
    integrity_headers: dict[str, str] = {}
    if document.file_hash:
        integrity_headers = {
            "ETag": f'"{document.file_hash}"',
            "X-Checksum-SHA256": document.file_hash,
        }

    # 返回响应：file_content 是完整 bytes，用 Response 自动设 Content-Length，
    # 浏览器按正常下载处理（StreamingResponse+BytesIO 走 chunked 不带 Content-Length，
    # 大文件浏览器不知道大小容易中途断开 → ConnectionResetError 10054）。
    return Response(
        content=file_content,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_fallback}"; '
                f"filename*=UTF-8''{encoded_filename}"
            ),
            **integrity_headers,
        },
    )


# 视频 MIME 显式映射：mimetypes 对 mkv/mov 的推断随操作系统注册表漂移，
# `<video>` 拿到错误 MIME 会拒绝播放，这里按扩展名权威指定。
_VIDEO_MIME_TYPES = {
    "mp4": "video/mp4",
    "mov": "video/quicktime",
    "avi": "video/x-msvideo",
    "mkv": "video/x-matroska",
    "webm": "video/webm",
}


def _parse_single_range(range_header: str, size: int) -> tuple[int, int] | None:
    """解析单区间 Range 头为半开区间 ``[start, end)``。

    仅支持浏览器 ``<video>`` 实际使用的单区间形态（``bytes=start-end`` /
    ``bytes=start-`` / ``bytes=-suffix``）；多区间、非 bytes 单位、语法非法
    或 start 越界一律返回 None，调用方按全量 200 响应兜底——比 416 更宽容，
    播放器对 200 全量流同样可播（只是失去拖动定位）。

    Args:
        range_header: Range 请求头原值（如 ``bytes=1048576-2097151``）。
        size: 对象总字节数。

    Returns:
        (start, end) 半开区间；无法解析时 None。
    """
    if size <= 0:
        return None
    header = range_header.strip()
    if "," in header or not header.lower().startswith("bytes="):
        return None
    spec = header[6:].strip()
    start_str, _, end_str = spec.partition("-")
    try:
        if not start_str:
            # bytes=-N：末尾 N 字节
            suffix = int(end_str)
            if suffix <= 0:
                return None
            return (max(0, size - suffix), size)
        start = int(start_str)
        if start >= size:
            return None
        end = int(end_str) + 1 if end_str else size
        return (start, min(end, size))
    except ValueError:
        return None


@router.post(
    "/{kb_id}/documents/{document_id}/playback-ticket",
    response_model=PlaybackTicketResponse,
    summary="签发视频播放票据",
    description=(
        "为可流式播放的视频文档签发短期播放票据（TTL 120 秒，绑定单文档、"
        "仅限 stream 端点使用），替代把长效 access token 拼进 <video> 的 "
        "?token= 查询串（避免凭证进访问日志）。票据 TTL 内可复用"
        "（<video> 拖动进度条会发多次 Range 子请求）。非视频类型返回 400。"
    ),
)
async def issue_playback_ticket(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    cache=Depends(get_redis_cache),
    db: AsyncSession = Depends(get_db),
) -> PlaybackTicketResponse:
    """签发视频播放票据：头鉴权 + 空间成员/KB 访问/视频类型校验后落 Redis。

    失败方向安全：Redis 不可用直接 503 拒签，绝不降级为签发长效 token URL。

    Raises:
        DocumentNotFoundError: 文档不存在或不属于该知识库。
        InvalidParameterError: 文档不是可流式播放的视频类型。
        PlaybackTicketUnavailableError: Redis 不可用，票据无法签发。
    """
    if cache is None:
        raise PlaybackTicketUnavailableError()

    await ensure_space_member(space_id, user_id, db)
    await validate_kb_access(kb_id, space_id, db)

    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理，
    # 票据同样不签发（stream 端另有兜底，此处收紧到签发口）。
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id, user_id=user_id):
        raise DocumentNotFoundError(document_id)
    if (document.file_type or "").lower() not in _VIDEO_MIME_TYPES:
        raise InvalidParameterError(
            f"文档 {document_id} 不是可流式播放的视频类型（{document.file_type}）",
            field="document_id",
        )

    ticket = secrets.token_urlsafe(32)
    # setex 降级返回 False（RedisError 被吞），视为签发失败拒绝而非发空头
    written = await cache.setex(
        playback_ticket_key(ticket),
        PLAYBACK_TICKET_TTL_SECONDS,
        f"{user_id}:{document_id}",
    )
    if not written:
        raise PlaybackTicketUnavailableError()
    return PlaybackTicketResponse(ticket=ticket, expires_in=PLAYBACK_TICKET_TTL_SECONDS)


@router.get(
    "/{kb_id}/documents/{document_id}/stream",
    summary="流式播放文档",
    description=(
        "视频文档的 HTTP Range 流式端点（区间请求返回 206 分段），供前端"
        " <video> 内联播放；鉴权优先 ?ticket= 播放票据（playback-ticket 端点"
        "签发，TTL 内可复用），无票据回落 Authorization 头或 ?token= 查询串"
        "（媒体标签无法携带自定义请求头，过渡期兼容）。非视频类型返回 400。"
    ),
)
async def stream_document(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    request: Request,
    current_user: dict = Depends(get_playback_stream_user),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """视频流式播放：按 Range 分段从 MinIO 流式转发，内存峰值与文件大小解耦。

    票据鉴权见 ``get_playback_stream_user``（票据绑定 document_id 与路径一致
    才放行）。读权限校验用 ``ensure_space_read``（路由体内显式传票据/认证解析出的
    user_id）而非 header-only 依赖——``<video>`` 无 Authorization 头的子请求
    会在那里被 401；判定与全站读闸门同源（成员 ∨ 管理员 ∨ TEAM/PUBLIC）。
    """
    current_user_id = int(current_user["id"])
    # 读闸门（路由体内显式传票据/认证解析出的 user_id，见函数 docstring）
    await ensure_space_read(space_id, current_user_id, db)
    await validate_kb_access(kb_id, space_id, db)

    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=current_user_id):
        raise DocumentNotFoundError(document_id)

    content_type = _VIDEO_MIME_TYPES.get((document.file_type or "").lower())
    if not content_type:
        raise InvalidParameterError(
            f"文档 {document_id} 不是可流式播放的视频类型（{document.file_type}）",
            field="document_id",
        )

    total_size = int(document.file_size or 0)
    common_headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": f'inline; filename="{quote(document.filename)}"',
        "Cache-Control": "private, max-age=3600",
    }

    range_header = request.headers.get("range") or ""
    span = _parse_single_range(range_header, total_size) if range_header else None
    if span is None:
        # 无 Range / 头不可解析：200 全量流；浏览器看到 Accept-Ranges 后拖动
        # 进度条时会自动改用 Range 重试
        chunks = (
            document_query_service.open_document_range(document, 0, total_size)
            if total_size > 0
            else iter(())
        )
        return StreamingResponse(
            chunks,
            media_type=content_type,
            headers={**common_headers, "Content-Length": str(total_size)},
        )

    start, end = span
    chunks = document_query_service.open_document_range(document, start, end - start)
    return StreamingResponse(
        chunks,
        media_type=content_type,
        status_code=206,
        headers={
            **common_headers,
            "Content-Range": f"bytes {start}-{end - 1}/{total_size}",
            "Content-Length": str(end - start),
        },
    )


@router.delete(
    "/{kb_id}/documents/{document_id}",
    response_model=MemberActionResponse,
    summary="删除文档",
    description="从知识库中删除文档。编辑者只能删除自己上传的文档，管理员可删除任意文档。",
)
async def delete_document(
    request: Request,
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_member),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    audit_service: AuditService = Depends(get_audit_service),
    db: AsyncSession = Depends(get_db),
):
    """软删除文档并级联清理 ES 分块/MinIO 产物；仅可写成员，落审计日志。"""
    # 验证知识库访问权限
    await validate_kb_writable(kb_id, space_id, db)

    # 获取文档信息用于权限检查和审计日志
    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限：对该成员隐藏的文档按不存在处理（hidden 是读收窄，写同样不可达）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id, user_id=user_id):
        raise DocumentNotFoundError(document_id)

    # 权限检查：ADMIN 可删任意文档，EDITOR 只能删自己上传的
    if member.is_admin():
        pass
    elif member.is_editor_or_above():
        if document.uploader_id != user_id:
            raise SpaceAccessDeniedError(space_id, user_id, "编辑者只能删除自己上传的文档")
    else:
        raise SpaceAccessDeniedError(space_id, user_id, "需要编辑者或更高权限才能删除文档")

    filename = document.filename

    # 记录审计日志
    await audit_service.log_document_delete(
        space_id=space_id,
        user_id=user_id,
        document_id=document_id,
        filename=filename,
        request=request,
    )

    # 删除文档（返回非阻断性警告列表：ES 等外部清理失败不阻断删除，但需透出）
    warnings = await document_query_service.delete_document(
        kb_id=kb_id,
        document_id=document_id,
        user_id=user_id,
    )

    return MemberActionResponse(success=True, message="文档已删除", warnings=warnings)


# ========== 拆分解析路由 ==========


@router.post(
    "/{kb_id}/documents/process",
    status_code=202,
    response_model=DocumentBatchProcessResponse,
    summary="批量触发文档拆分解析",
    description="批量触发文档拆分解析，单文档失败不影响其他文档",
)
async def process_documents(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    body: DocumentBatchProcessRequest = Body(...),
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_editor),
    document_task_service: DocumentTaskService = Depends(get_document_task_service),
    db: AsyncSession = Depends(get_db),
):
    """对入库未解析的文档批量入队解析任务（可写成员）。"""
    await validate_kb_writable(kb_id, space_id, db)

    result = await document_task_service.process_kb_documents(
        kb_id=kb_id,
        user_id=user_id,
        document_ids=body.document_ids,
    )
    return DocumentBatchProcessResponse(**result)


@router.post(
    "/{kb_id}/documents/{document_id}/cancel",
    response_model=DocumentCancelResponse,
    summary="取消文档处理",
    status_code=200,
)
async def cancel_document_processing(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_editor),
    document_task_service: DocumentTaskService = Depends(get_document_task_service),
    db: AsyncSession = Depends(get_db),
):
    """取消正在处理的文档"""
    await validate_kb_writable(kb_id, space_id, db)

    await document_task_service.cancel_processing(document_id, kb_id=kb_id, space_id=space_id)
    return DocumentCancelResponse(document_id=document_id)


@router.post(
    "/{kb_id}/documents/{document_id}/retry",
    response_model=DocumentProcessResponse,
    summary="重试文档处理",
    status_code=202,
)
async def retry_document_processing(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_editor),
    document_task_service: DocumentTaskService = Depends(get_document_task_service),
    db: AsyncSession = Depends(get_db),
):
    """重试失败或已完成的文档处理（先清除旧分块再重新解析）"""
    await validate_kb_writable(kb_id, space_id, db)

    result = await document_task_service.retry_document(
        document_id=document_id,
        kb_id=kb_id,
        space_id=space_id,
        batch_creator_id=user_id,
        batch_note="单文档重试处理",
    )
    return DocumentProcessResponse(
        document_id=result["document"].id,
        task_id=result["parent_task_id"],
        task_item_id=result["task_id"],
        status="processing",
        message="文档重试已开始处理",
    )


# ========== 视频叙事文档（章节化连贯文档，与碎片块并存） ==========


@router.post(
    "/{kb_id}/documents/{document_id}/narrative",
    summary="生成视频叙事文档",
    description=(
        "按需触发现频叙事合成（章节化连贯文档：全片梗概+章节时间轴+角色场景清单）。"
        "异步入队，返回任务受理；重复调用覆盖旧文档。"
    ),
)
async def generate_video_narrative(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    llm_model: str = Body(..., embed=True, min_length=1, description="合成用 LLM 模型（必填；取知识库视频解析配置的叙事合成模型）"),
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_editor),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
) -> dict:
    from novamind.features.knowledge_space.tasks.video_narrative_task import (
        enqueue_narrative_synthesis,
    )

    await validate_kb_access(kb_id, space_id, db)
    # 文档归属校验：文档必须属于该 KB（kb∈space 已由 validate_kb_access 保证），
    # 否则外空间文档 ID 可经本空间可写路径触发合成（审计 V-1 写面）。
    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    job_id = await enqueue_narrative_synthesis(
        space_id=space_id, kb_id=kb_id, document_id=document_id,
        llm_model=llm_model, user_id=user_id,
    )
    return {
        "document_id": document_id,
        "job_id": job_id,
        "status": "queued",
        "message": "叙事合成已入队",
    }


@router.get(
    "/{kb_id}/documents/{document_id}/narrative",
    summary="获取视频叙事文档",
    description="读取章节化连贯叙事文档（梗概+章节列表）；未生成返回 404 语义的空对象。",
)
async def get_video_narrative(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
) -> dict:
    from novamind.features.knowledge_space.models.video_narrative import VideoNarrativeStatus
    from novamind.features.knowledge_space.services.video_narrative_service import (
        VideoNarrativeService,
    )

    await validate_kb_access(kb_id, space_id, db)
    # 文档归属校验：文档必须属于该 KB（kb∈space 已由 validate_kb_access 保证），
    # 否则外空间文档 ID 可经本空间可读路径读取叙事记录（审计 V-1 读面）。
    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id, user_id=user_id):
        raise DocumentNotFoundError(document_id)
    record = await VideoNarrativeService(db).get_by_document(document_id)
    if record is None:
        return {"document_id": document_id, "status": "not_generated", "exists": False}
    status_name = {
        VideoNarrativeStatus.RUNNING: "running",
        VideoNarrativeStatus.COMPLETED: "completed",
        VideoNarrativeStatus.FAILED: "failed",
    }.get(record.status, "unknown")
    return {
        "document_id": document_id,
        "status": status_name,
        "exists": True,
        "overview": record.overview,
        "chapters": record.chapters or [],
        "content_md": record.content_md,
        "error_message": record.error_message,
        "updated_at": str(record.updated_at) if record.updated_at else None,
    }


# ========== 图片代理路由 ==========


@router.get(
    "/{kb_id}/documents/{document_id}/image",
    summary="获取文档图片",
    description="代理返回文档图片，用于多模态搜索结果渲染。后端从MinIO读取图片字节流直接返回给前端。",
)
async def get_document_image(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """代理获取文档图片（后端从 MinIO 读取并直接返回字节流）"""
    await validate_kb_access(kb_id, space_id, db)

    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=user_id):
        raise DocumentNotFoundError(document_id)

    storage = document.storage or {}
    object_name = storage.get("minio_object_name", "")
    if not object_name:
        raise DocumentNotFoundError(document_id)

    # 从 MinIO 下载文件
    file_content = await document_query_service.download_document(document_id=document_id)

    # 根据文件扩展名推断 Content-Type
    content_type, _ = mimetypes.guess_type(document.filename)
    if not content_type or not content_type.startswith("image/"):
        content_type = "application/octet-stream"

    encoded_filename = quote(document.filename)

    return Response(
        content=file_content,
        media_type=content_type,
        headers={
            "Content-Disposition": f'inline; filename="{encoded_filename}"',
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.get(
    "/{kb_id}/documents/{document_id}/audio/clip",
    summary="获取音频/视频片段",
    description=(
        "按秒级时间区间从音频/视频原件切片返回 mp3 片段（批次④ chunk 区间回跳"
        "播放）。鉴权与图片代理端点一致；区间非法/源文件缺失返回 400/404。"
    ),
)
async def get_audio_clip(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    start: Annotated[float, Query(ge=0, description="片段起点（秒）")],
    end: Annotated[float, Query(gt=0, le=3600, description="片段终点（秒）")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """按时间区间切片音频/视频原件（chunk 回跳播放的数据源）"""
    await validate_kb_access(kb_id, space_id, db)

    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=user_id):
        raise DocumentNotFoundError(document_id)

    chunk_type = (document.file_type or "").lower()
    if chunk_type not in ("mp3", "wav", "flac", "aac", "ogg", "m4a",
                          "mp4", "mov", "avi", "mkv", "webm", "flv", "wmv"):
        raise DocumentProcessingError(
            document_id=document_id,
            error_message="音频片段端点仅支持音频/视频文档",
        )

    from novamind.engines.document.media.audio import (
        AudioClipExtractionError,
        extract_audio_clip,
    )
    from novamind.shared.storage.client_factory import ClientFactory

    # 原件流式落盘（8MB 分块写盘，内存与文件大小解耦；视频原件可达 GB 级）
    minio_client = await ClientFactory.get_minio_client()
    storage_info = document.get_storage_info()
    object_name = storage_info.get("minio_object_name", "")
    if not object_name:
        raise DocumentNotFoundError(document_id)
    import tempfile

    with tempfile.NamedTemporaryFile(
        suffix=f".{document.file_type}", delete=False
    ) as tmp:
        source_path = tmp.name
    try:
        await minio_client.download_document_to_file(
            minio_client.default_bucket, object_name, source_path
        )
        clip = await asyncio.to_thread(
            extract_audio_clip, source_path, float(start), float(end)
        )
    except AudioClipExtractionError as exc:
        raise DocumentProcessingError(
            document_id=document_id, error_message=f"音频片段提取失败: {exc}"
        ) from exc
    finally:
        FilePath(source_path).unlink(missing_ok=True)

    return Response(
        content=clip,
        media_type="audio/mpeg",
        headers={
            "Cache-Control": "private, max-age=86400",
            "Content-Disposition": f'inline; filename="clip_{document_id}_{start:.1f}-{end:.1f}.mp3"',
        },
    )


# ========== 文档预览与内容路由 ==========


@router.get(
    "/{kb_id}/documents/{document_id}/parsed-text",
    summary="获取文档解析全文",
    description=(
        "返回文档解析后的 Markdown 全文（从 MinIO 读取 parsed_text_object）。"
        "正文中的 figure 短文件名会被替换为即时预签名 URL（6 小时时效），"
        "可直接用于 <img> 渲染；下载接口（parsed-text/download）保持短路径。"
        "文档未解析完成时返回 404。"
    ),
)
async def get_document_parsed_text(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """获取文档解析后的 Markdown 全文（figure 短路径 → 即时预签名）"""
    await validate_kb_access(kb_id, space_id, db)

    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=user_id):
        raise DocumentNotFoundError(document_id)

    parsed_text = await document_query_service.get_parsed_text(document_id)
    if parsed_text is None:
        raise ParsedTextNotFoundError(document_id)

    # <img> 无法携带 Authorization 头——在已鉴权的本端点内换好新鲜签名再返回
    content = await document_query_service.presign_figure_links(
        document, parsed_text.decode("utf-8", errors="replace")
    )

    return Response(
        content=content.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={
            # 内容含时效性签名串，禁止缓存过期 URL
            "Cache-Control": "private, no-store",
        },
    )


@router.get(
    "/{kb_id}/documents/{document_id}/parsed-text/download",
    summary="下载文档解析全文",
    description="以附件形式下载文档解析后的 Markdown 全文。文档未解析完成时返回 404。",
)
async def download_document_parsed_text(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """下载文档解析后的 Markdown 全文（attachment）"""
    await validate_kb_access(kb_id, space_id, db)

    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=user_id):
        raise DocumentNotFoundError(document_id)

    parsed_text = await document_query_service.get_parsed_text(document_id)
    if parsed_text is None:
        raise DocumentNotFoundError(document_id)

    # 去 BOM（写入侧是 utf-8-sig），下载产物保持干净 UTF-8
    body = parsed_text.decode("utf-8-sig").encode("utf-8")

    # 文件名：原文件名去扩展名 + .md，RFC 5987 编码支持中文
    stem = FilePath(document.filename).stem or document.filename
    md_filename = f"{stem}.md"
    encoded_filename = quote(md_filename)

    return Response(
        content=body,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="parsed.md"; '
                f"filename*=UTF-8''{encoded_filename}"
            )
        },
    )


@router.get(
    "/{kb_id}/documents/{document_id}/pages",
    summary="获取 VLM 转写页图清单",
    description=(
        "返回 VLM 转写线产出的页图预签名 URL 清单（逐页 JPEG）。仅 VLM/PPT "
        "转写线文档有效；deepdoc/external_ocr 文档无页图，返回空列表——前端"
        "据此改走 PDF 现场渲染。"
    ),
)
async def get_document_pages(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """获取 VLM 转写页图预签名 URL 清单"""
    await validate_kb_access(kb_id, space_id, db)

    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=user_id):
        raise DocumentNotFoundError(document_id)

    result = await document_query_service.get_document_pages(document_id)
    return result


@router.get(
    "/{kb_id}/documents/{document_id}/frames",
    summary="获取文档视频帧",
    description="返回文档的视频帧预签名 URL 列表。仅视频文档有效，其他类型返回空列表。",
)
async def get_document_frames(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """获取文档视频帧预签名 URL 列表"""
    await validate_kb_access(kb_id, space_id, db)

    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=user_id):
        raise DocumentNotFoundError(document_id)

    result = await document_query_service.get_document_frames(document_id)
    return result


@router.get(
    "/{kb_id}/documents/{document_id}/chunk-position",
    summary="查询 chunk 的 PDF 原文位置",
    description=(
        "按 chunk_id 返回该分块在 PDF 原文中的页码与 bbox 矩形列表"
        "（引用溯源高亮用）。无坐标数据（旧文档/非 PDF）时 page 为 null、"
        "bboxes 为空。坐标为 PDF pt（72dpi，原点左上），与 pdf.js scale=1 "
        "viewport 线性对齐。"
    ),
)
async def get_document_chunk_position(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    chunk_id: Annotated[str, Query(min_length=1, description="分块ID（{document_id}_{index}）")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """查询 chunk 在 PDF 原文中的位置（页码 + bbox 矩形）"""
    await validate_kb_access(kb_id, space_id, db)

    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document_id in await _hidden_doc_ids_or_deny(db, space_id=space_id, user_id=user_id):
        raise DocumentNotFoundError(document_id)

    # service 内校验：文档存在且属于该空间、chunk 存在且归属该文档
    return await document_query_service.get_chunk_position(space_id, document_id, chunk_id)


@router.get(
    "/{kb_id}/documents/{document_id}/preview",
    summary="预览文档原始文件",
    description="内联返回文档原始文件字节流，用于浏览器预览（图片、音频、PDF 等）。对不可预览的文件类型以 application/octet-stream 返回。",
)
async def get_document_preview(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
):
    """内联预览文档原始文件"""
    await validate_kb_access(kb_id, space_id, db)

    document = await document_query_service.get_document(document_id)
    if not document or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=user_id):
        raise DocumentNotFoundError(document_id)

    storage = document.storage or {}
    object_name = storage.get("minio_object_name", "")
    if not object_name:
        raise DocumentNotFoundError(document_id)

    file_content = await document_query_service.download_document(document_id=document_id)

    content_type, _ = mimetypes.guess_type(document.filename)
    if not content_type:
        content_type = "application/octet-stream"

    encoded_filename = quote(document.filename)

    return Response(
        content=file_content,
        media_type=content_type,
        headers={
            "Content-Disposition": f'inline; filename="{encoded_filename}"',
            "Cache-Control": "private, max-age=3600",
        },
    )


# ========== 复审与生命周期（运营飞轮回补 2026-11-16：cron 重复提醒的闭环出口） ==========


async def _get_reviewable_document(
    document_id: int,
    kb_id: int,
    space_id: int,
    document_query_service: DocumentQueryService,
) -> Document:
    """取文档并校验归属（存在 + 属于该空间与知识库），失败 404。"""
    document = await document_query_service.get_document(document_id)
    if not document or document.space_id != space_id or document.kb_id != kb_id:
        raise DocumentNotFoundError(document_id)
    return document


def _ensure_review_operator(member: SpaceMember, document: Document, user_id: int) -> None:
    """复审/生命周期操作权限：空间管理员或文档 owner（飞轮低摩擦——owner 可自查自证）。"""
    if member.role < SpaceRole.ADMIN and document.owner_id != user_id:
        raise SpaceAccessDeniedError(
            document.space_id, user_id, "仅空间管理员或文档负责人可执行该操作"
        )


@router.get(
    "/{kb_id}/documents/{document_id}/review",
    response_model=DocumentReviewResponse,
    summary="查文档复审状态",
    description="返回文档复审周期、下次复审时间与空间默认回退周期。空间成员可读。",
)
async def get_document_review(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    _access: tuple = Depends(validate_space_access),
    user_id: int = Depends(get_current_user_id),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    db: AsyncSession = Depends(get_db),
) -> DocumentReviewResponse:
    """查文档复审状态（周期/下次复审/默认周期）。"""
    document = await _get_reviewable_document(document_id, kb_id, space_id, document_query_service)
    # 文档级权限（hidden_doc_ids）：对该成员隐藏的文档按不存在处理（宁少给不给错）
    if document.id in await _hidden_doc_ids_or_deny(db, space_id=space_id,
                                                    user_id=user_id):
        raise DocumentNotFoundError(document_id)
    from novamind.features.knowledge_space.services.document_review_service import (
        load_review_config,
    )

    return DocumentReviewResponse(
        document_id=document.id,
        review_cycle_days=document.review_cycle_days,
        next_review_at=document.next_review_at,
        fallback_cycle_days=load_review_config()["fallback_cycle_days"],
    )


@router.post(
    "/{kb_id}/documents/{document_id}/review/confirm",
    response_model=DocumentReviewResponse,
    summary="确认复审",
    description=(
        "确认文档已复审：按文档周期（空则回退默认）顺延 next_review_at。"
        "这是复审提醒 cron 的闭环出口——确认前 cron 会每天重复提醒。"
        "权限：空间管理员或文档负责人。"
    ),
)
async def confirm_document_review(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_member),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    review_service: DocumentReviewService = Depends(get_document_review_service),
) -> DocumentReviewResponse:
    """确认复审并顺延下次复审时间。"""
    from novamind.features.knowledge_space.services.document_review_service import (
        load_review_config,
    )

    document = await _get_reviewable_document(document_id, kb_id, space_id, document_query_service)
    _ensure_review_operator(member, document, user_id)

    next_at = await review_service.confirm_review(document)

    # 飞轮动作统一登记（旁路）：动作表（战果/回看数据源）+ 账本双写
    try:
        await OpsActionService().record(
            action="review_confirmed",
            target_kind="document",
            target_id=document_id,
            actor_id=user_id,
            space_id=space_id,
            kb_id=kb_id,
            extra={"document_id": document_id, "next_review_at": next_at.isoformat()},
            context_snapshot={"next_review_at": next_at.isoformat()},
        )
    except Exception:
        pass  # OpsActionService 内部已全吞；此处兜底防运行期异常影响主流程

    return DocumentReviewResponse(
        document_id=document.id,
        review_cycle_days=document.review_cycle_days,
        next_review_at=next_at,
        fallback_cycle_days=load_review_config()["fallback_cycle_days"],
    )


@router.put(
    "/{kb_id}/documents/{document_id}/review",
    response_model=DocumentReviewResponse,
    summary="设置文档复审周期",
    description=(
        "设置文档复审周期天数（传 null 清除，回退空间默认）。只改周期不顺延到期日——"
        "顺延发生在确认复审时。权限：空间管理员或文档负责人。"
    ),
)
async def update_document_review_settings(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    data: DocumentReviewSettingsUpdateRequest,
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_member),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    review_service: DocumentReviewService = Depends(get_document_review_service),
) -> DocumentReviewResponse:
    """设置文档复审周期。"""
    from novamind.features.knowledge_space.services.document_review_service import (
        load_review_config,
    )

    document = await _get_reviewable_document(document_id, kb_id, space_id, document_query_service)
    _ensure_review_operator(member, document, user_id)

    await review_service.update_settings(document, data.review_cycle_days)
    return DocumentReviewResponse(
        document_id=document.id,
        review_cycle_days=document.review_cycle_days,
        next_review_at=document.next_review_at,
        fallback_cycle_days=load_review_config()["fallback_cycle_days"],
    )


@router.post(
    "/{kb_id}/documents/{document_id}/lifecycle",
    response_model=DocumentLifecycleActionResponse,
    summary="生命周期手动动作",
    description=(
        "归档下线（archive：active/superseded → archived，退出检索召回）或"
        "恢复召回（reactivate：archived/superseded → active，误操作恢复）。"
        "新版替代（supersede）不经此端点——由运营建议队列 accept 触发，保持单一入口。"
        "权限：空间管理员或文档负责人。"
    ),
)
async def transition_document_lifecycle(
    space_id: Annotated[int, Path(gt=0, description="空间ID")],
    kb_id: Annotated[int, Path(gt=0, description="知识库ID")],
    document_id: Annotated[int, Path(gt=0, description="文档ID")],
    data: DocumentLifecycleActionRequest,
    user_id: int = Depends(get_current_user_id),
    member: SpaceMember = Depends(validate_space_member),
    document_query_service: DocumentQueryService = Depends(get_document_query_service),
    lifecycle_service: LifecycleService = Depends(get_lifecycle_service),
) -> DocumentLifecycleActionResponse:
    """生命周期手动动作（归档/恢复），ES chunk 同步与检索缓存失效由 LifecycleService 承载。"""
    from novamind.features.knowledge_space.exceptions import DocumentLifecycleTransitionError
    from novamind.features.knowledge_space.services.lifecycle_service import (
        DocumentLifecycleError,
    )

    document = await _get_reviewable_document(document_id, kb_id, space_id, document_query_service)
    _ensure_review_operator(member, document, user_id)

    service = lifecycle_service
    try:
        if data.action == "archive":
            updated = await service.archive(document_id)
        else:
            updated = await service.reactivate(document_id)
    except ValueError as e:
        raise DocumentNotFoundError(document_id) from e
    except DocumentLifecycleError as e:
        raise DocumentLifecycleTransitionError(
            current=document.lifecycle_status or "active", target=data.action
        ) from e
    # 生命周期动作统一登记（旁路，只进动作表——账本不登记此类型）
    try:
        await OpsActionService().record(
            action=f"doc_{data.action}",
            target_kind="document",
            target_id=document_id,
            actor_id=user_id,
            space_id=space_id,
            kb_id=kb_id,
            context_snapshot={"lifecycle_status": updated.lifecycle_status or "active"},
        )
    except Exception:
        pass  # 旁路兜底：登记失败不影响生命周期变更本身
    return DocumentLifecycleActionResponse(
        document_id=updated.id,
        lifecycle_status=updated.lifecycle_status or "active",
    )
