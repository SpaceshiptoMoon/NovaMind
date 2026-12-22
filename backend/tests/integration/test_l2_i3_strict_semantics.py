"""I-3 解析严格语义两例（L2 集成）：终态 FAILED 文案终判 + 不重试白烧。

对应 docs/test-plan-audit-fixes-2026-12.md 第四节：
- ①视频启用旁白转写不配 ASR → FAILED 文案含「未配置 ASR 模型」
- ②空间不绑 Embedding 上传 txt → FAILED 文案含「未绑定 Embedding 模型」
- 两例核验任务行无重试白烧（PermanentProcessingError 终判：单任务行、FAILED）
"""
from __future__ import annotations

import pytest

from tests.integration.guitest_common import (
    Api,
    MINIMAL_MP4,
    StubUpstream,
    SUFFIX,
    clear_rate_limit_keys,
    common_marks,
    create_kb,
    create_space,
    create_stub_embedding,
    disable_user,
    doc_task_rows,
    jwt_user_id,
    register,
    trigger_parse,
    upload_file,
    wait_doc_terminal,
)

pytestmark = common_marks

POLL_TIMEOUT = 180


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    clear_rate_limit_keys()
    yield
    clear_rate_limit_keys()


def test_i3_video_narration_without_asr_fails_permanent():
    """视频启用旁白不配 ASR：终态 FAILED 文案含「未配置 ASR 模型」，任务行不重试。"""
    stub = StubUpstream()
    username = f"guitest_int_i3a_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), "注册失败"
    body = r.json()
    token = body["access_token"]
    uid = jwt_user_id(token)

    emb = create_stub_embedding(token, stub)
    sid = create_space(token, f"audit-l2-i3a-{SUFFIX}", emb)
    kbid = create_kb(token, sid, f"kb-video-i3a-{SUFFIX}", {
        "space_type": ["text", "video"],
        "parsing": {"video": {"transcribe_audio": True,
                              "vlm_description_enabled": False}},
    })

    r, elapsed = upload_file(token, sid, kbid, f"clip-i3a-{SUFFIX}.mp4",
                             MINIMAL_MP4, "video/mp4")
    assert r.status_code in (200, 201), f"上传失败：{r.text[:200]}"
    doc_id = r.json()["document_id"]
    pr = trigger_parse(token, sid, kbid, [doc_id])
    assert pr.status_code == 202, f"触发解析失败：{pr.text[:200]}"

    status, err = wait_doc_terminal(token, sid, kbid, doc_id, POLL_TIMEOUT)
    assert status == 3, f"应终态 FAILED（实际 status={status}）：{err}"
    blob = err or ""
    assert "未配置 ASR 模型" in blob, f"失败文案应含「未配置 ASR 模型」：{blob[:300]}"

    # 不重试白烧：PermanentProcessingError 应终判——任务行仅 1 条且无链式重试
    rows = doc_task_rows(token, sid, kbid, doc_id)
    assert len(rows) == 1, f"永久失败不应产生重试任务行（实际 {len(rows)} 条）"

    Api(token).delete(f"/spaces/{sid}")
    disable_user(uid)


def test_i3_space_without_embedding_fails_permanent():
    """空间不绑 Embedding 上传 txt：终态 FAILED 文案含「未绑定 Embedding 模型」。

    构造方式：创建期严格模式强制绑定（入口 400），故经持久层直改
    （MySQL JSON_REMOVE spaces.config.embedding + DEL Redis space:{id}）
    制造绑定缺失态——这正是解析期严格守卫防御的配置漂移场景。
    """
    import subprocess

    stub = StubUpstream()
    username = f"guitest_int_i3b_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), "注册失败"
    body = r.json()
    token = body["access_token"]
    uid = jwt_user_id(token)

    emb = create_stub_embedding(token, stub)
    sid = create_space(token, f"audit-l2-i3b-{SUFFIX}", emb)
    kbid = create_kb(token, sid, f"kb-text-i3b-{SUFFIX}")

    content = f"严格语义夹具 标记{SUFFIX}\n\n正文段落。\n".encode()
    r, _ = upload_file(token, sid, kbid, f"note-i3b-{SUFFIX}.txt", content, "text/plain")
    assert r.status_code in (200, 201), f"上传失败：{r.text[:200]}"
    doc_id = r.json()["document_id"]

    # 持久层制造绑定缺失：MySQL 去掉 spaces.config.embedding + 清 Redis 空间缓存
    mysql = ["docker", "exec", "novamind-mysql", "sh", "-c"]
    rm_cmd = (f'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" novamind_db -e '
              f'"UPDATE knowledge_spaces SET config = JSON_REMOVE(config, \'$.embedding\') '
              f"WHERE id = {sid}\"")
    rr = subprocess.run(mysql + [rm_cmd], capture_output=True, text=True, timeout=20)
    assert rr.returncode == 0, f"DB 解绑失败：{rr.stderr[:200]}"
    from tests.integration.guitest_common import redis_cli
    redis_cli("DEL", f"space:{sid}")

    pr = trigger_parse(token, sid, kbid, [doc_id])
    assert pr.status_code == 202, f"触发解析失败：{pr.text[:200]}"

    status, err = wait_doc_terminal(token, sid, kbid, doc_id, POLL_TIMEOUT)
    assert status == 3, f"应终态 FAILED（实际 status={status}）：{err}"
    blob = err or ""
    assert "未绑定 Embedding 模型" in blob, f"失败文案应含「未绑定 Embedding 模型」：{blob[:300]}"

    rows = doc_task_rows(token, sid, kbid, doc_id)
    assert len(rows) == 1, f"永久失败不应产生重试任务行（实际 {len(rows)} 条）"

    Api(token).delete(f"/spaces/{sid}")
    disable_user(uid)
    stub.close()
