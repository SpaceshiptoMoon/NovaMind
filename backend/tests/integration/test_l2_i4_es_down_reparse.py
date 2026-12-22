"""I-4 ES 停机注入（L2/L6 破坏性，置于全部非破坏用例之后执行）。

对应 docs/test-plan-audit-fixes-2026-12.md 第四节 I-4（审计 N-07 delete-before-write）：
正常入库 → docker stop ES → 重解析 → 「索引前清理失败」中止（不半写）→
docker start ES → 旧 chunk 仍可检索 → 重解析成功且 chunk 数无翻倍。

运行前提：novamind-elasticsearch 运行中；本文件自负责恢复容器并探活。
"""
from __future__ import annotations

import subprocess
import time

import pytest

from tests.integration.guitest_common import (
    Api,
    StubUpstream,
    SUFFIX,
    clear_rate_limit_keys,
    common_marks,
    container_status,
    create_kb,
    create_space,
    create_stub_embedding,
    disable_user,
    es_count,
    es_health,
    jwt_user_id,
    register,
    trigger_parse,
    upload_file,
    wait_container_healthy,
    wait_doc_terminal,
)

pytestmark = common_marks

ES = "novamind-elasticsearch"
MARKER = f"I4Marker{SUFFIX}"


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    clear_rate_limit_keys()
    yield
    clear_rate_limit_keys()


@pytest.fixture(scope="module")
def es_env():
    stub = StubUpstream()
    username = f"guitest_int_es_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), "注册失败"
    body = r.json()
    token = body["access_token"]
    uid = jwt_user_id(token)
    emb = create_stub_embedding(token, stub)
    sid = create_space(token, f"audit-l2-es-{SUFFIX}", emb)
    kbid = create_kb(token, sid, f"kb-es-{SUFFIX}")
    data = {"token": token, "uid": uid, "sid": sid, "kbid": kbid, "stub": stub}
    yield data
    try:
        Api(token).delete(f"/spaces/{sid}")
    except Exception:
        pass
    disable_user(uid)
    stub.close()


def _upload_parse(env, filename, content, timeout=120):
    r, _ = upload_file(env["token"], env["sid"], env["kbid"], filename, content,
                       "text/markdown")
    assert r.status_code in (200, 201), f"上传失败：{r.text[:200]}"
    doc_id = r.json()["document_id"]
    pr = trigger_parse(env["token"], env["sid"], env["kbid"], [doc_id])
    assert pr.status_code == 202
    status, err = wait_doc_terminal(env["token"], env["sid"], env["kbid"], doc_id, timeout)
    assert status == 2, f"解析未完成：status={status} {err}"
    time.sleep(2)
    return doc_id


def test_i4_es_down_reparse_aborts_without_half_write(es_env):
    """停 ES 重解析：索引前清理失败中止；恢复后旧 chunk 完好可检索；重解析无翻倍。"""
    env = es_env
    content = f"# I4 夹具\n\n{MARKER} 青花瓷原始内容。\n".encode()
    doc_id = _upload_parse(env, f"i4-{SUFFIX}.md", content)

    pre_count = es_count(env["sid"], doc_id)
    assert pre_count > 0, f"前置失败：入库后 ES 应有 chunk（{pre_count}）"

    # ===== 停 ES =====
    subprocess.run(["docker", "stop", ES], capture_output=True, timeout=60)
    es_restored = False
    try:
        assert container_status(ES).startswith("exited"), "ES 应已停止"

        # 重解析（COMPLETED → REPROCESS 路径）
        pr = trigger_parse(env["token"], env["sid"], env["kbid"], [doc_id])
        assert pr.status_code == 202, f"重解析触发失败：{pr.text[:200]}"
        status, err = wait_doc_terminal(env["token"], env["sid"], env["kbid"],
                                        doc_id, 330)
        blob = err or ""
        # 中止且不半写：终态 FAILED，文案含清理失败语义。
        # 实证：REPROCESS 路径在进管道前先做旧分块清理，停机时该步即中止，
        # 文案为「重处理前清理旧 ES 分块失败」；管道内 delete-before-write 的
        # 「索引前清理旧分块失败」仅在清理通过后才触达（N-07 双保险的第二道）。
        assert status == 3, f"停机重解析应中止 FAILED（实际 status={status}）：{blob[:200]}"
        assert "清理" in blob and "失败" in blob, \
            f"失败文案应含清理失败语义：{blob[:300]}"
    finally:
        # ===== 恢复 ES 并探活（本文件自负责） =====
        subprocess.run(["docker", "start", ES], capture_output=True, timeout=60)
        deadline = time.time() + 120
        while time.time() < deadline and not es_health():
            time.sleep(2)
        es_restored = es_health()
        assert es_restored, "ES 重启后未恢复健康"
        time.sleep(3)  # 后端 ES 连接池收敛

    # 不半写：恢复后 ES chunk 数与停机前一致（未误清、未写入半份）
    post_count = es_count(env["sid"], doc_id)
    assert post_count == pre_count, \
        f"中止不应动 ES 旧 chunk（前 {pre_count} / 后 {post_count}）"

    # 旧 chunk 仍可检索
    results = []
    for _ in range(3):
        r = Api(env["token"]).post(
            f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/search",
            json={"query": MARKER, "search_mode": "content_bm25", "top_k": 5})
        if r.status_code == 200:
            results = r.json().get("results") or []
            if any(item.get("document_id") == doc_id for item in results):
                break
        time.sleep(2)
    assert any(item.get("document_id") == doc_id and MARKER in (item.get("content") or "")
               for item in results), "恢复后旧 chunk 应仍可检索"

    # 恢复后重解析成功且 chunk 数无翻倍
    pr = trigger_parse(env["token"], env["sid"], env["kbid"], [doc_id])
    assert pr.status_code == 202
    status, err = wait_doc_terminal(env["token"], env["sid"], env["kbid"], doc_id, 180)
    assert status == 2, f"恢复后重解析应成功（实际 status={status}）：{err}"
    final_count = es_count(env["sid"], doc_id)
    assert final_count == pre_count, \
        f"重解析成功后 chunk 数不应翻倍（前 {pre_count} / 后 {final_count}）"
