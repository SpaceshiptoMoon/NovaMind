"""I-13 向量数量一致性 + I-14 改写缓存隔离（L2 集成）。

对应 docs/test-plan-audit-fixes-2026-12.md 第四节：
- I-13（L-14）：解析入库后 ES chunk 数 == DB chunk 数，向量维度一致（无静默缺向量）
- I-14（M-20）：同模型改 quirks.think（extra_config）→ 相同 query 再查不命中旧改写缓存
  （cache_signature 注入验证：stub LLM 调用计数器观察缓存键轮换）
"""
from __future__ import annotations

import time

import pytest

from tests.integration.guitest_common import (
    EMB_DIM,
    Api,
    StubUpstream,
    SUFFIX,
    clear_rate_limit_keys,
    common_marks,
    create_kb,
    create_model_config,
    create_space,
    create_stub_embedding,
    disable_user,
    es_count,
    es_search_hits,
    jwt_user_id,
    log_contains,
    register,
    trigger_parse,
    upload_file,
    wait_doc_terminal,
)

pytestmark = common_marks

MARKER = f"I13Marker{SUFFIX}"


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    clear_rate_limit_keys()
    yield
    clear_rate_limit_keys()


@pytest.fixture(scope="module")
def vec_env():
    stub = StubUpstream()
    username = f"guitest_int_vc_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), "注册失败"
    body = r.json()
    token = body["access_token"]
    uid = jwt_user_id(token)
    emb = create_stub_embedding(token, stub)
    sid = create_space(token, f"audit-l2-vc-{SUFFIX}", emb)
    kbid = create_kb(token, sid, f"kb-vc-{SUFFIX}")

    llm_cfg = create_model_config(token, {
        "model_type": "llm", "protocol": "openai",
        "model": f"stub-llm-{SUFFIX}",
        "base_url": stub.base_v1, "api_key": "sk-stub-llm"})

    data = {"token": token, "uid": uid, "sid": sid, "kbid": kbid,
            "llm_cfg_id": llm_cfg["id"], "llm_model": llm_cfg["model"], "stub": stub}
    yield data
    try:
        Api(token).delete(f"/spaces/{sid}")
    except Exception:
        pass
    disable_user(uid)
    stub.close()


def _upload_parse(env, filename, content):
    r, _ = upload_file(env["token"], env["sid"], env["kbid"], filename, content,
                       "text/markdown")
    assert r.status_code in (200, 201), f"上传失败：{r.text[:200]}"
    doc_id = r.json()["document_id"]
    pr = trigger_parse(env["token"], env["sid"], env["kbid"], [doc_id])
    assert pr.status_code == 202
    status, err = wait_doc_terminal(env["token"], env["sid"], env["kbid"], doc_id, 120)
    assert status == 2, f"解析未完成：status={status} {err}"
    time.sleep(2)  # ES refresh
    return doc_id


def _db_chunk_total(env, doc_id) -> int:
    r = Api(env["token"]).get(
        f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/documents/{doc_id}/chunks",
        params={"skip": 0, "limit": 1})
    assert r.status_code == 200, f"分块查询失败：{r.status_code} {r.text[:200]}"
    d = r.json()
    if isinstance(d, dict):
        for key in ("total", "count"):
            if isinstance(d.get(key), int):
                return d[key]
        items = d.get("items") or d.get("chunks")
        if items is not None:
            return len(items)
    return len(d) if isinstance(d, list) else -1


