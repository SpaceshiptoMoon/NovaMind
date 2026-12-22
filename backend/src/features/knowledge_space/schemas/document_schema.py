"""
文档 Schema

定义文档的请求和响应模型
"""

from datetime import datetime
from typing import Any, Literal

from novamind.features.knowledge_space.schemas.serializers import serialize_status_int
from pydantic import BaseModel, ConfigDict, Field, computed_field, field_serializer


# 延迟导入以避免循环依赖
def _get_document_task_response_type():
    """延迟导入 DocumentTaskResponse，避免 schema 模块间的循环依赖。"""
    from novamind.features.knowledge_space.schemas.document_task_schema import DocumentTaskResponse
    return DocumentTaskResponse


class DocumentResponse(BaseModel):
    """文档响应

    注意：status / error_message / retry_count 原为 Document 模型上的列，
    现已迁移至 DocumentTask。为保持向后兼容，这些字段改为 computed_field，
    从关联的 task 字段读取。若未预加载 task，则返回默认值。
    processing_started_at / processed_at 已移除，可通过 task.started_at / task.completed_at 获取。
    """
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int = Field(..., description="文档ID")
    space_id: int = Field(..., description="所属空间ID")
    kb_id: int = Field(..., description="所属知识库ID")
    uploader_id: int = Field(..., description="上传者ID")
    filename: str = Field(..., description="原始文件名")
    file_type: str = Field(..., description="文件类型")
    file_size: int = Field(..., description="文件大小(字节)")
    file_hash: str = Field(..., description="文件哈希")
    tags: list[str] | None = Field(None, description="用户自定义标签（规范化字符串数组）")
    doc_metadata: dict[str, Any] | None = Field(None, description="文档元数据")
    created_at: datetime = Field(..., description="上传时间")
    updated_at: datetime | None = Field(None, description="更新时间")
    # 可选：预加载的最近一次 DocumentTask（列表接口通常不加载，详情接口可手动填充）
    task: Any | None = Field(None, exclude=True, description="最近一次处理任务（用于计算 status/error_message）")

    @field_serializer('status')
    def serialize_status(self, value) -> int:
        return serialize_status_int(value, default=0)

    @computed_field
    @property
    def status(self) -> int:
        """处理状态，从最近一次 DocumentTask 推导；无任务时默认 0 (PENDING)"""
        if self.task:
            task_status = getattr(self.task, 'status', None)
            if task_status is not None:
                if hasattr(task_status, 'value'):
                    return task_status.value
                return int(task_status)
        return 0

    @computed_field
    @property
    def retry_count(self) -> int:
        """重试次数，从最近一次 DocumentTask 读取"""
        if self.task:
            return getattr(self.task, 'retry_count', 0) or 0
        return 0

    @computed_field
    @property
    def completed_at(self) -> datetime | None:
        """最近一次处理完成时间，从最近一次 DocumentTask 读取；无任务或未完成为 None"""
        if self.task:
            return getattr(self.task, 'completed_at', None)
        return None

    @computed_field
    @property
    def error_message(self) -> str | None:
        """错误信息，从最近一次 DocumentTask 读取"""
        if self.task:
            return getattr(self.task, 'error_message', None)
        return None

    @computed_field
    @property
    def chunk_count(self) -> int:
        """从最新任务的 pipeline_result 提取分块数量（与 KB 统计同数据源）"""
        if self.task:
            result = getattr(self.task, "pipeline_result", None) or {}
            return int(result.get("chunk_count", 0) or 0)
        return 0

    @computed_field
    @property
    def token_count(self) -> int:
        """空白词计数（管道写 total_tokens 键；旧键 token_count 兜底兼容）"""
        if self.task:
            result = getattr(self.task, "pipeline_result", None) or {}
            return int(result.get("total_tokens") or result.get("token_count") or 0)
        return 0

    @computed_field
    @property
    def chunk_type(self) -> str | None:
        """内容类型（video/audio/text 等），从最新任务的 pipeline_result 提取"""
        if self.task:
            result = getattr(self.task, "pipeline_result", None) or {}
            value = result.get("chunk_type")
            return str(value) if value else None
        return None

    @computed_field
    @property
    def duration_seconds(self) -> float | None:
        """媒体时长（秒），音视频任务完成后写入；文本或未处理文档为 None"""
        if self.task:
            result = getattr(self.task, "pipeline_result", None) or {}
            value = result.get("duration_seconds")
            return float(value) if value else None
        return None

    @computed_field
    @property
    def frame_count(self) -> int | None:
        """视频抽帧数，视频任务完成后写入；非视频或未处理文档为 None"""
        if self.task:
            result = getattr(self.task, "pipeline_result", None) or {}
            value = result.get("frame_count")
            return int(value) if value else None
        return None

    @computed_field
    @property
    def segment_count(self) -> int | None:
        """音频 ASR 转写分段数，音频任务完成后写入；非音频或未处理文档为 None"""
        if self.task:
            result = getattr(self.task, "pipeline_result", None) or {}
            value = result.get("segment_count")
            return int(value) if value else None
        return None

    def _result_value(self, key: str) -> int | str | None:
        """读最新任务 pipeline_result 的原始值，缺键/无任务返回 None（保留合法 0）。"""
        if not self.task:
            return None
        result = getattr(self.task, "pipeline_result", None) or {}
        return result.get(key)

    @computed_field
    @property
    def page_count(self) -> int | None:
        """PDF 页数（full 模式解析产出）；非 PDF 或未处理文档为 None"""
        value = self._result_value("page_count")
        return int(value) if value is not None else None

    @computed_field
    @property
    def outline_count(self) -> int | None:
        """PDF 书签大纲条数；无书签或非 PDF 为 None"""
        value = self._result_value("outline_count")
        return int(value) if value is not None else None

    @computed_field
    @property
    def char_count(self) -> int | None:
        """解析全文总字符数；未处理文档为 None"""
        value = self._result_value("char_count")
        return int(value) if value is not None else None

    @computed_field
    @property
    def section_count(self) -> int | None:
        """DOCX 段落数；非 DOCX 或未处理文档为 None"""
        value = self._result_value("section_count")
        return int(value) if value is not None else None

    @computed_field
    @property
    def table_count(self) -> int | None:
        """DOCX 表格数；非 DOCX 或未处理文档为 None"""
        value = self._result_value("table_count")
        return int(value) if value is not None else None

    @computed_field
    @property
    def image_count(self) -> int | None:
        """DOCX 内嵌图片数；非 DOCX 或未处理文档为 None（0 为真实值保留）"""
        value = self._result_value("image_count")
        return int(value) if value is not None else None

    @computed_field
    @property
    def embedding_model(self) -> str | None:
        """向量化使用的 embedding 模型名；未配置或未处理文档为 None"""
        value = self._result_value("embedding_model")
        return str(value) if value else None

    @computed_field
    @property
    def embedding_dim(self) -> int | None:
        """embedding 向量维度；未配置或未处理文档为 None"""
        value = self._result_value("embedding_dim")
        return int(value) if value is not None else None

    @computed_field
    @property
    def parse_duration_ms(self) -> int | None:
        """解析处理耗时（毫秒，任务 started_at 起算）；缺起点时为 None"""
        value = self._result_value("parse_duration_ms")
        return int(value) if value is not None else None

    @computed_field
    @property
    def quality(self) -> dict[str, Any] | None:
        """解析质量报告（parser/warnings/duration_ms）；未挂报告的路径或旧快照为 None"""
        value = self._result_value("quality")
        return value if isinstance(value, dict) else None

    @computed_field
    @property
    def has_active_task(self) -> bool:
        """是否存在活跃处理任务（PENDING/PROCESSING），与取消接口的活跃判定同源。

        覆盖 arq 自动重试等待期：此时 status 回落 0 但任务仍活跃、可取消，
        前端据此显示取消按钮，避免「待处理」状态下的取消盲区。
        """
        if not self.task:
            return False
        task_status = getattr(self.task, "status", None)
        if task_status is None:
            return False
        if hasattr(task_status, "value"):
            task_status = task_status.value
        return int(task_status) in (0, 1)


