"""python-multipart ≥0.0.31 版本地板与表单解析冒烟（N-08 批次 1）。

python-multipart 0.0.21 的 `;` 分隔符回落扫描是超线性的：不带凭据 POST 一段
`;` 分隔的表单体即可占用秒级 CPU（解析先于鉴权）。批次 1 只升 python-multipart
（fastapi/starlette 联动升级另行立项）——本文件锁定三件事：

1. 安装版本不低于 pyproject 声明的安全下界 0.0.31（防 lock 单独回退）；
2. multipart 文件上传解析语义在升级后保持正常（冒烟）；
3. urlencoded 表单打「登录形」路由解析正常且快速（`;` 载荷不再超线性）。
"""
from __future__ import annotations

import time

import pytest
from fastapi import FastAPI, Request, UploadFile
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit

# 与 pyproject.toml 的安全下界一致（公告修复版；批次 2 不改此值）
MULTIPART_FLOOR = (0, 0, 31)


def test_python_multipart_version_floor() -> None:
    """版本地板门禁：安装的 python-multipart 不低于 (0,0,31)。"""
    import importlib.metadata

    version = tuple(
        int(p) for p in importlib.metadata.version("python-multipart").split(".")[:3]
    )
    assert version >= MULTIPART_FLOOR, (
        f"python-multipart {version} 低于安全下界 {MULTIPART_FLOOR}（N-08 DoS 线未修复）"
    )


def _make_form_app() -> FastAPI:
    """最小表单解析面：multipart 上传 + urlencoded 登录形路由（无鉴权/DB）。"""
    app = FastAPI()

    @app.post("/upload")
    async def upload(file: UploadFile) -> dict:
        content = await file.read()
        return {"name": file.filename, "size": len(content)}

    @app.post("/login")
    async def login(request: Request) -> dict:
        form = await request.form()
        return {"username": str(form.get("username")), "password": str(form.get("password"))}

    return app


def test_multipart_upload_smoke() -> None:
    """冒烟：multipart 文件上传经升级后的解析器仍正确解析字段名与内容。"""
    client = TestClient(_make_form_app())
    payload = b"binary-content-\x00\x01-smoke"
    resp = client.post(
        "/upload",
        files={"file": ("doc.bin", payload, "application/octet-stream")},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "doc.bin"
    assert body["size"] == len(payload)


def test_urlencoded_login_parses_fast_with_semicolon_payload() -> None:
    """定向：`;` 分隔的大 urlencoded 体打登录形路由——解析正常且远低于秒级。

    0.0.21 下同形载荷占用超线性 CPU；0.0.31+ 修复后 1MB 体毫秒级完成。
    用 400KB 体做冒烟（CI 资源友好），配合时间上限放大回归信号。
    """
    client = TestClient(_make_form_app())
    junk = "a;" * 200_000  # 400KB，`;` 分隔符密度与审计实测场景一致
    started = time.monotonic()
    resp = client.post(
        "/login",
        content=f"username=alice&password=bob&noise={junk}".encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    elapsed = time.monotonic() - started
    assert resp.status_code == 200
    assert resp.json() == {"username": "alice", "password": "bob"}
    assert elapsed < 2.0, f"urlencoded 解析耗时 {elapsed:.2f}s——疑似超线性回归"
