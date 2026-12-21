"""qwen3.5-ocr 客户端层：OpenAI responses 与 DashScope 双通路归一。

两条通路（协议由调用方经路由决定，本模块只管通路实现与归一）：
- document_parsing：OpenAI 兼容 responses API，base64 PDF input_file 直传，
  返回版面 layouts（块类型/坐标/页码/markdownContent）——信息最全；
- multi_lan：DashScope MultiModalConversation 单图识别，返回纯文本。

并发语义（批次 6.3）：api_key 恒经 ``MultiModalConversation.call(api_key=...)``
per-call 传递，不依赖全局态；base_http_api_url 是 SDK 唯一的进程级全局且
无 per-call 透传——SDK 默认值与本模块标准百炼地址恒相同，因此标准场景
不再每次 configure 写全局（与 ASR Paraformer 并发的互踩窗口根除）；仅当
配置了非默认私有化地址时才写全局并记 warning（该场景与 ASR 并发仍有
互踩窗口，属 SDK 限制）。
"""
from __future__ import annotations

import asyncio
import base64
import logging
import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from novamind.engines.document.media.ocr.blocks import (
    OcrBlock,
    OcrResult,
    bbox_from_quad,
)

logger = logging.getLogger(__name__)

# PDF 渲页默认 DPI。300dpi 相比 200dpi 对扫描件公式识别提升显著
# （范数 ||·|| 误识率大幅下降），降档只能省内存不应默认牺牲精度。
DEFAULT_RENDER_DPI = 300

# 单页渲染像素预算（M-08）：超巨 MediaBox 页按几何折算 dpi 上限，渲染
# 只降精度不拒收。默认 40M 像素 ≈ A2@300dpi 不降档；按实测 RSS ≈6MB/百万
# 像素折算，单页峰值 ≈240MB。0 = 不限（不推荐）。
DEFAULT_MAX_PAGE_PIXELS = 40_000_000

# 列表版渲染的页图字节总量上限：超过即拒收（流式消费方不受此限）。
# 512MB 按「OCR 300dpi 单页峰值 240MB × 2 页余量」量级推导，防多巨页
# 文档整本驻留拖垮 worker。
RENDER_MAX_TOTAL_BYTES = 512 * 1024 * 1024

# MuPDF 渲染硬顶（第二道收口）：本仓 PyMuPDF 1.28.0（MuPDF 1.29）对像素
# 总量超限的渲染直接抛 FzErrorLimit("Overly large image")——实测边界
# ∈ (356.8M, 361M] 总像素（8000×8000pt 页 dpi=170/171 二分）。取 350M
# 硬顶留约 3% 余量，防预算为 0 或超大预算时把可解析文档变成渲染崩溃。
_MUPDF_MAX_RENDER_PIXELS = 350_000_000


class OcrFileInvalidError(RuntimeError):
    """PDF/图片损坏、加密或格式不支持（永久性，重试不可能成功）。"""


class OcrRequestError(RuntimeError):
    """OCR 服务调用失败（网络/超时/非 2xx/响应畸形），瞬时性可重试。"""


@dataclass(frozen=True)
class OcrEngineConfig:
    """引擎层 OCR 配置（宿主从 YAML 构造注入；引擎不读 setting）。

    发包模式：api_key/model/两个 base_url 均无默认值——外部服务端点、
    模型名、凭据是宿主（部署）事实，不内嵌引擎包；缺省由宿主构造时
    显式传入（唯一构造点 ``build_engine_ocr_config``），引擎在请求时
    对空值显式报错，不兜底。
    """

    api_key: str = ""
    model: str = ""
    openai_base_url: str = ""
    dashscope_base_url: str = ""
    render_dpi: int = DEFAULT_RENDER_DPI
    # 单页渲染像素预算（防 OOM：按页面几何折算 dpi 上限）；0 = 不限
    max_page_pixels: int = DEFAULT_MAX_PAGE_PIXELS
    timeout: int = 120


# multi_lan 单图通路支持的图片 MIME（扩展名 → MIME）
MIME_BY_EXT: dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "bmp": "image/bmp",
}