class DocumentListResponse(BaseModel):
    """文档列表响应"""
    items: list[DocumentResponse] = Field(..., description="文档列表")
    total: int = Field(..., description="总数")
    skip: int = Field(..., description="跳过数量")
    limit: int = Field(..., description="返回数量")


class ChunkResponse(BaseModel):
    """分块响应（匹配 ES 返回的数据结构）"""
    chunk_id: str = Field(..., description="分块ID")
    document_id: int = Field(..., description="所属文档ID")
    chunk_index: int = Field(0, description="分块索引")
    content: str = Field(..., description="分块内容")
    score: float | None = Field(None, description="检索得分")
    has_embedding: bool = Field(False, description="是否已向量化")
    metadata: dict[str, Any] | None = Field(None, description="元数据")
    file_info: dict[str, Any] | None = Field(None, description="文件信息")
    questions: list[str] | None = Field(None, description="假设性问题列表")
    created_at: str | None = Field(None, description="创建时间")
    chunk_type: str | None = Field(None, description="分块类型: text/image/video/audio")
    image_url: str | None = Field(None, description="图片预览 URL（已废弃，使用 media_url）")
    media_url: str | None = Field(None, description="媒体文件预签名 URL（图片/视频/音频原件）")
    # 视频帧图不设专属字段：与检索端点同约定，由 metadata.frame_urls（响应层
    # 派生的预签名列表）承载，见 DocumentQueryService.presign_frame_urls


