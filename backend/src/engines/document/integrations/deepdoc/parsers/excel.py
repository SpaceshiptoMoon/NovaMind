"""DeepDoc Excel 解析器。"""
from __future__ import annotations

import datetime
import logging
import re
from io import BytesIO, StringIO
from pathlib import Path

import pandas as pd
from novamind.engines.document.exceptions import EncryptedDocumentError
from novamind.engines.document.integrations.deepdoc.compat import (
    decode_text_binary,
    guard_office_zip,
)
from novamind.engines.document.integrations.deepdoc.core.document_model import (
    document_salt,
    figure_placeholder,
)

# Adapted from RAGFlow deepdoc/parser/excel_parser.py

ILLEGAL_CHARACTERS_RE = re.compile(r"[\000-\010]|[\013-\014]|[\016-\037]")

# OOXML 关系命名空间（zip 级 drawing/批注解析用，ECMA-376 / MS-ODRAWXML）
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_OFFDOC_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

# 表格窗口字符预算：行数（chunk_rows）之外的第二收口轴。宽表/长值行可能
# 单行即巨，仅按行数切窗会产生超 embedding 上限的巨型块（实测 60 列宽表
# 单块 25k 字符、宽长表单窗 110k 字符）。中文 ≈1 token/字，2000 字 ≈
# 2-4k tokens（bge 类上限 8k，留 caption/表头/元数据余量）。超长单格按同
# 预算分段拆行，段间其余格值重复（检索友好冗余，同合并单元格展开哲学）。
EXCEL_BLOCK_CHAR_BUDGET = 2000

# 纯单位声明行（「单位：万元」整行）——已由 unit_suffix 承载，标题前缀剔除防重复
_PURE_UNIT_LINE_RE = re.compile(r"^单位[：:]\s*[^\s（）()]{1,12}$")

logger = logging.getLogger(__name__)


