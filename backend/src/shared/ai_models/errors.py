"""模型调用统一异常族：provider 原始错误 → 带状态码的类型化异常（参照 browser-use llm/exceptions.py）。

约束：shared 层异常不继承 BaseAPIError（HTTP 语义归 feature 层）；translate_provider_error
是非 HTTP 网络错误的翻译边界——非模型调用异常原样透传，不做兜底包装。
"""
import re
from typing import ClassVar

# 从异常对象提取 HTTP 状态码的兜底正则：OpenAI SDK 的错误串形如 "Error code: 403 - {...}"
_STATUS_CODE_IN_TEXT = re.compile(r"Error code:\s*(\d{3})")

# 网络层异常族（D-13）：httpx 独立异常体系不继承内置 ConnectionError/TimeoutError，
# openai SDK 又把 httpx 异常包装为自有类型（APITimeoutError/APIConnectionError 同样
# 不继承内置族且无 status_code/response）——漏网的网络异常会以 500 INTERNAL_ERROR
# 透出而非 provider 类错误。可选依赖缺失时降级为内置族，不阻断导入。
_NETWORK_EXCEPTIONS: tuple[type[BaseException], ...] = (ConnectionError, TimeoutError)
_NETWORK_TIMEOUT_EXCEPTIONS: tuple[type[BaseException], ...] = (TimeoutError,)
try:
    import httpx as _httpx

    _NETWORK_EXCEPTIONS += (_httpx.TimeoutException, _httpx.ConnectError, _httpx.TransportError)
    # ConnectTimeout/ReadTimeout/WriteTimeout/PoolTimeout 均 TimeoutException 子类
    _NETWORK_TIMEOUT_EXCEPTIONS += (_httpx.TimeoutException,)
except ImportError:  # pragma: no cover - httpx 未安装时降级
    pass
try:
    from openai import APIConnectionError as _OpenAIConnErr
    from openai import APITimeoutError as _OpenAITimeoutErr

    # APITimeoutError 是 APIConnectionError 子类，超时判定必须先于连接失败
    _NETWORK_EXCEPTIONS += (_OpenAIConnErr, _OpenAITimeoutErr)
    _NETWORK_TIMEOUT_EXCEPTIONS += (_OpenAITimeoutErr,)
except ImportError:  # pragma: no cover - openai 未安装时降级
    pass

# 厂商原文在用户消息中的截断长度（保留定位证据，避免整段 dict 刷屏）
_RAW_DETAIL_MAX_LEN = 300


class ModelProviderError(Exception):
    """模型服务商返回错误的统一异常。

    http_status_code=502：上游服务商错误的诚实语义（我们调通了服务商、
    服务商拒绝/失败）。子类各自声明更精确状态码（429 限流/400 额度/
    400 上下文超长/503 网络）。

    Attributes:
        message: 面向用户的中文说明（含厂商原文摘要，供连接测试/任务失败
            详情等内部消费方定位）。
        human_message: 面向外部调用方的裁剪文案（不含上游端点/trace_id 等
            内部细节）；直构实例未提供时回退 message。
        status_code: 服务商 HTTP 状态码；无法判定时为 None。
        model: 关联的模型名，可为 None。
    """

    http_status_code: ClassVar[int] = 502

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        model: str | None = None,
        human_message: str | None = None,
    ):
        """初始化统一异常。

        Args:
            message: 面向用户的中文说明。
            status_code: 服务商 HTTP 状态码。
            model: 关联的模型名。
            human_message: 对外裁剪文案；None 时回退 message（审计 L-08：
                上游错误原文只进日志与内部消费方，不出对外网关）。
        """
        super().__init__(message)
        self.message = message
        self.human_message = message if human_message is None else human_message
        self.status_code = status_code
        self.model = model


class ModelRateLimitError(ModelProviderError):
    http_status_code: ClassVar[int] = 429
    """服务商限流（默认状态码 429），调用方可安全重试。"""

    def __init__(
        self,
        message: str,
        status_code: int = 429,
        model: str | None = None,
    ):
        """初始化限流异常（状态码缺省 429）。"""
        super().__init__(message, status_code, model)


