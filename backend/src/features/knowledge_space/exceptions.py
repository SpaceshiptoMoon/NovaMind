"""知识空间模块异常定义：全部业务异常继承 BaseAPIError，供 API/服务/仓储三层共用（仓储不反向依赖 API 层）。"""


from typing import ClassVar

from novamind.core.middleware.base_exception_handler import BaseAPIError
from novamind.shared.mq.exceptions import TransientBusyError


class KnowledgeSpaceError(BaseAPIError):
    """知识空间模块基础异常"""

    def __init__(self, message: str, code: str = "UNKNOWN_ERROR"):
        super().__init__(message=message, code=code)


# ==================== 空间相关异常 ====================

class SpaceNotFoundError(KnowledgeSpaceError):
    """空间不存在"""
    _serializable_attrs: ClassVar[list[str]] = ["space_id"]

    def __init__(self, space_id: int):
        super().__init__(
            message=f"知识空间 {space_id} 不存在",
            code="SPACE_NOT_FOUND",
        )
        self.space_id = space_id


class SpaceAlreadyExistsError(KnowledgeSpaceError):
    """空间已存在"""
    _serializable_attrs: ClassVar[list[str]] = ["name"]

    def __init__(self, name: str):
        super().__init__(
            message=f"知识空间 '{name}' 已存在",
            code="SPACE_ALREADY_EXISTS",
        )
        self.name = name


class SpaceAccessDeniedError(KnowledgeSpaceError):
    """空间访问被拒绝"""
    _serializable_attrs: ClassVar[list[str]] = ["space_id", "reason"]

    def __init__(self, space_id: int, user_id: int, reason: str = "无权访问"):
        super().__init__(
            message=f"无权访问空间 {space_id}: {reason}",
            code="SPACE_ACCESS_DENIED",
        )
        self.space_id = space_id
        self.user_id = user_id
        self.reason = reason


class SpaceLimitExceededError(KnowledgeSpaceError):
    """空间数量限制"""
    _serializable_attrs: ClassVar[list[str]] = ["limit"]

    def __init__(self, limit: int):
        super().__init__(
            message=f"已达到空间数量上限 ({limit})",
            code="SPACE_LIMIT_EXCEEDED",
        )
        self.limit = limit


# ==================== 成员相关异常 ====================

class MemberNotFoundError(KnowledgeSpaceError):
    """成员不存在"""
    _serializable_attrs: ClassVar[list[str]] = ["space_id", "user_id"]

    def __init__(self, space_id: int, user_id: int):
        super().__init__(
            message=f"用户 {user_id} 不是空间 {space_id} 的成员",
            code="MEMBER_NOT_FOUND",
        )
        self.space_id = space_id
        self.user_id = user_id


class MemberAlreadyExistsError(KnowledgeSpaceError):
    """成员已存在"""
    _serializable_attrs: ClassVar[list[str]] = ["space_id", "user_id"]

    def __init__(self, space_id: int, user_id: int):
        super().__init__(
            message=f"用户 {user_id} 已是空间 {space_id} 的成员",
            code="MEMBER_ALREADY_EXISTS",
        )
        self.space_id = space_id
        self.user_id = user_id


class InviteExpiredError(KnowledgeSpaceError):
    """邀请已过期"""

    def __init__(self):
        super().__init__(
            message="邀请已过期",
            code="INVITE_EXPIRED",
        )


class InviteInvalidError(KnowledgeSpaceError):
    """邀请无效"""

    def __init__(self):
        super().__init__(
            message="邀请无效",
            code="INVITE_INVALID",
        )


class CannotRemoveLastAdminError(KnowledgeSpaceError):
    """不能移除最后一个管理员"""

    def __init__(self):
        super().__init__(
            message="不能移除最后一个管理员",
            code="CANNOT_REMOVE_LAST_ADMIN",
        )


class SpaceOwnerImmutableError(KnowledgeSpaceError):
    """空间所有者不可被降级、移除或自行离开"""
    http_status_code: ClassVar[int] = 403

    def __init__(self):
        super().__init__(
            message="空间所有者不可被降级、移除或离开空间（请走空间删除流程）",
            code="SPACE_OWNER_IMMUTABLE",
        )


