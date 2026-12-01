"""Excel 表头探测回归：文本型数据行不吞、全文本表不整表吞、量纲判据正反例。

针对 2026-11 Excel 测试批次暴露的表头过度判定：
- `_detect_header_rows` 曾把开头连续的低数值行（文本+量纲数据）断言成
  多级表头，最多静默吞掉 3 行数据；全文本 sheet 被整表吞成表头（内容
  清零）。修法：数据形态判据（符号/千分位/量纲后缀/日期）+ 组头证据门
  （块内重复值）+ 整表安全阀（至少留 1 行数据）。
- `excel_layout._NUMERIC_LIKE_RE` 曾不认「+64%」「5,000万元」「45万」
  「(1,200)」等常规商务数值，两出口（`__call__` / `parse_blocks`）共享
  同一套判据。
"""
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from novamind.engines.document.integrations.deepdoc.parsers import (  # noqa: E402
    excel_layout as layout,
)
from novamind.engines.document.integrations.deepdoc.parsers.excel import (  # noqa: E402
    RAGFlowExcelParser,
)

pytestmark = pytest.mark.unit


def _make_xlsx(path: Path, rows_by_sheet: dict) -> str:
    """多 sheet 工作簿夹具：{sheet 名: 行列表}，首行为表头候选。"""
    wb = Workbook()
    wb.remove(wb.active)
    for sheet_name, rows in rows_by_sheet.items():
        ws = wb.create_sheet(title=sheet_name)
        for row in rows:
            ws.append(list(row))
    wb.save(path)
    return str(path)


# ---------- 数值/日期判据（两出口共享） ----------

def test_data_like_tokens_positive_and_negative():
    """正反两用例：商务数值形态识别 vs 日历标签/型号不误判。"""
    positives = (
        "120", "8,200", "1,020.55", "+64%", "-12.5", "45%", "50％",
        "5,000万元", "45万", "2亿元", "0.8亿元", "350人", "12件",
        "$1,200", "￥8500", "(1,200)", "(3.2亿元)", "+5.5个百分点",
        "2024-01-15", "2024/1/15", "2024.1.5",
    )
    for text in positives:
        assert layout._is_data_like(text), f"{text!r} 应判为数据形态"
    negatives = (
        "2023年度", "2024年", "12月", "NX-500", "P6", "Q1",
        "主营业务增长", "ORD-2024-001", "GPU卡 A100", "季度", "",
    )
    for text in negatives:
        assert not layout._is_data_like(text), f"{text!r} 不应判为数据形态"


# ---------- __call__ 出口：表头不过度扩展 ----------

def test_text_finance_rows_not_swallowed_as_headers(tmp_path):
    """财务摘要形态：表头下的文本+量纲数据行保持为数据行（此前吞 2 行）。"""
    path = _make_xlsx(tmp_path /"t.xlsx", {"财务摘要": [
        ["项目", "2023年度", "2024年度", "同比增减", "备注"],
        ["营业收入", "5,000万元", "8,200万元", "+64%", "主营业务增长"],
        ["营业成本", "3,200万元", "4,800万元", "+50%", "随收入同步增长"],
        ["毛利率", "36.0%", "41.5%", "+5.5个百分点", "产品结构优化"],
        ["净利润", "800万元", "1,500万元", "+87.5%", "AI业务放量"],
    ]})
    lines = RAGFlowExcelParser()(path)
    assert len(lines) == 4, "4 数据行全保留（此前营业收入/营业成本被吞成表头）"
    assert lines[0].startswith("项目：营业收入")
    assert "2023年度：5,000万元" in lines[0]


def test_all_text_sheet_keeps_data_rows(tmp_path):
    """系统配置形态：全文本 sheet 不允许整表吞成表头（此前 3 行全没）。"""
    path = _make_xlsx(tmp_path /"t.xlsx", {"系统配置": [
        ["参数名", "值", "说明"],
        ["model_name", "NX-500", "默认产品型号"],
        ["currency", "CNY", "结算货币"],
    ]})
    lines = RAGFlowExcelParser()(path)
    assert len(lines) == 2, "sheet 至少留数据行，整表吞掉是内容清零级灾难"
    assert "参数名：model_name" in lines[0]
    assert "参数名：currency" in lines[1]