class RAGFlowExcelParser:
    """RAGFlow Excel 解析器：工作表逐行转 Markdown 行文本。"""
    @staticmethod
    def _import_openpyxl():
        """懒加载 openpyxl。"""
        from openpyxl import Workbook, load_workbook

        return Workbook, load_workbook

    @staticmethod
    def _load_excel_to_workbook(file_like_object, max_loaded_mb: int = 0):
        """从路径/字节流加载为工作簿；非 Excel 载荷走 CSV 兜底。

        先按文件头魔数判断（zip 的 PK 头 / OLE 旧格式头），非 Excel 载荷
        统一解码消毒后交给 pandas（分隔符自动探测）；OLE 头显式报错（加密
        容器或旧版 .xls）；PK 头过 zip 结构守卫后 openpyxl 加载。超过
        max_loaded_mb 切 read_only 流式加载——合并单元格展开/批注/嵌入图片/
        图表提取/公式回填/百分比渲染降级为不可用（能力缺失优于 OOM）。
        openpyxl 加载失败再降级 pandas（calamine 引擎兜底），统一包成工作簿。

        Args:
            file_like_object: 文件路径、字节流或类文件对象。
            max_loaded_mb: 全量 DOM 加载的文件大小上限（MB）。0 表示不限
                （默认，行为与历史版本一致）；部署按宿主内存配置。

        Returns:
            openpyxl Workbook（read_only 降级时为只读工作簿）。
        """
        _, load_workbook = RAGFlowExcelParser._import_openpyxl()
        # 路径形态先读入内存（真机实测：runtime_parser 传 Path 的 str 形态时
        # 无条件 seek(0) 崩溃——str 被当路径却从未打开），再统一包成字节流
        raw_bytes: bytes
        if isinstance(file_like_object, (str, Path)):
            raw_bytes = Path(file_like_object).read_bytes()
        elif isinstance(file_like_object, bytes):
            raw_bytes = file_like_object
        else:
            file_like_object.seek(0)
            raw_bytes = file_like_object.read()
        file_like_object = BytesIO(raw_bytes)
        file_head = raw_bytes[:4]

        if file_head.startswith(b"\xd0\xcf\x11\xe0"):
            # OLE 复合文档头对 xlsx 入口只有两种来源：加密容器（打开密码/
            # IRM 标签）或被改名的旧版二进制 .xls（引擎本就不支持）
            raise EncryptedDocumentError(
                "Excel 文档已加密（或为旧版二进制 .xls 格式），请解密或另存为 .xlsx 后上传",
                format_name="xlsx",
            )
        if not file_head.startswith(b"PK\x03\x04"):
            logging.info("DeepDoc excel parser received non-Excel payload; attempting CSV fallback")
            # CSV 无魔数可依：编码/分隔符都不可假设（Excel 中文系统另存 GBK、
            # 欧洲分号分隔、Excel「Unicode 文本」UTF-16 TSV 均常见）
            text = decode_text_binary(raw_bytes)
            try:
                df = pd.read_csv(StringIO(text), sep=None, engine="python", on_bad_lines="skip")
            except Exception:
                # 分隔符探测失败（单列文本等 Sniffer 无法判定的形态）回退逗号
                df = pd.read_csv(StringIO(text), on_bad_lines="skip")
            return RAGFlowExcelParser._dataframe_to_workbook(df)

        guard_office_zip(raw_bytes, "xlsx")
        size_limit = max(0, int(max_loaded_mb or 0)) * 1024 * 1024
        if size_limit and len(raw_bytes) > size_limit:
            logging.warning(
                "Excel 文件 %d 字节超过全量加载上限 %d 字节，切换 read_only 流式解析："
                "合并单元格展开/批注/嵌入图片/图表/公式回填/百分比渲染降级为不可用",
                len(raw_bytes), size_limit,
            )
            return load_workbook(file_like_object, data_only=True, read_only=True)

        try:
            wb = load_workbook(file_like_object, data_only=True)
        except Exception as exc:
            logging.info("openpyxl load failed, trying pandas fallback: %s", exc)
            file_like_object.seek(0)
            try:
                dfs = pd.read_excel(file_like_object, sheet_name=None)
            except Exception:
                file_like_object.seek(0)
                try:
                    dfs = pd.read_excel(file_like_object, engine="calamine")
                except ImportError:
                    # calamine 未部署：兜底链已尽——重抛 openpyxl 原始异常，
                    # 文件真实病因比「缺可选依赖」的 ImportError 更有诊断价值
                    raise exc from None
            return RAGFlowExcelParser._dataframe_to_workbook(dfs)
        RAGFlowExcelParser._render_percent_values(wb)
        RAGFlowExcelParser._expand_merged_cells(wb)
        RAGFlowExcelParser._render_hyperlink_targets(wb)
        RAGFlowExcelParser._backfill_formula_values(wb, file_like_object)
        return wb

    @staticmethod
    def _render_percent_values(wb):
        """百分比数值格式单元格渲染为百分比文本（0.45+「0%」→"45%"）。

        真实工作簿的百分比列普遍是数值 0.45 + 百分比格式——str() 默认输出
        "0.45"，与作者意图量级差 100 倍（0.45 vs 45%），检索问答两端都失真。
        千分位/货币格式只影响呈现、不改变值本身，不渲染；百分比改变值本身
        （×100），必须渲染。须在合并展开前执行——展开只复制左上角值，先
        渲染合并区各格才能拿到渲染后的文本。小数位取格式代码的位数为近似
        （printf 舍入与 Excel 半上舍入在 .5 边界有 ±1 尾差，量级正确）。
        """
        for ws in wb.worksheets:
            cells = getattr(ws, "_cells", None)
            iterator = (
                cells.values() if cells is not None
                else (cell for row in ws.iter_rows() for cell in row)
            )
            for cell in iterator:
                value = cell.value
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    continue
                fmt = str(getattr(cell, "number_format", "") or "")
                section = fmt.split(";")[0]
                if "%" not in section:
                    continue
                tail = section.split(".", 1)[1] if "." in section else ""
                decimals = len(tail) - len(tail.lstrip("0"))
                cell.value = f"{value * 100:.{decimals}f}%"

    @staticmethod
    def _render_hyperlink_targets(wb):
        """超链接外链 target 渲染进格文本：「显示文本 (https://…)」后缀。

        openpyxl 的 cell.hyperlink 已给出 target，但只渲染显示文本会让「链接
        去哪」在检索产物里失真。只渲染 http/https 外链——内部定位链接
        （#'Sheet'!A1）与 mailto 是导航噪音，不渲染。read_only 降级路径不
        经过本函数（能力缺失方向安全）。
        """
        for ws in wb.worksheets:
            cells = getattr(ws, "_cells", None)
            iterator = (
                cells.values() if cells is not None
                else (cell for row in ws.iter_rows() for cell in row)
            )
            for cell in iterator:
                link = getattr(cell, "hyperlink", None)
                target = str(getattr(link, "target", "") or "") if link is not None else ""
                if not target.lower().startswith(("http://", "https://")):
                    continue
                text = RAGFlowExcelParser.format_cell_value(cell.value)
                if not text:
                    cell.value = target
                elif target not in text:
                    cell.value = f"{text} ({target})"

    @staticmethod
    def _expand_merged_cells(wb):
        """合并单元格值展开：左上角值填充整个合并区域。

        openpyxl 里合并区域只有左上格有值、其余为 None——行遍历与 HTML 输出
        中合并维度会变成空串（如「华东区」合并 3 行，第 2/3 行区域列为空），
        行级语义断裂。展开后每行都携带区域值（代价是值在多行重复，属检索
        友好的冗余而非错误）。
        """
        for ws in wb.worksheets:
            merged_ranges = list(ws.merged_cells.ranges)
            if not merged_ranges:
                continue
            # 展开前快照：语义层（banner/小节行判定）需要原始合并信息
            setattr(
                ws,
                "_novamind_merged_pre",
                [(rng.min_row, rng.min_col, rng.max_row, rng.max_col) for rng in merged_ranges],
            )
            for rng in merged_ranges:
                top_left = ws.cell(row=rng.min_row, column=rng.min_col).value
                ws.unmerge_cells(str(rng))
                if top_left is None:
                    continue
                for row in range(rng.min_row, rng.max_row + 1):
                    for col in range(rng.min_col, rng.max_col + 1):
                        ws.cell(row=row, column=col).value = top_left

    @staticmethod
    def _backfill_formula_values(wb, file_like_object, size_limit_mb: int = 20):
        """公式无缓存值回填：data_only 视角为 None 且公式视图有值的格填公式字面量。

        程序生成的 xlsx（openpyxl/pandas 写出）只有公式没有缓存值，
        data_only=True 视角这些格为 None——检索产物丢值（常见于部分格是
        公式的常规报表，不限于整表公式）。以 data_only=False 二次加载，
        把公式字符串（如 =SUM(A1:A2)）当字面内容填回：诚实暴露公式而非
        静默丢值。文件超限不二次加载（内存防护）。
        """
        try:
            file_like_object.seek(0)
            head = file_like_object.read(4)
            file_like_object.seek(0)
        except Exception:
            return
        if not head.startswith(b"PK\x03\x04"):
            return  # CSV 兜底产物没有公式概念
        try:
            file_size = file_like_object.getbuffer().nbytes
        except AttributeError:
            return
        if file_size > size_limit_mb * 1024 * 1024:
            logging.info(
                "Excel formula backfill skipped: workbook too large (%d bytes)", file_size
            )
            return
        _, load_workbook = RAGFlowExcelParser._import_openpyxl()
        try:
            formula_wb = load_workbook(file_like_object, data_only=False)
        except Exception as exc:
            logging.info("Formula-view reload failed: %s", exc)
            return
        backfilled = 0
        for sheet_offset, ws in enumerate(wb.worksheets):
            formula_ws = formula_wb.worksheets[sheet_offset]
            for row in ws.iter_rows():
                for cell in row:
                    if cell.value is not None:
                        continue
                    formula_cell = formula_ws.cell(row=cell.row, column=cell.column)
                    if formula_cell.value is not None and str(formula_cell.value).strip():
                        cell.value = formula_cell.value
                        backfilled += 1
        if backfilled:
            logging.info("Excel formula backfill: %d cells", backfilled)

    @staticmethod
    def format_cell_value(value):
        """单元格值转展示文本：浮点噪音清理、日期去零点时间、控制字符剔除。

        str(value) 的默认形态带检索噪音：1.0 显示「1.0」、二进制浮点尾差
        显示「952.8499999999999」、日期显示「2024-01-01 00:00:00」——对
        BM25 与阅读都是噪音。浮点对齐 Excel General 的显示语义（≤11 位
        有效数字），极小/超大值回退 str() 诚实暴露。
        """
        if value is None:
            return ""
        if isinstance(value, bool):
            return "是" if value else "否"
        if isinstance(value, float):
            if value.is_integer() and abs(value) < 1e15:
                return str(int(value))
            if 0 < abs(value) < 1e15:
                text = f"{value:.11f}".rstrip("0").rstrip(".")
                if text not in ("", "0"):
                    return text
            return str(value)
        if isinstance(value, datetime.datetime) and (
            value.hour == 0 and value.minute == 0 and value.second == 0
        ):
            return value.date().isoformat()
        if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
            return str(value)
        if isinstance(value, str):
            return ILLEGAL_CHARACTERS_RE.sub(" ", value).strip()
        if isinstance(value, (list, tuple)):
            # openpyxl rich_text 模式的 CellRichText（list 子类）——str() 会把
            # 对象表示写进索引；拼接其文本片段（TextBlock 有 .text 属性）
            parts = [
                str(getattr(part, "text", None) if getattr(part, "text", None) else part)
                for part in value
            ]
            return ILLEGAL_CHARACTERS_RE.sub(" ", "".join(parts)).strip()
        return str(value)

    @staticmethod
    def _clean_dataframe(df: pd.DataFrame):
        """清理数据帧：剔除控制字符。"""
        def clean_string(value):
            """剔除单元格文本中的控制字符。"""
            if isinstance(value, str):
                return ILLEGAL_CHARACTERS_RE.sub(" ", value)
            return value

        return df.apply(lambda col: col.map(clean_string))

    @staticmethod
    def _fill_worksheet_from_dataframe(ws, df: pd.DataFrame):
        """把数据帧首行当表头、逐单元格写入工作表（pandas 兜底路径复用）。"""
        for col_num, column_name in enumerate(df.columns, 1):
            ws.cell(row=1, column=col_num, value=column_name)
        for row_num, row in enumerate(df.values, 2):
            for col_num, value in enumerate(row, 1):
                ws.cell(row=row_num, column=col_num, value=value)

    @staticmethod
    def _dataframe_to_workbook(df):
        """数据帧（或多表字典）包成工作簿，供统一的行遍历路径消费。"""
        Workbook, _ = RAGFlowExcelParser._import_openpyxl()
        if isinstance(df, dict) and len(df) > 1:
            return RAGFlowExcelParser._dataframes_to_workbook(df)

        df = RAGFlowExcelParser._clean_dataframe(df)
        wb = Workbook()
        ws = wb.active
        ws.title = "Data"
        RAGFlowExcelParser._fill_worksheet_from_dataframe(ws, df)
        return wb

    @staticmethod
    def _dataframes_to_workbook(dfs: dict):
        """多数据帧合并为一个多表工作簿。"""
        Workbook, _ = RAGFlowExcelParser._import_openpyxl()
        wb = Workbook()
        default_sheet = wb.active
        wb.remove(default_sheet)

        for sheet_name, df in dfs.items():
            df = RAGFlowExcelParser._clean_dataframe(df)
            ws = wb.create_sheet(title=sheet_name)
            RAGFlowExcelParser._fill_worksheet_from_dataframe(ws, df)
        return wb

    @staticmethod
    def _get_actual_row_count(ws):
        """探测工作表实际数据行数。
        
        openpyxl 的 max_row 常含样式残留的虚增行；超大表先抽样确认有数据，
        再二分定位最后的数据行，尾段线性扫描收边。
        """
        max_row = ws.max_row
        if not max_row:
            return 0
        if max_row <= 10000:
            return max_row

        max_col = min(ws.max_column or 1, 50)

        def row_has_data(row_idx):
            """该行前 50 列是否存在非空单元格（虚增行探测）。"""
            for col_idx in range(1, max_col + 1):
                cell = ws.cell(row=row_idx, column=col_idx)
                if cell.value is not None and str(cell.value).strip():
                    return True
            return False

        if not any(row_has_data(i) for i in range(1, min(101, max_row + 1))):
            return 0

        left, right = 1, max_row
        last_data_row = 1
        while left <= right:
            mid = (left + right) // 2
            found = False
            for row_idx in range(mid, min(mid + 10, max_row + 1)):
                if row_has_data(row_idx):
                    found = True
                    last_data_row = max(last_data_row, row_idx)
                    break
            if found:
                left = mid + 1
            else:
                right = mid - 1

        for row_idx in range(last_data_row, min(last_data_row + 500, max_row + 1)):
            if row_has_data(row_idx):
                last_data_row = row_idx
        return last_data_row

    @staticmethod
    def _get_rows_limited(ws):
        """读取工作表实际数据范围内的行对象列表。"""
        actual_rows = RAGFlowExcelParser._get_actual_row_count(ws)
        if actual_rows == 0:
            return []
        return list(ws.iter_rows(min_row=1, max_row=actual_rows))

    @staticmethod
    def _explode_giant_row(texts: list[str], budget: int) -> list[list[str]]:
        """巨格行拆段：超预算长格文本分段、其余格值在段间重复。

        巨格（整篇文档塞进一格）使所在行成为不可切的原子块——拆段后每段
        携带完整行键上下文（其余列值重复，检索友好冗余），内容零丢失。
        多个巨格按最长者的段数对齐切分。

        Args:
            texts: 行内各格展示文本（列序）。
            budget: 单段字符预算（EXCEL_BLOCK_CHAR_BUDGET）。

        Returns:
            拆段后的行变体列表（≥1 行，每行列数与输入一致）。
        """
        import math

        longest = max((len(t) for t in texts), default=0)
        n_segments = max(1, math.ceil(longest / budget)) if longest else 1
        if n_segments <= 1:
            return [texts]
        columns = []
        for text in texts:
            if len(text) > budget:
                step = math.ceil(len(text) / n_segments)
                columns.append([text[i:i + step] for i in range(0, len(text), step)])
            else:
                columns.append([text] * n_segments)
        return [[col[i] for col in columns] for i in range(n_segments)]

    @classmethod
    def _detect_header_rows(cls, rows) -> int:
        """探测表头行数（支持多级复合表头，最多向下看 3 行）。

        表头行的特征：非空格占比高且数据形态（数值/日期）格占比低（≤30%）；
        遇到数据主导行即停。首行就数据主导（占比 >70%）判为无表头表，返回
        0——此时首行按数据行输出，表头用列字母占位，不再错把数据行当表头
        丢弃语义。多级扩展（>1 行）需组头证据（块内重复值，见
        _has_group_header_evidence），且表头行数上限为总行数-1——整表吞成
        表头是内容清零级灾难，至少留 1 行数据（失败方向安全）。首行不可判
        （非空格 <2，如标题独占行/空行）返回 0，行内容全量按数据输出。

        Args:
            rows: 工作表数据行对象列表（openpyxl 行元组）。

        Returns:
            表头行数（0 = 无表头表或首行不可判；≥1 = 前 N 行为表头块）。
        """
        from novamind.engines.document.integrations.deepdoc.parsers import (
            excel_layout as layout,
        )

        total = len(rows)
        if not total:
            return 0
        max_header_rows = max(total - 1, 0)
        checked = 0
        header_rows = 0
        for row in list(rows)[:3]:
            values = [RAGFlowExcelParser.format_cell_value(c.value) for c in row]
            non_empty = [v for v in values if v]
            if len(non_empty) < 2:
                return 0  # 首行不可判：内容全量按数据行输出，不伪装表头
            data_like = [v for v in non_empty if layout._is_data_like(v)]
            data_ratio = len(data_like) / len(non_empty)
            if checked == 0 and data_ratio > 0.7:
                return 0  # 无表头表
            if data_ratio > 0.3:
                break
            if header_rows >= max_header_rows:
                break  # 已到上限：剩余行留作数据
            if header_rows > 0 and not cls._has_group_header_evidence(
                rows[: checked + 1]
            ):
                break
            header_rows += 1
            checked += 1
        return header_rows

    @staticmethod
    def _has_group_header_evidence(header_block) -> bool:
        """多级表头证据：表头块内出现重复值（组头合并单元格展开的必然产物）。

        真实多级表头几乎总由合并组头构成（横向合并跨列或纵向合并跨行），
        值展开后必现同值重复；全异值的连续低数值行更可能是文本型数据行
        （如财务摘要的「营业收入 | 5,000万元 | …」），断言成表头会静默吞掉
        数据行。单字符重复不计（「是/否」类短值噪音）。

        Args:
            header_block: 候选表头块（前 N 行的行元组列表）。

        Returns:
            True 表示存在组头证据，允许多级表头扩展。
        """
        seen: set[str] = set()
        for row in header_block:
            for cell in row:
                value = RAGFlowExcelParser.format_cell_value(cell.value)
                if len(value) >= 2:
                    if value in seen:
                        return True
                    seen.add(value)
        return False

    @classmethod
    def _build_composite_headers(cls, rows, header_rows: int) -> list[str]:
        """把前 header_rows 行拼成每列单一复合表头（「Q1 > 收入」形态）。

        合并单元格展开会让组头值在同行横向重复（Q1 填满其下所有列）——
        纵向拼接时跳过与前一段相同的值，得到「组头 > 子头」。全列无值时
        用列字母占位。
        """
        # 物化为 list：openpyxl 的 _Row 代理可迭代但无 len()
        header_block = [list(row) for row in rows[:header_rows]]
        if header_rows <= 0 or not header_block:
            first = list(rows[0]) if rows else []
            return [cls._column_letter(i) for i in range(len(first))]
        width = max(len(row) for row in header_block)
        headers: list[str] = []
        for col in range(width):
            pieces: list[str] = []
            for row in header_block:
                value = cls.format_cell_value(row[col].value) if col < len(row) else ""
                if value and value not in pieces:
                    pieces.append(value)
            headers.append(" > ".join(pieces) if pieces else cls._column_letter(col))
        return headers

    @staticmethod
    def _column_letter(index: int) -> str:
        """0-based 列序号转 Excel 列字母（0→A，25→Z，26→AA）。"""
        letters = ""
        index += 1
        while index:
            index, rem = divmod(index - 1, 26)
            letters = chr(ord("A") + rem) + letters
        return letters

    def html(self, fnm, chunk_rows=256):
        """工作表转 HTML 表格文本，按 chunk_rows 行分块（多级表头折成复合表头）。

        Args:
            fnm: 文件路径或字节流。
            chunk_rows: 每块包含的数据行数上限；字符预算
                （EXCEL_BLOCK_CHAR_BUDGET）先到同样切窗，窗口重复表头。

        Returns:
            HTML 表格字符串列表，每块带工作表名 caption。
        """
        blocks, _images = self.parse_blocks(fnm, chunk_rows=chunk_rows)
        return blocks

    def parse_blocks(self, fnm, chunk_rows=256, max_loaded_mb: int = 0):
        """工作表转 HTML 块 + 嵌入图片/图表提取（runtime 主入口，一次加载）。

        版面语义管线：值网格（excel_layout.build_grid）→ 多岛投影分割 →
        缝合后处理 → 逐岛前置区/表头识别 → 复合表头渲染（带 `Sheet!A1:F18`
        引用坐标 caption 与单元格批注内联）→ 嵌入图片占位符挂锚点所在岛、
        图表 range 回读缓存值重建数据表。

        Args:
            fnm: 文件路径或字节流。
            chunk_rows: 每块包含的数据行数上限（超行窗口重复表头）；块字符
                预算 EXCEL_BLOCK_CHAR_BUDGET 先到同样切窗，巨格行拆段渲染。
            max_loaded_mb: 全量 DOM 加载的文件大小上限（MB），0 不限；超限
                切 read_only 流式解析，合并展开/批注/图片/图表/公式回填/百分
                比渲染降级为不可用（见 _load_excel_to_workbook）。

        Returns:
            (blocks, images) 二元组：blocks 为 HTML 块列表（表格/前置文本/
            图表摘要）；images 为嵌入图片字典列表（sheet/row/col/blob/
            artifact_id，png 化重编码，不可解码图跳过）。
        """
        from html import escape

        from novamind.engines.document.integrations.deepdoc.parsers import (
            excel_layout as layout,
        )
        _row_texts = layout._row_texts

        file_like_object = BytesIO(fnm) if not isinstance(fnm, str) else fnm
        # 内容绑定盐：占位符防正文同形伪造（见 document_model 协议注释）
        raw = fnm if not isinstance(fnm, str) else Path(fnm).read_bytes()
        # M-06：批注预读是 zip 级旁路，守卫必须先于它——解压炸弹不能在
        # 预读阶段就把 RSS 拉爆（openpyxl 入口守卫在 _load_excel_to_workbook，
        # 晚于本处执行）；CSV 等无 PK 头载荷不适用
        if raw.startswith(b"PK\x03\x04"):
            guard_office_zip(raw, "xlsx")
        figure_salt = document_salt(raw)
        # openpyxl 视野外的内容（文本框/不可解码图片/新式批注）：zip 级解析，
        # 与 openpyxl 加载解耦（read_only 降级路径同样可用），失败静默降级
        try:
            annotations, threaded_notes = RAGFlowExcelParser._parse_drawing_annotations(raw)
        except Exception:
            logger.warning("Excel drawing/notes parse degraded", exc_info=True)
            annotations, threaded_notes = {}, {}
        wb = RAGFlowExcelParser._load_excel_to_workbook(
            file_like_object, max_loaded_mb=max_loaded_mb
        )
        tb_chunks: list[str] = []
        images: list[dict] = []

        def cell_html(text: str, note: str = "") -> str:
            """单元格转 HTML：换行转 <br/>，批注内联到格尾。"""
            body = escape(text).replace("\n", "<br/>")
            if note:
                body = f"{body} {escape(note)}"
            return f"<td>{body}</td>"

        # 阶段 1：全簿值网格（图表引用可能跨 sheet 回读）
        grids: dict[str, Any] = {}
        for sheetname in wb.sheetnames:
            try:
                grid = layout.build_grid(
                    wb[sheetname], RAGFlowExcelParser.format_cell_value
                )
            except Exception:
                logger.warning(
                    "Skip sheet '%s': grid build failed", sheetname, exc_info=True
                )
                continue
            # 新式批注并入网格 comments：与旧式批注同形态内联到格尾
            for row, col, note in threaded_notes.get(sheetname, []):
                existing = grid.comments.get((row, col))
                grid.comments[(row, col)] = f"{existing} {note}" if existing else note
            grids[sheetname] = grid

        for sheet_index, sheetname in enumerate(wb.sheetnames):
            grid = grids.get(sheetname)
            if grid is None:
                continue
            ws = wb[sheetname]
            sheet_images = RAGFlowExcelParser._extract_sheet_images(ws, sheetname)
            for order, image_info in enumerate(sheet_images):
                location = (
                    f"r{image_info['row'] + 1}c{image_info['col'] + 1}"
                    if image_info["row"] is not None and image_info["col"] is not None
                    else f"pos{order}"
                )
                image_info["artifact_id"] = f"xls_s{sheet_index}_{location}_{order}"
                image_info["placeholder"] = figure_placeholder(
                    figure_salt, image_info["artifact_id"]
                )

            islands = layout.stitch_islands(
                grid, layout.segment_islands(grid)
            )
            sheet_blocks: list[str] = []
            island_table_ranges: list[tuple[int, int, Island]] = []  # (起, 止, 岛)
            for island in islands:
                base = len(sheet_blocks)
                if island.bottom >= island.data_top:
                    # 单位语义：前置区「单位：万元」挂到 caption，数值检索有量纲
                    unit = layout.extract_unit(island.preamble)
                    unit_suffix = f"（单位：{escape(unit)}）" if unit else ""
                    # 前置标题并入 caption（不再产独立文本块）：标题随每个
                    # 窗口块/每个 chunk 重复，杜绝「标题块与表块被聚合拆开」
                    # 的上下文稀释；markdown 视图 caption 即斜体标题行
                    title_prefix = " ｜ ".join(
                        line for line in island.preamble
                        if not _PURE_UNIT_LINE_RE.match(line.strip())
                    )
                    transpose = layout.detect_transpose(grid, island, island.data_top)
                    sections = layout.section_rows(grid, island, island.data_top)
                    tl = f"{layout._column_letter(island.left)}{island.top + 1}"
                    br = f"{layout._column_letter(island.right)}{island.bottom + 1}"
                    caption = (
                        f"{title_prefix}｜{sheetname}!{tl}:{br}{unit_suffix}"
                        if title_prefix
                        else f"{sheetname}!{tl}:{br}{unit_suffix}"
                    )
                    if not island.has_header:
                        # 诚实标注：列字母是占位不是作者表头
                        caption += "（无表头，按列字母标注）"
                    if transpose:
                        caption += "（转置表：行头在首列）"
                    if transpose:
                        # 转置表：首列作行表头（th），列头用 band 或列字母
                        corner = island.headers[0] if island.has_header else ""
                        header_row = (
                            f"<tr><th>{escape(corner)}</th>"
                            + "".join(
                                f"<th>{escape(layout._column_letter(i))}</th>"
                                for i in range(island.right - island.left)
                            )
                            + "</tr>"
                        )
                    else:
                        header_row = (
                            "<tr>"
                            + "".join(f"<th>{escape(h)}</th>" for h in island.headers)
                            + "</tr>"
                        )
                    table_open = False
                    table_html = ""
                    rows_in_window = 0

                    def _close_window() -> None:
                        """收口当前窗口表：产出块，下窗重复 caption+表头。"""
                        nonlocal table_open, table_html, rows_in_window
                        if table_open:
                            sheet_blocks.append(table_html + "</table>\n")
                        table_open = False
                        table_html = ""
                        rows_in_window = 0

                    for r in range(island.data_top, island.bottom + 1):
                        # 小节行：拆出为独立标注行（关闭当前表、开新表续排）
                        if r in sections:
                            _close_window()
                            sheet_blocks.append(f"[节] {escape(sections[r])}")
                            continue
                        if not table_open:
                            table_html = (
                                f"<table><caption>{escape(caption)}</caption>{header_row}"
                            )
                            table_open = True
                            rows_in_window = 0
                        is_subtotal = layout.is_subtotal_row(
                            _row_texts(grid, r, island.left, island.right)
                        )
                        n_variant_rows = 1
                        if transpose:
                            head = f"<th>{escape(grid.text_at(r, island.left))}</th>"
                            tds = "".join(
                                cell_html(
                                    grid.text_at(r, c),
                                    grid.comments.get((r, c), ""),
                                )
                                for c in range(island.left + 1, island.right + 1)
                            )
                            table_html += f"<tr>{head}{tds}</tr>"
                        elif is_subtotal:
                            cells = []
                            for offset, c in enumerate(range(island.left, island.right + 1)):
                                text = grid.text_at(r, c)
                                note = grid.comments.get((r, c), "")
                                if offset == 0 and text:
                                    text = f"[小计] {text}"
                                cells.append(cell_html(text, note))
                            table_html += f"<tr>{''.join(cells)}</tr>"
                        else:
                            row_values = [
                                grid.text_at(r, c)
                                for c in range(island.left, island.right + 1)
                            ]
                            row_notes = [
                                grid.comments.get((r, c), "")
                                for c in range(island.left, island.right + 1)
                            ]
                            variants = RAGFlowExcelParser._explode_giant_row(
                                row_values, EXCEL_BLOCK_CHAR_BUDGET
                            )
                            # 巨格拆段逐段渲染+逐段收口：段级检查——行级检查会让
                            # 单个巨格的全部段聚进同一窗口（实测 33k 巨块根因）
                            n_variant_rows = 0
                            for seg_i, variant in enumerate(variants):
                                if table_open and (
                                    len(table_html) >= EXCEL_BLOCK_CHAR_BUDGET
                                ):
                                    _close_window()
                                if not table_open:
                                    table_html = (
                                        f"<table><caption>{escape(caption)}</caption>{header_row}"
                                    )
                                    table_open = True
                                    rows_in_window = 0
                                tds = "".join(
                                    cell_html(text, note if seg_i == 0 else "")
                                    for text, note in zip(variant, row_notes)
                                )
                                table_html += f"<tr>{tds}</tr>"
                                rows_in_window += 1
                        rows_in_window += n_variant_rows
                        # 双收口轴：行数（chunk_rows）或字符预算先到即切窗——
                        # 宽表/巨格行只按行数切会产生超 embedding 上限的巨块
                        if rows_in_window >= chunk_rows or (
                            rows_in_window and len(table_html) >= EXCEL_BLOCK_CHAR_BUDGET
                        ):
                            _close_window()
                    _close_window()
                else:
                    # 无表岛（纯前置区）：标题行照旧产独立文本块
                    for line in island.preamble:
                        sheet_blocks.append(line)
                island_table_ranges.append((base, len(sheet_blocks), island))

            # 文本框/不可解码图片占位：注释块插到锚点所在岛首块之前（与表
            # 同 chunk 保上下文）；岛外浮注挂上方最近岛；无岛追加为独立块
            insertions: list[tuple[int, str]] = []
            for entry in annotations.get(sheetname, []):
                line = f"[批注] {escape(entry['text'])}\n"
                r0, c0 = entry["row"], entry["col"]
                placed_at = None
                if r0 is not None and c0 is not None:
                    for base, end, island in island_table_ranges:
                        if (
                            island.top <= r0 <= island.bottom
                            and island.left <= c0 <= island.right
                            and end > base
                        ):
                            placed_at = base
                            break
                if placed_at is None and r0 is not None:
                    above = [
                        (base, end)
                        for base, end, island in island_table_ranges
                        if island.top <= r0 and end > base
                    ]
                    if above:
                        placed_at = above[-1][0]
                if placed_at is None:
                    placed_at = len(sheet_blocks)
                insertions.append((placed_at, line))
            if insertions:
                insertions.sort(key=lambda item: item[0])
                merged_blocks: list[str] = []
                cursor = 0
                for idx, block in enumerate(sheet_blocks):
                    while cursor < len(insertions) and insertions[cursor][0] <= idx:
                        merged_blocks.append(insertions[cursor][1])
                        cursor += 1
                    merged_blocks.append(block)
                while cursor < len(insertions):
                    merged_blocks.append(insertions[cursor][1])
                    cursor += 1
                sheet_blocks = merged_blocks

            # 嵌入图片：占位符挂锚点所在岛的首块；岛外浮图挂锚点上方最近的岛
            # （表尾浮图通常注解该表）；上方无岛才独立成块。占位符必须是
            # markdown 图片链接形态（![caption](placeholder)）——业务层替换后
            # 恰为 ](figure_xxx.png)，读取端点的 presign 正则按此识别换签名
            for image_info in sheet_images:
                placeholder = (
                    f"![{image_info['sheet']} 嵌入图片]"
                    f"({image_info['placeholder']})\n"
                )
                r0, c0 = image_info.get("row"), image_info.get("col")
                placed = False
                if r0 is not None and c0 is not None:
                    for base, end, island in island_table_ranges:
                        if (
                            island.top <= r0 <= island.bottom
                            and island.left <= c0 <= island.right
                            and end > base
                        ):
                            sheet_blocks[base] = placeholder + sheet_blocks[base]
                            placed = True
                            break
                if not placed and r0 is not None:
                    above = [
                        (base, end)
                        for base, end, island in island_table_ranges
                        if island.top <= r0 and end > base
                    ]
                    if above:
                        base, _end = above[-1]
                        sheet_blocks[base] = placeholder + sheet_blocks[base]
                        placed = True
                if not placed:
                    sheet_blocks.append(placeholder.strip())
            images.extend(sheet_images)

            # 图表：range 引用回读缓存值重建数据表
            for chart in getattr(ws, "_charts", []) or []:
                block = self._chart_to_block(chart, sheetname, grids)
                if block:
                    sheet_blocks.append(block)

            tb_chunks.extend(sheet_blocks)
        return tb_chunks, images

    def _chart_to_block(self, chart, sheetname: str, grids: dict) -> str:
        """图表对象 → 数据表 HTML：series range 引用回读缓存值重建
        「类别列 + 系列列」表（对齐 docling `_chart_to_table_data` 的思路，
        零外部依赖）。重建失败/无数值返回空串（诚实跳过）。
        """
        from html import escape

        from openpyxl.utils.cell import range_boundaries

        ctype = type(chart).__name__.replace("Chart", "").lower() or "chart"
        title = RAGFlowExcelParser._chart_title_text(chart)

        def resolve_values(ref) -> list[str]:
            """把 Reference/numRef/strRef 的 range 引用解析为网格展示文本。"""
            formula = getattr(ref, "f", None) or (
                getattr(getattr(ref, "numRef", None), "f", None)
            )
            if not formula:
                return []
            sheet_part, _, range_part = str(formula).rpartition("!")
            sheet_name = sheet_part.strip("'")
            grid = grids.get(sheet_name)
            if grid is None:
                return []
            try:
                min_col, min_row, max_col, max_row = range_boundaries(range_part)
            except Exception:
                return []
            if (max_row - min_row + 1) * (max_col - min_col + 1) > 100_000:
                return []
            out: list[str] = []
            for r in range(min_row - 1, max_row):
                for c in range(min_col - 1, max_col):
                    out.append(grid.text_at(r, c))
            return out

        series_rows: list[tuple[str, list[str]]] = []
        categories: list[str] = []
        max_len = 0
        for ser in getattr(chart, "series", []) or []:
            name_ref = getattr(getattr(ser, "tx", None), "strRef", None)
            name_values = resolve_values(name_ref)
            name = name_values[0] if name_values else "系列"
            val_ref = getattr(getattr(ser, "val", None), "numRef", None)
            values = resolve_values(val_ref)
            if not values:
                continue
            cat = getattr(ser, "cat", None)
            cat_values = resolve_values(
                getattr(cat, "strRef", None) or getattr(cat, "numRef", None)
            ) if cat is not None else []
            if cat_values and not categories:
                categories = cat_values
            series_rows.append((name, values))
            max_len = max(max_len, len(values))
        if not series_rows or max_len == 0:
            return ""
        if max_len * len(series_rows) > 100_000:
            logger.warning("Chart data too large to rebuild, skipped (sheet=%s)", sheetname)
            return ""

        rows_html = ""
        for i in range(max_len):
            cat = categories[i] if i < len(categories) else ""
            tds = f"<td>{escape(cat)}</td>" + "".join(
                f"<td>{escape(vals[i] if i < len(vals) else '')}</td>"
                for _name, vals in series_rows
            )
            rows_html += f"<tr>{tds}</tr>"
        header = "".join(f"<th>{escape(name)}</th>" for name, _ in series_rows)
        caption = f"图表（{escape(ctype)}）：{escape(title or sheetname)}（{sheetname}）"
        return (
            f"<table><caption>{caption}</caption>"
            f"<tr><th>类别</th>{header}</tr>{rows_html}</table>\n"
        )

    @staticmethod
    def _chart_title_text(chart) -> str:
        """从图表 Title 富文本对象提取标题文本（取不到返回空串）。"""
        try:
            parts: list[str] = []
            for paragraph in chart.title.tx.rich.p:
                for run in getattr(paragraph, "r", None) or []:
                    if run.t:
                        parts.append(run.t)
            return "".join(parts).strip()
        except Exception:
            return ""

    @staticmethod
    def _extract_sheet_images(ws, sheetname: str) -> list[dict]:
        """提取工作表嵌入图片：png 化重编码（统一 figure 管线格式）。

        EMF/WMF 等 Windows 元文件 Pillow 不可解码，跳过并告警（诚实暴露
        而非产出坏图）。
        """
        from io import BytesIO

        from PIL import Image as PILImage

        out: list[dict] = []
        for order, img in enumerate(getattr(ws, "_images", []) or []):
            try:
                data = img._data()
            except Exception:
                logger.warning(
                    "Skip unreadable embedded image in sheet '%s' (order %d)",
                    sheetname, order, exc_info=True,
                )
                continue
            if not data:
                continue
            row = col = None
            anchor = getattr(img, "anchor", None)
            marker = getattr(anchor, "_from", None)
            if marker is not None:
                row = int(getattr(marker, "row", 0))
                col = int(getattr(marker, "col", 0))
            try:
                pil = PILImage.open(BytesIO(data))
                pil.load()
                if pil.mode not in ("RGB", "RGBA", "L"):
                    pil = pil.convert("RGBA")
                buf = BytesIO()
                pil.save(buf, format="PNG")
                png_bytes = buf.getvalue()
            except Exception:
                logger.warning(
                    "Skip undecodable embedded image in sheet '%s' (order %d, "
                    "likely EMF/WMF)", sheetname, order, exc_info=True,
                )
                continue
            out.append({
                "sheet": sheetname,
                "row": row,
                "col": col,
                "blob": png_bytes,
                # artifact_id 由 runtime_parser 组装（需 sheet 序号，此处不含）
            })
        return out

    @staticmethod
    def _xml_local(tag: str) -> str:
        """XML 标签去命名空间：'{ns}sheet' → 'sheet'。"""
        return tag.rsplit("}", 1)[-1]

    # 块内联批注（格尾 [note(作者): 文本]）——列类型采样时剥除，避免把
    # 批注词当列值参与类型投票
    _NOTE_INLINE_RE = re.compile(r"\[note\([^)]*\):[^\]]*\]")
    _CAPTION_ROW_RE = re.compile(r"<tr>(.*?)</tr>", re.S)
    _CELL_RE = re.compile(r"<t[hd]>(.*?)</t[hd]>", re.S)

    @classmethod
    def build_table_context(cls, blocks: list[str]) -> list[str | None]:
        """表格块 → 假设问题生成的结构化上下文（每块一段，非表格块为 None）。

        从机器生成的块串反解（caption 形态稳定）：sheet/区域/标题/单位、
        本片覆盖（数据行数 + 首列键值范围）、列类型签名（数值/日期/文本
        投票，采样前 50 行）、日期范围、聚合与批注/图片标注。用途：caption
        里的区域是**整岛范围**，LLM 无分片信息会生成越界聚合问题（全表
        求和）或指向不在本块的行——上下文显式约束提问边界。

        Args:
            blocks: parse_blocks 产出的块串列表（HTML 表格块/文本块混排）。

        Returns:
            与 blocks 等长的上下文串列表；非表格块为 None。
        """
        from html import unescape

        from novamind.engines.document.integrations.deepdoc.parsers import (
            excel_layout as layout,
        )

        def _cells(row_html: str) -> list[str]:
            cells = []
            for raw in cls._CELL_RE.findall(row_html):
                text = unescape(re.sub(r"<[^>]+>", "", raw)).strip()
                text = cls._NOTE_INLINE_RE.sub("", text).strip()
                # 渲染层给聚合行首格打的 [小计] 标记是标注不是数据
                text = re.sub(r"^\[小计\]\s*", "", text).strip()
                cells.append(text)
            return cells

        def _type_label(counter: dict[str, int]) -> str:
            total = sum(counter.values())
            if not total:
                return "文本"
            if counter["n"] / total >= 0.6:
                return "数值"
            if counter["d"] / total >= 0.6:
                return "日期"
            return "文本"

        out: list[str | None] = []
        for block in blocks:
            text = block or ""
            cap_match = re.search(r"<caption>(.*?)</caption>", text, re.S)
            if "<table" not in text or not cap_match:
                out.append(None)
                continue
            caption = unescape(cap_match.group(1)).strip()
            # caption 形态：{标题前缀｜}{sheet}!{区域}{（单位：x）}{标注}；
            # 标题内可能含｜，从右侧切一次（sheet!区域段必不含｜）
            title_part, sep, loc_part = caption.rpartition("｜")
            if not sep or "!" not in loc_part:
                loc_part, title_part = caption, ""
            region_m = re.search(r"!([A-Za-z]+\d+:[A-Za-z]+\d+)", loc_part)
            if not region_m:
                # 非 Excel caption（如 docx 表格的所属标题路径）：整体作标题
                out.append(f"标题={caption}" if caption else None)
                continue
            sheet_name = loc_part.split("!")[0].strip()
            region = region_m.group(1)
            unit_m = re.search(r"（单位：([^）]*)）", loc_part)
            unit = unit_m.group(1) if unit_m else ""

            rows = cls._CAPTION_ROW_RE.findall(text)
            data_rows = rows[1:] if rows else []  # 首行恒为注入的表头行
            header_cells = _cells(rows[0]) if rows else []
            n_cols = len(header_cells) or max(
                (len(_cells(r)) for r in data_rows[:5]), default=0
            )
            counters: list[dict[str, int]] = [
                {"n": 0, "d": 0, "s": 0} for _ in range(n_cols)
            ]
            date_values: dict[int, list[str]] = {}
            first_cell = last_cell = ""
            for r_index, row_html in enumerate(data_rows[:50]):
                cells = _cells(row_html)
                if cells:
                    if r_index == 0:
                        first_cell = cells[0]
                    last_cell = cells[0]
                for ci, cell in enumerate(cells[:n_cols]):
                    if not cell:
                        continue
                    sig = layout._type_sig(cell)
                    if sig:
                        counters[ci][sig] += 1
                        if sig == "d":
                            date_values.setdefault(ci, []).append(cell)

            col_parts: list[str] = []
            date_range = ""
            for ci in range(min(n_cols, 12)):
                name = header_cells[ci] if ci < len(header_cells) else f"列{ci + 1}"
                label = _type_label(counters[ci]) if ci < len(counters) else "文本"
                col_parts.append(f"{name or '列' + str(ci + 1)}:{label}")
                if label == "日期" and ci in date_values and not date_range:
                    values = sorted(set(date_values[ci]))
                    if values:
                        date_range = f"{values[0]} ~ {values[-1]}"
            if n_cols > 12:
                col_parts.append("…")

            head = f"sheet={sheet_name or '未知'}"
            if region:
                head += f"; 区域={region}"
            if title_part.strip():
                head += f"; 标题={title_part.strip()}"
            if unit:
                head += f"; 单位={unit}"
            lines = [head]
            coverage = f"本片={len(data_rows)}行"
            if first_cell and first_cell != last_cell:
                coverage += f"；首列键值: {first_cell} ~ {last_cell}"
            elif first_cell:
                coverage += f"；首列键值: {first_cell}"
            lines.append(coverage)
            if col_parts:
                col_line = "列类型=" + ", ".join(col_parts)
                if date_range:
                    col_line += f"; 日期范围={date_range}"
                lines.append(col_line)
            markers = []
            if "[小计]" in text:
                markers.append("含聚合行（[小计]）")
            note_count = text.count("[note(")
            if note_count:
                markers.append(f"含{note_count}条批注")
            if "__FIGURE_URL__" in text:
                markers.append("含图片占位")
            if markers:
                lines.append("标注=" + "；".join(markers))
            out.append("\n".join(lines))
        return out

    @staticmethod
    def _is_decodable_image(data: bytes) -> bool:
        """图片 bytes 是否可被 Pillow 解码（EMF/WMF/SVG 均不可）。"""
        from io import BytesIO

        from PIL import Image as PILImage

        try:
            PILImage.open(BytesIO(data)).load()
            return True
        except Exception:
            return False

    @staticmethod
    def _parse_drawing_annotations(raw_bytes: bytes):
        """zip 级解析 drawing part 与新式批注（openpyxl 视野边界外的内容）。

        openpyxl 只消费 drawing 里的 xdr:pic 可解码图片，文本框（xdr:sp）整类
        忽略、新式 threaded comment（Excel 365 评论，独立 part）不读——这些是
        单元格网格之外的内容，只能直接解 OOXML part（ECMA-376 /
        MS-ODRAWXML）。zip 级解析不依赖 openpyxl 加载，read_only 降级路径同样
        可用。解析失败静默降级为空（能力缺失优于报错）。

        Args:
            raw_bytes: xlsx 文件完整字节流。

        Returns:
            (annotations, threaded_notes) 二元组：
            - annotations: {sheet 名: [{row, col, text}]}——文本框文字与不可
              解码图片占位（row/col 为 0-based 锚点，绝对锚为 None）；
            - threaded_notes: {sheet 名: [(row, col, "[note(作者): 文本]")]}。
        """
        import io
        import posixpath
        import xml.etree.ElementTree as ET
        import zipfile


        def _resolve(base: str, target: str) -> str:
            """OOXML rels Target 解析：'/' 开头为包根相对（openpyxl 写法），否则相对 base 目录。"""
            if target.startswith("/"):
                return posixpath.normpath(target.lstrip("/"))
            return posixpath.normpath(posixpath.join(base, target))

        annotations: dict[str, list[dict]] = {}
        threaded_notes: dict[str, list[tuple[int, int, str]]] = {}
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
        except Exception:
            return annotations, threaded_notes
        with zf:
            names = set(zf.namelist())
            try:
                wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                wb_rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            except (KeyError, ET.ParseError):
                return annotations, threaded_notes
            rel_targets = {
                rel.get("Id"): rel.get("Target", "")
                for rel in wb_rels
                if rel.get("TargetMode") != "External"
            }
            sheet_parts: dict[str, str] = {}
            for element in wb_root.iter():
                if RAGFlowExcelParser._xml_local(element.tag) != "sheet":
                    continue
                target = rel_targets.get(element.get(f"{{{_OFFDOC_REL_NS}}}id", ""), "")
                if target and element.get("name"):
                    sheet_parts[element.get("name")] = _resolve("xl", target)
            for sheet_name, part in sheet_parts.items():
                base = posixpath.dirname(part)
                rels_path = f"{base}/_rels/{posixpath.basename(part)}.rels"
                if rels_path not in names:
                    continue
                try:
                    part_rels = ET.fromstring(zf.read(rels_path))
                except ET.ParseError:
                    continue
                drawing_path = None
                tc_paths = []
                for rel in part_rels:
                    if rel.get("TargetMode") == "External":
                        continue
                    rtype = rel.get("Type", "")
                    if rtype.endswith("/drawing"):
                        drawing_path = _resolve(base, rel.get("Target", ""))
                    elif rtype.endswith("threadedComment"):
                        tc_paths.append(_resolve(base, rel.get("Target", "")))
                if drawing_path and drawing_path in names:
                    entries = RAGFlowExcelParser._parse_drawing_part(
                        zf, drawing_path, names
                    )
                    if entries:
                        annotations.setdefault(sheet_name, []).extend(entries)
                for tc_path in tc_paths:
                    if tc_path not in names:
                        continue
                    for row, col, note in RAGFlowExcelParser._parse_threaded_comments(
                        zf, tc_path, names
                    ):
                        threaded_notes.setdefault(sheet_name, []).append((row, col, note))
        return annotations, threaded_notes

    @staticmethod
    def _parse_drawing_part(zf, part_path: str, names: set) -> list[dict]:
        """单个 drawing part 解析：文本框文字 + 不可解码图片占位。

        可解码图片仍由 openpyxl/_extract_sheet_images 走 figure 管线，此处只
        捞 openpyxl 会静默跳过的内容：文本框（xdr:sp 的 txBody/a:t）与不可
        解码图片（xdr:pic 引用的 EMF/WMF/SVG media）。
        """
        import posixpath
        import xml.etree.ElementTree as ET

        try:
            root = ET.fromstring(zf.read(part_path))
        except ET.ParseError:
            return []
        base = posixpath.dirname(part_path)
        media_targets: dict[str, str] = {}
        rels_path = f"{base}/_rels/{posixpath.basename(part_path)}.rels"
        if rels_path in names:
            try:
                for rel in ET.fromstring(zf.read(rels_path)):
                    media_targets[rel.get("Id")] = posixpath.normpath(
                        posixpath.join(base, rel.get("Target", ""))
                    )
            except ET.ParseError:
                pass
        entries: list[dict] = []
        for anchor in root:
            if RAGFlowExcelParser._xml_local(anchor.tag) not in (
                "twoCellAnchor", "oneCellAnchor", "absoluteAnchor",
            ):
                continue
            row = col = None
            frm = next(
                (el for el in anchor if RAGFlowExcelParser._xml_local(el.tag) == "from"),
                None,
            )
            if frm is not None:
                for el in frm:
                    kind = RAGFlowExcelParser._xml_local(el.tag)
                    if kind == "row":
                        row = int(el.text or 0)
                    elif kind == "col":
                        col = int(el.text or 0)
            # 文本框（含组合形状 grpSp 内嵌的 sp）：a:t 串联，段落 a:p 间换行
            for sp in (el for el in anchor.iter() if RAGFlowExcelParser._xml_local(el.tag) == "sp"):
                paragraphs = [
                    "".join(t.text or "" for t in p.iter() if RAGFlowExcelParser._xml_local(t.tag) == "t")
                    for p in sp.iter() if RAGFlowExcelParser._xml_local(p.tag) == "p"
                ]
                text = "\n".join(seg for seg in paragraphs if seg).strip()
                if text:
                    entries.append({"row": row, "col": col, "text": text})
            # 不可解码图片：可解码的不重复产（figure 管线专属）
            for pic in (el for el in anchor.iter() if RAGFlowExcelParser._xml_local(el.tag) == "pic"):
                blip = next(
                    (el for el in pic.iter() if RAGFlowExcelParser._xml_local(el.tag) == "blip"),
                    None,
                )
                rid = blip.get(f"{{{_OFFDOC_REL_NS}}}embed") if blip is not None else None
                media = media_targets.get(rid, "")
                if not media or media not in names:
                    continue
                if not RAGFlowExcelParser._is_decodable_image(zf.read(media)):
                    entries.append({
                        "row": row, "col": col,
                        "text": "[图：不可解码的嵌入图片（EMF/WMF 等），已跳过]",
                    })
        return entries

    @staticmethod
    def _parse_threaded_comments(zf, part_path: str, names: set) -> list[tuple[int, int, str]]:
        """新式 threaded comment part 解析：ref 单元格定位 + 作者名解析。

        作者从 xl/persons/person.xml 的 personId→displayName 解析，缺失回退
        personId；输出与旧式批注一致的 [note(作者): 文本] 内联形态，回复按
        part 内文档序拼接。
        """
        import xml.etree.ElementTree as ET

        from openpyxl.utils.cell import coordinate_to_tuple

        try:
            root = ET.fromstring(zf.read(part_path))
        except ET.ParseError:
            return []
        persons: dict[str, str] = {}
        persons_path = "xl/persons/person.xml"
        if persons_path in names:
            try:
                for el in ET.fromstring(zf.read(persons_path)).iter():
                    if el.get("personId"):
                        persons[el.get("personId")] = (
                            el.get("displayName") or el.get("personId")
                        )
            except ET.ParseError:
                pass
        out: list[tuple[int, int, str]] = []
        for tc in root.iter():
            if RAGFlowExcelParser._xml_local(tc.tag) != "threadedComment":
                continue
            ref = tc.get("ref", "")
            text = "".join(
                (el.text or "")
                for el in tc
                if RAGFlowExcelParser._xml_local(el.tag) == "text"
            ).strip()
            if not ref or not text:
                continue
            author = persons.get(tc.get("personId", ""), "") or "批注"
            try:
                row_1b, col_1b = coordinate_to_tuple(ref)
            except (ValueError, TypeError):
                continue
            out.append((row_1b - 1, col_1b - 1, f"[note({author}): {text}]"))
        return out

    def __call__(self, fnm, max_loaded_mb: int = 0):
        """解析 Excel 为「复合表头：值；……」行文本列表（sheet 名作后缀）。

        与 html 出口同源的多级表头处理：前 N 表头行纵向折成复合表头，
        数据行从表头块之后开始；无表头表用列字母做前缀。

        Args:
            fnm: 文件路径或字节流。
            max_loaded_mb: 全量 DOM 加载的文件大小上限（MB），0 不限（语义
                同 parse_blocks）。
        """
        file_like_object = BytesIO(fnm) if not isinstance(fnm, str) else fnm
        wb = RAGFlowExcelParser._load_excel_to_workbook(
            file_like_object, max_loaded_mb=max_loaded_mb
        )

        rows_out = []
        for sheetname in wb.sheetnames:
            ws = wb[sheetname]
            try:
                rows = RAGFlowExcelParser._get_rows_limited(ws)
            except Exception:
                logger.warning("Skip sheet '%s' due to rows access error", sheetname, exc_info=True)
                continue
            if not rows:
                continue
            header_rows = RAGFlowExcelParser._detect_header_rows(rows)
            headers = RAGFlowExcelParser._build_composite_headers(rows, header_rows)
            for row in list(rows[header_rows:]):
                fields = []
                for idx, cell in enumerate(row):
                    value_text = RAGFlowExcelParser.format_cell_value(cell.value)
                    if not value_text:
                        continue
                    title = headers[idx] if idx < len(headers) else ""
                    prefix = f"{title}：" if title else ""
                    fields.append(prefix + value_text)
                if not fields:
                    continue
                line = "; ".join(fields)
                if "sheet" not in sheetname.lower():
                    line += f" —— {sheetname}"
                rows_out.append(line)
        return rows_out
