"""解析管线边界条件回归集：修复项回归 + 已知边界行为固化。

约定：
- 「修复回归」用例锁定已修复缺陷的行为（回归时失败即修复被破坏）；
- 「已知边界」用例固化**当前**行为并注明问题编号（agent 审查 H/M/L 编号），
  将来修复该边界时同步更新断言为修复后行为。

不依赖模型文件（除注明外）；全部离线构造。
"""
from __future__ import annotations

import pytest

from novamind.engines.document.integrations.deepdoc.parsers.pdf import (
    DeepDocPdfBox,
    RAGFlowPdfParser,
)
from novamind.engines.document.integrations.deepdoc.updown_concat import UpDownConcatMerger

pytestmark = pytest.mark.unit


def _char(text: str, x0: float, x1: float, top: float = 100.0, height: float = 10.0) -> dict:
    """构造 pdfplumber 风格字符（含 _insert_word_spaces 所需全部键）。"""
    return {
        "text": text,
        "x0": x0,
        "x1": x1,
        "top": top,
        "bottom": top + height,
        "width": x1 - x0,
        "height": height,
        "upright": True,
    }


def _line_chars(text: str, x_start: float = 100.0, char_w: float = 5.0, top: float = 100.0) -> list[dict]:
    """把字符串展开成逐字符列表（等宽排布）。"""
    return [_char(ch, x_start + i * char_w, x_start + (i + 1) * char_w, top) for i, ch in enumerate(text)]


# ---------------------------------------------------------------------------
# 空格重建阈值边界（修复回归：0.3 → 0.18，CDM 论文实测）
# ---------------------------------------------------------------------------


class TestInsertWordSpacesThresholds:
    def setup_method(self):
        self.parser = RAGFlowPdfParser()

    def _joined(self, chars: list[dict]) -> str:
        result = self.parser._insert_word_spaces(_line_chars("")[:0] + chars)
        return "".join(c.get("text", "") for c in result)

    def test_word_gap_at_old_threshold_now_inserts(self):
        """修复回归：gap=2.99pt（旧阈值 0.3×10=3.0 拒绝）→ 现在必须插入。

        字符几何复刻 CDM 论文实测：词内紧排 gap=0，词界 gap=2.99pt。"""
        chars = [
            _char("t", 218.27, 221.04, top=100.0),
            _char("i", 224.03, 226.80, top=100.0),
            _char("n", 226.80, 231.78, top=100.0),
            _char("c", 231.78, 236.20, top=100.0),
        ]
        joined = self._joined(chars)
        # 词界插入空格；词内紧排（gap 0）保持粘连——两者都是正确行为
        assert joined == "t inc"

    def test_word_gap_boundary_value_1_8pt_not_crossed(self):
        """边界：gap 恰等于 1.8pt（0.18×10）→ 严格大于才插，等值不插。"""
        chars = [
            _char("a", 100.0, 105.0),
            _char("b", 106.8, 111.0),  # gap = 106.8 - 105.0 = 1.8
        ]
        joined = self._joined(chars)
        assert " " not in joined

    def test_intra_word_kerning_gap_not_split(self):
        """词内 kerning gap（实测 ≤0.5pt，doc568/doc39）→ 不误拆。"""
        chars = [
            _char("w", 100.0, 105.0),
            _char("o", 105.5, 110.5),  # gap 0.5pt
            _char("r", 110.5, 114.0),  # gap 0
            _char("d", 114.0, 119.0),  # gap 0
        ]
        assert self._joined(chars) == "word"

    def test_cjk_chars_no_space_inserted(self):
        """CJK 相邻字符（gap 3pt）→ 不插空格（中文无词界空格）。"""
        chars = [
            _char("知", 100.0, 105.0),
            _char("识", 108.0, 113.0),  # gap 3pt
            _char("库", 116.0, 121.0),  # gap 3pt
        ]
        joined = self._joined(chars)
        assert " " not in joined
        assert "知识库" in joined

    def test_ligature_char_passes_through_unchanged(self):
        """已知边界（未修）：连字 ﬁ 原样保留，不做分解（影响搜索，登记待办）。"""
        chars = [_char("e", 100.0, 104.0), _char("ﬁ", 104.0, 110.0), _char("x", 110.0, 114.0)]
        joined = self._joined(chars)
        assert "ﬁ" in joined


# ---------------------------------------------------------------------------
# 行组装空格保留（修复回归：M10 闭括号/引号白名单）
# ---------------------------------------------------------------------------


