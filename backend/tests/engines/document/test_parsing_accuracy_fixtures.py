"""解析准确性夹具回归：复杂 xlsx / docx 的真实短板场景。

针对 2026-10 解析质量批次的三类准确性短板各建真实夹具：
- Excel：合并单元格（此前合并维度全空）、程序生成公式无缓存值（此前整表
  空串）、浮点/日期的 str() 噪音；
- DOCX：表格在文档中部（此前全部堆到文档尾）、标题层级（此前全部单个 #）、
  列表段（此前丢列表语义）、文本框（此前整体丢失）。
"""
import base64
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from docx import Document as DocxDocument
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from openpyxl import Workbook, load_workbook

pytestmark = pytest.mark.unit


# ---------- Excel 夹具 ----------

def _build_complex_xlsx(path: Path) -> None:
    """三表工作簿：合并单元格 + 浮点/日期 + 程序生成公式 + 多级表头 + 嵌入图片。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "区域销售"
    ws["A1"] = "区域"
    ws["B1"] = "季度"
    ws["C1"] = "销售额（万元）"
    # 合并单元格：A2:A3 = 华东区（此前 A3 为空、行语义断裂）
    ws["A2"] = "华东区"
    ws.merge_cells("A2:A3")
    ws["B2"] = "Q1"
    ws["B3"] = "Q2"
    ws["C2"] = 1200.0
    ws["C3"] = 1350.5
    ws["A4"] = "华北区"
    ws["B4"] = datetime(2024, 6, 30)
    # 程序生成公式：无缓存值，data_only=True 视角为 None
    ws["C4"] = "=SUM(C2:C3)"
    # 多级表头 sheet：组头横向合并 + 次级子头（此前第 2 行表头被当数据行）
    ws2 = wb.create_sheet("分季度明细")
    ws2["A1"] = "区域"
    ws2["B1"] = "Q1"
    ws2.merge_cells("B1:C1")
    ws2["D1"] = "Q2"
    ws2.merge_cells("D1:E1")
    ws2["B2"] = "收入"
    ws2["C2"] = "成本"
    ws2["D2"] = "收入"
    ws2["E2"] = "成本"
    ws2["A3"] = "华东区"
    ws2["B3"] = 100
    ws2["C3"] = 60
    ws2["D3"] = 120
    ws2["E3"] = 70
    # 嵌入图片（此前完全丢失）
    from io import BytesIO

    from openpyxl.drawing.image import Image as XLImage
    from PIL import Image as PILImage

    buf = BytesIO()
    PILImage.new("RGB", (80, 60), color=(30, 144, 255)).save(buf, format="PNG")
    ws2.add_image(XLImage(buf), "B5")
    # 多岛 sheet：前置标题行 + 空列分隔的左右两表 + 批注（此前整表搅在一起）
    from openpyxl.comments import Comment

    ws3 = wb.create_sheet("多岛统计")
    ws3["A1"] = "月度汇总（单位：件）"
    ws3["A2"] = "名称"
    ws3["B2"] = "数量"
    ws3["A3"] = "甲"
    ws3["B3"] = 10
    ws3["A4"] = "乙"
    ws3["B4"] = 20
    ws3["D2"] = "编码"
    ws3["E2"] = "单价"
    ws3["D3"] = "X1"
    ws3["E3"] = 9.5
    ws3["D4"] = "X2"
    ws3["E4"] = 8
    ws3["B3"].comment = Comment("含返修品", "张三")
    # 图表（此前完全丢失）：柱状图引用分季度明细数据
    from openpyxl.chart import BarChart, Reference

    chart = BarChart()
    chart.title = "华东区季度收支"
    chart.add_data(Reference(ws2, min_col=2, min_row=2, max_col=3, max_row=3),
                   titles_from_data=True)
    chart.set_categories(Reference(ws2, min_col=1, min_row=3, max_row=3))
    ws2.add_chart(chart, "G3")
    # 小计/小节/单位 sheet：聚合行打标 + outline 分组行 + 前置单位说明
    ws4 = wb.create_sheet("小计与分组")
    ws4["A1"] = "单位：件"
    ws4["A2"] = "名称"
    ws4["B2"] = "数量"
    ws4["A3"] = "甲"
    ws4["B3"] = 10
    ws4["A4"] = "乙"
    ws4["B4"] = 20
    ws4["A5"] = "小计"
    ws4["B5"] = 30
    ws4["A6"] = "华东分组"
    ws4.row_dimensions[6].outlineLevel = 1
    ws4["A7"] = "丙"
    ws4["B7"] = 5
    # 转置表：首行数值主导、维度在首列（行头在左）
    ws5 = wb.create_sheet("转置月度")
    ws5["A1"] = "指标"
    for col, value in ((2, 100), (3, 200), (4, 300), (5, 400)):
        ws5.cell(row=1, column=col, value=value)
    for row, label in ((2, "销售额"), (3, "成本"), (4, "利润")):
        ws5.cell(row=row, column=1, value=label)
        for col, value in ((2, 50), (3, 60), (4, 70), (5, 80)):
            ws5.cell(row=row, column=col, value=value + col)
    wb.save(path)


def test_excel_merged_cell_expanded_to_every_row(tmp_path):
    """合并单元格值展开：区域值出现在每一行，不再只有首行有值。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    parser = RAGFlowExcelParser()
    lines = parser(xlsx.read_bytes())
    joined = "\n".join(lines)
    # 合并区第二行（Q2 行）此前区域列为空；展开后两行都带「华东区」
    assert joined.count("华东区") >= 2


def test_excel_value_formatting_cleans_noise(tmp_path):
    """浮点整数去 .0 尾、日期去零点时间——str() 默认形态是检索噪音。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    parser = RAGFlowExcelParser()
    html_blocks = parser.html(xlsx.read_bytes())
    joined = "".join(html_blocks)
    assert "1200<" in joined or "1200<" in joined.replace(" ", ""), "浮点 1200.0 应显示为 1200"
    assert "00:00:00" not in joined, "零点时间尾巴应去除"
    assert "2024-06-30" in joined


def test_excel_formula_backfill_for_uncached_workbook(tmp_path):
    """程序生成公式（无缓存值）：公式字面量兜底，整表不再为空。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    # sanity：data_only 视角 C4 确实为 None（openpyxl 写出的公式无缓存）
    wb = load_workbook(xlsx, data_only=True)
    assert wb["区域销售"]["C4"].value is None

    parser = RAGFlowExcelParser()
    lines = parser(xlsx.read_bytes())
    joined = "\n".join(lines)
    assert "=SUM(C2:C3)" in joined, "无缓存公式应以字面量兜底而非静默丢值"


