"""S-3 注入面盘点——xlsx 实体放大器（L5 安全专项，后端部分）。

覆盖 test-plan-audit-fixes-2026-12.md 第七节 S-3 ②：
构造内嵌 DTD 实体的 xlsx 走 ``RAGFlowExcelParser.parse_blocks``：
- 批注/图形旁路路径（safe_fromstring 面）：不炸不抛、实体不展开为内容、耗时秒级；
- 工作表主路径（openpyxl 面）：含 DTD 的工作表被 openpyxl 拒收——异常传播由
  上层任务管道接住落 FAILED（失败方向安全：拒收而非错误结果），本测试锁定
  「拒收 + 无放大 + 秒级」三性质。

markdown 注入矩阵与 csv/md 公式墙线性时间断言见前端 vitest
（/tmp/s3_markdown_security.test.ts，经临时 vitest 配置运行，不入仓库）。
"""
from __future__ import annotations

import time
import zipfile
from io import BytesIO

import pytest
from novamind.engines.document.integrations.deepdoc.parsers.excel import RAGFlowExcelParser

pytestmark = pytest.mark.unit

# billion laughs 放大链：9 级 ×10，理论展开 >10^18 字符
_ENTITY_DTD = (
    b'<!DOCTYPE root ['
    b'<!ENTITY a "AAAAAAAAAA">'
    b'<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
    b'<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">'
    b'<!ENTITY d "&c;&c;&c;&c;&c;&c;&c;&c;&c;&c;">'
    b'<!ENTITY bomb "&d;&d;&d;&d;&d;&d;&d;&d;&d;&d;">'
    b']>'
)


def _xlsx(sheet_xml: bytes, extra_members: dict[str, bytes] | None = None) -> bytes:
    """最小合法 xlsx（openpyxl 可加载），sheet1.xml 内容可注入。"""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            b'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            b'<Default Extension="xml" ContentType="application/xml"/>'
            b'<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            b'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            b"</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            b"</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            b'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            b"<sheets><sheet name=\"Data\" sheetId=\"1\" r:id=\"rId1\"/></sheets></workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            b"</Relationships>",
        )
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        for name, content in (extra_members or {}).items():
            zf.writestr(name, content)
    return buf.getvalue()


def _plain_sheet() -> bytes:
    return (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1" t="inlineStr"><is><t>Name</t></is></c>'
        b'<c r="B1" t="inlineStr"><is><t>Value</t></is></c></row>'
        b'<row r="2"><c r="A2" t="inlineStr"><is><t>alpha</t></is></c>'
        b'<c r="B2" t="inlineStr"><is><t>42</t></is></c></row>'
        b'</sheetData></worksheet>'
    )


# ---------- 批注旁路路径：实体放大器不炸不抛不展开 ----------


def test_annotation_entity_bomb_not_expanded_via_parse_blocks():
    """旧式批注 part 内嵌实体放大器：parse_blocks 不抛、秒级、放大串不进产物。

    批注预读是 zip 级旁路（M-06 修复后先于 openpyxl 加载），走 safe_fromstring
    （resolve_entities=False）——实体引用保留为节点不展开。
    """
    evil_annotation = (
        b'<?xml version="1.0"?><comments xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + _ENTITY_DTD
        + b'<comment ref="B2"><text><r><t>&bomb;</t></r></text></comment></comments>'
    )
    payload = _xlsx(
        _plain_sheet(),
        extra_members={"xl/comments1.xml": evil_annotation},
    )
    t0 = time.perf_counter()
    blocks, images = RAGFlowExcelParser().parse_blocks(payload)
    elapsed = time.perf_counter() - t0

    assert blocks, "合法工作表必须照常解析出块（批注炸弹不拖垮主体解析）"
    joined = "|".join(blocks)
    assert "AAAAAAAAAA" not in joined, "实体引用不得展开进产物"
    assert len(joined) < 100_000, "产物不得出现放大式体积"
    assert elapsed < 2.0, f"实体炸弹不得引发放大式解析，实测 {elapsed:.3f}s"
    # 反例对照：正文内容仍在（不因批注炸弹丢失）
    assert "alpha" in joined and "42" in joined


def test_threaded_note_entity_bomb_degrades_silently():
    """新式线程批注（ threadedComments）内嵌放大器：静默降级不抛、不展开。"""
    evil_threaded = (
        b'<?xml version="1.0"?><threadedComments xmlns="http://schemas.microsoft.com/office/spreadsheetml/2018/threadedcomments">'
        + _ENTITY_DTD
        + b'<threadedComment ref="A2"><text>&bomb;</text></threadedComment></threadedComments>'
    )
    payload = _xlsx(
        _plain_sheet(),
        extra_members={
            "xl/threadedComments/threadedComment1.xml": evil_threaded,
        },
    )
    t0 = time.perf_counter()
    blocks, images = RAGFlowExcelParser().parse_blocks(payload)
    elapsed = time.perf_counter() - t0

    assert blocks
    joined = "|".join(blocks)
    assert "AAAAAAAAAA" not in joined
    assert elapsed < 2.0, f"实测 {elapsed:.3f}s"


# ---------- 工作表主路径：openpyxl 拒收（失败方向安全） ----------


def test_sheet_dtd_bomb_rejected_fast_without_expansion():
    """sheet1.xml 内嵌实体放大器：openpyxl 拒收（异常传播），无展开、秒级。

    失败方向安全：拒收（上层任务管道 catch 后落 FAILED）而非解析出错误结果。
    本测试锁定「抛出即拒收 + 快速失败 + 绝无放大产物」三性质。
    """
    # 在 XML 声明后插入 DOCTYPE + 实体放大链，A1 单元格引用 &bomb;
    evil_sheet = (
        _plain_sheet()
        .replace(b'?>', b'?>' + _ENTITY_DTD, 1)
        .replace(b"<t>Name</t>", b"<t>&bomb;</t>", 1)
    )
    payload = _xlsx(evil_sheet)

    t0 = time.perf_counter()
    with pytest.raises(Exception) as exc_info:
        RAGFlowExcelParser().parse_blocks(payload)
    elapsed = time.perf_counter() - t0

    # 快速失败：不是在展开实体数小时后崩
    assert elapsed < 2.0, f"拒收必须秒级完成，实测 {elapsed:.3f}s"
    # 异常消息不得泄露放大后的内容片段
    assert "AAAAAAAAAA" not in str(exc_info.value)


def test_clean_xlsx_still_parses_after_guards():
    """反例对照：干净 xlsx 经同一入口正常解析（守卫不误伤正常文档）。"""
    payload = _xlsx(_plain_sheet())
    blocks, images = RAGFlowExcelParser().parse_blocks(payload)
    joined = "|".join(blocks)
    assert "Name" in joined and "Value" in joined
    assert "alpha" in joined and "42" in joined
    assert all("AAAAAAAAAA" not in b for b in blocks)
