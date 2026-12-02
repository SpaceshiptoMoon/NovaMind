"""问题生成上下文槽位回归：{{context}} 槽位、批量 3 元组归一化、表格上下文反解。

针对 Excel 假设问题生成的上下文注入：caption 区域是整岛范围而 chunk 只是
分片——无上下文时 LLM 会生成越界聚合问题（全表求和）或指向不在本块的行。
上下文以 [表格上下文] 区段进 prompt（默认模板 {context} 槽位 / 自定义模板
{{context}} 槽位），约束提问边界。
"""
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

pytestmark = pytest.mark.unit

from novamind.engines.document.integrations.deepdoc.parsers.excel import (  # noqa: E402
    RAGFlowExcelParser,
)
from novamind.engines.question_generation.service import (  # noqa: E402
    QuestionGenConfig,
    QuestionGenerationService,
)


def _service(**kwargs) -> QuestionGenerationService:
    return QuestionGenerationService(llm_client=None, config=QuestionGenConfig(**kwargs))


# ---------- 默认模板 {context} 槽位 ----------

def test_default_prompt_embeds_context_block():
    """默认模板：context 非空 → [表格上下文] 区段出现在正文之前；空 → 无残留。"""
    service = _service()
    context = "sheet=订单流水; 本片=40行；首列键值: ORD-0561 ~ ORD-0600"
    prompt = service._build_prompt("<table><caption>x</caption></table>", context=context)
    assert "[表格上下文]" in prompt
    assert "ORD-0561 ~ ORD-0600" in prompt
    assert prompt.index("[表格上下文]") < prompt.index("Document content:")

    empty = service._build_prompt("正文内容")
    assert "[表格上下文]" not in empty, "无上下文时不得残留空区段"


def test_custom_template_context_slot_and_fallback():
    """自定义模板：有 {{context}} 槽位则原位展开；无槽位时前置不静默丢弃。"""
    with_slot = _service(prompt_template="上下文：{{context}}内容：{{content}} 共{{count}}问")
    prompt = with_slot._build_prompt("表格数据", context="sheet=A")
    assert "上下文：[表格上下文]\nsheet=A\n\n内容：表格数据 共5问" == prompt

    without_slot = _service(prompt_template="内容：{{content}} 共{{count}}问")
    prompt2 = without_slot._build_prompt("表格数据", context="sheet=A")
    assert prompt2.startswith("[表格上下文]"), "无槽位模板应前置上下文而非丢弃"


# ---------- 批量元组归一化（2 元组向后兼容） ----------

def test_batch_prompt_normalizes_two_and_three_tuples():
    """批量 prompt：3 元组带上下文、旧 2 元组兼容（无上下文区段）。"""
    service = _service()
    mixed = [
        ("<table><caption>a</caption></table>", "doc", "sheet=S1"),
        ("<table><caption>b</caption></table>", "doc"),
    ]
    prompt = service._build_batch_prompt(mixed)
    assert "sheet=S1" in prompt and "### 分块 1" in prompt and "### 分块 2" in prompt
    assert prompt.count("[表格上下文]\n") == 1, "仅分块 1 携带上下文区段"
    assert "只针对覆盖范围内的行提问" in prompt, "批量模板应带边界约束规则"


# ---------- build_table_context 反解 ----------

def _table_block() -> str:
    """合成一个与 parse_blocks 产物同构的表格块。"""
    return (
        "<table><caption>2024年度运营总表｜运营!A2:D59（单位：万元）</caption>"
        "<tr><th>项目</th><th>金额</th><th>日期</th></tr>"
        "<tr><td>甲产品</td><td>120 [note(运营部): 含返修口径]</td><td>2024-01-15</td></tr>"
        "<tr><td>乙产品</td><td>200.5</td><td>2024-05-18</td></tr>"
        "<tr><td>[小计] 小计</td><td>320</td><td>2024-05-18</td></tr></table>\n"
    )


def test_build_table_context_extracts_all_fields():
    """正例：sheet/区域/标题/单位/键值范围/列类型/日期范围/标注全部反解。"""
    contexts = RAGFlowExcelParser.build_table_context([_table_block()])
    context = contexts[0]
    assert context is not None
    assert "sheet=运营" in context
    assert "区域=A2:D59" in context
    assert "标题=2024年度运营总表" in context
    assert "单位=万元" in context
    assert "首列键值: 甲产品 ~ 小计" in context
    assert "金额:数值" in context and "日期:日期" in context
    assert "日期范围=2024-01-15 ~ 2024-05-18" in context
    assert "含聚合行" in context and "含1条批注" in context


def test_build_table_context_non_table_is_none():
    """反例：文本块/空串 → None（不产上下文）。"""
    contexts = RAGFlowExcelParser.build_table_context(["[节] 华东分组", ""])
    assert contexts == [None, None]


def test_build_table_context_note_words_not_polluting_type_vote():
    """批注词剥离：批注里的中文不把数值列类型投票拉成文本。"""
    block = (
        "<table><caption>S!A1:B2</caption><tr><th>名</th><th>值</th></tr>"
        "<tr><td>甲</td><td>100 [note(张三): 数值口径说明文字很长很长]</td></tr>"
        "<tr><td>乙</td><td>200</td></tr></table>\n"
    )
    context = RAGFlowExcelParser.build_table_context([block])[0]
    assert context is not None and "值:数值" in context, "批注剥离后数值列应保持数值类型"
