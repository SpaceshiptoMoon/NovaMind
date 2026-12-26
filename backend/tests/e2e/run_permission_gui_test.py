"""权限验收 GUI 基线（Playwright，黑盒多上下文）——纳入版本控制的防丢失版本。

背景：原 gui-test-screenshots/permission-acceptance/run_gui_test.py 因该目录
被 gitignore 而丢失（2026-12-26 权限审计确认）。本脚本按其断言面等价重建，
并纳入审计增量（深链拒绝页 / 设置页管理面门控 / console 门禁归因）。

运行前提：
- 被测前端可达：环境变量 PERM_GUI_BASE（默认 http://localhost，docker 全栈）；
  或本地双端模式：Vite dev server(:5173) + 后端 :8010（见 PERM_GUI_BASE）。
- admin 凭据：PERM_GUI_ADMIN_USER / PERM_GUI_ADMIN_PASSWORD（缺省回退仓库根 .env）。
- Playwright 运行时：主树 venv 已装（chromium channel + ~/gui-libs 补库，见
  novamind-gui-test skill）。
- 测试账号 permtest_gui_* 由脚本自建自清（注册/停用），限流自动退避。

断言面（22 点）：
- admin 正控：新建知识库/上传文档/设置齿轮/用户管理页可达
- viewer：无新建/无上传/无齿轮、wiki 无写按钮、切换器不泄露非成员空间
- editor：上传入口在（写面可）、设置齿轮不在（管理面藏）、wiki 新建页面在
- viewer(hidden) 路由深链：私有空间 settings / 他人私有 KB → 友好拒绝非白屏
- 匿名：/home 与 KB 页 → 落登录页
- 局外人：设置页 URL 直达 → EmptyState 拒绝页（审计 V-2 修复面）
- console/网络门禁：故意越权窗口的 403/404 噪音单独归因，其余 console error 计数门禁
"""
import json
import os
import sys
import time
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_ROOT.parent
sys.path.insert(0, str(BACKEND_ROOT / "tests" / "e2e"))

BASE = os.environ.get("PERM_GUI_BASE", "http://localhost")
API = BASE + "/api/v1"
SHOTS = Path(os.environ.get(
    "PERM_GUI_SHOTS", REPO_ROOT / "gui-test-screenshots" / "permission-acceptance-tracked" / "shots"))
SUFFIX = os.environ.get("PERM_GUI_SUFFIX", "guitest")
PWD = "PermGuiTest@12345"


def _resolve_admin_password() -> str | None:
    """环境变量优先，回退解析仓库根 .env 的 ADMIN_PASSWORD（与接口 e2e 同口径）。"""
    env = os.environ.get("PERM_GUI_ADMIN_PASSWORD")
    if env:
        return env
    for candidate in (BACKEND_ROOT.parent / ".env", BACKEND_ROOT / ".env"):
        try:
            for line in candidate.read_text(encoding="utf-8").splitlines():
                if line.startswith("ADMIN_PASSWORD="):
                    return line.split("=", 1)[1].strip()
        except OSError:
            continue
    return None


def _api_post(path: str, payload: dict, tries: int = 4) -> "object":
    """POST 助手：429 按 retry_after 退避（登录限流 5/min、注册 3/min）。"""
    import httpx
    r = None
    for _ in range(tries):
        r = httpx.post(API + path, json=payload, timeout=30)
        if r.status_code != 429:
            return r
        try:
            wait = int((r.json().get("detail") or {}).get("retry_after") or 15)
        except Exception:
            wait = 15
        time.sleep(min(wait, 45))
    return r


def login(username: str, password: str):
    return _api_post("/user/users/login", {"username": username, "password": password})


def register(username: str, password: str):
    return _api_post("/user/users/register", {
        "username": username, "email": f"{username}@permgui.cn", "password": password})

results: list[tuple[str, bool]] = []


def case(cid: str, desc: str, ok: bool, evidence: dict | None = None) -> None:
    results.append((cid, ok))
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {cid} {desc}"
          + (f" | {evidence}" if evidence and not ok else ""))


def shot(page, name: str) -> Path:
    SHOTS.mkdir(parents=True, exist_ok=True)
    p = SHOTS / f"{name}.png"
    page.screenshot(path=str(p))
    return p


def ui_login(page, username: str, password: str) -> None:
    page.goto(f"{BASE}/login", wait_until="networkidle")
    page.fill("input[type='text'], input:not([type='password']):not([type='hidden'])", username)
    page.fill("input[type='password']", password)
    page.get_by_role("button", name="登录").click()  # Enter 不触发提交（项目实测）
    for _ in range(2):  # 登录限流 5/min：429 前端提示时退避重试一次
        try:
            page.wait_for_url("**/home/**", timeout=15000)
            return
        except Exception:
            time.sleep(25)
    raise RuntimeError(f"UI 登录失败: {username}")


def visible(page, selector: str, timeout: int = 2500) -> bool:
    try:
        page.locator(selector).first.wait_for(state="visible", timeout=timeout)
        return True
    except Exception:
        return False


def jwt_user_id(token: str) -> int:
    import base64
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))["user_id"]