class CannotModifySelfRoleError(KnowledgeSpaceError):
    """不能修改自己的角色"""

    def __init__(self):
        super().__init__(
            message="不能修改自己的角色",
            code="CANNOT_MODIFY_SELF_ROLE",
        )


# ==================== 知识库相关异常 ====================

class KnowledgeBaseNotFoundError(KnowledgeSpaceError):
    """知识库不存在"""
    _serializable_attrs: ClassVar[list[str]] = ["kb_id"]

    def __init__(self, kb_id: int):
        super().__init__(
            message=f"知识库 {kb_id} 不存在",
            code="KNOWLEDGE_BASE_NOT_FOUND",
        )
        self.kb_id = kb_id


class KnowledgeBaseAlreadyExistsError(KnowledgeSpaceError):
    """知识库已存在"""
    _serializable_attrs: ClassVar[list[str]] = ["name"]

    def __init__(self, name: str):
        super().__init__(
            message=f"知识库 '{name}' 已存在",
            code="KNOWLEDGE_BASE_ALREADY_EXISTS",
        )
        self.name = name


class KnowledgeBaseAccessDeniedError(KnowledgeSpaceError):
    """知识库访问被拒绝"""
    _serializable_attrs: ClassVar[list[str]] = ["kb_id", "user_id", "reason"]

    def __init__(self, kb_id: int, user_id: int, reason: str = "无权访问"):
        super().__init__(
            message=f"用户 {user_id} 无权访问知识库 {kb_id}: {reason}",
            code="KNOWLEDGE_BASE_ACCESS_DENIED",
        )
        self.kb_id = kb_id
        self.user_id = user_id
        self.reason = reason


class KnowledgeBaseArchivedError(KnowledgeSpaceError):
    """知识库已归档，禁止写操作"""
    http_status_code: ClassVar[int] = 403
    _serializable_attrs: ClassVar[list[str]] = ["kb_id"]

    def __init__(self, kb_id: int):
        super().__init__(
            message=f"知识库 {kb_id} 已归档，无法执行此操作。请先激活知识库后再试。",
            code="KNOWLEDGE_BASE_ARCHIVED",
        )
        self.kb_id = kb_id


class KnowledgeBaseLimitExceededError(KnowledgeSpaceError):
    """知识库数量限制"""
    _serializable_attrs: ClassVar[list[str]] = ["limit"]

    def __init__(self, limit: int):
        super().__init__(
            message=f"已达到知识库数量上限 ({limit})",
            code="KNOWLEDGE_BASE_LIMIT_EXCEEDED",
        )
        self.limit = limit


# ==================== 文档相关异常 ====================

class DocumentNotFoundError(KnowledgeSpaceError):
    """文档不存在"""
    _serializable_attrs: ClassVar[list[str]] = ["document_id"]

    def __init__(self, document_id: int):
        super().__init__(
            message=f"文档 {document_id} 不存在",
            code="DOCUMENT_NOT_FOUND",
        )
        self.document_id = document_id


class DocumentLifecycleTransitionError(KnowledgeSpaceError):
    """生命周期转换非法（状态机拒绝）"""
    http_status_code: ClassVar[int] = 409
    _serializable_attrs: ClassVar[list[str]] = ["current", "target"]

    def __init__(self, current: str, target: str):
        super().__init__(
            message=f"非法生命周期转换: {current} → {target}",
            code="DOCUMENT_LIFECYCLE_INVALID_TRANSITION",
        )
        self.current = current
        self.target = target


class DocumentObjectMissingError(KnowledgeSpaceError):
    """文档记录存在但 MinIO 对象缺失（原件或解析产物丢失）"""

    _serializable_attrs: ClassVar[list[str]] = ["document_id", "object_name"]

    def __init__(self, document_id: int, object_name: str = ""):
        super().__init__(
            message=f"文档 {document_id} 的存储对象不存在（{object_name or '未知对象'}），请重新上传",
            code="DOCUMENT_OBJECT_MISSING",
        )
        self.document_id = document_id
        self.object_name = object_name


class ParsedTextNotFoundError(KnowledgeSpaceError):
    """文档尚未解析或解析产物已被清理（parsed_text_object 缺失）"""

    _serializable_attrs: ClassVar[list[str]] = ["document_id"]

    def __init__(self, document_id: int):
        super().__init__(
            message=f"文档 {document_id} 尚无解析结果，请先完成解析",
            code="PARSED_TEXT_NOT_FOUND",
        )
        self.document_id = document_id


