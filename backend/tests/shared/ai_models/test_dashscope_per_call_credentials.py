"""DashScope 凭据逐调用透传回归测试（audit H-05）。

背景：``configure_dashscope`` 曾把每用户凭据/端点写进 dashscope 模块级全局
（``dashscope.api_key``/``base_http_api_url``）——arq 同进程下用户 A 的后台转写
可能以用户 B（探针）的 key 计费；探针表单填的 base_url 永久改写全局端点。
修复：全局写入整体删除，凭据/端点经 SDK 显式形参逐调用透传
（Transcription.async_call/wait 均有 api_key 形参；base_address 经 kwargs
透传，仅 None 才回退全局——dashscope 1.25.19 实测）。

验证不变量（正反两用例）：
1. submit/await 全链路逐调用携带 api_key 与归一 base_address；
2. 全程无人写 dashscope 模块级全局（SENTINEL 断言）；
3. 两用户并发交错各带各的 key，无串扰；
4. 探针（DashScope 协议）空 key 显式报错，不再隐式沿用残留全局；
5. resolve_dashscope_base_address 地址归一（/compatible-mode/v1 剥离、/api/v1 补齐）。
"""
import asyncio
from types import SimpleNamespace

import dashscope
import pytest
from novamind.shared.ai_models.asr import (
    await_transcription,
    await_transcription_async,
    submit_transcription,
)
from novamind.shared.ai_models.asr.dashscope_client import resolve_dashscope_base_address
from novamind.shared.ai_models.connection_testers.asr import ASRConnectionTester

pytestmark = pytest.mark.unit

GLOBAL_API_KEY_SENTINEL = "SENTINEL-GLOBAL-KEY"
GLOBAL_BASE_SENTINEL = "SENTINEL-GLOBAL-BASE"


@pytest.fixture(autouse=True)
def _pin_global_state(monkeypatch):
    """把 dashscope 模块级全局钉在哨兵值：任何写入都会在断言中现形。"""
    monkeypatch.setattr(dashscope, "api_key", GLOBAL_API_KEY_SENTINEL)
    monkeypatch.setattr(dashscope, "base_http_api_url", GLOBAL_BASE_SENTINEL)


class _TranscriptionStub:
    """捕获 async_call/wait 调用参数的 SDK 桩（async_call 按脚本出响应）。"""

    def __init__(self):
        self.async_calls: list[dict] = []
        self.waits: list[dict] = []

    def async_call(self, **kwargs):
        self.async_calls.append(kwargs)
        return SimpleNamespace(output=SimpleNamespace(task_id="task-1"), status_code=200)

    def wait(self, **kwargs):
        self.waits.append(kwargs)
        return SimpleNamespace(
            status_code=200,
            output={"task_status": "SUCCEEDED", "task_id": "task-1", "results": []},
        )


@pytest.fixture
def transcription_stub(monkeypatch) -> _TranscriptionStub:
    stub = _TranscriptionStub()
    monkeypatch.setattr(
        "dashscope.audio.asr.Transcription.async_call", stub.async_call
    )
    monkeypatch.setattr("dashscope.audio.asr.Transcription.wait", stub.wait)
    return stub


# ========== 1. 逐调用形参透传 ==========


def test_submit_passes_api_key_and_base_address_per_call(transcription_stub):
    """正例：提交任务携带逐调用 api_key 与归一 base_address。"""
    submit_transcription(
        model="paraformer-v2",
        file_urls=["https://example.com/a.wav"],
        api_key="sk-user-b",
        base_url="https://x.example.com/compatible-mode/v1",
    )
    call = transcription_stub.async_calls[0]
    assert call["api_key"] == "sk-user-b"
    assert call["base_address"] == "https://x.example.com/api/v1"


def test_await_passes_api_key_and_base_address_per_call(transcription_stub):
    """正例：轮询 wait 同样逐调用携带 api_key 与归一 base_address。"""
    await_transcription("task-1", api_key="sk-user-b", base_url="https://x.example.com/")
    call = transcription_stub.waits[0]
    assert call["api_key"] == "sk-user-b"
    assert call["base_address"] == "https://x.example.com/api/v1"