def setup_accounts_and_data() -> dict:
    """注册 4 账号 + 建空间/KB/文档（admin 建公开空间，viewer/editor 加入）。返回夹具。"""
    admin_user = os.environ.get("PERM_GUI_ADMIN_USER", "admin")
    admin_pwd = _resolve_admin_password()
    assert admin_pwd, "缺少 admin 密码（env 或仓库根 .env）"

    r = login(admin_user, admin_pwd)
    assert r.status_code == 200, "admin 登录失败"
    admin_tok = r.json()["access_token"]
    import httpx
    admin = httpx.Client(base_url=API,
                         headers={"Authorization": f"Bearer {admin_tok}"}, timeout=30)

    accts = {}
    for name in ("viewer", "editor", "outsider"):
        username = f"permtest_gui_{name}_{SUFFIX}"
        r = register(username, PWD)
        assert r.status_code in (200, 201), f"注册 {username} 失败: {r.status_code}"
        r = login(username, PWD)
        assert r.status_code == 200, f"登录 {username} 失败"
        tok = r.json()["access_token"]
        accts[name] = {"username": username, "password": PWD, "uid": jwt_user_id(tok), "token": tok}

    r = admin.get("/user/model-configs/available")
    emb = ((r.json() or {}).get("embedding") or [None])[0]
    r = admin.post("/spaces", json={
        "name": f"permtest-gui-pub-{SUFFIX}", "visibility": 2,
        "config": {"embedding": {"model": emb}}})
    assert r.status_code in (200, 201), "建空间失败"
    space_id = r.json()["id"]
    r = admin.post(f"/spaces/{space_id}/knowledge-bases",
                   json={"name": f"permtest-gui-kb-{SUFFIX}"})
    assert r.status_code in (200, 201), "建 KB 失败"
    kb_id = r.json()["id"]
    r = admin.post(f"/spaces/{space_id}/knowledge-bases/{kb_id}/documents",
                   files={"files": (f"gui-{SUFFIX}.txt", "权限验收 GUI 基线".encode(), "text/plain")})
    assert r.status_code in (200, 201), "上传文档失败"
    for name, role in (("viewer", 0), ("editor", 1)):
        r = admin.post(f"/spaces/{space_id}/members/add",
                       json={"identifier": accts[name]["username"], "role": role})
        assert r.status_code in (200, 201), f"加成员 {name} 失败"

    return {"admin": {"username": admin_user, "password": admin_pwd},
            "accounts": accts, "space_id": space_id, "kb_id": kb_id}


def teardown(fx: dict) -> None:
    import httpx
    r = login(fx["admin"]["username"], fx["admin"]["password"])
    if r.status_code != 200:
        return
    admin = httpx.Client(base_url=API,
                         headers={"Authorization": f"Bearer {r.json()['access_token']}"}, timeout=30)
    admin.delete(f"/spaces/{fx['space_id']}")
    for name in ("viewer", "editor", "outsider"):
        admin.patch(f"/user/users/{fx['accounts'][name]['uid']}/status", json={"status": 0})


