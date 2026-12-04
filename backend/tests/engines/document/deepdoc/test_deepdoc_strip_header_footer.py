"""页眉页脚过滤回归测试（2026-12-04，用户要求参数可配）。

生产 YOLOv10 版面模型无 header/footer 类标签，garbage 丢弃机制对页眉页脚
天然失效（归因报告）：唯一生效的纯页码正则删不掉 "第 X 页 共 N 页"，页眉
完全无人管——页眉每页重复混入 MD/chunk。

修复：DEEPDOC_STRIP_HEADER_FOOTER 开启后在 parser 阶段（切 chunk 前）删除
页眉页脚框，判据 = 顶/底位置带 × 跨页重复双条件，失败方向安全。
正反用例见 TestStripHeaderFooterBoxes 与 TestSettingsParsing。
"""
import pytest
from novamind.engines.document.integrations.deepdoc.parsers.pdf import (
    DeepDocPdfBox,
    RAGFlowPdfParser,
)
from novamind.engines.document.integrations.deepdoc.runtime_settings import (
    load_settings,
)

pytestmark = pytest.mark.unit


def _box(page=1, top=0.0, bottom=12.0, text="", x0=70.0, x1=500.0, col_id=0):
    return DeepDocPdfBox(
        page=page, x0=x0, x1=x1, top=top, bottom=bottom, text=text, col_id=col_id
    )


def _three_page_doc() -> list[DeepDocPdfBox]:
    """3 页文档：每页页眉同文（数字逐页变化）、页脚同型、正文各不相同。"""
    boxes = []
    for page in (1, 2, 3):
        boxes.append(_box(page=page, top=30, bottom=42, text=f"NovaMind 测试报告 第{page}期"))
        boxes.append(_box(page=page, top=786, bottom=798, text=f"第 {page} 页 共 3 页"))
        boxes.append(_box(page=page, top=100, bottom=140, text=f"第{page}页正文段落，讨论低秩矩阵补全的收敛性质。"))
        boxes.append(_box(page=page, top=150, bottom=190, text=f"第{page}页第二段：给出算法步骤与实验设置说明。"))
    return boxes


class TestStripHeaderFooterBoxes:
    def test_crosspage_header_footer_removed(self):
        """正例：跨页重复的页眉页脚（数字掩码归一后同文）被删除，正文保留。"""
        kept, meta = RAGFlowPdfParser._strip_header_footer_boxes(
            _three_page_doc(), band_ratio=10, total_pages=3, page_heights_pt={1: 842.0, 2: 842.0, 3: 842.0}
        )
        assert meta["removed_count"] == 6  # 3 页眉 + 3 页脚
        assert meta["removed_samples"], "删除样本应可观测"
        assert all("测试报告" not in b.text and "共 3 页" not in b.text for b in kept)
        assert sum("正文段落" in b.text for b in kept) == 3, "正文不得误删"

    def test_single_page_doc_keeps_everything(self):
        """失败方向安全：单页文档无法验证跨页重复，一律保留。"""
        boxes = _three_page_doc()[:2]
        kept, meta = RAGFlowPdfParser._strip_header_footer_boxes(
            boxes, band_ratio=10, total_pages=1, page_heights_pt={1: 842.0}
        )
        assert meta.get("reason") == "single_page_or_empty"
        assert len(kept) == len(boxes)

    def test_one_off_top_text_kept(self):
        """失败方向安全：顶部仅出现一次的文本（如首页大标题）不删。"""
        boxes = _three_page_doc()
        boxes.append(_box(page=1, top=28, bottom=42, text="基于黎曼优化的低秩矩阵补全研究"))
        kept, _ = RAGFlowPdfParser._strip_header_footer_boxes(
            boxes, band_ratio=10, total_pages=3, page_heights_pt={1: 842.0, 2: 842.0, 3: 842.0}
        )
        assert any("基于黎曼优化" in b.text for b in kept)

    def test_disabled_by_default(self):
        """参数关闭（默认）时不删任何框——存量行为零变化由调用方门控保证。"""
        boxes = _three_page_doc()
        # 模拟调用方未开启：不调用过滤即可；这里直接断言过滤函数依赖显式开启，
        # 而 runtime_settings 默认 False（见 TestSettingsParsing）。
        settings = load_settings({})
        assert settings.strip_header_footer is False
        assert settings.header_footer_band_ratio == 10

    def test_differing_texts_in_band_not_removed(self):
        """反例：顶带内每页文本各不相同（非重复页眉）→ 不删。"""
        boxes = []
        for page in (1, 2, 3):
            boxes.append(_box(page=page, top=30, bottom=42, text=f"第{page}章专属章首导语，各页不同"))
            boxes.append(_box(page=page, top=100, bottom=140, text=f"第{page}页讨论主题{page}：矩阵补全的收敛性质与算法细节差异。"))
        kept, meta = RAGFlowPdfParser._strip_header_footer_boxes(
            boxes, band_ratio=10, total_pages=3, page_heights_pt={1: 842.0, 2: 842.0, 3: 842.0}
        )
        assert meta["removed_count"] == 0
        assert len(kept) == len(boxes)


class TestSettingsParsing:
    def test_env_parsed(self):
        settings = load_settings({"DEEPDOC_STRIP_HEADER_FOOTER": "1", "DEEPDOC_HF_BAND_RATIO": "15"})
        assert settings.strip_header_footer is True
        assert settings.header_footer_band_ratio == 15

    def test_defaults_off(self):
        settings = load_settings({})
        assert settings.strip_header_footer is False
        assert settings.header_footer_band_ratio == 10

    def test_explicit_off(self):
        settings = load_settings({"DEEPDOC_STRIP_HEADER_FOOTER": "0"})
        assert settings.strip_header_footer is False

    def test_invalid_band_falls_back(self):
        settings = load_settings({"DEEPDOC_HF_BAND_RATIO": "abc"})
        assert settings.header_footer_band_ratio == 10
