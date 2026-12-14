"""空间 Schema：知识空间请求/响应模型，字段命名与 KnowledgeSpace 模型一致（visibility/config/status 语义见模型层）。"""

import json
from datetime import datetime
from typing import Any

# 从模型层导入枚举（避免重复定义，保持一致）
from novamind.features.knowledge_space.models.knowledge_space import (
    SpaceVisibility,
)
from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator
from novamind.features.knowledge_space.schemas.serializers import serialize_status_int


class SpaceEmbeddingConfig(BaseModel):
    """空间级 Embedding 配置（dimension 由后端自动从模型配置表读取，前端无需传入）"""
    model: str | None = Field(default=None, description="Embedding 模型名称")
    batch_size: int = Field(default=32, ge=1, le=128, description="批处理大小")
    normalize: bool = Field(default=True, description="是否归一化")


class SpaceLLMConfig(BaseModel):
    """空间默认 LLM 配置（用于问题生成、查询改写、摘要等语言任务）"""
    model: str | None = Field(default=None, description="LLM 模型名称")


class SpaceASRConfig(BaseModel):
    """空间默认 ASR 配置（用于音频 → 文字转写）"""
    model: str | None = Field(default=None, description="ASR 模型名称（如 whisper-1）")


class SpaceVLMConfig(BaseModel):
    """空间默认 VLM 配置（用于图片/视频帧 → 文字描述）"""
    model: str | None = Field(default=None, description="VLM 模型名称")


class SpaceConfig(BaseModel):
    """空间配置（对应模型中的 config JSON 字段）"""
    description: str | None = Field(default="", max_length=2000, description="空间描述")
    tags: list[str] = Field(default_factory=list, max_length=20, description="标签（最多20个）")
    # Embedding 配置（空间级别，所有知识库共享）
    embedding: SpaceEmbeddingConfig | None = Field(default=None, description="Embedding 配置")
    # LLM 配置（问题生成、查询改写、摘要等）
    llm: SpaceLLMConfig | None = Field(default=None, description="默认 LLM 配置")
    # ASR 配置（音频转文字）
    asr: SpaceASRConfig | None = Field(default=None, description="默认 ASR 配置")
    # VLM 配置（图片/视频帧描述，暂未启用）
    vlm: SpaceVLMConfig | None = Field(default=None, description="默认 VLM 配置（暂未启用）")
    # 存储配置
    storage: dict[str, Any] | None = Field(None, description="存储配置")
    # UI 配置
    ui: dict[str, Any] | None = Field(None, description="UI配置")
    # 默认配置
    defaults: dict[str, Any] | None = Field(None, description="默认配置")
    # 限制配置
    limits: dict[str, Any] | None = Field(None, description="限制配置")

    @field_validator('storage', 'ui', 'defaults', 'limits')
    @classmethod
    def validate_json_field_size(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        """验证 JSON 字段序列化后不超过 10KB，防止存储超大配置。

        Args:
            v: 待校验的字段值，None 直接放行。

        Returns:
            原值透传；超限抛 ValidationError。
        """
        if v is not None:
            serialized = json.dumps(v, ensure_ascii=False)
            if len(serialized) > 10240:
                raise ValueError("JSON 配置字段不能超过 10KB")
        return v


class SpaceCreate(BaseModel):
    """创建空间请求"""
    name: str = Field(..., min_length=1, max_length=100, description="空间名称")
    visibility: SpaceVisibility = Field(default=SpaceVisibility.PRIVATE, description="可见性: 0-私有, 1-团队, 2-公开")
    config: SpaceConfig | None = Field(None, description="空间配置")


class SpaceUpdate(BaseModel):
    """更新空间请求"""
    name: str | None = Field(None, min_length=1, max_length=100, description="空间名称")
    visibility: SpaceVisibility | None = Field(None, description="可见性: 0-私有, 1-团队, 2-公开")
    config: SpaceConfig | None = Field(None, description="空间配置")


class SpaceAccessInfo(BaseModel):
    """空间访问上下文摘要（后端 resolve_space_access 判定结果的透出）。

    前端按钮/入口渲染只看这份上下文（UI=API 同源），不得自行推断角色。
    """

    can_read: bool = Field(True, description="当前用户是否可读空间内容")
    is_member: bool = Field(False, description="当前用户是否为空间 ACTIVE 成员")
    effective_role: int | None = Field(
        None, description="生效空间角色: 0-查看者, 1-编辑者, 2-管理员；非成员为 null"
    )


class SpaceResponse(BaseModel):
    """空间响应"""
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., description="空间ID")
    name: str = Field(..., description="空间名称")
    owner_id: int = Field(..., description="创建者ID")
    visibility: int = Field(..., description="可见性: 0-私有, 1-团队, 2-公开")
    config: dict[str, Any] | None = Field(None, description="空间配置")
    status: int = Field(..., description="状态: 1-活跃, 2-归档, 3-删除")
    created_at: datetime = Field(..., description="创建时间")
    updated_at: datetime = Field(..., description="更新时间")
    access: SpaceAccessInfo | None = Field(
        None, description="当前用户对该空间的访问上下文（列表端点可能省略）"
    )

    @field_serializer('visibility')
    def serialize_visibility(self, value) -> int:
        """序列化可见性枚举为整数。

        Args:
            value: 待序列化的可见性值，可能是枚举、整数或 None。

        Returns:
            枚举取其 value；整数原样返回；None 兜底 0（私有）。
        """
        if hasattr(value, 'value'):
            return value.value
        return int(value) if value is not None else 0

    @field_serializer('status')
    def serialize_status(self, value) -> int:
        return serialize_status_int(value, default=1)

    def get_description(self) -> str:
        """获取描述（从 config 中提取）"""
        if self.config:
            return self.config.get("description", "")
        return ""


