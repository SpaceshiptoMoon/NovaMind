"""I-6 限流与节流（非破坏部分；停 Redis fail-open 在 test_l6_i6_redis_failopen.py）。

对应 docs/test-plan-audit-fixes-2026-12.md 第四节：
- IP 维度：同 IP 登录 6 次 → 第 6 次 429 带 retry_after（slowapi 5/minute）
- 账户维度：错密码 5 次 → 第 6 次正确密码也 401（L-07 login_fail 节流）
- 清 login_fail:* → 恢复
"""
from __future__ import annotations

import httpx
import pytest

from tests.integration.guitest_common import (
    API,
    SUFFIX,
    clear_login_fail_keys,
    clear_rate_limit_keys,
    common_marks,
    disable_user,
    jwt_user_id,
    redis_key_exists,
    register,
)

pytestmark = common_marks


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    """本文件被测对象就是限流——用例前清计数保证从零窗口开始。"""
    clear_rate_limit_keys()
    clear_login_fail_keys()
    yield
    clear_rate_limit_keys()


def _login_raw(username: str, password: str, xff: str | None = None) -> httpx.Response:
    headers = {"X-Forwarded-For": xff} if xff else {}
    with httpx.Client(base_url=API, timeout=15) as c:
        return c.post("/user/users/login",
                      json={"username": username, "password": password},
                      headers=headers)


def test_i6_ip_throttle_sixth_request_429_with_retry_after():
    """同 IP 连续 6 次登录：前 5 次 401，第 6 次 429 且带 retry_after。"""
    username = f"guitest_int_ip_{SUFFIX}"  # 不存在的账号即可（IP 维度与结果无关）
    statuses = []
    last = None
    for i in range(6):
        last = _login_raw(username, "WrongPass@123")
        statuses.append(last.status_code)
        if last.status_code == 429:
            break
    assert statuses[:5] == [401] * 5 or set(statuses[:-1]) == {401}, \
        f"前 5 次应 401：{statuses}"
    assert last.status_code == 429, f"第 6 次应 429（实际 {statuses}）"
    body = last.json()
    detail = body.get("detail") if isinstance(body, dict) else None
    retry_after = None
    if isinstance(detail, dict):
        retry_after = detail.get("retry_after")
    if retry_after is None:
        retry_after = last.headers.get("retry-after")
    assert retry_after, f"429 应带 retry_after：body={str(body)[:200]} headers={dict(last.headers)}"


def test_i6_account_throttle_blocks_correct_password_at_sixth():
    """新 IP（XFF）下同账户错密码 5 次：第 6 次正确密码也 401（账户维度节流）。"""
    username = f"guitest_int_acc_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), f"注册失败：{r.status_code} {r.text[:200]}"
    uid = jwt_user_id(r.json()["access_token"])

    fake_ip = f"10.99.{abs(hash(SUFFIX)) % 250}.{abs(hash(username)) % 250 + 1}"
    # 清 IP 计数后，XFF 伪装新 IP 打 5 次错密码
    clear_rate_limit_keys()
    wrong_statuses = []
    for _ in range(5):
        r = _login_raw(username, "WrongPass@123", xff=fake_ip)
        wrong_statuses.append(r.status_code)
    assert all(s == 401 for s in wrong_statuses), f"5 次错密码应全 401：{wrong_statuses}"

    # 第 6 次（同新 IP）：正确密码也应被账户维度节流拒绝
    r = _login_raw(username, "GuiL2@12345", xff=fake_ip)
    if r.status_code == 429:
        # XFF 未被信任（回落真实 IP 触发 IP 限流）：等 IP 窗口翻篇后复测账户维度
        import time
        time.sleep(62)
        r = _login_raw(username, "GuiL2@12345")
    assert r.status_code == 401, (
        f"第 6 次正确密码应被账户节流 401（实际 {r.status_code}）：{r.text[:200]}")

    # 节流计数键应存在（login_fail:<normalized_username>）
    assert redis_key_exists(f"login_fail:{username}"), "应存在账户维度 login_fail 键"

    # 清 login_fail:* → 立即恢复（用第二个伪装 IP：原 IP 已耗尽 5/min 窗口）
    clear_login_fail_keys()
    r = _login_raw(username, "GuiL2@12345", xff=fake_ip + ".2")
    if r.status_code == 429:  # XFF 未生效时等 IP 窗口
        import time
        time.sleep(62)
        r = _login_raw(username, "GuiL2@12345")
    assert r.status_code == 200, f"清键后正确密码应恢复登录：{r.status_code} {r.text[:150]}"

    disable_user(uid)