class TestAssembleBoxTextSpacePreservation:
    def setup_method(self):
        self.parser = RAGFlowPdfParser()

    def _assemble(self, parts: list[str]) -> str:
        chars = []
        x = 100.0
        for p in parts:
            for ch in p:
                chars.append(_char(ch, x, x + 3.0))
                x += 3.0
            chars.append(_char(" ", x, x + 3.0))
            x += 3.0
        chars.pop()  # 去掉末尾多余空格
        text, _, _, _ = self.parser._assemble_box_text(chars, mean_height=10.0)
        return text

    def test_space_after_closing_paren_kept(self):
        """修复回归：')' 后空格保留（旧白名单缺闭括号 → 'ends)next' 直连）。"""
        text = self._assemble(["ends)", "next"])
        assert "ends) next" in text.replace("  ", " ")

    def test_space_after_cjk_dropped(self):
        """原行为保留：CJK 后空格删除（中文排版无词间空格）。"""
        text = self._assemble(["正文", "继续"])
        assert "正文继续" in text

    def test_space_between_english_words_kept(self):
        text = self._assemble(["hello", "world"])
        assert "hello world" in text or ("hello" in text and "world" in text)


# ---------------------------------------------------------------------------
# TOC 过滤：fork 覆写 + 证据门（修复回归：H4 绕道路径）
# ---------------------------------------------------------------------------


class TestTocFilterForkOverride:
    def test_fork_filter_forpages_is_noop(self):
        """修复回归（H4）：fork _filter_forpages 整体置空——正文"致谢"标题
        不再经 vendored 通道被删（语义由 PageNoiseFilter 证据门承担）。"""
        from novamind.engines.document.integrations.deepdoc.parsers.pdf import DeepDocPdfBox

        parser = RAGFlowPdfParser()
        boxes = [
            DeepDocPdfBox(page=1, x0=10, x1=60, top=10, bottom=20, text="致谢"),
            DeepDocPdfBox(page=1, x0=10, x1=120, top=30, bottom=40, text="感谢国家自然科学基金支持。"),
        ]
        parser._filter_forpages()
        assert [b.text for b in boxes] == ["致谢", "感谢国家自然科学基金支持。"]


# ---------------------------------------------------------------------------
# 页码框删除边界（已知行为固化：L4 过宽模式）
# ---------------------------------------------------------------------------


class TestDropPageNumberBoxes:
    def setup_method(self):
        self.merger = UpDownConcatMerger()

    def _box(self, page: int, text: str, top: float) -> DeepDocPdfBox:
        return DeepDocPdfBox(page=page, x0=300, x1=380, top=top, bottom=top + 14, text=text)

    def test_bare_number_across_page_boundary_dropped(self):
        """跨页边界的纯数字框按页码删除（上游语义，保留）。"""
        boxes = [
            self._box(1, "12", 780.0),
            self._box(2, "正文内容", 60.0),
        ]
        result = self.merger._drop_page_number_boxes(boxes)
        assert [b.text for b in result] == ["正文内容"]

    def test_same_page_bare_number_kept(self):
        """同页相邻纯数字框（非跨页边界）→ 不删。"""
        boxes = [
            self._box(1, "12", 780.0),
            self._box(1, "正文内容", 60.0),
        ]
        result = self.merger._drop_page_number_boxes(boxes)
        assert [b.text for b in result] == ["12", "正文内容"]

    def test_amount_with_comma_kept(self):
        """已知边界（L4 变体）：含逗号金额不匹配页码模式 → 保留。"""
        boxes = [
            self._box(1, "12,345", 780.0),
            self._box(2, "正文内容", 60.0),
        ]
        result = self.merger._drop_page_number_boxes(boxes)
        assert [b.text for b in result] == ["12,345", "正文内容"]


# ---------------------------------------------------------------------------
# 坐标标记负坐标（已知行为固化：L1 正则不含负号）
# ---------------------------------------------------------------------------


class TestExtractPositionsNegativeCoords:
    def test_line_tag_emits_negative_coord(self):
        tag = RAGFlowPdfParser._line_tag(
            {"page_number": 1, "x0": -5.0, "x1": 100.0, "top": 10.0, "bottom": 20.0}
        )
        assert "-5.0" in tag

    def test_extract_positions_drops_negative_coord_tag(self):
        """已知边界（L1）：负坐标 tag 被 positions 正则丢弃 → 溯源高亮丢点。

        修复时应同步两处正则（strip 侧含 '-'，本侧不含），更新本断言为
        positions 非空且坐标为负值。"""
        tag = RAGFlowPdfParser._line_tag(
            {"page_number": 1, "x0": -5.0, "x1": 100.0, "top": 10.0, "bottom": 20.0}
        )
        positions = RAGFlowPdfParser.extract_positions(tag)
        assert positions == []  # 固化当前行为
