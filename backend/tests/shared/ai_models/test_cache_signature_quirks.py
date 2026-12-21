"""M-20 回归：cache_signature 注入 quirks 的 think/num_ctx/thinking_budget_ratio。

历史：签名仅 base_url|model|json(extra)，quirks 中真正改变输出分布的
think/num_ctx/thinking_budget_ratio 不在内——同一配置行改 extra_config
（如 think: false → true）后 600s 内命中旧 quirks 生成的查询改写缓存
（不落库、不报错，静默串键）。
"""
from types import SimpleNamespace

from novamind.shared.ai_models.base_model import BaseLLM, client_cache_signature
from novamind.shared.ai_models.embedding.openai_compatible import OpenAICompatibleEmbedding
from novamind.shared.ai_models.llm.quirks import LLMQuirks


class _BareLLM(BaseLLM):
    """最小具体化子类（仅用于测 cache_signature 纯逻辑）。"""

    async def generate_text(self, prompt, **kwargs):
        return ""

    async def generate_text_stream(self, prompt, **kwargs):
        yield ""


def _make_llm(**attrs) -> BaseLLM:
    """绕过构造器拿一个 BaseLLM 实例，attrs 覆盖实例属性。"""
    llm = _BareLLM.__new__(_BareLLM)
    llm.base_url = "http://t"
    llm.model = "m"
    llm._cache_sig_extra = {}
    for name, value in attrs.items():
        setattr(llm, name, value)
    return llm


def test_think_false_and_none_produce_different_signatures():
    """正例：think=False vs think=None 签名不同（改写键轮换生效）。"""
    on = _make_llm(quirks=SimpleNamespace(think=False, num_ctx=None, thinking_budget_ratio=None))
    off = _make_llm(quirks=SimpleNamespace(think=None, num_ctx=None, thinking_budget_ratio=None))
    assert on.cache_signature() != off.cache_signature()


def test_num_ctx_declared_and_default_produce_different_signatures():
    """正例：num_ctx=4096 vs 缺省（None）签名不同。"""
    declared = _make_llm(quirks=SimpleNamespace(think=None, num_ctx=4096, thinking_budget_ratio=None))
    default = _make_llm(quirks=SimpleNamespace(think=None, num_ctx=None, thinking_budget_ratio=None))
    assert declared.cache_signature() != default.cache_signature()


def test_thinking_budget_ratio_override_rotates_signature():
    """正例：LLMQuirks thinking_budget_ratio 覆盖（0.25）与默认（0.5）签名不同。"""
    overridden = _make_llm(quirks=LLMQuirks(thinking_budget_ratio=0.25))
    default = _make_llm(quirks=LLMQuirks())
    assert overridden.cache_signature() != default.cache_signature()


def test_output_agnostic_quirk_fields_do_not_rotate_signature():
    """反例：只改 supports_tools/auth_type（不影响输出分布）→ 签名相同。"""
    a = _make_llm(quirks=SimpleNamespace(
        supports_tools=True, auth_type="bearer", think=None, num_ctx=None, thinking_budget_ratio=None,
    ))
    b = _make_llm(quirks=SimpleNamespace(
        supports_tools=None, auth_type="api_key", think=None, num_ctx=None, thinking_budget_ratio=None,
    ))
    assert a.cache_signature() == b.cache_signature()


def test_llm_without_quirks_attribute_signature_unchanged():
    """反例：无 quirks 属性 → 签名与修复前逐字一致（存量缓存键不失效）。"""
    bare = _make_llm()
    expected = client_cache_signature("http://t", "m", {})
    assert bare.cache_signature() == expected


def test_embedding_signature_unchanged_with_existing_extra():
    """反例：embedding 线（无 quirks 概念）签名与修复前一致（含 normalize extra）。"""
    emb = OpenAICompatibleEmbedding(
        api_key="k", base_url="http://t", model_name="m", normalize=True,
    )
    expected = client_cache_signature("http://t", "m", {"normalize": True})
    assert emb.cache_signature() == expected


def test_real_llm_quirks_default_ratio_rotates_vs_no_quirks():
    """口径备注：LLMQuirks 默认 thinking_budget_ratio=0.5 非 None → 相对无 quirks
    的旧客户端签名一次性轮换（600s TTL 自愈）；该字段对同配置行内部无区分度，
    轮换代价写进 PR 描述。"""
    with_quirks = _make_llm(quirks=LLMQuirks())
    without = _make_llm()
    assert with_quirks.cache_signature() != without.cache_signature()
