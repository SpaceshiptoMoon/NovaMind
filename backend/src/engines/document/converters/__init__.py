"""文档格式转换器模块（旧版 .doc 在线迁移、PPT→PDF 转换等）。"""
from novamind.engines.document.converters.doc_converter import (
    DocConversionError,
    convert_doc_to_docx,
)
from novamind.engines.document.converters.ppt_converter import (
    PptConversionError,
    convert_ppt_to_pdf,
)

__all__ = [
    "DocConversionError",
    "convert_doc_to_docx",
    "PptConversionError",
    "convert_ppt_to_pdf",
]
