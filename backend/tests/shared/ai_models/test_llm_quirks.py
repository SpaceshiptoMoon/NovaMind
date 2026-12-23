"""LLMQuirks 声明层测试：注册表匹配、覆盖优先级、未知模型全默认兜底。"""
from novamind.shared.ai_models.llm.quirks import (
    LLMQuirks,
    resolve_quirks,
)

# ========== 注册表匹配 ==========





def test_any_endpoint_defaults_to_api_key():
    """任何端点都不做 URL 猜测：缺省一律 x-api-key 官方语义。"""
    quirks = resolve_quirks("https://open.bigmodel.cn/api/anthropic", "glm-5.3-flash")
    assert quirks.auth_type == "api_key"


def test_official_anthropic_stays_api_key():
    """官方 Anthropic 端点保持 x-api-key 语义。"""
    quirks = resolve_quirks("https://api.anthropic.com", "claude-sonnet-4-5")
    assert quirks.auth_type == "api_key"


def test_user_override_auth_type_for_any_endpoint():
    """用户经 extra_config 声明 auth_type 对任意端点生效。"""
    quirks = resolve_quirks(
        "https://my-gateway.example.com", "any-model", {"auth_type": "bearer"}
    )
    assert quirks.auth_type == "bearer"


def test_invalid_auth_type_override_silently_ignored():
    """非法 auth_type 值静默忽略，不抛错不落怪癖。"""
    quirks = resolve_quirks(
        "https://my-gateway.example.com", "any-model", {"auth_type": "digest"}
    )
    assert quirks == LLMQuirks()


# ========== use_max_completion_tokens 输出上限参数名 ==========


def test_third_party_endpoints_default_to_max_tokens():
    """第三方兼容层（DashScope/Moonshot/自建网关）默认发 max_tokens——它们只认旧参数名。"""
    for url, model in [
        ("https://dashscope.aliyuncs.com/compatible-mode/v1", "Moonshot-Kimi-K2-Instruct"),
        ("https://api.moonshot.cn/v1", "deepseek-v4-flash-0731"),
        ("https://my-gateway.example.com/v1", "gpt-5"),
    ]:
        assert resolve_quirks(url, model).use_max_completion_tokens is False, url


def test_official_openai_endpoint_declares_max_completion_tokens():
    """官方 api.openai.com 端点声明新参数名（reasoning 系已弃用 max_tokens）。"""
    quirks = resolve_quirks("https://api.openai.com/v1", "gpt-5")
    assert quirks.use_max_completion_tokens is True


def test_user_override_max_completion_tokens_for_any_endpoint():
    """自建官方代理（URL 非 api.openai.com）可经 extra_config 显式声明。"""
    quirks = resolve_quirks(
        "https://my-openai-proxy.example.com/v1",
        "gpt-5",
        {"use_max_completion_tokens": True},
    )
    assert quirks.use_max_completion_tokens is True


def test_max_tokens_kwarg_follows_quirks():
    """_max_tokens_kwarg 按 quirks 选参数名，值原样透传。"""
    from novamind.shared.ai_models.llm.openai_compatible import OpenAICompatibleLLM

    legacy = OpenAICompatibleLLM.__new__(OpenAICompatibleLLM)
    legacy.quirks = LLMQuirks()
    assert legacy._max_tokens_kwarg(512) == {"max_tokens": 512}

    official = OpenAICompatibleLLM.__new__(OpenAICompatibleLLM)
    official.quirks = LLMQuirks(use_max_completion_tokens=True)
    assert official._max_tokens_kwarg(512) == {"max_completion_tokens": 512}


# ========== 快照语义收敛：supports_thinking=False → think=False ==========


def test_supports_thinking_false_infers_thinking_false():
    """快照语义：声明不支持思考且未显式声明 thinking → 收敛为 thinking=False。

    实测依据：qwen3.5:0.8b @ ollama 0.40.22 思考失控吃满输出预算、正文为空；
    仅省略思考字段时服务端默认开思考，快照声明与调用行为相悖。
    """
    quirks = resolve_quirks("http://localhost:11434", "qwen3.5:0.8b", {"supports_thinking": False})
    assert quirks.thinking is False
    assert quirks.supports_thinking is False


def test_explicit_thinking_overrides_supports_thinking_inference():
    """显式统一键优先：supports_thinking=False + thinking=True → 不被收敛覆盖。"""
    quirks = resolve_quirks(None, "", {"supports_thinking": False, "thinking": True})
    assert quirks.thinking is True


def test_supports_thinking_true_does_not_infer_think():
    """声明支持思考（True）不做推断：think 保持 None（跟随服务端默认本就开）。"""
    quirks = resolve_quirks(None, "", {"supports_thinking": True})
    assert quirks.thinking is None


def test_no_declarations_think_stays_none():
    """全默认：未声明任何键 → think=None（既有非思考模型行为不变）。"""
    quirks = resolve_quirks(None, "", None)
    assert quirks.thinking is None


# ========== 浮点覆盖键：thinking_budget_ratio 快照直达 ==========


def test_thinking_budget_ratio_override_applies():
    """extra_config 声明思考预算比例（[0,1] 内）→ 快照值直达 quirks（此前静默忽略）。"""
    quirks = resolve_quirks(None, "", {"thinking_budget_ratio": 0.3})
    assert quirks.thinking_budget_ratio == 0.3


def test_thinking_budget_ratio_out_of_range_ignored():
    """越界声明（>1）静默忽略落默认 0.5，不抛错。"""
    quirks = resolve_quirks(None, "", {"thinking_budget_ratio": 1.5})
    assert quirks.thinking_budget_ratio == 0.5


def test_thinking_budget_ratio_bool_and_string_ignored():
    """bool（int 子类陷阱）与字符串声明静默忽略落默认。"""
    quirks_bool = resolve_quirks(None, "", {"thinking_budget_ratio": True})
    assert quirks_bool.thinking_budget_ratio == 0.5
    quirks_str = resolve_quirks(None, "", {"thinking_budget_ratio": "0.3"})
    assert quirks_str.thinking_budget_ratio == 0.5


def test_thinking_budget_ratio_int_accepted():
    """整型 0/1 是合法区间值（边界闭区间），原样收编为浮点。"""
    quirks = resolve_quirks(None, "", {"thinking_budget_ratio": 1})
    assert quirks.thinking_budget_ratio == 1.0
