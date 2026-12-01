"""解析质量修复回归：TOC 证据门 / 分栏中心校正 / 参考文献条目头边界。

三个修复各对应一组用例，全部离线构造（不依赖模型文件；条目头守卫的 xgb
模型用桩替换，脚本化打分以复现实测的越头吞行决策序列）。
"""
from __future__ import annotations

import numpy as np
import pytest
from novamind.engines.document.integrations.deepdoc.page_filter import PageNoiseFilter
from novamind.engines.document.integrations.deepdoc.parsers.pdf import DeepDocPdfBox
from novamind.engines.document.integrations.deepdoc.pdf_layout import PdfLayoutExtractor
from novamind.engines.document.integrations.deepdoc.updown_concat import UpDownConcatMerger

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# #5 TOC 过滤器：目录形态证据门
# ---------------------------------------------------------------------------


def _box(page: int, text: str, top: float) -> DeepDocPdfBox:
    return DeepDocPdfBox(page=page, x0=48, x1=500, top=top, bottom=top + 14, text=text)


def test_toc_heading_with_entry_evidence_is_removed():
    """Contents 标题 + 下一框带点线引导（真目录页）→ 目录区删除（原行为保留）。"""
    boxes = [
        _box(1, "Contents", 40),
        _box(1, "1 Introduction ·········· 1", 60),
        _box(1, "2 Related Work ·········· 3", 74),
        _box(2, "Actual body text", 100),
    ]
    filtered, meta = PageNoiseFilter().filter_boxes(boxes, total_pages=2)
    assert meta["toc_detected"] is True
    assert all("Contents" not in b.text for b in filtered)
    assert all("Introduction" not in b.text for b in filtered)


def test_body_acknowledgement_heading_not_removed():
    """正文致谢章节标题 + 下一框是段落文字（无点线/页码）→ 不删（修复对象）。

    实测 MORAN 论文：Acknowledgement 标题命中致谢模式，标题框与其后的
    致谢内容框被当目录条目整段误删（真内容丢失）。"""
    boxes = [
        _box(1, "body paragraph one", 20),
        _box(1, "Acknowledgement", 40),
        _box(1, "This research was supported by the National KeyR&D Program of China (2016YFB1001405).", 60),
        _box(1, "body paragraph two", 100),
    ]
    filtered, meta = PageNoiseFilter().filter_boxes(boxes, total_pages=1)
    assert meta["toc_detected"] is False
    assert len(filtered) == len(boxes)
    assert any("Acknowledgement" in b.text for b in filtered)
    assert any("This research was supported" in b.text for b in filtered)


def test_toc_heading_with_trailing_page_number_evidence_is_removed():
    """无点线但下一框以独立页码结尾（OCR 目录行变体）→ 仍判目录区。"""
    boxes = [
        _box(1, "目录", 40),
        _box(1, "第一章 公司概况 2", 60),
        _box(1, "第二章 财务摘要 5", 74),
        _box(2, "正文内容", 100),
    ]
    filtered, meta = PageNoiseFilter().filter_boxes(boxes, total_pages=2)
    assert meta["toc_detected"] is True
    assert all("目录" not in b.text for b in filtered)


# ---------------------------------------------------------------------------
# #3 分栏中心校正：跨中缝/居中短行不再误入右栏
# ---------------------------------------------------------------------------


def _two_column_page_boxes() -> list[dict]:
    """双栏页 + 两个跨中缝行（MORAN 页 12/13 实测形态的离线复刻）。"""
    boxes: list[dict] = []
    # 左栏正文（x0≈48-72, x1≈285-288）
    for i, x0 in enumerate((48, 49, 50, 54, 60, 70, 72, 49)):
        boxes.append(
            {
                "page_number": 1,
                "text": f"left col line {i}",
                "x0": float(x0),
                "x1": 285.0 + i,
                "top": 75.0 + i * 14,
                "bottom": 87.0 + i * 14,
            }
        )
    # 跨中缝行（x0≈210/218，物理在左栏范围 47-288 内）
    boxes.append({"page_number": 1, "text": "Our method was", "x0": 210.0, "x1": 286.0, "top": 703.0, "bottom": 715.0})
    boxes.append({"page_number": 1, "text": "(GrantNo.:", "x0": 218.0, "x1": 240.0, "top": 707.0, "bottom": 719.0})
    # 右栏（x0≈306-331, x1≈548）
    for i, x0 in enumerate((306, 307, 313.5, 329.5, 330, 331, 535.5, 308)):
        boxes.append(
            {
                "page_number": 1,
                "text": f"right col line {i}",
                "x0": float(x0),
                "x1": 548.0,
                "top": 75.0 + i * 14,
                "bottom": 87.0 + i * 14,
            }
        )
    return boxes


