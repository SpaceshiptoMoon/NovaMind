"""LLM provider 怪癖声明层：有序注册表把「模型是什么样」变成数据，未知模型落全默认。

参照 WeKnora providerAdapter/baseProvider 语义：每条规则特异在前、通配在后，
谁都不匹配返回默认 LLMQuirks（零怪癖照常工作），resolve 永不抛错。
用户可经 extra_config 覆盖（stream_only/force_thinking 键），覆盖优先级最高。
"""
import re
from dataclasses import dataclass, field, fields


@dataclass(frozen=True)
class LLMQuirks:
    """provider/model 专属怪癖——全字段带默认值，缺省即无怪癖（baseProvider 语义）。

    Attributes:
        stream_only: 模型仅支持流式调用（如 DashScope glm-4.5）。客户端在
            generate_text 内部改走流式聚合（LiteLLM should_fake_stream 先例）。
        force_thinking: 强制思考模型（如 DashScope qwen3 系）：探针与运行时
            请求均直带 enable_thinking=True（2026-12-23 起运行时生效；此前仅
            探针、运行时靠报错文本解析 reactive 重试兜底，已移除）。
        thinking_budget_ratio: thinking 模式下思考预算占 max_tokens 的比例封顶。
            收编自 openai_compatible._THINKING_BUDGET_RATIO。可经 extra_config
            声明（[0,1] 区间，越界静默忽略），快照值直达运行时请求。
        auth_type: Anthropic 协议凭据的鉴权头语义。"api_key"（默认）发
            x-api-key 头（官方 Anthropic）；"bearer" 发 Authorization: Bearer
            头（兼容网关的 coding-plan token）。凭据签发方声明的属性，
            仅经用户 extra_config 声明，注册表不做 URL 猜测。
        supports_tools: 用户显式声明的工具调用能力（True/False），None=未声明。
            声明后覆盖客户端类默认能力（base_model.resolve_capabilities）。
        supports_thinking: 用户显式声明的思考模式能力（True/False），None=未声明。
            语义同 supports_tools。声明 False 时 Ollama 调用收敛为 think=False
            （快照语义：模型不支持思考，调用不得开启；显式 think 声明优先）。
        use_max_completion_tokens: 输出上限参数名用 OpenAI 新参数
            max_completion_tokens（True）还是通用的 max_tokens（False，默认）。
            OpenAI 官方 reasoning 系新模型已弃用 max_tokens（请求会被 400 拒绝），
            而多数第三方兼容层（DashScope/Moonshot 等）只认 max_tokens——
            参数名是兼容性地雷，只能按端点声明。
        think: Ollama /api/chat 思考模式显式开关（仅 ollama 协议客户端消费）。
            None=不发送 think 字段，跟随 Ollama 服务端默认（思考型模型默认开）；
            True/False=显式发送 think 字段强制开/关。思考型模型（qwen3.5 等）
            默认思考会成倍拉高延迟与 token 消耗，经 extra_config.think=False 关闭。
        num_ctx: Ollama 上下文窗口 token 数（options.num_ctx，仅 ollama 协议消费）。
            部署物理属性：不声明时跟随服务端默认（常见 2048/4096），超长提示
            会被静默截断——RAG 长上下文场景应显式声明。
        thinking: 统一思考开关（跨协议同名同义，2026-12-23）：ollama→payload
            think；openai 兼容→extra_body.enable_thinking；anthropic→thinking
            enabled + 预算。显式声明优先于 force_thinking 推断与旧键 think。
        top_k: 统一采样候选数（跨协议同名）：ollama→options.top_k；openai 兼容
            →extra_body.top_k；anthropic→kwargs.top_k。
    """

    stream_only: bool = False
    force_thinking: bool = False
    thinking_budget_ratio: float = 0.5
    auth_type: str = "api_key"
    supports_tools: bool | None = None
    supports_thinking: bool | None = None
    use_max_completion_tokens: bool = False
    think: bool | None = None
    num_ctx: int | None = None
    thinking: bool | None = None
    top_k: int | None = None


@dataclass(frozen=True)
class _QuirkRule:
    """单条怪癖规则：provider 端点匹配 + 模型名匹配 → 该组怪癖值。

    Attributes:
        base_url_pattern: base_url 子串匹配（小写化后 contains）。
        model_pattern: 模型名正则（re.search，小写化后匹配）。
        quirks: 命中后合并的怪癖值（仅显式非默认字段生效）。
    """

    base_url_pattern: str
    model_pattern: str
    quirks: LLMQuirks = field(default_factory=LLMQuirks)


# 有序注册表：特异在前，通配在后。每条规则附实测证据（日期 + 报错原文），
# 新增怪癖 = 追加一条规则，不改任何分支代码。
_QUIRK_RULES: tuple[_QuirkRule, ...] = (
    # DashScope glm-4.5：仅支持流式（2026-10-05 实测 400
    # "This model only support stream mode, please enable the stream parameter
    #  to access the model."）
    _QuirkRule(
        base_url_pattern="dashscope.aliyuncs.com",
        model_pattern=r"glm-4\.5",
        quirks=LLMQuirks(stream_only=True),
    ),
    # DashScope qwen3 系：服务商强制 enable_thinking=True（探针与运行时请求
    # 均直带，省掉一次必败 400）
    _QuirkRule(
        base_url_pattern="dashscope.aliyuncs.com",
        model_pattern=r"^qwen3",
        quirks=LLMQuirks(force_thinking=True),
    ),
    # OpenAI 官方端点：reasoning 系新模型弃用 max_tokens 参数名，只认
    # max_completion_tokens（官方 API 文档口径）。第三方兼容层恰恰相反——
    # 多数只认 max_tokens，故默认 False，仅对官方端点声明 True。
    _QuirkRule(
        base_url_pattern="api.openai.com",
        model_pattern=r".",
        quirks=LLMQuirks(use_max_completion_tokens=True),
    ),
)

