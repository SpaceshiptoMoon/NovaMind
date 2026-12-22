"""I-2 播放票据全链 + P-2 并发票据签发（L2/L6 集成）。

对应 docs/test-plan-audit-fixes-2026-12.md 第四/八节：
- I-2：上传 mp4→签发 200→stream ?ticket= 2xx→同票据二次 Range 复用→
  伪造/绑定不一致 401→无票据回落 ?token= 通
- P-2：50 并发 playback-ticket→全 200 互异、Redis 键数=50、无串绑定
"""
from __future__ import annotations

import pytest

from tests.integration.guitest_common import (
    API,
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
    jwt_user_id,
    redis_cli,
    register,
)

pytestmark = common_marks


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    clear_rate_limit_keys()
    yield
    clear_rate_limit_keys()


@pytest.fixture(scope="module")
def video_env():
    """主账号 + stub embedding + 文本/视频混合空间 + video KB + 已上传 mp4 两枚。"""
    username = f"guitest_int_pb_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), f"注册失败：{r.status_code} {r.text[:200]}"
    body = r.json()
    token = body["access_token"]
    uid = jwt_user_id(token)
    api = Api(token)

    stub = StubUpstream()
    emb_name = create_stub_embedding(token, stub)
    sid = create_space(token, f"audit-l2-pb-{SUFFIX}", emb_name)
    kbid = create_kb(token, sid, f"kb-video-{SUFFIX}",
                     {"space_type": ["text", "video"]})

    doc_ids = []
    for i in range(2):
        # 尾部加异质字节：绕过同内容去重（I-2 需要两枚独立文档验证绑定隔离）
        payload = MINIMAL_MP4 + bytes([i])
        r = api.request(
            "POST", f"/spaces/{sid}/knowledge-bases/{kbid}/documents",
            files={"files": (f"clip{i}-{SUFFIX}.mp4", payload, "video/mp4")})
        assert r.status_code in (200, 201), f"mp4 上传失败：{r.text[:200]}"
        doc_ids.append(r.json()["document_id"])

    data = {"token": token, "uid": uid, "sid": sid, "kbid": kbid,
            "doc_a": doc_ids[0], "doc_b": doc_ids[1]}
    yield data

    try:
        Api(token).delete(f"/spaces/{sid}")
    except Exception:
        pass
    disable_user(uid)
    stub.close()


def _ticket_url(env, doc_id):
    return f"/spaces/{env['sid']}/knowledge-bases/{env['kbid']}/documents/{doc_id}"


def test_i2_ticket_issue_stream_and_reuse(video_env):
    """签发 200→stream ?ticket= 2xx→同票据二次 Range 复用（TTL 内 seek 语义）。"""
    env = video_env
    api = Api(env["token"])
    r = api.post(_ticket_url(env, env["doc_a"]) + "/playback-ticket")
    assert r.status_code == 200, f"签发票据失败：{r.status_code} {r.text[:200]}"
    ticket = r.json()["ticket"]
    assert r.json().get("expires_in") == 120, f"票据 TTL 应 120s：{r.json().get('expires_in')}"

    import httpx
    with httpx.Client(base_url=API, timeout=30) as c:
        r1 = c.get(_ticket_url(env, env["doc_a"]) + "/stream", params={"ticket": ticket})
        assert r1.status_code in (200, 206), f"有效票据 stream 应 2xx：{r1.status_code}"
        # 同票据二次 Range 子请求复用（<video> 拖动进度条语义）
        r2 = c.get(_ticket_url(env, env["doc_a"]) + "/stream",
                   params={"ticket": ticket}, headers={"Range": "bytes=0-15"})
        assert r2.status_code in (200, 206), f"同票据二次 Range 应复用放行：{r2.status_code}"
        assert r2.headers.get("accept-ranges") == "bytes", "应带 Accept-Ranges"


def test_i2_forged_and_mismatched_ticket_rejected(video_env):
    """伪造票据 401；他文档票据打到本文档（绑定不一致）401。"""
    import httpx
    env = video_env
    api = Api(env["token"])
    r = api.post(_ticket_url(env, env["doc_a"]) + "/playback-ticket")
    ticket_a = r.json()["ticket"]
    r = api.post(_ticket_url(env, env["doc_b"]) + "/playback-ticket")
    ticket_b = r.json()["ticket"]

    with httpx.Client(base_url=API, timeout=30) as c:
        # 伪造（不存在的票据值）
        r = c.get(_ticket_url(env, env["doc_a"]) + "/stream",
                  params={"ticket": "forged-" + "x" * 40})
        assert r.status_code == 401, f"伪造票据应 401：{r.status_code}"
        # 绑定不一致：doc_b 的票据打 doc_a 的 stream
        r = c.get(_ticket_url(env, env["doc_a"]) + "/stream", params={"ticket": ticket_b})
        assert r.status_code == 401, f"绑定不一致票据应 401：{r.status_code} {r.text[:150]}"
        # 反向同样拒绝
        r = c.get(_ticket_url(env, env["doc_b"]) + "/stream", params={"ticket": ticket_a})
        assert r.status_code == 401, "反向绑定不一致也应 401"


def test_i2_token_query_fallback(video_env):
    """无票据回落 ?token= 查询串通（媒体标签过渡兼容）。"""
    import httpx
    env = video_env
    with httpx.Client(base_url=API, timeout=30) as c:
        r = c.get(_ticket_url(env, env["doc_a"]) + "/stream",
                  params={"token": env["token"]})
        assert r.status_code in (200, 206), f"?token= 回落应通：{r.status_code} {r.text[:150]}"
        # 无任何凭证 → 401
        r = c.get(_ticket_url(env, env["doc_a"]) + "/stream")
        assert r.status_code == 401, f"无凭证 stream 应 401：{r.status_code}"


def test_p2_concurrent_ticket_issuance_isolated(video_env):
    """P-2：50 并发签发→全 200 互异、Redis 键数=50、绑定值无串。"""
    import json

    from concurrent.futures import ThreadPoolExecutor

    env = video_env
    api = Api(env["token"])

    def _issue(_: int):
        r = api.post(_ticket_url(env, env["doc_a"]) + "/playback-ticket")
        return r.status_code, (r.json().get("ticket") if r.status_code == 200 else None)

    with ThreadPoolExecutor(max_workers=50) as pool:
        results = list(pool.map(_issue, range(50)))

    statuses = [s for s, _ in results]
    tickets = [t for _, t in results]
    assert all(s == 200 for s in statuses), f"并发签发应全 200：{set(statuses)}"
    assert len(set(tickets)) == 50, f"票据应互异：{len(set(tickets))}/50"

    # Redis 键数 = 50 且绑定值正确（user:doc 无串绑定）
    expected = f"{env['uid']}:{env['doc_a']}"
    wrong_binding = []
    found = 0
    for t in tickets:
        r = redis_cli("GET", f"playback_ticket:{t}")
        val = r.stdout.strip().strip('"')
        if val == expected:
            found += 1
        else:
            wrong_binding.append((t[:8], val))
    assert found == 50, f"Redis 票据键绑定应全为 {expected}：串绑定 {wrong_binding[:5]}"

    # 清理票据键
    for t in tickets:
        redis_cli("DEL", f"playback_ticket:{t}")
    _ = json
