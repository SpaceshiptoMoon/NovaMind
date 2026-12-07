"""模型厂商目录：Provider→实例→模型三层注册的权威厂商清单（后端单一来源）。

目录是纯静态元数据（协议映射、默认 Base URL、文档链接等），经 API 下发前端驱动
注册表单——新增厂商只改本文件，前端零改动。运行时凭证解析不查目录
（实例行创建时已把 protocol 固化），目录仅影响注册期 UX。

model_types 必须严格对齐 ``shared/ai_models`` 各协议工厂注册表实际支持的组合：
- llm: openai/openai_video/anthropic/ollama/transformers
- embedding: openai/ollama/transformers
- rerank: openai/transformers
- vlm: 复用 llm 工厂（openai/openai_video/anthropic/ollama）
- asr: local/openai/dashscope
"""
from dataclasses import dataclass, field

# 模型类型白名单（与 model_config_schema 的校验同源）
MODEL_TYPES: tuple[str, ...] = ("llm", "embedding", "rerank", "vlm", "asr")


@dataclass(frozen=True)
class ModelProviderSpec:
    """单个厂商的注册元数据。

    Attributes:
        provider: 厂商目录键（实例行落库值，小写下划线风格，创建后不可改）。
        label: 展示名（前端侧栏/表单标题）。
        protocol: 主协议；模型行的实际协议按 ``type_protocols`` 先查再回落本值。
        model_types: 该厂商支持的模型类型白名单（注册表单的类型下拉数据源）。
        base_url: 默认 Base URL；None 表示无公共端点（自建/本地，须用户填）。
        base_url_required: Base URL 是否必填（自建网关/本地推理为 True）。
        api_key_required: API Key 是否必填（本地推理/无鉴权网关为 False）。
        doc_link: 厂商文档/取 Key 页外链；None 表示无。
        model_placeholder: 模型名输入框 placeholder 示例。
        type_protocols: 模型类型 → 协议覆盖表（如 OpenAI 系 vlm 走 openai_video）。
    """

    provider: str
    label: str
    protocol: str
    model_types: tuple[str, ...]
    base_url: str | None = None
    base_url_required: bool = False
    api_key_required: bool = True
    doc_link: str | None = None
    model_placeholder: str | None = None
    type_protocols: dict[str, str] = field(default_factory=dict)

    def resolve_protocol(self, model_type: str) -> str:
        """解析指定模型类型应使用的通信协议。

        Args:
            model_type: 模型类型（llm/embedding/rerank/vlm/asr）。

        Returns:
            type_protocols 命中的覆盖协议，否则返回厂商主协议。
        """
        return self.type_protocols.get(model_type, self.protocol)


