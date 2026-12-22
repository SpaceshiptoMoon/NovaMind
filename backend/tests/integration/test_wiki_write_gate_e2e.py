"""Wiki 写门 E2E（真实 HTTP，需本地栈在跑）。

被测对象：Wiki 写接口的角色门移植（D-1，源自 feat/kb-permission-refactor 的
a13/a15/b02 安全修复）——可见性只管读，写永远要显式角色：
- 写接口（建/改/删页、回滚、重建、issue 状态）走 validate_space_editor；
- autofix 属破坏性批量修复，走 validate_space_admin（空间管理员，EDITOR 也拒）。

三态矩阵（每类写操作）：
- 非成员访客（guitest_wg_g_*）→ 拒（404 MEMBER_NOT_FOUND 形态，不暴露存在性；
  401/403 亦视为拒）
- VIEWER 成员（guitest_wg_v_*）→ 403 SPACE_ACCESS_DENIED
- EDITOR 成员（guitest_wg_e_*）/ 空间管理员（平台 admin）→ 正常（不误伤）

运行前提（缺一即整文件 skip，不污染 CI）：
- 本地后端实例：默认 http://127.0.0.1:8010，可用环境变量 KBPERM_E2E_BASE 覆盖
  （启动方式：PYTHONPATH=backend/src python main.py --host 127.0.0.1 --port 8010，
  需 gitignored 的 default.yaml 与根 .env 已就位）
- 管理员凭证：环境变量 KBPERM_ADMIN_USER / KBPERM_ADMIN_PASSWORD，
  缺省回退解析仓库根 .env 的 admin.username / ADMIN_PASSWORD

注意：
- 登录接口限流 5 次/分钟，登录助手按 retry_after 自动等待重试
- 测试数据全部带 guitest-wg- / guitest_wg_ 前缀；teardown 删除测试空间并停用
  三个测试账号（共享开发库，不留残留；不可触碰 id=1 admin 账号的真实数据）
"""

import base64
import json
import os
import random
import string
import time
from pathlib import Path

import httpx
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
BASE_URL = os.environ.get("KBPERM_E2E_BASE", "http://127.0.0.1:8010") + "/api/v1"
ADMIN_USER = os.environ.get("KBPERM_ADMIN_USER", "admin")


def _resolve_admin_password() -> str | None:
    """环境变量优先，回退解析仓库根 .env 的 ADMIN_PASSWORD。"""
    env = os.environ.get("KBPERM_ADMIN_PASSWORD")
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


ADMIN_PASSWORD = _resolve_admin_password()


def _server_reachable() -> bool:
    try:
        return httpx.get(BASE_URL + "/spaces/public", timeout=3).status_code == 200
    except Exception:
        return False


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(ADMIN_PASSWORD is None, reason="缺少 ADMIN_PASSWORD（env 或仓库根 .env）"),
    pytest.mark.skipif(not _server_reachable(), reason=f"后端实例不可达：{BASE_URL}"),
]

suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))

# 404 = MemberNotFound 形态的拒绝（不暴露空间/成员存在性）；401 = token 失效兜底
DENY_STATUSES = (401, 403, 404)
# 权限族错误码：拒绝响应必须携带其一（不允许 500/未知错误顶替权限拒绝）
PERMISSION_ERROR_CODES = {"SPACE_ACCESS_DENIED", "MEMBER_NOT_FOUND"}

WIKI = "/spaces/{sid}/knowledge-bases/{kb}/wiki"


class E2EClient:
    """带登录重试（限流 5/min，429 按 retry_after 等待）的轻量 API 客户端。"""

    def __init__(self, token: str | None = None):
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.last_status = None

    def request(self, method: str, path: str, **kw) -> httpx.Response:
        with httpx.Client(base_url=BASE_URL, headers=self.headers, timeout=30) as c:
            return c.request(method, path, **kw)

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, **kw):
        return self.request("POST", path, **kw)

    def put(self, path, **kw):
        return self.request("PUT", path, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

    def patch(self, path, **kw):
        return self.request("PATCH", path, **kw)


def _retry_on_rate_limit(func, tries: int = 4, **kw):
    """对 429 按 retry_after 自动等待重试（登录/注册共用）。"""
    r = func(**kw)
    for _ in range(tries - 1):
        if r.status_code != 429:
            return r
        try:
            wait = int(r.json().get("detail", {}).get("retry_after") or 15)
        except Exception:
            wait = 15
        wait = min(wait, 40)
        while wait > 0:
            time.sleep(min(15, wait))
            wait -= 15
        r = func(**kw)
    return r


def login(username: str, password: str) -> httpx.Response:
    return _retry_on_rate_limit(
        lambda: E2EClient().post(
            "/user/users/login", json={"username": username, "password": password}
        )
    )


def register(username: str) -> httpx.Response:
    return _retry_on_rate_limit(
        lambda: E2EClient().post(
            "/user/users/register",
            json={
                "username": username,
                "email": f"{username}@novamind-e2e.cn",
                "password": "GuiTest@12345",
            },
        )
    )


def jwt_user_id(token: str) -> int:
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))["user_id"]


