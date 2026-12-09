"""用户模型配置 ORM 模型：凭证分离——按模型名引用，凭据来自实例层或经典内联。"""
from enum import IntEnum
from typing import Any

from novamind.core.database.base import BaseModel
from sqlalchemy import JSON, BigInteger, Boolean, Column, ForeignKey, Index, Integer, String


class ModelType(IntEnum):
    """模型类型枚举（vlm 按输入模态拆分：图片流/视频流各自选型，互不混用）"""
    LLM = 1                  # 大语言模型（纯文本）
    EMBEDDING = 2            # 向量化模型
    RERANK = 3               # 重排序模型
    VLM_IMAGE = 4            # 视觉语言模型——图片理解（历史上 VLM=4 的多数行属此 semantics）
    # 5 已废弃（原 MULTIMODAL_EMBEDDING），保留编号不重用避免数据库冲突
    ASR = 6                  # 语音识别模型（Whisper等）
    VLM_VIDEO = 7            # 视觉语言模型——视频理解（协议须 qwen_video；存量 4+qwen_video 行由启动迁移重分类）


class UserModelConfig(BaseModel):
    """
    用户模型配置表

    存储连接凭证，每条记录绑定具体用户
    """
    __tablename__ = "user_model_configs"

    # ========== 主键 ==========
    id = Column(BigInteger, primary_key=True, autoincrement=True)

    # ========== 用户关联 ==========
    user_id = Column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="用户ID"
    )

    # ========== 模型配置 ==========
    model_type = Column(Integer, nullable=False, comment="模型类型: 1-LLM, 2-Embedding, 3-Rerank, 4-VLM图片, 6-ASR, 7-VLM视频（存量 4+qwen_video 行由启动迁移重分类为 7）")
    protocol = Column(String(50), nullable=False, default="openai", comment="通信协议: openai/qwen_video/anthropic/ollama/local/dashscope（rerank 为 cohere；实例绑定行以实例为准，本列为历史快照）")
    model = Column(String(100), nullable=False, comment="模型名称（如 gpt-4o、embedding-3）")
    base_url = Column(String(500), nullable=True, comment="API Base URL（经典内联凭据行使用；实例绑定行为空）")
    api_key = Column(String(500), nullable=True, comment="API Key（加密存储；经典内联凭据行使用，实例绑定行为空）")

    # ========== 实例关联（Provider→实例→模型 三层） ==========
    instance_id = Column(
        BigInteger,
        ForeignKey("user_model_instances.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
        comment="所属模型实例ID；NULL=经典内联凭据行（凭据在本行）"
    )

    # ========== 默认模型标记 ==========
    is_default = Column(
        Boolean,
        nullable=False,
        default=False,
        comment="该模型类型下的显式默认模型；无标记时回落 created_at 最近一行"
    )

    # ========== 扩展信息 ==========
    extra_config = Column(JSON, nullable=True, comment="扩展配置（如 dimension、timeout、max_retries 等）")

    # 注意：created_at 和 updated_at 由 BaseModel 自动提供，无需重复定义

    # ========== 索引与约束 ==========
    __table_args__ = (
        # 同一用户下 (model_type, model) 唯一
        Index("idx_user_model_type_model", "user_id", "model_type", "model", unique=True),
        {"comment": "用户模型配置表，存储用户自定义的 LLM/Embedding/Rerank 模型连接凭证"},
    )

    def __repr__(self) -> str:
        return f"<UserModelConfig(id={self.id}, user_id={self.user_id}, type={self.model_type}, model={self.model})>"

    def get_extra(self, key: str, default: Any = None) -> Any:
        """获取扩展配置 extra_config 中的值。

        Args:
            key: 扩展配置键名。
            default: 键缺失或 extra_config 为空时的返回值，默认 None。

        Returns:
            键对应值或 default。
        """
        if self.extra_config is None:
            return default
        return self.extra_config.get(key, default)