def test_excel_multi_level_header_folded_to_composite(tmp_path):
    """多级表头：两级折成「Q1 > 收入」复合表头，表头行不再混进数据。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    parser = RAGFlowExcelParser()
    blocks, _images = parser.parse_blocks(xlsx.read_bytes())
    detail = "".join(b for b in blocks if "分季度明细" in b)
    assert "<th>Q1 &gt; 收入</th>" in detail, "两级表头应折成复合表头"
    assert "<th>Q2 &gt; 成本</th>" in detail
    # 表头行不能混进数据行（此前「Q1：收入」成伪数据行）
    assert "<td>收入</td>" not in detail
    # 数据行完整
    assert "<td>华东区</td>" in detail and "<td>120</td>" in detail


def test_excel_three_level_and_uneven_header(tmp_path):
    """三级表头折成「年 > 半年 > 科目」；部分列缺级的复合表头正确降级。"""
    from io import BytesIO

    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "三级表头"
    ws["A1"] = "产品"
    ws["B1"] = "2024年"
    ws.merge_cells("B1:E1")
    ws["F1"] = "备注"
    ws["A2"] = "产品"
    ws["B2"] = "上半年"
    ws.merge_cells("B2:C2")
    ws["D2"] = "下半年"
    ws.merge_cells("D2:E2")
    ws["B3"] = "收入"
    ws["C3"] = "成本"
    ws["D3"] = "收入"
    ws["E3"] = "成本"
    ws["A4"] = "A产品"
    ws["B4"] = 100
    ws["C4"] = 60
    ws["D4"] = 120
    ws["E4"] = 70
    ws["F4"] = "已审核"
    ws["A5"] = "B产品"
    ws["B5"] = 80
    ws["C5"] = 45
    ws["D5"] = 90
    ws["E5"] = 50
    buf = BytesIO()
    wb.save(buf)
    blocks, _images = RAGFlowExcelParser().parse_blocks(buf.getvalue())
    joined = "\n".join(blocks)
    # 三级复合表头
    assert "<th>2024年 &gt; 上半年 &gt; 收入</th>" in joined
    assert "<th>2024年 &gt; 下半年 &gt; 成本</th>" in joined
    # 不规则级数：备注列只有一级，复合后就是自身
    assert "<th>备注</th>" in joined
    # 表头行不混进数据
    assert "<td>上半年</td>" not in joined


def test_excel_embedded_image_extracted(tmp_path):
    """嵌入图片提取：png 化 blob + 锚点位置，随解析产物交付 figure 管线。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    parser = RAGFlowExcelParser()
    blocks, images = parser.parse_blocks(xlsx.read_bytes())
    assert len(images) == 1
    image = images[0]
    assert image["sheet"] == "分季度明细"
    assert image["row"] == 4 and image["col"] == 1, "锚点 B5 → 0-based (row=4, col=1)"
    assert image["blob"][:8] == b"\x89PNG\r\n\x1a\n", "应重编码为 PNG"
    # 占位符挂本表首块（盐化形态：__FIGURE_URL__{12hex盐}_xls_...__）
    detail = "".join(b for b in blocks if "分季度明细" in b)
    assert re.search(r"__FIGURE_URL__[0-9a-f]{12}_xls_", detail)


def test_excel_runtime_figure_regions(tmp_path):
    """runtime 层组装 figure_regions（复用 PDF figure 上传管线）。"""
    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    result = DeepDocParser()._parse_excel_sync(xlsx, "xlsx", {}, {"chunk_size": 1000})
    regions = result.metadata["figure_regions"]
    assert len(regions) == 1
    assert regions[0]["image_blobs"] and regions[0]["artifact_id"].startswith("xls_")
    assert "分季度明细" in regions[0]["caption"]


def test_excel_multi_island_sheet_split(tmp_path):
    """一表多岛：空列分隔的左右两表切成独立表，前置标题行独立成文本块。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    parser = RAGFlowExcelParser()
    blocks, _images = parser.parse_blocks(xlsx.read_bytes())
    joined = "\n".join(blocks)
    # 左右两表各自带表头（此前整表搅在一起）
    assert "<th>名称</th>" in joined and "<th>编码</th>" in joined
    assert "<td>甲</td>" in joined and "<td>X1</td>" in joined
    # 前置标题行独立成文本块（此前被第 1 行表头吞掉）
    assert "月度汇总（单位：件）" in joined
    # 两表的 caption 引用坐标应不同（左表 A 区，右表 D 区）
    assert "多岛统计!A" in joined and "多岛统计!D" in joined


def test_excel_cell_comment_inlined(tmp_path):
    """单元格批注内联进格文本（此前完全丢失）。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    parser = RAGFlowExcelParser()
    blocks, _images = parser.parse_blocks(xlsx.read_bytes())
    joined = "\n".join(blocks)
    assert "[note(张三): 含返修品]" in joined


def test_excel_chart_rebuilt_as_data_table(tmp_path):
    """图表 XML：range 引用回读缓存值重建「类别+系列」数据表。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    parser = RAGFlowExcelParser()
    blocks, _images = parser.parse_blocks(xlsx.read_bytes())
    chart_blocks = [b for b in blocks if "图表（bar）" in b]
    assert chart_blocks, "图表应重建为数据表"
    assert "华东区季度收支" in chart_blocks[0]
    assert "收入" in chart_blocks[0] and "<td>100</td>" in chart_blocks[0]
    assert "<td>60</td>" in chart_blocks[0]


def test_excel_subtotal_row_flagged(tmp_path):
    """小计行打标 `[小计] ` 前缀——聚合值与明细值可区分，不丢数据。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    blocks, _images = RAGFlowExcelParser().parse_blocks(xlsx.read_bytes())
    joined = "\n".join(blocks)
    assert "[小计]" in joined
    assert "<td>30</td>" in joined, "小计数值保留不剔除"


def test_excel_section_row_split(tmp_path):
    """outline 分组行拆为 `[节] 标注`，表按小节断开续排。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    blocks, _images = RAGFlowExcelParser().parse_blocks(xlsx.read_bytes())
    joined = "\n".join(blocks)
    assert "[节] 华东分组" in joined
    assert "小计与分组!" in joined
    # 表被小节行断开：同名 caption 出现 ≥2 次（续排）
    assert joined.count("<table><caption>小计与分组!") >= 2


def test_excel_unit_attached_to_caption(tmp_path):
    """前置「单位：件」挂到表格 caption（数值量纲可见）。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    blocks, _images = RAGFlowExcelParser().parse_blocks(xlsx.read_bytes())
    joined = "\n".join(blocks)
    assert "（单位：件）" in joined


