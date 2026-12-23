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

# 生成参数快照默认（跨协议统一键，2026-12-23）：调用显式参数 > 快照默认 > 类默认。
# 浮点键合法区间外显式报错（与数值键同哲学）；stop 为 list[str] 或 str。
_GEN_FLOAT_RANGES: dict[str, tuple[float, float]] = {
    "temperature": (0.0, 2.0),
    "top_p": (0.0, 1.0),
}
_GEN_INT_RANGES: dict[str, tuple[int, int]] = {
    "max_tokens": (1, 65536),
    "seed": (-2**31, 2**31 - 1),
}
# 快照透传键（2026-12-23）：值必须是 JSON 对象（dict）。
# 运行时整包并入调用（options → ollama options；extra_body/default_headers/
# default_query → openai 兼容家族请求/SDK 构造）；写错形态（字符串/数字/数组）
# 会被运行时静默忽略——声明即意图，边界层显式报错而非静默失效
# （与 _guard_declared_enum_values 同哲学）。
_SNAPSHOT_OBJECT_KEYS: tuple[str, ...] = (
    "extra_body",
    "client",
)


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

    @field_validator('extra_config', check_fields=False)
    @classmethod
    def _guard_snapshot_object_keys(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        """快照透传键（options/extra_body）须为 JSON 对象（dict）。

        运行时把这两个键整包并入调用（options → Ollama options；extra_body →
        openai 兼容家族 extra_body），写错形态（字符串/数组/数字）会被运行时
        isinstance 静默忽略——用户显式填了键就是明确的意图表达，边界层显式
        报错而非静默失效（与 _guard_declared_enum_values 同哲学）。
        """
        if not v:
            return v
        for key in _SNAPSHOT_OBJECT_KEYS:
            if key in v and not isinstance(v[key], dict):
                raise ValueError(
                    f"扩展配置 {key} 须为 JSON 对象（如 {{\"top_k\": 20}}），"
                    f"收到 {v[key]!r}"
                )
        for key, (lo, hi) in _GEN_FLOAT_RANGES.items():
            if key in v:
                fv = v[key]
                if isinstance(fv, bool) or not isinstance(fv, (int, float)) or not (lo <= fv <= hi):
                    raise ValueError(
                        f"扩展配置 {key} 须为 [{lo}, {hi}] 内数字，收到 {fv!r}"
                    )
        for key, (lo, hi) in _GEN_INT_RANGES.items():
            if key in v:
                iv = v[key]
                if isinstance(iv, bool) or not isinstance(iv, int) or not (lo <= iv <= hi):
                    raise ValueError(
                        f"扩展配置 {key} 须为 [{lo}, {hi}] 内整数，收到 {iv!r}"
                    )
        if "stop" in v and not isinstance(v["stop"], (str, list)):
            raise ValueError(
                f"扩展配置 stop 须为字符串或字符串数组，收到 {v['stop']!r}"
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
            "auth_type/think 怪癖声明）；anthropic 协议下 auth_type 指定凭据头语义："
            "api_key=x-api-key 头（默认），bearer=Authorization Bearer 头"
            "（coding-plan token 类凭据需显式声明）；ollama 协议下 think=false "
            "强制关闭思考型模型（qwen3.5 等）的思考，缺省跟随 Ollama 服务端默认"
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
        description="扩展配置（如 stream_only/force_thinking/think 怪癖声明）；仅后端内部与测试请求使用",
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
    dimension: int | None = Field(
        default=None,
        description="向量维度（仅 embedding 类型；保存/测试连接时自动探测写入）",
    )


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


class ModelProviderListResponse(BaseModel):
    """厂商目录列表响应"""

    items: list[ModelProviderInfo] = Field(default_factory=list, description="厂商清单（声明顺序）")


# ========== 模型实例（Provider→实例→模型 三层的实例层） ==========

class SetDefaultModelRequest(BaseModel):
    """设置默认模型请求"""

    model_type: str = Field(..., description="模型类型: llm/embedding/rerank/vlm_image/vlm_video/asr")

    @field_validator('model_type')
    @classmethod
    def validate_model_type(cls, v: str) -> str:
        return validate_model_type_value(v)
