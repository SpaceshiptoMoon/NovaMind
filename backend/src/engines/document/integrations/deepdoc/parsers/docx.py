"""DeepDoc DOCX 解析器。"""
from __future__ import annotations

# Adapted from RAGFlow deepdoc/parser/docx_parser.py
import logging
import re
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from typing import Any

from docx import Document
from docx.image.exceptions import (
    InvalidImageStreamError,
    UnexpectedEndOfFileError,
    UnrecognizedImageError,
)
from docx.oxml.ns import nsmap as _DOCX_NSMAP
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph
from novamind.engines.document.exceptions import (
    EncryptedDocumentError,
    MismatchedPayloadError,
)
from novamind.engines.document.integrations.deepdoc.compat import (
    MAXIMUM_PAGE_NUMBER,
    LazyImage,
    guard_office_zip,
    rag_tokenizer,
    safe_fromstring,
)
from novamind.engines.document.integrations.deepdoc.core.document_model import (
    document_salt,
    figure_placeholder,
)

# OLE 复合文档魔数（旧版 .doc/.xls/.ppt 与 OOXML 加密容器共用此头）
_OLE_HEADER_MAGIC = b"\xd0\xcf\x11\xe0"

# python-docx 全局 nsmap 无 VML 前缀，而 w:pict/v:imagedata 旧式图在 Word 2003
# 工具链与公式对象 fallback 中仍常见；注册类元素的 .xpath 只认这张表，缺前缀
# 直接查不到元素，模块加载期注入一次
_DOCX_NSMAP.setdefault("v", "urn:schemas-microsoft-com:vml")
# OMML 公式（m:oMath/m:t）同款：注册类元素 .xpath 只认这张表
_DOCX_NSMAP.setdefault("m", "http://schemas.openxmlformats.org/officeDocument/2006/math")
# OLE 嵌入对象（o:OLEObject，word/embeddings/ 载荷）同款注入
_DOCX_NSMAP.setdefault("o", "urn:schemas-microsoft-com:office:office")

# OMML 命名空间（Clark 形态用于 iter/tag 比对；前缀形态用于 xpath）
_OMML_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"

# OLE ProgID 前缀 → 友好名（占位留痕用；未命中回退原始 ProgID）
_OLE_PROGID_NAMES = (
    ("Excel.Sheet", "Excel 工作表"),
    ("Excel.Chart", "Excel 图表"),
    ("Word.Document", "Word 文档"),
    ("Visio.Drawing", "Visio 图"),
    ("PowerPoint.Show", "PPT 演示"),
    ("PowerPoint.Slide", "PPT 幻灯片"),
    ("Acrobat", "PDF 文档"),
    ("Package", "嵌入文件包"),
)


def _ole_label(prog_id: str) -> str:
    """OLE ProgID → 友好占位名（最长前缀命中；无命中回退原始 ProgID）。"""
    for prefix, name in _OLE_PROGID_NAMES:
        if prog_id.startswith(prefix):
            return f"{name}（{prog_id}）"
    return prog_id


