"""DeepDoc PDF 解析器：含 OCR / 版面分析的完整 PDF 处理。"""
from __future__ import annotations

import gc
import logging
import os
import re
import unicodedata
from collections.abc import Sequence

# Adapted around RAGFlow deepdoc/parser/pdf_parser.py class layout.
from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import Path
from statistics import median
from types import SimpleNamespace
from typing import Any

import numpy as np
import pdfplumber
from novamind.engines.document.contracts import make_figure_region
from novamind.engines.document.exceptions import EncryptedDocumentError
from novamind.engines.document.integrations.deepdoc.core.document_model import (
    document_salt,
    figure_placeholder,
)
from novamind.engines.document.integrations.deepdoc.core.models import (
    DeepDocParseResult,
    strip_position_tags,
)
from novamind.engines.document.integrations.deepdoc.formula_recognition import (
    get_formula_model_status,
    load_formula_recognizer,
)
from novamind.engines.document.integrations.deepdoc.page_filter import PageNoiseFilter

# pdfplumber/pdfminer 非线程安全：上游在 sys.modules 里挂全局 Lock 串行化所有
# pdfplumber 访问（vendor L53-55）。fork 的解析在 asyncio.to_thread 线程池里跑，
# max_jobs>1 时多任务并发 open/抽字符，无锁会触发 pdfminer 并发崩溃/数据错乱。
# 语义与上游一致：只串行化 pdfplumber 进入段，解析主体（渲染/OCR）不在锁内。
# 锁实例在 _pdfplumber_sync（独立微模块防循环 import），pdf_plain 共用同一把。
from novamind.engines.document.integrations.deepdoc.parsers._pdfplumber_sync import (
    _pdfplumber_lock,
)
from novamind.engines.document.integrations.deepdoc.parsers.pdf_plain import RAGFlowPlainPdfParser
from novamind.engines.document.integrations.deepdoc.pdf_artifacts import PdfArtifactExtractor
from novamind.engines.document.integrations.deepdoc.pdf_layout import PdfLayoutExtractor
from novamind.engines.document.integrations.deepdoc.runtime_settings import get_settings
from novamind.engines.document.integrations.deepdoc.scan_preprocess import (
    deskew_image,
    scan_zoom_cap,
)
from novamind.engines.document.integrations.deepdoc.updown_concat import UpDownConcatMerger
from novamind.engines.document.integrations.deepdoc.vendor.ragflow.pdf_parser import (
    RAGFlowPdfParser as _VendoredRAGFlowPdfParser,
)
from novamind.engines.document.integrations.deepdoc.vision.recognizer import Recognizer
from novamind.engines.document.integrations.deepdoc.vision_runtime import get_vision_health_status
from novamind.shared.logging import get_logger

# PUA 出口归一化（与 deepdoc plain / 通用 reader 共用同一语境化规则）。
from novamind.shared.utils.text_utils import normalize_pua_text
from PIL import Image

# Structured logger (structlog BoundLogger) — accepts key=value context kwargs
# and renders JSON. Do NOT use stdlib ``logging.info(msg, key=val)`` here: stdlib
# Logger._log() rejects arbitrary kwargs and raises TypeError at the call site.
logger = get_logger(__name__)


class LayoutInferenceError(RuntimeError):
    """版面识别推理失败（模型加载或 forward 异常）。

    发包纪律：引擎不做「回退启发式」的降级决策——降级到启发式布局是业务
    选择。调用方经 ``model_failure_policy`` 显式声明策略：
    ``"heuristic_fallback"``（默认，保持既有行为）由引擎在失败窗调用注入的
    启发式计算继续；``"raise"`` 时本异常直接上抛，由宿主决定重试/失败/换路。
    """


class FormulaModelUnavailableError(RuntimeError):
    """公式识别模型不可用（目录缺失/文件不完整）。

    发包纪律：模型缺失时引擎不做「保留 OCR 文本继续」的降级决策——
    公式输出质量下降是业务可感知的损失，是否接受由调用方经
    ``formula_failure_policy`` 显式声明：``"keep_ocr_text"``（默认，保持
    既有行为）引擎返回空公式结果；``"raise"`` 时本异常上抛由宿主决策。
    """