class ModelOutputTruncatedError(ModelProviderError):
    """输出被 max_tokens 截断（finish_reason=length/max_tokens）。

    状态码固定 400：对同一模型不可重试，但对 fallback 模型可恢复。
    """

    def __init__(
        self,
        message: str,
        model: str | None = None,
    ):
        """初始化截断异常（status_code=400 避开同模型重试环）。"""
        super().__init__(message, status_code=400, model=model)


class ModelQuotaError(ModelProviderError):
    http_status_code: ClassVar[int] = 400
    """模型额度不可用（欠费/免费额度耗尽/余额不足）。

    状态码固定 400 档语义（同模型不可重试），但对换卡充值后可恢复。
    """

    def __init__(
        self,
        message: str,
        status_code: int | None = 400,
        model: str | None = None,
    ):
        """初始化额度异常（状态码缺省 400，同模型重试无意义）。"""
        super().__init__(message, status_code, model)


class ModelContextLengthError(ModelProviderError):
    """提示词超过模型上下文窗口（如 Ollama num_ctx 不足、RAG 检索范围过大）。

    400：配置可自解的调用方问题——行动指引（调大 num_ctx / 缩短检索范围）
    由 human_message 携带，前端直接展示。
    """

    http_status_code: ClassVar[int] = 400


class ModelNetworkError(ModelProviderError):
    http_status_code: ClassVar[int] = 503
    """模型服务网络层失败（连接不可达/响应超时），非服务商 HTTP 错误。

    status_code 取网关语义码（502 连接失败/504 超时）供 HTTP 映射与
    调用方分类，不代表服务商返回过该状态码；is_timeout 区分两类根因
    （超时→上游慢可加大超时配置，连接失败→地址不可达/服务未启动）。
    """

    def __init__(
        self,
        message: str,
        *,
        is_timeout: bool,
        model: str | None = None,
        human_message: str | None = None,
    ):
        """初始化网络异常（按 is_timeout 落 504/502 语义码）。"""
        super().__init__(
            message,
            status_code=504 if is_timeout else 502,
            model=model,
            human_message=human_message,
        )
        self.is_timeout = is_timeout


def _extract_status_code(exc: BaseException) -> int | None:
    """按优先级从异常对象提取 HTTP 状态码。

    提取顺序：属性 status_code（OpenAI SDK 异常）→ response.status_code
    （httpx.HTTPStatusError）→ 错误文本 "Error code: NNN" 正则兜底。

    Args:
        exc: 待提取的异常。

    Returns:
        状态码；无法判定时 None。
    """
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    resp_status = getattr(response, "status_code", None)
    if isinstance(resp_status, int):
        return resp_status
    match = _STATUS_CODE_IN_TEXT.search(str(exc))
    return int(match.group(1)) if match else None


# 状态码 → 中文说明。403 覆盖百炼官方文档列出的三类根因（未开通/额度耗尽/已下线）。
_STATUS_MESSAGES: dict[int, str] = {
    400: "请求参数不被该模型接受（参数组合或输入格式不匹配）",
    401: "API Key 无效或已过期",
    403: "无权访问该模型（未开通、额度不可用或已下线）",
    404: "模型或接口路径不存在（请检查模型名拼写与 Base URL）",
    429: "触发服务商限流，请稍后重试或降低调用频率",
}

# 额度类错误判定（审计 L-10 收紧）：单子串命中误判代价高（下游绑定
# "永久错误"首败终判，用户被告知"请充值"）——判据从第一性原理出发：
# 强复合词直判（欠费/免费额度类无歧义词面），或计费名词 × 状态动词共现
# （quota/balance/credit 与 insufficient/exhausted 等同时出现才构成计费
# 语境）。厂商样例（DashScope Arrearage/AllocationQuota.FreeTierOnly）仅作
# 测试验证，不作判据来源。保守方向安全：真额度错误漏判归为普通
# ModelProviderError 可重试，远好于反向把权限/参数错误误判成终判。
_QUOTA_STRONG_PATTERNS = ("arrearage", "欠费", "余额不足", "免费额度")
_QUOTA_BILLING_NOUNS = ("quota", "balance", "credit", "额度", "余额", "配额")
_QUOTA_BILLING_STATES = (
    "insufficient",
    "exhausted",
    "exceeded",
    "depleted",
    "used up",
    "run out",
    "top up",
    "recharge",
    "free tier",
    "不足",
    "耗尽",
    "超限",
    "用尽",
    "充值",
)