def test_merged_group_header_two_rows_composite(tmp_path):
    """人力统计形态：合并组头+子表头 → 两行复合表头，数据行不吞。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "人力统计"
    ws.merge_cells("A1:B1")
    ws["A1"] = "研发部门"
    ws.merge_cells("C1:D1")
    ws["C1"] = "2024年"
    ws.append(["团队", "职级", "人数", "平均薪资"])
    ws.append(["AI算法组", "P6", 12, "45万"])
    ws.append(["后端开发组", "P7", 8, "60万"])
    path = tmp_path / "hr.xlsx"
    wb.save(path)
    lines = RAGFlowExcelParser()(str(path))
    assert len(lines) == 2, "2 数据行全保留"
    assert "研发部门 > 团队：AI算法组" in lines[0]
    assert "2024年 > 平均薪资：60万" in lines[1]


def test_plain_two_text_rows_without_evidence_single_header(tmp_path):
    """反向：连续文本行无重复值证据 → 只认 1 行表头，第 2 行保持数据。"""
    path = _make_xlsx(tmp_path /"t.xlsx", {"花名册": [
        ["姓名", "部门", "职级"],
        ["张三", "算法组", "P6"],
        ["李四", "后端组", "P7"],
    ]})
    lines = RAGFlowExcelParser()(path)
    assert len(lines) == 2
    assert lines[0].startswith("姓名：张三"), "无组头证据时不扩展表头"


def test_numeric_first_row_means_no_header(tmp_path):
    """无表头表：首行数值主导 → header_rows=0，首行按数据行输出。"""
    path = _make_xlsx(tmp_path /"t.xlsx", {"裸数据": [
        [100, 200, 300],
        [400, 500, 600],
    ]})
    lines = RAGFlowExcelParser()(path)
    assert len(lines) == 2, "首行是数据不是表头"
    assert lines[0].startswith("A：100"), "列字母占位"


def test_single_row_sheet_not_lost(tmp_path):
    """单行 sheet：安全阀不吞唯一行（列字母前缀按数据输出）。"""
    path = _make_xlsx(tmp_path /"t.xlsx", {"单行": [["总收入", "5亿"]]})
    lines = RAGFlowExcelParser()(path)
    assert len(lines) == 1, "唯一行不得被表头吞掉"
    assert "A：总收入" in lines[0]


# ---------- parse_blocks 出口：同一判据源 ----------

def test_html_path_text_finance_rows_preserved(tmp_path):
    """html 出口同源判据：文本+量纲数据行不被折进复合表头（此前折进 th）。"""
    path = _make_xlsx(tmp_path /"t.xlsx", {"财务摘要": [
        ["项目", "2023年度", "2024年度", "同比增减", "备注"],
        ["营业收入", "5,000万元", "8,200万元", "+64%", "主营业务增长"],
        ["毛利率", "36.0%", "41.5%", "+5.5个百分点", "产品结构优化"],
    ]})
    blocks, _images = RAGFlowExcelParser().parse_blocks(path)
    joined = "\n".join(blocks)
    header_row = joined.split("</tr>")[0]
    assert "<th>项目</th>" in header_row
    assert "营业收入" not in header_row, "数据行不得进表头"
    assert "<td>营业收入</td>" in joined
    assert "<td>5,000万元</td>" in joined


def test_html_path_percent_date_rows_preserved(tmp_path):
    """html 出口：百分比+日期数据行识别为数据（此前 band 顶格回退打乱表头）。"""
    path = _make_xlsx(tmp_path /"t.xlsx", {"项目进度": [
        ["项目名称", "完成进度", "状态", "截止日期"],
        ["知识库V2", "100%", "已完成", "2024-11-15"],
        ["搜索引擎优化", "80%", "进行中", "2024-12-20"],
        ["AI插件开发", "45%", "进行中", "2025-01-30"],
    ]})
    blocks, _images = RAGFlowExcelParser().parse_blocks(path)
    joined = "\n".join(blocks)
    header_row = joined.split("</tr>")[0]
    assert "<th>项目名称</th>" in header_row
    assert "<td>知识库V2</td>" in joined, "首数据行保留（此前被 band 回退卷入）"
    assert "<td>搜索引擎优化</td>" in joined
    assert joined.count("<tr>") == 4, "1 表头行 + 3 数据行"
