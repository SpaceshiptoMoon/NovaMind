"""DeepDoc 运行时解析器：应用层封装，组合 engine + factory + 后处理。"""
from __future__ import annotations

import asyncio
import html
import re
import time
from collections.abc import Sequence
from functools import cached_property
from pathlib import Path
from typing import Any

from novamind.engines.document.contracts import (
    make_figure_region,
    normalize_figure_regions,
    unsalted_placeholder,
)
from novamind.engines.document.integrations.deepdoc.core.document_model import (
    KIND_FIGURE,
    KIND_FOOTER,
    KIND_HEADER,
    KIND_HEADING,
    KIND_TABLE,
    KIND_TEXT,
    KIND_TEXTBOX,
    UnifiedBlock,
    blocks_to_markdown,
    chunks_to_markdown,
    document_salt,
    figure_placeholder,
)
from novamind.engines.document.integrations.deepdoc.core.models import DeepDocParseResult
from novamind.engines.document.integrations.deepdoc.core.quality import (
    build_quality_metadata,
    collect_warnings,
)
from novamind.engines.document.integrations.deepdoc.vision_runtime import (
    ensure_vision_parser_available,
)
from novamind.shared.logging import get_logger

logger = get_logger(__name__)


def _normalize_parse_result(result: DeepDocParseResult) -> DeepDocParseResult:
    """产物契约规范化：metadata 形状跨格式一致（就地修改并返回）。

    - figure_regions / document_blocks 键恒存在（无图为空数组）——下游不用
      探测「该格式的 metadata 里有没有这个键」；
    - figure region 基座键逐键补齐（契约权威在 engines/document/contracts）。
    """
    metadata = result.metadata
    metadata.setdefault("figure_regions", [])
    normalize_figure_regions(metadata["figure_regions"])
    metadata.setdefault("document_blocks", [])
    return result