def _error_code(resp: httpx.Response) -> str | None:
    """提取权限错误信封中的错误码（无信封时返回 None）。"""
    try:
        return (resp.json().get("error") or {}).get("code")
    except Exception:
        return None


def _assert_denied_with_permission_code(resp: httpx.Response):
    """断言：拒绝状态 + 权限族错误码（防止 500/未知异常顶替权限拒绝）。"""
    assert resp.status_code in DENY_STATUSES, (
        f"期望拒绝 {DENY_STATUSES}，实际 {resp.status_code}: {resp.text[:200]}"
    )
    code = _error_code(resp)
    if code is not None:
        assert code in PERMISSION_ERROR_CODES, (
            f"拒绝必须携带权限族错误码 {PERMISSION_ERROR_CODES}，实际 {code}"
        )


@pytest.fixture(scope="module")
def ctx():
    """模块级数据构造：admin + 访客/VIEWER/EDITOR 三账号 + PUBLIC 空间 + KB。

    三账号相互独立（不共享角色变化），保证访客/VIEWER 用例不受角色提升污染。
    teardown：删除测试空间（级联 KB/文档/wiki 页）、停用三个测试账号。
    """
    r = login(ADMIN_USER, ADMIN_PASSWORD)
    assert r.status_code == 200, f"admin 登录失败：{r.status_code} {r.text[:200]}"
    admin_token = r.json()["access_token"]
    ac = E2EClient(admin_token)

    users = {}
    for key in ("g", "v", "e"):
        username = f"guitest_wg_{key}_{suffix}"
        r = register(username)
        assert r.status_code in (200, 201), f"注册 {key} 失败：{r.status_code} {r.text[:200]}"
        r = login(username, "GuiTest@12345")
        assert r.status_code == 200, f"{key} 登录失败：{r.status_code} {r.text[:200]}"
        body = r.json()
        users[key] = {
            "username": username,
            "token": body["access_token"],
            "uid": jwt_user_id(body["access_token"]),
        }

    data = {"admin_token": admin_token, "users": users, "ac": ac}

    # 2026-12 契约变更：空间创建严格模式必须显式选 Embedding 模型（取 admin 可用列表第一个）
    r = ac.get("/user/model-configs/available")
    assert r.status_code == 200, f"查可用模型失败：{r.text[:200]}"
    emb_models = r.json().get("embedding") or []
    assert emb_models, "admin 无可用 Embedding 模型，无法构造测试空间"

    r = ac.post(
        "/spaces",
        json={
            "name": f"guitest-wg-{suffix}",
            "visibility": 2,
            "config": {"embedding": {"model": emb_models[0]}},
        },
    )
    assert r.status_code in (200, 201), f"建空间失败：{r.text[:200]}"
    sid = r.json()["id"]
    data["sid"] = sid

    r = ac.post(f"/spaces/{sid}/knowledge-bases", json={"name": f"guitest-wg-kb-{suffix}"})
    assert r.status_code in (200, 201), f"建 KB 失败：{r.text[:200]}"
    data["kb"] = r.json()["id"]

    # v=VIEWER、e=EDITOR（直加成员；g 永远不入空间——访客语义保持纯净）
    r = ac.post(
        f"/spaces/{sid}/members/add", json={"identifier": users["v"]["username"], "role": 0}
    )
    assert r.status_code in (200, 201), f"加 VIEWER 失败：{r.text[:200]}"
    r = ac.post(
        f"/spaces/{sid}/members/add", json={"identifier": users["e"]["username"], "role": 1}
    )
    assert r.status_code in (200, 201), f"加 EDITOR 失败：{r.text[:200]}"

    yield data

    # ===== teardown =====
    try:
        ac.delete(f"/spaces/{sid}")
    except Exception:
        pass
    for key in ("g", "v", "e"):
        try:
            ac.patch(f"/user/users/{users[key]['uid']}/status", json={"status": 0})
        except Exception:
            pass


@pytest.fixture(scope="module")
def base_page(ctx):
    """EDITOR 预建基线页（供 update/回滚类用例与「未误删」校验）。"""
    slug = f"base-{suffix}"
    r = E2EClient(ctx["users"]["e"]["token"]).post(
        WIKI.format(sid=ctx["sid"], kb=ctx["kb"]) + "/pages",
        json={"slug": slug, "title": "基线页", "content": "写门正控基线"},
    )
    assert r.status_code in (200, 201), f"EDITOR 建基线页失败：{r.status_code} {r.text[:200]}"
    return {"slug": slug, "version": r.json().get("version", 1)}


# ========== a13 型：非成员访客写 Wiki → 拒 ==========


def test_g01_guest_create_wiki_denied(ctx):
    """访客在 PUBLIC 空间建 Wiki 页必须被拒（原 201，写门缺失回归点）。"""
    r = E2EClient(ctx["users"]["g"]["token"]).post(
        WIKI.format(sid=ctx["sid"], kb=ctx["kb"]) + "/pages",
        json={"slug": f"hack-{suffix}", "title": "hack", "content": "x"},
    )
    _assert_denied_with_permission_code(r)


