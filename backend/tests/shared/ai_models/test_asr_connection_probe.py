"""ASR OpenAI 协议探针状态码判据回归测试（audit L-13）。

背景：探针此前除 401/403/5xx 外一律判"连接成功"——404（模型名/路径错）与
429（限流）也放行。ASR 保存时不验证、探针是唯一闸门，放行会拖到音视频解析
才暴露。修复：补 404/429 两个失败分支；400 放行有依据（静音探测的已知副作用）。

验证不变量（正反两用例）：
1. 200 与 400 不抛（400 既有行为不回归）；
2. 404/429 抛 ValueError 且消息含状态码与可操作指引；
3. 401/403/5xx 既有失败分支不回归。
"""
import pytest
from novamind.shared.ai_models.connection_testers.asr import ASRConnectionTester

pytestmark = pytest.mark.unit


class _FakeResponse:
    def __init__(self, status_code: int):
        self.status_code = status_code


class _FakeAsyncClient:
    """替身 httpx.AsyncClient：恒定返回预设状态码，记录请求 URL。"""

    status_code = 200
    requested_urls: list[str] = []

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def post(self, url, **kwargs):
        _FakeAsyncClient.requested_urls.append(url)
        return _FakeResponse(_FakeAsyncClient.status_code)


@pytest.fixture
def probe_client(monkeypatch, request):
    """按 param 钉住替身客户端的响应状态码并接管 httpx.AsyncClient。"""
    _FakeAsyncClient.status_code = request.param
    _FakeAsyncClient.requested_urls = []
    import httpx

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    return _FakeAsyncClient


def _install_status(monkeypatch, status_code: int) -> None:
    """非参数化用例直接安装指定状态码的替身客户端。"""
    _FakeAsyncClient.status_code = status_code
    _FakeAsyncClient.requested_urls = []
    import httpx

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)


@pytest.mark.asyncio
@pytest.mark.parametrize("probe_client", [200, 400], indirect=True)
async def test_probe_passes_on_2xx_and_400(probe_client):
    """正例：200 与 400 均视为可达，不抛错。"""
    await ASRConnectionTester().test(
        protocol="openai", model="whisper-1", api_key="sk-test", base_url="https://x.example.com/v1"
    )
    assert probe_client.requested_urls == ["https://x.example.com/v1/audio/transcriptions"]


@pytest.mark.asyncio
@pytest.mark.parametrize("probe_client", [404, 429], indirect=True)
async def test_probe_rejects_404_and_429(probe_client):
    """反例：404/429 抛 ValueError，消息含状态码。"""
    status = probe_client.status_code
    with pytest.raises(ValueError, match=str(status)):
        await ASRConnectionTester().test(
            protocol="openai", model="whisper-1", api_key="sk-test", base_url="https://x.example.com/v1"
        )


@pytest.mark.asyncio
async def test_probe_404_message_mentions_model_name_and_base_url(monkeypatch):
    """反例：404 指引显式指向模型名与 Base URL 两个排查方向。"""
    _install_status(monkeypatch, 404)
    with pytest.raises(ValueError, match="模型名拼写与 Base URL"):
        await ASRConnectionTester().test(
            protocol="openai", model="whisper-1", api_key="sk-test", base_url=None
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("probe_client", [401, 403, 500], indirect=True)
async def test_probe_existing_failures_not_regressed(probe_client):
    """反例：401/403/5xx 既有失败分支不回归。"""
    status = probe_client.status_code
    with pytest.raises(ValueError, match=str(status)):
        await ASRConnectionTester().test(
            protocol="openai", model="whisper-1", api_key="sk-test", base_url="https://x.example.com/v1"
        )