class DeepDocParser:
    """DeepDoc adapter using vendored RAGFlow pieces plus local compatibility shims."""

    @cached_property
    def _docx_parser(self):
        """DOCX 解析器（懒加载防 import 重）。"""
        from novamind.engines.document.integrations.deepdoc.parsers.docx import RAGFlowDocxParser

        return RAGFlowDocxParser()

    @cached_property
    def _epub_parser(self):
        """EPUB 解析器（懒加载）。"""
        from novamind.engines.document.integrations.deepdoc.parsers.epub import RAGFlowEpubParser

        return RAGFlowEpubParser()

    @cached_property
    def _excel_parser(self):
        """Excel 解析器（懒加载）。"""
        from novamind.engines.document.integrations.deepdoc.parsers.excel import RAGFlowExcelParser

        return RAGFlowExcelParser()

    @cached_property
    def _figure_parser(self):
        """图片解析器（懒加载）。"""
        from novamind.engines.document.integrations.deepdoc.parsers.figure import (
            RAGFlowFigureParser,
        )

        return RAGFlowFigureParser()

    @cached_property
    def _pdf_parser(self):
        """PDF 解析器（懒加载，含 OCR/layout 全依赖）。"""
        from novamind.engines.document.integrations.deepdoc.parsers.pdf import RAGFlowPdfParser

        return RAGFlowPdfParser()

    @cached_property
    def _ppt_parser(self):
        """PPT 解析器（懒加载）。"""
        from novamind.engines.document.integrations.deepdoc.parsers.ppt import RAGFlowPptParser

        return RAGFlowPptParser()

    @cached_property
    def _text_parser(self):
        """文本族解析器（txt/md/html/json 路由，懒加载）。"""
        from novamind.engines.document.integrations.deepdoc.parsers.text import RAGFlowTextParser

        return RAGFlowTextParser()

    @cached_property
    def _eml_parser(self):
        """EML 解析器（容器递归路径取正文与附件，懒加载）。"""
        from novamind.engines.document.integrations.deepdoc.parsers.eml import RAGFlowEmlParser

        return RAGFlowEmlParser()

    @cached_property
    def _msg_parser(self):
        """MSG 解析器（容器递归路径取正文与附件，懒加载）。"""
        from novamind.engines.document.integrations.deepdoc.parsers.msg import RAGFlowMsgParser

        return RAGFlowMsgParser()

    @staticmethod
    def supported_extensions() -> set[str]:
        """支持的文件后缀全集（含图片与文本族）。"""
        return {"pdf", "docx", "epub", "txt", "md", "markdown", "csv", "json", "html", "xls", "xlsx", "ppt", "pptx", "jpg", "jpeg", "png", "gif", "webp", "bmp", "zip", "eml", "msg", "ofd"}

    async def parse(
        self,
        file_path: str | Path,
        *,
        parsing_config: dict[str, Any] | None = None,
        splitting_config: dict[str, Any] | None = None,
    ) -> DeepDocParseResult:
        """解析本地文件为 DeepDocParseResult（CPU 重活在 to_thread）。
        
        Args:
            file_path: 文件路径。
            parsing_config: 解析配置（deepdoc_parser_id 等）。
            splitting_config: 分块配置（chunk_size）。
        
        Raises:
            ValueError: 文件类型不支持。
        """
        file_path = Path(file_path)
        extension = file_path.suffix.lower().lstrip(".")
        parsing_config = parsing_config or {}
        splitting_config = splitting_config or {}
        return await self._parse_source(file_path, extension, parsing_config, splitting_config)

    async def parse_bytes(
        self,
        file_bytes: bytes,
        *,
        file_type: str,
        parsing_config: dict[str, Any] | None = None,
        splitting_config: dict[str, Any] | None = None,
    ) -> DeepDocParseResult:
        """解析字节流为 DeepDocParseResult（file_type 显式指定后缀）。

        Args:
            file_bytes: 文件字节流。
            file_type: 文件后缀（决定路由的解析器）。
            parsing_config: 解析配置（deepdoc_parser_id 等），可空。
            splitting_config: 切分配置（chunk_size 等），可空。

        Returns:
            DeepDocParseResult。

        Raises:
            ValueError: 文件类型不支持。
        """
        extension = file_type.lower().lstrip(".")
        parsing_config = parsing_config or {}
        splitting_config = splitting_config or {}
        return await self._parse_source(file_bytes, extension, parsing_config, splitting_config)

    async def _parse_source(
        self,
        source: Path | bytes,
        extension: str,
        parsing_config: dict[str, Any],
        splitting_config: dict[str, Any],
    ) -> DeepDocParseResult:
        """按后缀路由到同步解析（整体 to_thread 防事件循环阻塞）。"""
        logger.info(
            "DeepDoc 解析路由",
            extension=extension,
            deepdoc_parser_id=parsing_config.get("deepdoc_parser_id"),
            source_type="file" if isinstance(source, Path) else "bytes",
        )
        result = await asyncio.to_thread(
            self._route_parse_sync, source, extension, parsing_config, splitting_config
        )
        # 公共出口：不管什么文件，产物契约形状一致（figure_regions/
        # document_blocks 恒存在、region 字段统一）
        return _normalize_parse_result(result)

    def _route_parse_sync(
        self,
        source: Path | bytes,
        extension: str,
        parsing_config: dict[str, Any],
        splitting_config: dict[str, Any],
    ) -> DeepDocParseResult:
        """同步路由体（容器成员递归复用同一分发，不嵌套线程）。"""
        if extension == "pdf":
            return self._parse_pdf_sync(source, parsing_config, splitting_config)
        if extension == "docx":
            return self._parse_docx_sync(source, splitting_config)
        if extension == "epub":
            return self._parse_epub_sync(source, splitting_config)
        if extension in {"xls", "xlsx"}:
            return self._parse_excel_sync(source, extension, parsing_config, splitting_config)
        if extension in {"ppt", "pptx"}:
            return self._parse_ppt_sync(source, extension, splitting_config)
        if extension in {"jpg", "jpeg", "png", "gif", "webp", "bmp"}:
            return self._parse_figure_sync(source, extension, splitting_config)
        if extension in {"zip", "eml", "msg"}:
            return self._parse_container_sync(source, extension, parsing_config, splitting_config)
        # ofd 与 txt 同组进文本族：parsers/text.py 内按后缀分派到 RAGFlowOfdParser
        # （解 zip 读 Page XML 的 TextCode 文字层），不是按纯文本读。
        if extension in {"txt", "md", "markdown", "csv", "json", "html", "ofd"}:
            return self._parse_text_sync(source, extension, parsing_config, splitting_config)
        raise ValueError(f"DeepDoc does not support file type: {extension}")

    def _parse_pdf_sync(
        self,
        source: Path | bytes,
        parsing_config: dict[str, Any],
        splitting_config: dict[str, Any],
    ) -> DeepDocParseResult:
        """PDF 同步解析：调 RAGFlowPdfParser 融合流水线（唯一策略）。

        Raises:
            RuntimeError: 视觉解析器不可用（模型/依赖缺失）。
        """
        parser_id = str(parsing_config.get("deepdoc_parser_id", "") or "")
        logger.info(
            "DeepDoc PDF 解析开始",
            parser_id=parser_id or "(auto)",
            chunk_size=splitting_config.get("chunk_size", 1000),
            source_type="file" if isinstance(source, Path) else "bytes",
        )
        # PDF 唯一策略：文字层+OCR 融合（原 full 模式）。plain 模式及模式选择
        # 机制已移除（2026-11），融合质量回退（cid→OCR、启发式布局）在解析器
        # 内部，模型不可用直接调 ensure 门报错
        ensure_vision_parser_available()
        logger.info(
            "DeepDoc PDF 使用本地解析器",
            parser_id=parser_id or "(full/default)",
        )
        pdf_input = str(source) if isinstance(source, Path) else source
        # 公式识别（pix2text-mfr）：None = 默认开启（模型在时识别 equation 区域），
        # 显式 False 关闭。模型缺失时解析器内部 WARNING 软降级，不影响可用性。
        formula_recognition = parsing_config.get("deepdoc_formula_recognition")
        # 发包模式：模型不可用类失败（版面识别/公式识别）策略由宿主经
        # parsing_config 声明。默认 raise——模型失败直接报错（不做静默启发式
        # 降级，准确率探索与生产行为一致）；需要旧行为时显式传
        # "heuristic_fallback"。
        model_failure_policy = parsing_config.get(
            "deepdoc_model_failure_policy", "raise"
        )
        started = time.perf_counter()
        with collect_warnings() as warnings:
            result = self._pdf_parser(
                pdf_input,
                chunk_size=int(splitting_config.get("chunk_size", 1000)),
                formula_recognition=None if formula_recognition is None else bool(formula_recognition),
                model_failure_policy=str(model_failure_policy),
            )
        result.metadata["quality"] = build_quality_metadata(
            "deepdoc", warnings, started
        )
        doc_blocks = [
            UnifiedBlock(kind=KIND_TEXT, text=chunk)
            for chunk in result.chunks
            if chunk.strip()
        ]
        for region in result.metadata.get("figure_regions") or []:
            if not isinstance(region, dict):
                continue
            doc_blocks.append(
                UnifiedBlock(
                    kind=KIND_FIGURE,
                    text=str(region.get("artifact_id") or ""),
                    caption=str(region.get("caption") or "图片"),
                )
            )
        result.markdown = chunks_to_markdown(result.chunks)
        result.metadata["document_blocks"] = [b.to_dict() for b in doc_blocks]
        logger.info(
            "DeepDoc PDF 解析完成",
            char_count=len(result.full_text),
            chunk_count=len(result.chunks),
        )
        return result

    # 容器成员正文标题头（成员名进 chunk 语境，检索命中可溯源到附件文件）
    _MEMBER_HEADING_FMT = "## 【附件】{name}"

    def _parse_container_sync(
        self,
        source: Path | bytes,
        extension: str,
        parsing_config: dict[str, Any],
        splitting_config: dict[str, Any],
    ) -> DeepDocParseResult:
        """容器（zip 压缩包 / eml / msg 邮件）同步解析：展开成员逐个递归。

        成员复用同一同步路由（各自入口守卫天然生效：魔数/加密/zip 检查）；
        成员产物按「标题头 + 全文」拼接，figure region 重编号（m{序}_ 前缀
        防跨成员撞名）并把正文占位符同步替换为容器盐版本——最终文档占位符
        全部绑定容器内容盐，防伪语义与单文档一致。成员解析失败降级为占位
        说明（能力缺失优于错误结果，其余成员不受牵连）。
        """
        payload = source if isinstance(source, bytes) else Path(source).read_bytes()
        container_salt = document_salt(payload)
        started = time.perf_counter()
        with collect_warnings() as warnings:
            body_blocks, members = self._expand_container(payload, extension)
            member_blocks: list[str] = []
            container_figures: list[dict[str, Any]] = []
            for index, member in enumerate(members):
                member_ext = member.name.rsplit(".", 1)[-1].lower() if "." in member.name else ""
                try:
                    sub = self._route_parse_sync(
                        member.blob, member_ext, parsing_config, splitting_config
                    )
                except Exception as exc:
                    logger.warning(
                        "容器成员解析失败，降级为占位说明",
                        container=extension,
                        member=member.name,
                        error_type=type(exc).__name__,
                        error=str(exc)[:200],
                    )
                    member_blocks.append(
                        f"{self._MEMBER_HEADING_FMT.format(name=member.name)}\n\n"
                        f"> 该文件未能解析（{type(exc).__name__}），已跳过。"
                    )
                    continue
                member_text, merged_figures = self._merge_member_artifacts(
                    sub, index, container_salt
                )
                member_blocks.append(
                    f"{self._MEMBER_HEADING_FMT.format(name=member.name)}\n\n{member_text}".strip()
                )
                container_figures.extend(merged_figures)
        blocks = body_blocks + member_blocks
        full_text = "\n\n".join(blocks).strip()
        chunks = self._chunk_blocks(blocks, chunk_size=int(splitting_config.get("chunk_size", 1000)))
        logger.info(
            "DeepDoc 容器解析完成",
            container=extension,
            members=len(members),
            figure_count=len(container_figures),
            char_count=len(full_text),
            chunk_count=len(chunks),
        )
        return DeepDocParseResult(
            full_text=full_text,
            chunks=chunks,
            markdown=chunks_to_markdown(chunks),
            metadata={
                "parser": "deepdoc",
                "file_type": extension,
                "source": "ragflow-adapted",
                "sections": len(blocks),
                "members": [member.name for member in members],
                "figure_regions": container_figures,
                "quality": build_quality_metadata(
                    "deepdoc", warnings, started, container_members=len(members)
                ),
            },
        )

    def _expand_container(
        self, payload: bytes, extension: str
    ) -> tuple[list[str], list[ArchiveMember]]:
        """展开容器为（正文块列表, 成员流）：zip 无正文，邮件正文走各自解析器。

        nested_archive 懒加载——其所属 pipeline 包的 __init__ 会拉起
        document_loader → deepdoc 包 → factory → 本模块，顶层 import 成环。
        """
        from novamind.engines.document.pipeline.nested_archive import (
            ArchiveMember,
            check_member_limits,
            expand_zip_members,
        )

        if extension == "zip":
            return [], expand_zip_members(payload)
        if extension == "eml":
            sections, attachments = self._eml_parser.body_and_attachments(payload)
            members = check_member_limits(
                [ArchiveMember(name=name, blob=blob) for name, blob in attachments],
                "eml",
            )
            return [block for block in sections if block.strip()], members
        if extension == "msg":
            sections, attachments = self._msg_parser.body_and_attachments(payload)
            members = check_member_limits(
                [ArchiveMember(name=name, blob=blob) for name, blob in attachments],
                "msg",
            )
            return [block for block in sections if block.strip()], members
        raise ValueError(f"Unsupported container type: {extension}")

    def _merge_member_artifacts(
        self,
        sub: DeepDocParseResult,
        member_index: int,
        container_salt: str,
    ) -> tuple[str, list[dict[str, Any]]]:
        """成员产物并入容器：region 重编号 + 正文占位符同步替换为容器盐版本。

        成员解析时占位符绑定的是成员自身盐，artifact_id 跨成员会撞名（每个
        docx 都从 docx_fig_0 起号）；统一加 m{序}_ 前缀并以容器盐重签，正文
        里的旧占位符按精确串替换（含盐唯一，不误伤）。
        """
        from novamind.engines.document.contracts import normalize_figure_regions

        text = sub.full_text
        merged: list[dict[str, Any]] = []
        for region in normalize_figure_regions(
            list((sub.metadata or {}).get("figure_regions") or [])
        ):
            old_id = str(region.get("artifact_id") or "")
            if not old_id:
                continue
            old_placeholder = str(region.get("placeholder") or "")
            new_id = f"m{member_index}_{old_id}"
            new_placeholder = figure_placeholder(container_salt, new_id)
            if old_placeholder:
                text = text.replace(old_placeholder, new_placeholder)
            region["artifact_id"] = new_id
            region["placeholder"] = new_placeholder
            merged.append(region)
        return text, merged

    def _parse_text_sync(
        self,
        source: Path | bytes,
        extension: str,
        parsing_config: dict[str, Any],
        splitting_config: dict[str, Any],
    ) -> DeepDocParseResult:
        """文本族同步解析：路由到 txt/md/html/json 子解析器再统一聚块。"""
        logger.info("DeepDoc 文本解析开始", extension=extension, deepdoc_parser_id=parsing_config.get("deepdoc_parser_id"))
        started = time.perf_counter()
        with collect_warnings() as warnings:
            if isinstance(source, Path):
                full_text, default_chunks, parser_metadata = self._text_parser.parse(source, parser_id=parsing_config.get("deepdoc_parser_id"))
                file_type = source.suffix.lower().lstrip(".")
            else:
                full_text, default_chunks, parser_metadata = self._text_parser.parse_bytes(source, extension, parser_id=parsing_config.get("deepdoc_parser_id"))
                file_type = extension
        chunks = self._chunk_blocks(default_chunks or [full_text], chunk_size=int(splitting_config.get("chunk_size", 1000)))
        logger.info("DeepDoc 文本解析完成", extension=extension, char_count=len(full_text), chunk_count=len(chunks))
        return DeepDocParseResult(
            full_text=full_text.strip(),
            chunks=chunks,
            markdown=chunks_to_markdown(chunks),
            metadata={
                "parser": "deepdoc",
                "file_type": file_type,
                "source": "ragflow-adapted",
                "quality": build_quality_metadata("deepdoc", warnings, started),
                **parser_metadata,
            },
        )

    def _parse_docx_sync(self, source: Path | bytes, splitting_config: dict[str, Any]) -> DeepDocParseResult:
        """DOCX 同步解析：Heading 样式转 Markdown 层级标题，表格转 HTML。"""
        logger.info("DeepDoc DOCX 解析开始")
        parser_input = str(source) if isinstance(source, Path) else source
        started = time.perf_counter()
        with collect_warnings() as warnings:
            sections, tables = self._docx_parser(parser_input)
        blocks: list[str] = []
        heading_stack: list[str] = []
        image_count = 0
        flattened_tables: list[str] = []
        doc_blocks: list[UnifiedBlock] = []
        docx_figure_regions: list[dict[str, Any]] = []
        docx_salt = document_salt(source if isinstance(source, bytes) else source.read_bytes())

        for section in sections:
            image = section.get("image")
            if image:
                image_count += 1
                # 图片进 figure_regions 契约（与 pdf/xlsx 同构）：blob 随 region
                # 交宿主上传管线，正文占位符已由解析器插在段落文本（docx_fig_N）。
                figure_id = str(section.get("figure_id") or f"docx_fig_{image_count}")
                # 替代文字（descr）优先：图片内容的唯一文字线索，进 caption
                # 与 markdown 视图（图 N 硬编码兜底）
                figure_caption = str(section.get("image_caption") or "") or f"图片{image_count}"
                docx_figure_regions.append(make_figure_region(
                    artifact_id=figure_id,
                    placeholder=figure_placeholder(docx_salt, figure_id),
                    caption=figure_caption,
                    image_blobs=list(image.blobs),
                ))
                # 正文块已含盐化占位符（解析器原位插入）——不再追加独立
                # KIND_FIGURE 块：其序列化是无盐形态（__FIGURE_URL__docx_fig_N__），
                # 业务层无法替换，曾致 markdown 图片双写且预览图挂
                salted_placeholder = figure_placeholder(docx_salt, figure_id)
                if salted_placeholder not in (section.get("text") or ""):
                    doc_blocks.append(
                        UnifiedBlock(kind=KIND_FIGURE, text=figure_id, caption=figure_caption)
                    )
            # 表格占位项：把对应表格文本插回文档原位（body 序），不再堆尾。
            # 行聚合为完整 <table>（按字符预算切窗）——此前 1 行 1 表使 markdown
            # 视图碎成 N 张单行表；caption 带所属标题路径，每窗重复保持语境
            table_index = section.get("table_index")
            if table_index is not None and 0 <= table_index < len(tables):
                table_caption = " > ".join(heading_stack) or None
                row_lines = [item.strip() for item in tables[table_index] if item.strip()]
                flattened_tables.extend(row_lines)
                for table_html in self._table_lines_to_html(row_lines, caption=table_caption):
                    blocks.append(table_html)
                    doc_blocks.append(
                        UnifiedBlock(kind=KIND_TABLE, text=table_html, is_html=True)
                    )
                continue
            text = (section.get("text") or "").strip()
            style_name = section.get("style") or ""
            if not text:
                continue
            if style_name.startswith("Heading"):
                level = self._extract_heading_level(style_name)
                heading_stack = heading_stack[: level - 1]
                heading_stack.append(text)
                # # 数量反映层级（H1→#，H2→##…封顶 6），路径保留检索语境
                prefix = "#" * min(level, 6)
                heading_path = " > ".join(heading_stack)
                blocks.append(f"{prefix} {heading_path}")
                doc_blocks.append(
                    UnifiedBlock(kind=KIND_HEADING, text=heading_path, level=level)
                )
            else:
                blocks.append(text)
                kind = {
                    "TextBox": KIND_TEXTBOX,
                    "Header": KIND_HEADER,
                    "Footer": KIND_FOOTER,
                }.get(style_name, KIND_TEXT)
                doc_blocks.append(UnifiedBlock(kind=kind, text=text))

        # 兜底：body 序之外残留的表格（异常文档结构）按旧约定追加尾部
        seen_table_indexes = {
            s.get("table_index") for s in sections if s.get("table_index") is not None
        }
        for group_index, group in enumerate(tables):
            if group_index in seen_table_indexes:
                continue
            row_lines = [item.strip() for item in group if item.strip()]
            flattened_tables.extend(row_lines)
            for table_html in self._table_lines_to_html(row_lines):
                blocks.append(table_html)
                doc_blocks.append(
                    UnifiedBlock(kind=KIND_TABLE, text=table_html, is_html=True)
                )

        full_text = "\n\n".join(blocks).strip()
        chunks = self._chunk_blocks(blocks, chunk_size=int(splitting_config.get("chunk_size", 1000)))
        logger.info("DeepDoc DOCX 解析完成", char_count=len(full_text), chunk_count=len(chunks), sections=len(sections), images=image_count)
        return DeepDocParseResult(
            full_text=full_text,
            chunks=chunks,
            markdown=blocks_to_markdown(doc_blocks),
            metadata={
                "parser": "deepdoc",
                "file_type": "docx",
                "sections": sections,
                "tables": flattened_tables,
                "images": image_count,
                "figure_regions": docx_figure_regions,
                "source": "ragflow-adapted",
                "quality": build_quality_metadata("deepdoc", warnings, started),
                "document_blocks": [b.to_dict() for b in doc_blocks],
            },
        )

    def _parse_excel_sync(
        self,
        source: Path | bytes,
        extension: str,
        parsing_config: dict[str, Any],
        splitting_config: dict[str, Any],
    ) -> DeepDocParseResult:
        """Excel 同步解析：HTML 表格块（多级表头折成复合表头）+ 嵌入图片提取。

        图片经 figure_regions 契约交宿主 figure 管线（上传 MinIO + 占位符
        换短路径，与 PDF figure 同链）；行文本兜底路径无占位符，图片仍上传
        可经 figure 代理访问。parsing_config 的 excel_max_loaded_mb（宿主
        资源旋钮，0 不限）透传给解析器：超限时切换 read_only 流式解析，
        合并展开/批注/图片/图表/公式回填降级为不可用。
        """
        max_loaded_mb = int(parsing_config.get("excel_max_loaded_mb") or 0)
        logger.info(
            "DeepDoc Excel 解析开始", extension=extension, max_loaded_mb=max_loaded_mb
        )
        parser_input = str(source) if isinstance(source, Path) else source
        started = time.perf_counter()
        with collect_warnings() as warnings:
            blocks, embedded_images = self._excel_parser.parse_blocks(
                parser_input, max_loaded_mb=max_loaded_mb
            )
            if not blocks:
                blocks = list(self._excel_parser(parser_input, max_loaded_mb=max_loaded_mb))
        figure_regions = self._build_excel_figure_regions(embedded_images)
        full_text = "\n\n".join(block.strip() for block in blocks if block and block.strip()).strip()
        chunks = self._chunk_blocks(blocks, chunk_size=int(splitting_config.get("chunk_size", 1000)))
        doc_blocks = [
            UnifiedBlock(
                kind=KIND_TABLE if block.lstrip().startswith("<table") else KIND_TEXT,
                text=block.strip(),
                is_html=block.lstrip().startswith("<table"),
            )
            for block in blocks
            if block and block.strip()
        ]
        logger.info(
            "DeepDoc Excel 解析完成",
            extension=extension,
            char_count=len(full_text),
            chunk_count=len(chunks),
            table_chunks=len(blocks),
            embedded_images=len(figure_regions),
        )
        return DeepDocParseResult(
            full_text=full_text,
            chunks=chunks,
            markdown=blocks_to_markdown(doc_blocks),
            metadata={
                "parser": "deepdoc",
                "file_type": extension,
                "parser_class": "RAGFlowExcelParser",
                "source": "ragflow-adapted",
                "table_chunks": len(blocks),
                "figure_regions": figure_regions,
                "quality": build_quality_metadata("deepdoc", warnings, started),
                "document_blocks": [b.to_dict() for b in doc_blocks],
            },
        )

    @staticmethod
    def _build_excel_figure_regions(embedded_images: list[dict]) -> list[dict[str, Any]]:
        """把 Excel 嵌入图片组装为 figure_regions 契约（复用 PDF figure 管线）。

        artifact_id 与 placeholder 由解析器（parse_blocks）定版——正文占位符
        与 region 必须同串，此处透传不重生成。
        """
        figure_regions: list[dict[str, Any]] = []
        for image in embedded_images:
            blob = image.get("blob")
            artifact_id = str(image.get("artifact_id") or "")
            if not blob or not artifact_id:
                continue
            sheet = str(image.get("sheet") or "sheet")
            row = image.get("row")
            location = (
                f"r{int(row) + 1}"
                if row is not None
                else "未知位置"
            )
            figure_regions.append(make_figure_region(
                artifact_id=artifact_id,
                # placeholder 完整串（含内容绑定盐）必须透传——业务层替换 map
                # 的 key 就是它；缺失兜底成无盐形态时与正文里的带盐占位符
                # 永远不命中（图片白传，链接进不了 MD/chunk）
                placeholder=str(image.get("placeholder") or unsalted_placeholder(artifact_id)),
                caption=f"{sheet} 工作表嵌入图片（{location}）",
                image_blobs=[blob],
                has_image=True,
            ))
        return figure_regions

    def _parse_epub_sync(self, source: Path | bytes, splitting_config: dict[str, Any]) -> DeepDocParseResult:
        """EPUB 同步解析：按 spine 序章节切分聚块。"""
        logger.info("DeepDoc EPUB 解析开始")
        started = time.perf_counter()
        with collect_warnings() as warnings:
            if isinstance(source, Path):
                sections, epub_figures = self._epub_parser(str(source))
            else:
                sections, epub_figures = self._epub_parser("memory.epub", binary=source)
        full_text = "\n\n".join(section.strip() for section in sections if section and section.strip()).strip()
        chunks = self._chunk_blocks(sections, chunk_size=int(splitting_config.get("chunk_size", 1000)))
        logger.info("DeepDoc EPUB 解析完成", char_count=len(full_text), chunk_count=len(chunks), sections=len(sections))
        return DeepDocParseResult(
            full_text=full_text,
            chunks=chunks,
            markdown=chunks_to_markdown(chunks),
            metadata={
                "parser": "deepdoc",
                "file_type": "epub",
                "parser_class": "RAGFlowEpubParser",
                "source": "ragflow-adapted",
                "sections": len(sections),
                "figure_regions": epub_figures,
                "quality": build_quality_metadata("deepdoc", warnings, started),
            },
        )

    def _parse_ppt_sync(
        self,
        source: Path | bytes,
        extension: str,
        splitting_config: dict[str, Any],
    ) -> DeepDocParseResult:
        """PPT 同步解析：每页加 Slide 标题行后聚块。"""
        logger.info("DeepDoc PPT 解析开始", extension=extension)
        parser_input = str(source) if isinstance(source, Path) else source
        started = time.perf_counter()
        with collect_warnings() as warnings:
            slides, ppt_figures = self._ppt_parser(parser_input)
        blocks = [f"# Slide {index + 1}\n{slide}".strip() for index, slide in enumerate(slides) if slide and slide.strip()]
        full_text = "\n\n".join(blocks).strip()
        chunks = self._chunk_blocks(blocks, chunk_size=int(splitting_config.get("chunk_size", 1000)))
        doc_blocks = [
            UnifiedBlock(kind=KIND_TEXT, text=block)
            for block in blocks
        ]
        # 图片进 figure_regions 契约（blob 交宿主上传管线；占位符已由解析器
        # 插在页文本流），business 门禁含 pptx 后即走统一上传呈现链。
        # 解析器侧经 make_figure_region 构造，基座键恒齐；缺 caption 的旧
        # 图（页码回填后）在此补题注。
        for figure in ppt_figures:
            if not figure.get("caption"):
                figure["caption"] = f"幻灯片 {figure.get('page_start') or '?'} 图片"
        ppt_figure_regions = ppt_figures
        logger.info("DeepDoc PPT 解析完成", extension=extension, char_count=len(full_text), chunk_count=len(chunks), slides=len(slides))
        return DeepDocParseResult(
            full_text=full_text,
            markdown=blocks_to_markdown(doc_blocks),
            chunks=chunks,
            metadata={
                "parser": "deepdoc",
                "file_type": extension,
                "parser_class": "RAGFlowPptParser",
                "source": "ragflow-adapted",
                "slides": len(slides),
                "figure_regions": ppt_figure_regions,
                "quality": build_quality_metadata("deepdoc", warnings, started),
                "document_blocks": [b.to_dict() for b in doc_blocks],
            },
        )

    def _parse_figure_sync(
        self,
        source: Path | bytes,
        extension: str,
        splitting_config: dict[str, Any],
    ) -> DeepDocParseResult:
        """图片同步解析：OCR 文本行 + 元数据直通。"""
        logger.info("DeepDoc 图片解析开始", extension=extension)
        started = time.perf_counter()
        with collect_warnings() as warnings:
            if isinstance(source, Path):
                full_text, default_chunks, metadata = self._figure_parser.parse(source)
            else:
                full_text, default_chunks, metadata = self._figure_parser.parse_bytes(source, extension)
        chunks = self._chunk_blocks(default_chunks, chunk_size=int(splitting_config.get("chunk_size", 1000)))
        logger.info("DeepDoc 图片解析完成", extension=extension, char_count=len(full_text), chunk_count=len(chunks))
        metadata["quality"] = build_quality_metadata("deepdoc", warnings, started)
        return DeepDocParseResult(
            full_text=full_text, chunks=chunks, markdown=full_text, metadata=metadata
        )

    @staticmethod
    def _extract_heading_level(style_name: str) -> int:
        """从 Heading N 样式名取级别（非法回退 1）。"""
        suffix = style_name.replace("Heading", "").strip()
        try:
            return max(1, int(suffix))
        except ValueError:
            return 1

    @staticmethod
    def _table_lines_to_html(
        lines: list[str], caption: str | None = None, budget: int = 2000
    ) -> list[str]:
        """表格行文本聚合为完整 HTML 表（按字符预算切窗，caption 每窗重复）。

        单元格文本必须 escape：该 HTML 同时是 chunk 正文、embedding 输入与前端
        渲染内容，cell 来自 docx 原始解码文本，裸拼可注入任意标签（对齐
        parsers/html.py、parsers/excel.py 的 cell 级 escape 惯例）。行内
        「表头: 值」前缀保证每行自包含，切窗不丢列语义。

        Args:
            lines: 「表头: 值; …」行文本列表。
            caption: 表格标题（所属标题路径），进 <caption> 随每窗重复。
            budget: 单表字符预算（2000，对齐 excel EXCEL_BLOCK_CHAR_BUDGET 量级
                ——markdown 视图整表可读，chunk 层单块仍有界）。

        Returns:
            HTML 表格块列表（每块完整 <table>）；空行集返回空列表。
        """
        caption_html = f"<caption>{html.escape(caption)}</caption>" if caption else ""
        out: list[str] = []
        current: list[str] = []
        current_len = 8 + len(caption_html)  # <table></table> 骨架
        for line in lines:
            # ; 分列：cell 内转义分号（\;）不切（compose 侧配对转义）
            raw_cells = re.split(r"(?<!\\);", line)
            cells = [c.strip().replace("\\;", ";") for c in raw_cells if c.strip()]
            if not cells:
                continue
            # 巨格拆行：最长 cell 超预算时按预算分段、其余列值重复（对齐
            # excel _explode_giant_row 哲学——单行超预算会产超 embedding
            # 上限的巨块，拆段后每段携行键上下文、内容零丢失）
            max_cell = max(len(c) for c in cells)
            if max_cell > budget:
                import math as _math

                n_seg = _math.ceil(max_cell / budget)
                seg_cols = []
                for c in cells:
                    if len(c) > budget:
                        step = _math.ceil(len(c) / n_seg)
                        seg_cols.append([c[i : i + step] for i in range(0, len(c), step)])
                    else:
                        seg_cols.append([c] * n_seg)
                for si in range(n_seg):
                    seg_cells = [col[si] for col in seg_cols]
                    row_html = (
                        "<tr>"
                        + "".join(f"<td>{html.escape(c)}</td>" for c in seg_cells)
                        + "</tr>"
                    )
                    row_len = len(row_html)
                    if current and current_len + row_len > budget:
                        out.append("<table>" + caption_html + "".join(current) + "</table>\n")
                        current, current_len = [], 8 + len(caption_html)
                    current.append(row_html)
                    current_len += row_len
                continue
            if not cells:
                continue
            row_html = (
                "<tr>"
                + "".join(f"<td>{html.escape(cell)}</td>" for cell in cells)
                + "</tr>"
            )
            row_len = len(row_html)
            if current and current_len + row_len > budget:
                out.append("<table>" + caption_html + "".join(current) + "</table>\n")
                current, current_len = [], 8 + len(caption_html)
            current.append(row_html)
            current_len += row_len
        if current:
            out.append("<table>" + caption_html + "".join(current) + "</table>\n")
        return out

    @staticmethod
    def _chunk_blocks(blocks: Sequence[str], chunk_size: int) -> list[str]:
        """字符长度聚块：块间空行拼接，超 chunk_size 先出当前块。"""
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
