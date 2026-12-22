"""I-11 ES 故障归因（L2/L6 破坏性，真实归因引擎 + ES 停机注入，正反两例）。

对应 docs/test-plan-audit-fixes-12.md 第四节 I-11（审计 N-13 三态归因）：
- 停 ES：API 级评测任务收敛且用例 error 明确（不假成功）；归因引擎对
  ES 探测三态 None 拒判 index_sync_missing，evidence 含「索引直查不可用」
- 恢复 ES（探活）：同一路径健康反例——ES 探测确认来源在索引时正常判
  embedding_gap（三态 True 生效，停机不是恒兜底）

运行前提：novamind-elasticsearch 运行中；本文件自负责恢复容器并探活。
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from tests.integration.guitest_common import (
    Api,
    StubUpstream,
    SUFFIX,
    clear_rate_limit_keys,
    common_marks,
    container_status,
    create_kb,
    create_model_config,
    create_space,
    create_stub_embedding,
    disable_user,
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
MARKER = f"I11Marker{SUFFIX}"


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    clear_rate_limit_keys()
    yield
    clear_rate_limit_keys()


@pytest.fixture(scope="module")
def eval_env():
    stub = StubUpstream()
    username = f"guitest_int_attr_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), "注册失败"
    body = r.json()
    token = body["access_token"]
    uid = jwt_user_id(token)
    emb = create_stub_embedding(token, stub)
    llm_cfg = create_model_config(token, {
        "model_type": "llm", "protocol": "openai",
        "model": f"stub-attr-llm-{SUFFIX}",
        "base_url": stub.base_v1, "api_key": "sk-attr"})
    sid = create_space(token, f"audit-l2-attr-{SUFFIX}", emb)
    kbid = create_kb(token, sid, f"kb-attr-{SUFFIX}")

    content = f"# 归因夹具\n\n{MARKER} 青花瓷是景德镇传统陶瓷。\n".encode()
    r, _ = upload_file(token, sid, kbid, f"attr-{SUFFIX}.md", content, "text/markdown")
    assert r.status_code in (200, 201), f"上传失败：{r.text[:200]}"
    doc_id = r.json()["document_id"]
    pr = trigger_parse(token, sid, kbid, [doc_id])
    assert pr.status_code == 202
    status, err = wait_doc_terminal(token, sid, kbid, doc_id, 120)
    assert status == 2, f"解析未完成：status={status} {err}"
    time.sleep(2)

    data = {"token": token, "uid": uid, "sid": sid, "kbid": kbid, "doc_id": doc_id,
            "llm_model": llm_cfg["model"], "emb_model": emb, "stub": stub}
    yield data
    try:
        Api(token).delete(f"/spaces/{sid}")
    except Exception:
        pass
    disable_user(uid)
    stub.close()


def _stop_es():
    subprocess.run(["docker", "stop", ES], capture_output=True, timeout=60)
    assert container_status(ES).startswith("exited"), "ES 应已停止"


def _start_es_and_wait() -> None:
    subprocess.run(["docker", "start", ES], capture_output=True, timeout=60)
    deadline = time.time() + 120
    while time.time() < deadline and not es_health():
        time.sleep(2)
    assert es_health(), "ES 重启后未恢复健康"
    time.sleep(3)


class _CleanMissReplay:
    """检索重放干净 miss 桩：模拟「重放已执行、无异常、零命中」前置态。

    归因三态判定（N-13）的被测对象是 L3 探针决策——ES 停机注入打真实
    es_client（count_document_chunks 抛错 → None → 拒判）；重放侧的干净
    miss 是触发该决策链的合法前置（ES 全停时 API 评测在重放处即 error，
    归因不会被触达，见本文件 test_i11_api_evaluation_error_not_fake_success）。
    """

    async def search(self, **kwargs) -> dict:
        return {"results": []}


def _run_attribution(env, es_client) -> dict:
    """驱动真实归因引擎的 miss 判定链（进程内集成：真实 analyzer + 真实 ES）。"""
    from novamind.features.evaluation.schemas.evaluation_schema import EvaluationConfig
    from novamind.features.evaluation.services.attribution_analyzer import (
        AttributionAnalyzer,
    )

    analyzer = AttributionAnalyzer(
        svc=_CleanMissReplay(), session=None, llm_client=None, es_client=es_client)
    test_set_obj = SimpleNamespace(space_id=env["sid"], kb_id=env["kbid"])
    config = EvaluationConfig(search_mode="content_bm25", top_k=5,
                              llm_model=env["llm_model"],
                              embedding_model=env["emb_model"],
                              enable_attribution=True, attribution_deep_check=False)
    result = asyncio.run(analyzer.diagnose_case(
        case_detail={"question": f"{MARKER} 瓷器产地是什么？",
                     "retrieval": {"hit": False}},
        raw_case={"expected_sources": [str(env["doc_id"])]},
        test_set_obj=test_set_obj, config=config, user_id=env["uid"]))
    return result or {}


def _real_es_client():
    """进程内直构真实 ElasticsearchClient（ClientFactory 须启动期装配，测试进程不可用）。"""
    from novamind.shared.storage.elasticsearch_client import ElasticsearchClient

    return ElasticsearchClient(hosts=["http://127.0.0.1:9200"])


def test_i11_es_down_attribution_refuses_index_sync_missing(eval_env):
    """停 ES：归因三态 None 生效——不判 index_sync_missing，evidence 含「索引直查不可用」。"""
    env = eval_env

    _stop_es()
    try:
        result = _run_attribution(env, _real_es_client())
    finally:
        _start_es_and_wait()

    assert result.get("category") == "source_missing", \
        f"ES 停机探测失败应落 S1 兜底（实际 {result}）"
    assert result.get("category") != "index_sync_missing", \
        f"ES 停机时不得判 index_sync_missing（N-13 三态 None）：{result}"
    assert "索引直查不可用" in (result.get("evidence") or ""), \
        f"evidence 应含「索引直查不可用」：{result}"
    assert result.get("confidence") == "medium", \
        f"探测失败证据不足应为 medium 置信（实际 {result.get('confidence')}）"


def test_i11_es_up_control_classifies_embedding_gap(eval_env):
    """健康反例：ES 恢复后同一路径探测确认来源在索引 → 正常判 embedding_gap。"""
    env = eval_env

    assert es_health(), "前置：ES 应已恢复"
    result = _run_attribution(env, _real_es_client())
    assert result.get("category") == "embedding_gap", \
        (f"ES 健康且来源在索引时应判 embedding_gap（三态 True 生效）：{result}")
    assert "已在索引" in (result.get("evidence") or ""), f"evidence 应说明在索引：{result}"


def test_i11_api_evaluation_with_es_down_errors_not_fake_success(eval_env):
    """API 级评测（ES 停机）：任务收敛、用例 error 明确，不产生假成功指标。"""
    env = eval_env
    api = Api(env["token"])
    cases = [{"question": f"{MARKER} 瓷器产地是什么？",
              "expected_answer": "景德镇",
              "expected_sources": [str(env["doc_id"])]}]
    r = api.post(
        f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/evaluation/test-sets/from-cases",
        json={"name": f"attr-ts-{SUFFIX}", "cases": cases})
    assert r.status_code in (200, 201), f"建测试集失败：{r.status_code} {r.text[:300]}"
    test_set_id = r.json()["test_set_id"]

    _stop_es()
    try:
        r = api.post(
            f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/evaluation/tasks",
            json={"name": f"attr-task-{SUFFIX}", "test_set_id": test_set_id,
                  "config": {"llm_model": env["llm_model"],
                             "embedding_model": env["emb_model"],
                             "enable_attribution": True}})
        assert r.status_code in (200, 201, 202), f"建评测任务失败：{r.text[:300]}"
        task_id = r.json()["task_id"]
        deadline = time.time() + 300
        task_status, detail_blob = None, ""
        while time.time() < deadline:
            t = api.get(
                f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/evaluation/tasks/{task_id}")
            if t.status_code == 200:
                d = t.json()
                task_status = (d.get("status") or "").lower()
                if task_status in ("completed", "failed", "cancelled", "done", "success"):
                    detail_blob = json.dumps(d, ensure_ascii=False)
                    break
            time.sleep(3)
        assert task_status in ("completed", "done", "success", "failed"), \
            f"评测任务应收敛终态（实际 {task_status}）"
        # 不假成功：ES 停机的用例必须带明确 error，不得伪装 0 分正常完成
        assert "Connection error" in detail_blob or "error" in detail_blob, \
            f"停机用例应带明确错误：{detail_blob[:300]}"
    finally:
        _start_es_and_wait()