@dataclass(slots=True)
class DeepDocPdfBox:
    """DeepDoc PDF 文本框：页局部坐标的最小排版单元（行级）。
    
    字段语义：page 为 1-based 页码；x0/x1/top/bottom 为页内点坐标
    （top 从页顶起算）；col_id 为双栏检测的列号（0=未分栏/单栏）；
    position_tag 为 ``@@page\tx0\tx1\ttop\tbottom##`` 坐标标记，
    前端按它做高亮定位；positions 为 [page,x0,x1,top,bottom] 列表；
    layout_type/layoutno 为版面类型与编号（text/title/table/figure 等）。
    """
    page: int
    x0: float
    x1: float
    top: float
    bottom: float
    text: str
    col_id: int = 0
    position_tag: str = ""
    positions: list[list[float]] | None = None
    layout_type: str = ""
    layoutno: str = ""

    @property
    def height(self) -> float:
        """框高（bottom-top，非负）。"""
        return max(self.bottom - self.top, 0.0)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 dict（含全部字段，供 metadata 落盘）。"""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DeepDocPdfBox:
        """从 dict 反序列化（兼容 page/page_number 双键名）。
        
        Raises:
            KeyError: 缺 x0/x1/top/bottom 任一必需坐标键。
        """
        positions = data.get("positions")
        return cls(
            page=int(data.get("page_number", data.get("page", 0))),
            x0=float(data["x0"]),
            x1=float(data["x1"]),
            top=float(data["top"]),
            bottom=float(data["bottom"]),
            text=str(data.get("text", "")),
            col_id=int(data.get("col_id", 0)),
            position_tag=str(data.get("position_tag", "")),
            positions=[list(pos) for pos in positions] if positions else None,
            layout_type=str(data.get("layout_type", "")),
            layoutno=str(data.get("layoutno", "")),
        )

    def line_tag(self) -> str:
        """生成坐标标记字符串（前端定位与 chunk 出处追溯用）。"""
        return f"@@{self.page}\t{self.x0:.1f}\t{self.x1:.1f}\t{self.top:.1f}\t{self.bottom:.1f}##"


# pdfminer 未映射 CID 的占位形态（上游 pdf_parser._CID_PATTERN 同款）。
_CID_PATTERN = re.compile(r"\(cid\s*:\s*\d+\s*\)")


# 有文字层页的渲染 zoom（上游统一 zoomin=3；fork 默认 2 是低内存开发机的
# 历史印记——文本来自 pdfplumber、像素仅供 det 检测，但 CID 乱码框的回退
# OCR 恰恰从该渲染图 crop 识别，zoom=2 压低 33% DPI 影响其精度）。生产
# 环境可设 DEEPDOC_TEXT_PAGE_ZOOM=3 对齐上游精度（内存代价：每页渲染
# buffer ×2.25）。合法范围 2-4，越界回退默认。
TEXT_PAGE_ZOOM_ENV = "DEEPDOC_TEXT_PAGE_ZOOM"


def _text_page_zoom() -> int:
    """读取有文字层页的渲染 zoom（环境变量可配，默认 2，合法 2-4）。"""
    raw = str(get_settings().text_page_zoom or "").strip()
    if not raw:
        return 2
    try:
        value = int(raw)
    except ValueError:
        logger.warning("DeepDoc %s 非法值 %r，回退默认 2", TEXT_PAGE_ZOOM_ENV, raw)
        return 2
    if 2 <= value <= 4:
        return value
    logger.warning("DeepDoc %s=%d 超出合法范围 2-4，回退默认 2", TEXT_PAGE_ZOOM_ENV, value)
    return 2


# 分窗批处理的窗大小（页/窗）：渲染→OCR→layout→释放按窗滚动，内存驻留上限
# = 单窗 buffer（默认 16 页 @zoom=3 A4 ≈ 220MB），与文档总页数无关。设 1 即
# 逐页处理（内存最省、每窗一次 layout 推理调用开销最大）；设超大值等价旧的全量
# 驻留行为。16 与 layout 推理的 batch_size=16 对齐，窗即一个推理 batch。
RENDER_WINDOW_SIZE_ENV = "DEEPDOC_RENDER_WINDOW_SIZE"
_RENDER_WINDOW_DEFAULT = 16


def _render_window_size() -> int:
    """读取分窗批处理的窗大小（页/窗，默认 16，须 >=1）。
    
    窗即一个 layout 推理 batch，渲染 buffer 驻留上限与文档总页数无关。
    """
    raw = str(get_settings().render_window_size or "").strip()
    if not raw:
        return _RENDER_WINDOW_DEFAULT
    try:
        value = int(raw)
    except ValueError:
        logger.warning("DeepDoc %s 非法值 %r，回退默认 %d", RENDER_WINDOW_SIZE_ENV, raw, _RENDER_WINDOW_DEFAULT)
        return _RENDER_WINDOW_DEFAULT
    if value >= 1:
        return value
    logger.warning("DeepDoc %s=%d 非法（须 >=1），回退默认 %d", RENDER_WINDOW_SIZE_ENV, value, _RENDER_WINDOW_DEFAULT)
    return _RENDER_WINDOW_DEFAULT


class RAGFlowPdfParser(_VendoredRAGFlowPdfParser):
    """上游 RAGFlow PDF 解析器的适配层。

    基类是 RAGFlow `deepdoc/parser/pdf_parser.py` 的逐字 vendor
    （`vendor/ragflow/pdf_parser.py`，stub 装载见该包 `__init__`）：
    `_text_merge` / `_concat_downward` / `_naive_vertical_merge` /
    `_filter_forpages` / `_merge_with_same_bullet` / `__filterout_scraps` /
    `crop` / `get_position` 等直接继承上游真实现（fork 不再重写）。

    本适配层保留 fork 特有能力并组装 `_parse_full` 流水线：
    文字层融合（`_extract_fused_pages`，逐页 zoom + 内存释放）、公式识别
    （pix2text-mfr）、表格/图 artifact 抽取（PdfArtifactExtractor，
    替代上游 `_extract_table_figure`）、reading_order/chunk_structure
    metadata 契约、UpDownConcatMerger（xgb 段落合并真跑）与
    PageNoiseFilter（上游 `_filter_forpages` 之外的第二道脏页过滤）。

    对外契约（`__call__` 签名、DeepDocParseResult metadata、
    `__FIGURE_URL__` 占位符）保持与重构前一致；document_pipeline 与
    knowledge_space 侧零改动。
    """

    # 公式识别（pix2text-mfr）：layout 的 equation 区域 → LaTeX。
    # 这些阈值在 2026-09-15 spike 中用真实论文（62 个公式区域）标定。
    FORMULA_LAYOUT_SCORE_THR = 0.3  # equation 区域置信度低于此值不识别
    FORMULA_INLINE_WIDTH_RATIO = 0.3  # 区域宽度 < 30% 页宽 → 行内公式 $..$，否则块级 $$..$$
    FORMULA_BOX_CONTAIN_RATIO = 0.7  # 文字框 ≥70% 面积落入公式区域 → 视为公式内碎片剔除
    FORMULA_REGION_DEDUPE_RATIO = 0.8  # 区域 ≥80% 面积嵌套进另一区域 → 去重（整块+逐行拆分并存）
    FORMULA_CROP_PADDING = 4.0  # 公式裁剪外扩（PDF 点，防止笔画贴边被切）

    # 公式编号伪栏吸附（2026-12-04 用户实测 (1-2)~(1-5) 挤到页尾）：单栏论文
    # 的公式编号（如 "(1-2)"，居中公式同行右端）x0 高度一致，assign_columns
    # 按 x0 做 KMeans 聚类时会把整组编号聚成独立伪栏；阅读序键 col_id 优先
    # 于 top，编号被抽离公式行、沉到每页末尾堆叠。见 _absorb_equation_number_
    # pseudo_columns 的判据与吸附规则。
    EQUATION_NUMBER_PATTERN = re.compile(r"^[\(（]?(\d{1,3}[-.]\d{1,3})[\)）]?$")
    EQUATION_NUMBER_WIDTH_RATIO = 0.15  # 编号窄框：宽度 < 页宽 15%
    ABSORB_Y_CENTER_TOL = 1.5  # 纵向中心距容忍：1.5×编号框高

    # 页眉页脚判定排除：章节编号/标题开头的带内文本（"第N章 …"、"Chapter N …"、
    # "1.2 …"）是章节标题/章首导语而非页眉——模板化导语仅章号逐页变化，数字
    # 掩码归一后会与页眉同型误判（2026-12-04 单测捕获），统计前显式排除。
    CHAPTER_TITLE_PREFIX = re.compile(
        r"^(第\s*[0-9零一二三四五六七八九十百]+\s*[章节篇]"
        r"|[cC]hapter\s+\d+|\d+(\.\d+)+\s)"
    )

    def __init__(self):
        """初始化适配层组件；所有模型（OCR/layout/xgb/公式）全部惰性加载。
        
        有意不调 vendored super().__init__：那会构造即同步载模型并可能联网。
        此处自行落齐 vendored 属性契约（有对齐测试防漂移）。
        """
        # 有意不调 vendored super().__init__()：它会同步加载 OCR（构造即载
        # det/rec）与 xgb 模型并可能联网 snapshot_download。适配层保持惰性
        # 模型加载与「回退必须可见」语义，改为自行落齐 vendored 属性契约
        # （对照 vendored __init__ L70-104；有对齐测试防漂移）。xgb 真跑
        # 路径由 UpDownConcatMerger 承担（text_concat_model 懒加载）。
        self._plain_parser = RAGFlowPlainPdfParser()
        self._layout_extractor = PdfLayoutExtractor()
        self._layout_recognizer = None
        self._ocr = None
        self._updown_concat = UpDownConcatMerger()
        self._page_filter = PageNoiseFilter()
        self._artifact_extractor = PdfArtifactExtractor()
        self.page_images: list[Any] = []
        self.page_from = 0
        self.page_cum_height: list[float] = [0.0]
        self.page_layout: list[list[dict[str, Any]]] = []
        self.outlines: list[Any] = []
        self.pdf = None
        self.mean_height: list[float] = []
        self.mean_width: list[float] = []
        self.boxes: list[dict[str, Any]] = []
        self.lefted_chars: list[Any] = []
        self.garbages: dict[str, Any] = {}
        # vendored 属性契约：merges/filter 阶段读取的实例状态
        self.parallel_limiter = None
        self.column_num = 1
        self.is_english = False
        # 上游 `_extract_table_figure`/`_table_transformer_job`/`_ocr_rotated_tables`
        # 的表格任务状态（本适配层被 PdfArtifactExtractor 替代，保持为空即可）
        self.tb_cpns: list[Any] = []
        self.table_rotations: dict[Any, Any] = {}
        self.rotated_table_imgs: dict[Any, Any] = {}

    def _get_layout_recognizer(self):
        """懒加载并缓存版面识别器（YOLOv10 输出形状须配 4YOLOv10 后处理）。"""
        if self._layout_recognizer is None:
            # The hosted layout.onnx (InfiniFlow/deepdoc) is a YOLOv10 model whose
            # output is (batch, anchors, 6=[xywh,score,class]); LayoutRecognizer4YOLOv10
            # has the matching postprocess. Plain LayoutRecognizer's base postprocess
            # misreads that shape and IndexErrors. Mirrors RAGFlow's docker_stubs alias.
            from novamind.engines.document.integrations.deepdoc.vision.layout_recognizer import (
                LayoutRecognizer4YOLOv10 as LayoutRecognizer,
            )

            self._layout_recognizer = LayoutRecognizer()
        return self._layout_recognizer

    @staticmethod
    def _import_fitz():
        """懒导入 PyMuPDF（fitz）。"""
        import fitz

        return fitz

    @staticmethod
    def total_page_number(fnm, binary=None):
        """读 PDF 总页数；打开失败记日志并返回 0。

        Args:
            fnm: 文件路径（binary 为 None 时使用）。
            binary: 文件字节流；非 None 时优先于路径。

        Returns:
            总页数；打开失败为 0。
        """
        try:
            with _pdfplumber_lock, pdfplumber.open(fnm) if binary is None else pdfplumber.open(BytesIO(binary)) as pdf:
                total_page = len(pdf.pages)
            return total_page
        except Exception:
            logging.exception("total_page_number")
            return 0

    def _has_color(self, obj):
        """判断字符是否带颜色信息（灰度纯黑字符供乱码裁决参考）。"""
        if obj.get("ncs", "") == "DeviceGray":
            if obj.get("stroking_color") and obj.get("stroking_color")[0] == 1 and obj.get("non_stroking_color") and obj.get("non_stroking_color")[0] == 1:
                if re.match(r"[a-zT_\[\]\(\)-]+", obj.get("text", "")):
                    return False
        return True

    @staticmethod
    def _is_garbled_char(ch):
        """单字符是否为乱码特征（PUA/高位私用区/U+FFFD/控制符/未分配码位）。"""
        if not ch:
            return False
        cp = ord(ch)
        if 0xE000 <= cp <= 0xF8FF:
            return True
        if 0xF0000 <= cp <= 0xFFFFF:
            return True
        if 0x100000 <= cp <= 0x10FFFF:
            return True
        if cp == 0xFFFD:
            return True
        if cp < 0x20 and ch not in ("\t", "\n", "\r"):
            return True
        if 0x80 <= cp <= 0x9F:
            return True
        # 未分配（Cn）/代理对（Cs）码位：字体映射失败的另一形态（vendor 同款）。
        cat = unicodedata.category(ch)
        if cat in ("Cn", "Cs"):
            return True
        return False

    @classmethod
    def _is_garbled_text(cls, text):
        """文本乱码率是否 >=30%（字符级乱码占比）。"""
        if not text:
            return False
        garbled = sum(1 for ch in text if cls._is_garbled_char(ch))
        return garbled / max(len(text), 1) >= 0.3

    @staticmethod
    def _has_subset_font_prefix(fontname):
        """字体名是否带 XXXXXX+ 子集前缀（LaTeX 产出 PDF 的常态，单看必误报）。"""
        return bool(fontname and re.match(r"^[A-Z]{6}\+", str(fontname)))

    @classmethod
    def _is_garbled_by_font_encoding(cls, page_chars, *, require_garbled_chars: bool = False) -> bool:
        """子集字体编码可疑检测。

        ``require_garbled_chars=False``（默认，兼容旧行为）：子集字体 + 纯 ASCII
        字符占比 >= 50% 即可疑，供 ``_fuse_page`` 逐框裁决时与字符级乱码特征
        联合使用（两个信号叠加，误报率低）。

        ``require_garbled_chars=True``：额外要求样本里存在字符级乱码特征
        （PUA/CID/替换符），用于「清空整页文字层」这类重决策——单独的子集字体
        信号对现代 LaTeX 产出的 PDF 几乎必然误报（其字体全部带 ``XXXXXX+``
        子集前缀，表格/参考文献页又以 ASCII 为主）。
        """
        if not page_chars:
            return False
        suspicious = 0
        sample_size = min(len(page_chars), 200)
        has_garbled_chars = False
        for char in page_chars[:sample_size]:
            text = str(char.get("text", "") or "")
            fontname = char.get("fontname", "")
            if cls._has_subset_font_prefix(fontname) and text and all(ord(ch) < 128 for ch in text):
                suspicious += 1
            if any(cls._is_garbled_char(ch) for ch in text):
                has_garbled_chars = True
        if require_garbled_chars and not has_garbled_chars:
            return False
        return suspicious / max(sample_size, 1) >= 0.5

    @staticmethod
    def _raise_if_encrypted(filename: str | bytes | Path) -> None:
        """PDF 打开密码守卫：needs_pass 的文档页数据不可访问，尽早显式报错。

        权限密码（owner password，空用户密码可开）不拦——文字层可正常抽取，
        仅限制打印/复制等操作权限。fitz 的 needs_pass 即用户密码标记。
        fitz 打开本身失败（损坏 PDF 等）不在此报——加密检测是前置快检，
        打开类失败交给主管线按原有路径报错。
        """
        import fitz

        try:
            doc = (
                fitz.open(stream=filename, filetype="pdf")
                if isinstance(filename, bytes)
                else fitz.open(os.fspath(filename))
            )
        except Exception:
            return
        try:
            if doc.needs_pass:
                raise EncryptedDocumentError(
                    "PDF 文档已加密（打开密码保护），请解密后上传",
                    format_name="pdf",
                )
        finally:
            doc.close()

    def __call__(
        self,
        filename: str | bytes | Path,
        *,
        chunk_size: int = 1000,
        formula_recognition: bool | None = None,
        model_failure_policy: str = "raise",
    ) -> DeepDocParseResult:
        """解析 PDF 入口：文字层+OCR 融合全流水线（唯一策略）。

        Args:
            filename: 文件路径或 PDF 字节流。
            chunk_size: chunk 目标字符长度。
            formula_recognition: 是否启用公式识别；None 走配置默认。
            model_failure_policy: 模型不可用类失败策略："raise"（默认，抛
                LayoutInferenceError，不做静默降级）/ "heuristic_fallback"
                （失败窗回退启发式布局，layout_source 元数据可见）。

        Returns:
            DeepDocParseResult：full_text / chunks / metadata（含 reading_order、
            table_regions、figure_regions、chunk_structure 等契约键）。

        Raises:
            LayoutInferenceError: model_failure_policy="raise" 且版面推理失败。
        """
        source_desc = str(filename) if isinstance(filename, (str, Path)) else "<bytes>"
        # 内容绑定盐：figure 占位符防正文同形伪造（见 document_model 协议注释）
        self._figure_salt = document_salt(
            filename if isinstance(filename, bytes) else Path(filename).read_bytes()
        )
        self._raise_if_encrypted(filename)
        logger.info(
            "DeepDoc PDF 解析器开始",
            chunk_size=chunk_size,
            formula_recognition=formula_recognition,
            source=source_desc,
        )
        result = self._parse_full(
            filename, chunk_size=chunk_size, formula_recognition=formula_recognition,
            model_failure_policy=model_failure_policy,
        )
        logger.info(
            "DeepDoc PDF 解析器完成",
            char_count=len(result.full_text),
            chunk_count=len(result.chunks),
            metadata_keys=list(result.metadata.keys()) if result.metadata else [],
        )
        return result

    def parse_into_bboxes(
        self,
        filename: str | bytes | Path,
    ) -> list[DeepDocPdfBox]:
        """纯文字层快路径：不经 OCR/版面模型，逐页抽词成行并按列排序。
        
        输入路径或字节流；输出 DeepDocPdfBox 列表（每行一框）：page 为 1-based
        页码，x0/x1/top/bottom 为页内点坐标，text 已做 PUA 语境化归一，
        position_tag/positions 携带行坐标供前端高亮，col_id 为列号。
        本方法不做乱码检测与版面打标，适合仅需行级坐标的场景。
        """
        self._raise_if_encrypted(filename)
        pdf_source = str(filename) if not isinstance(filename, bytes) else BytesIO(filename)
        boxes: list[DeepDocPdfBox] = []
        with _pdfplumber_lock, pdfplumber.open(pdf_source) as pdf:
            for page_index, page in enumerate(pdf.pages, start=1):
                words = page.extract_words(
                    keep_blank_chars=False,
                    use_text_flow=False,
                    extra_attrs=[],
                ) or []
                page_lines = self._layout_extractor.extract_page_lines(words, page_number=page_index)
                for line in page_lines:
                    position_tag = self._line_tag(line)
                    boxes.append(
                        DeepDocPdfBox(
                            page=page_index,
                            x0=float(line["x0"]),
                            x1=float(line["x1"]),
                            top=float(line["top"]),
                            bottom=float(line["bottom"]),
                            # 文字层出口归一：与 _assemble_box_text/plain/reader 共用
                            # 语境化规则（本方法无乱码检测，PUA 必须就地清洗）。
                            text=normalize_pua_text(str(line["text"])),
                            col_id=int(line.get("col_id", 0)),
                            position_tag=position_tag,
                            positions=[
                                [
                                    float(page_index),
                                    float(line["x0"]),
                                    float(line["x1"]),
                                    float(line["top"]),
                                    float(line["bottom"]),
                                ]
                            ],
                        )
                    )
        return boxes

    def _assign_column_boxes(self, boxes: Sequence[DeepDocPdfBox]) -> list[DeepDocPdfBox]:
        """调用 PdfLayoutExtractor 的 assign_columns 给文本框标 col_id（box 域）。"""
        if not boxes:
            return list(boxes)
        if self._layout_extractor is None:
            return list(boxes)

        dict_boxes = []
        for box in boxes:
            d = box.to_dict()
            d["page_number"] = box.page
            dict_boxes.append(d)
        assigned = self._layout_extractor.assign_columns(dict_boxes)
        return [DeepDocPdfBox.from_dict(b) for b in assigned]

    def _boxes_to_vendored_domain(self, boxes: Sequence[DeepDocPdfBox]) -> list[dict[str, Any]]:
        """fork box → vendored dict 桥：page-local top/bottom 加 page_cum_height 偏移
        进入累积 Y 域（vendored `_layouts_rec` 之后的合并阶段全部在累积域运行），
        page(1-based) 写为 page_number，保留 layout_type/layoutno/col_id。"""
        converted: list[dict[str, Any]] = []
        for box in boxes:
            offset = self.page_cum_height[box.page - 1] if 0 < box.page <= len(self.page_cum_height) - 1 else 0.0
            d = box.to_dict()
            d["page_number"] = box.page
            d["top"] = float(d["top"]) + offset
            d["bottom"] = float(d["bottom"]) + offset
            converted.append(d)
        return converted

    def _boxes_from_vendored_domain(self, boxes: Sequence[dict[str, Any]]) -> list[DeepDocPdfBox]:
        """vendored dict → fork box 桥：减回累积 Y 偏移回到 page-local，并重算
        position_tag/positions（合并阶段改写了 bbox，tag 里存的旧坐标已失效；
        上游先例 VEN L1831-1834：`__call__` 尾部同样在合并后重算 position_tag）。"""
        restored: list[DeepDocPdfBox] = []
        for d in boxes:
            page_number = int(d.get("page_number", 1))
            offset = self.page_cum_height[page_number - 1] if 0 < page_number <= len(self.page_cum_height) - 1 else 0.0
            local_top = float(d["top"]) - offset
            local_bottom = float(d["bottom"]) - offset
            box = DeepDocPdfBox(
                page=page_number,
                x0=float(d["x0"]),
                x1=float(d["x1"]),
                top=local_top,
                bottom=local_bottom,
                text=str(d.get("text", "")),
                col_id=int(d.get("col_id", 0)),
                layout_type=str(d.get("layout_type", "")),
                layoutno=str(d.get("layoutno", "")),
            )
            box.position_tag = self._line_tag(
                {
                    "page_number": page_number,
                    "x0": box.x0,
                    "x1": box.x1,
                    "top": box.top,
                    "bottom": box.bottom,
                }
            )
            box.positions = [[float(page_number), box.x0, box.x1, box.top, box.bottom]]
            restored.append(box)
        return restored

    @staticmethod
    def remove_tag(text: str) -> str:
        """剥离文本内嵌的坐标标记（strip_position_tags 委托）。

        Args:
            text: 含 @@page 坐标标记 的文本。

        Returns:
            去除全部坐标标记后的干净文本。
        """
        # 委托到 core.models.strip_position_tags，保持全包唯一的坐标标记清洗正则。
        return strip_position_tags(text)

    @staticmethod
    def extract_positions(text: str):
        """从含坐标标记的文本提取位置信息。
        
        Returns:
            ([页码 0-based 列表], x0, x1, top, bottom) 元组列表。
        """
        positions = []
        for tag in re.findall(r"@@[0-9-]+\t[0-9.\t]+##", text):
            page_number, left, right, top, bottom = tag.strip("#").strip("@").split("\t")
            left, right, top, bottom = float(left), float(right), float(top), float(bottom)
            positions.append(([int(page) - 1 for page in page_number.split("-")], left, right, top, bottom))
        return positions

    @staticmethod
    def _line_tag(line: dict[str, Any]) -> str:
        """dict 行坐标转坐标标记字符串（页号取 page_number 键，1-based）。"""
        return "@@{}\t{:.1f}\t{:.1f}\t{:.1f}\t{:.1f}##".format(
            int(line.get("page_number", 1)),
            float(line["x0"]),
            float(line["x1"]),
            float(line["top"]),
            float(line["bottom"]),
        )

    def _parse_full(
        self,
        filename: str | bytes | Path,
        *,
        chunk_size: int,
        formula_recognition: bool | None = None,
        model_failure_policy: str = "raise",
    ) -> DeepDocParseResult:
        """上游对齐的默认全量流水线：每页 OCR 检测 + 逐框文字层融合 + 乱码回退 OCR
        （_extract_fused_pages）→ ONNX 版面贴标签 → 段落合并 → 页眉过滤 → 表格/图片
        抽取 → 阅读顺序 → 结构化 chunks。后续步骤复用原 vision 路径的尾巴。"""
        plain_sections, _, outlines = self._plain_parser(filename)
        image_list, fused_pages, layout_pages, fusion_meta = self._extract_fused_pages(
            filename, model_failure_policy=model_failure_policy
        )
        page_count = len(image_list)
        effective_zooms: list[int] = fusion_meta.get("effective_zooms", [2] * page_count)
        layout_boxes, page_layout = self._get_layout_recognizer()(
            image_list,
            fused_pages,
            scale_factor=effective_zooms,
            layouts=layout_pages,
            # drop=True 对齐上游 _layouts_rec 默认行为：页眉/页脚/参考文献框
            # （garbage_layouts）从正文剔除，否则每页重复的页眉页脚垃圾全部进 MD。
            # keep_features 例外已与上游一致（footer 不在页底 90% 下方、header
            # 不在页顶 10% 上方时保留）。
            drop=True,
        )
        # image_list 已是轻量 shape 占位（真实渲染 buffer 在 _extract_fused_pages
        # 内按窗释放），此处无需再释放；artifact 页渲染走按需 _render_pages，与
        # numpy 阶段不重叠（doc 565 双倍内存教训）。

        all_boxes = [
            DeepDocPdfBox(
                page=int(box.get("page_number", 0)) + 1,
                x0=float(box["x0"]),
                x1=float(box["x1"]),
                top=float(box["top"]),
                bottom=float(box["bottom"]),
                text=str(box.get("text", "")),
                col_id=int(box.get("col_id", 0)),
                position_tag=self._line_tag(
                    {
                        "page_number": int(box.get("page_number", 0)) + 1,
                        "x0": float(box["x0"]),
                        "x1": float(box["x1"]),
                        "top": float(box["top"]),
                        "bottom": float(box["bottom"]),
                    }
                ),
                positions=[
                    [
                        float(int(box.get("page_number", 0)) + 1),
                        float(box["x0"]),
                        float(box["x1"]),
                        float(box["top"]),
                        float(box["bottom"]),
                    ]
                ],
                layout_type=str(box.get("layout_type", "")),
                layoutno=str(box.get("layoutno", "")),
            )
            for box in layout_boxes
        ]
        # 页眉页脚过滤（DEEPDOC_STRIP_HEADER_FOOTER，默认关）：跨页重复 ×
        # 顶/底位置带双条件，在框构建后、合并分栏前删除——full_text 与 chunks
        # 同源 reading_order，先删后并段落边界不偏移。生产 YOLOv10 版面模型
        # 无 header/footer 标签，garbage 丢弃机制对其失效（2026-12-04 归因），
        # 本启发式是独立实现；关闭时行为与存量逐字节一致。删除明细经 hf_meta
        # 进 metadata 可观测。
        hf_meta: dict[str, Any] = {"enabled": False}
        if get_settings().strip_header_footer:
            all_boxes, hf_meta = self._strip_header_footer_boxes(
                all_boxes,
                band_ratio=get_settings().header_footer_band_ratio,
                total_pages=page_count,
                page_heights_pt=self._page_heights_pt(filename),
            )
        # 公式识别：layout 的 equation 区域跑 pix2text-mfr → LaTeX box，
        # 同时剔除区域内的 OCR 碎片框（rec 模型把公式读成的乱码短串）。
        # 模型缺失时 WARNING 软降级（公式保留 OCR 碎片，与 layout/text_concat 回退口径一致）。
        page_zoom_map = {page: zoom for page, zoom in enumerate(effective_zooms, start=1)}
        # ── 阶段并行（DEEPDOC_MULTIPROC，默认开）──
        # 公式（CPU worker）与表格/图 artifact（GPU worker）在 fused 完成后即
        # 提交常驻 worker 进程（两进程并行执行，公式固定 CPU 与主进程 GPU 推
        # 理物理分设备）；主流程继续框构建，在原消费点收结果。worker 异常/超
        # 时/签名漂移一律回退串行精确路径（失败方向安全）。
        stage_handles: dict[str, Any] = {}
        stage_candidate_boxes: list[DeepDocPdfBox] | None = None
        _stage_parallel = (
            get_settings().multiproc_stages
            and formula_recognition is not False
            and isinstance(filename, (str, Path, bytes))
        )
        if _stage_parallel:
            try:
                from novamind.engines.document.integrations.deepdoc.stage_worker_pool import (
                    get_stage_worker_pool,
                )

                _stage_pool = get_stage_worker_pool()
                # 投机候选：镜像 _apply_formula_boxes 的碎片剔除规则（区域内
                # ≥70% 覆盖的框在正式流程会被移除——候选不镜像则签名必漂移，
                # 回退串行使并行空转，v1 实验教训）。
                _formula_regions = self._collect_equation_regions(page_layout)
                _cand_src = []
                for _b in all_boxes:
                    _lt = (_b.layout_type or "").lower()
                    _ln = (_b.layoutno or "").lower()
                    if _lt == "table" or "caption" in _lt or "caption" in _ln or _lt == "title":
                        _cand_src.append(_b)
                        continue
                    if not any(
                        self._box_in_region_ratio(_b, _r) >= self.FORMULA_BOX_CONTAIN_RATIO
                        for _r in _formula_regions
                    ):
                        _cand_src.append(_b)
                stage_candidate_boxes = self._collect_artifact_boxes(_cand_src, _cand_src)
                stage_handles["formula"] = _stage_pool.submit(
                    "formula",
                    {"filename": filename, "page_layout": page_layout, "zoom_map": page_zoom_map},
                )
                stage_handles["artifact"] = _stage_pool.submit(
                    "artifact",
                    {"filename": filename, "candidate_boxes": stage_candidate_boxes, "zoom_map": page_zoom_map},
                )
            except Exception as exc:
                logger.warning("DeepDoc 阶段并行提交失败，回退串行", error=str(exc))
                stage_handles = {}
                stage_candidate_boxes = None

        if stage_handles.get("formula") is not None:
            try:
                _formula_data = get_stage_worker_pool().result(
                    "formula",
                    stage_handles["formula"],
                    timeout_s=float(get_settings().multiproc_stage_timeout_s),
                )
                formula_results = _formula_data["results"]
                formula_meta = _formula_data["meta"]
            except Exception as exc:
                logger.warning("DeepDoc 公式 worker 失败，回退串行识别", error=str(exc))
                formula_results, formula_meta = self._recognize_equation_regions(
                    filename,
                    page_layout,
                    zoom_map=page_zoom_map,
                    enabled=formula_recognition,
                    failure_policy=model_failure_policy,
                )
        else:
            formula_results, formula_meta = self._recognize_equation_regions(
                filename,
                page_layout,
                zoom_map=page_zoom_map,
                enabled=formula_recognition,
                failure_policy=model_failure_policy,
            )
        if formula_results:
            all_boxes, replaced_fragments = self._apply_formula_boxes(all_boxes, formula_results)
            formula_meta["replaced_fragment_boxes"] = replaced_fragments
        text_boxes = [box for box in all_boxes if box.text.strip()]
        # ── vendored 合并段（上游 _parse_loaded_window_into_bboxes L1757-1759 同序）──
        # box→dict 桥后按 vendored 约定走 self.boxes；合并全程在**累积 Y 域**运行
        # （上游 _layouts_rec L804-806 给每 box 加 page_cum_height 偏移），vendored
        # `_concat_downward` 的全局 sort_Y_firstly(boxes, 0) 依赖累积 Y 保证跨页顺序。
        # 桥入口把 page-local top/bottom 加偏移，桥出口减回 + 重算 position_tag/positions
        # （上游先例 VEN L1831-1834）。
        self.page_images = [
            SimpleNamespace(size=(float("inf"), float("inf"))) for _ in range(page_count)
        ]
        self.page_cum_height = [0.0] * (page_count + 1)
        for page_index in range(1, page_count + 1):
            self.page_cum_height[page_index] = self.page_cum_height[page_index - 1] + 1e6
        self.mean_height = [
            float(fusion_meta.get("mean_height_by_page", {}).get(page, 0.0))
            for page in range(1, page_count + 1)
        ]
        self.mean_width = [
            float(fusion_meta.get("mean_width_by_page", {}).get(page, 8.0))
            for page in range(1, page_count + 1)
        ]
        self.is_english = bool(fusion_meta.get("is_english", False))
        # 桥出的 dict 带 col_id=0 占位，vendored _assign_column 的 all("col_id" in b)
        # 守卫会直接跳过 KMeans；fork 的 PdfLayoutExtractor.assign_columns 列检测
        # 更强（distinct_x0 防退化、异常降级），force=True 重算后再进 vendored 合并。
        self.boxes = self._boxes_to_vendored_domain(text_boxes)
        if self._layout_extractor is not None:
            self.boxes = self._layout_extractor.assign_columns(self.boxes, force=True)
        self._text_merge()
        self._concat_downward()
        self._naive_vertical_merge()
        self._filter_forpages()
        merged_vendored = self._boxes_from_vendored_domain(self.boxes)
        merged_boxes, merge_strategy = self._merge_vertical_boxes_with_strategy(merged_vendored)
        filtered_boxes, filter_meta = self._filter_boxes_with_meta(merged_boxes or text_boxes, total_pages=page_count)
        chunk_boxes = filtered_boxes or merged_boxes or text_boxes
        artifact_boxes = self._collect_artifact_boxes(all_boxes, chunk_boxes)
        # artifact 页从 fitz 按需渲染 PIL（仅含表格/图片的页，_collect_group_crops 按 page key 查）。
        # 关键：image_list 已在布局分类后整体释放，numpy 阶段与 PIL 阶段不再重叠，
        # 峰值从「全量 numpy + 工件页 PIL」双份降为单份，避免大 PDF 双倍内存 OOM（doc 565）。
        # artifact 并行结果消费：签名一致（投机候选未漂移）→ 取 worker 结果；
        # 漂移/失败 → 回退串行精确路径（区域漂移时投机结果不可信，必须重算）。
        _artifact_worker_pending = stage_handles.get("artifact") is not None
        if _artifact_worker_pending:
            def _entry_sig(boxes):
                """投机候选入口签名：区域漂移检测的比对键（页号+坐标+类型）。"""
                return {
                    (
                        b.page,
                        round(b.x0, 1),
                        round(b.x1, 1),
                        round(b.top, 1),
                        round(b.bottom, 1),
                        (b.layout_type or "").lower(),
                    )
                    for b in boxes
                }
            _regions_matched = (
                stage_candidate_boxes is not None
                and _entry_sig(stage_candidate_boxes) == _entry_sig(artifact_boxes)
            )

        if _artifact_worker_pending and _regions_matched:
            try:
                _artifact_data = get_stage_worker_pool().result(
                    "artifact",
                    stage_handles["artifact"],
                    timeout_s=float(get_settings().multiproc_stage_timeout_s),
                )
                artifacts = _artifact_data["artifacts"]
            except Exception as exc:
                logger.warning("DeepDoc artifact worker 失败，回退串行抽取", error=str(exc))
                artifacts = self._extract_artifacts(
                    artifact_boxes,
                    page_images=self._render_artifact_pages(filename, artifact_boxes, zoom_map=page_zoom_map),
                    zoom_map=page_zoom_map,
                )
        else:
            if _artifact_worker_pending:
                logger.warning(
                    "DeepDoc artifact 投机区域漂移（并行结果弃用），回退串行抽取",
                    candidate_count=len(stage_candidate_boxes or []),
                    exact_count=len(artifact_boxes),
                )
                get_stage_worker_pool().discard_result(stage_handles["artifact"])
            artifacts = self._extract_artifacts(
                artifact_boxes,
                page_images=self._render_artifact_pages(filename, artifact_boxes, zoom_map=page_zoom_map),
                zoom_map=page_zoom_map,
            )
        table_regions = self._build_table_regions_metadata(artifacts)
        figure_regions = self._build_figure_regions_metadata(
            artifacts,
            raster_images_by_page=fusion_meta.get("raster_images_by_page") or {},
            figure_salt=self._figure_salt,
        )
        # 被保留 table/figure artifact 的成员框已随 [TABLE]/HTML entry 或图片
        # 占位符进入 reading_order，从正文按成员逐框剔除（对齐上游 tag-pop 语义
        # 对 table/figure 双类型生效），否则表格内容（OCR 散落数字流）与图内
        # 文字（图例/轴标签）在 MD 里重复出现两份；非成员正文不因 region bbox
        # 误判被删。
        reading_order_text_boxes = self._drop_boxes_consumed_by_artifacts(
            chunk_boxes, table_regions, figure_regions
        )
        # 已挂载题注的框从正文 pop（对齐上游 caption 出正文流）：题注文本已随
        # table/figure entry 的 caption 字段输出，留正文则重复两份。
        reading_order_text_boxes = self._drop_attached_caption_boxes(
            reading_order_text_boxes,
            table_regions,
            figure_regions,
        )
        # 公式编号伪栏吸附（见 _absorb_equation_number_pseudo_columns）：必须在
        # reading_order 排序前生效——排序键 col_id 优先于 top，不吸附则编号沉页尾。
        reading_order_text_boxes = self._absorb_equation_number_pseudo_columns(
            reading_order_text_boxes
        )
        reading_order = self._build_reading_order_metadata(
            reading_order_text_boxes,
            table_regions,
            figure_regions,
            figure_salt=self._figure_salt,
        )
        # 分阶段诊断：定位「整页内容丢失」类问题。按页统计各阶段文本字符数，
        # 配合 filter_meta（toc/dirty 移除页）可一眼看出内容在哪一步被丢。
        logger.info(
            "DeepDoc full 流水线分阶段统计",
            page_count=page_count,
            layout_chars_by_page=self._chars_by_page(all_boxes),
            text_merge_chars_by_page=self._chars_by_page(text_boxes),
            vendored_merge_chars_by_page=self._chars_by_page(merged_vendored),
            vertical_merge_chars_by_page=self._chars_by_page(merged_boxes),
            filter_chars_by_page=self._chars_by_page(filtered_boxes),
            filter_meta=filter_meta,
            reading_order_entries_by_page=self._reading_order_entries_by_page(reading_order),
            chunk_boxes_count=len(chunk_boxes),
        )
        # 用 reading_order 构建完整 MD：文本段 + 表格占位/HTML + 图片占位符。
        # 图片占位符将在 document_pipeline 上传 MinIO 后替换为真实 URL。
        full_text = "\n\n".join(
            self._reading_order_entry_text(entry) for entry in reading_order
        ).strip()
        chunks, chunk_structure = self._build_structured_chunks(reading_order, chunk_size=chunk_size)
        return DeepDocParseResult(
            full_text=full_text,
            chunks=chunks,
            metadata={
                "parser": "deepdoc",
                "file_type": "pdf",
                "pdf_mode": "full",
                "text_source": "fused",
                "pages": page_count,
                "outlines": outlines,
                "plain_sections": plain_sections,
                "vision_strategy": fusion_meta["vision_strategy"],
                "layout_source": fusion_meta["layout_source"],
                "layout_model_error": fusion_meta.get("layout_model_error"),
                "paragraph_merge_strategy": merge_strategy,
                "page_filter": filter_meta,
                "header_footer_filter": hf_meta,
                "artifacts": artifacts,
                "table_regions": table_regions,
                "figure_regions": figure_regions,
                "formula_recognition": formula_meta,
                "reading_order": reading_order,
                "chunk_structure": chunk_structure,
                "text_concat_model": self._updown_concat.model_status(),
                "ocr_sources": self._collect_ocr_sources(fused_pages),
                "layout_bboxes": [asdict(box) for box in all_boxes],
                "merged_bboxes": [asdict(box) for box in chunk_boxes],
                "page_layout": page_layout,
                "source": "ragflow-adapted",
                "parser_class": "RAGFlowPdfParser",
            },
        )

    def _extract_fused_pages(
        self,
        filename: str | bytes | Path,
        model_failure_policy: str = "heuristic_fallback",
    ) -> tuple[list[np.ndarray], list[list[dict[str, Any]]], list[list[dict[str, Any]]], dict[str, Any]]:
        """上游 RAGFlow __images__+__ocr 对齐：渲染每页 → 抽 pdfplumber 文字层字符 →
        每页 OCR.detect 拿框 → 文字层字符按坐标匹配进框 → 逐框裁决（干净用文字层 /
        乱码回退 OCR / 无字符走 OCR）→ 空框 recognize_batch。产出 fused_pages 与原
        ocr_pages 同形状，供 _get_layout_recognizer() 贴 layout_type。

        分窗批处理（内存主防线）：按 DEEPDOC_RENDER_WINDOW_SIZE 页一窗滚动
        「渲染窗内页 → OCR 融合 → layout 推理 → 释放窗内渲染 buffer」。整本渲染
        驻留时 300 页扫描件 ≈4GB、2000 页 ≈27GB（arq max_jobs=3 并发相乘直接撞顶），
        分窗后驻留上限恒为单窗（默认 16 页 ≈220MB@zoom=3），与文档总页数无关。
        合并段消费的是 OCR 文本框（页局部坐标 + 页号），不消费像素，无需改动；
        page_layout/fused_pages 仍按全书页序返回，对外契约不变。

        返回的 image_list 为轻量占位（每页仅 shape 元组），仅满足 apply_layouts 的
        shape 读取与页数统计——真实 buffer 已释放，后续 artifact 渲染走按需
        _render_pages。逐窗 layout 推理失败时同样整窗回退启发式，与原单次推理的
        失败语义一致（该窗页面 heuristic，其余窗不受影响）。

        对无文字层的页（扫描页）直接以 zoom=3（216 DPI，对齐上游 zoomin=3）起检，
        OCR 是其唯一文本来源，低清渲染会直接伤识别精度；有文字层的页维持 zoom=2。
        仍未检出文字框的页面按上游 zoom *= 3 递进重试（上限 9）；每页 effective_zoom
        随返回元组传出，供后续 layout/artifact 保持比例。
        """
        fitz = self._import_fitz()
        pdf_source = str(filename) if not isinstance(filename, bytes) else BytesIO(filename)
        image_shapes: list[tuple[int, int]] = []  # 每页 (h, w) 占位，替代存活的渲染 buffer
        fused_pages: list[list[dict[str, Any]]] = []
        layout_pages: list[list[dict[str, Any]]] = []
        effective_zooms: list[int] = []
        raster_images_by_page: dict[int, list[dict[str, Any]]] = {}
        # 上游 __ocr_preprocess（VEN L1618-1623）每页填 mean_height/mean_width：
        # 字符高中位数；无字符页回退 OCR 框高中位数（__ocr L796-797）→ 0。
        # fork 无 page_chars 常驻，这里在逐页循环里同口径累计。
        mean_height_by_page: dict[int, float] = {}
        mean_width_by_page: dict[int, float] = {}
        base_zoom = _text_page_zoom()
        window_size = _render_window_size()
        doc = fitz.open(stream=filename, filetype="pdf") if isinstance(filename, bytes) else fitz.open(str(filename))
        plumber_pdf = None
        try:
            try:
                # 锁内只做 open（懒抽字符在 _extract_page_chars 逐页进行时也持锁）
                with _pdfplumber_lock:
                    plumber_pdf = pdfplumber.open(pdf_source)
            except Exception as exc:
                logger.warning("DeepDoc pdfplumber 打开失败，文字层融合退化为纯 OCR", error=str(exc))
                plumber_pdf = None
            plumber_pages = plumber_pdf.pages if plumber_pdf is not None else []
            # layout 识别器只加载一次（分窗推理共用同一 session）；
            # 窗内推理失败按窗回退启发式，不再整本降级。
            layout_recognizer = None
            layout_model_error: str | None = None
            window_heuristic_used = False
            health = get_vision_health_status()
            logger.info(
                "DeepDoc 布局识别开始（分窗批处理）",
                can_run_layout_inference=health.get("can_run_layout_inference", False),
                can_run_vendored_ocr=health.get("can_run_vendored_ocr", False),
                layout_models_available=health.get("layout_models_available", False),
                page_count=doc.page_count,
                window_size=window_size,
            )
            if health.get("can_run_layout_inference", False):
                try:
                    layout_recognizer = self._get_layout_recognizer()
                    if not layout_recognizer.loaded:
                        logging.info("DeepDoc 布局识别器首次加载模型")
                        layout_recognizer.load()
                except Exception as exc:
                    # 发包纪律：降级是业务决策——策略由调用方经
                    # model_failure_policy 显式声明（默认保持既有行为）
                    layout_model_error = str(exc)
                    if model_failure_policy == "raise":
                        raise LayoutInferenceError(
                            f"DeepDoc 布局识别模型加载失败: {exc}"
                        ) from exc
                    logger.warning("DeepDoc 布局识别 ONNX 推理失败，回退到启发式", error=str(exc))
                    layout_recognizer = None
                    window_heuristic_used = True

            def _heuristic_for_window(window_fused: list[list[dict[str, Any]]], window_zooms: list[int], window_shapes: list[tuple[int, int]]) -> list[list[dict[str, Any]]]:
                """单窗全部页的启发式 layout 兜底（模型推理失败按窗回退时用）。"""
                pages = []
                for fused, zoom, (h, w) in zip(window_fused, window_zooms, window_shapes):
                    pages.append(
                        self._build_heuristic_layouts(
                            fused,
                            page_width=float(w / zoom),
                            page_height=float(h / zoom),
                            zoom=zoom,
                        )
                    )
                return pages

            for window_start in range(0, doc.page_count, window_size):
                window_end = min(window_start + window_size, doc.page_count)
                window_images: list[np.ndarray] = []
                window_fused: list[list[dict[str, Any]]] = []
                window_zooms: list[int] = []
                for page_index in range(window_start, window_end):
                    page = doc.load_page(page_index)
                    # 记录该页内嵌栅格图 bbox（页面坐标），供 figure 判真使用：
                    # 真实图表是内嵌位图对象，公式区是矢量绘制、无内嵌图。
                    # （小元数据，无需随窗释放）
                    try:
                        raster_images_by_page[page_index + 1] = [
                            {"x0": float(info["bbox"][0]), "top": float(info["bbox"][1]),
                             "x1": float(info["bbox"][2]), "bottom": float(info["bbox"][3])}
                            for info in page.get_image_info()
                            if info.get("width", 0) >= 32 and info.get("height", 0) >= 32
                        ]
                    except Exception:
                        raster_images_by_page[page_index + 1] = []
                    # 无文字层的页（扫描页/乱码清空页）OCR 是唯一文本来源，按上游
                    # zoomin=3（216 DPI）渲染：144 DPI 下五号字仅 ~21px 高，rec 模型
                    # 要拉到 48px 需 2 倍上采样糊化笔画，中文形近字错误率高（扫描版
                    # 错字的主因）。有文字层的页文本来自 pdfplumber 字符，像素仅供
                    # det 检测，维持 zoom=2 控内存（doc 565 OOM 教训：全量 numpy 渲染
                    # buffer 是内存大头）。
                    with _pdfplumber_lock:
                        page_chars = self._extract_page_chars(plumber_pages, page_index)
                    page_zoom = 3 if not page_chars else base_zoom
                    if not page_chars:
                        _native_zoom = self._native_bitmap_zoom(page, page_index)
                        _page_long_pt = max(float(page.rect.width), float(page.rect.height))
                        # 扫描页（位图页）渲染分辨率归一：仅对有内嵌近全页位图的
                        # 页生效（矢量页无"扫描 DPI"概念，保持 zoom=3 起检语义，
                        # 对应 test_native_bitmap_zoom_ignored_for_vector_pages）。
                        # 大 pt 扫描页（像素=1pt 的 300DPI 扫描，页宽 3508pt）在
                        # zoom=3 下是 3 倍上采样（10524×7440px/页），OCR 前后处理
                        # 成本随渲染像素超线性增长（实测 V1 10 页 56.6s vs 200DPI
                        # 同内容 27.1s）。上限 = min(位图原生 zoom, 目标 DPI 像素
                        # 换算 zoom)。
                        _dpi_cap = scan_zoom_cap(
                            _page_long_pt, get_settings().scan_target_dpi
                        )
                        _zoom_caps = [
                            z
                            for z in (
                                _native_zoom,
                                _dpi_cap if _native_zoom is not None else None,
                            )
                            if z is not None
                        ]
                        if _zoom_caps and page_zoom > min(_zoom_caps):
                            logger.info(
                                "DeepDoc 位图页渲染分辨率归一（native/DPI 双 cap）",
                                page_index=page_index,
                                requested_zoom=page_zoom,
                                zoom_caps=_zoom_caps,
                            )
                            page_zoom = min(_zoom_caps)
                    img: np.ndarray | None = None
                    fused: list[dict[str, Any]] = []
                    while page_zoom <= 9:
                        pix = page.get_pixmap(matrix=fitz.Matrix(page_zoom, page_zoom), alpha=False)
                        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                        if pix.n == 4:
                            img = img[:, :, :3]
                        # 扫描页小角 deskew（DEEPDOC_SCAN_DESKEW，默认开；仅无文字
                        # 层页生效）：文字行水平时行投影方差最大（OCR 界标准预
                        # 处理）。实测 0.8° 歪斜召回 88→75%、1.5°+低质 → 29%——
                        # 歪斜是扫描件最大质量损失源。失败兜底跳过（不转只影响
                        # 本已难识别的页）。数字原生页（有文字层）不经过此路径。
                        if not page_chars and get_settings().scan_deskew:
                            try:
                                img, skew_angle = deskew_image(
                                    img, max_deg=get_settings().scan_deskew_max_deg
                                )
                                if skew_angle:
                                    logger.info(
                                        "DeepDoc 扫描页 deskew 完成",
                                        page_index=page_index,
                                        angle=skew_angle,
                                    )
                            except Exception as exc:
                                logger.warning(
                                    "DeepDoc 扫描页 deskew 失败，跳过",
                                    error=str(exc),
                                    page_index=page_index,
                                )
                        fused = self._fuse_page(img, page_chars, page_index, page_zoom)
                        if fused:
                            break
                        # 上游语义恢复（红队 P0-1）：zoomin < 9 才递进重试——
                        # 此前误写为「先递进再 min 封顶」，zoom 到 9 后 while
                        # 恒真，空白页/纯图无字页/OCR detect 异常页让本循环
                        # 无限自旋（每轮一次整页渲染 + det 推理），worker
                        # 永久挂死（已实测复现）。
                        if page_zoom >= 9:
                            break
                        page_zoom = min(page_zoom * 3, 9)
                        logger.info("DeepDoc 页面在 zoom=%s 未检出文字，递进重试", page_zoom, page_index=page_index)
                    window_images.append(img if img is not None else np.zeros((1, 1, 3), dtype=np.uint8))
                    window_fused.append(fused)
                    window_zooms.append(page_zoom)
                    image_shapes.append((int(img.shape[0]) if img is not None else 1, int(img.shape[1]) if img is not None else 1))
                    effective_zooms.append(page_zoom)
                    fused_pages.append(fused)
                    # 上游 __ocr_preprocess：有字符页用字符高/宽中位数；无字符页（纯
                    # OCR）先记 0，__ocr 兜底用 OCR 框高中位数回填（VEN L796-797）。
                    if page_chars:
                        mean_height_by_page[page_index + 1] = float(
                            np.median([float(c.get("height", 0.0)) for c in page_chars]) or 0.0
                        )
                        mean_width_by_page[page_index + 1] = float(
                            np.median(
                                [
                                    max(
                                        1.0,
                                        float(c.get("width", 0.0))
                                        or float(c.get("x1", 0.0)) - float(c.get("x0", 0.0)),
                                    )
                                    for c in page_chars
                                ]
                            )
                            or 8.0
                        )
                    elif fused:
                        mean_height_by_page[page_index + 1] = float(
                            np.median([float(b["bottom"]) - float(b["top"]) for b in fused]) or 0.0
                        )
                        mean_width_by_page[page_index + 1] = 8.0
                    else:
                        mean_height_by_page[page_index + 1] = 0.0
                        mean_width_by_page[page_index + 1] = 8.0
                # 窗内页渲染/融合完成 → layout 推理 → 释放窗内渲染 buffer。
                # 驻留上限 = 单窗 buffer（默认 16 页），与总页数无关。
                if layout_recognizer is not None:
                    try:
                        window_layout = layout_recognizer.forward(window_images, thr=0.2, batch_size=16)
                        layout_pages.extend(list(window_layout))
                    except Exception as exc:
                        layout_model_error = str(exc)
                        if model_failure_policy == "raise":
                            raise LayoutInferenceError(
                                f"DeepDoc 布局识别推理失败（窗 {window_start}-{window_end}）: {exc}"
                            ) from exc
                        logger.warning(
                            "DeepDoc 布局识别 ONNX 推理失败，该窗回退到启发式",
                            error=str(exc),
                            window_start=window_start,
                            window_end=window_end,
                        )
                        window_heuristic_used = True
                        layout_pages.extend(
                            _heuristic_for_window(window_fused, window_zooms, image_shapes[window_start:window_end])
                        )
                else:
                    window_heuristic_used = True
                    layout_pages.extend(
                        _heuristic_for_window(window_fused, window_zooms, image_shapes[window_start:window_end])
                    )
                window_images.clear()
                del window_images
                gc.collect()
        finally:
            if plumber_pdf is not None:
                plumber_pdf.close()
            doc.close()

        layout_meta: dict[str, Any] = {}
        if window_heuristic_used:
            # 任一窗走了启发式（模型不可用 / 加载失败 / 窗内推理失败）
            layout_meta["layout_source"] = "heuristic"
            layout_meta["layout_model_error"] = layout_model_error
        else:
            layout_meta["layout_source"] = "onnx" if layout_pages else "heuristic"
            layout_meta["layout_model_error"] = None
        layout_meta["vision_strategy"] = self._build_vision_strategy(
            self._collect_ocr_sources(fused_pages),
            layout_meta["layout_source"],
        )
        layout_meta["effective_zooms"] = effective_zooms
        layout_meta["raster_images_by_page"] = raster_images_by_page
        layout_meta["mean_height_by_page"] = mean_height_by_page
        layout_meta["mean_width_by_page"] = mean_width_by_page
        # is_english 照上游 __images__ L1585-1592：采样字符文本跑 30+ 英文串正则，
        # 命中页过半即全文英文。fork 无 page_chars 常驻，用 fused_pages 文本采样等价替换。
        page_text_samples = [
            "".join(str(b.get("text", "")) for b in page_boxes[:50]) for page_boxes in fused_pages
        ]
        english_pages = sum(
            1
            for sample in page_text_samples
            if sample and re.search(r"[ a-zA-Z0-9,;:'\[\]\(\)!@#$%^&*\"?<>._-]{30,}", sample)
        )
        layout_meta["is_english"] = bool(page_text_samples) and english_pages > len(page_text_samples) / 2
        # 轻量 image_list：仅保留每页 shape 的哑对象（apply_layouts 只读 shape，
        # 页数统计只读 len），真实渲染 buffer 已随窗释放。
        image_list = [
            SimpleNamespace(shape=(h, w), size=(w, h)) for h, w in image_shapes
        ]
        return image_list, fused_pages, layout_pages, layout_meta

    @staticmethod
    def _native_bitmap_zoom(page: Any, page_index: int) -> float | None:
        """整页原生位图页的渲染 zoom 上限：内嵌位图近全页（>=90% 面积）覆盖时，
        返回 位图像素宽/页面宽（zoom=1 渲染即原生分辨率）。超过该值的渲染是
        上采样——无 OCR 信息增益，只放大内存（doc565：1824×4913 截图页
        zoom=3 → 242MB/页 × 24 页 = 5.8GB，8GB 机器 OOM）。非位图页返回 None。
        """
        try:
            page_area = float(page.rect.width) * float(page.rect.height)
            if page_area <= 0:
                return None
            for info in page.get_image_info():
                if info.get("width", 0) < 32 or info.get("height", 0) < 32:
                    continue
                x0, y0, x1, y1 = info["bbox"]
                bbox_area = max(0.0, float(x1) - float(x0)) * max(0.0, float(y1) - float(y0))
                if bbox_area / page_area < 0.9:
                    continue
                # bbox 覆盖近全页：渲染到原生像素的比例。取 min(宽/高比例) 收敛
                # 到保守侧（宽或高任一方向贴满即视为原生）。
                zoom_w = float(info["width"]) / max(float(x1) - float(x0), 1.0)
                zoom_h = float(info["height"]) / max(float(y1) - float(y0), 1.0)
                if zoom_w >= 0.5:
                    return min(zoom_w, zoom_h)
        except Exception:
            return None
        return None

    def _redaction_cover_rects(self, ppage: Any) -> list[tuple[float, float, float, float]]:
        """收集页面上「涂黑遮蔽区」候选（pdfplumber 页面坐标，top-down）。

        两个来源：
        - 深色填充矩形（假涂黑最常见形态）：fill=True 且 non_stroking_color
          亮度 ≤ 0.25；纯描边矩形（stroke）不收——涂黑必带填充。
        - Redact 注解（含未 apply 的）：注解本身就是涂抹意图记录。
        """
        covers: list[tuple[float, float, float, float]] = []
        # fill-only 矩形经 pdfminer 归类落在 curves 而非 rects（实测），两处都收
        shapes = list(getattr(ppage, "rects", None) or []) + list(
            getattr(ppage, "curves", None) or []
        )
        for r in shapes:
            if not r.get("fill"):
                continue
            lum = self._color_luminance(r.get("non_stroking_color"))
            if lum is None or lum > 0.25:
                continue
            x0, x1 = float(r.get("x0", 0)), float(r.get("x1", 0))
            top, bottom = float(r.get("top", 0)), float(r.get("bottom", 0))
            # 微小装饰点线忽略：涂黑条至少要能盖住一行的一部分
            if (x1 - x0) < 4 or (bottom - top) < 4:
                continue
            covers.append((x0, top, x1, bottom))
        for a in getattr(ppage, "annots", None) or []:
            data = a.get("data") or {}
            subtype = str(data.get("Subtype") or a.get("subtype") or "")
            if "Redact" not in subtype:
                continue
            rect = a.get("rect") or data.get("Rect")
            if not rect or len(rect) != 4:
                continue
            try:
                x0, top, x1, bottom = (float(v) for v in rect)
            except (TypeError, ValueError):
                continue
            if x1 > x0 and bottom > top:
                covers.append((x0, top, x1, bottom))
        return covers

    @staticmethod
    def _color_luminance(color: Any) -> float | None:
        """pdfminer 颜色值 → 亮度（0 黑 ~1 白）；无法解析返回 None。"""
        if color is None:
            return None
        vals = color if isinstance(color, (list, tuple)) else [color]
        nums: list[float] = []
        for v in vals:
            if isinstance(v, (int, float)):
                nums.append(float(v))
        if not nums:
            return None
        if len(nums) == 1:
            return max(0.0, min(1.0, nums[0]))
        if len(nums) == 3:
            return max(0.0, min(1.0, 0.299 * nums[0] + 0.587 * nums[1] + 0.114 * nums[2]))
        if len(nums) == 4:  # CMYK：亮度 ≈ 1 - (加权彩色 + 黑)
            c, m, y, k = nums[:4]
            return max(0.0, min(1.0, 1.0 - (0.299 * c + 0.587 * m + 0.114 * y + k)))
        return None

    def _drop_redacted_chars(
        self,
        chars: list[dict[str, Any]],
        covers: list[tuple[float, float, float, float]],
        cover_min_ratio: float = 0.5,
        char_dark_max: float = 0.5,
    ) -> tuple[list[dict[str, Any]], int]:
        """丢弃被遮蔽区覆盖且自身颜色深色的字符；返回 (保留字符, 丢弃数)。

        - 覆盖面积 ≥ 字符面积 50% 视为被覆盖；
        - 字符颜色缺失按深色处理（保守丢弃：不可见字符不泄也无需保留）；
        - 浅色字符（深底白字横幅等设计形态）保留，不误伤可见内容。
        """
        if not covers or not chars:
            return chars, 0
        kept: list[dict[str, Any]] = []
        dropped = 0
        for c in chars:
            try:
                x0, top = float(c.get("x0")), float(c.get("top"))
                x1, bottom = float(c.get("x1")), float(c.get("bottom"))
            except (TypeError, ValueError):
                kept.append(c)
                continue
            area = (x1 - x0) * (bottom - top)
            covered = False
            if area > 0:
                for cx0, ctop, cx1, cbottom in covers:
                    ix = min(x1, cx1) - max(x0, cx0)
                    iy = min(bottom, cbottom) - max(top, ctop)
                    if ix > 0 and iy > 0 and (ix * iy) / area >= cover_min_ratio:
                        lum = self._color_luminance(c.get("non_stroking_color"))
                        if lum is None or lum <= char_dark_max:
                            covered = True
                        break
            if covered:
                dropped += 1
            else:
                kept.append(c)
        return kept, dropped

    def _extract_page_chars(self, plumber_pages: Sequence[Any], page_index: int) -> list[dict[str, Any]]:
        """抽该页 pdfplumber 文字层字符；乱码页（CID/PUA 字符或子集字体编码错乱）
        直接清空，强制该页全走 OCR。接线上游 __images__ 的乱码预清洗。

        子集字体编码检测（``_is_garbled_by_font_encoding``）不能单独作为清空
        整页的依据：现代 LaTeX 引擎（XeLaTeX/LuaLaTeX）产出的 PDF 字体几乎全部
        是 ``XXXXXX+`` 子集字体，表格页/参考文献页恰好又以 ASCII 为主，会 100%
        命中该检测而把本来干净的文字层整页丢弃、强制走 OCR，密集数字表格 OCR
        出来即粘连错串。因此这里要求「字符级乱码特征」也同时命中才清空整页；
        仅子集字体可疑时交给 ``_fuse_page`` 的逐框裁决（garbled/total >= 0.5 或
        子集字体编码乱码）兜底，乱码框仍会回退 OCR，但干净框保留文字层。
        """
        if not plumber_pages or page_index >= len(plumber_pages):
            return []
        try:
            ppage = plumber_pages[page_index]
            # 旋转文本字符（upright=False，如横排版面上的竖排表格页 doc568 p16，
            # 实测占该页 99% 字符）的 x0/top 是旋转后坐标，与 fitz 正向渲染图错位：
            # 按坐标匹配 OCR 检测框必然 miss，回收成合成框会拼出乱序文本（
            # 'Segmentatio'→'oitatnemgeS'）。直接过滤，该页文字由 det+OCR 路径
            # 从渲染图识别（渲染图视觉方向正确，OCR 认的是正向文字）。
            chars = [
                c
                for c in ppage.dedupe_chars().chars
                if c.get("upright", True) and self._has_color(c)
            ]
        except Exception:
            return []
        sample_text = "".join(str(c.get("text", "") or "") for c in chars[:200])
        if self._is_garbled_text(sample_text):
            logger.info("DeepDoc 检测到乱码文字层（字符级特征），该页改走 OCR", page_index=page_index)
            return []
        if self._is_garbled_by_font_encoding(chars) and self._is_garbled_by_font_encoding(chars, require_garbled_chars=True):
            logger.info("DeepDoc 检测到乱码文字层（子集字体编码 + 字符级乱码同时命中），该页改走 OCR", page_index=page_index)
            return []
        # 涂黑遮蔽（redaction guard）：假涂黑（黑矩形盖字，文字层完好）的字符
        # 会被融合路径按坐标收进产物——泄露被涂抹内容。丢弃判据是双重深色：
        # 覆盖区填充深色 + 字符自身颜色深色。白字压深色底（深色横幅设计）不丢，
        # 失败方向安全：宁可丢可疑的不可见字符，不放可能的涂抹内容。
        covers = self._redaction_cover_rects(ppage)
        if covers:
            chars, dropped = self._drop_redacted_chars(chars, covers)
            if dropped:
                logger.info(
                    "DeepDoc 涂黑遮蔽生效：丢弃被覆盖的不可见字符",
                    page_index=page_index,
                    dropped=dropped,
                    cover_count=len(covers),
                )
        return self._insert_word_spaces(chars)

    def _insert_word_spaces(self, chars: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """对英文 PDF 字符层，按同行字符间隙补空格，恢复单词边界。

        仅对非 CJK、非空格字符生效；避免中文文档被误插空格。

        间隙阈值双条件（min 锚 + 高度锚）而非全页平均字符宽：中英混排版面
        （如中文简历，doc39 实测）全页平均被全宽 CJK 字符拉高到 9.7pt，词间
        gap 4.3pt 永远触不到阈值，英文单词全部粘连成 "AnAcceleratedRiemannian…"
        ——ES 分词后整串是单 token，检索必 miss。
        min 锚（min(两侧字符宽, 左字符高) × 0.35）解决「窄字母→宽大写」邻对
        阈值虚高（max 锚下 doc39 标题 n→A gap 4.3 vs 阈值 5.1 漏判）；
        高度锚（左字符高 × 0.18）兜底窄字符（i/l 宽 2-4pt 时 min 锚过低，
        宽松字距的词内 gap 2pt 会误拆——doc568 正文词内 kerning ≈ 0、
        doc39 词内 -0.6~0，高度锚不误伤正常排版）。
        0.3 → 0.18 的下调依据（CDM 论文 arXiv 2409.03643 实测）：LaTeX 10pt
        正文字体的词间 gap ≈ 2.99pt，而 0.3 × 10pt 字高 = 3.0pt 阈值恰好
        高于词距——该 PDF 大段正文词界系统性漏插（"metricthatincorporates"
        整段粘连，单页漏插 362 处）。0.18（10pt → 1.8pt 阈值）仍 ≈ 3.6 倍于
        词内 kerning gap 实测上限（≤0.5pt），不引入词内误拆。
        """
        if not chars:
            return chars

        def _is_cjk(text: str) -> bool:
            """文本是否含 CJK 字符（词间补空格只对非 CJK 生效）。"""
            return any("一" <= ch <= "鿿" for ch in text)

        sorted_chars = sorted(chars, key=lambda c: (float(c.get("top", 0.0)), float(c.get("x0", 0.0))))
        widths = [max(1.0, float(c.get("width", 0.0)) or float(c.get("x1", 0.0)) - float(c.get("x0", 0.0))) for c in sorted_chars]
        mean_width = float(np.mean(widths)) if widths else 1.0
        result: list[dict[str, Any]] = []
        for index, char in enumerate(sorted_chars):
            result.append(char)
            if index + 1 >= len(sorted_chars):
                continue
            next_char = sorted_chars[index + 1]
            text = str(char.get("text", "") or "")
            next_text = str(next_char.get("text", "") or "")
            if not text or not next_text:
                continue
            if text.isspace() or next_text.isspace():
                continue
            if _is_cjk(text) or _is_cjk(next_text):
                continue
            if not re.match(r"[a-zA-Z0-9,.!?;:%]", text[-1]) or not re.match(r"[a-zA-Z0-9,.!?;:%]", next_text[0]):
                continue
            width_a = max(1.0, float(char.get("width", 0.0)) or float(char.get("x1", 0.0)) - float(char.get("x0", 0.0)))
            width_b = max(1.0, float(next_char.get("width", 0.0)) or float(next_char.get("x1", 0.0)) - float(next_char.get("x0", 0.0)))
            height_a = max(1.0, float(char.get("height", 0.0)) or 0.0)
            pair_width = min(width_a, width_b, height_a)
            gap = float(next_char.get("x0", 0.0)) - float(char.get("x1", 0.0))
            same_line = abs(float(next_char.get("top", 0.0)) - float(char.get("top", 0.0))) < mean_width * 0.8
            if same_line and gap > pair_width * 0.35 and gap > height_a * 0.18:
                space_char = dict(char)
                space_char["text"] = " "
                space_char["x0"] = float(char.get("x1", 0.0))
                space_char["x1"] = float(next_char.get("x0", 0.0))
                result.append(space_char)
        return result

    def _fuse_page(
        self,
        img: np.ndarray,
        page_chars: list[dict[str, Any]],
        page_index: int,
        zoom: int,
        device_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """上游 __ocr 逐框融合：OCR.detect 拿框 → pdfplumber chars 按坐标 find_overlapped
        匹配进框 → 逐框裁决（干净用文字层 / 乱码或无字符回退 OCR）→ 空框 recognize_batch。"""
        if self._ocr is None:
            from novamind.engines.document.integrations.deepdoc.vision.ocr import OCR

            logger.info("DeepDoc OCR 引擎首次加载模型", page_index=page_index)
            self._ocr = OCR(autoload=True)
            self._artifact_extractor._ocr = self._ocr

        if device_id is None and self._ocr.parallel_devices > 1:
            device_id = page_index % self._ocr.parallel_devices
        device_id = device_id or 0

        img_np = np.asarray(img)
        try:
            detected = list(self._ocr.detect(img_np, device_id=device_id) or [])
        except Exception as exc:
            logger.warning("DeepDoc OCR detect 失败", page_index=page_index, error=str(exc))
            return []
        if not detected:
            return []

        boxes: list[dict[str, Any]] = []
        for box_px, _score in detected:
            pts = np.asarray(box_px, dtype=np.float32)
            x0 = float(np.min(pts[:, 0]) / zoom)
            x1 = float(np.max(pts[:, 0]) / zoom)
            top = float(np.min(pts[:, 1]) / zoom)
            bottom = float(np.max(pts[:, 1]) / zoom)
            if x0 >= x1 or top >= bottom:
                continue
            boxes.append(
                {
                    "x0": x0,
                    "x1": x1,
                    "top": top,
                    "bottom": bottom,
                    "text": "",
                    "chars": [],
                    "ocr_source": "text_layer",
                    "page_number": page_index,
                }
            )
        if not boxes:
            return []
        mean_h = float(np.median([b["bottom"] - b["top"] for b in boxes])) or 1.0
        boxes = Recognizer.sort_Y_firstly(boxes, mean_h / 3)

        # 未落框字符先收页局部列表，回收后再把残余并入全局 self.lefted_chars
        # （全局列表跨页累积，直接在里面挑本页字符会互相污染）。
        page_lefted: list[dict[str, Any]] = []

        # 1) pdfplumber 字符按坐标匹配进 OCR 检测框
        for c in page_chars:
            ii = Recognizer.find_overlapped(c, boxes)
            if ii is None:
                page_lefted.append(c)
                continue
            ch = float(c["bottom"]) - float(c["top"])
            bh = boxes[ii]["bottom"] - boxes[ii]["top"]
            if abs(ch - bh) / max(ch, bh) >= 0.7 and str(c.get("text", "")) != " ":
                page_lefted.append(c)
                continue
            boxes[ii]["chars"].append(c)

        # 2) 逐框裁决：文字层干净则用，乱码（PUA/CID 或子集字体编码）则清空回退 OCR。
        # chars 保留在框上不 pop：步骤 4 回收可能追加字符后需要从完整字符集重拼；
        # 产出块构造显式选键，chars 不会外泄。
        for b in boxes:
            if not b["chars"]:
                continue
            m_ht = float(np.mean([float(c.get("height", 0.0)) for c in b["chars"]])) or 0.0
            text, box_chars, garbled, total = self._assemble_box_text(b["chars"], m_ht)
            b["text"] = text
            # CID 占位（上游 _is_garbled_text 的 CID_PATTERN 一票判定，fork 此前
            # 漏抄）："(cid:N)" 是 ASCII 字面量，逐字符 PUA 统计不命中；但布局阶段
            # apply_layouts 的 is_garbage 对含 (cid:N) 框直接 pop。两处不对称导致
            # 数学论文的行内公式行（LaTeX 把 −、≤ 排成未映射 CID，doc567 实测
            # 18 框）活着穿过 fuse 又在 layout 被静默删除。此处与上游对齐：含
            # (cid:N) 即清空回退 OCR——OCR 从渲染图识别，视觉符号可正常认出。
            has_cid = bool(_CID_PATTERN.search(text))
            # 框级回退 OCR 同样要求「字符级乱码」信号：单独的子集字体信号对
            # LaTeX 产出的 PDF（字体全带 XXXXXX+ 前缀、表格/参考文献纯 ASCII）
            # 几乎必然误报，会把干净的参考文献/表格框清空后交给 OCR 认成粘连串。
            if total > 0 and (
                has_cid
                or garbled / total >= 0.5
                or (self._is_garbled_by_font_encoding(box_chars) and garbled > 0)
            ):
                b["text"] = ""
                b["ocr_source"] = "vendored_ocr"

        # 3) 空文本框批量 OCR 识别
        empty_boxes = [b for b in boxes if not b["text"]]
        if empty_boxes:
            crops = []
            for b in empty_boxes:
                pts = np.array(
                    [
                        [b["x0"] * zoom, b["top"] * zoom],
                        [b["x1"] * zoom, b["top"] * zoom],
                        [b["x1"] * zoom, b["bottom"] * zoom],
                        [b["x0"] * zoom, b["bottom"] * zoom],
                    ],
                    dtype=np.float32,
                )
                crops.append(self._ocr.get_rotate_crop_image(img_np, pts, device_id=device_id))
            try:
                texts = self._ocr.recognize_batch(crops, device_id=device_id) or []
            except Exception as exc:
                logger.warning("DeepDoc OCR recognize_batch 失败", page_index=page_index, error=str(exc))
                texts = []
            for b, t in zip(empty_boxes, texts):
                b["text"] = str(t or "").strip()
                if b["text"]:
                    b["ocr_source"] = "vendored_ocr"

        # 4) 未落框文字层字符回收（上游 lefted_chars 只 append 不回收：满页表格
        # det 检不出框时整页文字静默丢失——doc568 p16 实测 3858 字符只落框 232，
        # 2658 个进 lefted 后被丢弃，且表格 TSR 双保险因成员框无文字同时失效）。
        reclaimed_boxes = self._reclaim_lefted_chars(boxes, page_lefted, page_index, mean_h)
        boxes.extend(reclaimed_boxes)
        if page_lefted:
            self.lefted_chars.extend(page_lefted)
        # chars 桥接使命完成（步骤 2 保留供回收重拼），出 _fuse_page 前剥离
        for b in boxes:
            b.pop("chars", None)

        # 5) 产出块（过滤空文本）
        blocks: list[dict[str, Any]] = []
        for b in boxes:
            text = b["text"].strip()
            if not text:
                continue
            blocks.append(
                {
                    "text": text,
                    "x0": b["x0"],
                    "x1": b["x1"],
                    "top": b["top"],
                    "bottom": b["bottom"],
                    "page_number": page_index,
                    "font_size": 0.0,
                    "ocr_source": b.get("ocr_source", "text_layer"),
                }
            )
        return blocks

    def _assemble_box_text(
        self, box_chars: list[dict[str, Any]], mean_height: float
    ) -> tuple[str, list[dict[str, Any]], int, int]:
        """按阅读顺序把字符拼成文本（含词间空格规则），并统计乱码计数。

        返回 (text, box_chars, garbled, total)：garbled/total 供调用方做乱码
        裁决；box_chars 原样返回供 _is_garbled_by_font_encoding 复查。
        """
        garbled = 0
        total = 0
        text_parts: list[str] = []
        for c in Recognizer.sort_Y_firstly(box_chars, mean_height):
            t = str(c.get("text", "") or "")
            if t == " " and text_parts:
                # 保留白名单含闭括号/引号（修复前仅字母数字与开式标点：
                # "ends)" + " " + "next" 的空格被吞 → "ends)next" 直接连词）
                if re.match(r"[0-9a-zA-Z,.?;:!%)\]】」”’]", text_parts[-1][-1]):
                    text_parts.append(" ")
            else:
                text_parts.append(t)
                for ch in t:
                    if not ch.isspace():
                        total += 1
                        if self._is_garbled_char(ch):
                            garbled += 1
        # 乱码计数已在上面的原始字符上完成，此处出口归一不影响阈值裁决。
        # 语境化规则（CJK 夹间删除/词间分隔保空格）与 plain/reader 出口共用：
        # novamind.shared.utils.text_utils.normalize_pua_text。
        text = normalize_pua_text("".join(text_parts))
        return text, box_chars, garbled, total

    def _reclaim_lefted_chars(
        self,
        boxes: list[dict[str, Any]],
        page_lefted: list[dict[str, Any]],
        page_index: int,
        mean_h: float,
    ) -> list[dict[str, Any]]:
        """回收该页未落进任何 OCR 检测框的文字层字符，绝不让干净字符静默丢失。

        两步策略：
        1. 邻近吸收——字符与某个文字层来源框垂直间距 <= mean_h 且 x 有交叠时，
           追加进该框 chars（步骤 2 未消费的原始字符序列），全部吸收完成后从
           完整字符集重拼文本（框内词间空格规则一致）。只在 ocr_source ==
           "text_layer" 且有 chars 的框上做：OCR 回退框的文本来自识别模型，
           拼文字层字符会混合两种来源。
        2. 自合成行框——仍无家的字符按 top 聚行合成新框（ocr_source
           "text_layer_reclaim"），无 layout_type，后续版面打标/表格成员收集
           按「未匹配框」既有路径处理。

        无家可回收的字符（空文本行等）从 page_lefted 移除后由调用方并入全局
        lefted_chars 与原行为一致；乱码裁决沿用框的既有 ocr_source 结论——
        被吸收进乱码框的字符会随该框走 OCR，不引入新裁决路径。
        回收后仍有大量丢弃时告警，页级丢失不再静默。
        """

        def _char_weight(c: dict[str, Any]) -> int:
            """字符 dict 的非空白字符数（回收统计口径）。"""
            return sum(1 for ch in str(c.get("text", "") or "") if not ch.isspace())

        if not page_lefted:
            return []
        total_lefted = sum(_char_weight(c) for c in page_lefted)
        if total_lefted <= 0:
            page_lefted[:] = [c for c in page_lefted if not str(c.get("text", "") or "").strip()]
            return []

        # 1) 邻近吸收
        absorb_targets = [b for b in boxes if b.get("ocr_source") == "text_layer" and b.get("chars")]
        still_lefted: list[dict[str, Any]] = []
        for c in page_lefted:
            c_top = float(c.get("top", 0.0))
            c_bottom = float(c.get("bottom", 0.0))
            c_x0 = float(c.get("x0", 0.0))
            c_x1 = float(c.get("x1", 0.0))
            for b in absorb_targets:
                v_gap = max(b["top"] - c_bottom, c_top - b["bottom"], 0.0)
                x_overlap = min(b["x1"], c_x1) - max(b["x0"], c_x0)
                if v_gap <= mean_h and x_overlap > 0:
                    b["chars"].append(c)
                    break
            else:
                still_lefted.append(c)

        # 吸收了的框从完整字符集重拼（词间空格规则与步骤 2 一致）
        for b in absorb_targets:
            m_ht = float(np.mean([float(c.get("height", 0.0)) for c in b["chars"]])) or mean_h
            text, _chars, _garbled, _total = self._assemble_box_text(b["chars"], m_ht)
            if not text.strip():
                continue
            if _CID_PATTERN.search(text):
                # 重拼文本混入 (cid:N)：该框若保持 text_layer 来源，cid 字符会在
                # layout 层被 is_garbage 静默 pop——与 fuse 层「cid 一票回退 OCR」
                # 同口径，改为标记 OCR 回退（OCR 从渲染图识别视觉符号，信息不丢）。
                b["text"] = ""
                b["ocr_source"] = "ocr_fallback_cid_after_reclaim"
                logger.info(
                    "DeepDoc 回收重拼引入 cid 字符，框改走 OCR 回退",
                    page_index=page_index,
                    box_top=float(b.get("top", 0.0)),
                )
            else:
                b["text"] = text

        # 2) 自合成行框：按 top 聚行（行高差 <= mean_h*0.7 视为同行）
        synthetic: list[dict[str, Any]] = []
        if still_lefted:
            sorted_chars = sorted(
                still_lefted, key=lambda c: (float(c.get("top", 0.0)), float(c.get("x0", 0.0)))
            )
            rows: list[list[dict[str, Any]]] = []
            current_row: list[dict[str, Any]] = []
            row_top: float | None = None
            for c in sorted_chars:
                top = float(c.get("top", 0.0))
                if row_top is None or abs(top - row_top) <= mean_h * 0.7:
                    current_row.append(c)
                    if row_top is None:
                        row_top = top
                else:
                    rows.append(current_row)
                    current_row = [c]
                    row_top = top
            if current_row:
                rows.append(current_row)

            for row in rows:
                row = sorted(row, key=lambda c: float(c.get("x0", 0.0)))
                text = "".join(str(c.get("text", "") or "") for c in row)
                if not text.strip():
                    continue
                clean_text = text.strip()
                if _CID_PATTERN.search(clean_text):
                    # 合成行含 (cid:N)：置空文本防 layout 层 is_garbage 静默 pop
                    # 掉整框后内容不可解释；空文本框会被下游自然过滤。
                    clean_text = ""
                synthetic.append(
                    {
                        "x0": min(float(c.get("x0", 0.0)) for c in row),
                        "x1": max(float(c.get("x1", 0.0)) for c in row),
                        "top": min(float(c.get("top", 0.0)) for c in row),
                        "bottom": max(float(c.get("bottom", 0.0)) for c in row),
                        "text": clean_text,
                        "ocr_source": "text_layer_reclaim",
                        "page_number": page_index,
                    }
                )

        absorbed_count = total_lefted - sum(_char_weight(c) for c in still_lefted)
        synthetic_count = sum(
            sum(1 for ch in s["text"] if not ch.isspace()) for s in synthetic
        )
        dropped = max(0, total_lefted - absorbed_count - synthetic_count)
        # 已吸收/已合成行框的字符不再回流全局 lefted；只有真正丢弃的（纯空白
        # 等两者都进不去的）保留观察口径，与原上游 append 行为兼容。
        page_lefted[:] = [
            c for c in still_lefted if not str(c.get("text", "") or "").strip()
        ]
        if dropped > 50 and dropped / total_lefted > 0.1:
            logger.warning(
                "DeepDoc 文字层字符回收后仍有丢弃",
                page_index=page_index,
                total_lefted=total_lefted,
                absorbed=absorbed_count,
                synthetic_rows=len(synthetic),
                dropped_chars=dropped,
            )
        return synthetic

    @staticmethod
    def _build_heuristic_layouts(
        blocks: list[dict[str, Any]],
        page_width: float,
        page_height: float,
        zoom: int,
    ) -> list[dict[str, Any]]:
        """无版面模型时的启发式打标（top/x0 排序 + 位置/文本规则）。
        
        按页顶/页底 6% 判 header/footer，caption 正则判表图题，
        首块与字号判 title，分隔符密度判 table，其余为 text。
        """
        if not blocks:
            return []
        font_sizes = [float(block.get("font_size", 0.0)) for block in blocks if float(block.get("font_size", 0.0)) > 0]
        median_font = median(font_sizes) if font_sizes else 0.0
        layouts = []
        sorted_blocks = sorted(blocks, key=lambda item: (item["top"], item["x0"]))
        for index, block in enumerate(sorted_blocks):
            text = block["text"].strip()
            layout_type = "text"
            lowered = text.lower()
            if re.match(r"^(figure|fig\.?)\s+\d+", lowered):
                layout_type = "figure caption"
            elif re.match(r"^table\s+\d+", lowered):
                layout_type = "table caption"
            elif block["top"] <= page_height * 0.06 and len(text) < 80:
                layout_type = "header"
            elif block["bottom"] >= page_height * 0.94 and len(text) < 80:
                layout_type = "footer"
            elif index == 0 and (float(block.get("font_size", 0.0)) >= median_font * 1.15 or len(text) < 120):
                layout_type = "title"
            elif text.count("|") >= 2 or text.count(";") >= 2:
                layout_type = "table"
            layouts.append(
                {
                    "type": layout_type,
                    "score": 0.95 if layout_type in {"title", "table", "text"} else 0.85,
                    "bbox": [
                        float(block["x0"] * zoom),
                        float(block["top"] * zoom),
                        float(block["x1"] * zoom),
                        float(block["bottom"] * zoom),
                    ],
                }
            )
        return layouts

    @staticmethod
    def _collect_ocr_sources(pages: list[list[dict[str, Any]]]) -> list[str]:
        """逐页取首个 OCR 来源标记，无标记页记 fitz_text（诊断口径）。"""
        sources = []
        for page in pages:
            source = next((str(block.get("ocr_source")) for block in page if block.get("ocr_source")), "fitz_text")
            sources.append(source)
        return sources

    @staticmethod
    def _build_vision_strategy(ocr_sources: list[str], layout_source: str) -> str:
        """按 OCR 来源集合 + 版面来源合成 vision_strategy 标识串（metadata 契约）。"""
        source_set = set(ocr_sources)
        if source_set == {"text_layer"}:
            text_source = "text-layer"
        elif source_set == {"vendored_ocr"}:
            text_source = "vendored-ocr"
        elif source_set == {"text_layer", "vendored_ocr"}:
            text_source = "fused"
        elif source_set == {"fitz_text"}:
            text_source = "fitz"
        elif source_set == {"fitz_ocr"}:
            text_source = "fitz-ocr"
        else:
            text_source = "hybrid-ocr"
        layout_part = "onnx-layout" if layout_source == "onnx" else "heuristic-layout"
        return f"{text_source}+{layout_part}"

    @staticmethod
    def _chunk_blocks(blocks: Sequence[str], chunk_size: int) -> list[str]:
        """纯字符长度聚块：块间以空行拼接，超 chunk_size 先出当前块。"""
        chunks: list[str] = []
        current_parts: list[str] = []
        current_length = 0

        for block in blocks:
            block = block.strip()
            if not block:
                continue

            addition = len(block) + (2 if current_parts else 0)
            if current_parts and current_length + addition > chunk_size:
                chunks.append("\n\n".join(current_parts))
                current_parts = [block]
                current_length = len(block)
                continue

            current_parts.append(block)
            current_length += addition

        if current_parts:
            chunks.append("\n\n".join(current_parts))
        return chunks

    def _merge_vertical_boxes_with_strategy(
        self,
        boxes: Sequence[DeepDocPdfBox],
    ) -> tuple[list[DeepDocPdfBox], str]:
        """委托 UpDownConcatMerger 做上下文段落合并。

        Returns:
            (合并后框列表, 策略名 xgb/heuristic/disabled) 二元组。
        """
        merged, strategy = self._updown_concat.merge(list(boxes))
        return list(merged), strategy

    def _text_merge(self, zoomin: int = 3) -> None:
        """fork 覆写：水平合并时按词界补空格（vendored 版本的唯一偏离）。

        vendored 原版（vendor L892-930）同行跨框拼接为 text 直接相连——
        同一视觉行被表格间隙/公式隔断拆成两框时，"of"+"the"→"ofthe"，
        英文词界丢失（M11，与字符级补空格修复相邻的框级缺陷）。其余逻辑
        （_assign_column、同 layout 守卫、y_dis 阈值）与 vendored 逐行一致。
        偏离记录：上游对齐测试若覆盖本函数，需登记本偏离豁免。
        """
        bxs = self._assign_column(self.boxes, zoomin)

        i = 0
        while i < len(bxs) - 1:
            b = bxs[i]
            b_ = bxs[i + 1]

            if b["page_number"] != b_["page_number"] or b.get("col_id") != b_.get("col_id"):
                i += 1
                continue

            if b.get("layoutno", "0") != b_.get("layoutno", "1") or b.get("layout_type", "") in ["table", "figure", "equation"]:
                i += 1
                continue

            if abs(self._y_dis(b, b_)) < self.mean_height[bxs[i]["page_number"] - 1] / 3:
                bxs[i]["x1"] = b_["x1"]
                bxs[i]["top"] = (b["top"] + b_["top"]) / 2
                bxs[i]["bottom"] = (b["bottom"] + b_["bottom"]) / 2
                # 词界补空格：上框原始文本以字母数字结尾且下框以字母数字开头
                # 时插入单空格（上框已带尾空格/下框自带首空格则不重复）
                if re.search(r"[a-zA-Z0-9]$", b["text"]) and re.match(r"[a-zA-Z0-9]", b_["text"].lstrip()):
                    bxs[i]["text"] += " "
                bxs[i]["text"] += b_["text"]
                bxs.pop(i + 1)
                continue
            i += 1
        self.boxes = bxs

    def _naive_vertical_merge(self, zoomin: int = 3) -> None:
        """fork 覆写：竖向串接加目录条目守卫（vendored 版本的第二个偏离）。

        vendored 原版（vendor L930-1009）的合并条件（同 layoutno、gap ≤
        1.5×行高、水平重叠 ≥30%、行尾无句末标点）对目录页天然全中——目录
        条目之间的行距与正文段落同量级、行尾是页码数字（非句末标点），整页
        目录会被链成一行（端到端实测：15 行目录并成 304 字符单行，上游同样
        受影响）。本覆写只在 feats 判定前加目录条目形态守卫（点线引导符×2+
        行尾 1-4 位页码，与 UpDownConcatMerger._TOC_ENTRY_PATTERN 同源），
        任一端命中即不合并——目录条目各自保留为独立行。其余逻辑（分页页码
        框清理、layoutno 守卫、gap/overlap 阈值、concatting/detach 判定、
        拼接）与 vendored 逐行一致。
        偏离记录：上游对齐测试若覆盖本函数，需登记本偏离豁免。
        """
        bxs = self.boxes

        grouped: dict[Any, list] = {}
        for b in bxs:
            grouped.setdefault((b["page_number"], "x"), []).append(b)

        merged_boxes = []
        for (pg, col), bxs in grouped.items():
            bxs = sorted(bxs, key=lambda x: (x["top"], x["x0"]))
            if not bxs:
                continue

            mh = self.mean_height[pg - 1] if self.mean_height else np.median([b["bottom"] - b["top"] for b in bxs]) or 10

            i = 0
            while i + 1 < len(bxs):
                b = bxs[i]
                b_ = bxs[i + 1]

                if b["page_number"] < b_["page_number"] and re.match(r"[0-9  •一—-]+$", b["text"]):
                    bxs.pop(i)
                    continue

                if not b["text"].strip():
                    bxs.pop(i)
                    continue

                if not b["text"].strip() or b.get("layoutno") != b_.get("layoutno"):
                    i += 1
                    continue

                if b_["top"] - b["bottom"] > mh * 1.5:
                    i += 1
                    continue

                overlap = max(0, min(b["x1"], b_["x1"]) - max(b["x0"], b_["x0"]))
                if overlap / max(1, min(b["x1"] - b["x0"], b_["x1"] - b_["x0"])) < 0.3:
                    i += 1
                    continue

                # fork 偏离（2026-12-04，本函数唯一的行内守卫偏离）：目录条目
                # 形态（点线引导 + 行尾页码）任一端命中即不合并——上游无此
                # 守卫，目录页被链成一行（归因与实测见 docstring）。
                if UpDownConcatMerger._is_toc_entry(b["text"]) or UpDownConcatMerger._is_toc_entry(b_["text"]):
                    i += 1
                    continue

                concatting_feats = [
                    b["text"].strip()[-1] in ",;:'\"，、‘“；：-",
                    len(b["text"].strip()) > 1 and b["text"].strip()[-2] in ",;:'\"，‘“、；：",
                    b_["text"].strip() and b_["text"].strip()[0] in "。；？！?”）),，、：",
                ]
                # features for not concating
                feats = [
                    b.get("layoutno", 0) != b_.get("layoutno", 0),
                    b["text"].strip()[-1] in "。？！?",
                    self.is_english and b["text"].strip()[-1] in ".!?",
                    b["page_number"] == b_["page_number"] and b_["top"] - b["bottom"] > self.mean_height[b["page_number"] - 1] * 1.5,
                    b["page_number"] < b_["page_number"] and abs(b["x0"] - b_["x0"]) > self.mean_width[b["page_number"] - 1] * 4,
                ]
                # split features
                detach_feats = [b["x1"] < b_["x0"], b["x0"] > b_["x1"]]
                if (any(feats) and not any(concatting_feats)) or any(detach_feats):
                    logging.debug(
                        "{} {} {} {}".format(
                            b["text"],
                            b_["text"],
                            any(feats),
                            any(concatting_feats),
                        )
                    )
                    i += 1
                    continue

                b["text"] = (b["text"].rstrip() + " " + b_["text"].lstrip()).strip()
                b["bottom"] = b_["bottom"]
                b["x0"] = min(b["x0"], b_["x0"])
                b["x1"] = max(b["x1"], b_["x1"])
                bxs.pop(i + 1)

            merged_boxes.extend(bxs)

        self.boxes = merged_boxes

    def _filter_forpages(self) -> None:
        """fork 覆写：整体禁用 vendored 第一道 TOC 过滤，语义由 PageNoiseFilter 承担。

        vendored 原版（vendor L1138-1166）仅凭标题词命中（contents/目录/致谢/
        acknowledge$）即删「标题框+下一框」并向后追删至 prefix 重现，存在两个
        已验证问题：
        1. 无目录形态证据门——正文致谢章节标题（中文论文常为独立"致谢"两字）
           命中即整段误删（英文 "Acknowledgement" 因 vendor 模式缺 ment 后缀
           反而不触发；PageNoiseFilter 的宽模式 `acknowledge(?:ment)?s?$` +
           无证据门的旧版则实证误删 MORAN 论文致谢——本覆写前的绕道路径）；
        2. prefix 未经 re.escape，框文本以正则元字符开头（如 "[In"）时
           re.match 直接抛 re.error 使整次解析失败。
        fork 的 PageNoiseFilter（page_filter.py）已含目录形态证据门
        （TOC_ENTRY_EVIDENCE_PATTERN）与 re.escape，且额外覆盖脏页密度过滤，
        独立承担本函数全部语义，故此处整体置空。
        """
        return

    @staticmethod
    def _strip_header_footer_boxes(
        boxes: Sequence[DeepDocPdfBox],
        *,
        band_ratio: int,
        total_pages: int,
        page_heights_pt: dict[int, float] | None = None,
    ) -> tuple[list[DeepDocPdfBox], dict[str, Any]]:
        """页眉页脚过滤：顶/底位置带 × 跨页重复 双条件（DEEPDOC_STRIP_HEADER_FOOTER）。

        判据（2026-12-04 归因：生产 YOLOv10 版面模型无 header/footer 标签，
        garbage 丢弃机制对页眉页脚天然失效）：
        - 位置带：框 top ≤ 页高×band%（顶带）或 bottom ≥ 页高×(1-band%)（底带），
          页高取同页框最大 bottom（页脚框自然贴底，无需页面对象）；
        - 跨页重复：框文本轻归一（去空白、数字掩码为 #，兼容 "第1页/第 2 页"
          逐页变化）后按 (带, 归一文) 统计出现页集合，出现于 ≥2 页且覆盖 ≥50%
          的该带非空页才判页眉页脚；
        - 失败方向安全：单页文档、仅出现 1 次的带内文本、首页大标题（只出现
          一次）一律保留；不含汉字的纯页码正则（updown_concat）不受影响。

        Returns:
            (保留框列表, meta)：meta 含 enabled/removed_count/removed_samples
            与 band_ratio_pct，进 metadata["header_footer_filter"] 可观测。
        """
        meta: dict[str, Any] = {
            "enabled": True,
            "removed_count": 0,
            "removed_samples": [],
            "band_ratio_pct": band_ratio,
        }
        if not boxes or total_pages < 2:
            meta["reason"] = "single_page_or_empty"
            return list(boxes), meta

        def _norm(text: str) -> str:
            return re.sub(r"[0-9]", "#", re.sub(r"\s+", "", text or ""))

        page_height: dict[int, float] = {}
        for box in boxes:
            page = int(box.page)
            page_height[page] = max(page_height.get(page, 0.0), float(box.bottom))

        def _height_of(page: int) -> float:
            # 真实页高（pt，来自 fitz page.rect）优先；打开失败/缺页回退
            # 页内 max(bottom) 估计（该回退在无页脚文档会塌缩成正文底行，
            # 已知边界：模板化相似的底带正文可能误删，见 docstring）。
            if page_heights_pt and page in page_heights_pt:
                return float(page_heights_pt[page])
            return max(page_height.get(page, 1.0), 1.0)

        band = max(1, int(band_ratio)) / 100.0

        zone_by_idx: dict[int, str] = {}
        norm_by_idx: dict[int, str] = {}
        band_pages: dict[str, set[int]] = {"top": set(), "bottom": set()}
        for idx, box in enumerate(boxes):
            height = _height_of(int(box.page))
            zone = ""
            if float(box.top) <= height * band:
                zone = "top"
            elif float(box.bottom) >= height * (1 - band):
                zone = "bottom"
            if not zone:
                continue
            zone_by_idx[idx] = zone
            norm_by_idx[idx] = _norm(box.text)
            band_pages[zone].add(page)

        hits: dict[tuple[str, str], set[int]] = {}
        for idx, key in norm_by_idx.items():
            # 章节标题/章首导语不参与页眉统计（防模板化导语误删，见
            # CHAPTER_TITLE_PREFIX 注释）。
            if RAGFlowPdfParser.CHAPTER_TITLE_PREFIX.match(boxes[idx].text.strip()):
                continue
            zone = zone_by_idx[idx]
            hits.setdefault((zone, key), set()).add(int(boxes[idx].page))

        drop_idxs: set[int] = set()
        for idx, key in norm_by_idx.items():
            zone = zone_by_idx[idx]
            pages_hit = hits.get((zone, key), set())
            if len(pages_hit) < 2:
                continue
            nonempty = band_pages[zone]
            if nonempty and len(pages_hit) / len(nonempty) < 0.5:
                continue
            drop_idxs.add(idx)
            if len(meta["removed_samples"]) < 10:
                meta["removed_samples"].append(boxes[idx].text[:60])
        meta["removed_count"] = len(drop_idxs)
        if not drop_idxs:
            meta["reason"] = "no_crosspage_repeated_band_text"
        return [box for idx, box in enumerate(boxes) if idx not in drop_idxs], meta

    @staticmethod
    def _page_heights_pt(filename: str | bytes | Path) -> dict[int, float]:
        """各页真实高度（pt，fitz page.rect.height）：页眉页脚位置带的可靠基准
        （解析框坐标为 pt）。打开失败返回 {}，调用方回退页内 max(bottom) 估计。"""
        try:
            import fitz

            if isinstance(filename, bytes):
                doc = fitz.open(stream=filename, filetype="pdf")
            else:
                doc = fitz.open(str(filename))
            heights = {int(page.number) + 1: float(page.rect.height) for page in doc}
            doc.close()
            return heights
        except Exception:
            return {}

    def _filter_boxes_with_meta(
        self,
        boxes: Sequence[DeepDocPdfBox],
        *,
        total_pages: int | None = None,
    ) -> tuple[list[DeepDocPdfBox], dict[str, Any]]:
        """委托 PageNoiseFilter 做脏页过滤，透传过滤元信息。"""
        filtered, meta = self._page_filter.filter_boxes(list(boxes), total_pages=total_pages)
        return list(filtered), meta

    def _extract_artifacts(
        self,
        boxes: Sequence[DeepDocPdfBox],
        *,
        page_images: dict[int, Image.Image] | None = None,
        zoom_map: dict[int, float] | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """委托 PdfArtifactExtractor 抽表格/图片 artifact（附页图与 zoom）。"""
        return self._artifact_extractor.extract(list(boxes), page_images=page_images, zoom_map=zoom_map)

    def _render_artifact_pages(
        self,
        filename: str | bytes | Path,
        artifact_boxes: Sequence[DeepDocPdfBox],
        zoom_map: dict[int, float] | None = None,
    ) -> dict[int, Image.Image]:
        """把含表格/图片 artifact 的页从 fitz 渲染为 PIL，只渲染这些页。

        与 _extract_fused_pages 的全量 numpy 渲染串行（调用方先释放 image_list），
        避免大 PDF 同时持有全量渲染 buffer 与 artifact PIL 页导致双倍内存 OOM。
        """
        artifact_pages = sorted({box.page for box in artifact_boxes if box.page >= 1})
        return self._render_pages(filename, artifact_pages, zoom_map=zoom_map)

    def _render_pages(
        self,
        filename: str | bytes | Path,
        pages: Sequence[int],
        *,
        zoom_map: dict[int, float] | None = None,
    ) -> dict[int, Image.Image]:
        """按需把指定页（1-based）从 fitz 渲染为 PIL，其余页零开销。"""
        if not pages:
            return {}
        fitz = self._import_fitz()
        doc = fitz.open(stream=filename, filetype="pdf") if isinstance(filename, bytes) else fitz.open(str(filename))
        try:
            def _page_image(page_num: int) -> Image.Image:
                """渲染单页为 PIL 图（闭包内使用，zoom 取 zoom_map 缺省 2）。"""
                zoom = float(zoom_map.get(page_num, 2.0) if zoom_map else 2.0)
                pix = doc.load_page(page_num - 1).get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
                img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                return Image.fromarray(img[:, :, :3] if pix.n == 4 else img)

            return {page_num: _page_image(page_num) for page_num in pages}
        finally:
            doc.close()

    # ------------------------------------------------------------------
    # 公式识别（pix2text-mfr）：layout equation 区域 → LaTeX box
    # ------------------------------------------------------------------

    @classmethod
    def _collect_equation_regions(cls, page_layout: Sequence[Sequence[dict[str, Any]]]) -> list[dict[str, Any]]:
        """从 page_layout 收集 equation 区域（PDF 点坐标，1-based 页码）。

        page_layout 是 apply_layouts 返回的逐页 normalized_layouts，type 大小写
        不稳定（YOLOv10 类定义是 "Equation"、forward 输出实测为小写 "equation"），
        统一 lower() 比较。同时做嵌套去重：layout 模型对同一公式常同时给出
        整块框与逐行拆分框，子区域 ≥80% 面积嵌套进另一区域时丢弃子区域。

        表题/图题行常被误检成 equation（表题里满是斜体数学符号，如
        "不同m,n,r,OS下算法迭代步数比"）：与 caption 类版面区域 ≥70% 重叠的
        equation 区域直接跳过，避免表题被识别成乱 LaTeX（重复且丢表题）。
        """
        regions: list[dict[str, Any]] = []
        for page_index, layouts in enumerate(page_layout):
            caption_layouts = [
                {
                    "page": page_index + 1,
                    "x0": float(item["x0"]),
                    "x1": float(item["x1"]),
                    "top": float(item["top"]),
                    "bottom": float(item["bottom"]),
                }
                for item in (layouts or [])
                if "caption" in str(item.get("type", "")).lower()
            ]
            for item in layouts or []:
                if str(item.get("type", "")).lower() != "equation":
                    continue
                if float(item.get("score", 0.0)) < cls.FORMULA_LAYOUT_SCORE_THR:
                    continue
                region = {
                    "page": page_index + 1,
                    "x0": float(item["x0"]),
                    "x1": float(item["x1"]),
                    "top": float(item["top"]),
                    "bottom": float(item["bottom"]),
                }
                if any(
                    cls._region_contain_ratio(region, caption) >= cls.FORMULA_BOX_CONTAIN_RATIO
                    for caption in caption_layouts
                ):
                    continue
                regions.append(region)
        return cls._dedupe_equation_regions(regions)

    @classmethod
    def _dedupe_equation_regions(cls, regions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """嵌套区域去重：保留外围大框（整块公式），丢弃被包住 ≥80% 的逐行碎框。"""
        kept: list[dict[str, Any]] = []
        for region in regions:
            if any(
                other is not region
                and other["page"] == region["page"]
                and cls._region_contain_ratio(region, other) >= cls.FORMULA_REGION_DEDUPE_RATIO
                for other in regions
            ):
                continue
            kept.append(region)
        return kept

    @staticmethod
    def _region_contain_ratio(inner: dict[str, Any], outer: dict[str, Any]) -> float:
        """inner 面积落入 outer 的比例（同页局部坐标；跨页恒为 0）。"""
        if inner["page"] != outer["page"]:
            return 0.0
        overlap_w = min(inner["x1"], outer["x1"]) - max(inner["x0"], outer["x0"])
        overlap_h = min(inner["bottom"], outer["bottom"]) - max(inner["top"], outer["top"])
        if overlap_w <= 0 or overlap_h <= 0:
            return 0.0
        inner_area = max((inner["x1"] - inner["x0"]) * (inner["bottom"] - inner["top"]), 1e-6)
        return (overlap_w * overlap_h) / inner_area

    @staticmethod
    def _box_in_region_ratio(box: DeepDocPdfBox, region: dict[str, Any]) -> float:
        """box 面积落入公式区域的比例（同页局部坐标；跨页恒为 0）。

        页码守卫必需：页坐标是页内局部系，不同页同坐标即重叠。无守卫时
        误检的巨型 equation 区域会跨页吞掉别页正文（实测：p5 的 405×71
        误检区域以 0.82 覆盖率吞掉 p1 摘要框，p1 只剩 title/caption）。
        """
        if int(box.page) != int(region.get("page", -1)):
            return 0.0
        overlap_w = min(box.x1, region["x1"]) - max(box.x0, region["x0"])
        overlap_h = min(box.bottom, region["bottom"]) - max(box.top, region["top"])
        if overlap_w <= 0 or overlap_h <= 0:
            return 0.0
        box_area = max((box.x1 - box.x0) * (box.bottom - box.top), 1e-6)
        return (overlap_w * overlap_h) / box_area

    def _recognize_equation_regions(
        self,
        filename: str | bytes | Path,
        page_layout: Sequence[Sequence[dict[str, Any]]],
        *,
        zoom_map: dict[int, float] | None = None,
        enabled: bool | None = None,
        failure_policy: str = "keep_ocr_text",
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """equation 区域 → LaTeX 识别结果 + 元信息。

        返回的每个 result dict 含 page/bbox/latex/inline/text（text 已带 $ 格式），
        供 _apply_formula_boxes 合成 box。模型不可用按 ``failure_policy``：
        ``"keep_ocr_text"``（默认）返回空公式结果（软降级，元数据可见）；
        ``"raise"`` 抛 :class:`FormulaModelUnavailableError` 由宿主决策。
        单区域识别失败仍逐项容错（解析健壮性，非能力降级）。
        """
        if enabled is False:
            return [], {"source": "disabled", "equation_regions": 0}
        regions = self._collect_equation_regions(page_layout)
        if not regions:
            return [], {"source": "none", "equation_regions": 0}
        status = get_formula_model_status()
        if not status["available"]:
            # 回退必须可见（历史教训：xgboost 静默回退 4 个月无人知）。
            # 发包模式：是否接受「保留 OCR 文本」由调用方经 failure_policy 声明
            if failure_policy == "raise":
                raise FormulaModelUnavailableError(
                    f"DeepDoc 公式识别模型不可用（{', '.join(status['missing'])}）: "
                    f"{status['model_dir']}"
                )
            logger.warning(
                "DeepDoc 公式识别模型不可用，公式区域保留 OCR 文本（公式输出质量下降）",
                model_dir=status["model_dir"],
                missing=", ".join(status["missing"]),
                equation_regions=len(regions),
            )
            return [], {
                "source": "skipped_model_unavailable",
                "equation_regions": len(regions),
                "missing": status["missing"],
            }
        recognizer = load_formula_recognizer()

        # 按页批处理：渲染一页 → 识别该页全部 region → 释放该页 PIL。
        # 一次性渲染全部含公式页时，数学专著（每页有公式）500 页 × zoom=2
        # （约 6MB/页）≈ 3GB PIL 同时驻留，与 arq 并发相乘直接撞顶内存。
        results: list[dict[str, Any]] = []
        failed = 0
        page_widths: dict[int, int] = {}
        regions_by_page: dict[int, list[dict[str, Any]]] = {}
        for region in regions:
            regions_by_page.setdefault(int(region["page"]), []).append(region)
        for page_num in sorted(regions_by_page):
            page_images = self._render_pages(filename, [page_num], zoom_map=zoom_map)
            page_image = page_images.get(page_num)
            if page_image is None:
                failed += len(regions_by_page[page_num])
                continue
            page_widths[page_num] = page_image.size[0]
            zoom = float(zoom_map.get(page_num, 2.0) if zoom_map else 2.0)
            for region in regions_by_page[page_num]:
                crop = self._crop_formula_image(page_image, region, zoom)
                if crop is None:
                    failed += 1
                    continue
                try:
                    latex = recognizer.recognize(crop)
                except Exception as exc:
                    # 单个公式失败不阻断整篇解析；该区域保留 OCR 碎片。
                    logger.warning(
                        "DeepDoc 公式识别失败（该区域保留 OCR 文本）",
                        error=str(exc),
                        page=region["page"],
                    )
                    failed += 1
                    continue
                if not latex:
                    failed += 1
                    continue
                inline = (region["x1"] - region["x0"]) < self.FORMULA_INLINE_WIDTH_RATIO * page_widths[page_num] / zoom
                results.append(
                    {
                        **region,
                        "latex": latex,
                        "inline": inline,
                        "text": f"${latex}$" if inline else f"$$\n{latex}\n$$",
                    }
                )
        meta = {
            "source": "pix2text_mfr",
            "precision": recognizer.precision,
            "equation_regions": len(regions),
            "recognized": len(results),
            "failed": failed,
        }
        logger.info(
            "DeepDoc 公式识别完成",
            equation_regions=len(regions),
            recognized=len(results),
            failed=failed,
            precision=recognizer.precision,
        )
        return results, meta

    def _crop_formula_image(
        self,
        page_image: Image.Image,
        region: dict[str, Any],
        zoom: float,
    ) -> np.ndarray | None:
        """按 PDF 点坐标（含 padding）从渲染页图裁出公式区域 numpy 图。"""
        pad = self.FORMULA_CROP_PADDING
        img_h, img_w = page_image.size[1], page_image.size[0]
        x0 = max(0, int((region["x0"] - pad) * zoom))
        x1 = min(img_w, int((region["x1"] + pad) * zoom))
        top = max(0, int((region["top"] - pad) * zoom))
        bottom = min(img_h, int((region["bottom"] + pad) * zoom))
        if x1 - x0 < 12 or bottom - top < 8:
            return None
        return np.asarray(page_image)[top:bottom, x0:x1]

    def _apply_formula_boxes(
        self,
        all_boxes: list[DeepDocPdfBox],
        formula_results: Sequence[dict[str, Any]],
    ) -> tuple[list[DeepDocPdfBox], int]:
        """把公式识别结果合成为文本 box，并剔除区域内的 OCR 碎片框。

        合成 box 的 layout_type 沿用 "figure"（与公式内 OCR 碎片现状一致，
        _text_merge 只横向合并 {"text",""}，figure 框独立成行不被并入段落），
        layoutno 用 "equation-synth-N" 前缀：_collect_artifact_boxes 据此把
        公式 box 挡在 artifact 流外（公式不是图片，无需 crop/判真）。
        col_id 取被剔除碎片框的多数列（双栏论文阅读顺序依赖列号）。
        """
        kept: list[DeepDocPdfBox] = []
        # 先把所有区域内碎片框标记待剔除；被剔除框的 col_id 用于合成 box 列号。
        # caption/title 框不剔：layout 常把公式编号行（如 "(19)"）检成 equation，
        # 其区域与表题/图题行高度重叠，误剔会把表题从 MD 里整行抹掉（实测回
        # 归：一份论文 6 个表题全部消失）。剔除目标只是公式区内部的 OCR 碎片。
        removed: list[DeepDocPdfBox] = []
        for box in all_boxes:
            layout_type = (box.layout_type or "").lower()
            layoutno = (box.layoutno or "").lower()
            if (
                layout_type == "table"
                or "caption" in layout_type
                or "caption" in layoutno
                or layout_type == "title"
            ):
                kept.append(box)
                continue
            if any(
                self._box_in_region_ratio(box, region) >= self.FORMULA_BOX_CONTAIN_RATIO
                for region in formula_results
            ):
                removed.append(box)
                continue
            kept.append(box)
        for index, result in enumerate(formula_results):
            col_counter: dict[int, int] = {}
            for box in removed:
                if self._box_in_region_ratio(box, result) >= self.FORMULA_BOX_CONTAIN_RATIO:
                    col_counter[box.col_id] = col_counter.get(box.col_id, 0) + 1
            col_id = max(col_counter, key=col_counter.get) if col_counter else 0
            kept.append(
                DeepDocPdfBox(
                    page=result["page"],
                    x0=result["x0"],
                    x1=result["x1"],
                    top=result["top"],
                    bottom=result["bottom"],
                    text=result["text"],
                    col_id=col_id,
                    position_tag=self._line_tag(
                        {
                            "page_number": result["page"],
                            "x0": result["x0"],
                            "x1": result["x1"],
                            "top": result["top"],
                            "bottom": result["bottom"],
                        }
                    ),
                    positions=[
                        [
                            float(result["page"]),
                            result["x0"],
                            result["x1"],
                            result["top"],
                            result["bottom"],
                        ]
                    ],
                    layout_type="figure",
                    layoutno=f"equation-synth-{index}",
                )
            )
        # 合成 box 插回原 all_boxes 顺序位置不必要：下游统一按 (page, col, top, x0) 排序。
        return kept, len(removed)

    @staticmethod
    def _build_table_regions_metadata(
        artifacts: dict[str, list[dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        """artifacts 的 tables 转正序 table_regions 元数据（reading_order 消费）。
        
        每项含 artifact_id/pages/bbox/caption/html/成员文本与成员框坐标/
        TSR 结构摘要（行列数、结构框），成员框供正文按框剔除。
        """
        table_regions: list[dict[str, Any]] = []
        ordered_tables = sorted(
            artifacts.get("tables", []),
            key=lambda table: (
                min(table.get("pages") or [0]),
                float((table.get("bbox") or {}).get("top", 0.0)),
                float((table.get("bbox") or {}).get("x0", 0.0)),
            ),
        )
        per_page_index: dict[int, int] = {}
        for table in ordered_tables:
            table_structure = dict(table.get("table_structure") or {})
            structured_boxes = list(table_structure.get("structured_boxes") or [])
            pages = list(table.get("pages") or [])
            first_page = min(pages) if pages else 0
            region_index_on_page = per_page_index.get(first_page, 0)
            per_page_index[first_page] = region_index_on_page + 1
            member_texts = [
                str(member.get("text", "")).strip()
                for member in table.get("members", [])
                if str(member.get("text", "")).strip()
            ]
            row_ids = sorted({str(box.get("R")) for box in structured_boxes if box.get("R") is not None})
            col_ids = sorted({str(box.get("C")) for box in structured_boxes if box.get("C") is not None})
            # 成员框（页级 bbox）供正文剔除按框匹配：联合 bbox 应用到 pages 全部页
            # 在跨页/误检时不可信（见 _drop_boxes_consumed_by_tables）。
            member_bboxes = [
                {
                    "page": int(member.get("page", 0) or 0),
                    "x0": float(member.get("x0", 0.0)),
                    "x1": float(member.get("x1", 0.0)),
                    "top": float(member.get("top", 0.0)),
                    "bottom": float(member.get("bottom", 0.0)),
                }
                for member in table.get("members", [])
            ]
            table_regions.append(
                {
                    "artifact_id": table.get("artifact_id"),
                    "pages": pages,
                    "page_start": first_page,
                    "region_index_on_page": region_index_on_page,
                    "bbox": dict(table.get("bbox") or {}),
                    "caption": table.get("caption", ""),
                    "text": table.get("text", ""),
                    "member_texts": member_texts,
                    "member_text_count": len(member_texts),
                    "member_bboxes": member_bboxes,
                    "html": table.get("html", ""),
                    "html_source": table.get("html_source", ""),
                    "table_structure_source": table_structure.get("source", ""),
                    "prediction_pages": int(table_structure.get("prediction_pages") or 0),
                    "prediction_count": int(table_structure.get("prediction_count") or 0),
                    "row_count": len(row_ids),
                    "column_count": len(col_ids),
                    "structured_box_count": len(structured_boxes),
                    "structured_boxes": structured_boxes,
                    "has_image": bool(table.get("has_image")),
                    "caption_boxes": list(table.get("caption_boxes") or []),
                }
            )
        return table_regions

    @staticmethod
    def _build_figure_regions_metadata(
        artifacts: dict[str, list[dict[str, Any]]],
        *,
        raster_images_by_page: dict[int, list[dict[str, Any]]] | None = None,
        figure_salt: str = "",
    ) -> list[dict[str, Any]]:
        """构建 figure regions。

        ``raster_images_by_page`` 提供时（full 流水线始终提供），figure 组必须与
        该组所在某页的 PDF 内嵌栅格图有实际重叠才保留。layout 模型常把行间
        公式区标成 figure，公式是矢量绘制、没有内嵌位图，据此把公式组降级
        （不进 reading_order、不生成 ![Figure N:] 占位符），避免正文公式推导
        被占位符切碎（实测一份论文里 Figure 2 占位符在公式区重复出现 7 次）。
        未提供时（调用方拿不到栅格信息，如旧测试）退回旧行为按 has_image 判。

        ``figure_salt`` 与正文渲染（_build_reading_order_metadata）同源传入：
        region.placeholder 与正文占位符同一表达式生成，保证替换 map key 与
        正文恒同构——此前 region 无 placeholder 键、出口兜底成无盐形态而正文
        带盐，full 模式图片替换静默不命中（盐化批次 e4abc769 的漏网点）。
        """
        figure_regions: list[dict[str, Any]] = []
        ordered_figures = sorted(
            artifacts.get("figures", []),
            key=lambda figure: (
                min(figure.get("pages") or [0]),
                float((figure.get("bbox") or {}).get("top", 0.0)),
                float((figure.get("bbox") or {}).get("x0", 0.0)),
            ),
        )
        per_page_index: dict[int, int] = {}
        dropped_no_image = 0
        for figure in ordered_figures:
            image = figure.get("image")
            image_blobs = list(getattr(image, "blobs", [])) if image is not None else []
            keep = bool(image_blobs)
            if keep and raster_images_by_page:
                keep = any(
                    PdfArtifactExtractor.bbox_overlap_ratio(
                        dict(figure.get("bbox") or {}),
                        raster,
                    ) > 0.05
                    for page in (figure.get("pages") or [])
                    for raster in (raster_images_by_page.get(int(page)) or [])
                )
            if not keep:
                dropped_no_image += 1
                continue
            pages = list(figure.get("pages") or [])
            first_page = min(pages) if pages else 0
            region_index_on_page = per_page_index.get(first_page, 0)
            per_page_index[first_page] = region_index_on_page + 1
            member_texts = [
                str(member.get("text", "")).strip()
                for member in figure.get("members", [])
                if str(member.get("text", "")).strip()
            ]
            member_bboxes = [
                {
                    "page": int(member.get("page", 0) or 0),
                    "x0": float(member.get("x0", 0.0)),
                    "x1": float(member.get("x1", 0.0)),
                    "top": float(member.get("top", 0.0)),
                    "bottom": float(member.get("bottom", 0.0)),
                }
                for member in figure.get("members", [])
            ]
            figure_regions.append(
                make_figure_region(
                    artifact_id=str(figure.get("artifact_id") or ""),
                    placeholder=figure_placeholder(
                        figure_salt, str(figure.get("artifact_id") or "")
                    ),
                    pages=pages,
                    page_start=first_page,
                    bbox=dict(figure.get("bbox") or {}),
                    caption=figure.get("caption", ""),
                    text=figure.get("text", ""),
                    member_texts=member_texts,
                    member_bboxes=member_bboxes,
                    image_blobs=image_blobs,
                    region_index_on_page=region_index_on_page,
                    member_text_count=len(member_texts),
                    has_image=True,
                    caption_boxes=list(figure.get("caption_boxes") or []),
                )
            )
        if dropped_no_image:
            logger.info(
                "DeepDoc figure 无内嵌栅格图组已降级（不生成占位符）",
                dropped_count=dropped_no_image,
            )
        return figure_regions

    @staticmethod
    def _drop_boxes_consumed_by_artifacts(
        text_boxes: Sequence[DeepDocPdfBox],
        table_regions: Sequence[dict[str, Any]],
        figure_regions: Sequence[dict[str, Any]] = (),
        *,
        overlap_threshold: float = 0.6,
    ) -> list[DeepDocPdfBox]:
        """剔除「被保留 table/figure artifact 的成员框」覆盖的正文框（同页 IoMin > threshold）。

        对齐上游 _extract_table_figure 的标签语义：上游把 layout_type 为
        table/figure 的框都 pop 出正文流，正文不因几何误判被删。我们的等价物
        是按**成员框逐框匹配**（成员即 layout 打标的 table/figure 框），而不是
        把组联合 bbox 应用到 region["pages"] 的全部页——联合 bbox 在误检时不
        具备整页代表性（实测误标题注曾把表组撑成 6 页近全页 bbox，几何剔除
        整章删除 §1-§3）。region 缺 member_bboxes（旧调用方）时回退联合 bbox 口径。

        只对「保留的」artifact 剔成员：表格文字/图内 OCR 文字已随 [TABLE]/HTML
        entry 或图片占位符进入 reading_order，留在正文重复两份（实测图 1 图例
        「OS=5/OS=10/m=100…」数字流留在正文，embedding 全是噪声）；质量门降级
        的假表/无栅格假 figure 不进 regions，其文本自然保留正文。"""
        member_bboxes_by_page: dict[int, list[dict[str, Any]]] = {}
        fallback_regions_by_page: dict[int, list[dict[str, Any]]] = {}
        for region in (*table_regions, *figure_regions):
            member_bboxes = list(region.get("member_bboxes") or [])
            if member_bboxes:
                for member in member_bboxes:
                    member_bboxes_by_page.setdefault(int(member.get("page", 0)), []).append(member)
                continue
            # 联合 bbox 回退口径只对旧构造方兼容：它把误检组的联合框应用到全部
            # 页——正是成员制语义要消灭的「几何误判整章删文」路径。触发即告警，
            # 出现说明有新 region 构造方漏带 member_bboxes，需修构造方而非放任。
            bbox = region.get("bbox") or {}
            if not bbox:
                continue
            logger.warning(
                "DeepDoc artifact region 缺 member_bboxes，正文剔除退回联合 bbox 口径",
                region_keys=sorted(region.keys()),
                region_pages=region.get("pages") or region.get("page_start"),
            )
            for page in region.get("pages") or [region.get("page_start")]:
                if page is None:
                    continue
                fallback_regions_by_page.setdefault(int(page), []).append(bbox)
        if not text_boxes or not (member_bboxes_by_page or fallback_regions_by_page):
            return list(text_boxes)
        kept: list[DeepDocPdfBox] = []
        for box in text_boxes:
            page = int(box.page)
            candidates_by_page = member_bboxes_by_page.get(page) or fallback_regions_by_page.get(page)
            if candidates_by_page and any(
                PdfArtifactExtractor.bbox_overlap_ratio(
                    {
                        "x0": box.x0,
                        "x1": box.x1,
                        "top": box.top,
                        "bottom": box.bottom,
                    },
                    region_bbox,
                )
                > overlap_threshold
                for region_bbox in candidates_by_page
            ):
                continue
            kept.append(box)
        return kept

    @staticmethod
    def _drop_attached_caption_boxes(
        text_boxes: Sequence[DeepDocPdfBox],
        table_regions: Sequence[dict[str, Any]],
        figure_regions: Sequence[dict[str, Any]],
        *,
        overlap_threshold: float = 0.5,
    ) -> list[DeepDocPdfBox]:
        """把已挂载到表/图组的题注框从正文流剔除（对齐上游 caption 框出正文流）。

        题注文本已随 table/figure entry 的 caption 字段进入 reading_order，留在
        正文会重复（且与组内公式编号混排）。只剔「挂载成功」的题注坐标：未挂载
        的题注（跨页/悬空/误标框）保留正文，绝不按 layout_type 几何批量删——
        上游的 caption pop 也只针对真实挂载的那几个框。"""
        caption_bboxes_by_page: dict[int, list[dict[str, Any]]] = {}
        for regions in (table_regions, figure_regions):
            for region in regions:
                for cap in region.get("caption_boxes") or []:
                    caption_bboxes_by_page.setdefault(int(cap.get("page", 0)), []).append(cap)
        if not caption_bboxes_by_page or not text_boxes:
            return list(text_boxes)
        kept: list[DeepDocPdfBox] = []
        for box in text_boxes:
            caps = caption_bboxes_by_page.get(int(box.page))
            if caps and any(
                PdfArtifactExtractor.bbox_overlap_ratio(
                    {
                        "x0": box.x0,
                        "x1": box.x1,
                        "top": box.top,
                        "bottom": box.bottom,
                    },
                    {"x0": cap["x0"], "x1": cap["x1"], "top": cap["top"], "bottom": cap["bottom"]},
                )
                > overlap_threshold
                for cap in caps
            ):
                continue
            kept.append(box)
        return kept

    @classmethod
    def _absorb_equation_number_pseudo_columns(
        cls, text_boxes: Sequence[DeepDocPdfBox]
    ) -> Sequence[DeepDocPdfBox]:
        """公式编号伪栏吸附：某栏成员**全部**为编号模式窄框时判为伪栏，成员
        逐个吸附到右侧纵向邻近的宽正文行（继承其 col_id）。

        判据设计（2026-12-04 构造 PDF 实测归因）：单栏论文的编号框被分栏
        KMeans 聚成伪栏的前提是该栏成员全为编号窄框——双栏论文的编号与
        正文同栏（成员不全为编号），天然不触发，双栏阅读序修复不受影响。
        吸附目标条件：非编号样式文本框（排除其他伪栏成员/编号碎片；公式行
        的 LaTeX 文本不是编号样式，是编号的真正归宿）、编号在候选行右半区
        开始、纵向中心距 < 1.5×编号框高。无合格候选保持原栏（失败方向安全）。"""
        if not text_boxes:
            return text_boxes
        pages: dict[int, list[DeepDocPdfBox]] = {}
        for box in text_boxes:
            pages.setdefault(int(box.page), []).append(box)
        for boxes in pages.values():
            xs0 = min(box.x0 for box in boxes)
            page_width = max(box.x1 for box in boxes) - xs0
            if page_width <= 0:
                continue
            by_col: dict[int, list[DeepDocPdfBox]] = {}
            for box in boxes:
                by_col.setdefault(int(box.col_id), []).append(box)
            # 先判定全部伪栏，再统一吸附——避免吸附改写 col_id 后分组漂移。
            pseudo_columns: list[list[DeepDocPdfBox]] = [
                members
                for members in by_col.values()
                if members
                and all(
                    cls.EQUATION_NUMBER_PATTERN.match((member.text or "").strip())
                    and (member.x1 - member.x0) < page_width * cls.EQUATION_NUMBER_WIDTH_RATIO
                    for member in members
                )
            ]
            for members in pseudo_columns:
                for num in members:
                    center = (num.top + num.bottom) / 2
                    height = max(num.bottom - num.top, 1.0)
                    best: DeepDocPdfBox | None = None
                    best_gap = float("inf")
                    for cand in boxes:
                        if cand is num or int(cand.col_id) == int(num.col_id):
                            continue
                        # 候选不能也是编号样式框（其他伪栏成员/别的编号碎片）；
                        # 公式行（LaTeX 文本）是合法锚点——编号的真正归宿。
                        if cls.EQUATION_NUMBER_PATTERN.match((cand.text or "").strip()):
                            continue
                        if num.x0 < cand.x0:
                            continue
                        gap = abs((cand.top + cand.bottom) / 2 - center)
                        if gap > height * cls.ABSORB_Y_CENTER_TOL:
                            continue
                        if gap < best_gap:
                            best, best_gap = cand, gap
                    if best is not None:
                        num.col_id = best.col_id
                        # top 对齐锚点行（吸附后同栏同 y，排序键 top 优先——
                        # 不对齐则编号以 1~2pt 的 top 差排在公式前面）。
                        num.top = max(num.top, best.top)
        return text_boxes

    @staticmethod
    def _build_reading_order_metadata(
        text_boxes: Sequence[DeepDocPdfBox],
        table_regions: Sequence[dict[str, Any]],
        figure_regions: Sequence[dict[str, Any]],
        figure_salt: str = "",
    ) -> list[dict[str, Any]]:
        """文本框 + 表/图 region 合成全局阅读序 entry 列表。
        
        排序键 (页, 列, top, x0, kind 权重)；每个 entry 带 kind/page/
        source_id/global_order/order_on_page，是 full 模式 MD 与分块的唯一来源。
        """
        entries: list[dict[str, Any]] = []

        for box in text_boxes:
            bbox = {
                "x0": float(box.x0),
                "x1": float(box.x1),
                "top": float(box.top),
                "bottom": float(box.bottom),
            }
            entries.append(
                {
                    "kind": "text",
                    "page": int(box.page),
                    "col_id": int(box.col_id),
                    "bbox": bbox,
                    "text": box.text,
                    "layout_type": box.layout_type or "text",
                    "position_tag": box.position_tag,
                    "source_id": box.position_tag or box.line_tag(),
                }
            )

        for region in table_regions:
            bbox = dict(region.get("bbox") or {})
            page = int(region.get("page_start") or (min(region.get("pages") or [1])))
            entries.append(
                {
                    "kind": "table",
                    "page": page,
                    "bbox": bbox,
                    "text": str(region.get("text", "")),
                    "caption": str(region.get("caption", "")),
                    "layout_type": "table",
                    "artifact_id": region.get("artifact_id"),
                    "source_id": region.get("artifact_id"),
                    "html": region.get("html", ""),
                    "html_source": region.get("html_source", ""),
                    "table_structure_source": region.get("table_structure_source", ""),
                }
            )

        for region in figure_regions:
            bbox = dict(region.get("bbox") or {})
            page = int(region.get("page_start") or (min(region.get("pages") or [1])))
            artifact_id = str(region.get("artifact_id") or "")
            entries.append(
                {
                    "kind": "figure",
                    "page": page,
                    "bbox": bbox,
                    "text": str(region.get("text", "")),
                    "caption": str(region.get("caption", "")),
                    "layout_type": "figure",
                    "artifact_id": artifact_id,
                    "source_id": artifact_id,
                    "image_placeholder": (
                        figure_placeholder(figure_salt, artifact_id) if artifact_id else ""
                    ),
                }
            )

        ordered = sorted(
            entries,
            key=lambda item: (
                int(item.get("page", 0)),
                int(item.get("col_id", 0)),
                float((item.get("bbox") or {}).get("top", 0.0)),
                float((item.get("bbox") or {}).get("x0", 0.0)),
                0 if item.get("kind") == "text" else 1 if item.get("kind") == "table" else 2,
            ),
        )

        page_counters: dict[int, int] = {}
        for global_index, entry in enumerate(ordered):
            page = int(entry.get("page", 0))
            order_on_page = page_counters.get(page, 0)
            page_counters[page] = order_on_page + 1
            entry["global_order"] = global_index
            entry["order_on_page"] = order_on_page
        return ordered

    @staticmethod
    def _reading_order_entry_text(entry: dict[str, Any]) -> str:
        """entry 转输出文本：text 直出；table 优先内联 HTML（回退 [TABLE]+文本）；
        figure 为 ![alt](占位符)（无占位符回退 [FIGURE] 文本块）。"""
        kind = str(entry.get("kind", "text"))
        if kind == "text":
            return str(entry.get("text", "")).strip()
        if kind == "table":
            caption = str(entry.get("caption", "")).strip()
            # TSR 识别出的 HTML 表格直接内联（对齐上游 return_html 行为）；
            # 无 HTML 时回退 [TABLE] + 成员文本，保证可读。
            html = str(entry.get("html", "")).strip()
            if html:
                parts = [part for part in [caption, html] if part]
                return "\n\n".join(parts)
            text = str(entry.get("text", "")).strip()
            prefix = "[TABLE]"
            parts = [part for part in [prefix, caption, text] if part]
            return "\n".join(parts).strip()
        if kind == "figure":
            caption = str(entry.get("caption", "")).strip()
            artifact_id = str(entry.get("source_id", "") or "")
            placeholder = str(entry.get("image_placeholder", "") or "")
            alt = caption or f"Figure {artifact_id}" if artifact_id else "Figure"
            if placeholder:
                return f"![{alt}]({placeholder})"
            # 没有占位符时回退到纯文本标记，保证即使上传失败也有可读内容
            text = str(entry.get("text", "")).strip()
            parts = [part for part in ["[FIGURE]", caption, text] if part]
            return "\n".join(parts).strip()
        return str(entry.get("text", "")).strip()

    @classmethod
    def _build_structured_chunks(
        cls,
        reading_order: Sequence[dict[str, Any]],
        *,
        chunk_size: int,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        """按 reading_order 聚块并记录 chunk 结构信息。
        
        Returns:
            (chunks, chunk_structure) 二元组；structure 每项含 chunk_index/
            entry_kinds/entry_source_ids/pages，供 chunk 级溯源；无 entry 时
            回退纯文本聚块、structure 为空。
        """
        chunks: list[str] = []
        chunk_structure: list[dict[str, Any]] = []
        current_parts: list[str] = []
        current_entries: list[dict[str, Any]] = []
        current_length = 0

        def flush() -> None:
            """把累积中的 entry 落成 chunk 并记录结构信息（来源/页码/类型）。"""
            nonlocal current_parts, current_entries, current_length
            if not current_parts:
                return
            chunk_text = "\n\n".join(current_parts).strip()
            if not chunk_text:
                current_parts = []
                current_entries = []
                current_length = 0
                return
            chunks.append(chunk_text)
            chunk_structure.append(
                {
                    "chunk_index": len(chunks) - 1,
                    "entry_kinds": [str(entry.get("kind", "")) for entry in current_entries],
                    "entry_source_ids": [str(entry.get("source_id", "")) for entry in current_entries],
                    "pages": sorted({int(entry.get("page", 0)) for entry in current_entries}),
                    "entry_count": len(current_entries),
                }
            )
            current_parts = []
            current_entries = []
            current_length = 0

        for entry in reading_order:
            block = cls._reading_order_entry_text(entry)
            if not block:
                continue
            addition = len(block) + (2 if current_parts else 0)
            if current_parts and current_length + addition > chunk_size:
                flush()
            current_parts.append(block)
            current_entries.append(dict(entry))
            current_length += len(block) + (2 if len(current_parts) > 1 else 0)

        flush()
        if chunks:
            return chunks, chunk_structure
        fallback = cls._chunk_blocks(
            [cls._reading_order_entry_text(entry) for entry in reading_order if cls._reading_order_entry_text(entry)],
            chunk_size=chunk_size,
        )
        return fallback, []

    @staticmethod
    def _chars_by_page(boxes: Sequence[DeepDocPdfBox]) -> dict[int, int]:
        """按页统计 boxes 文本字符数，用于分阶段诊断整页内容丢失。"""
        totals: dict[int, int] = {}
        for box in boxes:
            page = int(box.page)
            totals[page] = totals.get(page, 0) + len(str(box.text or ""))
        return totals

    @staticmethod
    def _reading_order_entries_by_page(reading_order: Sequence[dict[str, Any]]) -> dict[int, int]:
        """按页统计 reading_order entry 数（分阶段诊断口径）。"""
        counts: dict[int, int] = {}
        for entry in reading_order:
            page = int(entry.get("page", 0))
            counts[page] = counts.get(page, 0) + 1
        return counts

    @staticmethod
    def _collect_artifact_boxes(
        all_boxes: Sequence[DeepDocPdfBox],
        chunk_boxes: Sequence[DeepDocPdfBox],
    ) -> list[DeepDocPdfBox]:
        """从全量框筛出可进 artifact 流的框：保留页内、非公式、有文本或表图版面。"""
        kept_pages = {box.page for box in chunk_boxes}
        if not kept_pages:
            kept_pages = {box.page for box in all_boxes}
        return [
            box
            for box in all_boxes
            # layoutno "equation-*"（公式内 OCR 碎片 + 公式识别合成 box）不是图片
            # artifact：进 artifact 流只会被栅格判真丢弃，白付 crop 成本。
            if box.page in kept_pages
            and not (box.layoutno or "").lower().startswith("equation")
            and (box.text.strip() or (box.layout_type or "").lower() in {"table", "figure", "figure caption", "table caption"})
        ]
