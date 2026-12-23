"""思考约束模型的声明驱动适配回归（reactive 报错解析重试移除后的替代锚点）。

历史（2026-10-05 实测 DashScope qwen3.8）：服务商强制 enable_thinking=True，
旧实现解析 400 错误文本（"restricted to True"）自适应重试——报错措辞一旦
变化即失效，且是特定厂商特定场景的 case-by-case 补丁。

现状（2026-12-23 快照语义）：模型行为由用户快照/注册表声明
（quirks.force_thinking）驱动，运行时首调即带正确取值；未声明的受限模型
单次调用如实 400 翻译，用户在 extra_config 声明即可适配。

不变量：
1. 未声明：首调 enable_thinking=False 如实发送，400 翻译为中文人话，单次调用；
2. 声明 force_thinking=True（extra_config 或注册表）：首调即带 True，单次调用；
3. 调用级显式 thinking 参数优先于声明。
"""

import pytest
from novamind.shared.ai_models.errors import ModelProviderError
from novamind.shared.ai_models.llm.ollama_llm import OllamaLLM  # noqa: F401
from novamind.shared.ai_models.llm.openai_compatible import OpenAICompatibleLLM
from novamind.shared.ai_models.llm.quirks import LLMQuirks, resolve_quirks

pytestmark = pytest.mark.unit


def _make_client(quirks) -> OpenAICompatibleLLM:
    client = OpenAICompatibleLLM.__new__(OpenAICompatibleLLM)
    client.model = "qwen3-32b"
    client.default_system_prompt = "sys"
    client._prompt_cache_key = None
    client._semaphore = None
    client._max_concurrent = 1
    client.timeout = 120
    client.quirks = quirks
    client.snapshot_extra_body = None
    captured = {"calls": []}

    async def fake_create(**kwargs):
        captured["calls"].append(kwargs)
        eb = (kwargs.get("extra_body") or {}).get("enable_thinking")
        if eb is not True:  # 受限模型：enable_thinking 非 True 即 400
            raise Exception(
                "Error code: 400 - 'enable_thinking' is restricted to True"
            )
        from types import SimpleNamespace

        resp = SimpleNamespace(
            usage=None,
            choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
        )
        return resp

    client.client = type(
        "C", (), {"chat": type("Chat", (), {"completions": type(
            "Comp", (), {"create": staticmethod(fake_create)},
        )()})()}
    )()
    return captured, client


@pytest.mark.asyncio
async def test_undeclared_restricted_model_single_honest_call():
    """未声明：首调 False 如实发送，400 翻译单次抛出（无 reactive 自适应重试）。"""
    captured, client = _make_client(resolve_quirks(None, "", None))

    with pytest.raises(ModelProviderError):
        await client.generate_text(prompt="hi", max_tokens=100)
    assert len(captured["calls"]) == 1  # 单次调用：不解析报错文本重试
    assert captured["calls"][0]["extra_body"]["enable_thinking"] is False


@pytest.mark.asyncio
async def test_declared_force_thinking_first_call_true():
    """声明 force_thinking：首调即带 enable_thinking=True，单次调用成功。"""
    captured, client = _make_client(
        resolve_quirks("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3-32b",
                       {"force_thinking": True})
    )
    out = await client.generate_text(prompt="hi", max_tokens=100)
    assert len(captured["calls"]) == 1
    assert captured["calls"][0]["extra_body"]["enable_thinking"] is True
    assert out == "ok"


@pytest.mark.asyncio
async def test_registry_dashscope_qwen3_infers_force_thinking():
    """注册表规则：DashScope + qwen3* 无需用户声明即推断 force_thinking。"""
    quirks = resolve_quirks(
        "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3.8-2.4t-a95b", None,
    )
    assert quirks.force_thinking is True


@pytest.mark.asyncio
async def test_explicit_thinking_param_beats_declaration():
    """调用级显式 thinking 参数优先于声明（规则 R2 不回归）。

    显式 thinking=False → 首调即 False；受限模型 400 如实翻译——声明不被
    调用级参数覆盖，约束冲突由调用方自查。
    """

    captured, client = _make_client(LLMQuirks(force_thinking=True))
    with pytest.raises(ModelProviderError):
        await client.generate_text(prompt="hi", max_tokens=100, thinking=False)
    assert captured["calls"][0]["extra_body"]["enable_thinking"] is False