def _is_quota_error(status_code: int | None, raw_detail: str) -> bool:
    """判定是否为额度类错误：4xx（除 404）+ 强复合词或名词×状态词共现。

    404 排除：「不存在」语义下 balance/credit 等词面（如 "check balance of
    model name"）无计费含义，不应归类额度错误。429 由上游分支先行处理。

    Args:
        status_code: 服务商 HTTP 状态码。
        raw_detail: 服务商错误原文（小写化由本函数内部处理）。

    Returns:
        True 表示应归类为 ModelQuotaError。
    """
    if status_code is None or not (400 <= status_code < 500) or status_code == 404:
        return False
    lowered = raw_detail.lower()
    if any(p in lowered for p in _QUOTA_STRONG_PATTERNS):
        return True
    has_noun = any(p in lowered for p in _QUOTA_BILLING_NOUNS)
    has_state = any(p in lowered for p in _QUOTA_BILLING_STATES)
    return has_noun and has_state


def translate_provider_error(exc: BaseException, model: str | None = None) -> ModelProviderError:
    """把模型调用异常翻译为统一异常族（保留原始异常为 __cause__ 由调用方处理）。

    Args:
        exc: 模型调用抛出的原始异常（OpenAI SDK / httpx / 其他）。
        model: 关联的模型名，写入异常属性便于上层日志归因。

    Returns:
        ModelProviderError（或其子类）：HTTP 类异常翻译为中文人话消息；
        与模型调用无关的异常原样返回（不包装、不吞类型）。
    """
    if isinstance(exc, ModelProviderError):
        if model and not exc.model:
            exc.model = model
        return exc

    status_code = _extract_status_code(exc)
    if status_code is None and not isinstance(exc, _NETWORK_EXCEPTIONS):
        # 无状态码且非网络异常：大概率不是模型调用的错，原样透传
        return exc  # type: ignore[return-value]

    raw_detail = str(exc).strip()[:_RAW_DETAIL_MAX_LEN]
    if status_code is None:
        # 网络层失败按根因细分文案（超时→上游慢，连接失败→地址不可达），
        # 归 ModelNetworkError（网关侧映射 504/502 + api_error 信封）
        is_timeout = isinstance(exc, _NETWORK_TIMEOUT_EXCEPTIONS)
        human = (
            "模型服务响应超时（网络慢或上游过载）"
            if is_timeout
            else "无法连接到模型服务（地址不可达或服务未启动）"
        )
        message = f"{human}。服务商返回：{raw_detail}" if raw_detail else human
        return ModelNetworkError(message, is_timeout=is_timeout, model=model, human_message=human)

    if status_code >= 500:
        human = "模型服务商暂不可用（服务端错误）"
    else:
        human = _STATUS_MESSAGES.get(status_code, f"模型调用失败（HTTP {status_code}）")
    message = f"{human}。服务商返回：{raw_detail}" if raw_detail else human

    lowered_detail = raw_detail.lower()
    if "context length" in lowered_detail or "context window" in lowered_detail:
        human = (
            "提示词超过模型上下文窗口：请在模型扩展配置调大上下文参数"
            "（如 Ollama 的 num_ctx），或缩短检索范围 / 关闭回答生成"
        )
        return ModelContextLengthError(
            message=f"{human}。服务商返回：{raw_detail}" if raw_detail else human,
            status_code=400, model=model, human_message=human,
        )
    if status_code == 429:
        # 子类构造器不带 human_message 形参——构造后补属性（L-08 复核修正）：
        # 对外只给固定中文文案，原文（可能含端点/trace_id）留在 message 与日志
        err = ModelRateLimitError(message, status_code=429, model=model)
        err.human_message = _STATUS_MESSAGES[429]
        return err
    if _is_quota_error(status_code, raw_detail):
        # 额度类错误给短文案 + 行动指引，不再拼「请求参数」类误导前缀
        quota_message = "模型额度不可用（欠费或免费额度耗尽），请充值或在服务商控制台调整"
        if raw_detail:
            quota_message += f"。服务商返回：{raw_detail}"
        err = ModelQuotaError(quota_message, status_code=status_code, model=model)
        err.human_message = "模型额度不可用（欠费或免费额度耗尽），请充值或在服务商控制台调整"
        return err
    return ModelProviderError(message, status_code=status_code, model=model, human_message=human)