class DocumentAlreadyExistsError(KnowledgeSpaceError):
    """文档已存在（同知识库 + 同上传者内内容哈希重复）

    filename 是本次上传的文件名；existing_document_id / existing_filename 指向
    库中内容相同的已有文档，二者可能不同名（去重只看内容哈希）。existing_* 缺失时
    （如并发竞态下回查失败）退化为仅报本次文件名。
    """
    _serializable_attrs: ClassVar[list[str]] = ["filename", "existing_document_id", "existing_filename"]

    def __init__(
        self,
        filename: str,
        existing_document_id: int | None = None,
        existing_filename: str | None = None,
    ):
        if existing_filename:
            message = (
                f"文档 '{filename}' 与已有文档 '{existing_filename}' 内容相同，无需重复上传"
            )
        else:
            message = f"文档 '{filename}' 已存在"
        super().__init__(
            message=message,
            code="DOCUMENT_ALREADY_EXISTS",
        )
        self.filename = filename
        self.existing_document_id = existing_document_id
        self.existing_filename = existing_filename


class DocumentProcessingError(KnowledgeSpaceError):
    """文档处理错误"""
    _serializable_attrs: ClassVar[list[str]] = ["document_id", "error_message"]

    def __init__(self, document_id: int, error_message: str):
        super().__init__(
            message=f"文档 {document_id} 处理失败: {error_message}",
            code="DOCUMENT_PROCESSING_ERROR",
        )
        self.document_id = document_id
        self.error_message = error_message


class PermanentProcessingError(DocumentProcessingError):
    """永久性文档处理错误：重试不可能成功，arq worker 不应再 Retry。

    典型：配置缺失（未配嵌入模型/VLM/ASR 模型）、文件损坏（0 字符解析、无效
    音频）、模型输出无效（VLM 空描述）等确定性失败。此前这类错误一律走
    ``except Exception → raise Retry`` 白烧 3 次重试（每次重下文件、重付
    VLM/OCR/ASR 调用），用户多等数分钟才见终态（审计 P2 永久错误无分流）。
    worker 侧按 isinstance 分流：命中即直接终判 FAILED，不再 raise Retry。
    """

    def __init__(self, document_id: int, error_message: str):
        super().__init__(document_id=document_id, error_message=error_message)


class LocalASRBusyError(TransientBusyError):
    """本地 ASR 正在转写其它音频，当前任务需延后重试。

    这不是错误，而是拥塞信号——arq worker 捕获后应延迟重入队，
    释放 Worker 槽位给其它非音频任务。

    继承中立的 ``TransientBusyError``（``shared/mq/exceptions``），worker 只识别
    基类与 ``defer_seconds``，无需 import 本异常即可处理拥塞。
    """

    def __init__(self, document_id: int, message: str = ""):
        self.document_id = document_id
        msg = message or f"本地 ASR 忙碌，文档 {document_id} 延后重试"
        super().__init__(message=msg, defer_seconds=30)


class DocumentInvalidTypeError(KnowledgeSpaceError):
    """文档类型不支持"""
    _serializable_attrs: ClassVar[list[str]] = ["file_type", "allowed"]

    def __init__(self, file_type: str = "", allowed: list[str] | None = None, ext: str | None = None):
        normalized_type = (ext if ext is not None else file_type) or ""
        allowed = allowed or []

        message = f"不支持的文件类型: {normalized_type or '[empty]'}"
        if normalized_type in {".doc", "doc"}:
            message += "。当前支持 .doc，系统会在上传后自动转换为 .docx"
        if allowed:
            message += f"。当前支持: {', '.join(allowed)}"

        super().__init__(
            message=message,
            code="DOCUMENT_INVALID_TYPE",
        )
        self.file_type = normalized_type
        self.allowed = allowed


class DocumentConversionError(KnowledgeSpaceError):
    """文档转换失败"""
    _serializable_attrs: ClassVar[list[str]] = ["file_type"]

    def __init__(self, message: str, file_type: str = "doc"):
        super().__init__(
            message=message,
            code="DOCUMENT_CONVERSION_FAILED",
        )
        self.file_type = file_type