def test_excel_transpose_table_row_headers(tmp_path):
    """转置表：首列作行表头（th），caption 标注转置形态。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    xlsx = tmp_path / "complex.xlsx"
    _build_complex_xlsx(xlsx)
    blocks, _images = RAGFlowExcelParser().parse_blocks(xlsx.read_bytes())
    transposed = [b for b in blocks if "转置月度" in b]
    assert transposed, "转置表应有产物"
    assert "转置表：行头在首列" in transposed[0]
    assert "<th>销售额</th>" in transposed[0]
    assert "<td>100</td>" in transposed[0]


def test_excel_percent_number_format_rendered(tmp_path):
    """百分比数值格式渲染：0.45+「0%」→"45%"（量级还原，检索问答不失真）。

    真实工作簿百分比列普遍是数值+格式而非文本；str() 输出 0.45 与作者
    意图差 100 倍。千分位/货币只影响呈现不渲染。
    """
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    wb = Workbook()
    ws = wb.active
    ws.title = "进度"
    ws.append(["项目", "完成度", "完成度精确", "金额"])
    ws.append(["AI插件", 0.45, 0.4567, 1250000])
    ws["B2"].number_format = "0%"
    ws["C2"].number_format = "0.0%"
    ws.append(["负进度", -0.05, 0.0, 500])
    ws["B3"].number_format = "0%"
    ws["C3"].number_format = "0.0%"
    xlsx = tmp_path / "pct.xlsx"
    wb.save(xlsx)

    parser = RAGFlowExcelParser()
    joined = "\n".join(parser(xlsx.read_bytes()))
    assert "完成度：45%" in joined and "完成度精确：45.7%" in joined
    assert "完成度：-5%" in joined and "完成度精确：0.0%" in joined
    assert "金额：1250000" in joined, "非百分比数值不受影响"

    joined_html = "".join(parser.parse_blocks(xlsx.read_bytes())[0])
    assert "<td>45%</td>" in joined_html
    assert "<td>0.45</td>" not in joined_html, "两出口都不残留原始数值形态"


def test_excel_long_table_windowed_with_repeated_header(tmp_path):
    """长表按 chunk_rows 窗口切多块、每窗重复 caption+表头（parse_blocks 契约）。

    此前 table_open 不在窗口边界收口，超大表聚成单个巨型块——下游按块
    聚合不拆原子，embedding 上限风险。
    """
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    wb = Workbook()
    ws = wb.active
    ws.title = "大表"
    ws.append(["订单号", "金额"])
    for i in range(300):
        ws.append([f"ORD-{i:03d}", 100 + i])
    xlsx = tmp_path / "big.xlsx"
    wb.save(xlsx)

    blocks, _images = RAGFlowExcelParser().parse_blocks(xlsx.read_bytes())
    table_blocks = [b for b in blocks if b.startswith("<table>")]
    assert len(table_blocks) >= 2, "300 行应切出多个窗口块"
    for block in table_blocks:
        assert "<th>订单号</th>" in block, "每窗都应重复表头"
    joined = "\n".join(table_blocks)
    assert "ORD-000" in joined and "ORD-299" in joined, "首尾行都不丢"
    assert joined.count("ORD-") == 300, "行数完整"


def test_excel_float_repr_noise_cleaned(tmp_path):
    """浮点 repr 噪音清理：952.8499999999999 → "952.85"（对齐 General 显示）。

    二进制浮点尾差直接进检索产物是噪音；极小值回退 str() 诚实暴露不归零。
    """
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    wb = Workbook()
    ws = wb.active
    ws.append(["项目", "净额"])
    ws.append(["甲", 1003 * (1 - 0.05)])  # 952.8499999999999
    ws.append(["乙", 1 / 3])  # 0.3333333333333333
    ws.append(["丙", 1e-13])  # 超小值
    xlsx = tmp_path / "float.xlsx"
    wb.save(xlsx)

    joined = "\n".join(RAGFlowExcelParser()(xlsx.read_bytes()))
    assert "净额：952.85" in joined
    assert "9528499999999999" not in joined and "9499999999999" not in joined
    assert "0.3333333333333333" not in joined
    assert "1e-13" in joined, "极小值不塌缩为 0"


def _inject_excel_drawing_parts(xlsx: Path, textbox: str, note_ref: str, note_text: str) -> None:
    """zip 注入 openpyxl 造不出的部件：文本框 + EMF 图片 + 新式批注。

    形态对齐真实 Excel 保存结果（worksheet rels 引 drawing 与
    threadedComments，drawing rels 引 media，persons part 提供作者名）。
    """
    import io
    import zipfile

    textbox_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<xdr:twoCellAnchor><xdr:from><xdr:col>0</xdr:col><xdr:colOff>0</xdr:colOff>'
        "<xdr:row>3</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from>"
        "<xdr:to><xdr:col>3</xdr:col><xdr:colOff>0</xdr:colOff>"
        "<xdr:row>5</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to>"
        '<xdr:sp macro="" textlink=""><xdr:nvSpPr><xdr:cNvPr id="2" name="TextBox 1"/>'
        '<xdr:cNvSpPr txBox="1"/></xdr:nvSpPr><xdr:spPr><a:xfrm><a:off x="0" y="0"/>'
        '<a:ext cx="1828800" cy="365760"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr>'
        f'<xdr:txBody><a:bodyPr/><a:p><a:r><a:t>{textbox}</a:t></a:r></a:p></xdr:txBody>'
        "<xdr:clientData/></xdr:sp></xdr:twoCellAnchor>"
        '<xdr:twoCellAnchor><xdr:from><xdr:col>4</xdr:col><xdr:colOff>0</xdr:colOff>'
        "<xdr:row>3</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from>"
        "<xdr:to><xdr:col>6</xdr:col><xdr:colOff>0</xdr:colOff>"
        "<xdr:row>6</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to>"
        '<xdr:pic><xdr:nvPicPr><xdr:cNvPr id="3" name="Picture 1"/><xdr:cNvPicPr/></xdr:nvPicPr>'
        '<xdr:blipFill><a:blip r:embed="rIdImg1"/><a:stretch><a:fillRect/></a:stretch></xdr:blipFill>'
        '<xdr:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1828800" cy="1828800"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr></xdr:pic>'
        "<xdr:clientData/></xdr:twoCellAnchor></xdr:wsDr>"
    )
    tc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<tcm:threadedComments xmlns:tcm="http://schemas.microsoft.com/office/spreadsheetml/2018/threadedcomments">'
        f'<tcm:threadedComment ref="{note_ref}" personId="p1" startDate="2026-01-01T00:00:00Z" numberOfReplies="0">'
        f"<tcm:text>{note_text}</tcm:text></tcm:threadedComment></tcm:threadedComments>"
    )
    drawing_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
        'Target="../media/image1.emf"/></Relationships>'
    )
    buf = io.BytesIO()
    drawing_rel = ('<Relationship Id="rIdDrw1" Type="http://schemas.openxmlformats.org/'
                   'officeDocument/2006/relationships/drawing" Target="../drawings/drawing2.xml"/>')
    tc_rel = ('<Relationship Id="rIdTc1" Type="http://schemas.microsoft.com/office/2011/relationships/threadedComment" '
              'Target="../threadedComments/threadedComment1.xml"/>')
    with zipfile.ZipFile(str(xlsx)) as zin, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.namelist():
            data = zin.read(item)
            if item == "xl/worksheets/sheet1.xml":
                data = data.decode("utf-8").replace(
                    "</worksheet>",
                    '<drawing xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:id="rIdDrw1"/></worksheet>',
                ).encode("utf-8")
            elif item == "xl/worksheets/_rels/sheet1.xml.rels":
                data = data.decode("utf-8").replace(
                    "</Relationships>", drawing_rel + tc_rel + "</Relationships>"
                ).encode("utf-8")
            elif item == "[Content_Types].xml":
                ov = ('<Override PartName="/xl/drawings/drawing2.xml" ContentType='
                      '"application/vnd.openxmlformats-officedocument.drawing+xml"/>'
                      '<Override PartName="/xl/threadedComments/threadedComment1.xml" ContentType='
                      '"application/vnd.ms-excel.threadedcomments+xml"/>'
                      '<Default Extension="emf" ContentType="image/x-emf"/>')
                data = data.decode("utf-8").replace("</Types>", ov + "</Types>").encode("utf-8")
            zout.writestr(item, data)
        # 夹具无 sheet rels 时（无超链接/图片/旧批注）补建
        if "xl/worksheets/_rels/sheet1.xml.rels" not in zin.namelist():
            zout.writestr(
                "xl/worksheets/_rels/sheet1.xml.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                + drawing_rel + tc_rel + "</Relationships>",
            )
        zout.writestr("xl/drawings/drawing2.xml", textbox_xml)
        zout.writestr("xl/drawings/_rels/drawing2.xml.rels", drawing_rels)
        zout.writestr("xl/media/image1.emf", b"\x01\x00\x00\x00" + bytes(range(256)) * 4)
        zout.writestr("xl/threadedComments/threadedComment1.xml", tc_xml)
        zout.writestr(
            "xl/persons/person.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<pn:persons xmlns:pn="http://schemas.microsoft.com/office/spreadsheetml/2018/person">'
            '<pn:person personId="p1" displayName="评审组"/></pn:persons>',
        )
    xlsx.write_bytes(buf.getvalue())


def test_excel_textbox_and_undecodable_image_extracted(tmp_path):
    """文本框文字与不可解码图片占位提取（openpyxl 视野外的 drawing 内容）。

    文本框 xdr:sp 按锚点产 [批注] 块；EMF 图片 openpyxl 会静默跳过，此处
    产占位留痕（检索端可见有一张图）。可解码图片不重复产。
    """
    from io import BytesIO

    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )
    from openpyxl.drawing.image import Image as XLImage
    from PIL import Image as PILImage

    wb = Workbook()
    ws = wb.active
    ws.title = "看板"
    ws.append(["项目", "状态"])
    ws.append(["甲项目", "进行中"])
    buf = BytesIO()
    PILImage.new("RGB", (80, 60), color=(30, 144, 255)).save(buf, format="PNG")
    ws.add_image(XLImage(buf), "F2")
    xlsx = tmp_path / "drawing.xlsx"
    wb.save(xlsx)
    _inject_excel_drawing_parts(xlsx, "评审结论：预算需复核RTX", "B2", "进度风险高TQR")

    parser = RAGFlowExcelParser()
    blocks, images = parser.parse_blocks(xlsx.read_bytes())
    joined = "\n".join(blocks)
    assert "[批注] 评审结论：预算需复核RTX" in joined, "文本框文字应产注释块"
    assert "[图：不可解码的嵌入图片" in joined, "EMF 图片应占位留痕而非零痕迹"
    assert len(images) == 1, "可解码 PNG 仍走 figure 管线且不重复产"


def test_excel_threaded_comment_inlined(tmp_path):
    """新式 threaded comment（Excel 365 评论）按 ref 内联进格文本。

    与旧式批注同形态 [note(作者): 文本]，作者从 persons part 解析。
    """
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    wb = Workbook()
    ws = wb.active
    ws.title = "看板"
    ws.append(["项目", "状态"])
    ws.append(["甲项目", "进行中"])
    xlsx = tmp_path / "tc.xlsx"
    wb.save(xlsx)
    _inject_excel_drawing_parts(xlsx, "评审结论：预算需复核RTX", "B2", "进度风险高TQR")

    joined = "\n".join(RAGFlowExcelParser().parse_blocks(xlsx.read_bytes())[0])
    assert "[note(评审组): 进度风险高TQR]" in joined, "新式评论应与旧式批注同形态内联"


def test_excel_hyperlink_target_rendered(tmp_path):
    """超链接外链 target 渲染「显示文本 (https://…)」；内部定位链接不渲染。"""
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )
    from openpyxl.worksheet.hyperlink import Hyperlink

    wb = Workbook()
    ws = wb.active
    ws.title = "看板"
    ws.append(["项目", "门户", "内部跳转"])
    ws.append(["甲项目", "文档门户", "回表头"])
    ws["B2"].hyperlink = "https://portal.example.com/docs"
    ws["C2"].hyperlink = Hyperlink(ref="C2", location="A1")
    xlsx = tmp_path / "link.xlsx"
    wb.save(xlsx)

    parser = RAGFlowExcelParser()
    joined = "\n".join(parser(xlsx.read_bytes()))
    assert "文档门户 (https://portal.example.com/docs)" in joined, "外链 target 应渲染"
    assert "回表头 (http" not in joined and "回表头 (#" not in joined, "内部定位链接是导航噪音不渲染"
    joined_html = "".join(parser.parse_blocks(xlsx.read_bytes())[0])
    assert "(https://portal.example.com/docs)" in joined_html