class RAGFlowDocxParser:
    """RAGFlow DOCX 文档解析器（段落/图片/表格三路抽取）。"""
    def get_picture(self, document: Any, paragraph: Any) -> LazyImage | None:
        """抽取段落内嵌图片的二进制数据。

        覆盖 DrawingML（wp:inline/wp:anchor 内的 pic:pic）与 VML 旧式图
        （w:pict/v:imagedata）两代表示；mc:AlternateContent 中同一图片以两种
        表示并存时按关系 ID 去重。

        Args:
            document: python-docx Document 对象，用于解析图片关系 ID。
            paragraph: 待抽取的段落对象。

        Returns:
            懒加载图片对象（惰性读取 blob，避免解析期占内存）；段落无图或图片损坏时返回 None。
        """
        rel_ids: list[str] = []
        for img in paragraph._element.xpath(".//pic:pic"):
            rel_ids.extend(img.xpath(".//a:blip/@r:embed"))
        if not rel_ids:
            # DrawingML 未命中的旧式位图：Word 2003 工具链产物、公式对象的
            # 位图 fallback 等
            rel_ids = paragraph._element.xpath(".//v:imagedata/@r:id")

        image_blobs: list[bytes] = []
        seen_rel_ids: set[str] = set()
        for rel_id in rel_ids:
            if rel_id in seen_rel_ids:
                continue
            seen_rel_ids.add(rel_id)
            image_blob = None
            try:
                related_part = document.part.related_parts[rel_id]
            except Exception as exc:
                logging.warning("Skipping image due to unexpected related part error: %s", exc)
                continue

            try:
                image = related_part.image
                if image is not None:
                    image_blob = image.blob
            except (
                UnrecognizedImageError,
                UnexpectedEndOfFileError,
                InvalidImageStreamError,
                UnicodeDecodeError,
            ) as exc:
                logging.info("Damaged image encountered, attempting blob fallback: %s", exc)
            except Exception as exc:
                logging.warning("Unexpected error getting image, attempting blob fallback: %s", exc)

            if image_blob is None:
                image_blob = getattr(related_part, "blob", None)
            if image_blob:
                image_blobs.append(image_blob)

        if not image_blobs:
            return None
        return LazyImage(image_blobs)

    def _extract_table_content(self, table: Any) -> list[str]:
        """把表格对象转为二维文本行，交由 _compose_table_content 拼装。

        单元格按网格位保留（python-docx 对 gridSpan/vMerge 返回原格对象重复
        占位）：组头/类别必须按列位对齐，按行去重会把合并列整体左移一位
        （实测「华东区,成本: 1200」错位）。合并重复在拼装层语义化处理：组头
        按列去重拼复合表头，数据行连续同值并一格。
        """
        rows = [
            [self._cell_text_with_annotations(cell) for cell in row.cells]
            for row in table.rows
        ]
        # 行式拼装以 \n 分行，单元格内换行（vMerge 合并段落的必然产物）
        # 必须归一为空格，否则一个格的换行会把一行撕成两行
        rows = [[" ".join(text.split()) for text in row] for row in rows]
        lines = self._compose_table_content(rows)
        # 表格单元格内嵌的原生图表/SmartArt：cell.text 不含（走独立 part），
        # 追加在表格文本尾部避免整块丢失
        lines.extend(self._chart_texts(table._tbl))
        lines.extend(self._smartart_texts(table._tbl))
        # 嵌套表格：cell.text 不含 cell.tables，递归提取（内容保全优先于
        # 精确锚位，追加在表尾）
        lines.extend(self._nested_table_rows(table))
        return lines

    def _cell_text_with_annotations(self, cell: Any) -> str:
        """单元格文本 + 其内锚定的批注/脚注/尾注（表格内锚定不随 body 遍历丢失）。

        body 遍历只走 w:p 顶层段落，表格单元格内的引用锚（批注/脚注/尾注）
        不经过 _emit_paragraph——在此处统一内联（pandoc #5367 同类坑：表内
        引用被静默丢弃）。

        Args:
            cell: python-docx _Cell 对象。

        Returns:
            单元格文本；锚有批注/脚注时以「 [批注(作者): 文本]」等形态追加。
        """
        text = " ".join(cell.text.split())
        try:
            comment_ids = cell._tc.xpath(
                ".//w:commentRangeStart/@w:id | .//w:commentReference/@w:id"
            )
        except Exception:
            return text
        seen: set[str] = set()
        for cid in comment_ids:
            if cid in seen:
                continue
            seen.add(cid)
            author, note = self._comments.get(str(cid), ("", ""))
            if note:
                label = f"批注({author})" if author else "批注"
                text = f"{text} [{label}: {note}]" if text else f"[{label}: {note}]"
        for fid in cell._tc.xpath(".//w:footnoteReference/@w:id"):
            note = self._footnotes.get(str(fid))
            if note:
                text = f"{text} [脚注{fid}: {note}]"
        for eid in cell._tc.xpath(".//w:endnoteReference/@w:id"):
            note = self._endnotes.get(str(eid))
            if note:
                text = f"{text} [尾注{eid}: {note}]"
        # OMML 公式内联（学报排版常把公式框进表格单元格；m:t 线性化）
        try:
            math_texts = [
                seg
                for om in cell._tc.xpath(".//m:oMath")
                for seg in [self._omath_to_latex(om, _DOCX_NSMAP)]
                if seg
            ]
        except Exception:
            math_texts = []
        if math_texts:
            formula = "[公式: " + "；".join(math_texts) + "]"
            text = f"{text} {formula}" if text else formula
        return text

    def _nested_table_rows(self, table: Any, _depth: int = 0) -> list[str]:
        """递归提取嵌套表格（cell.tables）的文本行（拍平的行串列表）。

        深度防护 3 层（真实文档嵌套极少超过 2 层）；tc 去重防止合并格重复
        展开同一张内嵌表。
        """
        if _depth >= 3:
            return []
        out: list[str] = []
        # 持引用 + is 身份比较（同 _emit_table_cell_figures 的 id() 地址复用陷阱）
        seen_tc_elements: list = []
        for row in table.rows:
            for cell in row.cells:
                if any(cell._tc is el for el in seen_tc_elements):
                    continue
                seen_tc_elements.append(cell._tc)
                for inner in cell.tables:
                    inner_rows = [
                        [self._cell_text_with_annotations(inner_cell) for inner_cell in inner_row.cells]
                        for inner_row in inner.rows
                    ]
                    inner_rows = [
                        [" ".join(text.split()) for text in inner_row] for inner_row in inner_rows
                    ]
                    out.extend(self._compose_table_content(inner_rows))
                    out.extend(self._nested_table_rows(inner, _depth + 1))
        return out

    def _compose_table_content(self, rows: Sequence[Sequence[str]]) -> list[str]:
        """按表头-数据行关系把表格行拼装为「表头: 值」文本。
        
        先按单元格内容类型（日期/数值/文本等）投票定主类型，主类型为数值的表格
        把类型不一致的行识别为多级表头；每行数据与对应表头拼接，再按列数决定
        逐行输出（宽表）或合并为单块文本（窄表）。
        """
        def block_type(block: str) -> str:
            """单元格文本类型判定：Dt 日期 / Nu 数值 / Tx·Lx 文本 / Nr 人名等（表头识别用）。"""
            patterns = [
                (r"^(20|19)[0-9]{2}[年/-][0-9]{1,2}[月/-][0-9]{1,2}日*$", "Dt"),
                (r"^(20|19)[0-9]{2}年$", "Dt"),
                (r"^(20|19)[0-9]{2}[年/-][0-9]{1,2}月*$", "Dt"),
                (r"^[0-9]{1,2}[月/-][0-9]{1,2}日*$", "Dt"),
                (r"^第?[一二三四1-4]季度$", "Dt"),
                (r"^(20|19)[0-9]{2}年?[一二三四1-4]季度$", "Dt"),
                (r"^(20|19)[0-9]{2}[ABCDE]$", "DT"),
                (r"^[0-9.,+%/ -]+$", "Nu"),
                (r"^[0-9A-Z/\._~-]+$", "Ca"),
                (r"^[A-Z]*[a-z' -]+$", "En"),
                (r"^[0-9.,+-]+[0-9A-Za-z/$￥%<>（）()' -]+$", "NE"),
                (r"^.{1}$", "Sg"),
            ]
            for pattern, name in patterns:
                if re.search(pattern, block):
                    return name

            tokens = [t for t in rag_tokenizer.tokenize(block).split() if len(t) > 1]
            if len(tokens) > 3:
                return "Tx" if len(tokens) < 12 else "Lx"
            if len(tokens) == 1 and rag_tokenizer.tag(tokens[0]) == "nr":
                return "Nr"
            return "Ot"

        if not rows:
            return []
        if len(rows) == 1:
            # 单行表（签署栏/键值条/嵌套测试链）：无表头-数据关系可建，
            # 整格内容保序输出——此前 len<2 直接返回空导致单行表整表丢失
            cells = [str(c).strip() for c in rows[0] if str(c).strip()]
            return [";".join(cells)] if cells else []

        column_count = max(len(row) for row in rows)
        normalized_rows = [list(row) + [""] * (column_count - len(row)) for row in rows]
        data_rows = normalized_rows[1:]

        dominant_counts = {}
        for row in data_rows:
            for cell in row:
                name = block_type(str(cell))
                dominant_counts[name] = dominant_counts.get(name, 0) + 1
        dominant_type = max(dominant_counts.items(), key=lambda item: item[1])[0]

        header_rows = [0]
        if dominant_type == "Nu":
            for row_index in range(1, len(normalized_rows)):
                row_types = {}
                for cell in normalized_rows[row_index]:
                    name = block_type(str(cell))
                    row_types[name] = row_types.get(name, 0) + 1
                row_type = max(row_types.items(), key=lambda item: item[1])[0]
                if row_type != dominant_type:
                    header_rows.append(row_index)

        lines: list[str] = []
        for row_index in range(1, len(normalized_rows)):
            if row_index in header_rows:
                continue

            related_headers = [idx for idx in header_rows if idx < row_index]
            if len(related_headers) > 1:
                trimmed = [related_headers[-1]]
                for i in range(len(related_headers) - 2, -1, -1):
                    if trimmed[0] - related_headers[i] <= 1:
                        trimmed.insert(0, related_headers[i])
                    else:
                        break
                related_headers = trimmed

            headers: list[str] = []
            for column_index in range(column_count):
                pieces: list[str] = []
                for header_index in related_headers:
                    value = str(normalized_rows[header_index][column_index]).strip()
                    if value and value not in pieces:
                        pieces.append(value)
                header = ",".join(pieces)
                headers.append(f"{header}: " if header else "")

            cells: list[str] = []
            for column_index in range(column_count):
                value = str(normalized_rows[row_index][column_index]).strip()
                if value:
                    # cell 内分号转义（\;）：消费端 _table_lines_to_html 以
                    # ; 分列——不转义会把一格撕成多列（列错位实测 D2）
                    entry = (headers[column_index] + value).replace(";", "\\;")
                    if cells and entry == cells[-1]:
                        continue  # gridSpan 数据格重复占位：连续同值并一格
                    cells.append(entry)
            if cells:
                lines.append(";".join(cells))

        if column_count > 3:
            return lines
        return ["\n".join(lines)] if lines else []

    def __call__(self, file_name_or_binary: str | bytes, from_page: int = 0, to_page: int = MAXIMUM_PAGE_NUMBER):
        """解析 DOCX 为段落 section 列表与表格文本列表（保持文档物理顺序）。

        按 body 元素序交错遍历段落与表格：表格位置在 sections 中以
        ``table_index`` 占位（消费方据此把表格文本插回原位），不再出现
        「表格内容全部堆到文档尾」的顺序错乱。列表段（numPr）带「• 」前缀，
        文本框内容以 TextBox 样式追加在文档尾（python-docx 无法锚定其
        渲染位置，尾部保留优于丢失）。

        Args:
            file_name_or_binary: 文件路径或 DOCX 字节流。
            from_page: 起始页码（按 lastRenderedPageBreak 计数）。
            to_page: 结束页码（不含），超出范围的段落文本留空。

        Returns:
            (sections, tables) 二元组；section 为含 text/style/image 的字典
            列表（表格位置项额外带 table_index），tables 为表格文本行列表的
            列表，顺序与 doc.tables 一致。
        """
        payload = (
            Path(file_name_or_binary).read_bytes()
            if isinstance(file_name_or_binary, str)
            else file_name_or_binary
        )
        # 载荷守卫：OOXML 是 zip 包。OLE 复合文档头对 docx 入口只有两种来源
        # ——加密容器（打开密码/IRM 敏感度标签）或被误改扩展名的旧版 .doc；
        # 非两者即伪格式/损坏包。后续 python-docx 对这些会抛误导性的
        # PackageNotFoundError/BadZipFile 裸栈。
        if not payload.startswith(b"PK\x03\x04"):
            if payload.startswith(_OLE_HEADER_MAGIC):
                raise EncryptedDocumentError(
                    "docx 文档已加密（打开密码或敏感度标签），请解密后上传",
                    format_name="docx",
                )
            raise MismatchedPayloadError(
                "docx 内容不是 OOXML 包（可能是旧版 .doc 改名或文件损坏）",
                format_name="docx",
            )
        guard_office_zip(payload, "docx")
        self.doc = Document(BytesIO(payload))
        self._footnotes = self._load_footnotes()
        self._endnotes = self._load_endnotes()
        self._comments = self._load_comments()
        self._numbering = self._load_numbering()
        self._number_counters: dict[tuple[str, int], int] = {}
        # 图片 artifact_id 计数器（每文档重置；闭包内自增）
        self._figure_counter = 0
        # 内容绑定盐：占位符防正文同形伪造（见 document_model 协议注释）
        self._figure_salt = document_salt(payload)
        header_footer_sections = self._load_header_footer_sections()
        parsed_page = 0
        sections: list[dict[str, Any]] = []
        table_index = 0
        sdt_tables: list[Any] = []

        def _emit_paragraph(paragraph: Paragraph) -> None:
            """按分页窗口产出单个段落的 section（含脚注/文本框原位锚定）。"""
            nonlocal parsed_page
            if parsed_page > to_page:
                return
            # 统一原位线性化：正文 w:t 与 OMML 公式（LaTeX）按文档序交错。
            # 天然覆盖：修订删除文本（w:delText 非 w:t，接受终稿语义）、域
            # 缓存剥除（fldChar/fldSimple，与页眉策略一致）、超链接显示文本
            # （w:t 原样收集）、公式原位（此前堆积段尾留 98 处空缺）
            text = self._paragraph_text_with_math(paragraph._element).strip()
            breaks = paragraph._element.xpath(".//w:lastRenderedPageBreak")
            parsed_page += len(breaks)
            # 图片先于 text 判定提取：纯图片段（图片独占一段，Word 常见形态）
            # text 为空，占位符会兜底非空——放在 text 判定之后整段就消失了
            image = self.get_picture(self.doc, paragraph)
            figure_id = ""
            image_caption = ""
            if image:
                # 图片进 figure 契约：artifact_id 定版于此（与 pdf/xlsx 同
                # 协议），markdown 图片链接占位符随段落文本入正文流——业务
                # 层替换后恰为 ](figure_xxx.png)，读取端点 presign 正则按此
                # 识别换签名。纯图片段也产出占位符（text 保证非空入 section）
                figure_id = f"docx_fig_{self._figure_counter}"
                self._figure_counter += 1
                # 替代文字（pic:cNvPr/wp:docPr 的 descr）是图片内容的唯一
                # 文字线索——进占位符 alt 与 figure caption（社区高频丢失点）
                try:
                    # CT_P 是注册类，xpath 自带 nsmap（显式传 namespaces 反而
                    # TypeError——与 OMML 原始元素需要显式 nsmap 方向相反）
                    descrs = paragraph._element.xpath(
                        ".//wp:docPr/@descr | .//pic:cNvPr/@descr"
                    )
                except Exception:
                    descrs = []
                image_caption = next((d.strip() for d in descrs if d and d.strip()), "")
                alt = image_caption or "图片"
                link = f"![{alt}]({figure_placeholder(self._figure_salt, figure_id)})"
                text = f"{text}\n{link}" if text else link
            # OLE 嵌入对象：留痕占位（对象载荷在 embeddings part，属独立
            # 文档不展开；ProgID 映射友好名便于检索理解）
            ole_labels = []
            try:
                for obj in paragraph._element.xpath(".//w:object"):
                    prog_ids = obj.xpath(
                        ".//o:OLEObject/@ProgID", namespaces=_DOCX_NSMAP
                    )
                    ole_labels.extend(p for p in prog_ids if p)
            except Exception:
                ole_labels = []
            if ole_labels:
                ole_note = "；".join(_ole_label(p) for p in ole_labels)
                ole_block = f"[嵌入对象: {ole_note}]"
                text = f"{text}\n{ole_block}" if text else ole_block
            if from_page <= parsed_page < to_page and text:
                # 脚注引用内联：正文词句与注释同 context 进 chunk
                ref_ids = paragraph._element.xpath(".//w:footnoteReference/@w:id")
                for fid in ref_ids:
                    note = self._footnotes.get(str(fid))
                    if note:
                        text = f"{text} [脚注{fid}: {note}]"
                # 尾注引用内联（同脚注形态，独立 endnotes part）
                endref_ids = paragraph._element.xpath(".//w:endnoteReference/@w:id")
                for eid in endref_ids:
                    note = self._endnotes.get(str(eid))
                    if note:
                        text = f"{text} [尾注{eid}: {note}]"
                # 批注内联（[批注(作者): 文本]，与 Excel 新式批注同形态）：
                # commentRangeStart 锚在所标注 runs 所在段落，同段可见
                comment_ids = paragraph._element.xpath(
                    ".//w:commentRangeStart/@w:id | .//w:commentReference/@w:id"
                )
                seen_comment_ids: set[str] = set()
                for cid in comment_ids:
                    if cid in seen_comment_ids:
                        continue
                    seen_comment_ids.add(cid)
                    author, note = self._comments.get(str(cid), ("", ""))
                    if note:
                        label = f"批注({author})" if author else "批注"
                        text = f"{text} [{label}: {note}]"
                style_name = (
                    paragraph.style.name if hasattr(paragraph.style, "name") else ""
                )
                if not style_name.startswith("Heading"):
                    # 伪标题升格：无 Heading 样式的模板（学报/公文）编号标题进
                    # heading_stack，标题路径与表格 caption 才有章节语境
                    pseudo_level = self._pseudo_heading_level(paragraph, text)
                    if pseudo_level:
                        style_name = f"Heading {pseudo_level}"
                # 列表段：numbering.xml 可解析时渲染真实序号（1./2./2.1./a.），
                # bullet 或无法解析回退「• 」保"列表成员"语义；样式级 numPr
                # （List Number 等样式链编号）同样生效
                number_prefix = self._numbering_prefix(paragraph)
                if number_prefix:
                    text = f"{number_prefix} {text}"
                elif not text.startswith("•"):
                    p_pr = paragraph._p.pPr
                    if p_pr is not None and p_pr.numPr is not None:
                        text = f"• {text}"
                sections.append(
                    {"text": text, "style": style_name, "image": image,
                     "figure_id": figure_id, "image_caption": image_caption}
                )
            # 段内文本框（流程图/标注框）原位锚定：紧跟所属段落，不再堆文档尾
            for box_text in self._paragraph_textbox_texts(paragraph._element):
                sections.append({"text": box_text, "style": "TextBox", "image": None})
            # 段内原生图表/SmartArt：数据存于独立 part，python-docx 不暴露，
            # 默认整图丢失；此处重组为文本，与文本框同款原位锚定
            for chart_text in self._chart_texts(paragraph._element):
                sections.append({"text": chart_text, "style": "Chart", "image": None})
            for smartart_text in self._smartart_texts(paragraph._element):
                sections.append({"text": smartart_text, "style": "SmartArt", "image": None})

        for child in self.doc.element.body.iterchildren():
            if child.tag == qn("w:tbl"):
                sections.append(
                    {"text": "", "style": "", "image": None, "table_index": table_index}
                )
                # 表格内图片：学报排版常把图框进表格单元格（实测 ARCGM 论文
                # 5 图有 4 图在表内），body 段落遍历不含表格段落——按格提取
                # 为独立 figure 段（占位符附在表格文本之后，figure 契约同款）
                if table_index < len(self.doc.tables):
                    self._emit_table_cell_figures(
                        self.doc.tables[table_index], sections
                    )
                table_index += 1
                continue
            if child.tag == qn("w:sdt"):
                # 内容控件包裹的文档（模板生成的合同/表单）整块跳过=丢内容：
                # 穿透取其内段落（排除表格内段落，表格走占位协议）与表格。
                # iterchildren 返回裸 lxml 元素，xpath 必须显式 nsmap
                from docx.oxml.ns import nsmap

                for inner_p in child.xpath(
                    ".//w:p[not(ancestor::w:tbl)]", namespaces=nsmap
                ):
                    _emit_paragraph(Paragraph(inner_p, self.doc))
                for inner_tbl in child.xpath(".//w:tbl", namespaces=nsmap):
                    sections.append(
                        {"text": "", "style": "", "image": None,
                         "table_index": table_index}
                    )
                    table_index += 1
                    sdt_tables.append(Table(inner_tbl, self.doc))
                continue
            if child.tag != qn("w:p"):
                continue
            _emit_paragraph(Paragraph(child, self.doc))

        tables = [
            self._extract_table_content(table)
            for table in list(self.doc.tables) + sdt_tables
        ]
        # 页眉页脚是文档级元信息（密级/公司/版本），逐页重复只取一次，置于
        # 文档最前；纯页码段已被域判据剔除
        for offset, (style, text) in enumerate(header_footer_sections):
            sections.insert(offset, {"text": text, "style": style, "image": None})
        return sections, tables

    def _emit_table_cell_figures(self, table: Any, sections: list[dict[str, Any]]) -> None:
        """提取表格单元格内段落锚定的图片为独立 figure 段。

        body 段落遍历不含表格段落，表格内图片（学报排版常见）会随整表提取
        丢失——此处按格（tc 去重防合并格重复）提取图片并原位追加 figure 段；
        单元格内的 OMML 公式已随 _cell_text_with_annotations 进格文本。

        Args:
            table: python-docx Table 对象。
            sections: 文档 section 列表（figure 段原位追加在表格占位之后）。
        """
        # 持引用 + is 身份比较（勿用 id(cell._tc)：lxml 代理对象随 GC 释放后
        # 地址会被新代理复用，跨行去重会误判「已见过」整格跳过——实测 2×2
        # 图表格第 4 张图整格丢失）
        seen_tc_elements: list = []
        for row in table.rows:
            for cell in row.cells:
                if any(cell._tc is el for el in seen_tc_elements):
                    continue
                seen_tc_elements.append(cell._tc)
                for para in cell.paragraphs:
                    image = self.get_picture(self.doc, para)
                    if not image:
                        continue
                    figure_id = f"docx_fig_{self._figure_counter}"
                    self._figure_counter += 1
                    try:
                        descrs = para._element.xpath(
                            ".//wp:docPr/@descr | .//pic:cNvPr/@descr"
                        )
                    except Exception:
                        descrs = []
                    image_caption = next(
                        (d.strip() for d in descrs if d and d.strip()), ""
                    )
                    alt = image_caption or "图片"
                    placeholder = (
                        f"![{alt}]({figure_placeholder(self._figure_salt, figure_id)})"
                    )
                    sections.append(
                        {"text": placeholder, "style": "", "image": image,
                         "figure_id": figure_id, "image_caption": image_caption}
                    )

    # 伪标题判据的编号模式：阿拉伯多级编号（1 / 1.1 / 1.1.1，层级=组件数）
    _PSEUDO_HEADING_AR = re.compile(r"^(\d+(?:\.\d+){0,3})(?:[\s\u3000]|、)")
    # 中文数字编号（一、二、）
    _PSEUDO_HEADING_CN = re.compile(r"^[一二三四五六七八九十]+、\s*\S")
    # 句末标点（标题不带句末标点是排版常识；带则视为正文句子）
    _SENTENCE_ENDING = "。！？：；"

    def _pseudo_heading_level(self, paragraph: Any, text: str) -> int | None:
        """无 Heading 样式文档的伪标题识别（学报/公文模板用直接格式排标题）。

        判据（第一性：编号层级 + 标题形态常识，非样例特判）：
        - 文本以阿拉伯多级编号或中文数字编号起始（组件数即标题层级）
        - 无句末标点、长度 ≤ 50 字符、编号后有实际内容
        - 非 numPr 列表段（列表项由 numbering 渲染序号，不进标题层级）

        局限（记录）：以数字开头的短正文段（如「2024 年度总结」独立成段）
        可能误判为标题；中文数字超过「十」的编号按起始字符匹配。

        Returns:
            标题层级（编号组件数 1-4）；非标题返回 None。
        """
        if not text or len(text) > 50 or text[-1] in self._SENTENCE_ENDING:
            return None
        p_pr = paragraph._p.pPr
        if p_pr is not None and p_pr.numPr is not None:
            return None  # 列表项：编号语义归 numbering 渲染
        m_ar = self._PSEUDO_HEADING_AR.match(text)
        if m_ar:
            components = m_ar.group(1).count(".") + 1
            if re.search(r"\S", text[m_ar.end():]):
                return min(components, 4)
            return None
        if self._PSEUDO_HEADING_CN.match(text):
            return 1
        return None

    def _omath_to_latex(self, om_element, nsmap: dict) -> str:
        """OMML → LaTeX 线性转换（高频结构映射；未知元素回退 m:t 拼接）。

        覆盖：分式（m:f→\\frac）、上下标（m:sSup/sSub/sSubSup）、定界符
        （m:d→begChr..endChr）、根号（m:rad）、函数（m:func）、矩阵
        （m:m→matrix 环境）。无法映射的元素递归子元素拼接；转换异常/为空
        回退 m:t 拼接（失败方向安全：内容保底优于报错）。
        """
        def conv(el) -> str:
            if el is None:
                return ""
            if not isinstance(el.tag, str):
                return ""
            local = el.tag.rsplit("}", 1)[-1]
            if local == "t":
                return el.text or ""
            if local == "f":
                return "\\frac{" + conv(el.find("m:num", namespaces=nsmap)) + "}{" + conv(el.find("m:den", namespaces=nsmap)) + "}"
            if local == "sSup":
                return conv(el.find("m:e", namespaces=nsmap)) + "^{" + conv(el.find("m:sup", namespaces=nsmap)) + "}"
            if local == "sSub":
                return conv(el.find("m:e", namespaces=nsmap)) + "_{" + conv(el.find("m:sub", namespaces=nsmap)) + "}"
            if local == "sSubSup":
                return (conv(el.find("m:e", namespaces=nsmap)) + "_{"
                        + conv(el.find("m:sub", namespaces=nsmap)) + "}^{"
                        + conv(el.find("m:sup", namespaces=nsmap)) + "}")
            if local == "d":
                beg = el.xpath("./m:dPr/m:begChr/@m:val", namespaces=nsmap)
                end = el.xpath("./m:dPr/m:endChr/@m:val", namespaces=nsmap)
                inner = "".join(conv(e) for e in el.findall("m:e", namespaces=nsmap))
                return (beg[0] if beg else "(") + inner + (end[0] if end else ")")
            if local == "rad":
                e = el.find("m:e", namespaces=nsmap)
                inner = conv(e) if e is not None else ""
                deg_hidden = el.xpath("./m:radPr/m:degHide/@m:val", namespaces=nsmap)
                deg = el.find("m:deg", namespaces=nsmap)
                deg_text = conv(deg) if deg is not None else ""
                if deg_hidden or not deg_text:
                    return "\\sqrt{" + inner + "}"
                return "\\sqrt[" + deg_text + "]{" + inner + "}"
            if local == "func":
                fname = el.find("m:fName", namespaces=nsmap)
                e = el.find("m:e", namespaces=nsmap)
                return (conv(fname) if fname is not None else "") + "(" + (conv(e) if e is not None else "") + ")"
            if local == "m":
                rows = el.findall("m:mr", namespaces=nsmap)
                body = " \\\\ ".join(
                    " & ".join(conv(e) for e in mr.findall("m:e", namespaces=nsmap))
                    for mr in rows
                )
                return "\\begin{matrix}" + body + "\\end{matrix}"
            if local in ("e", "num", "den", "sup", "sub", "deg", "fName", "mr"):
                return "".join(conv(c) for c in el)
            kids = "".join(conv(c) for c in el)
            if kids:
                return kids
            return "".join(t.text or "" for t in el.xpath(".//m:t", namespaces=nsmap))

        try:
            result = conv(om_element)
            if result.strip():
                return result.strip()
        except Exception:
            pass
        return "".join(
            t.text or "" for t in om_element.xpath(".//m:t", namespaces=nsmap)
        ).strip()

    def _paragraph_text_with_math(self, p_element) -> str:
        """按文档序线性化段落：正文 w:t 与 OMML 公式原位交错。

        paragraph.text 只收 w:t——公式原位留空洞后堆积段尾（实测 98 处
        「矩阵␣␣及其」空缺）。遍历按子树文档序：w:t 原位、m:oMath 原位转
        LaTeX、域缓存（fldChar/fldSimple）剥除与页眉同策略。m:t 非 w:t
        不会重复计数；超链接显示文本（w:t）保留。

        Args:
            p_element: 段落 CT_P 元素（注册类）。

        Returns:
            交错线性化后的段落文本。
        """
        parts: list[str] = []
        field_depth = 0

        def walk(el) -> None:
            """手动递归（勿用 iter()+id 跳集：lxml 代理 GC 后地址复用会误吞元素）。"""
            nonlocal field_depth
            for child in el:
                if not isinstance(child.tag, str):
                    continue
                if child.tag == qn("w:fldSimple"):
                    continue  # 简单域：缓存渲染值整体剥除
                if child.tag == qn("w:fldChar"):
                    kind = child.get(qn("w:fldCharType"))
                    if kind == "begin":
                        field_depth += 1
                    elif kind == "end":
                        field_depth = max(0, field_depth - 1)
                    continue
                if child.tag == qn("w:ins"):
                    walk(child)  # 插入修订：按终稿语义保留（含其内公式）
                    continue
                if child.tag == qn("w:del"):
                    continue  # 删除修订：delText 非 w:t 天然排除，子树跳过
                if child.tag == "{" + _OMML_NS + "}oMath":
                    latex = self._omath_to_latex(child, nsmap=_DOCX_NSMAP)
                    if latex:
                        parts.append("[公式: " + latex + "]")
                    continue  # 不下钻：内部 m:t 已在 latex 中
                if child.tag == qn("w:t"):
                    if field_depth == 0:
                        parts.append(child.text or "")
                    continue
                walk(child)

        walk(p_element)
        return "".join(parts)

    def _load_footnotes(self) -> dict[str, str]:
        """读取脚注 part（python-docx 无公开 API，经关系直取 footnotes part）。

        Returns:
            {脚注 id: 注释文本}；无脚注 part 或解析失败返回空 dict。
        """
        return self._load_notes("/footnotes", "footnote")

    def _load_endnotes(self) -> dict[str, str]:
        """读取尾注 part（结构同脚注，独立 endnotes part）。

        Returns:
            {尾注 id: 注释文本}；无尾注 part 或解析失败返回空 dict。
        """
        return self._load_notes("/endnotes", "endnote")

    def _load_numbering(self) -> dict[str, dict[int, tuple[str, str, int]]]:
        """解析 numbering part：{numId: {ilvl: (numFmt, lvlText, start)}}。

        多跳解析 num→abstractNumId→abstractNum/lvl；num 级 lvlOverride/
        startOverride（复制粘贴文档常见）覆盖 start。numbering part 缺失
        （python-docx #1541 场景）或解析失败返回空 dict（能力缺失回退 • ）。
        """
        from docx.oxml.ns import nsmap

        try:
            for rel in self.doc.part.rels.values():
                if rel.reltype.endswith("/numbering"):
                    blob = rel.target_part.blob
                    break
            else:
                return {}
            root = safe_fromstring(blob)
            abstract: dict[str, dict[int, tuple[str, str, int]]] = {}
            for an in root.xpath(".//w:abstractNum", namespaces=nsmap):
                aid = an.get(qn("w:abstractNumId"))
                levels: dict[int, tuple[str, str, int]] = {}
                for lvl in an.xpath("./w:lvl", namespaces=nsmap):
                    try:
                        ilvl = int(lvl.get(qn("w:ilvl")))
                    except (TypeError, ValueError):
                        continue
                    fmt = lvl.xpath("./w:numFmt/@w:val", namespaces=nsmap)
                    text = lvl.xpath("./w:lvlText/@w:val", namespaces=nsmap)
                    start = lvl.xpath("./w:start/@w:val", namespaces=nsmap)
                    levels[ilvl] = (
                        fmt[0] if fmt else "decimal",
                        text[0] if text else f"%{ilvl + 1}.",
                        int(start[0]) if start else 1,
                    )
                if aid is not None and levels:
                    abstract[aid] = levels
            out: dict[str, dict[int, tuple[str, str, int]]] = {}
            for num in root.xpath(".//w:num", namespaces=nsmap):
                nid = num.get(qn("w:numId"))
                ref = num.xpath("./w:abstractNumId/@w:val", namespaces=nsmap)
                if nid is None or not ref or ref[0] not in abstract:
                    continue
                levels = dict(abstract[ref[0]])
                for ov in num.xpath("./w:lvlOverride", namespaces=nsmap):
                    try:
                        ilvl = int(ov.get(qn("w:ilvl")))
                    except (TypeError, ValueError):
                        continue
                    override = ov.xpath("./w:startOverride/@w:val", namespaces=nsmap)
                    if ilvl in levels and override:
                        fmt, text, _start = levels[ilvl]
                        levels[ilvl] = (fmt, text, int(override[0]))
                out[nid] = levels
            return out
        except Exception:
            return {}

    _CN_DIGITS = "零一二三四五六七八九"
    _ROMAN_VALUES = ((10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))
    _ROMAN_LOWER_VALUES = ((10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"))

    @classmethod
    def _format_counter(cls, num_fmt: str, value: int) -> str:
        """按编号格式渲染计数值（Word numFmt 子集；未知格式回退十进制）。"""
        if value <= 0:
            return str(value)
        if num_fmt == "decimal":
            return str(value)
        if num_fmt == "lowerLetter":
            return chr(ord("a") + value - 1) if value <= 26 else str(value)
        if num_fmt == "upperLetter":
            return chr(ord("A") + value - 1) if value <= 26 else str(value)
        if num_fmt == "lowerRoman":
            out = ""
            remaining = value
            for val, sym in cls._ROMAN_LOWER_VALUES:
                while remaining >= val:
                    out += sym
                    remaining -= val
            return out
        if num_fmt == "upperRoman":
            out = ""
            remaining = value
            for val, sym in cls._ROMAN_VALUES:
                while remaining >= val:
                    out += sym
                    remaining -= val
            return out
        if num_fmt in ("chineseCounting", "chineseLegalSimplified", "ideographLegal"):
            if value <= 10:
                return cls._CN_DIGITS[value]
            if value < 20:
                return "十" + cls._CN_DIGITS[value % 10]
            if value < 100:
                tens, ones = divmod(value, 10)
                return cls._CN_DIGITS[tens] + "十" + (cls._CN_DIGITS[ones] if ones else "")
            return str(value)
        if num_fmt == "none":
            return ""
        return str(value)

    def _numbering_prefix(self, paragraph: Any) -> str | None:
        """列表段落渲染真实编号前缀（如 "1." / "2.1." / "a."）。

        numPr 取段落直接 pPr，缺省回退样式链（List Number 等样式编号）。
        计数按文档顺序推进；进入某层级时重置更深层计数（Word 语义）。
        bullet 类 numFmt 返回 None（调用方保持「• 」前缀）；编号 part 缺失
        或 numId 无法解析返回 None（能力缺失回退）。

        Returns:
            渲染后的编号前缀（不含尾随空格）；不可解析返回 None。
        """
        if not self._numbering:
            return None
        numpr = None
        p_pr = paragraph._p.pPr
        if p_pr is not None and p_pr.numPr is not None:
            numpr = p_pr.numPr
        else:
            style_el = getattr(paragraph.style, "element", None)
            if style_el is not None:
                found = style_el.xpath("./w:pPr/w:numPr")
                if found:
                    numpr = found[0]
        if numpr is None:
            return None
        num_id_el = numpr.numId
        ilvl_el = numpr.ilvl
        num_id = str(num_id_el.val) if num_id_el is not None and num_id_el.val is not None else None
        try:
            ilvl = int(ilvl_el.val) if ilvl_el is not None and ilvl_el.val is not None else 0
        except (TypeError, ValueError):
            ilvl = 0
        levels = self._numbering.get(num_id)
        if num_id is None or not levels:
            return None
        fmt, lvl_text, start = levels.get(ilvl, ("decimal", f"{ilvl + 1}.", 1))
        if fmt == "bullet":
            return None
        counters = self._number_counters
        key = (num_id, ilvl)
        counters[key] = start if key not in counters else counters[key] + 1
        # 深层计数重置回 start（Word 语义：进入低层级重置高层级）
        for (nid, lvl), _value in list(counters.items()):
            if nid == num_id and lvl > ilvl and lvl in levels:
                counters[(nid, lvl)] = levels[lvl][2]

        def _level_value(k: int) -> int:
            if (num_id, k) in counters:
                return counters[(num_id, k)]
            entry = levels.get(k)
            return entry[2] if entry else 1

        def _render(match: re.Match[str]) -> str:
            k = int(match.group(1)) - 1
            fmt_k = levels.get(k, ("decimal",))[0]
            return self._format_counter(fmt_k, _level_value(k))

        prefix = re.sub(r"%(\d)", _render, lvl_text).strip()
        return prefix or None

    def _load_comments(self) -> dict[str, tuple[str, str]]:
        """读取批注 part（comments.xml，python-docx 1.2 以下无 API、经关系直取）。

        Returns:
            {批注 id: (作者, 文本)}；无批注 part 或解析失败返回空 dict。
        """
        from docx.oxml.ns import nsmap

        try:
            for rel in self.doc.part.rels.values():
                if rel.reltype.endswith("/comments"):
                    blob = rel.target_part.blob
                    break
            else:
                return {}
            root = safe_fromstring(blob)
            out: dict[str, tuple[str, str]] = {}
            for comment in root.xpath(".//w:comment", namespaces=nsmap):
                cid = comment.get(qn("w:id"))
                author = comment.get(qn("w:author")) or ""
                text = " ".join(
                    "".join(
                        t.text or "" for t in p.xpath(".//w:t", namespaces=nsmap)
                    ).strip()
                    for p in comment.xpath(".//w:p", namespaces=nsmap)
                    if "".join(t.text or "" for t in p.xpath(".//w:t", namespaces=nsmap)).strip()
                )
                if cid is not None and text:
                    out[cid] = (author, text)
            return out
        except Exception:
            return {}

    def _load_notes(self, part_suffix: str, tag: str) -> dict[str, str]:
        """脚注/尾注 part 通用加载：{id: 注释文本}（separator 类跳过）。

        Args:
            part_suffix: 关系类型后缀（/footnotes、/endnotes）。
            tag: 注释元素名（footnote/endnote）。

        Returns:
            {id: 文本}；part 缺失或解析失败返回空 dict。
        """
        from docx.oxml.ns import nsmap

        try:
            for rel in self.doc.part.rels.values():
                if rel.reltype.endswith(part_suffix):
                    blob = rel.target_part.blob
                    break
            else:
                return {}
            root = safe_fromstring(blob)
            out: dict[str, str] = {}
            for fn in root.xpath(f".//w:{tag}", namespaces=nsmap):
                if fn.get(qn("w:type")):
                    continue  # separator/continuationSeparator 非真实注释
                fid = fn.get(qn("w:id"))
                # 按文档序收 w:t + m:t（脚注内 OMML 公式内容一并保留）
                text = "".join(
                    el.text or ""
                    for el in fn.iter()
                    if el.tag in (qn("w:t"), "{" + _OMML_NS + "}t")
                ).strip()
                if fid is not None and text:
                    out[fid] = " ".join(text.split())
            return out
        except Exception:
            return {}

    def _paragraph_textbox_texts(self, p_element) -> list[str]:
        """提取段落内文本框（w:txbxContent）的可见文本（原位锚定）。

        w:txbxContent 非 python-docx 注册类，其返回元素的 .xpath 无内置
        nsmap，必须显式传 namespaces。
        """
        from docx.oxml.ns import nsmap

        texts: list[str] = []
        try:
            boxes = p_element.xpath(".//w:txbxContent")
        except Exception:
            return texts
        for box in boxes:
            try:
                pieces = [
                    node.text for node in box.xpath(".//w:t", namespaces=nsmap)
                    if node.text
                ]
            except Exception:
                continue
            text = "".join(pieces).strip()
            if text:
                texts.append(text)
        return texts

    # 页码/日期时间类 Word 域：值由渲染期确定且逐页变化，对检索是噪音。
    # FILENAME/TOC/REF 等承载语义的域不在列，其缓存文本保留
    _AUTO_FIELD_TOKENS = (
        "PAGE",
        "NUMPAGES",
        "SECTIONPAGES",
        "DATE",
        "TIME",
        "PRINTDATE",
        "SAVEDATE",
        "CREATEDATE",
    )

    def _visible_text_without_fields(self, p_element) -> str:
        """段落可见文本：剔除域的缓存渲染值。

        复杂域（fldChar begin..separate..end）区间内与简单域（fldSimple
        子树）内的 w:t 都是上次渲染缓存（如页码 "7"），对 RAG 无意义。
        """

        parts: list[str] = []
        field_depth = 0
        skip_ids: set[int] = set()
        for node in p_element.iter():
            if id(node) in skip_ids:
                continue
            if node.tag == qn("w:fldSimple"):
                skip_ids.update(id(descendant) for descendant in node.iter())
                continue
            if node.tag == qn("w:fldChar"):
                kind = node.get(qn("w:fldCharType"))
                if kind == "begin":
                    field_depth += 1
                elif kind == "end":
                    field_depth = max(0, field_depth - 1)
            elif node.tag in (qn("w:t"), "{" + _OMML_NS + "}t") and field_depth == 0:
                parts.append(node.text or "")
        return "".join(parts)

    def _load_header_footer_sections(self) -> list[tuple[str, str]]:
        """提取页眉页脚常量文本为 (样式名, 文本) 列表（Header 在前）。

        页眉页脚逐页重复，作为文档级元信息（密级/公司/版本号）只取一次；
        含页码/日期类自动域的段落整段视为页码噪音跳过。多 part（default/
        even/first）文本去重后按段落合并。解析异常时静默跳过该 part，不影响
        正文提取。
        """
        from docx.oxml.ns import nsmap

        out: list[tuple[str, str]] = []
        for style, suffix in (("Header", "/header"), ("Footer", "/footer")):
            lines: list[str] = []
            seen: set[str] = set()
            for rel in self.doc.part.rels.values():
                if not rel.reltype.endswith(suffix):
                    continue
                try:
                    root = safe_fromstring(rel.target_part.blob)
                except Exception:
                    continue
                for p in root.xpath(".//w:p", namespaces=nsmap):
                    instr = " ".join(
                        node.text or ""
                        for node in p.xpath(".//w:instrText", namespaces=nsmap)
                    ).upper()
                    if any(token in instr for token in self._AUTO_FIELD_TOKENS):
                        continue
                    text = self._visible_text_without_fields(p).strip()
                    if text and text not in seen:
                        seen.add(text)
                        lines.append(text)
            if lines:
                out.append((style, "\n".join(lines)))
        return out

    def _chart_texts(self, p_element) -> list[str]:
        """提取段落内原生图表（c:chart）的缓存系列数据为文本。

        Word 图表不是图片：数值存于独立 chart part 的 strCache/numCache，
        python-docx 不暴露该 part，默认整图丢失。按「系列名: 类别=值; ...」
        重组，图表标题并入前缀。
        """
        out: list[str] = []
        try:
            rel_ids = p_element.xpath(".//c:chart/@r:id")
        except Exception:
            return out
        for rel_id in rel_ids:
            try:
                blob = self.doc.part.related_parts[rel_id].blob
            except Exception:
                continue
            text = self._chart_blob_to_text(blob)
            if text:
                out.append(text)
        return out

    @staticmethod
    def _chart_blob_to_text(blob: bytes) -> str:
        """chart part 字节流重组为文本（标题 + 各系列数据点）。

        类别与值按缓存点序号 zip 对齐；无类别的系列只输出值。
        """
        chart_ns = {
            "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
            "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
        }
        try:
            root = safe_fromstring(blob)
        except Exception:
            return ""
        title = "".join(root.xpath(".//c:title//a:t/text()", namespaces=chart_ns)).strip()
        series_lines: list[str] = []
        for ser in root.xpath(".//c:ser", namespaces=chart_ns):
            name = "".join(ser.xpath("./c:tx//c:v/text()", namespaces=chart_ns)).strip()
            cats = ser.xpath("./c:cat//c:pt/c:v/text()", namespaces=chart_ns)
            vals = ser.xpath("./c:val//c:pt/c:v/text()", namespaces=chart_ns)
            if not vals:
                continue
            points = [
                f"{cats[idx]}={value}" if idx < len(cats) and str(cats[idx]).strip() else str(value)
                for idx, value in enumerate(vals)
            ]
            series_lines.append(f"{name}: " + "; ".join(points) if name else "; ".join(points))
        if not series_lines:
            return ""
        prefix = f"[图表《{title}》] " if title else "[图表] "
        return prefix + " ｜ ".join(series_lines)

    def _smartart_texts(self, p_element) -> list[str]:
        """提取段落内 SmartArt（dgm:relIds）的节点文本。

        SmartArt 渲染为图形但语义是流程/层级文本，存于 diagram data part
        （dgm:pt 的 dgm:t）。仅取 node 类型节点，按文档顺序以「 → 」连接。
        """
        diagram_ns = {
            "dgm": "http://schemas.openxmlformats.org/drawingml/2006/diagram",
            "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
        }
        out: list[str] = []
        try:
            rel_ids = p_element.xpath(".//dgm:relIds/@r:dm")
        except Exception:
            return out
        for rel_id in rel_ids:
            try:
                blob = self.doc.part.related_parts[rel_id].blob
            except Exception:
                continue
            try:
                root = safe_fromstring(blob)
            except Exception:
                continue
            texts = []
            for pt in root.xpath(
                ".//dgm:pt[not(@type) or @type='node']/dgm:t", namespaces=diagram_ns
            ):
                node_text = "".join(
                    pt.xpath(".//a:t/text()", namespaces=diagram_ns)
                ).strip()
                if node_text:
                    texts.append(node_text)
            if texts:
                out.append("[SmartArt] " + " → ".join(texts))
        return out
