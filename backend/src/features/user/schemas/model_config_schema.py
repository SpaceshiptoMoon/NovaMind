"""用户模型配置 Schema：凭证分离设计，模型名称引用 + extra_config 扩展。"""
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from novamind.features.user.model_provider_catalog import MODEL_TYPES
from pydantic import BaseModel, ConfigDict, Field, field_validator

# 模型类型白名单单一来源（厂商目录 MODEL_TYPES），四类请求校验器共享
_ALLOWED_MODEL_TYPES = set(MODEL_TYPES)


def validate_model_type_value(v: str) -> str:
    """校验模型类型属目录白名单并归一为小写。

    Args:
        v: 待校验的模型类型字符串。

    Returns:
        归一为小写后的模型类型。

    Raises:
        ValueError: 不在白名单内。
    """
    lowered = v.lower()
    if lowered not in _ALLOWED_MODEL_TYPES:
        raise ValueError(f"不支持的模型类型: {v}，支持的类型: {sorted(_ALLOWED_MODEL_TYPES)}")
    return lowered

# ========== 凭据/端点通用格式守卫（mixin） ==========

# 声明类枚举键 → 合法值集合。与 quirks 层的覆盖白名单保持同源语义：
# 边界显式拒绝非法值（fail fast），不再静默吞掉让错误漏到厂商侧变成神秘 401。
_DECLARED_ENUM_KEYS: dict[str, frozenset[str]] = {
    "auth_type": frozenset({"api_key", "bearer"}),
}

# 数值型扩展配置键 → (下界, 上界) 闭区间。bool/非整数/越界一律显式报错：
# "timeout": null 会直达 httpx 变无限超时（None 不触发 .get 默认值），
# "max_concurrent": 0 会构造出 asyncio.Semaphore(0) 永久挂起（audit M-11）。
# max_retries=0 合法（表示禁用重试），故下界含 0；超时上界 1 小时已是极宽松上界。
_EXTRA_CONFIG_RANGES: dict[str, tuple[int, int]] = {
    "timeout": (1, 3600),
    "max_retries": (0, 10),
    "max_concurrent": (1, 100),
}