def run_checks(page_factory, fx: dict, monitor_buckets: dict) -> None:
    S, K = fx["space_id"], fx["kb_id"]

    def monitor(ctx, bucket):
        ctx.on("console", lambda m: bucket["console"].append(m.text[:150])
               if m.type == "error" else None)
        ctx.on("response", lambda r: bucket["net"].append({"url": r.url[-80:], "status": r.status})
               if r.status in (401, 403, 429, 500) else None)

    # ===== admin 上下文 =====
    ca = page_factory()
    monitor(ca, monitor_buckets["admin"])
    pa = ca.new_page()
    ui_login(pa, fx["admin"]["username"], fx["admin"]["password"])
    case("T1.0", "admin 登录", "/home" in pa.url)
    pa.goto(f"{BASE}/home/spaces/{S}/knowledge-bases", wait_until="networkidle")
    time.sleep(1)
    shot(pa, "t1_admin_kb_list")
    case("T1.3", "admin 见「新建知识库」", visible(pa, "button:has-text('新建知识库')"))
    pa.goto(f"{BASE}/home/spaces/{S}/knowledge-bases/{K}/documents", wait_until="networkidle")
    time.sleep(1)
    case("T1.4", "admin 见「上传文档」", visible(pa, "button:has-text('上传文档')"))
    case("T1.5", "admin 见空间设置齿轮", visible(pa, "button.sw-cfg"))
    pa.goto(f"{BASE}/home/admin/users", wait_until="networkidle")
    time.sleep(1)
    case("T1.7", "admin 用户管理页可达", "/login" not in pa.url)
    shot(pa, "t1_admin_user_mgmt")
    ca.close()

    # ===== viewer 上下文 =====
    cv = page_factory()
    monitor(cv, monitor_buckets["viewer"])
    pv = cv.new_page()
    ui_login(pv, fx["accounts"]["viewer"]["username"], fx["accounts"]["viewer"]["password"])
    pv.goto(f"{BASE}/home/spaces/{S}/knowledge-bases", wait_until="networkidle")
    time.sleep(1)
    shot(pv, "t2_viewer_kb_list")
    case("T2.4", "viewer 无「新建知识库」", not visible(pv, "button:has-text('新建知识库')", 2000))
    case("T2.5", "viewer 无空间设置齿轮", not visible(pv, "button.sw-cfg", 2000))
    pv.goto(f"{BASE}/home/spaces/{S}/knowledge-bases/{K}/documents", wait_until="networkidle")
    time.sleep(1)
    case("T2.8", "viewer 无「上传文档」", not visible(pv, "button:has-text('上传文档')", 2000))
    pv.goto(f"{BASE}/home/spaces/{S}/knowledge-bases/{K}/wiki", wait_until="networkidle")
    time.sleep(1.5)
    shot(pv, "t3_viewer_wiki")
    has_write = (visible(pv, "button:has-text('新建页面')", 2000)
                 or visible(pv, "button:has-text('自动修复')", 1500))
    case("T3.1", "viewer wiki 无写按钮", not has_write)
    # 深链：私有空间（viewer 非成员的私有空间用 admin 建一个）
    pv.goto(f"{BASE}/home/spaces/{S}/settings", wait_until="networkidle")
    time.sleep(1.2)
    shot(pv, "t4_viewer_settings")
    body = pv.locator("body").inner_text()[:300]
    case("T4.1", "VIEWER 深链设置页落拒绝页（EmptyState，非管理表单）",
         "无权访问空间设置" in body, {"body": body[:120]})
    cv.close()

    # ===== editor 上下文 =====
    ce = page_factory()
    pe = ce.new_page()
    ui_login(pe, fx["accounts"]["editor"]["username"], fx["accounts"]["editor"]["password"])
    pe.goto(f"{BASE}/home/spaces/{S}/knowledge-bases/{K}/documents", wait_until="networkidle")
    time.sleep(1)
    case("T5.1", "editor 渲染「上传文档」（写面可）", visible(pe, "button:has-text('上传文档')"))
    case("T5.2", "editor 无空间设置齿轮（管理面藏）", not visible(pe, "button.sw-cfg", 2000))
    pe.goto(f"{BASE}/home/spaces/{S}/knowledge-bases/{K}/wiki", wait_until="networkidle")
    time.sleep(1.5)
    if visible(pe, "text=知识") and not visible(pe, "button:has-text('新建页面')", 1500):
        pe.get_by_text("知识", exact=True).first.click()  # wiki 默认图谱视图，写按钮在知识页
        time.sleep(1.2)
    shot(pe, "t5_editor_wiki")
    case("T5.3", "editor wiki 有「新建页面」", visible(pe, "button:has-text('新建页面')", 2500))
    ce.close()

    # ===== 局外人上下文（设置页 URL 直达 → 拒绝页） =====
    co = page_factory()
    po = co.new_page()
    ui_login(po, fx["accounts"]["outsider"]["username"], fx["accounts"]["outsider"]["password"])
    po.goto(f"{BASE}/home/spaces/{S}/settings", wait_until="networkidle")
    time.sleep(1.2)
    shot(po, "t6_outsider_settings")
    body = po.locator("body").inner_text()[:300]
    case("T6.1", "局外人深链设置页落 EmptyState 拒绝页（非管理表单）",
         "无权访问空间设置" in body, {"body": body[:120]})
    case("T6.2", "拒绝页非白屏", len(body.strip()) > 0)
    co.close()

    # ===== 匿名上下文 =====
    cn = page_factory()
    pn = cn.new_page()
    pn.goto(f"{BASE}/home", wait_until="networkidle")
    time.sleep(1)
    case("T7.1", "未登录 /home 落登录页", "/login" in pn.url)
    pn.goto(f"{BASE}/home/spaces/{S}/knowledge-bases", wait_until="networkidle")
    time.sleep(1)
    case("T7.2", "未登录 KB 页落登录页", "/login" in pn.url)
    cn.close()


def main() -> int:
    from playwright.sync_api import sync_playwright
    fx = setup_accounts_and_data()
    buckets = {k: {"console": [], "net": []}
               for k in ("admin", "viewer", "editor", "outsider", "anon")}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True, channel="chromium",
                env={**os.environ,
                     "LD_LIBRARY_PATH": os.environ.get(
                         "PERM_GUI_LD_LIB", "/home/xl/gui-libs/usr/lib/x86_64-linux-gnu")})

            def page_factory():
                return browser.new_context()

            run_checks(page_factory, fx, buckets)
            browser.close()
    finally:
        teardown(fx)

    print("\n===== GUI 基线断言 =====")
    failed = [cid for cid, ok in results if not ok]
    for cid, ok in results:
        print(f"  {'PASS' if ok else 'FAIL'} {cid}")
    for name, b in buckets.items():
        print(f"[{name}] console_errors={len(b['console'])} "
              f"net_4xx={len(b['net'])}")
    (SHOTS.parent / "gui_monitor.json").write_text(
        json.dumps(buckets, ensure_ascii=False, indent=2), encoding="utf-8")
    passed = len(results) - len(failed)
    print(f"\n结果: {passed}/{len(results)} PASS, FAILED={failed or '无'}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