class ChunkListResponse(BaseModel):
    """分块列表分页响应"""
    items: list[ChunkResponse] = Field(default_factory=list, description="当前页分块列表")
    total: int = Field(0, description="分块总数")
    page: int = Field(1, description="当前页码（1-based）")
    size: int = Field(10, description="每页大小")


class DocumentDetailResponse(DocumentResponse):
    """文档详情响应（包含分块）"""
    chunks: list[ChunkResponse] = Field(default_factory=list, description="分块列表")


class UploadedDocumentResult(BaseModel):
    """上传成功后由 service 层返回给路由层的扁平 DTO。

    避免把 ORM ``Document`` 实例泄漏到路由层：批量上传中，后续文件若撞
    ``uq_kb_file_hash`` 触发 ``session.rollback()``，SQLAlchemy 默认
    ``expire_on_rollback=True`` 会把 session 内所有实例 expire，路由层再读
    ORM 属性会触发同步懒加载，在异步驱动下抛 ``MissingGreenlet``。service
    层在 commit 成功、且任何后续 rollback 发生之前，把 ``id/filename/file_size``
    读出打包成此 DTO 返回，路由层只消费基本类型。
    """
    model_config = ConfigDict(from_attributes=True)

    document_id: int = Field(..., description="文档ID")
    filename: str = Field(..., description="文件名")
    file_size: int = Field(..., description="文件大小(字节)")


class DocumentUploadResponse(BaseModel):
    """文档上传响应"""
    document_id: int = Field(..., description="文档ID")
    filename: str = Field(..., description="文件名")
    # TODO: status 原从 Document.status 读取，现已迁移至 DocumentTask；暂时设 "uploaded" 占位
    status: str = Field(default="uploaded", description="处理状态（旧字段，从 DocumentTask 推导）")
    message: str = Field(default="文档上传成功，等待拆分解析", description="消息")


class FailedFileItem(BaseModel):
    """批量上传失败的文件项"""
    filename: str = Field(..., description="文件名")
    error: str = Field(..., description="失败原因")


class DocumentBatchUploadResponse(BaseModel):
    """批量上传响应"""
    total: int = Field(..., description="上传文件总数")
    success: list[DocumentUploadResponse] = Field(default_factory=list, description="上传成功的文档列表")
    failed: list[FailedFileItem] = Field(default_factory=list, description="上传失败的文件列表")


# ========== 分片上传相关 Schema ==========


class ChunkUploadInitRequest(BaseModel):
    """分片上传会话初始化请求"""
    filename: str = Field(..., min_length=1, max_length=255, description="文件名")
    total_size: int = Field(..., gt=0, description="整文件字节数（客户端预计算）")
    total_chunks: int = Field(..., ge=1, le=100000, description="分片总数")
    file_sha256: str = Field(..., min_length=64, max_length=64, description="整文件 sha256（hex，完整性比对凭证）")


class ChunkUploadInitResponse(BaseModel):
    """分片上传会话初始化响应"""
    upload_id: str = Field(..., description="会话 ID（后续 chunk/complete/abort 均携带）")
    chunk_size_hint: int = Field(..., description="建议分片大小（字节，固定 offset 布局的步长）")
    session_ttl_sec: int = Field(..., description="会话 TTL（秒，每次分片写入续期）")