class SpaceListResponse(BaseModel):
    """空间列表响应"""
    items: list[SpaceResponse] = Field(..., description="空间列表")
    total: int = Field(..., description="总数")
    skip: int = Field(..., description="跳过数量")
    limit: int = Field(..., description="返回数量")


# ========== 配置管理 Schema ==========


class SpaceConfigUpdate(BaseModel):
    """空间配置部分更新请求（深度合并，只传要改的字段）

    注意：
    - 数据类型（space_type）已下放到知识库级别配置，不在空间层面管理。
    - 解析配置（parsing）和切分配置（splitting）属于知识库级别，请通过
      PATCH /spaces/{space_id}/knowledge-bases/{kb_id}/config 更新。
    - 此接口不接受 parsing、splitting、question_generation 字段。
    """
    description: str | None = Field(None, max_length=2000, description="空间描述")
    tags: list[str] | None = Field(None, max_length=20, description="标签")
    embedding: SpaceEmbeddingConfig | None = Field(None, description="Embedding 配置")
    llm: SpaceLLMConfig | None = Field(None, description="默认 LLM 配置")
    asr: SpaceASRConfig | None = Field(None, description="默认 ASR 配置")
    vlm: SpaceVLMConfig | None = Field(None, description="默认 VLM 配置")
    defaults: dict[str, Any] | None = Field(None, description="默认配置")
    limits: dict[str, Any] | None = Field(None, description="限制配置")

    @field_validator('defaults', 'limits')
    @classmethod
    def validate_json_field_size(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        """验证 JSON 字段序列化后不超过 10KB。

        Args:
            v: 待校验的字段值，None 直接放行。

        Returns:
            原值透传；超限抛 ValidationError。
        """
        if v is not None:
            serialized = json.dumps(v, ensure_ascii=False)
            if len(serialized) > 10240:
                raise ValueError("JSON 配置字段不能超过 10KB")
        return v


class SpaceConfigResponse(BaseModel):
    """空间配置响应"""
    space_id: int = Field(..., description="空间ID")
    name: str = Field(..., description="空间名称")
    config: SpaceConfig = Field(..., description="完整配置")
    stats: dict[str, Any] = Field(..., description="统计信息")
