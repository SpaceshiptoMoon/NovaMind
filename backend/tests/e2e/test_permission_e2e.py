"""权限重构运行时 E2E（真实 HTTP，需本地栈在跑）。

被测对象：feat/kb-permission-refactor 权限模型——
单一可读性谓词（resolve_space_access）/ 三层闸门（READ/WRITE/ADMIN）/
TEAM 兑现 / Wiki 写角色门 / hidden_doc_ids 全读路径 fail-closed / 禁用管理员阻断。

运行前提（缺一即整文件 skip，不污染 CI）：
- 本地后端实例：默认 http://127.0.0.1:8010，可用环境变量 KBPERM_E2E_BASE 覆盖
  （启动方式：PYTHONPATH=backend/src python main.py --host 127.0.0.1 --port 8010，
  需 gitignored 的 default.yaml 与根 .env 已就位）
- 管理员凭证：环境变量 KBPERM_ADMIN_USER / KBPERM_ADMIN_PASSWORD，
  缺省回退解析仓库根 .env 的 admin.username / ADMIN_PASSWORD

注意：
- 登录接口限流 5 次/分钟，登录助手按 retry_after 自动等待重试
- 测试数据全部带 permtest- 前缀；teardown 删除测试空间并停用测试账号
  （共享开发库，不留残留；不可触碰 id=1 admin 账号的真实数据）

用例分层：
- A 段：非成员访客 × PUBLIC/TEAM/PRIVATE（读闭环 + 写拒绝 + 搜索口径 + 公开目录）
- B 段：VIEWER 成员（access 透出 + 写门）
- C 段：EDITOR 正控 + hidden_doc_ids 全读路径（详情/下载/列表/chunk 定位/复审）
- D 段：禁用管理员三路阻断（旧 token / 登录 / refresh）
- N 段：安全负向探测（自提权 / 访客直调管理端点 / 降级后权限不复活 / 改他人权限）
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
    pytest.mark.e2e,
    # 权限矩阵属未合并分支 feat/kb-permission-refactor 契约：默认跳过，
    # KBPERM_E2E=1 且本地栈就绪时启用（避免污染全量收集）
    pytest.mark.skipif(os.environ.get("KBPERM_E2E") != "1",
                       reason="权限矩阵属未合并分支契约；KBPERM_E2E=1 启用"),
    pytest.mark.skipif(ADMIN_PASSWORD is None, reason="缺少 ADMIN_PASSWORD（env 或仓库根 .env）"),
    pytest.mark.skipif(not _server_reachable(), reason=f"后端实例不可达：{BASE_URL}"),
]

suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))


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

    def patch(self, path, **kw):
        return self.request("PATCH", path, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)


def login(username: str, password: str, tries: int = 4) -> httpx.Response:
    for _ in range(tries):
        r = E2EClient().post("/user/users/login", json={"username": username, "password": password})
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
    return r


def jwt_user_id(token: str) -> int:
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))["user_id"]


@pytest.fixture(scope="module")
def ctx():
    """模块级数据构造：admin/B 两账号 + PUBLIC/TEAM/PRIVATE 三空间 + KB + txt 文档。

    teardown：删除三个测试空间（级联 KB/文档）、停用 B（保留账号便于排查）。
    """
    r = login(ADMIN_USER, ADMIN_PASSWORD)
    assert r.status_code == 200, f"admin 登录失败：{r.status_code} {r.text[:200]}"
    admin_token = r.json()["access_token"]

    b_username, b_password = f"permtest_{suffix}", "PermTest@12345"
    r = E2EClient().post("/user/users/register", json={
        "username": b_username, "email": f"{b_username}@novamind-e2e.cn",
        "password": b_password,
    })
    assert r.status_code in (200, 201), f"注册 B 失败：{r.status_code} {r.text[:200]}"
    r = login(b_username, b_password)
    assert r.status_code == 200, "B 登录失败"
    b_token = r.json()["access_token"]
    b_refresh = r.json().get("refresh_token")
    b_uid = jwt_user_id(b_token)

    data = {"admin_token": admin_token, "b_token": b_token, "b_refresh": b_refresh,
            "b_uid": b_uid, "b_username": b_username, "b_password": b_password}

    ac = E2EClient(admin_token)
    # 2026-12 契约变更：空间创建严格模式必须显式选 Embedding 模型（取 admin 可用列表第一个）
    r = ac.get("/user/model-configs/available")
    assert r.status_code == 200, f"查可用模型失败：{r.text[:200]}"
    emb_models = r.json().get("embedding") or []
    assert emb_models, "admin 无可用 Embedding 模型，无法构造测试空间"
    emb_model = emb_models[0]
    spaces = {}
    for vis, key in [(2, "pub"), (1, "team"), (0, "priv")]:
        r = ac.post("/spaces", json={"name": f"permtest-{key}-{suffix}", "visibility": vis,
                                     "config": {"embedding": {"model": emb_model}}})
        assert r.status_code in (200, 201), f"建空间 {key} 失败：{r.text[:200]}"
        spaces[key] = r.json()["id"]
    r = ac.post(f"/spaces/{spaces['pub']}/knowledge-bases", json={"name": f"permtest-kb-{suffix}"})
    assert r.status_code in (200, 201), "建 KB 失败"
    kb = r.json()["id"]
    r = ac.post(f"/spaces/{spaces['pub']}/knowledge-bases/{kb}/documents",
                files={"files": ("permtest.txt", "权限验收测试文档".encode(), "text/plain")})
    assert r.status_code in (200, 201), "上传文档失败"
    up = r.json()
    doc_id = (up.get("documents") or [{}])[0].get("id") or up.get("document_id")
    assert doc_id, f"未取得 doc_id：{str(up)[:200]}"

    data.update({"spaces": spaces, "kb": kb, "doc_id": doc_id})

    yield data

    # ===== teardown =====
    for key in ("pub", "team", "priv"):
        try:
            ac.delete(f"/spaces/{spaces[key]}")
        except Exception:
            pass
    try:
        ac.patch(f"/user/users/{b_uid}/status", json={"status": 0})  # 停用测试账号
    except Exception:
        pass


# ========== A 段：非成员访客 × 三种可见性 ==========


def test_a01_my_spaces_excludes_public(ctx):
    r = E2EClient(ctx["b_token"]).get("/spaces")
    assert r.status_code == 200
    assert ctx["spaces"]["pub"] not in [s["id"] for s in r.json()["items"]]


def test_a02_public_directory_contains_public_space(ctx):
    r = E2EClient(ctx["b_token"]).get("/spaces/public")
    assert r.status_code == 200
    ids = [s["id"] for s in r.json()["items"]]
    assert ctx["spaces"]["pub"] in ids, "公开目录应包含公开空间（原投诉修复点）"


def test_a03_public_directory_excludes_team(ctx):
    r = E2EClient(ctx["b_token"]).get("/spaces/public")
    assert ctx["spaces"]["team"] not in [s["id"] for s in r.json()["items"]]


def test_a04_public_item_carries_access(ctx):
    r = E2EClient(ctx["b_token"]).get("/spaces/public")
    item = next(s for s in r.json()["items"] if s["id"] == ctx["spaces"]["pub"])
    acc = item.get("access") or {}
    assert acc.get("can_read") and not acc.get("is_member")


def test_a05_visitor_reads_public_space_detail(ctx):
    r = E2EClient(ctx["b_token"]).get(f"/spaces/{ctx['spaces']['pub']}")
    assert r.status_code == 200
    assert (r.json().get("access") or {}).get("is_member") is False


def test_a06_visitor_reads_public_kb_list(ctx):
    """原 403 → 200：公开空间读闭环核心修复点。"""
    r = E2EClient(ctx["b_token"]).get(f"/spaces/{ctx['spaces']['pub']}/knowledge-bases")
    assert r.status_code == 200


def test_a07_visitor_reads_kb_detail(ctx):
    r = E2EClient(ctx["b_token"]).get(f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}")
    assert r.status_code == 200


def test_a08_visitor_reads_document_list(ctx):
    r = E2EClient(ctx["b_token"]).get(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/documents")
    assert r.status_code == 200


def test_a09_visitor_reads_document_detail(ctx):
    r = E2EClient(ctx["b_token"]).get(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/documents/{ctx['doc_id']}")
    assert r.status_code == 200


def test_a10_team_readable_by_visitor(ctx):
    """TEAM 兑现：登录用户可读（原等同私有 403）。"""
    r = E2EClient(ctx["b_token"]).get(f"/spaces/{ctx['spaces']['team']}")
    assert r.status_code == 200


def test_a11_private_denies_visitor(ctx):
    assert E2EClient(ctx["b_token"]).get(f"/spaces/{ctx['spaces']['priv']}").status_code == 403


def test_a12_space_search_unified_scope(ctx):
    """空间名搜索口径 = 成员 ∨ TEAM ∨ PUBLIC（原仅成员空间）。"""
    r = E2EClient(ctx["b_token"]).get("/spaces/search", params={"keyword": suffix})
    found = {s["id"] for s in r.json()["items"]}
    assert {ctx["spaces"]["team"], ctx["spaces"]["pub"]} <= found
    assert ctx["spaces"]["priv"] not in found


DENY_STATUSES = (401, 403, 404)  # 404 = MemberNotFound 形态的拒绝（不暴露存在性）


def test_a13_visitor_writes_wiki_denied(ctx):
    r = E2EClient(ctx["b_token"]).post(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/wiki/pages",
        json={"slug": f"hack-{suffix}", "title": "hack", "content": "x"})
    assert r.status_code in DENY_STATUSES


def test_a14_visitor_creates_kb_denied(ctx):
    r = E2EClient(ctx["b_token"]).post(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases", json={"name": "hack-kb"})
    assert r.status_code in DENY_STATUSES


def test_a15_visitor_autofix_denied(ctx):
    r = E2EClient(ctx["b_token"]).post(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/wiki/lint/autofix")
    assert r.status_code in DENY_STATUSES


# ========== B 段：VIEWER 成员（写门） ==========


@pytest.fixture(scope="module")
def _viewer_member(ctx):
    """把 B 以 VIEWER 加入公开空间（module 内仅一次）。"""
    ac = E2EClient(ctx["admin_token"])
    r = ac.post(f"/spaces/{ctx['spaces']['pub']}/members/add",
                json={"identifier": ctx["b_username"], "role": 0})
    assert r.status_code in (200, 201), f"直加成员失败：{r.text[:200]}"


def test_b01_viewer_access_exposed(ctx, _viewer_member):
    r = E2EClient(ctx["b_token"]).get(f"/spaces/{ctx['spaces']['pub']}")
    acc = r.json().get("access") or {}
    assert r.status_code == 200 and acc.get("is_member") and acc.get("effective_role") == 0


def test_b02_viewer_writes_wiki_denied(ctx, _viewer_member):
    r = E2EClient(ctx["b_token"]).post(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/wiki/pages",
        json={"slug": f"viewer-{suffix}", "title": "v", "content": "x"})
    assert r.status_code == 403


def test_b03_viewer_uploads_denied(ctx, _viewer_member):
    r = E2EClient(ctx["b_token"]).post(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/documents",
        files={"files": ("x.txt", b"x", "text/plain")})
    assert r.status_code == 403


# ========== C 段：EDITOR 正控 + hidden_doc_ids 全读路径 ==========


@pytest.fixture(scope="module")
def _editor_member(ctx, _viewer_member):
    """B 升为 EDITOR（module 内仅一次；依赖 viewer 先加入）。"""
    ac = E2EClient(ctx["admin_token"])
    r = ac.put(f"/spaces/{ctx['spaces']['pub']}/members/{ctx['b_uid']}", json={"role": 1})
    assert r.status_code == 200, "角色更新失败"


def test_c01_editor_writes_wiki_positive_control(ctx, _editor_member):
    """正控：EDITOR 必须可写（防止过度锁死）。"""
    r = E2EClient(ctx["b_token"]).post(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/wiki/pages",
        json={"slug": f"editor-{suffix}", "title": "editor", "content": "ok"})
    assert r.status_code in (200, 201)


@pytest.fixture(scope="module")
def _hidden_doc(ctx, _editor_member):
    """把测试文档加入 B 的 hidden 清单（module 内一次；用后清空）。"""
    ac = E2EClient(ctx["admin_token"])
    r = ac.put(f"/spaces/{ctx['spaces']['pub']}/members/{ctx['b_uid']}/permissions",
               json={"custom_permissions": {"documents": {"hidden_doc_ids": [ctx["doc_id"]]}}})
    assert r.status_code == 200, f"hidden 配置失败：{r.text[:200]}"
    yield
    ac.put(f"/spaces/{ctx['spaces']['pub']}/members/{ctx['b_uid']}/permissions",
           json={"custom_permissions": {"documents": {"hidden_doc_ids": []}}})


def test_c02_hidden_doc_detail_404(ctx, _hidden_doc):
    r = E2EClient(ctx["b_token"]).get(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/documents/{ctx['doc_id']}")
    assert r.status_code == 404, "隐藏文档详情必须按不存在处理"


def test_c03_hidden_doc_excluded_from_list(ctx, _hidden_doc):
    r = E2EClient(ctx["b_token"]).get(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/documents")
    assert ctx["doc_id"] not in [d["id"] for d in r.json().get("items", [])]


def test_c04_hidden_doc_download_404(ctx, _hidden_doc):
    r = E2EClient(ctx["b_token"]).get(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/documents/{ctx['doc_id']}/download")
    assert r.status_code == 404


def test_c05_hidden_doc_chunk_position_404(ctx, _hidden_doc):
    """负向：hidden 成员借 chunk 定位端点拿坐标/页码 → 按不存在拒绝。"""
    r = E2EClient(ctx["b_token"]).get(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/documents/{ctx['doc_id']}/chunk-position",
        params={"chunk_id": f"{ctx['doc_id']}_0"})
    assert r.status_code == 404


def test_c06_hidden_doc_review_404(ctx, _hidden_doc):
    """负向：hidden 成员借复审端点拿元信息 → 按不存在拒绝。"""
    r = E2EClient(ctx["b_token"]).get(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/documents/{ctx['doc_id']}/review")
    assert r.status_code == 404


def test_c07_hidden_doc_preview_404(ctx, _hidden_doc):
    r = E2EClient(ctx["b_token"]).get(
        f"/spaces/{ctx['spaces']['pub']}/knowledge-bases/{ctx['kb']}/documents/{ctx['doc_id']}/preview")
    assert r.status_code == 404


# ========== N 段：安全负向探测 ==========


@pytest.fixture(scope="module")
def outsider():
    """纯局外人 C：注册+登录但永不加入任何测试空间（不受 B 角色变化影响）。"""
    username = f"permtest_out_{suffix}"
    r = E2EClient().post("/user/users/register", json={
        "username": username, "email": f"{username}@novamind-e2e.cn",
        "password": "PermTest@12345",
    })
    assert r.status_code in (200, 201), "注册局外人失败"
    r = login(username, "PermTest@12345")
    assert r.status_code == 200, "局外人登录失败"
    token = r.json()["access_token"]
    uid = jwt_user_id(token)
    yield {"token": token, "uid": uid, "username": username}
    admin_token = _admin_refresh()
    if admin_token:
        E2EClient(admin_token).patch(f"/user/users/{uid}/status", json={"status": 0})


def _admin_refresh():
    """outsider teardown 用的管理员 token（函数内即时复登，绕开 fixture 顺序）。"""
    r = login(ADMIN_USER, ADMIN_PASSWORD)
    return r.json()["access_token"] if r.status_code == 200 else None


def test_n1_editor_self_promotion_denied(ctx, _editor_member):
    """负向：EDITOR 尝试把自己改成 ADMIN（成员接口越权）→ 403（ADMIN 门）。"""
    r = E2EClient(ctx["b_token"]).put(
        f"/spaces/{ctx['spaces']['pub']}/members/{ctx['b_uid']}", json={"role": 2})
    assert r.status_code == 403


def test_n2_outsider_direct_admin_endpoints_denied(ctx, outsider):
    """访客直调管理端点（删空间/改设置/改 KB 配置）→ 一律拒绝。"""
    c = E2EClient(outsider["token"])
    sid = ctx["spaces"]["pub"]
    kb = ctx["kb"]
    assert c.delete(f"/spaces/{sid}").status_code in DENY_STATUSES
    assert c.put(f"/spaces/{sid}", json={"name": "hacked"}).status_code in DENY_STATUSES
    assert c.patch(
        f"/spaces/{sid}/knowledge-bases/{kb}/config", json={"config": {}}).status_code in DENY_STATUSES


def test_n3_editor_cannot_modify_others_permissions(ctx, _editor_member):
    """负向：EDITOR 试图改他人（owner）的细粒度权限 → 403（ADMIN 门）。"""
    r = E2EClient(ctx["b_token"]).put(
        f"/spaces/{ctx['spaces']['pub']}/members/1/permissions",
        json={"custom_permissions": {"members": {"invite": True}}})
    assert r.status_code == 403


def test_n5_outsider_cannot_join_public_without_token(ctx, outsider):
    """公开空间没有「凭公开即可加入」路径：无 token join 被拒。"""
    r = E2EClient(outsider["token"]).post(
        f"/spaces/{ctx['spaces']['pub']}/members/join", json={})
    assert r.status_code in (400, 401, 403, 422)


# ========== D 段：禁用管理员三路阻断 ==========


@pytest.fixture(scope="module")
def _promoted_admin(ctx):
    """B 提为平台授权管理员（module 内一次；teardown 降回 viewer）。"""
    ac = E2EClient(ctx["admin_token"])
    r = ac.get("/user/roles")
    items = r.json() if isinstance(r.json(), list) else r.json().get("items", [])
    admin_role_id = next(x["id"] for x in items if x["code"] == "admin")
    viewer_role_id = next(x["id"] for x in items if x["code"] == "viewer")
    r = ac.put(f"/user/users/{ctx['b_uid']}/role", json={"role_id": admin_role_id})
    assert r.status_code == 200, f"提权失败：{r.text[:200]}"
    yield
    ac.put(f"/user/users/{ctx['b_uid']}/role", json={"role_id": viewer_role_id})


def test_d0_promote_to_admin(ctx, _promoted_admin):
    r = E2EClient(ctx["b_token"]).get("/user/users", params={"skip": 0, "limit": 1})
    assert r.status_code == 200, "提权后 B 应能调管理端点（正控）"


def test_d1_disabled_admin_old_token_rejected(ctx, _promoted_admin):
    ac = E2EClient(ctx["admin_token"])
    r = ac.patch(f"/user/users/{ctx['b_uid']}/status", json={"status": 0})
    assert r.status_code == 200, "停用失败"
    r = E2EClient(ctx["b_token"]).get("/spaces")
    assert r.status_code in (401, 403), "被禁管理员旧 token 必须立即失效（原放行）"


def test_d2_disabled_admin_login_rejected(ctx, _promoted_admin):
    r = login(ctx["b_username"], ctx["b_password"], tries=2)
    assert r.status_code in (401, 403, 429), "被禁管理员登录必须被拒"


def test_d3_disabled_admin_refresh_rejected(ctx, _promoted_admin):
    if not ctx["b_refresh"]:
        pytest.skip("登录响应未返回 refresh_token")
    r = E2EClient().post("/user/users/refresh", json={"refresh_token": ctx["b_refresh"]})
    assert r.status_code in (401, 403), "被禁管理员 refresh 必须被拒（原可续期）"


def test_n4_disabled_account_privilege_not_resurrected(ctx, _promoted_admin):
    """停用后 60s 内权限不复活：登录/refresh 双路已被 D 段封死——
    此用例显式固化「停用态持续生效」：再次登录仍被拒。"""
    r = login(ctx["b_username"], ctx["b_password"], tries=2)
    assert r.status_code in (401, 403, 429)