def test_excel_wide_table_char_budget_windows(tmp_path):
    """列长维度：宽表按字符预算切窗（行数远小于 chunk_rows 也切）。

    只按行数切窗时宽表单窗可超 25k 字符（实测 60 列 × 20 行）；字符预算
    为第二收口轴后每窗有界。反例不误伤：小表（远小于预算）保持单块。
    """
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        EXCEL_BLOCK_CHAR_BUDGET,
        RAGFlowExcelParser,
    )

    wb = Workbook()
    ws = wb.active
    ws.title = "宽表"
    for c in range(1, 41):
        ws.cell(row=1, column=c, value=f"指标列{c}表头")
    for r in range(2, 52):
        for c in range(1, 41):
            ws.cell(row=r, column=c, value=f"值{r}-{c}说明文字")
    xlsx = tmp_path / "wide.xlsx"
    wb.save(xlsx)

    blocks, _images = RAGFlowExcelParser().parse_blocks(xlsx.read_bytes())
    assert len(blocks) >= 2, "宽表应按字符预算切多窗"
    for block in blocks:
        assert len(block) < EXCEL_BLOCK_CHAR_BUDGET * 2, (
            f"窗口块 {len(block)} 字符超预算两倍（{EXCEL_BLOCK_CHAR_BUDGET}）"
        )
    joined = "".join(blocks)
    assert "值2-1说明文字" in joined and "值51-40说明文字" in joined, "首尾行零丢失"

    wb2 = Workbook()
    ws2 = wb2.active
    ws2.title = "小表"
    ws2.append(["甲", "乙"])
    ws2.append([1, 2])
    small = tmp_path / "small.xlsx"
    wb2.save(small)
    small_blocks, _images = RAGFlowExcelParser().parse_blocks(small.read_bytes())
    assert len(small_blocks) == 1, "小表不应被预算切窗误伤"


def test_excel_giant_cell_exploded_segments_no_loss(tmp_path):
    """巨格拆段：长格文本按预算分段，每段携带行键上下文，内容零丢失。

    整篇文档塞进一格时该行是原子块；拆段后段间其余格值重复（检索友好
    冗余，同合并展开哲学），首/中/尾标记全保留。
    """
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    wb = Workbook()
    ws = wb.active
    ws.title = "长格"
    ws.append(["名称", "报告全文"])
    giant = "该季度业务回顾重点内容。" * 800  # 12k 字符（低于 Excel 32767 上限）
    ws.append(["季度报告", giant])
    xlsx = tmp_path / "giant.xlsx"
    wb.save(xlsx)

    blocks, _images = RAGFlowExcelParser().parse_blocks(xlsx.read_bytes())
    assert len(blocks) >= 2, "巨格应拆段成多窗"
    joined = "".join(blocks)
    assert giant[:20] in joined, "段首标记保留"
    assert giant[len(giant) // 2:len(giant) // 2 + 20] in joined, "段中标记保留"
    assert giant[-20:] in joined, "段尾标记保留"
    for block in blocks:
        if "该季度业务回顾" in block:
            assert "季度报告" in block, "巨格每段都应携带行键上下文（自包含）"


def test_excel_preamble_caption_follows_every_window(tmp_path):
    """前置标题并入 caption：随每个窗口块重复，不再产独立标题块。

    此前标题是独立文本块，chunk 聚合（chunk_size）可能把它与表块拆到相邻
    chunk——后段行所在的 chunk 失去标题上下文。并入 caption 后每个 chunk
    自带标题；纯单位声明行由 unit_suffix 承载不重复出现。
    """
    from novamind.engines.document.integrations.deepdoc.parsers.excel import (
        RAGFlowExcelParser,
    )

    wb = Workbook()
    ws = wb.active
    ws.title = "运营"
    ws["A1"] = "2024年度运营总表"
    ws["A2"] = "项目"
    ws["B2"] = "数值"
    for r in range(3, 60):
        ws.cell(row=r, column=1, value=f"项目{r}")
        ws.cell(row=r, column=2, value=f"备注{r}" + "补充说明内容" * 3)
    xlsx = tmp_path / "preamble.xlsx"
    wb.save(xlsx)

    blocks, _images = RAGFlowExcelParser().parse_blocks(xlsx.read_bytes())
    table_blocks = [b for b in blocks if b.startswith("<table>")]
    assert len(table_blocks) >= 2, "长表应切多窗"
    for block in table_blocks:
        assert "2024年度运营总表" in block, "标题应随每个窗口 caption 重复"
    assert not any(
        block.strip() == "2024年度运营总表" for block in blocks
    ), "不再有独立标题块（标题并入 caption）"

    # 纯单位行去重：『单位：万元』整行由 unit_suffix 承载，标题前缀不重复
    wb2 = Workbook()
    ws2 = wb2.active
    ws2.title = "报表"
    ws2["A1"] = "单位：万元"
    ws2.append(["科目", "金额"])
    ws2.append(["收入", 100])
    unit_xlsx = tmp_path / "unit.xlsx"
    wb2.save(unit_xlsx)
    unit_blocks, _images = RAGFlowExcelParser().parse_blocks(unit_xlsx.read_bytes())
    assert "（单位：万元）" in unit_blocks[0], "单位语义保留在 caption 尾"
    assert "单位：万元｜" not in unit_blocks[0], "纯单位行不应在标题前缀重复出现"


# ---------- DOCX 夹具 ----------

def _build_complex_docx(path: Path) -> None:
    """标题两级 + 段落 + 中部表格 + 列表段 + 文本框的复杂文档。"""
    doc = DocxDocument()
    doc.add_heading("项目报告", level=1)
    doc.add_paragraph("项目背景说明段落。")
    doc.add_heading("财务数据", level=2)
    # 中部表格（此前被堆到文档尾）
    table = doc.add_table(rows=2, cols=3)
    for idx, value in enumerate(["科目", "预算", "实际"]):
        table.rows[0].cells[idx].text = value
    for idx, value in enumerate(["人力", "100", "90"]):
        table.rows[1].cells[idx].text = value
    doc.add_paragraph("表格之后的结论段落。")
    # 文本框：锚定在中部段落内（真实形态：textbox 挂在段落 drawing 中）
    mid = doc.add_paragraph()
    mid._p.append(parse_xml(
        f'<w:txbxContent {nsdecls("w")}>'
        f'<w:p><w:r><w:t>文本框内的流程标注ABC</w:t></w:r></w:p>'
        f"</w:txbxContent>"
    ))
    # 列表段（numPr）
    list_p = doc.add_paragraph("第一条行动项")
    p_pr = list_p._p.get_or_add_pPr()
    num_pr = parse_xml(
        f'<w:numPr {nsdecls("w")}><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
    )
    p_pr.append(num_pr)
    # 超链接段（此前 runs 累加丢 hyperlink 显示文本）
    link_p = doc.add_paragraph()
    link_p._p.append(parse_xml(
        f'<w:hyperlink {nsdecls("w")} r:id="rIdLink" '
        f'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<w:r><w:t>点击访问文档门户</w:t></w:r></w:hyperlink>"
    ))
    # 内容控件包裹的段落与表格（此前整块跳过）
    doc.element.body.append(parse_xml(
        f'<w:sdt {nsdecls("w")}><w:sdtContent>'
        f'<w:p><w:r><w:t>附件说明条款</w:t></w:r></w:p>'
        f'<w:tbl><w:tr><w:tc><w:p><w:r><w:t>条款</w:t></w:r></w:p></w:tc>'
        f'<w:tc><w:p><w:r><w:t>内容</w:t></w:r></w:p></w:tc></w:tr>'
        f'<w:tr><w:tc><w:p><w:r><w:t>违约金</w:t></w:r></w:p></w:tc>'
        f'<w:tc><w:p><w:r><w:t>合同额两倍</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        f"</w:sdtContent></w:sdt>"
    ))
    doc.save(path)


def test_docx_table_keeps_document_position(tmp_path):
    """表格在文档中部：产物 blocks 按文档序，表格不再堆到文档尾。"""
    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )

    docx = tmp_path / "complex.docx"
    _build_complex_docx(docx)
    result = DeepDocParser()._parse_docx_sync(docx, {"chunk_size": 1000})
    pos_report = result.full_text.find("项目报告")
    pos_table = result.full_text.find("科目")
    pos_conclusion = result.full_text.find("表格之后的结论段落")
    assert 0 <= pos_report < pos_table < pos_conclusion, (
        "表格应位于标题与后文之间（文档物理顺序），而非堆到文档尾"
    )


