"""I-8 文档守卫真实面（L2 集成）：三格式伪装解压炸弹经真实上传 API。

对应 docs/test-plan-audit-fixes-2026-12.md 第四节 I-8（审计 M-06）：
上传入口 <5s/条不挂死；拒收或解析终态 FAILED 文案含「解压炸弹」。
"""
from __future__ import annotations

import pytest

from tests.integration.guitest_common import (
    BOMB_8MB_NUL,
    CT_XML_DOCX,
    CT_XML_XLSX,
    SUFFIX,
    Api,
    StubUpstream,
    clear_rate_limit_keys,
    common_marks,
    create_kb,
    create_space,
    create_stub_embedding,
    disable_user,
    jwt_user_id,
    make_zip,
    register,
    trigger_parse,
    upload_file,
    wait_doc_terminal,
)

pytestmark = common_marks

BOMBS = [
    ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
     lambda: make_zip({"[Content_Types].xml": CT_XML_DOCX, "word/document.xml": b"<w/>"},
                      ("word/bomb.bin", BOMB_8MB_NUL))),
    ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
     lambda: make_zip({"[Content_Types].xml": CT_XML_XLSX, "xl/workbook.xml": b"<w/>"},
                      ("xl/bomb.bin", BOMB_8MB_NUL))),
    ("ofd", "application/ofd",
     lambda: make_zip({"OFD.xml": b"<OFD/>"}, ("bomb.bin", BOMB_8MB_NUL))),
]


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    clear_rate_limit_keys()
    yield
    clear_rate_limit_keys()


@pytest.fixture(scope="module")
def bomb_env():
    stub = StubUpstream()
    username = f"guitest_int_bomb_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), "注册失败"
    body = r.json()
    token = body["access_token"]
    uid = jwt_user_id(token)
    emb = create_stub_embedding(token, stub)
    sid = create_space(token, f"audit-l2-bomb-{SUFFIX}", emb)
    kbid = create_kb(token, sid, f"kb-bomb-{SUFFIX}")
    data = {"token": token, "uid": uid, "sid": sid, "kbid": kbid}
    yield data
    try:
        Api(token).delete(f"/spaces/{sid}")
    except Exception:
        pass
    disable_user(uid)
    stub.close()


def test_i8_three_disguised_zip_bombs_via_real_upload(bomb_env):
    """三格式伪装炸弹：上传 <5s/条；拒收或 FAILED 文案含「解压炸弹」。"""
    env = bomb_env
    api = Api(env["token"])
    doc_ids, kinds = [], []
    for kind, mime, build in BOMBS:
        payload = build()
        r, elapsed = upload_file(env["token"], env["sid"], env["kbid"],
                                 f"bomb-{kind}-{SUFFIX}.{kind}", payload, mime)
        assert elapsed < 5, f"{kind} 上传耗时 {elapsed:.2f}s（应 <5s 不挂死）"
        if r.status_code in (400, 401, 403, 422):
            assert "解压炸弹" in r.text, f"{kind} 上传拒收文案应含「解压炸弹」：{r.text[:200]}"
            continue
        assert r.status_code in (200, 201), f"{kind} 上传异常：{r.status_code} {r.text[:200]}"
        doc_id = r.json()["document_id"]
        assert doc_id, f"{kind} 未取得 document_id"
        doc_ids.append((kind, doc_id))

    if not doc_ids:
        return  # 全部在上传层拒收，断言已在循环内完成

    pr = trigger_parse(env["token"], env["sid"], env["kbid"], [d for _, d in doc_ids])
    assert pr.status_code == 202, f"批量触发解析失败：{pr.text[:200]}"
    for kind, doc_id in doc_ids:
        status, err = wait_doc_terminal(env["token"], env["sid"], env["kbid"], doc_id, 330)
        blob = err or ""
        assert status == 3, f"{kind} 炸弹应终态 FAILED（实际 status={status}）：{blob[:200]}"
        assert "解压炸弹" in blob, f"{kind} 失败文案应含「解压炸弹」：{blob[:300]}"
        api.delete(f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/documents/{doc_id}")
