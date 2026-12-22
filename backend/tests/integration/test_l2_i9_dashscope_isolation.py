"""I-9 DashScope 并发隔离（L2 集成，进程内真实 glue + 捕获 stub）。

对应 docs/test-plan-audit-fixes-2026-12.md 第四节 I-9（审计 H-05）：
两用户并发提交转写 → 各带各的 api_key/base_address；dashscope.api_key
模块级全局全程不被写。
"""
from __future__ import annotations

import asyncio
import threading
import time
from http import HTTPStatus
from types import SimpleNamespace

import dashscope
import pytest

from tests.integration.guitest_common import (
    SUFFIX,
    clear_rate_limit_keys,
    common_marks,
)

pytestmark = common_marks


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    clear_rate_limit_keys()
    yield
    clear_rate_limit_keys()


class _Capture:
    """Transcription.async_call/wait 捕获桩：记录 kwargs 与调用时全局值。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.submit_calls: list[dict] = []
        self.wait_calls: list[dict] = []
        self.global_api_key_at_calls: list = []
        self.delay = 0.15  # 制造真实交错窗口

    def async_call(self, **kw):
        with self.lock:
            self.submit_calls.append(kw)
            self.global_api_key_at_calls.append(getattr(dashscope, "api_key", "UNSET"))
        time.sleep(self.delay)  # 并发下让两线程真实交错
        return SimpleNamespace(output=SimpleNamespace(task_id=f"task-{len(self.submit_calls)}"),
                               status_code=HTTPStatus.OK)

    def wait(self, **kw):
        with self.lock:
            self.wait_calls.append(kw)
        return SimpleNamespace(
            status_code=HTTPStatus.OK,
            output={"task_status": "SUCCEEDED", "results": [{
                "transcription_url": "https://stub/x",
                "sentences": [{"text": f"seg-{kw.get('api_key')}", "begin_time": 0,
                               "end_time": 1500}]}]})


@pytest.fixture
def captured(monkeypatch):
    """替换 Transcription.async_call/wait 为捕获桩（不触网）。"""
    cap = _Capture()
    monkeypatch.setattr(dashscope.audio.asr.Transcription, "async_call", cap.async_call)
    monkeypatch.setattr(dashscope.audio.asr.Transcription, "wait", cap.wait)
    return cap


def _submit_and_wait(client, api_key, base_url, results, errors, idx):
    """单用户链路：提交 + 轮询 + 解析段（与产品调用形态一致）。"""
    from novamind.shared.ai_models.asr.dashscope_client import (
        await_transcription_async,
        extract_segments,
        submit_transcription,
    )
    try:
        resp = submit_transcription(
            model="paraformer-v2",
            file_urls=[f"https://minio.example/{client}/audio.mp3"],
            api_key=api_key, base_url=base_url,
        )
        task_id = resp.output.task_id
        output = asyncio.run(await_transcription_async(task_id, api_key=api_key,
                                                       base_url=base_url))
        segs = extract_segments(output)
        results[idx] = {"task_id": task_id, "segments": segs}
    except Exception as e:  # noqa: BLE001
        errors[idx] = repr(e)


def test_i9_concurrent_transcription_credential_isolation(captured):
    """两用户并发转写：kwargs 各带各的凭证/端点；dashscope.api_key 全程不被写。"""
    users = {
        "alice": {"api_key": f"sk-alice-{SUFFIX}", "base_url": "https://alice.dashscope.aliyuncs.com/api/v1"},
        "bob": {"api_key": f"sk-bob-{SUFFIX}", "base_url": None},  # None → SDK 默认端点
    }
    global_before = getattr(dashscope, "api_key", None)

    results: dict = {}
    errors: dict = {}
    threads = [
        threading.Thread(target=_submit_and_wait,
                         args=(name, cfg["api_key"], cfg["base_url"], results, errors, name))
        for name, cfg in users.items()
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors, f"并发转写链路不应报错：{errors}"
    assert set(results) == {"alice", "bob"}, f"两用户都应完成：{results}"

    # 提交：各带各的 api_key；base_address 归一（alice 带 /api/v1，bob None）
    assert len(captured.submit_calls) == 2, f"应恰好两次提交：{len(captured.submit_calls)}"
    by_key = {c["api_key"]: c for c in captured.submit_calls}
    assert set(by_key) == {users["alice"]["api_key"], users["bob"]["api_key"]}, \
        f"提交应各自携带用户 api_key：{[c.get('api_key') for c in captured.submit_calls]}"
    alice_call = by_key[users["alice"]["api_key"]]
    bob_call = by_key[users["bob"]["api_key"]]
    assert alice_call["base_address"] == "https://alice.dashscope.aliyuncs.com/api/v1", \
        f"alice base_address 应归一带 /api/v1：{alice_call['base_address']}"
    assert bob_call["base_address"] is None, f"bob 未配置 base_url 应 None：{bob_call['base_address']}"
    # file_urls 无串：各自上传各自对象
    assert alice_call["file_urls"][0].startswith("https://minio.example/alice/")
    assert bob_call["file_urls"][0].startswith("https://minio.example/bob/")

    # 轮询：同样逐调用携带凭证
    wait_keys = {c.get("api_key") for c in captured.wait_calls}
    assert wait_keys == {users["alice"]["api_key"], users["bob"]["api_key"]}, \
        f"轮询应各带各的 api_key：{wait_keys}"

    # dashscope.api_key 全程不被写（含桩执行瞬间快照）
    assert captured.global_api_key_at_calls == [None, None], \
        f"调用瞬间模块级 api_key 应保持未写：{captured.global_api_key_at_calls}"
    assert getattr(dashscope, "api_key", None) == global_before, \
        "dashscope.api_key 模块级全局在链路结束后不得被写"


def test_i9_base_address_normalization():
    """base_address 归一化矩阵：剥 compatible-mode、补 /api/v1、None 原样。"""
    from novamind.shared.ai_models.asr.dashscope_client import resolve_dashscope_base_address
    assert resolve_dashscope_base_address(None) is None
    assert resolve_dashscope_base_address("") is None
    assert resolve_dashscope_base_address(
        "https://dashscope.aliyuncs.com/compatible-mode/v1") == "https://dashscope.aliyuncs.com/api/v1"
    assert resolve_dashscope_base_address(
        "https://dashscope.aliyuncs.com") == "https://dashscope.aliyuncs.com/api/v1"
    assert resolve_dashscope_base_address(
        "https://dashscope.aliyuncs.com/api/v1/") == "https://dashscope.aliyuncs.com/api/v1"
