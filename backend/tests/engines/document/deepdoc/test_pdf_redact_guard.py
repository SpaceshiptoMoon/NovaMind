"""涂黑遮蔽门禁：假涂黑（黑矩形盖字）的字符不得泄入解析产物。

背景（2026-12-03 探针实证，test_data/deepdoc_models/test_redact_probe.py）：
假涂黑 PDF 的文字层完好，融合路径按坐标把被盖字符收进产物——被涂抹的
「机密」内容随 full_text/chunks 入库泄露。遮蔽判据是双重深色（覆盖区填充
深色 + 字符自身深色）：黑底白字（深色横幅设计）不误杀，黑底黑字（不可见
的被涂抹内容）必丢。
"""
from __future__ import annotations

import pdfplumber
import pytest
import fitz

from novamind.engines.document.integrations.deepdoc.parsers.pdf import RAGFlowPdfParser

SECRET = "INTERNAL-ONLY SECRET-REDACT-FAKE-9527 salary=50000-CNY"
PUBLIC = "Public section 1: normal business content line for density."


def _fake_redacted_pdf_bytes() -> bytes:
    """公开行 + 假涂黑机密行（黑矩形 overlay，文字层完好）。"""
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), PUBLIC, fontsize=11)
    page.insert_text((72, 140), SECRET, fontsize=11)
    for r in page.search_for(SECRET):
        page.draw_rect(
            fitz.Rect(r.x0 - 6, r.y0 - 3, r.x1 + 6, r.y1 + 3),
            color=(0, 0, 0),
            fill=(0, 0, 0),
            overlay=True,
        )
    data = doc.tobytes()
    doc.close()
    return data


def _open_first_page(pdf_bytes: bytes):
    pdf = pdfplumber.open(io := __import__("io").BytesIO(pdf_bytes))
    return pdf, pdf.pages[0]


@pytest.mark.unit
class TestRedactionCoverDetection:
    def test_black_fill_rect_detected_as_cover(self) -> None:
        """深色填充矩形被识别为遮蔽区。"""
        pdf, page = _open_first_page(_fake_redacted_pdf_bytes())
        try:
            parser = RAGFlowPdfParser.__new__(RAGFlowPdfParser)
            covers = parser._redaction_cover_rects(page)
            assert covers, "黑矩形未被识别为遮蔽区"
            # 覆盖区应横跨机密行（y≈137-148 区域）
            assert any(c[3] > 130 and c[1] < 150 for c in covers)
        finally:
            pdf.close()

    def test_light_fill_and_stroke_not_cover(self) -> None:
        """浅色填充与纯描边矩形不算遮蔽区（避免误杀设计元素）。"""
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 100), PUBLIC, fontsize=11)
        page.draw_rect(fitz.Rect(60, 120, 540, 140), color=(0, 0, 0))  # 仅描边
        page.draw_rect(fitz.Rect(60, 150, 540, 170), color=(1, 1, 1), fill=(1, 1, 1))  # 白色填充
        data = doc.tobytes()
        doc.close()
        pdf, page = _open_first_page(data)
        try:
            parser = RAGFlowPdfParser.__new__(RAGFlowPdfParser)
            assert parser._redaction_cover_rects(page) == []
        finally:
            pdf.close()

    def test_redact_annot_intent_detected(self) -> None:
        """未 apply 的 Redact 注解（涂抹意图）也被识别。"""
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 100), SECRET, fontsize=11)
        page.add_redact_annot(fitz.Rect(60, 90, 540, 112))  # 不 apply
        data = doc.tobytes()
        doc.close()
        pdf, page = _open_first_page(data)
        try:
            parser = RAGFlowPdfParser.__new__(RAGFlowPdfParser)
            covers = parser._redaction_cover_rects(page)
            assert covers, "Redact 注解未被识别"
        finally:
            pdf.close()


@pytest.mark.unit
class TestDropRedactedChars:
    def setup_method(self) -> None:
        self.parser = RAGFlowPdfParser.__new__(RAGFlowPdfParser)

    @staticmethod
    def _char(text: str, x0: float, top: float, x1: float, bottom: float, color) -> dict:
        return {
            "text": text,
            "x0": x0,
            "top": top,
            "x1": x1,
            "bottom": bottom,
            "non_stroking_color": color,
            "upright": True,
        }

    def test_covered_dark_char_dropped(self) -> None:
        """被深色遮蔽区覆盖的深色字符丢弃。"""
        chars = [self._char("X", 100, 138, 108, 148, (0, 0, 0))]
        kept, dropped = self.parser._drop_redacted_chars(chars, [(90, 135, 200, 152)])
        assert dropped == 1 and kept == []

    def test_covered_light_char_kept(self) -> None:
        """深底白字（设计横幅）不误杀。"""
        chars = [self._char("Y", 100, 138, 108, 148, (1, 1, 1))]
        kept, dropped = self.parser._drop_redacted_chars(chars, [(90, 135, 200, 152)])
        assert dropped == 0 and kept == chars

    def test_partial_cover_below_ratio_kept(self) -> None:
        """覆盖面积不足 50% 的字符保留。"""
        chars = [self._char("Z", 100, 138, 108, 148, (0, 0, 0))]
        kept, dropped = self.parser._drop_redacted_chars(
            chars, [(90, 147.9, 200, 152)]
        )
        assert dropped == 0 and kept == chars

    def test_uncovered_chars_untouched(self) -> None:
        """遮蔽区外的字符全保留。"""
        chars = [
            self._char("A", 72, 95, 80, 105, (0, 0, 0)),
            self._char("B", 300, 200, 308, 210, (0, 0, 0)),
        ]
        kept, dropped = self.parser._drop_redacted_chars(chars, [(90, 135, 200, 152)])
        assert dropped == 0 and len(kept) == 2

    def test_missing_color_treated_as_dark(self) -> None:
        """字符颜色缺失按深色保守丢弃（失败方向安全）。"""
        chars = [self._char("X", 100, 138, 108, 148, None)]
        kept, dropped = self.parser._drop_redacted_chars(chars, [(90, 135, 200, 152)])
        assert dropped == 1 and kept == []


@pytest.mark.unit
class TestExtractPageCharsGuard:
    def test_fake_redacted_secret_not_in_chars(self) -> None:
        """端到端：假涂黑页的字符抽取不含机密串，公开行保留。"""
        parser = RAGFlowPdfParser.__new__(RAGFlowPdfParser)
        data = _fake_redacted_pdf_bytes()
        pdf = pdfplumber.open(io := __import__("io").BytesIO(data))
        try:
            chars = parser._extract_page_chars(pdf.pages, 0)
            joined = "".join(str(c.get("text", "")) for c in chars)
            assert "SECRET-REDACT" not in joined, "被涂抹机密泄入字符层"
            assert "salary=50000-CNY" not in joined
            assert "Public section" in joined, "公开行被误伤"
        finally:
            pdf.close()

    def test_normal_page_chars_untouched(self) -> None:
        """无涂黑的普通页字符抽取不受影响。"""
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 100), PUBLIC, fontsize=11)
        data = doc.tobytes()
        doc.close()
        parser = RAGFlowPdfParser.__new__(RAGFlowPdfParser)
        pdf = pdfplumber.open(io := __import__("io").BytesIO(data))
        try:
            chars = parser._extract_page_chars(pdf.pages, 0)
            joined = "".join(str(c.get("text", "")) for c in chars)
            assert "Public section" in joined
        finally:
            pdf.close()