def extract_pdf_page_texts(file_content: bytes) -> list[str]:
    """PDF 字节逐页提取文字层文本（同步，调用方负责 to_thread 隔离）。

    VLM 转写线的覆盖率自检真值来源：电子版 PDF 文字层与页一一对应；
    扫描件文字层为空串（自检自然退化为哨兵模式）。

    Args:
        file_content: PDF 文件字节。

    Returns:
        逐页文字层文本列表（与页序一致；空页为空串）。

    Raises:
        OcrFileInvalidError: 文件损坏、加密或非 PDF。
    """
    import fitz

    try:
        doc = fitz.open(stream=file_content, filetype="pdf")
    except Exception as exc:
        raise OcrFileInvalidError(f"PDF 打开失败（损坏或加密）: {exc}") from exc
    texts: list[str] = []
    try:
        for page in doc:
            texts.append(page.get_text("text") or "")
    finally:
        doc.close()
    return texts


def _clamped_render_dpi(page, dpi: int, max_page_pixels: int) -> int:
    """按页面几何与像素预算折算渲染 dpi 上限（M-08 失败方向安全）。

    判据（第一性原理）：像素总量 = dpi²·(w_pt·h_pt)/72²，预算超限页取
    ``dpi_cap = 72·√(budget/(w·h))``——只降精度不拒收；再与 MuPDF 总像素
    硬顶（``_MUPDF_MAX_RENDER_PIXELS``）取 min 作第二道收口。页面几何异常
    （零面积）时原样返回，不猜。

    Args:
        page: 已打开的 fitz 页对象。
        dpi: 期望渲染 DPI。
        max_page_pixels: 单页像素预算；<=0 表示不限（仍受 MuPDF 硬顶约束）。

    Returns:
        实际应使用的 DPI（>=1）。
    """
    if dpi <= 0:
        return dpi
    rect = page.rect
    w_pt, h_pt = float(rect.width), float(rect.height)
    if w_pt <= 0 or h_pt <= 0:
        return dpi
    area = w_pt * h_pt
    effective = float(dpi)
    if max_page_pixels > 0:
        effective = min(effective, 72.0 * math.sqrt(max_page_pixels / area))
    effective = min(effective, 72.0 * math.sqrt(_MUPDF_MAX_RENDER_PIXELS / area))
    return max(1, int(effective))


def iter_render_pdf_page_images(
    file_content: bytes,
    dpi: int = DEFAULT_RENDER_DPI,
    max_page_pixels: int = DEFAULT_MAX_PAGE_PIXELS,
) -> Iterator[tuple[bytes, int]]:
    """PDF 字节逐页渲染为 PNG 的流式生成器（同步，调用方负责 to_thread 隔离）。

    渲染一页→产出→位图即释放，页图不整本驻留；每页渲染前按像素预算钳制
    DPI（超巨 MediaBox 页只降精度不拒收，失败方向安全）。

    Args:
        file_content: PDF 文件字节。
        dpi: 期望渲染分辨率。
        max_page_pixels: 单页像素预算；<=0 表示不限。

    Yields:
        (png_bytes, page_num)，page_num 0-based 按文档页序。

    Raises:
        OcrFileInvalidError: 文件损坏、加密或非 PDF。
    """
    import fitz

    try:
        doc = fitz.open(stream=file_content, filetype="pdf")
    except Exception as exc:
        raise OcrFileInvalidError(f"PDF 打开失败（损坏或加密）: {exc}") from exc
    try:
        for i, page in enumerate(doc):
            pix = page.get_pixmap(dpi=_clamped_render_dpi(page, dpi, max_page_pixels))
            yield (pix.tobytes("png"), i)
    finally:
        doc.close()


