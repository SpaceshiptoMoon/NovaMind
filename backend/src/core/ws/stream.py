"""WebSocket 事件序列化与推送工具（notification 推送面共用）。

历史上的聊天流式推送（agent/qa/deep_research）已随 2026-11-15 工作台剥离删除，
其 ``run_stream_to_ws`` 一并移除；现存消费方为 notification 的 WS 推送。
"""
from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect


def envelope(event_type: str, data: dict[str, Any]) -> dict[str, Any]:
    """统一事件 envelope：``{"type": ..., "data": ...}``。

    取代 SSE 时代 4 端点三种不一致格式（``event:``+``data:`` / ``{type,data}`` /
    ``{event_type,data,timestamp}``），WS 化后统一为一种。
    """
    return {"type": event_type, "data": data}


def dumps_event(event: dict[str, Any]) -> str:
    """WS 事件 JSON 序列化。

    正常事件走快路径（与 ``WebSocket.send_json`` 等价）；service 组装的事件
    若含 datetime 等不可序列化对象（QA ``created_at`` 曾因此打崩 ASGI 连接），
    兜底 ``default=str`` 降级序列化，只影响该事件而不中断整个流。
    """
    try:
        return json.dumps(event, separators=(",", ":"), ensure_ascii=False)
    except TypeError:
        return json.dumps(
            event, separators=(",", ":"), ensure_ascii=False, default=str
        )


async def send_event(websocket: WebSocket, event: dict[str, Any]) -> None:
    """安全推送单个事件（``dumps_event`` + ``send_text``）。

    并发 send 场景（如各生产者持有独立的连接锁）也应经此函数，
    在各自锁内调用，保证兜底行为一致。
    """
    await websocket.send_text(dumps_event(event))