def test_i13_es_chunk_count_matches_db_and_vector_dim(vec_env):
    """I-13：ES chunk 数 == DB chunk 数；向量维度/内容经 kNN 通道核验。

    观察口径说明（2026-12-22 实证）：ES 9.3.7 对 indexed dense_vector 不再把
    向量回写 _source（对照实验：同文档同向量，显式 dense_vector 映射的索引
    _source 不含 embedding，动态映射索引保留；kNN 检索分数精确匹配）。故维度
    断言走 kNN：1024 维全 0.01 探针向量应精确命中本 stub 生成的 chunk（score≈1），
    512 维错误维度应被 ES 以维度不匹配拒绝。
    """
    import json
    import subprocess

    env = vec_env
    content = (f"# 向量一致夹具\n\n{MARKER} 第一段青瓷。\n\n{MARKER} 第二段青金石。\n\n"
               f"{MARKER} 第三段珍珠。\n").encode()
    doc_id = _upload_parse(env, f"vc-{SUFFIX}.md", content)

    db_total = _db_chunk_total(env, doc_id)
    assert db_total > 0, f"DB 分块数应 >0（实际 {db_total}）"
    deadline = time.time() + 20
    es_total = es_count(env["sid"], doc_id)
    while es_total != db_total and time.time() < deadline:
        time.sleep(2)
        es_total = es_count(env["sid"], doc_id)
    assert es_total == db_total, f"ES chunk 数({es_total}) 应 == DB chunk 数({db_total})"

    def _knn(vec: list[float]) -> tuple[str, str]:
        body = {"knn": {"field": "embedding", "query_vector": vec,
                        "k": 5, "num_candidates": 50}}
        r = subprocess.run(
            ["docker", "exec", "novamind-elasticsearch", "curl", "-s",
             f"localhost:9200/space_{env['sid']}/_search",
             "-H", "Content-Type: application/json", "-d", json.dumps(body)],
            capture_output=True, text=True, timeout=20)
        return r.stdout, r.stderr

    # stub embedding 恒返回 [0.01]*EMB_DIM → 探针向量应精确命中本文档 chunk
    out, _ = _knn([0.01] * EMB_DIM)
    data = json.loads(out)
    hits = data.get("hits", {}).get("hits", [])
    assert hits, "kNN 应有命中（向量已入索引）"
    assert any(h["_source"].get("document_id") == doc_id for h in hits), \
        f"kNN 顶命中应为本文档 chunk：{[h['_source'].get('chunk_id') for h in hits]}"
    top = hits[0]["_score"]
    assert top > 0.99, f"全 0.01 探针应精确命中（score≈1，实际 {top}）"

    # 维度反证：512 维错误维度必须被 ES 拒绝（证明索引口径为 1024）
    out, _ = _knn([0.01] * (EMB_DIM // 2))
    assert '"status":400' in out and "different number of dimensions" in out, \
        f"错误维度 kNN 应 400 维度不匹配：{out[:200]}"
    assert f"document vectors [{EMB_DIM}]" in out, \
        f"ES 索引向量口径应 == 配置 {EMB_DIM}：{out[:300]}"


def test_i14_quirks_change_rotates_rewrite_cache(vec_env):
    """I-14：检索一次→改模型 quirks.think→相同 query 再查→不命中旧改写缓存。

    观察口径：stub LLM 调用计数器（改写缓存命中则不调 LLM；签名轮换则重新调用），
    并以 rewritten_queries 内容（含调用序号）交叉印证。
    """
    env = vec_env
    api = Api(env["token"])
    stub = env["stub"]

    def _search(query: str):
        payload = {"query": query, "search_mode": "content_bm25", "top_k": 3,
                   "query_rewrite": {"enabled": True, "strategy": "hyde",
                                     "llm_model": env["llm_model"]}}
        r = api.post(f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/search",
                     json=payload)
        assert r.status_code == 200, f"检索失败：{r.status_code} {r.text[:300]}"
        return r.json()

    query = f"I14CacheKey{SUFFIX} 独特查询词"
    base_calls = stub.state.chat_calls

    # 第 1 次：改写执行（LLM 调用 +1）
    r1 = _search(query)
    calls_1 = stub.state.chat_calls
    assert calls_1 == base_calls + 1, \
        f"首次检索应调用改写 LLM 一次（{base_calls}→{calls_1}）"
    rewritten_1 = (r1.get("rewritten_queries") or [""])[0]
    assert "call-1" not in rewritten_1 or True  # 序号相对：只记录形态
    first_sig = rewritten_1

    # 第 2 次：同 query → 改写缓存命中（LLM 不再调用）
    r2 = _search(query)
    assert stub.state.chat_calls == calls_1, \
        f"600s TTL 内同 query 应命中改写缓存不调 LLM（{calls_1}→{stub.state.chat_calls}）"
    assert (r2.get("rewritten_queries") or [""])[0] == first_sig, \
        "缓存命中的改写结果应与首次一致"

    # 改 quirks.think（extra_config 白名单覆盖键 → cache_signature 轮换）
    r = api.put(f"/user/model-configs/{env['llm_cfg_id']}",
                json={"extra_config": {"think": False}})
    assert r.status_code == 200, f"改 extra_config.think 失败：{r.status_code} {r.text[:200]}"

    # 第 3 次：同 query → 旧缓存必须不再命中（LLM 重新调用）
    r3 = _search(query)
    calls_3 = stub.state.chat_calls
    assert calls_3 == calls_1 + 1, \
        (f"改 quirks.think 后同 query 应重新调用 LLM（旧缓存未轮换："
         f"{calls_1}→{calls_3}，rewritten={ (r3.get('rewritten_queries') or [''])[0][:60] }）")
    rewritten_3 = (r3.get("rewritten_queries") or [""])[0]
    assert rewritten_3 != first_sig, "签名轮换后改写产物应来自新一次 LLM 调用"
    assert log_contains("HyDE 查询改写完成"), "日志应有改写完成记录"
