"""目录条目守卫回归测试（2026-12-04 端到端实测归因）。

目录页条目（点线引导符 + 行尾页码，如 "第一章 绪论 .......... 1"）之间的
行距与正文段落同量级、行尾无句末标点，会一路命中近邻直连捷径（updown_concat
dfs 的 layoutno 捷径绕过合并模型）/竖向串接（vendor _naive_vertical_merge），
把整页目录链成一行——端到端实测 15 行目录并成 304 字符单行，且合并模型恒
拒绝时仍并（捷径绕过模型）。决定性实验：强制启发式路径（带 _match_proj 守卫）
则 12 行完好。

修复：_TOC_ENTRY_PATTERN（点线×2+ 行尾 1-4 位页码）任一端命中即禁止合并，
三处同款守卫（xgb dfs / 启发式 / fork _naive_vertical_merge）。
正反用例见 TestTocEntryGuard。
"""
import pytest
from novamind.engines.document.integrations.deepdoc.parsers.pdf import (
    DeepDocPdfBox,
    RAGFlowPdfParser,
)
from novamind.engines.document.integrations.deepdoc.updown_concat import (
    UpDownConcatMerger,
)

pytestmark = pytest.mark.unit

TOC_TEXTS = [
    "第一章 绪论 .................. 1",
    "§1.1 研究背景与发展现状.......... 1",
    "§1.2 问题转换.................. 2",
    "第二章 乘积流形几何性质.......... 3",
    "参考文献................................ 40",
]


class TestTocEntryPattern:
    def test_toc_forms_match(self):
        for text in TOC_TEXTS:
            assert UpDownConcatMerger._is_toc_entry(text), text
        # 中点/省略号引导同样命中
        assert UpDownConcatMerger._is_toc_entry("附录 A ······ 55")
        assert UpDownConcatMerger._is_toc_entry("索引 ……… 60")

    def test_normal_text_never_matches(self):
        for text in (
            "本文提出了一种加速共轭梯度方法。",
            "结果如表 3 所示，收敛速度提升明显",
            "3.5.2 收敛速度估计的证明细节",
            "参数设置见式 (2-1) 与 (2-2)。",
        ):
            assert not UpDownConcatMerger._is_toc_entry(text), text


def _toc_boxes():
    """12 条目录行（复现归因实验版式：12pt 字、18pt 行距、点线+页码）。"""
    boxes = []
    for i, text in enumerate(
        [t for t in TOC_TEXTS for _ in range(2)]
        + ["第七章 总结与展望 ............... 42", "致谢 ............................. 45"]
    ):
        boxes.append(
            DeepDocPdfBox(
                page=1, x0=70, x1=520, top=100 + i * 18, bottom=112 + i * 18,
                text=text, col_id=0, layout_type="text", layoutno="text-0",
            )
        )
    return boxes


def _body_boxes():
    """普通正文段落行（无点线页码形态）——守卫不得影响正常合并。"""
    return [
        DeepDocPdfBox(
            page=1, x0=70, x1=520, top=100 + i * 14, bottom=112 + i * 14,
            text=f"第{i + 1}行正文内容，陈述一个完整的论断",
            col_id=0, layout_type="text", layoutno="text-0",
        )
        for i in range(5)
    ]


class TestXgbPathGuard:
    def test_toc_rows_stay_unmerged_with_stub_model(self, monkeypatch):
        """正例：目录行在 xgb 路径（stub 模型恒判可并）下也必须各自成块——
        守卫必须压过模型与近邻直连捷径。"""
        merger = UpDownConcatMerger()
        monkeypatch.setattr(merger, "model_available", lambda: True)
        monkeypatch.setattr(merger, "load_model", lambda: _AlwaysMergeStub())
        merged, strategy = merger.merge(_toc_boxes())
        assert strategy == "xgboost"
        assert len(merged) == len(_toc_boxes()), "目录条目不得被合并"

    def test_body_rows_still_merge(self, monkeypatch):
        """反例对照：普通正文行（无目录形态）在同 stub 下正常合并。"""
        merger = UpDownConcatMerger()
        monkeypatch.setattr(merger, "model_available", lambda: True)
        monkeypatch.setattr(merger, "load_model", lambda: _AlwaysMergeStub())
        merged, strategy = merger.merge(_body_boxes())
        assert strategy == "xgboost"
        assert len(merged) < len(_body_boxes()), "正文行应按模型判定正常合并"


class _AlwaysMergeStub:
    def predict(self, _dm):
        return [0.9]


class TestHeuristicPathGuard:
    def test_toc_rows_stay_unmerged_in_heuristic(self, monkeypatch):
        """强制模型不可用（回退启发式）：目录行同样不得合并。"""
        merger = UpDownConcatMerger()
        monkeypatch.setattr(merger, "model_available", lambda: False)
        merged, strategy = merger.merge(_toc_boxes())
        assert strategy == "heuristic"
        assert len(merged) == len(_toc_boxes()), "启发式路径目录条目同样不得合并"

    def test_body_rows_still_merge_in_heuristic(self, monkeypatch):
        merger = UpDownConcatMerger()
        monkeypatch.setattr(merger, "model_available", lambda: False)
        merged, _ = merger.merge(_body_boxes())
        assert len(merged) < len(_body_boxes())


class TestNaiveVerticalMergeGuard:
    def test_fork_overwrite_keeps_toc_rows_separate(self):
        """fork 覆写 _naive_vertical_merge：目录行（一行一整框形态）不串接。"""
        parser = RAGFlowPdfParser()
        parser.is_english = False
        parser.mean_height = [18.0]
        parser.mean_width = [10.0]
        parser.boxes = [
            {
                "page_number": 1, "x0": 70, "x1": 520,
                "top": 100 + i * 18, "bottom": 112 + i * 18,
                "text": text, "layout_type": "text", "layoutno": "text-0",
            }
            for i, text in enumerate(TOC_TEXTS)
        ]
        parser._naive_vertical_merge()
        assert len(parser.boxes) == len(TOC_TEXTS), "目录行在 vendor 路径同样不得合并"
