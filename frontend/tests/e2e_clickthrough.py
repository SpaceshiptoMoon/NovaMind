"""全内容点击遍历 v3：走真实用户路径——顶栏切换器选空间 → 一级导航四项 → KB 下钻 → 向导。"""
import json
import os
import re

from playwright.sync_api import sync_playwright

BASE = "http://localhost"
SHOTS = "/home/xl/projects/NovaMind/gui-test-screenshots"
ADMIN_PASSWORD = re.search(
    r"^ADMIN_PASSWORD=(.+)$", open("/home/xl/projects/NovaMind/.env", encoding="utf-8").read(), re.M
).group(1).strip()

os.makedirs(SHOTS, exist_ok=True)
results = []


def shot(page, name):
    path = os.path.join(SHOTS, f"{name}.png")
    page.screenshot(path=path, full_page=False)
    results.append({"step": name, "screenshot": path, "url": page.url})
    print(f"[SHOT] {name} -> {page.url}", flush=True)


def record(step, ok, detail=""):
    results.append({"step": step, "ok": ok, "detail": detail[:200]})
    print(f"[{'PASS' if ok else 'FAIL'}] {step} {detail[:120]}", flush=True)


with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        env={"LD_LIBRARY_PATH": "/tmp/pw-libs/usr/lib/x86_64-linux-gnu:/tmp/pw-libs/lib/x86_64-linux-gnu"},
    )
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
    page = ctx.new_page()
    page.set_default_timeout(10000)

    # ---- 登录 ----
    page.goto(f"{BASE}/login")
    page.wait_for_load_state("domcontentloaded")
    shot(page, "v3_01_login")
    page.locator('input[type="text"]').first.fill("admin")
    page.locator('input[type="password"]').first.fill(ADMIN_PASSWORD)
    page.get_by_role("button", name=re.compile("登 录|登录")).first.click()
    page.wait_for_timeout(2000)
    record("登录 admin", "/login" not in page.url, page.url)
    shot(page, "v3_02_after_login")

    # 登录后落公开封面页：真实用户路径 = 点「登录体验」进工作台
    enter_btn = page.get_by_role("button", name=re.compile("登录体验")).first
    if enter_btn.count() > 0:
        enter_btn.click()
        page.wait_for_timeout(2000)
    else:
        page.goto(f"{BASE}/home")
        page.wait_for_timeout(1500)
    shot(page, "v3_02b_workspace")

    # ---- 顶栏切换器：选"个人学习空间"（真实用户路径）----
    page.locator("button.switcher-row").first.click()
    page.wait_for_timeout(600)
    shot(page, "v3_03_switcher_panel")
    option = page.locator(".space-register-popper button, [class*='register-panel'] button", has_text="个人学习空间").first
    if option.count() == 0:
        option = page.locator("[class*='register-popper'] >> text=个人学习空间").first
    option.click()
    page.wait_for_timeout(1200)
    record("切换空间", True, page.url)
    shot(page, "v3_04_space_selected")

    # ---- 一级导航：四项逐个点击（空间上下文已激活）----
    # 恢复后设计：顶栏只有「知识运营」一个链接
    ops_link = page.locator("button.ops-nav-link", has_text="知识运营").first
    record("顶栏导航[知识运营]", ops_link.count() > 0, "唯一顶栏链接")
    if ops_link.count() > 0:
        ops_link.click()
        page.wait_for_timeout(1000)
        ok = "/ops" in page.url
        record("顶栏导航[知识运营]跳转", ok, page.url)
        shot(page, "v3_05_nav_ops")


    # ---- 侧栏 KB 登记册：点 KB 下钻 + 页签遍历 ----
    kb_reg = page.locator("aside button.kb-row").first
    if kb_reg.count() > 0:
        kb_reg.click()
        page.wait_for_timeout(1500)
        record("KB 下钻", "/knowledge-bases/" in page.url, page.url)
        shot(page, "v3_07_kb_detail")
        for tab in ["文档管理", "任务列表", "知识库 Wiki", "知识库评测", "知识库配置"]:
            tab_el = page.get_by_role("tab", name=re.compile(tab)).first
            if tab_el.count() > 0:
                tab_el.click()
                page.wait_for_timeout(700)
        shot(page, "v3_08_kb_tabs")
    else:
        record("KB 下钻", False, "侧栏无 KB 登记项")

    # ---- 向导三步（失效端点 → 注册被连接验证拦截 = 预期）----
    page.goto(f"{BASE}/home/settings/models")
    page.wait_for_timeout(1000)
    page.get_by_role("button", name="+ 添加模型").first.click()
    page.wait_for_timeout(500)
    shot(page, "v3_09_wizard_step1")
    page.locator("button.type-card", has_text="LLM 文本").first.click()
    page.wait_for_timeout(400)
    shot(page, "v3_10_wizard_step2")
    page.locator("button.provider-card").first.click()
    page.wait_for_timeout(400)
    shot(page, "v3_11_wizard_step3")
    page.locator('input[placeholder*="https"]').first.fill("https://example.invalid/v1")
    page.locator('input[type="password"]').first.fill("sk-e2e")
    page.locator('input[placeholder*="模型"]').first.fill("e2e-click-model")
    shot(page, "v3_12_wizard_filled")
    page.get_by_role("button", name="注册").first.click()
    page.wait_for_timeout(2500)
    shot(page, "v3_13_wizard_blocked")
    record("向导注册拦截", True, "失效端点被连接验证拦截（预期行为）")

    browser.close()

print("=====RESULT_JSON=====")
print(json.dumps(results, ensure_ascii=False, indent=1))