def test_assign_columns_center_correction_moves_cross_gutter_lines():
    """跨中缝行框中心落在左栏 x 范围内 → 校正为 col0（修复 x0 聚类盲区误判）。"""
    extractor = PdfLayoutExtractor()
    corrected = extractor.assign_columns(_two_column_page_boxes(), force=True)
    by_text = {b["text"]: b for b in corrected}
    assert by_text["Our method was"]["col_id"] == 0
    assert by_text["(GrantNo.:"]["col_id"] == 0
    # 正常框归属不受影响
    assert by_text["left col line 0"]["col_id"] == 0
    assert by_text["right col line 0"]["col_id"] == 1
    assert by_text["right col line 6"]["col_id"] == 1  # 右缘 "In" 框（x0=535.5）仍归右栏


# ---------------------------------------------------------------------------
# #2 参考文献条目头边界：dfs 不得越过 [n] 条目头吞并续行
# ---------------------------------------------------------------------------


class _StubModel:
    """恒 0.9 打分桩：复现实测决策序列（除条目头边界外全部接受合并）。"""

    def predict(self, _dmatrix):
        return np.array([0.9])


def test_reference_entry_head_breaks_chunk(monkeypatch):
    """[7]尾 拒并 [8]头 后不得越过 [8]头 吞并 danau 续行——chunk 在条目头处断开。

    复刻 MORAN 页 13 merge_in 实测序列：[7]尾 → [8]头 → danau 续行 → Learning
    续行 → decoder 续行。打分桩恒接受合并，旧实现会把五框全串成一段
    （[8]头 与 danau 之间的条目边界丢失）；守卫生效后应在 [8]头 处断开。"""
    merger = UpDownConcatMerger()
    monkeypatch.setattr(merger, "load_model", lambda: _StubModel())
    # 气密化：合并策略门控查的是模型文件存在性（model_available），不桩会在
    # 无模型环境（CI/新机）回落 heuristic 使断言失效——本测试只需桩模型走
    # 同一 xgb 代码路径，与真实权重无关
    monkeypatch.setattr(merger, "model_available", lambda: True)

    boxes = [
        DeepDocPdfBox(page=1, x0=330, x1=548, top=185, bottom=199, text="pages 935–942,2017.", layout_type="text", layoutno="5"),
        DeepDocPdfBox(page=1, x0=313.5, x1=548, top=198, bottom=212, text="[8]K. Cho, B. van Merrienboer, Ç. Gülçehre, D. Bah-", layout_type="text", layoutno="5"),
        DeepDocPdfBox(page=1, x0=329.5, x1=548, top=208.5, bottom=222.5, text="danau, F. Bougares, H. Schwenk, and Y. Bengio.", layout_type="text", layoutno="5"),
        DeepDocPdfBox(page=1, x0=330, x1=548, top=222, bottom=236, text="Learning phrase representations using RNN encoder-", layout_type="text", layoutno="5"),
        DeepDocPdfBox(page=1, x0=330, x1=548, top=233.5, bottom=247.5, text="decoder for statistical machine translation.", layout_type="text", layoutno="5"),
    ]
    merged, strategy = merger.merge(boxes)

    assert strategy == "xgboost"
    assert len(merged) == 2, f"条目头处应断开成 2 块，实际 {len(merged)} 块：{[b.text[:30] for b in merged]}"
    assert merged[0].text == "pages 935–942,2017."
    assert merged[1].text.startswith("[8]K. Cho")
    assert "danau" in merged[1].text and "Bougares" in merged[1].text


def test_heuristic_path_never_merges_into_entry_head():
    """启发式回退路径同语义：下框是 [n] 条目头 → 不并。"""
    merger = UpDownConcatMerger()
    upper = _box(1, "pages 935–942,2017.", 185)
    lower = _box(1, "[8]K. Cho, B. van Merrienboer, D. Bah-", 198)
    assert merger._should_merge_heuristic(upper, lower, mean_height=14.0) is False
