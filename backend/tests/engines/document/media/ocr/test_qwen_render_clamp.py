"""qwen 渲染预算钳制回归（M-08）：巨页按几何折算 dpi、总量超限拒收、正常页不降档。

判据第一性原理：像素总量 = dpi²·(w_pt·h_pt)/72²，超预算页取
dpi_cap = 72·√(budget/(w·h))——只降精度不拒收（失败方向安全）。
"""
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[4]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import pytest

pytestmark = pytest.mark.unit

from novamind.engines.document.media.ocr.qwen import (
    DEFAULT_MAX_PAGE_PIXELS,
    OcrFileInvalidError,
    render_pdf_page_images,
)


def _pdf_with_pages(sizes_pt: list[tuple[float, float]]) -> bytes:
    """构造指定 MediaBox 尺寸（pt）的多页 PDF 字节。"""
    import fitz

    doc = fitz.open()
    for w, h in sizes_pt:
        page = doc.new_page(width=w, height=h)
        page.insert_text((36, 72), "渲页预算钳制夹具")
    return doc.tobytes()


def _png_dimensions(png_bytes: bytes) -> tuple[int, int]:
    """从 PNG IHDR 块直读像素尺寸（8 字节签名 + 4 长度 + 4 "IHDR" 之后即宽高）。"""
    import struct

    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n", "夹具产出应为 PNG"
    width, height = struct.unpack(">II", png_bytes[16:24])
    return width, height


def test_giant_mediabox_clamped_to_budget():
    """8000×8000pt 巨页 @300dpi → dpi 被钳制，产出像素 ≤ 预算（只降精度不拒收）。"""
    content = _pdf_with_pages([(8000, 8000)])
    pages = render_pdf_page_images(content, 300)
    assert len(pages) == 1, "钳制是降精度不是拒收，巨页仍应产出"
    width, height = _png_dimensions(pages[0][0])
    assert width * height <= DEFAULT_MAX_PAGE_PIXELS, "钳制后像素必须落在预算内"
    unclamped = 300**2 * (8000 * 8000) / 72**2  # ≈1.11G 像素（未钳制即 OOM 量级）
    assert width * height < unclamped / 10, "300dpi 巨页必须被显著降档"


def test_multi_giant_pages_total_bytes_rejected():
    """列表版页图总量超 max_total_bytes → OcrFileInvalidError 拒收（不耗尽内存）。"""
    content = _pdf_with_pages([(8000, 8000), (8000, 8000)])
    with pytest.raises(OcrFileInvalidError, match="总量超限"):
        render_pdf_page_images(
            content,
            300,
            max_page_pixels=1_000_000,  # 小预算让钳制后渲染保持轻量
            max_total_bytes=1,  # 任何非空页图必超：确定性触发拒收分支
        )


def test_a4_at_300dpi_not_clamped():
    """A4 @300dpi ≈ 8.7M 像素 ≤ 40M 预算 → 尺寸等于 300dpi 等效像素，不被钳制。"""
    content = _pdf_with_pages([(595, 842)])
    pages = render_pdf_page_images(content, 300)
    width, height = _png_dimensions(pages[0][0])
    expected_w = round(595 * 300 / 72)
    expected_h = round(842 * 300 / 72)
    assert abs(width - expected_w) <= 1 and abs(height - expected_h) <= 1, (
        f"A4 页不应被预算钳制降档: {(width, height)} vs 300dpi 等效 "
        f"{(expected_w, expected_h)}"
    )


def test_streaming_generator_yields_pages_and_clamps():
    """流式生成器：页序正确逐页产出；预算透传生效（巨页被钳、A4 不钳）。"""
    from novamind.engines.document.media.ocr.qwen import iter_render_pdf_page_images

    content = _pdf_with_pages([(8000, 8000), (595, 842)])
    outs = list(iter_render_pdf_page_images(content, 300))
    assert [num for _blob, num in outs] == [0, 1], "页号应按文档页序 0 基递增"
    w_giant, h_giant = _png_dimensions(outs[0][0])
    assert w_giant * h_giant <= DEFAULT_MAX_PAGE_PIXELS, "巨页应被钳制"
    w_a4, h_a4 = _png_dimensions(outs[1][0])
    assert w_a4 * h_a4 > 5_000_000, "A4 页在默认预算下不应被降档"


def test_zero_budget_keeps_mupdf_hard_ceiling():
    """预算 0 = 不限预算，但仍受 MuPDF 总像素硬顶约束（防 FzErrorLimit 崩渲染）。"""
    content = _pdf_with_pages([(8000, 8000)])
    pages = render_pdf_page_images(content, 300, max_page_pixels=0)
    width, height = _png_dimensions(pages[0][0])
    # 300dpi 裸渲染 ≈1.11G 像素必触发 FzErrorLimit；硬顶 350M 之下应成功产出
    assert width * height <= 350_000_000, "硬顶内渲染不得抛错或超限"
    assert width * height > 300_000_000, "硬顶应贴住 MuPDF 边界而非过早降档"