def render_pdf_page_images(
    file_content: bytes,
    dpi: int = DEFAULT_RENDER_DPI,
    *,
    max_page_pixels: int = DEFAULT_MAX_PAGE_PIXELS,
    max_total_bytes: int = RENDER_MAX_TOTAL_BYTES,
) -> list[tuple[bytes, int]]:
    """PDF 字节逐页渲染为 PNG 列表（同步，调用方负责 to_thread 隔离）。

    每页按像素预算钳制 DPI；页图字节总量超 ``max_total_bytes`` 时整单拒收
    （列表版需全量驻留，多巨页文档应在渲染中途尽早失败而非耗尽内存）。
    流式消费方请用 ``iter_render_pdf_page_images``。

    Args:
        file_content: PDF 文件字节。
        dpi: 期望渲染分辨率（300dpi 对公式识别显著优于 200dpi）。
        max_page_pixels: 单页像素预算；<=0 表示不限。
        max_total_bytes: 页图字节总量上限；<=0 表示不限。

    Returns:
        [(png_bytes, page_num)] 列表，page_num 0-based 按文档页序。

    Raises:
        OcrFileInvalidError: 文件损坏、加密、非 PDF，或页图总量超限。
    """
    pages: list[tuple[bytes, int]] = []
    total = 0
    gen = iter_render_pdf_page_images(file_content, dpi, max_page_pixels)
    try:
        for png_bytes, page_num in gen:
            total += len(png_bytes)
            if max_total_bytes > 0 and total > max_total_bytes:
                raise OcrFileInvalidError(
                    f"PDF 页图总量超限（>{max_total_bytes // (1024 * 1024)}MB），"
                    "疑似超巨页文档，拒收解析"
                )
            pages.append((png_bytes, page_num))
    finally:
        gen.close()
    return pages


def _extract_ocr_result(payload: dict[str, Any]) -> dict[str, Any]:
    """从 responses 响应 dict 中防御性提取 ocr_result。

    ocr_result 是端点扩展字段（非 SDK 标准类型），不依赖强类型访问；
    遍历 output → content 找到第一个含 ocr_result 的元素。
    """
    for item in payload.get("output") or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content") or []:
            if isinstance(content, dict) and isinstance(content.get("ocr_result"), dict):
                return content["ocr_result"]
    raise OcrRequestError("OCR 响应中未找到 ocr_result 字段（端点契约漂移或任务不支持）")


def _normalize_layouts(ocr_result: dict[str, Any]) -> list[OcrBlock]:
    """document_parsing 的 layouts 列表归一为 OcrBlock 列表。

    清洗规则：type 白名单外归 text；pageNum 不可解析或负值钳 0；
    markdownContent 优先、text 兜底；双空块丢弃（空坐标不丢块）。
    """
    blocks: list[OcrBlock] = []
    for layout in ocr_result.get("layouts") or []:
        if not isinstance(layout, dict):
            continue
        block_type = layout.get("type")
        if block_type not in ("title", "text", "formula"):
            block_type = "text"
        try:
            page_num = int(layout.get("pageNum") or 0)
        except (TypeError, ValueError):
            page_num = 0
        page_num = max(page_num, 0)
        markdown = (layout.get("markdownContent") or "").strip()
        text = (layout.get("text") or "").strip()
        if not markdown and not text:
            continue
        blocks.append(
            OcrBlock(
                block_type=block_type,
                page_num=page_num,
                bbox=bbox_from_quad(layout.get("pos")),
                text=text,
                markdown=markdown,
            )
        )
    return blocks


async def parse_document_with_qwen_ocr(*, file_content: bytes, config: OcrEngineConfig) -> OcrResult:
    """document_parsing 通路：OpenAI responses API 整本 PDF 直传。

    Args:
        file_content: PDF 文件字节（base64 后整体上传，单请求上限由服务端约束）。
        config: 引擎配置（api_key/openai_base_url/model/timeout）。

    Returns:
        归一化 OcrResult（blocks 带版面结构；MD 渲染用 render_markdown()）。

    Raises:
        OcrRequestError: 网络失败、超时、非 2xx、响应缺 ocr_result。
    """
    if not config.model or not config.api_key or not config.openai_base_url:
        # 与 multi_lan 通路同款显式校验：空配置由 OpenAI SDK 报错时信息不友好
        # 且与 OcrEngineConfig「请求时对空值显式报错」的承诺不符（红队 P2-3）
        raise OcrRequestError(
            "OCR document_parsing 配置缺失：model/api_key/openai_base_url "
            "必须由宿主透传（OcrEngineConfig），当前为空"
        )

    from openai import OpenAI

    b64 = base64.b64encode(file_content).decode("ascii")
    client = OpenAI(
        api_key=config.api_key,
        base_url=config.openai_base_url,
        timeout=config.timeout,
    )

    def _call() -> dict[str, Any]:
        response = client.responses.create(
            model=config.model,
            input=[{
                "role": "user",
                "content": [{
                    "type": "input_file",
                    "file_data": f"data:application/pdf;base64,{b64}",
                }],
            }],
            extra_body={"ocr_options": {"task": "document_parsing"}},
        )
        return response.model_dump()

    try:
        payload = await asyncio.to_thread(_call)
    except OcrRequestError:
        raise
    except Exception as exc:
        raise OcrRequestError(f"OCR document_parsing 请求失败: {exc}") from exc

    ocr_result = _extract_ocr_result(payload)
    blocks = _normalize_layouts(ocr_result)
    page_count = max((b.page_num for b in blocks), default=-1) + 1
    return OcrResult(blocks=blocks, page_count=page_count, model=config.model, protocol="openai")


