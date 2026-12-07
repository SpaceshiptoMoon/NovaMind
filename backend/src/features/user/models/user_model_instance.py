"""用户模型实例 ORM 模型：厂商接入点——一份 API Key/Base URL 供多个模型行共享。"""
from typing import Any

from novamind.core.database.base import BaseModel
from sqlalchemy import JSON, BigInteger, Column, ForeignKey, Index, Integer, String


class UserModelInstance(BaseModel):
    """
    用户模型实例表

    一条实例 = 一个厂商接入点（provider + 实例名 + 凭据），
    其下可挂多个 user_model_configs 模型行（经 instance_id 引用），
    避免同一厂商的每个模型重复录入 API Key/Base URL。

    注意：protocol 在创建时从厂商目录固化到行上，
    凭证解析不依赖目录数据（目录仅影响注册期 UX）。
    """
    __tablename__ = "user_model_instances"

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

    # ========== 实例信息 ==========
    provider = Column(
        String(50),
        nullable=False,
        comment="厂商目录键（如 openai/deepseek/ollama），创建时必须在目录内"
    )
    name = Column(String(100), nullable=False, comment="实例名称（用户自定义，如 主账号/备用）")
    protocol = Column(
        String(50),
        nullable=False,
        comment="通信协议（创建时从厂商目录固化；运行时解析不查目录）"
    )
    base_url = Column(String(500), nullable=True, comment="API Base URL")
    api_key = Column(String(500), nullable=True, comment="API Key（加密存储）")

    # ========== 扩展信息 ==========
    extra_config = Column(
        JSON,
        nullable=True,
        comment="实例级扩展配置（如 auth_type）；模型行 extra_config 可按键覆盖"
    )

    # ========== 索引与约束 ==========
    __table_args__ = (
        # 同一用户同一厂商下实例名唯一
        Index("uq_user_provider_instance_name", "user_id", "provider", "name", unique=True),
        {"comment": "用户模型实例表：厂商接入点凭据，供多个模型配置行共享"},
    )

    def __repr__(self) -> str:
        return (
            f"<UserModelInstance(id={self.id}, user_id={self.user_id}, "
            f"provider={self.provider}, name={self.name})>"
        )

    def get_extra(self, key: str, default: Any = None) -> Any:
        """获取实例级扩展配置 extra_config 中的值。

        Args:
            key: 扩展配置键名。
            default: 键缺失或 extra_config 为空时的返回值，默认 None。

        Returns:
            键对应值或 default。
        """
        if self.extra_config is None:
            return default
        return self.extra_config.get(key, default)