def test_docx_heading_level_reflected_in_marks(tmp_path):
    """标题层级映射到 # 数量（H1→#，H2→##），路径语境保留。"""
    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )

    docx = tmp_path / "complex.docx"
    _build_complex_docx(docx)
    result = DeepDocParser()._parse_docx_sync(docx, {"chunk_size": 1000})
    assert "## 项目报告 > 财务数据" in result.full_text


def test_docx_list_item_gets_bullet_prefix(tmp_path):
    """numPr 列表段带「• 」前缀，列表成员语义不再丢失。"""
    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )

    docx = tmp_path / "complex.docx"
    _build_complex_docx(docx)
    result = DeepDocParser()._parse_docx_sync(docx, {"chunk_size": 1000})
    assert "• 第一条行动项" in result.full_text


def test_docx_textbox_content_extracted(tmp_path):
    """文本框内容以 TextBox 段落保留，且原位锚定在所属段落之后。"""
    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )

    docx = tmp_path / "complex.docx"
    _build_complex_docx(docx)
    result = DeepDocParser()._parse_docx_sync(docx, {"chunk_size": 10000})
    assert "文本框内的流程标注ABC" in result.full_text
    pos_conclusion = result.full_text.find("表格之后的结论段落")
    pos_box = result.full_text.find("文本框内的流程标注ABC")
    pos_list = result.full_text.find("第一条行动项")
    assert 0 <= pos_conclusion < pos_box < pos_list, "文本框应锚定在其所属段落位置"


def test_docx_hyperlink_text_preserved(tmp_path):
    """超链接显示文本保全（runs 累加会丢 hyperlink 内文字）。"""
    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )

    docx = tmp_path / "complex.docx"
    _build_complex_docx(docx)
    result = DeepDocParser()._parse_docx_sync(docx, {"chunk_size": 10000})
    assert "点击访问文档门户" in result.full_text


def test_docx_sdt_content_passthrough(tmp_path):
    """内容控件（sdt）内的段落与表格穿透提取（此前整块跳过）。"""
    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )

    docx = tmp_path / "complex.docx"
    _build_complex_docx(docx)
    result = DeepDocParser()._parse_docx_sync(docx, {"chunk_size": 10000})
    assert "附件说明条款" in result.full_text
    assert "条款" in result.full_text and "内容" in result.full_text


def test_txt_json_decode_and_edge_cases(tmp_path):
    """txt/json 解码消毒与边界回归（2026-10 文本族质量批次）。

    探针实锤五项：BOM 双重编码进首块 / UTF-16 被 gb18030 兜底成 NUL 乱码 /
    CRLF 与孤立 CR 残留 / JSON 标量根 IndexError 裸栈 / JSON 深嵌套
    RecursionError 裸栈。
    """
    from novamind.engines.document.integrations.deepdoc.parsers.json import (
        RAGFlowJsonParser,
    )
    from novamind.engines.document.integrations.deepdoc.parsers.txt import (
        RAGFlowTxtParser,
    )

    txt = RAGFlowTxtParser()
    # BOM 剥除：首块不再出现 \ufeff（此前 UTF-8 BOM 会进首块污染检索）
    out = txt("", "\ufeff第一行标题\n正文。".encode())
    assert out and "\ufeff" not in out[0][0]
    assert "第一行标题" in out[0][0]
    # 行尾归一：CRLF 与孤立 CR（老 Mac）都归一为 \n
    out = txt("", "第一行\r\n第二行\r第三行\r\n".encode())
    assert "\r" not in out[0][0]
    # UTF-16（Excel 导出常见）：正确解码且无 NUL 污染（此前 gb18030 兜底
    # 成功产出 NUL 乱码）
    out = txt("", "标题行\r\n数据行。".encode("utf-16"))
    assert out and "标题行" in out[0][0]
    assert "\x00" not in out[0][0]

    jp = RAGFlowJsonParser()
    # 标量根：此前 IndexError 裸栈，现包 value 键输出
    assert jp(b"42") == ['{"value": 42}']
    # 深嵌套：显式 ValueError（此前 RecursionError 裸栈）
    deep = ("[" * 5000) + ("]" * 5000)
    with pytest.raises(ValueError, match="嵌套层级过深"):
        jp(deep.encode())
    # 无效 JSON：显式 ValueError 带位置（此前静默空列表）
    with pytest.raises(ValueError, match="JSON 解析失败"):
        jp(b'{"broken": ')
    # 数组根 + BOM JSON：正常解析
    out = jp(
        json.dumps([{"n": 1}, {"n": 2}], ensure_ascii=False).encode("utf-8")
    )
    assert out and '"n": 1' in out[0]
    assert jp(b"\xef\xbb\xbf" + b'{"k": "v"}') == ['{"k": "v"}']


def test_html_noise_tags_and_deep_nesting(tmp_path):
    """噪音标签剔除（template/noscript/select/nav/ruby 注音）与深嵌套显式报错。"""
    from novamind.engines.document.integrations.deepdoc.parsers.html import (
        RAGFlowHtmlParser,
    )

    noisy = (
        "<body><template><p>模板内容不该入索引</p></template>"
        "<noscript><p>无JS回退内容</p></noscript>"
        "<select><option>选项甲</option><option>选项乙</option></select>"
        "<nav><a href='/'>首页</a></nav>"
        "<ruby>汉字<rt>hanzi</rt></ruby><p>正文段落。</p></body>"
    )
    joined = "\n".join(RAGFlowHtmlParser.parser_txt(noisy, chunk_token_num=512))
    for noise in ("模板内容", "无JS回退内容", "选项甲", "首页", "hanzi"):
        assert noise not in joined, f"噪音 {noise} 应被剔除"
    assert "正文段落" in joined and "汉字" in joined

    deep = "<body>" + "<div>" * 2000 + "深层文本" + "</div>" * 2000 + "</body>"
    with pytest.raises(ValueError, match="嵌套层级过深"):
        RAGFlowHtmlParser.parser_txt(deep, chunk_token_num=512)


