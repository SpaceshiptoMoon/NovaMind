"""
文本工具模块

提供 token 计数与 PUA 字符归一化功能（历史上的文本压缩能力已移除，
导出清单中的 TextCompressor 系列为幻影导出，2026-12 清理）。
"""
from .pua_normalize import normalize_pua_text, replace_pua
from .token_counter import TokenCounter

__all__ = [
    "TokenCounter",
    "normalize_pua_text",
    "replace_pua",
]