def test_g02_guest_created_page_really_absent(ctx):
    """负向收尾：拒绝必须真实生效——访客目标 slug 不得落库（失败方向安全）。"""
    r = ctx["ac"].get(WIKI.format(sid=ctx["sid"], kb=ctx["kb"]) + f"/pages/hack-{suffix}")
    assert r.status_code == 404, f"访客拒绝后页面不应存在，实际 {r.status_code}"


def test_g03_guest_update_wiki_denied(ctx, base_page):
    r = E2EClient(ctx["users"]["g"]["token"]).put(
        WIKI.format(sid=ctx["sid"], kb=ctx["kb"]) + f"/pages/{base_page['slug']}",
        json={"title": "hacked", "content": "x", "version": base_page["version"]},
    )
    _assert_denied_with_permission_code(r)


def test_g04_guest_autofix_denied(ctx):
    """访客调 autofix 必须被拒（原 200，a15 回归点）。"""
    r = E2EClient(ctx["users"]["g"]["token"]).post(
        WIKI.format(sid=ctx["sid"], kb=ctx["kb"]) + "/lint/autofix"
    )
    _assert_denied_with_permission_code(r)


# ========== b02 型：VIEWER 成员写 Wiki → 403 ==========


def test_g05_viewer_create_wiki_denied(ctx):
    """VIEWER 建页必须 403（原 201，b02 回归点；可见性放行不等于可写）。"""
    r = E2EClient(ctx["users"]["v"]["token"]).post(
        WIKI.format(sid=ctx["sid"], kb=ctx["kb"]) + "/pages",
        json={"slug": f"viewer-{suffix}", "title": "v", "content": "x"},
    )
    assert r.status_code == 403, f"期望 403，实际 {r.status_code}: {r.text[:200]}"
    assert _error_code(r) == "SPACE_ACCESS_DENIED"


def test_g06_viewer_update_wiki_denied(ctx, base_page):
    r = E2EClient(ctx["users"]["v"]["token"]).put(
        WIKI.format(sid=ctx["sid"], kb=ctx["kb"]) + f"/pages/{base_page['slug']}",
        json={"title": "v-hack", "content": "x", "version": base_page["version"]},
    )
    assert r.status_code == 403
    assert _error_code(r) == "SPACE_ACCESS_DENIED"


def test_g07_viewer_autofix_denied(ctx):
    """VIEWER 调 autofix 必须 403（空间管理员门：成员身份不足以放行破坏性修复）。"""
    r = E2EClient(ctx["users"]["v"]["token"]).post(
        WIKI.format(sid=ctx["sid"], kb=ctx["kb"]) + "/lint/autofix"
    )
    assert r.status_code == 403
    assert _error_code(r) == "SPACE_ACCESS_DENIED"


# ========== 正控：EDITOR/空间管理员写 → 正常（防过度锁死） ==========


def test_g08_editor_create_wiki_ok(ctx):
    """正控：EDITOR 建页必须成功（写门不得误伤合法编辑者）。"""
    r = E2EClient(ctx["users"]["e"]["token"]).post(
        WIKI.format(sid=ctx["sid"], kb=ctx["kb"]) + "/pages",
        json={"slug": f"editor-{suffix}", "title": "editor", "content": "ok"},
    )
    assert r.status_code in (200, 201), f"EDITOR 建页被误伤：{r.status_code} {r.text[:200]}"


def test_g09_editor_update_wiki_ok(ctx, base_page):
    r = E2EClient(ctx["users"]["e"]["token"]).put(
        WIKI.format(sid=ctx["sid"], kb=ctx["kb"]) + f"/pages/{base_page['slug']}",
        json={"title": "基线页v2", "content": "ok", "version": base_page["version"]},
    )
    assert r.status_code == 200, f"EDITOR 改页被误伤：{r.status_code} {r.text[:200]}"


def test_g10_editor_autofix_still_admin_gated(ctx):
    """autofix 按移植语义收权到空间管理员：EDITOR 也必须 403（非误伤，设计使然）。"""
    r = E2EClient(ctx["users"]["e"]["token"]).post(
        WIKI.format(sid=ctx["sid"], kb=ctx["kb"]) + "/lint/autofix"
    )
    assert r.status_code == 403
    assert _error_code(r) == "SPACE_ACCESS_DENIED"


def test_g11_owner_write_and_autofix_ok(ctx):
    """正控：空间管理员（平台 admin）建页与 autofix 均放行。"""
    ac = E2EClient(ctx["admin_token"])
    wiki = WIKI.format(sid=ctx["sid"], kb=ctx["kb"])
    r = ac.post(
        wiki + "/pages", json={"slug": f"owner-{suffix}", "title": "owner", "content": "ok"}
    )
    assert r.status_code in (200, 201), f"管理员建页被误伤：{r.status_code} {r.text[:200]}"
    r = ac.post(wiki + "/lint/autofix")
    assert r.status_code == 200, f"管理员 autofix 被误伤：{r.status_code} {r.text[:200]}"
    assert isinstance(r.json().get("fixed"), int)
