"""I-5 rerank 降级（L2 集成）：stub rerank 返回空结果 → 保留原始结果 + warning；
恢复真实重排 → 结果带 reranked 重排序。

对应 docs/test-plan-audit-fixes-2026-12.md 第四节 I-5（审计 M-19 真实面）。
"""
from __future__ import annotations

import time

import pytest

from tests.integration.guitest_common import (
    SUFFIX,
    Api,
    StubUpstream,
    clear_rate_limit_keys,
    common_marks,
    create_kb,
    create_model_config,
    create_space,
    create_stub_embedding,
    disable_user,
    jwt_user_id,
    log_contains,
    register,
    trigger_parse,
    upload_file,
    wait_doc_terminal,
)

pytestmark = common_marks

MARKER = f"I5Marker{SUFFIX}"


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    clear_rate_limit_keys()
    yield
    clear_rate_limit_keys()


@pytest.fixture(scope="module")
def rerank_env():
    """主账号 + stub embedding/rerank + 空间/KB + 已解析入库的标记文档。"""
    stub = StubUpstream()
    username = f"guitest_int_rr_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), "注册失败"
    body = r.json()
    token = body["access_token"]
    uid = jwt_user_id(token)

    emb = create_stub_embedding(token, stub)
    sid = create_space(token, f"audit-l2-rr-{SUFFIX}", emb)
    # 小 chunk_size：三段标记各成一块，保证重排有多结果可排序
    kbid = create_kb(token, sid, f"kb-rr-{SUFFIX}",
                     {"splitting": {"chunk_size": 80, "min_chunk_size": 20}})

    content = (f"# rerank 夹具\n\n第一段：{MARKER} 青花瓷AAAA。\n\n"
               f"第二段：{MARKER} 青金石BBBB。\n\n第三段：{MARKER} 珍珠CCCC。\n").encode()
    r, _ = upload_file(token, sid, kbid, f"rr-{SUFFIX}.md", content, "text/markdown")
    assert r.status_code in (200, 201), f"上传失败：{r.text[:200]}"
    doc_id = r.json()["document_id"]
    pr = trigger_parse(token, sid, kbid, [doc_id])
    assert pr.status_code == 202, f"触发解析失败：{pr.text[:200]}"
    status, err = wait_doc_terminal(token, sid, kbid, doc_id, 120)
    assert status == 2, f"解析未完成：status={status} {err}"
    time.sleep(2)  # ES refresh

    # rerank 模型配置：初始 stub 返回合法重排（探针可通过），建好后可切空结果
    stub.state.rerank_empty = False
    cfg = create_model_config(token, {
        "model_type": "rerank", "protocol": "cohere",
        "model": f"stub-rerank-{SUFFIX}",
        "base_url": f"http://127.0.0.1:{stub.port}",  # /rerank 端点由客户端拼接
        "api_key": "sk-stub-rerank"})
    rerank_model = cfg["model"]

    data = {"token": token, "uid": uid, "sid": sid, "kbid": kbid,
            "doc_id": doc_id, "rerank_model": rerank_model, "stub": stub}
    yield data

    try:
        Api(token).delete(f"/spaces/{sid}")
    except Exception:
        pass
    disable_user(uid)
    stub.close()


def _search(env, rerank_enabled: bool, use_cache: bool = False):
    payload = {"query": MARKER, "search_mode": "content_bm25", "top_k": 5,
               "use_cache": use_cache}
    if rerank_enabled:
        payload["rerank"] = {"enabled": True, "model": env["rerank_model"], "top_k": 3}
    r = Api(env["token"]).post(
        f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/search", json=payload)
    assert r.status_code == 200, f"检索失败：{r.status_code} {r.text[:300]}"
    return r.json().get("results") or []


def test_i5_rerank_empty_results_degrade_to_original(rerank_env):
    """rerank stub 返回 {"results": []}：检索仍返回原始结果 + warning 日志降级。"""
    env = rerank_env
    baseline = _search(env, rerank_enabled=False)
    assert baseline, "基线检索应命中"
    base_docs = [item.get("document_id") for item in baseline]
    assert env["doc_id"] in base_docs, "基线应命中上传文档"

    env["stub"].state.rerank_empty = True
    try:
        results = _search(env, rerank_enabled=True)
        assert results, "rerank 空结果必须降级保留原始结果，不得清空（审计 M-19）"
        assert [item.get("document_id") for item in results] == base_docs, \
            "降级应保留原始结果集与顺序"
        assert not any(item.get("reranked") for item in results), \
            "降级结果不应带 reranked 标记"
        assert log_contains("Rerank 重排序失败"), "后端日志应有 rerank 失败 warning"
    finally:
        env["stub"].state.rerank_empty = False


def test_i5_rerank_restored_reorders(rerank_env):
    """恢复真实重排（stub 倒序）：结果带 reranked 标记，排序被重排。"""
    env = rerank_env
    baseline = _search(env, rerank_enabled=False)
    assert len(baseline) >= 2, "至少 2 个结果才能验证重排"

    env["stub"].state.rerank_reverse = True
    try:
        results = _search(env, rerank_enabled=True)
        assert results, "重排后应仍有结果"
        assert len(results) == len(baseline), "重排不应增减结果数"
        # reranked 标记是引擎内部字段（响应 schema 剥离）——以排序翻转为准：
        # stub 倒序重排后首结果应与基线不同
        base_order = [item.get("chunk_id") for item in baseline]
        new_order = [item.get("chunk_id") for item in results]
        assert new_order != base_order, \
            f"倒序重排应改变结果顺序：base={base_order} new={new_order}"
        assert log_contains("Rerank 重排序完成"), "日志应有重排完成记录"
    finally:
        env["stub"].state.rerank_reverse = False