class DocumentSizeExceededError(KnowledgeSpaceError):
    """文档大小超限"""
    _serializable_attrs: ClassVar[list[str]] = ["size", "limit"]

    def __init__(self, size: int, limit: int):
        super().__init__(
            message=f"文档大小 ({size} bytes) 超过限制 ({limit} bytes)",
            code="DOCUMENT_SIZE_EXCEEDED",
        )
        self.size = size
        self.limit = limit


class DocumentCountExceededError(KnowledgeSpaceError):
    """文件数量超限"""
    _serializable_attrs: ClassVar[list[str]] = ["count", "limit"]

    def __init__(self, count: int, limit: int):
        super().__init__(
            message=f"文件数量 ({count}) 超过限制 ({limit})",
            code="DOCUMENT_COUNT_EXCEEDED",
        )
        self.count = count
        self.limit = limit


class DocumentAlreadyProcessingError(KnowledgeSpaceError):
    """文档正在处理中，不允许重复触发"""
    _serializable_attrs: ClassVar[list[str]] = ["document_id"]

    def __init__(self, document_id: int):
        super().__init__(
            message=f"文档 {document_id} 正在处理中，请等待处理完成后再操作",
            code="DOCUMENT_ALREADY_PROCESSING",
        )
        self.document_id = document_id


# ==================== 分片上传相关异常 ====================

class ChunkUploadSessionError(KnowledgeSpaceError):
    """分片上传会话非法（不存在/归属不符/状态不允许/参数越界）"""
    _serializable_attrs: ClassVar[list[str]] = ["upload_id"]

    def __init__(self, message: str, upload_id: str | None = None):
        super().__init__(
            message=message,
            code="CHUNK_UPLOAD_SESSION_INVALID",
        )
        self.upload_id = upload_id


class ChunkUploadChecksumMismatchError(KnowledgeSpaceError):
    """分片整文件校验失败（sha256 或字节数不符），拒入 MinIO"""

    def __init__(self, expected_size: int, actual_size: int):
        super().__init__(
            message=(
                f"分片组装后文件与申报不符（申报 {expected_size} 字节，"
                f"实际 {actual_size} 字节），已拒绝入库"
            ),
            code="CHUNK_UPLOAD_CHECKSUM_MISMATCH",
        )


class ChunkUploadConflictError(KnowledgeSpaceError):
    """分片 complete 并发冲突（已有进行中的 complete）"""

    def __init__(self, upload_id: str):
        super().__init__(
            message=f"分片上传 {upload_id} 已有进行中的 complete 请求",
            code="CHUNK_UPLOAD_CONFLICT",
        )
        self.upload_id = upload_id


# ==================== 检索相关异常 ====================

class SearchError(KnowledgeSpaceError):
    """检索错误"""

    def __init__(self, message: str):
        super().__init__(
            message=message,
            code="SEARCH_ERROR",
        )


class EmbeddingError(KnowledgeSpaceError):
    """向量化错误"""

    def __init__(self, message: str):
        super().__init__(
            message=message,
            code="EMBEDDING_ERROR",
        )


class InvalidSearchModeError(KnowledgeSpaceError):
    """检索模式不可用"""
    _serializable_attrs: ClassVar[list[str]] = ["mode", "available_modes"]

    def __init__(
        self,
        mode: str,
        available_modes: list[str],
        reason: str = ""
    ):
        self.mode = mode
        self.available_modes = available_modes
        message = f"检索模式 '{mode}' 不可用"
        if reason:
            message += f"。{reason}"
        message += f"。可用模式: {', '.join(available_modes)}"
        super().__init__(
            message=message,
            code="INVALID_SEARCH_MODE",
        )


class InvalidSearchWeightError(KnowledgeSpaceError):
    """检索权重校验失败"""
    _serializable_attrs: ClassVar[list[str]] = ["weights"]

    def __init__(self, reason: str, **weights: float):
        self.weights = weights
        super().__init__(
            message=reason,
            code="INVALID_SEARCH_WEIGHT",
        )


class QuestionGenerationError(KnowledgeSpaceError):
    """问题生成错误"""

    def __init__(self, message: str):
        super().__init__(
            message=message,
            code="QUESTION_GENERATION_ERROR",
        )


# ==================== Wiki 相关异常 ====================

