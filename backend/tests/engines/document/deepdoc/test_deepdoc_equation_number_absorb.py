"""公式编号伪栏吸附回归测试（2026-12-04 端到端实测归因）。

单栏学术论文的公式编号（如 "(1-2)"，居中公式同行右端）x0 高度一致，
assign_columns 按 x0 做 KMeans 聚类时把整组编号聚成独立伪栏；阅读序键
col_id 优先于 top，编号被抽离公式行、沉到每页末尾堆叠（用户实测
"(1-2)"~"(1-5)" 挤在正文后）。

修复：_absorb_equation_number_pseudo_columns 在 reading_order 排序前吸附——
某栏成员全部为编号模式窄框即判伪栏，成员吸附到右侧纵向邻近的非编号行。
正反用例见 TestAbsorbPseudoColumn。
"""
import pytest
from novamind.engines.document.integrations.deepdoc.parsers.pdf import (
    DeepDocPdfBox,
    RAGFlowPdfParser,
)

pytestmark = pytest.mark.unit


def _box(page=1, top=0.0, bottom=12.0, text="", x0=0.0, x1=100.0, col_id=0, layout_type="text"):
    return DeepDocPdfBox(
        page=page, x0=x0, x1=x1, top=top, bottom=bottom, text=text,
        col_id=col_id, layout_type=layout_type,
    )


class TestAbsorbPseudoColumn:
    """_absorb_equation_number_pseudo_columns 的正反用例。"""

    def _single_column_page(self):
        """归因复现版式：单栏页，正文 4 行（col=0）、公式 2 行（col=1）、
        编号 2 个（col=2 伪栏），坐标对齐构造 PDF 实测。"""
        boxes = [
            _box(top=90, bottom=102, text="引言部分介绍研究背景与主要贡献。", x0=70, x1=470, col_id=0),
            _box(top=102, bottom=114, text="第二节给出问题转换的形式化定义。", x0=70, x1=470, col_id=0),
            _box(top=114, bottom=126, text="第三节给出算法的全局收敛性分析。", x0=70, x1=470, col_id=0),
            _box(top=126, bottom=138, text="第四节给出算法的收敛速度估计。", x0=70, x1=470, col_id=0),
            _box(top=138, bottom=150, text=r"$\mathbf{a}+\mathbf{b}=\mathbf{c}$", x0=250, x1=320, col_id=1),
            _box(top=186, bottom=198, text=r"$\mathbf{E}=\mathbf{m}\;\mathbf{x}+1$", x0=250, x1=320, col_id=1),
            _box(top=138.5, bottom=150.5, text="(1-2)", x0=518, x1=540, col_id=2),
            _box(top=186.5, bottom=198.5, text="(1-3)", x0=518, x1=540, col_id=2),
        ]
        return boxes

    def test_pseudo_column_numbers_absorb_to_equation_rows(self):
        boxes = RAGFlowPdfParser._absorb_equation_number_pseudo_columns(self._single_column_page())
        by_text = {b.text: b for b in boxes}
        assert by_text["(1-2)"].col_id == 1, "编号应吸附到同行公式行（col=1）"
        assert by_text["(1-3)"].col_id == 1
        # 公式行与正文行的 col 不受影响
        assert by_text[r"$\mathbf{a}+\mathbf{b}=\mathbf{c}$"].col_id == 1
        assert by_text["引言部分介绍研究背景与主要贡献。"].col_id == 0

    def test_fullwidth_parentheses_also_absorb(self):
        boxes = self._single_column_page()
        boxes[-2].text = "（1-2）"
        boxes[-1].text = "（1-3）"
        boxes = RAGFlowPdfParser._absorb_equation_number_pseudo_columns(boxes)
        by_text = {b.text: b for b in boxes}
        assert by_text["（1-2）"].col_id == 1
        assert by_text["（1-3）"].col_id == 1

    def test_mixed_column_never_triggers(self):
        """反例：伪栏混入非编号成员（col=2 里既有编号又有普通文本行）→
        判伪栏条件不成立，整栏不吸附（失败方向安全）。"""
        boxes = self._single_column_page()
        boxes.append(_box(top=210, bottom=222, text="普通文字行混在同栏。", x0=518, x1=640, col_id=2))
        before = {b.text: b.col_id for b in boxes}
        boxes = RAGFlowPdfParser._absorb_equation_number_pseudo_columns(boxes)
        after = {b.text: b.col_id for b in boxes}
        assert before == after

    def test_far_from_any_row_keeps_column(self):
        """反例：编号右侧无纵向邻近行（与全部候选中心距超容忍）→ 保持原栏。"""
        boxes = self._single_column_page()
        lonely = _box(top=600, bottom=612, text="(9-9)", x0=518, x1=540, col_id=2)
        boxes.append(lonely)
        boxes = RAGFlowPdfParser._absorb_equation_number_pseudo_columns(boxes)
        by_text = {b.text: b for b in boxes}
        assert by_text["(9-9)"].col_id == 2

    def test_two_column_layout_unaffected(self):
        """反例：真双栏文档——编号与正文同栏（左栏成员不全为编号）→
        伪栏条件不触发，col 原样（保护既有双栏阅读序修复）。"""
        boxes = [
            _box(top=90, bottom=102, text="左栏正文第一行。", x0=70, x1=280, col_id=0),
            _box(top=102, bottom=114, text="左栏正文第二行。", x0=70, x1=280, col_id=0),
            _box(top=138, bottom=150, text="(1-2)", x0=250, x1=278, col_id=0),  # 编号混在左栏
            _box(top=90, bottom=102, text="右栏正文第一行。", x0=310, x1=520, col_id=1),
            _box(top=102, bottom=114, text="右栏正文第二行。", x0=310, x1=520, col_id=1),
        ]
        before = {b.text: b.col_id for b in boxes}
        boxes = RAGFlowPdfParser._absorb_equation_number_pseudo_columns(boxes)
        after = {b.text: b.col_id for b in boxes}
        assert before == after
