"""parse_blocks 特征化快照：样例 xlsx → HTML 块序列逐字节等价。

S-02 压平护栏（先特征化后重构）：夹具 xlsx 覆盖主循环全分支——
多岛（缝合吸收 + 独立岛）/ 前置标题与单位行 caption / 左缘合并小节行拆块
（窗口关闭重开、caption+表头重复）/ 小计行打标 / 批注内联 / 岛内空行 /
无表头转置表 / 巨格拆段与字符预算切窗。重构前后块序列逐字节一致即为
等价证明。夹具为固定字节文件，document_salt 不影响输出（无嵌入图片）。
"""
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from novamind.engines.document.integrations.deepdoc.parsers.excel import (  # noqa: E402
    RAGFlowExcelParser,
)

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).parent / "fixtures" / "s02_parse_blocks_snapshot.xlsx"


def _expected_blocks() -> list[str]:
    """快照期望值：与重构前实测输出逐字节一致（含块尾换行、空 td、空格）。"""
    return [
        # 岛 A 窗口 1：前置标题+单位进 caption，批注内联格尾，节行前收口
        (
            "<table><caption>2024年度财务摘要（合并）｜年报摘要!A1:D11（单位：万元）</caption>"
            "<tr><th>项目</th><th>2023年度</th><th>2024年度</th><th>同比增减</th></tr>"
            "<tr><td>营业收入</td><td>5,000 [note(财务部): 含子公司口径]</td>"
            "<td>8,200</td><td>+64%</td></tr>"
            "</table>\n"
        ),
        # 小节行拆出为独立标注行（无尾换行）
        "[节] 第一阶段",
        # 窗口 2：caption+表头重复；小计打标；缝合吸收的无表头续岛行
        # （100/200/300 第四列补空 td）；岛内空行渲染空 tr
        (
            "<table><caption>2024年度财务摘要（合并）｜年报摘要!A1:D11（单位：万元）</caption>"
            "<tr><th>项目</th><th>2023年度</th><th>2024年度</th><th>同比增减</th></tr>"
            "<tr><td>研发投入</td><td>1,200</td><td>1,500</td><td>+25%</td></tr>"
            "<tr><td>营业成本</td><td>3,200</td><td>4,800</td><td>+50%</td></tr>"
            "<tr><td>[小计] 小计</td><td>8,200</td><td>13,000</td><td>+59%</td></tr>"
            "<tr><td></td><td></td><td></td><td></td></tr>"
            "<tr><td>100</td><td>200</td><td>300</td><td></td></tr>"
            "<tr><td>400</td><td>500</td><td>600</td><td></td></tr>"
            "</table>\n"
        ),
        # 独立岛 D：自有表头、无前置区（caption 无标题前缀与单位后缀）
        (
            "<table><caption>年报摘要!A13:C15</caption>"
            "<tr><th>区域</th><th>销售额</th><th>占比</th></tr>"
            "<tr><td>华东</td><td>1,200</td><td>40%</td></tr>"
            "<tr><td>华南</td><td>1,800</td><td>60%</td></tr>"
            "</table>\n"
        ),
        # 转置表：无表头 + 转置标注进 caption；corner 为空 th；列字母占位 A/B/C；
        # 首行（指标行）亦按数据行渲染
        (
            "<table><caption>转置表!A1:D4（无表头，按列字母标注）（转置表：行头在首列）</caption>"
            "<tr><th></th><th>A</th><th>B</th><th>C</th></tr>"
            "<tr><th>指标</th><td>2023</td><td>2024</td><td>2025</td></tr>"
            "<tr><th>营收</th><td>100</td><td>200</td><td>300</td></tr>"
            "<tr><th>利润</th><td>10</td><td>25</td><td>40</td></tr>"
            "<tr><th>毛利率</th><td>10%</td><td>12.5%</td><td>16%</td></tr>"
            "</table>\n"
        ),
        # 巨格窗口 1：行 1/2 + 巨格段 0（1500 字符段），字符预算收口
        (
            "<table><caption>巨格说明!A1:B4</caption><tr><th>编号</th><th>说明</th></tr>"
            f"<tr><td>1</td><td>{'x' * 900}</td></tr>"
            f"<tr><td>2</td><td>{'y' * 900}</td></tr>"
            f"<tr><td>3</td><td>{'z' * 1500}</td></tr>"
            "</table>\n"
        ),
        # 巨格窗口 2：段 1 续排，caption+表头重复，段 >0 不再内联批注/备注
        (
            "<table><caption>巨格说明!A1:B4</caption><tr><th>编号</th><th>说明</th></tr>"
            f"<tr><td>3</td><td>{'z' * 1500}</td></tr>"
            "</table>\n"
        ),
    ]


def test_parse_blocks_snapshot_byte_identical():
    """样例 xlsx → blocks 输出逐字节等于重构前快照；images 为空。"""
    blocks, images = RAGFlowExcelParser().parse_blocks(str(FIXTURE))
    assert images == []
    assert len(blocks) == len(_expected_blocks())
    for i, (actual, expected) in enumerate(zip(blocks, _expected_blocks())):
        assert actual == expected, f"block {i} 与快照不一致"


def test_parse_blocks_snapshot_stable_across_calls():
    """同文件两次解析输出逐字节一致（确定性钉死，防潜在随机性）。"""
    first, _ = RAGFlowExcelParser().parse_blocks(str(FIXTURE))
    second, _ = RAGFlowExcelParser().parse_blocks(str(FIXTURE))
    assert first == second