class ChunkUploadStatusResponse(BaseModel):
    """分片写入状态响应"""
    upload_id: str = Field(..., description="会话 ID")
    chunk_index: int = Field(..., description="本次写入的分片序号")
    duplicate: bool = Field(..., description="是否重复片（幂等命中，未重复写盘）")
    received_chunks: int = Field(..., description="已收分片数（不含占位）")


class ChunkUploadCompleteRequest(BaseModel):
    """分片上传完成请求"""
    file_sha256: str = Field(..., min_length=64, max_length=64, description="整文件 sha256（与 init 申报比对，不符拒入）")


class ChunkUploadAbortResponse(BaseModel):
    """分片上传取消响应"""
    upload_id: str = Field(..., description="会话 ID")
    aborted: bool = Field(..., description="是否已取消（会话不存在时幂等返回 True）")


# ========== 拆分解析相关 Schema ==========


class DocumentBatchProcessRequest(BaseModel):
    """批量拆分解析请求"""
    document_ids: list[int] | None = Field(
        default=None,
        max_length=100,
        description="文档ID列表（最多100个），为空则处理全部未处理文档",
    )


class DocumentProcessResponse(BaseModel):
    """单文档处理响应"""
    document_id: int
    task_id: int | None = None
    task_item_id: int | None = None
    status: str = "processing"
    message: str = "文档已开始处理"


class DocumentCancelResponse(BaseModel):
    """文档取消响应"""
    document_id: int
    status: str = "cancelling"
    message: str = "取消请求已发送"


class DocumentTagsUpdateRequest(BaseModel):
    """文档标签打标请求（整体替换语义：以本次提交为准，非增量追加）。"""

    tags: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="标签列表（≤20 个；服务端规范化：trim/casefold/去重/截断 50 字符）",
    )


class DocumentBatchProcessResultItem(BaseModel):
    """批量处理逐文档结果（与 DocumentProcessResponse 的逐条提示契约对齐）"""
    document_id: int
    task_id: int | None = None
    task_item_id: int | None = None
    job_id: str | None = None
    status: str = "processing"
    message: str = ""


class DocumentBatchProcessResponse(BaseModel):
    """批量处理响应"""
    task_id: int | None = None
    total: int
    success: int
    failed: int
    skipped: int
    results: list[DocumentBatchProcessResultItem] = Field(
        default_factory=list,
        description="逐文档结果（status: processing/failed/skipped）",
    )


# ========== 复审与生命周期（运营飞轮回补 2026-11-16） ==========

class DocumentReviewResponse(BaseModel):
    """文档复审状态（周期/下次复审时间/回退默认周期）。"""

    model_config = ConfigDict(from_attributes=True)

    document_id: int = Field(..., description="文档 ID")
    review_cycle_days: int | None = Field(None, description="文档复审周期（天）；None=用空间默认")
    next_review_at: datetime | None = Field(None, description="下次复审时间；None=未排期")
    fallback_cycle_days: int = Field(..., description="空间默认回退周期（天），配置面")


class DocumentReviewSettingsUpdateRequest(BaseModel):
    """设置文档复审周期。"""

    review_cycle_days: int | None = Field(
        None,
        ge=1,
        le=3650,
        description="复审周期（天）；传 null 清除，回退空间默认",
    )


class DocumentLifecycleActionRequest(BaseModel):
    """生命周期手动动作（归档/恢复）。"""

    action: Literal["archive", "reactivate"] = Field(..., description="动作：archive 归档下线 / reactivate 恢复召回")


class DocumentLifecycleActionResponse(BaseModel):
    """生命周期动作结果。"""

    model_config = ConfigDict(from_attributes=True)

    document_id: int = Field(..., description="文档 ID")
    lifecycle_status: str = Field(..., description="动作后的生命周期状态")


class PlaybackTicketResponse(BaseModel):
    """视频播放票据（H-03：短期作用域收窄凭证，替代 access token 拼进媒体 URL）"""

    model_config = ConfigDict(from_attributes=True)

    ticket: str = Field(
        ...,
        description="播放票据；TTL 内可复用（<video> 拖动进度条会发多次 Range 子请求）",
    )
    expires_in: int = Field(..., description="票据有效期（秒）")
