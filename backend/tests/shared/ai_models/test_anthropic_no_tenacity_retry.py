"""X4 回归：generate_text 不再挂 tenacity @retry——SDK 网络异常不经第二套重试语义。

历史：装饰器 retry_if_exception_type 只匹配内建 ConnectionError/TimeoutError/OSError，
anthropic SDK 网络异常全部继承 APIError，装饰器实际是死代码；SDK 自身已按 max_retries
指数退避并遵守 Retry-After，tenacity 叠加会把总 HTTP 次数相乘（3×3=9）。
"""
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from anthropic import AsyncAnthropic, InternalServerError
from novamind.shared.ai_models.errors import ModelProviderError
from novamind.shared.ai_models.llm import anthropic_llm as anthropic_llm_module
from novamind.shared.ai_models.llm.anthropic_llm import AnthropicLLM


def _make_llm(max_retries: int, handler) -> AnthropicLLM:
    """构造走 MockTransport 的客户端（真实 SDK 重试循环，无真实网络）。"""
    llm = AnthropicLLM(
        api_key="k", base_url="http://127.0.0.1:1",
        model_name="claude-x", max_retries=max_retries,
    )
    llm.client = AsyncAnthropic(
        base_url="http://127.0.0.1:1",
        api_key="k",
        max_retries=max_retries,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return llm


def test_module_has_no_tenacity_decorator():
    """模块源码不再引用 tenacity/@retry（死装饰器整体删除）。"""
    import inspect

    source = inspect.getsource(anthropic_llm_module)
    assert "tenacity" not in source
    assert "@retry" not in source


@pytest.mark.asyncio
async def test_network_error_retried_by_sdk_exactly_max_retries_plus_one():
    """正例：SDK 网络错误按 max_retries 重试，总尝试 = max_retries + 1。

    max_retries=3 → 恰好 4 次 HTTP（SDK 指数退避、Retry-After: 0 加速）；
    tenacity 已删，不再叠加第二套重试。异常最终以 SDK 原生或（H-06 落地后的）
    翻译 ModelProviderError 形态抛出，翻译断言归 H-06 测试文件收口。
    """
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(
            500, headers={"retry-after": "0"},
            json={"error": {"message": "boom"}},
        )

    llm = _make_llm(max_retries=3, handler=handler)
    with pytest.raises((InternalServerError, ModelProviderError)):
        await llm.generate_text("hi")
    assert calls["n"] == 4


@pytest.mark.asyncio
async def test_builtin_connection_error_not_swallowed():
    """反例：内建 ConnectionError 直接穿透——不被（已删的）第二套重试语义吞掉。

    装饰器删除后内建异常一次也不多试（恰好 1 次调用）；异常照常向上抛出
    （后续 H-06 落地后该路径经统一翻译为 ModelProviderError，两种形态都算穿透）。
    """
    llm = AnthropicLLM(
        api_key="k", base_url="http://127.0.0.1:1",
        model_name="claude-x", max_retries=3,
    )
    llm.client = MagicMock()
    llm.client.messages.create = AsyncMock(side_effect=ConnectionError("refused"))

    with pytest.raises((ConnectionError, ModelProviderError)):
        await llm.generate_text("hi")
    assert llm.client.messages.create.await_count == 1
