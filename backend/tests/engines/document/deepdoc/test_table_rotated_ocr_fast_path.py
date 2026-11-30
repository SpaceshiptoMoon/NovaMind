"""正置表快路径回归：members（全页 OCR 行框）文本充足时跳过旋转 OCR。

三个不变量：
1. 文本充足 + TABLE_AUTO_ROTATE 默认开 → 旋转 OCR 零调用，表格照常产出；
2. 文本贫瘠（旋转表/稀疏表的信号）→ 回退旋转识别（fake OCR 被调用）；
3. TABLE_AUTO_ROTATE=false → 旋转识别整体关闭（原旋钮语义不变）。
"""
from __future__ import annotations

import pytest

from novamind.engines.document.integrations.deepdoc.parsers.pdf import DeepDocPdfBox
from novamind.engines.document.integrations.deepdoc.pdf_artifacts import PdfArtifactExtractor

pytestmark = pytest.mark.unit


class _FakeOCR:
    """记录调用次数的假 OCR：返回单框高置信度结果（含方向评估所需字段）。"""

    def __init__(self):
        self.calls = 0

    def __call__(self, img, device_id=0, cls=True):
        self.calls += 1
        h, w = img.shape[:2]
        quad = [[0, 0], [w, 0], [w, h], [0, h]]
        return [(quad, ("cell", 0.9))]


def _patch_settings(monkeypatch, *, auto_rotate: bool) -> None:
    """get_settings 为 env 现读（不缓存），直接设环境变量即可生效。"""
    monkeypatch.setenv("TABLE_AUTO_ROTATE", "true" if auto_rotate else "false")


def _table_boxes(*, text_len_each: int = 15) -> list[DeepDocPdfBox]:
    """两行正置表成员框（每框 text_len_each 个字符，合计远超阈值）。"""
    return [
        DeepDocPdfBox(page=1, x0=20, x1=100, top=40, bottom=55, text="M" * text_len_each, layout_type="table", layoutno="table-0"),
        DeepDocPdfBox(page=1, x0=20, x1=100, top=58, bottom=72, text="R" * text_len_each, layout_type="table", layoutno="table-0"),
    ]


def test_text_rich_members_skip_rotated_ocr(monkeypatch):
    """members 文本充足（正置表信号）→ 旋转 OCR 零调用，表格照常产出。"""
    _patch_settings(monkeypatch, auto_rotate=True)
    fake_ocr = _FakeOCR()
    extractor = PdfArtifactExtractor(ocr=fake_ocr)
    from PIL import Image

    page_image = Image.new("RGB", (400, 200), color=(255, 255, 255))
    boxes = _table_boxes(text_len_each=15)  # 合计 30 字符 > 20 阈值

    artifacts = extractor.extract(boxes, page_images={1: page_image}, zoom=1.0)

    assert fake_ocr.calls == 0, "文本充足的 members 不应触发旋转 OCR"
    assert len(artifacts["tables"]) == 1
    table = artifacts["tables"][0]
    # members 文本原样进入表格内容（未被 crop 重 OCR 的占位文本覆盖）
    assert "MMMM" in (table["text"] or "")
    assert table["html"]


def test_text_poor_members_fall_back_to_rotated_ocr(monkeypatch):
    """members 文本贫瘠（旋转表信号）→ 回退旋转识别（fake OCR 被调用）。"""
    _patch_settings(monkeypatch, auto_rotate=True)
    fake_ocr = _FakeOCR()
    extractor = PdfArtifactExtractor(ocr=fake_ocr)
    from PIL import Image

    page_image = Image.new("RGB", (400, 200), color=(255, 255, 255))
    boxes = _table_boxes(text_len_each=3)  # 合计 6 字符 < 20 阈值

    artifacts = extractor.extract(boxes, page_images={1: page_image}, zoom=1.0)

    assert fake_ocr.calls > 0, "文本贫瘠的 members 应触发旋转识别回退"
    # 方向评估对正置 crop 判 0° → 不重 OCR 内容，members 文本保留
    assert artifacts["tables"][0]["pages"] == [1]


def test_auto_rotate_disabled_keeps_original_behavior(monkeypatch):
    """TABLE_AUTO_ROTATE=false → 旋转识别整体关闭（原旋钮语义不变）。"""
    _patch_settings(monkeypatch, auto_rotate=False)
    fake_ocr = _FakeOCR()
    extractor = PdfArtifactExtractor(ocr=fake_ocr)
    from PIL import Image

    page_image = Image.new("RGB", (400, 200), color=(255, 255, 255))
    boxes = _table_boxes(text_len_each=3)  # 即使文本贫瘠也不触发

    artifacts = extractor.extract(boxes, page_images={1: page_image}, zoom=1.0)

    assert fake_ocr.calls == 0, "auto_rotate=false 时旋转 OCR 不应被调用"
    assert len(artifacts["tables"]) == 1
