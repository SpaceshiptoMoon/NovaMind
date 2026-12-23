"""Ollama 思考开关注入测试：extra_config.thinking 经 quirks 下发到 /api/chat payload。

正反两用例：显式声明（True/False）时 payload 携带 think 字段；未声明时
payload 不携带（现有非思考模型行为不变，不被误伤）。
"""
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from novamind.shared.ai_models.llm.ollama_llm import OllamaLLM
from novamind.shared.ai_models.llm.quirks import resolve_quirks

# ========== quirks 层：extra_config.thinking 解析 ==========

def test_extra_config_think_false_resolves():
    """ollama 思考型模型声明 thinking=False → quirks.thinking 为显式 False。"""
    quirks = resolve_quirks("http://localhost:11435", "qwen3.5:0.8b", {"thinking": False})
    assert quirks.thinking is False


def test_extra_config_think_true_resolves():
    """thinking=True 显式开（如需保留思考链的场景）。"""
    quirks = resolve_quirks("http://localhost:11435", "qwen3.5:0.8b", {"thinking": True})
    assert quirks.thinking is True


def test_no_think_declaration_stays_none():
    """未声明 thinking → None（不发送字段，跟随 Ollama 服务端默认）。"""
    quirks = resolve_quirks("http://localhost:11435", "qwen3.5:0.8b", None)
    assert quirks.thinking is None


def test_non_bool_think_silently_ignored():
    """非布尔声明（字符串/数字）静默忽略落 None，不抛错。"""
    quirks = resolve_quirks("http://localhost:11435", "qwen3.5:0.8b", {"thinking": "false"})
    assert quirks.thinking is None


# ========== OllamaLLM payload 层：think 字段条件携带 ==========

def _make_llm(quirks_think: bool | None) -> OllamaLLM:
    llm = OllamaLLM.__new__(OllamaLLM)
    llm.api_key = ""
    llm.base_url = "http://localhost:11434"
    llm.model = "qwen3.5:0.8b"
    llm.timeout = 30
    llm.max_retries = 1
    llm._semaphore = None
    llm._max_concurrent = 5
    llm.default_system_prompt = "You are a helpful assistant."
    llm._http_client = None
    llm._http_client_lock = None
    if quirks_think is not None:
        llm.quirks = resolve_quirks(None, "", {"thinking": quirks_think})
    return llm


def _mock_ok(payload: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json = MagicMock(return_value=payload)
    resp.text = json.dumps(payload, ensure_ascii=False)
    resp.raise_for_status = MagicMock()
    return resp


@pytest.mark.asyncio
async def test_generate_text_payload_carries_think_false():
    """声明 think=False → 非流式 payload 显式携带 think:false。"""
    llm = _make_llm(quirks_think=False)
    llm._get_http_client = AsyncMock(return_value=MagicMock(
        post=AsyncMock(return_value=_mock_ok(
            {"message": {"content": "你好"}, "eval_count": 2},
        ))
    ))

    await llm.generate_text(prompt="hi")
    payload = llm._get_http_client.return_value.post.call_args.kwargs["json"]
    assert payload.get("think") is False


@pytest.mark.asyncio
async def test_generate_with_tools_payload_carries_think():
    """工具调用路径同样携带声明的 think 值。"""
    llm = _make_llm(quirks_think=True)
    llm._get_http_client = AsyncMock(return_value=MagicMock(
        post=AsyncMock(return_value=_mock_ok(
            {"message": {"content": "好的"}, "eval_count": 4},
        ))
    ))

    await llm.generate_with_tools(prompt="hi", tools=None)
    payload = llm._get_http_client.return_value.post.call_args.kwargs["json"]
    assert payload.get("think") is True


@pytest.mark.asyncio
async def test_stream_payload_carries_think_false():
    """流式路径同样携带声明的 think 值。"""
    llm = _make_llm(quirks_think=False)
    client = MagicMock()

    class _FakeStreamCtx:
        async def __aenter__(self):
            resp = MagicMock()
            resp.raise_for_status = MagicMock()

            async def _lines():
                yield json.dumps({"message": {"content": "你"}})
                yield json.dumps({"message": {"content": "好"}})

            resp.aiter_lines = _lines
            return resp

        async def __aexit__(self, *args):
            return None

    client.stream = MagicMock(return_value=_FakeStreamCtx())
    llm._get_http_client = AsyncMock(return_value=client)

    chunks = [chunk async for chunk in llm.generate_text_stream(prompt="hi")]
    assert "".join(chunks) == "你好"
    payload = client.stream.call_args.kwargs["json"]
    assert payload.get("think") is False


@pytest.mark.asyncio
async def test_no_declaration_omits_think_field():
    """未声明 think → payload 不含 think 键（非思考模型如 llama3 不被误伤，
    Ollama 对不支持思考的模型收到该字段会 400）。"""
    llm = _make_llm(quirks_think=None)
    llm._get_http_client = AsyncMock(return_value=MagicMock(
        post=AsyncMock(return_value=_mock_ok(
            {"message": {"content": "hi"}, "eval_count": 1},
        ))
    ))

    await llm.generate_text(prompt="hi")
    payload = llm._get_http_client.return_value.post.call_args.kwargs["json"]
    assert "think" not in payload


@pytest.mark.asyncio
async def test_generate_text_payload_think_false_from_supports_thinking():
    """快照语义：extra_config.supports_thinking=False（未声明 think）→ payload 显式 think:false。

    用户快照声明「模型不支持思考」必须传导到调用行为——仅省略 think 字段时
    服务端默认开思考，声明与行为相悖（qwen3.5:0.8b 空正文实测）。
    """
    llm = _make_llm(quirks_think=None)
    llm.quirks = resolve_quirks(None, "", {"supports_thinking": False})
    llm._get_http_client = AsyncMock(return_value=MagicMock(
        post=AsyncMock(return_value=_mock_ok(
            {"message": {"content": "你好"}, "eval_count": 2},
        ))
    ))

    await llm.generate_text(prompt="hi")
    payload = llm._get_http_client.return_value.post.call_args.kwargs["json"]
    assert payload.get("think") is False
