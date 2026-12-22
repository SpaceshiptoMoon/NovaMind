"""D-13 回归：模型上游超时必须落 provider 类网络错误，不得以 500 INTERNAL_ERROR 兜底。

背景（docs/test-report-audit-fixes-2026-12.md D-13 / L2 P-3）：模型 extra_config
timeout:1 + 挂起上游 → 请求 ≈1s 失败（传导及时）但信封是 500 INTERNAL_ERROR——
httpx.TimeoutException / openai APITimeoutError 不继承内置 ConnectionError/TimeoutError
且无 status_code，translate_provider_error 的透传分支把它们当「非模型调用异常」
原样放行。修复后网络层异常族统一收口为 ModelNetworkError（超时 504 / 连接失败
502），网关映射 api_error 信封。
"""
import asyncio
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import httpx
import pytest
from novamind.features.agent_api.schemas.gateway_schema import ChatCompletionRequest
from novamind.features.agent_api.services.openai_gateway_service import (
    OpenAiGatewayService,
    provider_error_to_openai,
)
from novamind.shared.ai_models.errors import (
    ModelNetworkError,
    ModelProviderError,
    ModelRateLimitError,
    translate_provider_error,
)

pytestmark = pytest.mark.unit

TIMEOUT_HUMAN = "超时"
CONN_HUMAN = "无法连接"


class TestNetworkExceptionFamily:
    """httpx/openai 网络异常族收口为 ModelNetworkError（按根因分 504/502）。"""

    def test_httpx_read_timeout_maps_to_timeout(self):
        translated = translate_provider_error(httpx.ReadTimeout("timed out"), model="m1")
        assert isinstance(translated, ModelNetworkError)
        assert translated.is_timeout is True
        assert translated.status_code == 504
        assert TIMEOUT_HUMAN in translated.human_message

    def test_httpx_connect_error_maps_to_connection_failure(self):
        translated = translate_provider_error(httpx.ConnectError("connection refused"))
        assert isinstance(translated, ModelNetworkError)
        assert translated.is_timeout is False
        assert translated.status_code == 502
        assert CONN_HUMAN in translated.human_message

    def test_openai_api_timeout_error_maps_to_timeout(self):
        """P-3 实型：openai SDK 把 httpx 超时包装为 APITimeoutError。"""
        from openai import APITimeoutError

        exc = APITimeoutError("Request timed out.")
        translated = translate_provider_error(exc, model="m1")
        assert isinstance(translated, ModelNetworkError)
        assert translated.is_timeout is True
        assert translated.status_code == 504
        assert TIMEOUT_HUMAN in translated.human_message
        assert translated.model == "m1"

    def test_openai_api_connection_error_maps_to_connection_failure(self):
        import httpx as _httpx
        from openai import APIConnectionError

        exc = APIConnectionError(request=_httpx.Request("POST", "https://x/v1"))
        translated = translate_provider_error(exc)
        assert isinstance(translated, ModelNetworkError)
        assert translated.is_timeout is False
        assert translated.status_code == 502

    def test_builtin_timeout_and_connection_error_still_classified(self):
        """内置网络异常族不回归：仍被分类（升级为 ModelNetworkError 子类）。"""
        t = translate_provider_error(TimeoutError("connection timed out"))
        c = translate_provider_error(ConnectionError("refused"))
        assert isinstance(t, ModelNetworkError) and t.is_timeout is True
        assert isinstance(c, ModelNetworkError) and c.is_timeout is False


class TestPassthroughUnaffected:
    """透传与既有分类不回归（不误伤）。"""

    def test_non_network_exception_still_passes_through(self):
        class AppLogicError(Exception):
            pass

        exc = AppLogicError("prompt too long")
        assert translate_provider_error(exc) is exc

    def test_http_status_classification_unaffected(self):
        """带状态码的错误仍走原分类（429/403/5xx）。"""
        e429 = translate_provider_error(Exception("Error code: 429 - slow down"))
        assert isinstance(e429, ModelRateLimitError)
        assert not isinstance(e429, ModelNetworkError)
        e403 = translate_provider_error(Exception("Error code: 403 - denied"))
        assert "无权访问" in e403.message
        e500 = translate_provider_error(Exception("Error code: 500 - internal"))
        assert "暂不可用" in e500.message


