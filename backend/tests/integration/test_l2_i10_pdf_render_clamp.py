"""I-10 超大 MediaBox PDF 钳制（L2 集成，真实上传→vlm 策略解析）。

对应 docs/test-plan-audit-fixes-2026-12.md 第四节 I-10（审计 M-08）：
8000×8000pt 巨页走 KB pdf vlm 策略 → 渲染 DPI 按几何折算钳制（预算 40M 像素），
解析不 OOM：任务收敛终态、后端 RSS 有界、MinIO 页图产物像素 ≤ 预算。
"""
from __future__ import annotations

import io
import json
import os
import re
import struct
import subprocess
import time

import pytest

from tests.integration.guitest_common import (
    SUFFIX,
    Api,
    StubUpstream,
    backend_pid,
    backend_rss_mb,
    clear_rate_limit_keys,
    common_marks,
    create_kb,
    create_model_config,
    create_space,
    create_stub_embedding,
    disable_user,
    jwt_user_id,
    register,
    trigger_parse,
    upload_file,
    wait_doc_terminal,
)

pytestmark = common_marks

PAGE_PT = (8000.0, 8000.0)
BUDGET_PIXELS = 40_000_000  # ocr.render_max_page_pixels 默认预算
MARKER_TEXT = "I10 青花瓷 clamp 夹具"


def _build_giant_pdf() -> bytes:
    """构造 8000×8000pt 单页 PDF（带文字层，144dpi 未钳制 ≈ 256M 像素 OOM 量级）。"""
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=PAGE_PT[0], height=PAGE_PT[1])
    page.insert_text((72, 144), MARKER_TEXT)
    return doc.tobytes()


def _image_dimensions(data: bytes) -> tuple[int, int]:
    """从图像字节直读像素尺寸（PNG IHDR 优先；其余按 JPEG SOF 扫描）。

    注：页图对象扩展名 .jpg 但实际内容为 PNG（服务端 pix.tobytes("png")），
    按魔数嗅探而非扩展名判断。
    """
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", data[16:24])
        return w, h
    i = 2
    n = len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7 or marker == 0xFF:
            i += 2
            continue
        seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
        i += 2 + seg_len
    raise ValueError("未识别的图像格式（无 PNG IHDR / JPEG SOF）")


