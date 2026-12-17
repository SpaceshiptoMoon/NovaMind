"""单元测试：_normalize_scores 全零相关分支——无结果语义而非强升 1.0。

背景（2026-12 缺口统计失真定位）：无关 query 检索出全 0 相关分的结果，
旧实现把最高分 ≤0 的结果统一改写为 1.0，导致任何 score_threshold 都拦
不住无关内容、zero-hit 统计永远失真。修复后：全零相关按「无结果」清空，
失败方向安全（宁可无结果，不给错误结果）。
"""
import pytest

from novamind.engines.rag.retrieval_engine import RetrievalEngine

pytestmark = pytest.mark.unit


def test_zero_relevance_results_are_dropped():
    """全 0 分（kNN 全部正交 / BM25 零命中）→ 清空，不伪装成满分 1.0。"""
    results = [
        {"chunk_id": "wp-a", "score": 0.0, "content": "无关块甲"},
        {"chunk_id": "wp-b", "score": 0.0, "content": "无关块乙"},
    ]
    out = RetrievalEngine._normalize_scores(results)
    assert out == []


def test_negative_top_relevance_dropped():
    """最高分为负（cosine 负相关 = 语义相反）→ 同样按无结果处理。"""
    results = [
        {"chunk_id": "c1", "score": -0.2},
        {"chunk_id": "c2", "score": -0.5},
    ]
    out = RetrievalEngine._normalize_scores(results)
    assert out == []


def test_normal_scores_scale_to_max():
    """正例护栏：正分数仍按最高分归一化（原语义不回退）。"""
    results = [
        {"chunk_id": "a", "score": 0.8},
        {"chunk_id": "b", "score": 0.4},
    ]
    out = RetrievalEngine._normalize_scores(results)
    assert [r["score"] for r in out] == [1.0, 0.5]
    assert [r["original_score"] for r in out] == [0.8, 0.4]


def test_empty_results_passthrough():
    """空列表直通不抛错（上游守卫依赖空态流动）。"""
    assert RetrievalEngine._normalize_scores([]) == []
