"""真实论文端到端回归：三个解析质量修复的真实样例断言（MORAN 论文，15 页双栏）。

覆盖三处修复的端到端行为（样例缺失或 vision 运行时不可用时跳过）：
1. TOC 证据门：正文致谢章节（Acknowledgement）不再被目录过滤器误删；
2. 条目头边界：references 条目不再交叉错拼（[8] 断词续行归位、[9] 完整）；
3. 分栏中心校正：跨中缝行（Our method was）归位左栏段落流，跨页续句衔接正确。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from novamind.engines.document.integrations.deepdoc.parsers.pdf import RAGFlowPdfParser

pytestmark = pytest.mark.unit

SAMPLE = Path(__file__).resolve().parent.parent / "golden_samples" / "sample_arxiv_paper.pdf"


@pytest.fixture(scope="module")
def parsed_markdown():
    if not SAMPLE.exists():
        pytest.skip(f"golden sample missing: {SAMPLE}")
    from novamind.engines.document.integrations.deepdoc.vision_runtime import (
        get_vision_health_status,
        get_vision_runtime_status,
    )

    runtime_status = get_vision_runtime_status()
    if not runtime_status["available"]:
        pytest.skip(f"DeepDoc vision runtime unavailable: missing {', '.join(runtime_status['missing_required'])}")
    if not get_vision_health_status().get("can_run_layout_inference"):
        pytest.skip("DeepDoc layout inference unavailable")
    from novamind.engines.document.integrations.deepdoc.core.engine import DeepDocEngine

    result = DeepDocEngine().parse_file(str(SAMPLE), splitting_config={"chunk_size": 1000})
    return result.markdown or ""


def test_acknowledgement_section_not_filtered_as_toc(parsed_markdown):
    """修复 1：正文致谢章节标题命中致谢模式不再触发目录删除（内容恢复在位）。"""
    assert "Acknowledgement" in parsed_markdown
    assert "supported by the National" in parsed_markdown


def test_reference_entries_not_scrambled(parsed_markdown):
    """修复 2：[8] 断词续行（danau, F. Bougares...）归位 [8] 条目内；条目头
    边界使 [9] Deformable convolutional networks 完整在位；不再出现越头错拼。"""
    assert "Bah-danau" in parsed_markdown
    assert "Bougares" in parsed_markdown
    assert "Deformable" in parsed_markdown
    # 越头错拼形态不复现：[8] 头直接接 [9] 首词
    assert "Bah-Learning" not in parsed_markdown


def test_cross_page_sentence_ordering(parsed_markdown):
    """修复 3：跨中缝行归位后，右栏跨页续句直接衔接（残句不再悬空在 To 之后）。

    断言用 "ciently train" 规避源文字层的 ﬁ 连字（U+FB01 原样保留）。"""
    tail_index = parsed_markdown.find("gains robustness. To")
    assert tail_index >= 0
    continuation = parsed_markdown[tail_index : tail_index + 250]
    # 用 curriculum 关键词（该续句独有）；源文字层有 ﬁ 连字与粘连，不能按
    # 规整拼写匹配
    assert "curriculum" in continuation
    # Our method was 归位：其所在段落含 proposed for the complicated deformation
    idx = parsed_markdown.find("Our method was")
    assert idx >= 0
    following = parsed_markdown[idx : idx + 200]
    assert "proposed for" in following