class _CredentialGuards(BaseModel):
    """凭据/端点/声明字段的通用格式守卫（厂商无关）。

    拦截「字段互串」类输入错误（如把 Base URL 粘进 API Key 框）与非法声明值，
    在系统边界 fail fast 并给出可读报错，而不是放行到厂商侧变成鉴权失败。

    note: 字段在子类上定义，校验器用 ``check_fields=False`` 声明后由子类自动接入。
    """

    @field_validator('api_key', check_fields=False)
    @classmethod
    def _guard_api_key_not_url(cls, v: str | None) -> str | None:
        """API Key 槽位拒绝 URL 形状的值：凭据不会以 http(s):// 开头。"""
        if v and v.strip().lower().startswith(("http://", "https://")):
            raise ValueError(
                "API Key 字段填入了 URL——请填凭据本体（API Key 或 token），"
                "Base URL 请填到 Base URL 字段"
            )
        return v

    @field_validator('base_url', check_fields=False)
    @classmethod
    def _guard_base_url_scheme(cls, v: str | None) -> str | None:
        """Base URL 必须是 http(s) 地址：拦截把 URL 粘进其他字段后的连锁互串。"""
        if v and not v.strip().lower().startswith(("http://", "https://")):
            raise ValueError(
                f"Base URL 须以 http:// 或 https:// 开头，收到: {v[:50]!r}"
            )
        return v

    @field_validator('extra_config', check_fields=False)
    @classmethod
    def _guard_declared_enum_values(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        """声明类枚举键（auth_type 等）值必须在合法集合内，否则显式报错。

        与 quirks.resolve_quirks 的静默忽略不同：用户显式填了键就是明确的
        意图表达，拼错值应立刻报错而非静默落默认（那是排查地狱的源头）。
        """
        if not v:
            return v
        for key, allowed in _DECLARED_ENUM_KEYS.items():
            if key in v and v[key] not in allowed:
                raise ValueError(
                    f"扩展配置 {key}={v[key]!r} 非法，合法值: {sorted(allowed)}"
                )
        return v

    @field_validator('extra_config', check_fields=False)
    @classmethod
    def _guard_extra_config_numeric_ranges(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        """数值型扩展配置键（timeout/max_retries/max_concurrent）须为域内整数。

        bool 是 int 子类但语义不是数值，显式拒绝；None/非整数/越界同样显式
        报错（fail fast），不放行到 httpx/asyncio 构造层变成无限超时或零信号量
        挂起。service 读取点另有 _bounded_knob 二道闸兜底存量脏数据。
        """
        if not v:
            return v
        for key, (lo, hi) in _EXTRA_CONFIG_RANGES.items():
            if key not in v:
                continue
            value = v[key]
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(
                    f"扩展配置 {key} 须为整数，收到 {value!r}"
                    f"（{key}: null/小数/布尔均不合法）"
                )
            if not (lo <= value <= hi):
                raise ValueError(
                    f"扩展配置 {key}={value} 越界，合法范围 [{lo}, {hi}]"
                )
        return v


# ========== 请求/响应模型 ==========

class ModelConfigBase(_CredentialGuards, BaseModel):
    """模型配置基础字段"""

    model_type: str = Field(
        ...,
        description="模型类型: llm/embedding/rerank/vlm_image/vlm_video/asr",
        examples=["llm", "embedding", "rerank"]
    )
    protocol: str = Field(
        ...,
        description="通信协议: openai/qwen_video/anthropic/ollama；rerank 类型为 cohere（/rerank schema 定义者）",
        min_length=1,
        max_length=50,
        examples=["openai", "qwen_video", "anthropic"]
    )
    model: str = Field(
        ...,
        description="模型名称",
        examples=["gpt-4o", "text-embedding-3-small"]
    )
    base_url: str | None = Field(
        None,
        description="API Base URL",
        examples=["https://api.openai.com/v1"]
    )
    api_key: str | None = Field(
        None,
        description="API Key",
        examples=["sk-xxxxxxxx"]
    )
    extra_config: dict[str, Any] | None = Field(
        None,
        description=(
            "扩展配置（如 dimension、timeout、stream_only/force_thinking/"
            "auth_type 怪癖声明）；anthropic 协议下 auth_type 指定凭据头语义："
            "api_key=x-api-key 头（默认），bearer=Authorization Bearer 头"
            "（coding-plan token 类凭据需显式声明）"
        ),
        examples=[
            {"dimension": 1024, "endpoint": "https://custom.api"},
            {"auth_type": "bearer"},
        ],
    )

    @field_validator('model_type')
    @classmethod
    def validate_model_type(cls, v: str) -> str:
        return validate_model_type_value(v)


class ModelConfigCreate(ModelConfigBase):
    """创建模型配置请求"""


class ModelConfigUpdate(_CredentialGuards, BaseModel):
    """更新模型配置请求"""

    protocol: str | None = Field(
        None,
        description="通信协议",
        min_length=1,
        max_length=50
    )
    model: str | None = Field(None, description="模型名称")
    base_url: str | None = Field(None, description="API Base URL")
    api_key: str | None = Field(None, description="API Key")
    extra_config: dict[str, Any] | None = Field(None, description="扩展配置")


class ModelConfigResponse(BaseModel):
    """模型配置响应（API Key 已脱敏）"""

    id: int = Field(..., description="配置 ID")
    user_id: int = Field(..., description="用户 ID")
    model_type: str = Field(..., description="模型类型")
    protocol: str = Field(..., description="通信协议")
    model: str = Field(..., description="模型名称")
    base_url: str | None = Field(None, description="API Base URL（实例绑定行取实例值）")
    api_key: str | None = Field(None, description="API Key（已脱敏）")
    extra_config: dict[str, Any] | None = Field(None, description="扩展配置")
    instance_id: int | None = Field(None, description="所属模型实例 ID；NULL=经典内联凭据行")
    provider: str | None = Field(None, description="厂商目录键（实例绑定行取实例值，内联行为 None）")
    is_default: bool = Field(False, description="是否为该模型类型下的显式默认模型")
    created_at: datetime = Field(..., description="创建时间")
    updated_at: datetime = Field(..., description="更新时间")

    model_config = ConfigDict(from_attributes=True)


class ModelConfigListResponse(BaseModel):
    """模型配置列表响应"""

    total: int = Field(..., description="总数")
    items: list[ModelConfigResponse] = Field(..., description="配置列表")


# ========== 连接测试 ==========

class ModelTestRequest(_CredentialGuards, BaseModel):
    """模型连接测试请求"""

    model_type: str = Field(
        ...,
        description="模型类型: llm/embedding/rerank/vlm_image/vlm_video/asr"
    )
    protocol: str = Field(
        default="openai",
        description="通信协议: openai/anthropic/ollama"
    )
    model: str = Field(
        ...,
        description="模型名称"
    )
    base_url: str | None = Field(
        None,
        description="API Base URL"
    )
    api_key: str = Field(
        ...,
        description="API Key"
    )
    extra_config: dict[str, Any] | None = Field(
        None,
        description="扩展配置（如 stream_only/force_thinking 怪癖声明）；仅后端内部与测试请求使用",
    )

    @field_validator('model_type')
    @classmethod
    def validate_model_type(cls, v: str) -> str:
        return validate_model_type_value(v)


class ModelTestResponse(BaseModel):
    """模型连接测试响应"""

    success: bool = Field(..., description="测试是否成功")
    message: str = Field(..., description="测试结果消息")
    latency_ms: float | None = Field(None, description="响应延迟（毫秒）")
    detected_dimension: int | None = Field(None, description="自动检测的 Embedding 向量维度")


# ========== 可用模型列表 ==========

class ModelConfigAvailableModelsResponse(BaseModel):
    """可用模型列表响应（供前端下拉框）"""

    llm: list[str] = Field(default_factory=list, description="可用的 LLM 模型名称")
    embedding: list[str] = Field(default_factory=list, description="可用的 Embedding 模型名称")
    rerank: list[str] = Field(default_factory=list, description="可用的 Rerank 模型名称")
    vlm_image: list[str] = Field(default_factory=list, description="可用的 VLM 图片理解模型名称")
    vlm_video: list[str] = Field(default_factory=list, description="可用的 VLM 视频理解模型名称")
    asr: list[str] = Field(default_factory=list, description="可用的 ASR 语音识别模型名称")


class ModelInfo(BaseModel):
    """模型信息"""

    model: str = Field(..., description="模型名称")
    protocol: str = Field(..., description="通信协议")


class AvailableModelsWithInfoResponse(BaseModel):
    """可用模型详细信息响应"""

    llm: list[ModelInfo] = Field(default_factory=list, description="LLM 模型列表")
    embedding: list[ModelInfo] = Field(default_factory=list, description="Embedding 模型列表")
    rerank: list[ModelInfo] = Field(default_factory=list, description="Rerank 模型列表")
    vlm_image: list[ModelInfo] = Field(default_factory=list, description="VLM 图片理解模型列表")
    vlm_video: list[ModelInfo] = Field(default_factory=list, description="VLM 视频理解模型列表")
    asr: list[ModelInfo] = Field(default_factory=list, description="ASR 语音识别模型列表")


@dataclass
class ModelCredentials:
    """模型凭证（用于创建 AI 客户端）。批次 3.6 从 shared/model_config_ports.py 迁入。"""

    protocol: str
    model: str
    api_key: str | None = None
    base_url: str | None = None
    extra_config: dict | None = None


# ========== 厂商目录（后端权威清单，经 API 下发前端） ==========

class ModelProviderInfo(BaseModel):
    """厂商目录条目（附当前用户实例统计）"""

    provider: str = Field(..., description="厂商目录键（实例落库值）")
    label: str = Field(..., description="展示名")
    protocol: str = Field(..., description="主通信协议")
    model_types: list[str] = Field(..., description="支持的模型类型白名单（注册表单类型下拉数据源）")
    base_url: str | None = Field(None, description="默认 Base URL；None=无公共端点须用户填")
    base_url_required: bool = Field(False, description="Base URL 是否必填")
    api_key_required: bool = Field(True, description="API Key 是否必填")
    doc_link: str | None = Field(None, description="厂商文档/取 Key 页外链")
    model_placeholder: str | None = Field(None, description="模型名输入框示例")
    type_protocols: dict[str, str] = Field(
        default_factory=dict,
        description="模型类型→协议覆盖表（该类型实际使用的协议；未列出的类型走主协议）",
    )
    has_instance: bool = Field(False, description="当前用户是否已建该厂商实例（侧栏绿点）")
    instance_count: int = Field(0, description="当前用户在该厂商下的实例数")


class ModelProviderListResponse(BaseModel):
    """厂商目录列表响应"""

    items: list[ModelProviderInfo] = Field(default_factory=list, description="厂商清单（声明顺序）")


# ========== 模型实例（Provider→实例→模型 三层的实例层） ==========

class ModelInstanceCreate(_CredentialGuards, BaseModel):
    """创建模型实例请求"""

    provider: str = Field(
        ...,
        description="厂商目录键，必须在厂商目录内",
        min_length=1,
        max_length=50,
        examples=["openai", "deepseek", "ollama"],
    )
    name: str = Field(
        ...,
        description="实例名称（同用户同厂商下唯一，如 主账号/备用）",
        min_length=1,
        max_length=100,
    )
    base_url: str | None = Field(None, description="API Base URL（自建网关/本地推理必填）")
    api_key: str | None = Field(None, description="API Key（本地/无鉴权网关可空）")
    extra_config: dict[str, Any] | None = Field(
        None,
        description="实例级扩展配置（如 auth_type）；模型行 extra_config 可按键覆盖",
    )


class ModelInstanceUpdate(_CredentialGuards, BaseModel):
    """更新模型实例请求（api_key 留空 = 沿用原值）"""

    name: str | None = Field(None, description="实例名称", min_length=1, max_length=100)
    base_url: str | None = Field(None, description="API Base URL")
    api_key: str | None = Field(None, description="API Key（空串/None 均表示沿用原值）")
    extra_config: dict[str, Any] | None = Field(None, description="实例级扩展配置")


class ModelInstanceResponse(BaseModel):
    """模型实例响应（API Key 已脱敏，eager 携带其下模型行）"""

    id: int = Field(..., description="实例 ID")
    user_id: int = Field(..., description="用户 ID")
    provider: str = Field(..., description="厂商目录键")
    label: str = Field(..., description="厂商展示名")
    name: str = Field(..., description="实例名称")
    protocol: str = Field(..., description="通信协议（创建时从目录固化）")
    base_url: str | None = Field(None, description="API Base URL")
    api_key: str | None = Field(None, description="API Key（已脱敏）")
    api_key_configured: bool = Field(False, description="是否已配置 API Key")
    extra_config: dict[str, Any] | None = Field(None, description="实例级扩展配置")
    models: list[ModelConfigResponse] = Field(default_factory=list, description="实例下的模型行")
    created_at: datetime = Field(..., description="创建时间")
    updated_at: datetime = Field(..., description="更新时间")

    model_config = ConfigDict(from_attributes=True)


class ModelInstanceListResponse(BaseModel):
    """模型实例列表响应"""

    total: int = Field(..., description="实例总数")
    items: list[ModelInstanceResponse] = Field(..., description="实例列表")


class AddInstanceModelRequest(_CredentialGuards, BaseModel):
    """在实例下注册模型请求（凭据从实例取，不允许行内凭据）"""

    model_type: str = Field(..., description="模型类型: llm/embedding/rerank/vlm_image/vlm_video/asr")
    model: str = Field(..., description="模型名称", min_length=1, max_length=100)
    extra_config: dict[str, Any] | None = Field(
        None,
        description="模型级扩展配置（dimension/timeout/quirks 覆盖等），按键覆盖实例级",
    )

    @field_validator('model_type')
    @classmethod
    def validate_model_type(cls, v: str) -> str:
        return validate_model_type_value(v)


class SetDefaultModelRequest(BaseModel):
    """设置默认模型请求"""

    model_type: str = Field(..., description="模型类型: llm/embedding/rerank/vlm_image/vlm_video/asr")

    @field_validator('model_type')
    @classmethod
    def validate_model_type(cls, v: str) -> str:
        return validate_model_type_value(v)
