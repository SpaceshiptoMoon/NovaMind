"""evaluation 检索命中判定共享件（evaluation_service 与 attribution_analyzer 双消费）。"""
from __future__ import annotations

from typing import Any


def chunk_matches_expected(chunk: dict[str, Any], expected: set[str]) -> bool:
    """判断单条检索结果是否命中期望来源（chunk_id 或 document_id 相等即命中）。

    document_id 比对统一转字符串，兼容测试集里的整数/字符串写法；
    检索结果若透传 source 层（ES _source），document_id 藏在 source 内。
    """
    if str(chunk.get("chunk_id", "")) in expected:
        return True
    doc_id = chunk.get("document_id")
    if doc_id is None and isinstance(chunk.get("source"), dict):
        doc_id = chunk["source"].get("document_id")
    return doc_id is not None and str(doc_id) in expected