def _extract_multi_lan_text(output: Any) -> str:
    """DashScope multi_lan 响应提取纯文本：收集所有 text 字段拼接。"""
    parts: list[str] = []
    try:
        choices = output["choices"]
        content = choices[0]["message"].content
        for piece in content:
            if isinstance(piece, dict) and piece.get("text"):
                parts.append(piece["text"])
    except (KeyError, IndexError, AttributeError, TypeError) as exc:
        # 红队 P2-3：畸形响应此前降级 str(output)——整个响应 dump 会流进
        # chunk 污染正文与向量。失败方向改为显式报错（瞬时性，调用方可重试）
        logger.warning("multi_lan 响应结构异常: %.200s", str(output))
        raise OcrRequestError(f"DashScope multi_lan 响应结构异常: {exc}") from exc
    return "\n".join(p for p in (part.strip() for part in parts) if p)


async def recognize_image_with_qwen_ocr(
    *, image_bytes: bytes, mime_type: str, config: OcrEngineConfig
) -> OcrResult:
    """multi_lan 通路：DashScope MultiModalConversation 单图识别。

    Args:
        image_bytes: 图片字节。
        mime_type: 图片 MIME 类型。
        config: 引擎配置（api_key/dashscope_base_url/model/timeout）。

    Returns:
        归一化 OcrResult（单 text 块；无版面结构）。

    Raises:
        OcrRequestError: SDK 调用失败或响应非成功状态。
    """
    from novamind.engines.document.media.vlm import build_image_data_url
    from novamind.shared.ai_models.asr.dashscope_client import configure_dashscope

    def _call() -> str:
        from dashscope import MultiModalConversation

        if not config.model or not config.api_key:
            raise OcrRequestError(
                "OCR multi_lan 配置缺失：model/api_key 必须由宿主透传（OcrEngineConfig），当前为空"
            )

        # api_key 恒 per-call 传递；base url 仅在偏离 SDK 默认（私有化部署）时
        # 写全局——标准百炼场景与 ASR 并发的全局互踩窗口由此根除（批次 6.3）
        if config.dashscope_base_url and config.dashscope_base_url.rstrip("/") != "https://dashscope.aliyuncs.com/api/v1":
            configure_dashscope(config.api_key, config.dashscope_base_url)
            logger.warning(
                "OCR 使用非默认 DashScope 地址（私有化部署），base url 为进程级全局，"
                "与 ASR Paraformer 并发时存在互踩窗口"
            )
        response = MultiModalConversation.call(
            api_key=config.api_key or None,
            model=config.model,
            messages=[{
                "role": "user",
                "content": [{
                    "image": build_image_data_url(image_bytes, mime_type),
                    "min_pixels": 3072,
                    "max_pixels": 8388608,
                    "enable_rotate": False,
                }],
            }],
            ocr_options={"task": "multi_lan"},
            timeout=config.timeout,
        )
        if getattr(response, "status_code", None) not in (None, 200):
            raise OcrRequestError(
                f"OCR multi_lan 请求失败: [{response.status_code}] {response.message}"
            )
        return _extract_multi_lan_text(response.output)

    try:
        text = await asyncio.to_thread(_call)
    except OcrRequestError:
        raise
    except Exception as exc:
        raise OcrRequestError(f"OCR multi_lan 请求失败: {exc}") from exc

    block = OcrBlock(block_type="text", page_num=0, text=text)
    return OcrResult(
        blocks=[block], page_count=1, model=config.model, protocol="dashscope", raw_pages=[text]
    )