class TestGatewayEnvelope:
    """网关信封映射：网络错误 → api_error type + 504/502，不再是 500 INTERNAL_ERROR。"""

    def test_timeout_envelope(self):
        exc = ModelNetworkError("模型服务响应超时（网络慢或上游过载）", is_timeout=True)
        status, body = provider_error_to_openai(exc)
        assert status == 504
        assert body["error"]["type"] == "api_error"
        assert body["error"]["code"] == "upstream_timeout"
        assert TIMEOUT_HUMAN in body["error"]["message"]

    def test_connection_failure_envelope(self):
        exc = ModelNetworkError("无法连接到模型服务（地址不可达或服务未启动）", is_timeout=False)
        status, body = provider_error_to_openai(exc)
        assert status == 502
        assert body["error"]["type"] == "api_error"
        assert body["error"]["code"] == "provider_error"


class TestGatewayServiceBoundary:
    """service 层：上游超时异常在网关 except 边界被翻译（不再原样穿透到 500）。"""

    @staticmethod
    def _service_with_client(exc: Exception) -> OpenAiGatewayService:
        svc = OpenAiGatewayService.__new__(OpenAiGatewayService)  # 跳过 session 装配
        fake_client = SimpleNamespace(
            generate_text_structured=AsyncMock(side_effect=exc),
        )
        svc._resolve_llm_client = AsyncMock(
            return_value=(fake_client, SimpleNamespace(tools=True, thinking=True))
        )
        return svc

    @staticmethod
    def _request() -> ChatCompletionRequest:
        return ChatCompletionRequest(
            model="hang-model",
            messages=[{"role": "user", "content": "hi"}],
            stream=False,
        )

    def test_upstream_timeout_translated_at_gateway_boundary(self):
        from openai import APITimeoutError

        svc = self._service_with_client(APITimeoutError("Request timed out."))
        with pytest.raises(ModelNetworkError) as ei:
            asyncio.run(svc.create_chat_completion(1, self._request()))
        assert ei.value.is_timeout is True

    @staticmethod
    def _service_with_return(payload) -> OpenAiGatewayService:
        svc = OpenAiGatewayService.__new__(OpenAiGatewayService)
        fake_client = SimpleNamespace(
            generate_text_structured=AsyncMock(return_value=payload),
        )
        svc._resolve_llm_client = AsyncMock(
            return_value=(fake_client, SimpleNamespace(tools=True, thinking=True))
        )
        return svc

    def test_normal_path_unaffected(self):
        """正常回包不回归：网关正常组装响应。"""
        svc = self._service_with_return(
            SimpleNamespace(content="pong", reasoning=None, finish_reason="stop", usage=None)
        )
        result = asyncio.run(svc.create_chat_completion(1, self._request()))
        assert result["choices"][0]["message"]["content"] == "pong"


class _HangingServer:
    """接受连接但不响应的本地挂起服务（P-3 同款上游形态，零外部依赖）。"""

    def __init__(self):
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        self._sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                continue
            # 吞掉请求字节但永不回包：对端 read 挂起直到客户端超时
            threading.Thread(target=self._drain, args=(conn,), daemon=True).start()

    @staticmethod
    def _drain(conn):
        try:
            conn.settimeout(30)
            while conn.recv(65536):
                pass
        except OSError:
            pass

    @property
    def base_v1(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self):
        self._stop.set()
        self._thread.join(timeout=2)
        self._sock.close()


class TestP3HangUpstreamIntegration:
    """P-3 场景复刻：timeout=1 + 挂起上游 → ≈1s 抛 ModelNetworkError（超时类）。"""

    def test_hang_upstream_yields_timeout_network_error_fast(self):
        server = _HangingServer()
        try:
            from novamind.shared.ai_models.llm.openai_compatible import OpenAICompatibleLLM

            client = OpenAICompatibleLLM(
                api_key="sk-hang",
                base_url=server.base_v1,
                model_name="hang-llm",
                timeout=1,
                max_retries=0,
            )
            started = time.monotonic()
            with pytest.raises(ModelNetworkError) as ei:
                asyncio.run(
                    client.generate_text_structured([{"role": "user", "content": "hi"}])
                )
            elapsed = time.monotonic() - started
            assert ei.value.is_timeout is True
            assert ei.value.status_code == 504
            assert TIMEOUT_HUMAN in ei.value.human_message
            # 传导及时：失败发生在超时附近（含少量调度开销），绝不挂到长时间
            assert elapsed < 5, f"超时传导应 ≈1s（实际 {elapsed:.2f}s）"
            assert elapsed > 0.3, f"失败过快（{elapsed:.3f}s）疑似未打到上游"
        finally:
            server.close()


class TestProviderErrorSubclassCompat:
    """ModelNetworkError 是 ModelProviderError 子类：既有 isinstance 兼容不回归。"""

    def test_network_error_is_provider_error(self):
        exc = ModelNetworkError("x", is_timeout=True)
        assert isinstance(exc, ModelProviderError)