class WikiPageNotFoundError(KnowledgeSpaceError):
    """Wiki 页面不存在"""
    _serializable_attrs: ClassVar[list[str]] = ["slug"]

    def __init__(self, slug: str):
        super().__init__(
            message=f"Wiki 页面 {slug} 不存在",
            code="WIKI_PAGE_NOT_FOUND",
        )
        self.slug = slug


class WikiPageVersionConflictError(KnowledgeSpaceError):
    """Wiki 页面版本冲突（乐观锁）"""
    _serializable_attrs: ClassVar[list[str]] = ["slug", "expected_version", "current_version"]
    http_status_code: ClassVar[int] = 409

    def __init__(self, slug: str, expected_version: int, current_version: int):
        super().__init__(
            message=f"Wiki 页面 {slug} 已被他人更新（期望版本 {expected_version}，当前版本 {current_version}），请刷新后重试",
            code="WIKI_PAGE_VERSION_CONFLICT",
        )
        self.slug = slug
        self.expected_version = expected_version
        self.current_version = current_version


class WikiGenerationError(KnowledgeSpaceError):
    """Wiki 生成错误"""

    def __init__(self, message: str):
        super().__init__(
            message=message,
            code="WIKI_GENERATION_ERROR",
        )


# ==================== 通用异常 ====================

class UserNotFoundError(KnowledgeSpaceError):
    """用户不存在"""
    _serializable_attrs: ClassVar[list[str]] = ["email"]

    def __init__(self, email: str):
        super().__init__(
            message=f"邮箱 {email} 对应的用户不存在",
            code="USER_NOT_FOUND",
        )
        self.email = email


class InvalidParameterError(KnowledgeSpaceError):
    """参数无效"""
    _serializable_attrs: ClassVar[list[str]] = ["field"]
    http_status_code: ClassVar[int] = 400

    def __init__(self, message: str, field: str | None = None):
        super().__init__(
            message=message,
            code="INVALID_PARAMETER",
        )
        self.field = field


class PlaybackTicketUnavailableError(KnowledgeSpaceError):
    """播放票据服务不可用（Redis 未装配/写入失败）

    失败方向安全：票据无法签发即拒绝播放请求，绝不降级为把长效 access
    token 拼进 URL（那正是 H-03 要消除的暴露面）。
    """

    http_status_code: ClassVar[int] = 503

    def __init__(self):
        super().__init__(
            message="播放票据服务暂不可用，请稍后重试",
            code="PLAYBACK_TICKET_UNAVAILABLE",
        )


class InvalidDocumentStatusError(KnowledgeSpaceError):
    """无效的文档状态参数"""

    def __init__(self, status: str):
        super().__init__(
            message=f"无效的文档状态: {status}",
            code="INVALID_DOCUMENT_STATUS",
        )


__all__ = [
    "KnowledgeSpaceError",
    "SpaceNotFoundError",
    "SpaceAlreadyExistsError",
    "SpaceAccessDeniedError",
    "SpaceLimitExceededError",
    "MemberNotFoundError",
    "MemberAlreadyExistsError",
    "InviteExpiredError",
    "InviteInvalidError",
    "CannotRemoveLastAdminError",
    "CannotModifySelfRoleError",
    "KnowledgeBaseNotFoundError",
    "KnowledgeBaseAlreadyExistsError",
    "KnowledgeBaseAccessDeniedError",
    "KnowledgeBaseArchivedError",
    "KnowledgeBaseLimitExceededError",
    "DocumentNotFoundError",
    "DocumentLifecycleTransitionError",
    "DocumentAlreadyExistsError",
    "DocumentProcessingError",
    "LocalASRBusyError",
    "DocumentInvalidTypeError",
    "DocumentConversionError",
    "DocumentSizeExceededError",
    "DocumentCountExceededError",
    "ChunkUploadSessionError",
    "ChunkUploadChecksumMismatchError",
    "ChunkUploadConflictError",
    "DocumentAlreadyProcessingError",
    "SearchError",
    "EmbeddingError",
    "InvalidSearchModeError",
    "InvalidSearchWeightError",
    "QuestionGenerationError",
    "WikiPageNotFoundError",
    "WikiPageVersionConflictError",
    "WikiGenerationError",
    "UserNotFoundError",
    "InvalidParameterError",
    "InvalidDocumentStatusError",
    "PlaybackTicketUnavailableError",
]