def test_html_big_table_windowed_with_repeated_header(tmp_path):
    """超大表格按行窗口切分（每窗重复表头），不再产出超 embedding 上限的单块。"""
    from novamind.engines.document.integrations.deepdoc.parsers.html import (
        RAGFlowHtmlParser,
    )

    rows = "".join(
        f"<tr><td>行{i}</td><td>值{i}</td></tr>" for i in range(120)
    )
    html = f"<body><table><tr><th>列A</th><th>列B</th></tr>{rows}</table></body>"
    sections = RAGFlowHtmlParser.parser_txt(html, chunk_token_num=512)
    table_blocks = [s for s in sections if s.startswith("<table>")]
    assert len(table_blocks) >= 2, "120 行表格应切出多个窗口"
    for block in table_blocks:
        assert "<th>列A</th>" in block, "每窗都应重复表头"
    joined = "\n".join(sections)
    assert "行0" in joined and "行119" in joined, "首尾行都不丢"


def test_html_quality_gaps(tmp_path):
    """HTML 质量批次回归：nbsp 归一/列表语义/img alt/表格原位/标题层级。"""
    from io import BytesIO

    from novamind.engines.document.integrations.deepdoc.parsers.html import (
        RAGFlowHtmlParser,
    )

    html = (
        "<html><head><style>.x{color:red}</style><script>var a=1;</script></head><body>"
        "<h1>产品说明书</h1><h2>安装步骤</h2>"
        '<p>带&nbsp;nbsp 的段落 &amp; 符号。</p>'
        "<table><tr><th>项目</th><th>数值</th></tr><tr><td>甲</td><td>1</td></tr></table>"
        "<ul><li>列表项一</li><li>列表项二</li></ul>"
        "<p>中间段落。</p>"
        "<table><tr><th>另一表</th></tr><tr><td>数据</td></tr></table>"
        '<img src="x.png" alt="图片替代文字">'
        "</body></html>"
    )
    sections = RAGFlowHtmlParser.parser_txt(
        BytesIO(html.encode("utf-8")).read().decode("utf-8"), chunk_token_num=512
    )
    joined = "\n".join(sections)
    # nbsp 归一（此前 \xa0 残留为分词噪音）
    assert "\xa0" not in joined
    # 标题层级映射
    assert "# 产品说明书" in joined and "## 安装步骤" in joined
    # 列表语义（此前 li 变普通行）
    assert "• 列表项一" in joined and "• 列表项二" in joined
    # img alt 语义保留（此前丢失）
    assert "图片替代文字" in joined
    # 双表按文档序原位（此前表格堆尾）：表1 在列表项之前，表2 在中间段落之后
    pos_table1 = joined.find("项目")
    pos_list = joined.find("• 列表项一")
    pos_middle = joined.find("中间段落")
    pos_table2 = joined.find("另一表")
    assert 0 <= pos_table1 < pos_list < pos_middle < pos_table2
    # script/style/注释剔除
    assert "var a=1" not in joined and ".x{color:red}" not in joined


def test_docx_tracked_changes_accepted_text(tmp_path):
    """修订模式按「接受终稿」提取：插入文本保留、删除文本丢弃。

    此前 w:ins/w:del 段落整段消失（python-docx runs/text 均不含修订内容）。
    """
    from io import BytesIO

    from docx import Document
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )

    doc = Document()
    doc.add_paragraph("修订前的普通段落。")
    p = doc.add_paragraph()
    p._p.append(parse_xml(
        f'<w:ins {nsdecls("w")} w:id="10" w:author="甲" '
        f'w:date="2026-01-01T00:00:00Z">'
        f"<w:r><w:t>插入的新条款文本</w:t></w:r></w:ins>"
    ))
    p2 = doc.add_paragraph()
    p2._p.append(parse_xml(
        f'<w:del {nsdecls("w")} w:id="11" w:author="甲" '
        f'w:date="2026-01-01T00:00:00Z">'
        f'<w:r><w:delText>被删除的旧条款文本</w:delText></w:r></w:del>'
    ))
    buf = BytesIO()
    doc.save(buf)
    result = DeepDocParser()._parse_docx_sync(buf.getvalue(), {"chunk_size": 10000})
    assert "插入的新条款文本" in result.full_text, "接受的插入文本必须保留"
    assert "被删除的旧条款文本" not in result.full_text, "拒绝的删除文本必须丢弃"


def test_docx_footnote_inlined(tmp_path):
    """脚注引用内联为 [脚注N: 文本]（此前完全丢失）。"""
    import io
    import zipfile

    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )

    docx = tmp_path / "complex.docx"
    _build_complex_docx(docx)
    # zip 级注入 footnotes part + 关系 + 内容类型 + 段内引用（模拟真实脚注文档）
    src = docx.read_bytes()
    footnotes_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/'
        'wordprocessingml/2006/main">'
        '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/>'
        "</w:r></w:p></w:footnote>"
        '<w:footnote w:id="2"><w:p><w:r><w:t>有效期自双方签字之日起算</w:t>'
        "</w:r></w:p></w:footnote></w:footnotes>"
    )
    rels_patch = (
        b'<Relationship Id="rIdFnX" Type="http://schemas.openxmlformats.org/'
        b'officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>'
    )
    ct_patch = (
        b'<Override PartName="/word/footnotes.xml" ContentType='
        b'"application/vnd.openxmlformats-officedocument.wordprocessingml.'
        b'footnotes+xml"/>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(src)) as zin, zipfile.ZipFile(
        buf, "w", zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.namelist():
            data = zin.read(item)
            if item == "word/document.xml":
                text = data.decode("utf-8")
                marker = "项目背景说明段落。"
                idx = text.find(marker)
                assert idx >= 0
                insert_at = text.find("</w:p>", idx)
                ref = '<w:r><w:footnoteReference w:id="2"/></w:r>'
                text = text[:insert_at] + ref + text[insert_at:]
                data = text.encode("utf-8")
            elif item == "word/_rels/document.xml.rels":
                data = data.replace(b"</Relationships>", rels_patch + b"</Relationships>")
            elif item == "[Content_Types].xml":
                data = data.replace(b"</Types>", ct_patch + b"</Types>")
            zout.writestr(item, data)
        zout.writestr("word/footnotes.xml", footnotes_xml.encode("utf-8"))
    docx.write_bytes(buf.getvalue())

    result = DeepDocParser()._parse_docx_sync(docx, {"chunk_size": 10000})
    assert "[脚注2: 有效期自双方签字之日起算]" in result.full_text
    assert "项目背景说明段落。 [脚注2:" in result.full_text, "脚注应内联在所属段落"


# ---------- DOCX 四项能力补充（编号/alt text/表内脚注/OLE） ----------

def test_docx_pseudo_heading_without_heading_style(tmp_path):
    """无 Heading 样式的学报/公文模板：编号+直接格式标题识别并升格进标题路径。

    判据：阿拉伯多级编号/中文数字编号起始 + 无句末标点 + 短文本；numPr
    列表段与句末带标点的正文段不误判（反例锁定）。
    """
    from docx import Document
    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )

    doc = Document()
    doc.add_paragraph("1 引言")
    doc.add_paragraph("1.1 研究背景与动机说明")
    doc.add_paragraph("先看一组实验数据：1200 名受试者纳入研究。")  # 句末标点：不误判
    doc.add_paragraph("一、结论与展望")
    table = doc.add_table(rows=1, cols=2)
    table.style = "Table Grid"
    table.rows[0].cells[0].text = "指标"
    table.rows[0].cells[1].text = "数值"
    doc.add_paragraph("5　数值实验")
    docx = tmp_path / "pseudo.docx"
    doc.save(docx)

    result = DeepDocParser()._parse_docx_sync(docx, {"chunk_size": 1000})
    assert "# 1 引言" in result.full_text
    # 标题路径带父级（heading_stack 语义）：二级标题含父级前缀
    assert "## 1 引言 > 1.1 研究背景与动机说明" in result.full_text
    assert "# 一、结论与展望" in result.full_text
    assert "5　数值实验" in result.full_text
    body_line = "先看一组实验数据：1200 名受试者纳入研究。"
    assert body_line in result.full_text
    assert not any(
        line.startswith("#") and "受试者" in line
        for line in result.full_text.split("\n")
    ), "句末带标点的正文段不得误判为标题"


