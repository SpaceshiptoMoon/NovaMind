"""
Document task schemas.
"""
from datetime import datetime
from typing import Any

from novamind.features.knowledge_space.schemas.serializers import serialize_status_int
from pydantic import BaseModel, ConfigDict, Field, field_serializer


class DocumentTaskItemResponse(BaseModel):
    """文档任务项响应（document_task_items 行 + 后端填充的文档名）。"""
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., description="任务项ID")
    task_id: int = Field(..., description="任务ID")
    document_id: int = Field(..., description="文档ID")
    document_name: str | None = Field(None, description="文档名（由后端按 document_id 关联 Documents.filename 填充，前端展示用）")
    kb_id: int = Field(..., description="知识库ID")
    space_id: int = Field(..., description="空间ID")
    status: int = Field(..., description="任务项状态")
    job_id: str | None = Field(None, description="arq job ID")
    step_progress: dict[str, Any] | None = Field(None, description="步骤进度")
    pipeline_result: dict[str, Any] | None = Field(None, description="处理结果")
    error_message: str | None = Field(None, description="错误信息")
    retry_count: int = Field(default=0, description="自动重试次数")
    queued_at: datetime | None = Field(None, description="入队时间")
    started_at: datetime | None = Field(None, description="开始处理时间")
    completed_at: datetime | None = Field(None, description="完成时间")
    created_at: datetime = Field(..., description="创建时间")
    updated_at: datetime = Field(..., description="更新时间")

    @field_serializer("status")
    def serialize_status(self, value) -> int:
        return serialize_status_int(value, default=0)


class DocumentTaskResponse(BaseModel):
    """文档任务批次响应（document_tasks 行 + 子任务项列表）。"""
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., description="任务ID")
    space_id: int = Field(..., description="空间ID")
    kb_id: int = Field(..., description="知识库ID")
    creator_id: int = Field(..., description="创建人ID")
    action: int = Field(..., description="任务动作")
    status: int = Field(..., description="任务状态")
    pipeline_config: dict[str, Any] | None = Field(None, description="处理配置快照")
    total_count: int = Field(..., description="文档总数")
    processed_count: int | None = Field(None, description="已处理文档数 completed+failed+cancelled")
    task_summary: dict[str, Any] | None = Field(None, description="任务汇总")
    note: str | None = Field(None, description="任务说明")
    error_message: str | None = Field(None, description="任务级错误")
    started_at: datetime | None = Field(None, description="开始时间")
    completed_at: datetime | None = Field(None, description="完成时间")
    created_at: datetime = Field(..., description="创建时间")
    updated_at: datetime = Field(..., description="更新时间")
    items: list[DocumentTaskItemResponse] = Field(default_factory=list, description="任务子项")

    @field_serializer("action", "status")
    def serialize_int_enum(self, value) -> int:
        """action/status 枚举序列化为 int（None 兜底 0）。

        Args:
            value: 待序列化的枚举或整数。

        Returns:
            枚举取其 value；整数原样返回；None 兜底 0。
        """
        if hasattr(value, "value"):
            return value.value
        return int(value) if value is not None else 0


class DocumentTaskListResponse(BaseModel):
    """批次列表分页响应。"""
    items: list[DocumentTaskResponse] = Field(..., description="任务列表")
    total: int = Field(..., description="当前筛选口径下的批次总数")
    status_counts: dict[str, int] = Field(
        default_factory=dict,
        description="各筛选口径的批次总数（all/active/completed/failed），筛选器徽标用",
    )


class DocumentTaskItemListResponse(BaseModel):
    """任务项列表分页响应。"""
    items: list[DocumentTaskItemResponse] = Field(..., description="任务项列表")
    total: int = Field(..., description="总数")


class DocumentTaskBatchResponse(DocumentTaskResponse):
    """批次响应别名（与 DocumentTaskResponse 结构一致，兼容旧调用方）。"""
    pass


class DocumentTaskBatchListResponse(DocumentTaskListResponse):
    """批次列表响应别名。"""
    pass


class DocumentTaskBatchCancelResponse(BaseModel):
    """批次取消响应。"""
    task_id: int = Field(..., description="批次ID")
    cancelled: int = Field(..., description="实际取消的活跃任务项数")
    status: int = Field(..., description="刷新后的批次状态（BatchStatus）")
    message: str = Field(default="取消信号已发送", description="结果说明")


class TaskStatusResponse(BaseModel):
    """单文档当前处理状态响应（轮询用）。"""
    document_id: int = Field(..., description="文档ID")
    status: int = Field(..., description="当前状态")
    status_name: str = Field(..., description="状态名")
    step_progress: dict[str, Any] | None = Field(None, description="步骤进度")
    error_message: str | None = Field(None, description="错误信息")