@pytest.mark.asyncio
async def test_async_wrapper_forwards_credential_params(transcription_stub):
    """正例：async 包装把 api_key/base_url 下放给同步轮询。"""
    await await_transcription_async(
        "task-1", api_key="sk-user-b", base_url="https://x.example.com/api/v1"
    )
    call = transcription_stub.waits[0]
    assert call["api_key"] == "sk-user-b"
    assert call["base_address"] == "https://x.example.com/api/v1"


def test_none_params_fall_back_to_sdk_default_not_global(transcription_stub):
    """None 形参显式带 None 下传（SDK 回落官方默认），绝不读进程级全局残留。"""
    submit_transcription(model="paraformer-v2", file_urls=["https://example.com/a.wav"])
    call = transcription_stub.async_calls[0]
    assert call["api_key"] is None
    assert call["base_address"] is None
    assert dashscope.api_key == GLOBAL_API_KEY_SENTINEL
    assert dashscope.base_http_api_url == GLOBAL_BASE_SENTINEL


# ========== 2. 全局不被写（SENTINEL 断言，反例方向） ==========


def test_full_chain_never_writes_module_global(transcription_stub):
    """反例方向：提交+轮询全链路后，dashscope 模块级全局仍是哨兵值。"""
    submit_transcription(
        model="paraformer-v2",
        file_urls=["https://example.com/a.wav"],
        api_key="sk-user-b",
        base_url="https://x.example.com/compatible-mode/v1",
    )
    await_transcription("task-1", api_key="sk-user-b", base_url="https://x.example.com/")
    assert dashscope.api_key == GLOBAL_API_KEY_SENTINEL
    assert dashscope.base_http_api_url == GLOBAL_BASE_SENTINEL


def test_concurrent_users_no_cross_talk(transcription_stub):
    """反例方向：两用户并发交错提交，各带各的 key/端点，无串扰。

    旧全局写在 A 提交后会把全局钉在 A 的 key 上——B 提交读全局即串扰；
    逐调用传参下每个调用自成一体（含跨线程交错）。
    """

    def submit_as(user_key: str, user_url: str) -> None:
        submit_transcription(
            model="paraformer-v2",
            file_urls=["https://example.com/a.wav"],
            api_key=user_key,
            base_url=user_url,
        )

    async def interleave() -> None:
        await asyncio.gather(
            asyncio.to_thread(submit_as, "sk-user-a", "https://a.example.com/"),
            asyncio.to_thread(submit_as, "sk-user-b", "https://b.example.com/"),
            asyncio.sleep(0.01),
        )

    asyncio.run(interleave())
    assert dashscope.api_key == GLOBAL_API_KEY_SENTINEL
    keyed = {call["api_key"] for call in transcription_stub.async_calls}
    assert keyed == {"sk-user-a", "sk-user-b"}
    addr_of = {c["api_key"]: c["base_address"] for c in transcription_stub.async_calls}
    assert addr_of["sk-user-a"] == "https://a.example.com/api/v1"
    assert addr_of["sk-user-b"] == "https://b.example.com/api/v1"


# ========== 3. 探针空 key 显式报错（反例） ==========


@pytest.mark.asyncio
async def test_dashscope_probe_empty_key_raises(transcription_stub):
    """反例：DashScope 探针空 key 显式报错，不隐式沿用残留全局凭据。"""
    with pytest.raises(ValueError, match="API Key"):
        await ASRConnectionTester().test(
            protocol="dashscope", model="paraformer-v2", api_key="", base_url=None
        )
    assert transcription_stub.async_calls == []  # 未发出任何请求


# ========== 4. 地址归一 helper ==========


def test_resolve_base_address_strips_compatible_mode():
    assert (
        resolve_dashscope_base_address("https://x.com/compatible-mode/v1")
        == "https://x.com/api/v1"
    )


def test_resolve_base_address_appends_api_v1():
    assert resolve_dashscope_base_address("https://x.com/") == "https://x.com/api/v1"
    assert resolve_dashscope_base_address("https://x.com") == "https://x.com/api/v1"


def test_resolve_base_address_keeps_api_v1_suffix():
    assert (
        resolve_dashscope_base_address("https://x.com/api/v1") == "https://x.com/api/v1"
    )


def test_resolve_base_address_none_and_empty():
    assert resolve_dashscope_base_address(None) is None
    assert resolve_dashscope_base_address("") is None