def test_docx_numbering_prefix_rendered(tmp_path):
    """numbering.xml 多跳解析：numId→abstractNum→lvl 渲染真实序号。

    此前列表段统一「• 」前缀丢序号；多级列表（1./2./2.a.）与字母编号
    （lowerLetter）按 lvlText+numFmt 渲染，bullet 回退「• 」。
    """
    import io
    import zipfile

    from docx import Document
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    doc = Document()
    for text in ("第一步说明", "第二步说明", "子步骤甲", "子步骤乙"):
        para = doc.add_paragraph(text, style="List Paragraph")
        ilvl = 0 if "第" in text else 1
        para._p.get_or_add_pPr().append(parse_xml(
            f'<w:numPr {nsdecls("w")}><w:ilvl w:val="{ilvl}"/><w:numId w:val="7"/></w:numPr>'
        ))
    numbering_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:abstractNum w:abstractNumId="0">'
        '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl>'
        '<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="lowerLetter"/><w:lvlText w:val="%1.%2."/></w:lvl>'
        "</w:abstractNum>"
        '<w:num w:numId="7"><w:abstractNumId w:val="0"/></w:num>'
        "</w:numbering>"
    )
    buf = io.BytesIO()
    doc.save(buf)
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.namelist():
            # 默认模板自带空 numbering part——覆写内容（重复添加会被 zip 守卫拒收）
            data = numbering_xml.encode("utf-8") if item == "word/numbering.xml" else zin.read(item)
            zout.writestr(item, data)
    docx = tmp_path / "numbering.docx"
    docx.write_bytes(out.getvalue())

    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )
    full_text = DeepDocParser()._parse_docx_sync(docx, {"chunk_size": 1000}).full_text
    assert "1. 第一步说明" in full_text and "2. 第二步说明" in full_text
    assert "2.a. 子步骤甲" in full_text and "2.b. 子步骤乙" in full_text


def test_docx_image_alt_text_becomes_caption(tmp_path):
    """图片替代文字（descr）进 figure caption 与正文占位 alt——图片内容的
    唯一文字线索，不再硬编码「图片N」。"""
    from io import BytesIO

    from docx import Document
    from PIL import Image as PILImage

    doc = Document()
    doc.add_paragraph("架构图如下：")
    buf = BytesIO()
    PILImage.new("RGB", (16, 16), color=(1, 2, 3)).save(buf, format="PNG")
    doc.add_picture(BytesIO(buf.getvalue()))
    for tag in ("wp:docPr", "pic:cNvPr"):
        for element in doc.element.body.xpath(f".//{tag}"):
            element.set("descr", "系统架构示意图：三层检索管线")
    docx = tmp_path / "alt.docx"
    doc.save(docx)

    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )
    result = DeepDocParser()._parse_docx_sync(docx, {"chunk_size": 1000})
    regions = result.metadata.get("figure_regions") or []
    assert regions and regions[0]["caption"] == "系统架构示意图：三层检索管线"
    assert "![系统架构示意图：三层检索管线]" in result.full_text


def test_docx_cell_footnote_inlined(tmp_path):
    """表格单元格内的脚注引用内联（此前 body 遍历不含表格段落而静默丢失）。"""
    import io
    import zipfile

    from docx import Document

    doc = Document()
    doc.add_paragraph("数据来源见表。")
    table = doc.add_table(rows=2, cols=2)
    table.style = "Table Grid"
    table.rows[0].cells[0].text = "指标"
    table.rows[0].cells[1].text = "数值"
    table.rows[1].cells[0].text = "良品率"
    table.rows[1].cells[1].text = "99.2"
    xlsx_bytes = io.BytesIO()
    doc.save(xlsx_bytes)
    footnotes_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
        '<w:footnote w:id="2"><w:p><w:r><w:t>良品率按季度抽检口径统计。</w:t></w:r></w:p></w:footnote>'
        "</w:footnotes>"
    )
    rels_patch = (b'<Relationship Id="rIdFn" Type="http://schemas.openxmlformats.org/'
                  b'officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>')
    ref = ('<w:r><w:footnoteReference w:id="2"/></w:r>')
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes.getvalue())) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.namelist():
            data = zin.read(item)
            if item == "[Content_Types].xml":
                ov = ('<Override PartName="/word/footnotes.xml" ContentType='
                      '"application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>')
                data = data.decode("utf-8").replace("</Types>", ov + "</Types>").encode("utf-8")
            elif item == "word/_rels/document.xml.rels":
                data = data.decode("utf-8").replace("</Relationships>", rels_patch.decode() + "</Relationships>").encode("utf-8")
            elif item == "word/document.xml":
                text = data.decode("utf-8")
                idx = text.find("99.2")
                insert_at = text.find("</w:r>", idx) + 6
                data = (text[:insert_at] + ref + text[insert_at:]).encode("utf-8")
            zout.writestr(item, data)
        zout.writestr("word/footnotes.xml", footnotes_xml.encode("utf-8"))
    docx = tmp_path / "cell_fn.docx"
    docx.write_bytes(out.getvalue())

    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )
    result = DeepDocParser()._parse_docx_sync(docx, {"chunk_size": 1000})
    assert "数值: 99.2 [脚注2: 良品率按季度抽检口径统计。]" in result.full_text


def test_docx_ole_object_placeholder(tmp_path):
    """OLE 嵌入对象（嵌入的 Excel 等）占位留痕：ProgID 映射友好名，不再静默丢弃。"""
    from docx import Document
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    doc = Document()
    doc.add_paragraph("附件为成本测算表：")
    p_ole = doc.add_paragraph()
    p_ole._p.append(parse_xml(
        f'<w:object {nsdecls("w")} '
        f'xmlns:o="urn:schemas-microsoft-com:office:office" '
        f'xmlns:v="urn:schemas-microsoft-com:vml" '
        f'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<v:shape id="ole1" style="width:100pt;height:80pt">'
        f'<v:imagedata r:id="rIdOle1"/></v:shape>'
        f'<o:OLEObject Type="Embed" ProgID="Excel.Sheet.12" ShapeID="ole1" '
        f'DrawAspect="Content" ObjectID="_1" r:id="rIdOle2"/></w:object>'
    ))
    doc.add_paragraph("详见附件。")
    docx = tmp_path / "ole.docx"
    doc.save(docx)

    from novamind.engines.document.integrations.deepdoc.core.runtime_parser import (
        DeepDocParser,
    )
    result = DeepDocParser()._parse_docx_sync(docx, {"chunk_size": 1000})
    assert "[嵌入对象: Excel 工作表（Excel.Sheet.12）]" in result.full_text


# ---------- DOCX 高级部件夹具（python-docx API 造不出的 OOXML 元素） ----------

_PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _advanced_pic(pic_id: str) -> str:
    """DrawingML 图片引用（r:embed 指向 rel id）。"""
    return (
        f'<pic:pic><pic:nvPicPr><pic:cNvPr id="1" name="p"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{pic_id}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="990600" cy="792480"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic>'
    )


