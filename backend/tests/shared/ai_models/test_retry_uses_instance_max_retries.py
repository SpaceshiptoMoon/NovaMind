"""M-13 回归：tenacity 停止条件读运行期实例 max_retries（总尝试 = mr + 1）。

历史：7 处装饰器写死 stop_after_attempt(3)，self.max_retries 只赋值不读取——
用户设 0 仍重试 3 次、设 10 无效。修复后语义与 OpenAI/anthropic SDK 的
max_retries（总尝试 mr+1）对齐消除差一；anthropic 线经 X4 删装饰器后由
SDK 按 max_retries 重试，本文件同时锁定两条线的语义一致。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from novamind.shared.ai_models.base_model import InstanceRetryStop
from novamind.shared.ai_models.embedding.ollama_embedding import OllamaEmbedding
from novamind.shared.ai_models.embedding.openai_compatible import OpenAICompatibleEmbedding
from novamind.shared.ai_models.llm.anthropic_llm import AnthropicLLM
from novamind.shared.ai_models.llm.ollama_llm import OllamaLLM
from novamind.shared.ai_models.llm.openai_compatible import OpenAICompatibleLLM
from novamind.shared.ai_models.rerank.cohere_rerank import CompatibleRerankClient

# ========== InstanceRetryStop 纯语义（正反两用） ==========


def _state(attempt: int, self_=None):
    return SimpleNamespace(attempt_number=attempt, args=(self_,) if self_ is not None else ())


def test_max_retries_five_allows_exactly_six_attempts():
    """正例：max_retries=5 → 第 6 次尝试后停止（总尝试 6 = 5 次重试 + 首次）。"""
    stop = InstanceRetryStop()
    self_ = SimpleNamespace(max_retries=5)
    decisions = [stop(_state(n, self_)) for n in range(1, 7)]
    assert decisions == [False, False, False, False, False, True]


def test_max_retries_zero_stops_after_first_attempt():
    """反例：max_retries=0 → 第 1 次尝试后即停（禁用重试，不再写死 3 次）。"""
    stop = InstanceRetryStop()
    self_ = SimpleNamespace(max_retries=0)
    assert stop(_state(1, self_)) is True


@pytest.mark.parametrize("bad_mr", [True, None, -1, "3", 1.5])
def test_invalid_max_retries_treated_as_zero(bad_mr):
    """反例：bool/None/负数/非 int 一律按 0 处理（只试一次，失败方向安全）。"""
    stop = InstanceRetryStop()
    assert stop(_state(1, SimpleNamespace(max_retries=bad_mr))) is True


def test_missing_self_treated_as_zero():
    """反例：retry_state 无 args（取不到实例）→ 按 0，不炸。"""
    stop = InstanceRetryStop()
    assert stop(_state(1)) is True


# ========== 装饰器端到端：实例字段真正驱动重试次数 ==========


async def _count_generate_embedding_attempts(monkeypatch, max_retries: int) -> int:
    """恒抛 httpx.ConnectError 时统计 generate_embedding 的总尝试次数（退避置零）。"""
    emb = OpenAICompatibleEmbedding(
        api_key="k", base_url="http://t", model_name="m", max_retries=max_retries,
    )
    calls = {"n": 0}

    async def fake_create(**kwargs):
        calls["n"] += 1
        raise httpx.ConnectError("refused")

    emb.client.embeddings.create = AsyncMock(side_effect=fake_create)

    async def _no_sleep(seconds):
        return None

    monkeypatch.setattr(
        OpenAICompatibleEmbedding.generate_embedding.retry, "sleep", _no_sleep,
    )
    with pytest.raises(httpx.ConnectError):
        await emb.generate_embedding("x")
    return calls["n"]


@pytest.mark.asyncio
async def test_decorated_retry_uses_instance_max_retries_five(monkeypatch):
    """正例（端到端）：max_retries=5 → 恰 6 次调用（原写死 3 的话只有 3 次）。"""
    assert await _count_generate_embedding_attempts(monkeypatch, 5) == 6


@pytest.mark.asyncio
async def test_decorated_retry_zero_disables_retry(monkeypatch):
    """反例（端到端）：max_retries=0 → 恰 1 次调用（原实现仍会重试 3 次）。"""
    assert await _count_generate_embedding_attempts(monkeypatch, 0) == 1


# ========== 结构一致性：各线停止条件与 anthropic SDK 语义对齐 ==========


def test_decorated_methods_all_use_instance_stop():
    """7 处装饰器（X4 删 anthropic 后余 7 处中的 6 个方法）全部挂 InstanceRetryStop。"""
    decorated = (
        OpenAICompatibleLLM._generate_text_non_stream,
        OpenAICompatibleLLM.generate_with_tools,
        OllamaLLM.generate_text,
        OpenAICompatibleEmbedding.generate_embedding,
        OpenAICompatibleEmbedding._generate_batch,
        OllamaEmbedding._embed,
        CompatibleRerankClient.rerank,
    )
    for fn in decorated:
        retry_object = getattr(fn, "retry", None)
        assert retry_object is not None, fn
        assert isinstance(retry_object.stop, InstanceRetryStop), fn


def test_anthropic_retry_is_sdk_driven_not_tenacity():
    """anthropic 线无 tenacity 包装：SDK max_retries 总尝试 mr+1，与上述语义一致。"""
    assert not hasattr(AnthropicLLM.generate_text, "retry")
