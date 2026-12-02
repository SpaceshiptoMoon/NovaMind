"""core/ws/stream WS 事件序列化测试。

回归背景：QA chat_stream 的 user_message/done 事件曾直塞 ORM ``created_at``
（datetime），WS ``send_json`` 裸 ``json.dumps`` 抛 ``TypeError: Object of type
datetime is not JSON serializable``，打崩整个 ASGI 连接（客户端仅看到静默断连）。
修复两层：service 层 datetime 显式 ``isoformat()``（精确）；传输层
``dumps_event`` 兜底 ``default=str``（防御）。
（``run_stream_to_ws`` 及其用例已随聊天流式端点剥离删除，2026-12。）
"""
from datetime import datetime
from typing import Any

import pytest
from novamind.core.ws import dumps_event, envelope

pytestmark = pytest.mark.unit


@pytest.mark.unit
class TestDumpsEvent:
    def test_plain_event_fast_path(self) -> None:
        """纯 JSON 类型事件正常序列化，输出与 send_json 等价。"""
        event = envelope("content", {"content": "你好"})
        text = dumps_event(event)
        assert '"type":"content"' in text
        assert '"content":"你好"' in text

    def test_datetime_fallback_to_str(self) -> None:
        """事件含 datetime 时兜底 default=str 降级序列化，不抛 TypeError。"""
        event = envelope("user_message", {
            "id": 1,
            "created_at": datetime(2026, 9, 11, 12, 0, 0),
        })
        text = dumps_event(event)
        assert "2026-09-11 12:00:00" in text

    def test_mixed_payload(self) -> None:
        """混合类型（嵌套 datetime + 普通 dict/list）整体可序列化。"""
        event = envelope("done", {
            "created_at": datetime(2026, 9, 11),
            "sources": [{"index": 1, "score": 0.9}],
        })
        assert dumps_event(event)