def _build_docx_with_advanced_parts() -> bytes:
    """手工构造 OOXML 包：页眉页脚（含 PAGE 域）/chart/SmartArt/VML/浮动图。

    python-docx 不暴露 header/footer part 内容、chart/diagram part 与 VML
    图片，这些元素只能直接写 OOXML 构造。
    """
    import zipfile
    from io import BytesIO

    png_b64 = base64.b64encode(_PNG_1PX).decode()
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>'
        '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
        '<Override PartName="/word/charts/chart1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.chart+xml"/>'
        '<Override PartName="/word/diagrams/data1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.diagramData+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rIdH1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>'
        '<Relationship Id="rIdF1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>'
        '<Relationship Id="rIdI1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/>'
        '<Relationship Id="rIdI2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image2.png"/>'
        '<Relationship Id="rIdI3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image3.png"/>'
        '<Relationship Id="rIdC1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="charts/chart1.xml"/>'
        '<Relationship Id="rIdD1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramData" Target="diagrams/data1.xml"/>'
        "</Relationships>"
    )
    header1 = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:p><w:r><w:t>XX科技有限公司机密文档 v2.3</w:t></w:r></w:p>"
        "<w:p>"
        '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        '<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
        "<w:r><w:t>7</w:t></w:r>"
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
        "</w:p></w:hdr>"
    )
    footer1 = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:p><w:r><w:t>内部资料请勿外传</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>第 </w:t></w:r>"
        '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        '<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
        "<w:r><w:t>7</w:t></w:r>"
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
        "<w:r><w:t> 页</w:t></w:r></w:p></w:ftr>"
    )
    chart1 = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        "<c:chart><c:title><c:tx><c:rich><a:p><a:r><a:t>季度销量对比</a:t></a:r></a:p></c:rich></c:tx></c:title>"
        "<c:plotArea><c:barChart>"
        '<c:ser><c:idx val="0"/><c:order val="0"/>'
        '<c:tx><c:strRef><c:strCache><c:pt idx="0"><c:v>2024年</c:v></c:pt></c:strCache></c:strRef></c:tx>'
        '<c:cat><c:strRef><c:strCache><c:pt idx="0"><c:v>Q1</c:v></c:pt><c:pt idx="1"><c:v>Q2</c:v></c:pt></c:strCache></c:strRef></c:cat>'
        '<c:val><c:numRef><c:numCache><c:pt idx="0"><c:v>120</c:v></c:pt><c:pt idx="1"><c:v>150</c:v></c:pt></c:numCache></c:numRef></c:val>'
        "</c:ser></c:barChart></c:plotArea></c:chart></c:chartSpace>"
    )
    data1 = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<dgm:dataModel xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        "<dgm:ptLst>"
        '<dgm:pt modelId="0" type="doc"/>'
        '<dgm:pt modelId="1"><dgm:t><a:p><a:r><a:t>申请</a:t></a:r></a:p></dgm:t></dgm:pt>'
        '<dgm:pt modelId="2"><dgm:t><a:p><a:r><a:t>审批</a:t></a:r></a:p></dgm:t></dgm:pt>'
        "</dgm:ptLst></dgm:dataModel>"
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        "<w:document "
        'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" '
        'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" '
        'xmlns:v="urn:schemas-microsoft-com:vml">'
        "<w:body>"
        '<w:p><w:r><w:t>正文段落一：内联图片。</w:t></w:r><w:r><w:drawing>'
        "<wp:inline><wp:extent cx=\"990600\" cy=\"792480\"/><wp:docPr id=\"1\" name=\"内联图\"/>"
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">{_advanced_pic("rIdI1")}</a:graphicData></a:graphic>'
        "</wp:inline></w:drawing></w:r></w:p>"
        '<w:p><w:r><w:t>正文段落二：浮动图锚定于此段。</w:t></w:r><w:r><w:drawing>'
        '<wp:anchor distT="0" distB="0" distL="114300" distR="114300" simplePos="0" relativeHeight="1" '
        'behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">'
        '<wp:simplePos x="0" y="0"/>'
        '<wp:positionH relativeFrom="column"><wp:posOffset>4127500</wp:posOffset></wp:positionH>'
        '<wp:positionV relativeFrom="paragraph"><wp:posOffset>0</wp:posOffset></wp:positionV>'
        '<wp:extent cx="990600" cy="792480"/><wp:effectExtent l="0" t="0" r="0" b="0"/>'
        '<wp:wrapSquare wrapText="bothSides"/><wp:docPr id="2" name="侧边示意图"/><wp:cNvGraphicFramePr/>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">{_advanced_pic("rIdI2")}</a:graphicData></a:graphic>'
        "</wp:anchor></w:drawing></w:r></w:p>"
        '<w:p><w:r><w:t>正文段落三：VML 旧式图片。</w:t></w:r><w:r><w:pict>'
        '<v:shape style="width:78pt;height:62pt"><v:imagedata r:id="rIdI3"/></v:shape>'
        "</w:pict></w:r></w:p>"
        '<w:p><w:r><w:t>正文段落四：原生图表。</w:t></w:r><w:r><w:drawing>'
        "<wp:inline><wp:extent cx=\"4476750\" cy=\"2652381\"/><wp:docPr id=\"5\" name=\"chart1\"/>"
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
        '<c:chart r:id="rIdC1"/></a:graphicData></a:graphic>'
        "</wp:inline></w:drawing></w:r></w:p>"
        '<w:p><w:r><w:t>正文段落五：SmartArt 流程。</w:t></w:r><w:r><w:drawing>'
        "<wp:inline><wp:extent cx=\"4476750\" cy=\"2286000\"/><wp:docPr id=\"6\" name=\"diagram1\"/>"
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/diagram">'
        '<dgm:relIds r:dm="rIdD1" r:lo="rIdD1" r:cs="rIdD1"/></a:graphicData></a:graphic>'
        "</wp:inline></w:drawing></w:r></w:p>"
        "<w:sectPr>"
        '<w:headerReference w:type="default" r:id="rIdH1"/>'
        '<w:footerReference w:type="default" r:id="rIdF1"/>'
        '<w:pgSz w:w="11906" w:h="16838"/>'
        "</w:sectPr>"
        "</w:body></w:document>"
    )
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
        zf.writestr("word/document.xml", document)
        zf.writestr("word/header1.xml", header1)
        zf.writestr("word/footer1.xml", footer1)
        for idx in (1, 2, 3):
            zf.writestr(f"word/media/image{idx}.png", base64.b64decode(png_b64))
        zf.writestr("word/charts/chart1.xml", chart1)
        zf.writestr("word/diagrams/data1.xml", data1)
    return buf.getvalue()


def test_docx_header_footer_extracted_with_page_fields_stripped():
    """页眉页脚常量文本提取为文档级 section；页码/日期域缓存值剔除。

    页眉「机密文档 v2.3」保留、PAGE 域缓存 "7" 剔除；页脚混合段
    「内部资料请勿外传」保留而「第 7 页」剔除。
    """
    from novamind.engines.document.integrations.deepdoc.parsers.docx import (
        RAGFlowDocxParser,
    )

    sections, _ = RAGFlowDocxParser()(_build_docx_with_advanced_parts())
    headers = [s for s in sections if s.get("style") == "Header"]
    footers = [s for s in sections if s.get("style") == "Footer"]
    assert len(headers) == 1 and "机密文档 v2.3" in headers[0]["text"]
    assert "7" not in headers[0]["text"], "PAGE 域的缓存页码应被剔除"
    assert len(footers) == 1 and "内部资料请勿外传" in footers[0]["text"]
    assert "7" not in footers[0]["text"] and "第" not in footers[0]["text"], (
        "页脚含页码域的段落应整段剔除，不残留「第 页」框架词"
    )


def test_docx_chart_smartart_vml_floating_image_extracted():
    """原生图表系列数据/SmartArt 节点文本/VML 旧图与浮动图 blob 全部保全。"""
    from novamind.engines.document.integrations.deepdoc.parsers.docx import (
        RAGFlowDocxParser,
    )

    sections, _ = RAGFlowDocxParser()(_build_docx_with_advanced_parts())
    chart_texts = [s["text"] for s in sections if s.get("style") == "Chart"]
    assert len(chart_texts) == 1
    assert "季度销量对比" in chart_texts[0]
    assert "2024年: Q1=120" in chart_texts[0], "系列名+类别=值 重组"
    smart_texts = [s["text"] for s in sections if s.get("style") == "SmartArt"]
    assert smart_texts == ["[SmartArt] 申请 → 审批"]

    # 三张图（内联/浮动/VML）各抽出 blob，VML 旧图不再丢
    images = [s for s in sections if s.get("image") is not None]
    assert [len(s["image"].blobs) for s in images] == [1, 1, 1]
    vml_section = images[-1]
    assert "VML 旧式图片" in vml_section["text"], "VML 图片应挂在所属段落"