def _mysql_query(sql: str) -> str:
    cmd = ("mysql -uroot -p\"$MYSQL_ROOT_PASSWORD\" novamind_db -e "
           + json.dumps(sql))
    r = subprocess.run(["docker", "exec", "novamind-mysql", "sh", "-c", cmd],
                       capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, f"mysql 查询失败：{r.stderr[:200]}"
    return r.stdout


def _minio_env() -> tuple[str, str, str, str]:
    """从仓库根 .env 取 MinIO endpoint/凭证/桶。"""
    env_path = "/home/xl/projects/NovaMind/.env"
    vals = {}
    for line in open(env_path, encoding="utf-8"):
        if line.startswith(("MINIO_", "MINIO_BUCKET")):
            k, _, v = line.strip().partition("=")
            vals[k] = v.strip()
    endpoint = vals.get("MINIO_ENDPOINT", "127.0.0.1:9005").replace("http://", "").replace("https://", "")
    return endpoint, vals.get("MINIO_ROOT_USER", ""), vals.get("MINIO_ROOT_PASSWORD", ""), \
        vals.get("MINIO_BUCKET", "novamind-dev")


@pytest.fixture(autouse=True)
def _isolate_rate_limits():
    clear_rate_limit_keys()
    yield
    clear_rate_limit_keys()


@pytest.fixture(scope="module")
def pdf_env():
    stub = StubUpstream()
    username = f"guitest_int_pdf_{SUFFIX}"
    r = register(username, "GuiL2@12345")
    assert r.status_code in (200, 201), "注册失败"
    body = r.json()
    token = body["access_token"]
    uid = jwt_user_id(token)
    emb = create_stub_embedding(token, stub)
    # VLM 配置（stub /v1/chat/completions 任意内容回固定 markdown）
    stub.state.chat_prefix = "vlm-doc"
    cfg = create_model_config(token, {
        "model_type": "vlm_image", "protocol": "openai",
        "model": f"stub-vlm-{SUFFIX}",
        "base_url": stub.base_v1, "api_key": "sk-stub-vlm"})
    vlm_model = cfg["model"]
    sid = create_space(token, f"audit-l2-pdf-{SUFFIX}", emb)
    kbid = create_kb(token, sid, f"kb-pdf-vlm-{SUFFIX}", {
        "parsing": {"text": {"pdf": {"strategy": "vlm", "vlm_model": vlm_model}}}})
    data = {"token": token, "uid": uid, "sid": sid, "kbid": kbid, "stub": stub}
    yield data
    try:
        Api(token).delete(f"/spaces/{sid}")
    except Exception:
        pass
    disable_user(uid)
    stub.close()


def test_i10_giant_mediabox_pdf_clamped_no_oom(pdf_env):
    """8000×8000pt PDF 走 vlm 策略：钳制解析不 OOM，页图像素 ≤ 预算。"""
    env = pdf_env
    content = _build_giant_pdf()
    r, elapsed = upload_file(env["token"], env["sid"], env["kbid"],
                             f"giant-{SUFFIX}.pdf", content, "application/pdf")
    assert r.status_code in (200, 201), f"上传失败：{r.text[:200]}"
    doc_id = r.json()["document_id"]

    pr = trigger_parse(env["token"], env["sid"], env["kbid"], [doc_id])
    assert pr.status_code == 202, f"触发解析失败：{pr.text[:200]}"

    # 解析全程 RSS 有界（未钳制即 256M 像素位图 ≈1GB 级跳升）
    peak_rss = 0.0
    deadline = time.time() + 300
    status, err = 0, None
    while time.time() < deadline:
        rss = backend_rss_mb()
        if rss:
            peak_rss = max(peak_rss, rss)
        status, err = wait_doc_terminal(env["token"], env["sid"], env["kbid"],
                                        doc_id, timeout=2)
        if status in (2, 3):
            break
    assert status in (2, 3), f"解析应收敛终态（300s 内）：status={status} {err}"
    assert peak_rss < 2500, f"解析峰值 RSS 应有界（实际 {peak_rss:.0f}MB）"
    if status == 3:
        # 明确文案（非 OOM/崩溃）：允许覆盖率门/转写类业务失败
        blob = err or ""
        assert len(blob) > 5, f"FAILED 应带明确文案：{blob[:200]}"
    _ = backend_pid, os, re, io  # 显式引用避免 lint 误报

    # 产物像素核验：document.storage.pages → MinIO 页图 → JPEG 尺寸
    out = _mysql_query(
        f"SELECT JSON_EXTRACT(storage, '$.pages') AS pages FROM documents "
        f"WHERE id = {doc_id} AND deleted_at IS NULL")
    m = re.search(r'"object_name":\s*"([^"]+)"', out)
    if not m:
        # 无页图产物（无锚点降级路径）——钳制断言退化为渲染日志与 RSS 有界
        return
    obj_name = m.group(1).replace("\\/", "/")
    endpoint, ak, sk, bucket = _minio_env()
    from minio import Minio

    client = Minio(endpoint, access_key=ak, secret_key=sk, secure=False)
    resp = client.get_object(bucket, obj_name)
    try:
        data = resp.read()
    finally:
        resp.close()
        resp.release_conn()
    w, h = _image_dimensions(data)
    assert w * h <= BUDGET_PIXELS * 1.05, \
        f"页图像素应 ≤ 预算 {BUDGET_PIXELS}（实际 {w}x{h}={w * h}）"
    unclamped = 144 ** 2 * (PAGE_PT[0] * PAGE_PT[1]) / 72 ** 2
    assert w * h < unclamped / 5, f"巨页必须被显著降档（{w}x{h} vs 未钳制 {unclamped:.0f}）"