# extra_config → LLMQuirks 字段的白名单（布尔字段），防任意键注入。
# think 为 ollama 旧键（deprecated，向后兼容保留）；跨协议统一键为 thinking。
_OVERRIDE_KEYS = {
    "stream_only",
    "force_thinking",
    "supports_tools",
    "supports_thinking",
    "use_max_completion_tokens",
    "think",
    "thinking",
}
# 字符串枚举类覆盖键：值必须落在合法集合内才生效。
# auth_type 是凭据签发方声明的语义（API Key vs Bearer token），代码无从推断，
# 只能由用户经 extra_config.auth_type 声明——不做 URL 猜测，不内置特定厂商规则。
_OVERRIDE_ENUM_KEYS: dict[str, frozenset[str]] = {"auth_type": frozenset({"api_key", "bearer"})}
# 整型覆盖键：值必须是 int（bool 除外）才生效，其余静默忽略。
_OVERRIDE_INT_KEYS = {"num_ctx", "top_k"}
# 浮点覆盖键：合法区间外静默忽略（不抛错，声明解析永不失败）。
# thinking_budget_ratio 后端运行时真实消费（openai_compatible._apply_thinking_budget
# 的思考预算封顶），纳入白名单使快照声明可直达调用（2026-12-23，此前静默忽略）。
_OVERRIDE_FLOAT_KEYS = {"thinking_budget_ratio"}


def _coerce_float_in_range(value: object, low: float, high: float) -> float | None:
    """宽容解析区间浮点声明：int/float 且落在 [low, high] 原样返回，否则 None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if low <= number <= high:
        return number
    return None


def _coerce_bool(value: object) -> bool | None:
    """宽容解析布尔声明：True/False 原样，其他一律 None（视为未声明）。"""
    if isinstance(value, bool):
        return value
    return None


def _coerce_int(value: object) -> int | None:
    """宽容解析整型声明：int 原样（bool 排除——bool 是 int 子类），其他 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def normalize_thinking(value: bool | str | None) -> bool | None:
    """统一思考参数降级为布尔（两档模型用）：low→False，medium/high→True。

    bool 原样返回；None 与不支持的字符串返回 None（视为未声明，由调用方
    兜底为默认行为），永不抛错——档位降级是兼容性翻译，不是校验（规则 R2）。
    """
    if value is None or isinstance(value, bool):
        return value
    lowered = str(value).strip().lower()
    if lowered == "low":
        return False
    if lowered in ("medium", "high"):
        return True
    return None


def resolve_quirks(
    base_url: str | None,
    model: str,
    overrides: dict | None = None,
) -> LLMQuirks:
    """解析 provider+model 的怪癖：注册表匹配 → 用户声明覆盖 → 全默认兜底。

    Args:
        base_url: 模型服务端点；空/None 不参与匹配。
        model: 模型名称。
        overrides: 用户显式声明（extra_config 中的 stream_only/force_thinking/
            auth_type/think 等白名单键），优先级最高；非法值静默忽略，不抛错。

    Returns:
        合并后的 LLMQuirks；无注册表命中且无覆盖时为全默认实例。
    """
    quirks_kwargs: dict = {}

    url_lower = (base_url or "").lower()
    model_lower = (model or "").lower()
    for rule in _QUIRK_RULES:
        if rule.base_url_pattern not in url_lower:
            continue
        if not re.search(rule.model_pattern, model_lower):
            continue
        # dataclasses.fields 顺序遍历，只取显式声明的字段合并进结果
        for f in fields(rule.quirks):
            value = getattr(rule.quirks, f.name)
            declared_default = getattr(LLMQuirks(), f.name)
            if value != declared_default:
                quirks_kwargs[f.name] = value

    if overrides:
        for key in _OVERRIDE_KEYS:
            coerced = _coerce_bool(overrides.get(key))
            if coerced is not None:
                quirks_kwargs[key] = coerced
        for key, allowed in _OVERRIDE_ENUM_KEYS.items():
            value = overrides.get(key)
            if isinstance(value, str) and value in allowed:
                quirks_kwargs[key] = value
        for key in _OVERRIDE_INT_KEYS:
            coerced = _coerce_int(overrides.get(key))
            if coerced is not None:
                quirks_kwargs[key] = coerced
        for key in _OVERRIDE_FLOAT_KEYS:
            coerced = _coerce_float_in_range(overrides.get(key), 0.0, 1.0)
            if coerced is not None:
                quirks_kwargs[key] = coerced

    if not quirks_kwargs:
        return LLMQuirks()

    # 快照语义收敛（2026-12-23）：用户声明「不支持思考」（supports_thinking=False）
    # 而未显式声明思考开关时，收敛为统一键 thinking=False——三协议运行时
    # （ollama think / openai enable_thinking / anthropic thinking）一致关闭，
    # 快照声明与实际调用行为不再相悖（实测 qwen3.5:0.8b 思考失控吃满输出
    # 预算、正文为空）。ollama 旧键 think 同步收敛（向后兼容存量读取）；
    # 显式 thinking/think 声明优先，声明支持思考（True）不做推断。
    st = quirks_kwargs.get("supports_thinking")
    if st is False:
        if quirks_kwargs.get("thinking") is None:
            quirks_kwargs["thinking"] = False
        if quirks_kwargs.get("think") is None:
            quirks_kwargs["think"] = False

    return LLMQuirks(**quirks_kwargs)


# stream-only 类错误的通用判据：错误文本含 stream 且命中服务商典型措辞
