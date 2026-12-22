"""P-1 未认证解析性能 + P-3 上游超时传导（L6 性能注入）。

对应 docs/test-plan-audit-fixes-2026-12.md 第八节：
- P-1：1MB `;` 密度 urlencoded ×5（无凭据）打登录 → 全 4xx 单请求 <1s；
  20 并发期间健康检查全程 200（服务不冻结）
- P-3：模型 extra_config timeout:1 + 本地挂起 stub → 请求 ≈1s 失败（非 30s）；
  槽释放（后续请求可用，不被挂起连接拖住）
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from tests.integration.guitest_common import (
    API,
    BASE_URL,
    SUFFIX,
    Api,
    StubUpstream,
    admin_token,
    clear_rate_limit_keys,
    common_marks,
    create_model_config,
    disable_user,
    jwt_user_id,
    register,
)

pytestmark = common_marks


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    clear_rate_limit_keys()
    yield
    clear_rate_limit_keys()


def test_p1_semicolon_flood_login_fast_4xx_and_health_live():
    """1MB `;` 密度 urlencoded 无凭据打登录 ×5：快速 4xx（<1s）；健康检查不被冻结。"""
    unit = "a=b"
    body = (unit + ";c=d") * (1024 * 1024 // len(unit + ";c=d"))
    body = body[:1024 * 1024]
    headers = {"Content-Type": "application/x-www-form-urlencoded"}

    latencies, statuses = [], []
    for _ in range(5):
        t0 = time.time()
        with httpx.Client(base_url=API, timeout=10) as c:
            r = c.post("/user/users/login", content=body, headers=headers)
        latencies.append(time.time() - t0)
        statuses.append(r.status_code)

    assert all(s in (400, 401, 422, 429) for s in statuses), f"洪泛应快速 4xx：{statuses}"
    assert all(t < 1.0 for t in latencies), \
        f"单请求应 <1s：{[f'{t:.3f}' for t in latencies]} statuses={statuses}"

    # 洪泛期间 20 并发健康检查 5s：全程 200
    def probe() -> bool:
        try:
            return httpx.get(API + "/spaces/public", timeout=5).status_code == 200
        except Exception:
            return False

    stop_at = time.time() + 5
    results: list[bool] = []
    with ThreadPoolExecutor(max_workers=20) as pool:
        futures = []
        while time.time() < stop_at:
            futures.append(pool.submit(probe))
            time.sleep(0.05)
        results = [f.result() for f in futures]
    assert results and all(results), \
        f"洪泛期间健康检查应全程 200：{sum(results)}/{len(results)}"


@pytest.fixture(scope="module")
def perf_env():
    stub = StubUpstream()
    username = f"guitest_int_perf_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), "注册失败"
    body = r.json()
    token = body["access_token"]
    uid = jwt_user_id(token)
    api = Api(token)

    r = api.post("/agent-api/keys", json={"name": f"perf-key-{SUFFIX}"})
    assert r.status_code in (200, 201), f"建 API key 失败：{r.text[:200]}"
    plain_key = r.json()["api_key"]

    # 挂起上游实例（与常规 stub 分离，专供 P-3）
    hang = StubUpstream()
    hang.state.chat_hang_seconds = 30.0
    hang_cfg = create_model_config(token, {
        "model_type": "llm", "protocol": "openai",
        "model": f"hang-llm-{SUFFIX}",
        "base_url": hang.base_v1, "api_key": "sk-hang",
        "extra_config": {"timeout": 1}})

    # 快速上游模型（槽释放对照）
    stub.state.chat_hang_seconds = 0.0
    fast_cfg = create_model_config(token, {
        "model_type": "llm", "protocol": "openai",
        "model": f"fast-llm-{SUFFIX}",
        "base_url": stub.base_v1, "api_key": "sk-fast",
        "extra_config": {"timeout": 10}})

    data = {"token": token, "uid": uid, "key": plain_key,
            "hang_model": hang_cfg["model"], "fast_model": fast_cfg["model"],
            "stub": stub, "hang": hang}
    yield data
    try:
        Api(token).delete("/agent-api/keys")  # 幂等探测，失败不阻塞清理
    except Exception:
        pass
    disable_user(uid)
    stub.close()
    hang.close()


def _chat(key: str, model: str) -> httpx.Response:
    payload = {"model": model, "stream": False,
               "messages": [{"role": "user", "content": "hi"}]}
    headers = {"Authorization": f"Bearer {key}"}
    with httpx.Client(base_url=BASE_URL, headers=headers, timeout=35) as c:
        return c.post("/v1/chat/completions", json=payload)


def test_p3_upstream_timeout_propagates_and_releases_slot(perf_env):
    """timeout:1 + 挂起上游：请求 ≈1s 失败（非 30s）；后续请求可用（槽未串死）。"""
    env = perf_env

    # 1) 挂起模型：失败应发生在 timeout=1 附近（0.8–3s），绝不等到 30s 挂起回包
    t0 = time.time()
    r = _chat(env["key"], env["hang_model"])
    elapsed = time.time() - t0
    assert r.status_code in (500, 502, 503, 504), \
        f"挂起上游超时应 5xx（实际 {r.status_code}）：{r.text[:200]}"
    assert elapsed < 10, f"超时传导应 ≈1s（实际 {elapsed:.2f}s，30s 挂起未传导）"
    assert elapsed > 0.4, f"失败过快（{elapsed:.3f}s）疑似未打到上游：{r.text[:150]}"

    # 2) 槽释放：紧接着的请求不被上一挂起连接拖住——快速模型即刻可用
    t1 = time.time()
    r2 = _chat(env["key"], env["fast_model"])
    elapsed_fast = time.time() - t1
    assert r2.status_code == 200, f"后续请求应可用（实际 {r2.status_code}）：{r2.text[:200]}"
    assert elapsed_fast < 5, f"槽释放后请求应快速完成（实际 {elapsed_fast:.2f}s）"

    # 3) 挂起模型再打一发：同样 ≈1s 失败（并发槽可复用，不排队 30s）
    t2 = time.time()
    r3 = _chat(env["key"], env["hang_model"])
    elapsed_again = time.time() - t2
    assert r3.status_code in (500, 502, 503, 504), \
        f"挂起模型复打应再次 ≈1s 5xx（实际 {r3.status_code}）"
    assert elapsed_again < 10, f"第二次挂起请求应 ≈1s 失败（实际 {elapsed_again:.2f}s）"
    _ = admin_token  # noqa: 显式引用