# 厂商清单。type_protocols 统一给 OpenAI 系 vlm 挂 openai_video：
# OpenAICompatibleVideoLLM 继承 OpenAICompatibleLLM（文本/图片完全兼容），
# 是严格超集——图片 VLM 不受影响，视频 VLM（video_native → frame_seq 降级链）可用。
_PROVIDER_SPECS: tuple[ModelProviderSpec, ...] = (
    ModelProviderSpec(
        provider="openai",
        label="OpenAI",
        protocol="openai",
        model_types=("llm", "vlm", "embedding", "asr"),
        base_url="https://api.openai.com/v1",
        doc_link="https://platform.openai.com/api-keys",
        model_placeholder="gpt-4o-mini",
        type_protocols={"vlm": "openai_video"},
    ),
    ModelProviderSpec(
        provider="anthropic",
        label="Anthropic",
        protocol="anthropic",
        model_types=("llm", "vlm"),
        base_url="https://api.anthropic.com",
        doc_link="https://console.anthropic.com/settings/keys",
        model_placeholder="claude-sonnet-4-5",
    ),
    ModelProviderSpec(
        provider="deepseek",
        label="DeepSeek",
        protocol="openai",
        model_types=("llm",),
        base_url="https://api.deepseek.com/v1",
        doc_link="https://platform.deepseek.com/api_keys",
        model_placeholder="deepseek-chat",
    ),
    ModelProviderSpec(
        provider="moonshot",
        label="Moonshot Kimi",
        protocol="openai",
        model_types=("llm",),
        base_url="https://api.moonshot.cn/v1",
        doc_link="https://platform.moonshot.cn/console/api-keys",
        model_placeholder="kimi-k2",
    ),
    ModelProviderSpec(
        provider="zhipu",
        label="智谱 GLM",
        protocol="openai",
        model_types=("llm", "vlm", "embedding"),
        base_url="https://open.bigmodel.cn/api/paas/v4",
        doc_link="https://open.bigmodel.cn/usercenter/apikeys",
        model_placeholder="glm-4-plus",
        type_protocols={"vlm": "openai_video"},
    ),
    ModelProviderSpec(
        provider="dashscope_bailian",
        label="阿里云百炼",
        protocol="openai",
        model_types=("llm", "vlm", "embedding"),
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        doc_link="https://bailian.console.aliyun.com/?apiKey=1",
        model_placeholder="qwen-plus",
        type_protocols={"vlm": "openai_video"},
    ),
    ModelProviderSpec(
        provider="siliconflow",
        label="SiliconFlow 硅基流动",
        protocol="openai",
        model_types=("llm", "vlm", "embedding", "rerank"),
        base_url="https://api.siliconflow.cn/v1",
        doc_link="https://cloud.siliconflow.cn/account/ak",
        model_placeholder="deepseek-ai/DeepSeek-V3",
        type_protocols={"vlm": "openai_video"},
    ),
    ModelProviderSpec(
        provider="openrouter",
        label="OpenRouter",
        protocol="openai",
        model_types=("llm", "vlm"),
        base_url="https://openrouter.ai/api/v1",
        doc_link="https://openrouter.ai/settings/keys",
        model_placeholder="openai/gpt-4o-mini",
        type_protocols={"vlm": "openai_video"},
    ),
    ModelProviderSpec(
        provider="openai_compatible",
        label="自定义 OpenAI 兼容",
        protocol="openai",
        model_types=("llm", "vlm", "embedding", "rerank", "asr"),
        base_url=None,
        base_url_required=True,
        # 无鉴权自建网关（vLLM/LM Studio 裸跑）合法，故不强制 key
        api_key_required=False,
        model_placeholder="网关侧已部署的模型名",
        type_protocols={"vlm": "openai_video"},
    ),
    ModelProviderSpec(
        provider="ollama",
        label="Ollama",
        protocol="ollama",
        model_types=("llm", "vlm", "embedding"),
        base_url="http://localhost:11434",
        base_url_required=True,
        api_key_required=False,
        doc_link="https://ollama.com",
        model_placeholder="llama3.2",
    ),
    ModelProviderSpec(
        provider="transformers_local",
        label="本地 Transformers",
        protocol="transformers",
        model_types=("llm", "embedding", "rerank"),
        base_url=None,
        api_key_required=False,
        doc_link="https://huggingface.co/models",
        model_placeholder="Qwen/Qwen2.5-7B-Instruct（HuggingFace 模型ID）",
    ),
    # ===== ASR 专属（协议与 LLM 族不通用，单独成厂商） =====
    ModelProviderSpec(
        provider="asr_local_whisper",
        label="本地 faster-whisper",
        protocol="local",
        model_types=("asr",),
        api_key_required=False,
        model_placeholder="large-v3（档位名）",
    ),
    ModelProviderSpec(
        provider="asr_openai_whisper",
        label="OpenAI Whisper",
        protocol="openai",
        model_types=("asr",),
        base_url="https://api.openai.com/v1",
        doc_link="https://platform.openai.com/api-keys",
        model_placeholder="whisper-1",
    ),
    ModelProviderSpec(
        provider="asr_dashscope_paraformer",
        label="阿里云 Paraformer",
        protocol="dashscope",
        model_types=("asr",),
        doc_link="https://bailian.console.aliyun.com/?apiKey=1",
        model_placeholder="paraformer-v2",
    ),
)

# provider 键 → 规格（首个重复键视为代码错误，启动期即暴露）
PROVIDER_MAP: dict[str, ModelProviderSpec] = {s.provider: s for s in _PROVIDER_SPECS}


def list_provider_specs() -> list[ModelProviderSpec]:
    """获取全部厂商规格（保持声明顺序，云厂商在前、ASR 专属在后）。"""
    return list(_PROVIDER_SPECS)


def get_provider_spec(provider: str) -> ModelProviderSpec | None:
    """按目录键取厂商规格。

    Args:
        provider: 厂商目录键。

    Returns:
        命中的规格；不在目录内返回 None。
    """
    return PROVIDER_MAP.get(provider)
