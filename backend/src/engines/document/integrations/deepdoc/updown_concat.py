"""上下拼接策略：按列 / 按行拼接多栏 PDF 文本块。"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict
from statistics import median
from typing import Any

from novamind.engines.document.integrations.deepdoc.compat import rag_tokenizer
from novamind.engines.document.integrations.deepdoc.text_concat_model import (
    _import_xgboost,
    get_text_concat_model_status,
    load_text_concat_model,
)
from novamind.shared.logging import get_logger

logger = get_logger(__name__)

# 参考文献条目头形态："[1] " / "[12] " 开头的框是新条目的起点。dfs 走到条目头
# 必须**终止当前 chunk**——条目头与其后的续行属于下一条目，绝不允许上方块的
# dfs 越过条目头去吞并后续行。实测 MORAN 论文 references：[7]尾（"…pages
# 935–942,2017."）正确拒绝并入 [8]头（跨条目），却越过 [8]头 吞并其续行
# "danau, F. Bougares…"，同时 [8]头 与 [9] 的续行错拼；[14]尾 吞并 [15] 续行
# 同型——条目内容交叉错拼。
REFERENCE_ENTRY_HEAD_PATTERN = re.compile(r"^\[\d{1,3}\]")


class UpDownConcatMerger:
    """Adapted from RAGFlow deepdoc/parser/pdf_parser.py paragraph concat logic."""

    # tokenizer/tag 结果缓存：dfs 同一个 up 框会被反复与多个 down 候选配对，
    # 每次 _updown_concat_features 都调 tokenize（jieba Python 级，慢）——
    # 同一段 6 字符切片在多次配对中重复出现，缓存消除 90%+ 的 tokenizer 调用。
    _tok_cache: dict[str, list[str]]
    _tag_cache: dict[str, str]

    def __init__(self):
        """初始化合并器；xgb 模型引用惰性绑定。"""
        self._model = None
        self._tok_cache = {}
        self._tag_cache = {}

    def model_status(self) -> dict[str, Any]:
        """查询段落合并模型可用性状态（路径/缺失项）。"""
        return get_text_concat_model_status()

    def model_available(self) -> bool:
        """模型文件是否可用（决定走 xgb 还是启发式）。"""
        return bool(self.model_status()["available"])

    def load_model(self):
        """懒加载 xgb 段落合并模型并缓存。"""
        if self._model is None:
            self._model = load_text_concat_model()
        return self._model

    def _drop_page_number_boxes(self, boxes: Sequence[Any]) -> list[Any]:
        """上游 _naive_vertical_merge 的页码框清理：按阅读顺序相邻、跨页边界上、
        且纯页码样式（数字/空格/圆点/破折号）的框是页脚页码，剔除后不进正文。"""
        ordered = sorted(
            enumerate(boxes),
            key=lambda pair: (pair[1].page, pair[1].col_id, pair[1].top, pair[1].x0),
        )
        drop_indices: set[int] = set()
        for (index, box), (_, next_box) in zip(ordered, ordered[1:]):
            if box.page < next_box.page and self._PAGE_NUMBER_PATTERN.match((box.text or "").strip()):
                drop_indices.add(index)
        if not drop_indices:
            return list(boxes)
        return [box for i, box in enumerate(boxes) if i not in drop_indices]

    def merge(self, boxes: Sequence[Any]) -> tuple[list[Any], str]:
        """上下段落合并主入口：页码清理 → xgb 模型或启发式合并。
        
        Args:
            boxes: 合并前文本框（页局部坐标，含 page/col_id/top/x0）。
        
        Returns:
            (合并后框列表, 策略名) 二元组；策略名为 xgboost/heuristic/empty。
        """
        if not boxes:
            return [], "empty"
        boxes = self._drop_page_number_boxes(boxes)
        if not boxes:
            return [], "empty"
        if not self.model_available():
            # xgboost 段落合并模型长期静默回退启发式（二进制模型格式被
            # xgboost 3.1 移除，加载必败但无任何日志），修复历史教训：回退必须可见。
            logger.warning(
                "DeepDoc 段落合并模型不可用，回退启发式合并（段落边界质量下降）",
                model_path=self.model_status().get("path"),
            )
            return self._heuristic_merge(boxes), "heuristic"
        try:
            model = self.load_model()
        except Exception as exc:
            logger.warning(
                "DeepDoc 段落合并模型加载失败，回退启发式合并（段落边界质量下降）",
                error=str(exc),
                model_path=self.model_status().get("path"),
            )
            return self._heuristic_merge(boxes), "heuristic"
        return self._xgb_merge(boxes, model), "xgboost"

    @staticmethod
    def _char_width(box: dict[str, Any]) -> float:
        """平均字符宽（框宽/字符数）——字距类特征的归一化基准。"""
        return max((box["x1"] - box["x0"]) / max(len(box["text"]), 1), 1.0)

    @staticmethod
    def _height(box: dict[str, Any]) -> float:
        """框高（非 0 兜底）——垂直间距特征的归一化基准。"""
        return max(box["bottom"] - box["top"], 1.0)

    @staticmethod
    def _x_dis(a: dict[str, Any], b: dict[str, Any]) -> float:
        """两框水平距离（取右左缘距/左右缘距/中心距最小者）——横向错位程度。"""
        return min(
            abs(a["x1"] - b["x0"]),
            abs(a["x0"] - b["x1"]),
            abs(a["x0"] + a["x1"] - b["x0"] - b["x1"]) / 2,
        )

    @staticmethod
    def _y_dis(a: dict[str, Any], b: dict[str, Any]) -> float:
        """两框垂直中心距（down 中心 - up 中心）——纵向相邻程度。"""
        return (b["top"] + b["bottom"] - a["top"] - a["bottom"]) / 2

    # 上游 pdf_parser.proj_match 的完整编号/标题模式。5c29484 曾把本组正则整体
    # 乱码成 UTF-8→GBK 形态（绗琜闆朵竴=第一二三四），中文标题边界保护全失效，
    # 2026-09 按上游原版逐字修复。
    _PROJ_PATTERNS = [
        r"第[零一二三四五六七八九十百]+章",
        r"第[零一二三四五六七八九十百]+[条节]",
        r"[零一二三四五六七八九十百]+[、 　]",
        r"[\(（][零一二三四五六七八九十百]+[）\)]",
        r"[\(（][0-9]+[）\)]",
        r"[0-9]+(、|\.[　 ]|\.[^0-9])",
        r"[0-9]+\.[0-9]+(、|[. 　]|[^0-9])",
        r"[0-9]+\.[0-9]+\.[0-9]+(、|[ 　]|[^0-9])",
        r"[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+(、|[ 　]|[^0-9])",
        r".{,48}[：:?？]$",
        r"[0-9]+）",
        r"[零一二三四五六七八九十百]+是",
        r"[⚫•➢✓]",
    ]

    # 上游 _naive_vertical_merge 的跨页页码框清理：纯数字/空格/圆点/破折号样式的框
    # 出现在跨页边界上是页脚页码，不进正文。
    _PAGE_NUMBER_PATTERN = re.compile(r"[0-9  •一—-]+$")

    # 目录条目形态（2026-12-04 端到端实测归因）：点线引导符（ASCII 点/中点/省略
    # 号）×2+ 结尾跟 1-4 位页码，如 "第一章 绪论 .......... 1"。目录条目之间的
    # 行距与正文段落同量级、行尾无句末标点，会一路命中近邻直连捷径/竖向串接，
    # 把整页目录链成一行（15 行目录实测并成 304 字符单行、合并模型从未被咨询；
    # 模型恒拒绝时仍并——捷径绕过模型，test_updown_concat_toc_guard 捕获）。
    # 任一端命中即禁止合并：目录条目各自独立成块。正文行尾 "……<数字>" 极罕
    # 见，误伤面可忽略。同款守卫同步加于启发式 _should_merge_heuristic 与
    # vendor _naive_vertical_merge（parsers/pdf.py 偏离豁免登记）。
    _TOC_ENTRY_PATTERN = re.compile(r"[.\u00b7\u2026]{2,}\s*\d{1,4}\s*$")

    @classmethod
    def _is_toc_entry(cls, text: str) -> bool:
        """文本是否为目录条目行（点线引导 + 行尾页码）——段落边界，禁止合并。"""
        return bool(cls._TOC_ENTRY_PATTERN.search((text or "").strip()))

    @classmethod
    def _match_proj(cls, text: str) -> bool:
        """文本是否为编号/标题行（第N章/1.2/括号序号等，上游 proj_match 同款）——
        此类行是段落边界，禁止向上合并。"""
        text = (text or "").strip()
        if len(text) <= 2:
            return False
        if re.match(r"[0-9 ().,%+/-]+$", text):
            return False
        return any(re.match(pattern, text) for pattern in cls._PROJ_PATTERNS)

    # 强续行标点：段尾为这些字符时句子明显未完，跨页拼接是排版常识
    # （中文逗号/顿号/分号/冒号/连字符/开括号 + 西文对应符）。句号/问号/
    # 叹号结尾的段落到页边界必须断开。量级依据：上游 naive_vertical_merge
    # 的 concatting_feats 同款字符集（"，、‘“；：-" + 开括号延伸）。
    _STRONG_CONTINUATION_TAIL = tuple("，、；：-,;:([{（〔【《“‘‘—…")

    @classmethod
    def _strong_continuation(cls, text: str) -> bool:
        """段尾是否强续行信号（跨页拼接门控）。"""
        stripped = (text or "").rstrip()
        if not stripped:
            return False
        return stripped[-1] in cls._STRONG_CONTINUATION_TAIL

    def _updown_concat_features(self, up: dict[str, Any], down: dict[str, Any]) -> list[Any]:
        """构造上下框对的 xgb 特征向量（上游 concatting_feats 同款 33 维）。
        
        按序衡量：同行标记 / 垂直间距比 / 页差 / 版面类型一致性 / text、table
        类型 / 句尾终结标点 / 句尾逗号续行 / 句首标点回指 / 括号配平 / 编号
        标题行 / 大小写与数字形态 / 数字串 / 尾首重复 / 横向错位 / 高度差比 /
        字符宽差 / token 数差与词性 / in_row 同行计数。
        """
        w = max(self._char_width(up), self._char_width(down))
        h = max(self._height(up), self._height(down))
        y_dis = self._y_dis(up, down)
        length = 6
        up_text = up.get("text", "") or ""
        down_text = down.get("text", "") or ""
        tks_down = self._cached_tokenize(down_text[:length])
        tks_up = self._cached_tokenize(up_text[-length:])
        up_tail = up_text[-length:].strip()
        down_head = down_text[:length].strip()
        joiner = " " if up_tail and down_head and re.match(r"[a-zA-Z0-9]+", up_tail[-1] + down_head[0]) else ""
        tks_all = self._cached_tokenize(up_tail + joiner + down_head)
        up_layout = up.get("layout_type", "") or ""
        down_layout = down.get("layout_type", "") or ""
        return [
            up.get("R", -1) == down.get("R", -1),
            y_dis / h,
            down["page_number"] - up["page_number"],
            up_layout == down_layout,
            up_layout == "text",
            down_layout == "text",
            up_layout == "table",
            down_layout == "table",
            bool(re.search(r"([。？！；!?;+)）]|[a-z]\.)$", up_text)),
            bool(re.search(r"[，：‘“、0-9（+-]$", up_text)),
            bool(re.search(r"(^.?[/,?;:\]，。；：’”？！》】）-])", down_text)),
            bool(re.match(r"[\(（][^\(\)（）]+[）\)]$", up_text)),
            bool(re.search(r"[，,][^。.]+$", up_text)),
            bool(re.search(r"[，,][^。.]+$", up_text)),
            bool(re.search(r"[\(（][^\)）]+$", up_text) and re.search(r"[\)）]", down_text)),
            self._match_proj(down_text),
            bool(re.match(r"[A-Z]", down_text)),
            bool(up_text and re.match(r"[A-Z]", up_text[-1])),
            bool(up_text and re.match(r"[a-z0-9]", up_text[-1])),
            bool(re.match(r"[0-9.%,-]+$", down_text)),
            up_text.strip()[-2:] == down_text.strip()[-2:] if len(up_text.strip()) > 1 and len(down_text.strip()) > 1 else False,
            up["x0"] > down["x1"],
            abs(self._height(up) - self._height(down)) / min(self._height(up), self._height(down)),
            self._x_dis(up, down) / max(w, 0.000001),
            (len(up_text) - len(down_text)) / max(len(up_text), len(down_text), 1),
            len(tks_all) - len(tks_up) - len(tks_down),
            len(tks_down) - len(tks_up),
            tks_down[-1] == tks_up[-1] if tks_down and tks_up else False,
            max(int(down.get("in_row", 0)), int(up.get("in_row", 0))),
            abs(int(down.get("in_row", 0)) - int(up.get("in_row", 0))),
            len(tks_down) == 1 and self._cached_tag(tks_down[0]).find("n") >= 0,
            len(tks_up) == 1 and self._cached_tag(tks_up[0]).find("n") >= 0,
        ]

    def _cached_tokenize(self, text: str) -> list[str]:
        """tokenize 结果按输入缓存（同文本不重复调 jieba）。"""
        if text not in self._tok_cache:
            self._tok_cache[text] = rag_tokenizer.tokenize(text).split()
        return self._tok_cache[text]

    def _cached_tag(self, token: str) -> str:
        """tag 结果按 token 缓存。"""
        if token not in self._tag_cache:
            self._tag_cache[token] = rag_tokenizer.tag(token)
        return self._tag_cache[token]

    def _xgb_merge(self, boxes: Sequence[Any], model) -> list[Any]:
        """xgboost 路径：页码清理 → 排序 → in_row 标注 → 模型逐对裁决合并。"""
        _import_xgboost()  # fail-fast guard: ensure xgboost is importable before using `model`
        states = [self._state_from_box(box) for box in boxes]
        mean_height = self._mean_height_by_page(states)
        mean_width = self._mean_width_by_page(states)
        # 按 (页, 列, 顶, 左) 排序：双栏论文必须先按列分组再纵向阅读，
        # 否则左右栏顶部相近的行会被错位穿插（原 (page, top, x0) 排序的 bug）。
        ordered = sorted(states, key=lambda item: (item["page_number"], item.get("col_id", 0), item["top"], item["x0"]))
        self._annotate_in_row_counts(ordered, mean_height)
        merged_states = self._merge_states_with_model(ordered, mean_height, mean_width, model)
        return [self._box_from_state(state, boxes[0].__class__) for state in merged_states]

    def _annotate_in_row_counts(self, states: list[dict[str, Any]], mean_height: dict[int, float]) -> None:
        """标注每框的 in_row 计数（±12 邻域内垂直中心距 <1 倍行高的框数）——
        衡量该行是否处在多行混排区（双栏中缝、表格行）。"""
        for index, state in enumerate(states):
            mh = mean_height.get(state["page_number"], 10.0)
            state["in_row"] = 0
            cursor = max(0, index - 12)
            while cursor < min(index + 12, len(states)):
                if cursor == index:
                    cursor += 1
                    continue
                ydis = self._y_dis(state, states[cursor]) / max(mh, 1.0)
                if abs(ydis) < 1:
                    state["in_row"] += 1
                elif ydis > 0:
                    break
                cursor += 1

    def _merge_states_with_model(
        self,
        states: list[dict[str, Any]],
        mean_height: dict[int, float],
        mean_width: dict[int, float],
        model,
    ) -> list[dict[str, Any]]:
        """模型路径核心循环：把排序框切成合并块（dfs 拼接）再块内并成单框。
        
        Args:
            states: 排序后的框 dict 状态列表。
            mean_height: 每页行高基准（间距守卫阈值）。
            mean_width: 每页字符宽基准（水平分离守卫）。
            model: xgboost 二分类模型（predict 单分）。
        """
        # xgboost 模型路径此前从未真正执行过（二进制模型格式在 xgboost 3.1 被移除，
        # 长期静默回退 heuristic），xgb 名字从未绑定。此处显式导入供下方 DMatrix 使用。
        _import_xgboost()
        import xgboost as xgb

        remaining = [dict(state) for state in states]
        blocks: list[list[dict[str, Any]]] = []

        while remaining:
            chunks: list[dict[str, Any]] = []

            def dfs(up: dict[str, Any], dp: int):
                """深度优先拼接：从 up 起向后找首个可合并的 down 递归成块。
                
                间距超限/页码样式/水平分离/layoutno 冲突时跳过；跨页仅在段尾强
                续行时放行模型裁决；score<=0.5 拒并。
                """
                chunks.append(up)
                cursor = dp
                while cursor < min(dp + 12, len(remaining)):
                    down = remaining[cursor]
                    # 条目头边界：候选是 [n] 条目头 → 当前 chunk 到此为止。
                    # 条目头留在 remaining 里作为下一个 chunk 的头，其后续行
                    # 由它自己的 chunk 收编（修复实测的越头吞行错拼：[7]尾
                    # 拒并 [8]头 后越过它吞并续行 danau...，[8]头 与 [9] 续行
                    # 错拼；[14]尾/[15]续行 同型）。
                    if REFERENCE_ENTRY_HEAD_PATTERN.match((down.get("text") or "").strip()):
                        break
                    # 目录条目守卫（语义同上：当前 chunk 到此为止，条目各自
                    # 成块）——修复整页目录被近邻直连捷径链成一行。
                    if self._is_toc_entry(up.get("text") or "") or self._is_toc_entry(
                        down.get("text") or ""
                    ):
                        break
                    ydis = self._y_dis(up, down)
                    same_page = up["page_number"] == down["page_number"]
                    mh = mean_height.get(up["page_number"], 10.0)
                    mw = mean_width.get(up["page_number"], 10.0)
                    if same_page and ydis > mh * 4:
                        break
                    if not same_page and ydis > mh * 16:
                        break
                    # 跨页守卫（上游 _concat_downward concat_between_pages 语义的
                    # 保守化，评审补跑欠账发现）：本合并器在 page-local 域运行
                    # （调用方桥出时已减回累积偏移），跨页对的 y_dis≈0，上方
                    # mh*16 间距 break 永不触发——无守卫时 xgboost 可把整本书
                    # 并成一块，合并块 page 取 min 后 position_tag 页码全部丢
                    # 失，引用溯源指错页（test_windowed_parse_full_keeps_book_
                    # wide_position_tags 捕获）。上游等价合并段（naive_vertical_
                    # merge）在累积 Y 域运行且跨页间距天然巨大，不依赖此守卫；
                    # fork 此段无该天然屏障，必须显式门控：跨页仅在段尾是强续
                    # 行标点（逗号/连字符/开括号等，句子明显未完）时才允许进
                    # 模型判定，句号/问号结尾的段落到页边界必须断开。
                    if not same_page and down["page_number"] > up["page_number"]:
                        if not self._strong_continuation(up["text"]):
                            break
                    if re.match(r"[0-9]{2,3}/[0-9]{3}$", up["text"]) or re.match(r"[0-9]{2,3}/[0-9]{3}$", down["text"]):
                        cursor += 1
                        continue
                    if not up["text"].strip() or not down["text"].strip():
                        cursor += 1
                        continue
                    if up["x1"] < down["x0"] - 10 * mw or up["x0"] > down["x1"] + 10 * mw:
                        cursor += 1
                        continue

                    # 跨行断词硬规则（排版常识，优先于模型裁决）：上框行尾是连
                    # 字符、且连字符前是字母（排除数学减号/负号），下框以小写
                    # 字母开头 → 同词跨行断词，直接拼合（实测 [8]头 "…D. Bah-"
                    # 与续行 "danau, F. Bougares…" 被 xgb 拒并，断词两半散落
                    # 两个条目，references 条目错拼）。
                    _up_tail = up["text"].rstrip()
                    if (
                        _up_tail.endswith("-")
                        and len(_up_tail) >= 2
                        and _up_tail[-2].isalpha()
                        and down["text"][:1].islower()
                    ):
                        dfs(down, cursor + 1)
                        remaining.pop(cursor)
                        return

                    # 上游 VEN L1092-1098 守卫（此前漏抄）：同页近邻（i-dp<5）的
                    # text 块只并同 layoutno 的框——layoutno 不同直接跳过、不进
                    # 模型判定。漏抄后果（doc568 p3 实测）：text-5 块跳过中间被
                    # 拒并的同区域行，跨 layoutno 吞并 text-7 的行（xgb 对块尾
                    # 特征给 0.49+ 误判），被跳过的行遗留在巨块 bbox 区间内，
                    # 段落中间被插入下一节句子（"performing fusion at the" 后接
                    # 右栏 "Figure 1 shows"）。版面区域身份是比模型分数更强的
                    # 段落边界信号，恢复上游优先级。
                    if cursor - dp < 5 and up.get("layout_type") == "text":
                        if up.get("layoutno", "1") == down.get("layoutno", "2"):
                            dfs(down, cursor + 1)
                            remaining.pop(cursor)
                            return
                        cursor += 1
                        continue

                    features = self._updown_concat_features(up, down)
                    score = float(model.predict(xgb.DMatrix([features]))[0])
                    if score <= 0.5:
                        cursor += 1
                        continue
                    dfs(down, cursor + 1)
                    remaining.pop(cursor)
                    return

            dfs(remaining[0], 1)
            remaining.pop(0)
            if chunks:
                blocks.append(chunks)

        merged = [self._merge_block_states(block) for block in blocks]
        return sorted(merged, key=lambda item: (item["page_number"], item.get("col_id", 0), item["top"], item["x0"]))

    def _heuristic_merge(self, boxes: Sequence[Any]) -> list[Any]:
        """模型不可用时的启发式合并：冒泡修正纵向序 + 规则逐对合并。
        
        排序按 (页, 列, 顶, 左)；列内 x0 对齐且垂直相邻的框按标点规则拼接。
        """
        if not boxes:
            return []
        mean_height = median(max(1.0, float(box.bottom - box.top)) for box in boxes)
        # 按 (页, 列, 顶, 左) 排序：双栏文档先按列分组再纵向阅读。
        # 原排序 (page, x0, top) 以 x 坐标优先，跨页宽的公式碎片会按 x0 散落，
        # 破坏纵向阅读顺序（这是 full_text 出现错位的主因）。
        ordered = sorted(boxes, key=lambda item: (item.page, item.col_id, item.top, item.x0))
        for index in range(len(ordered) - 1):
            for cursor in range(index, -1, -1):
                if (
                    abs(ordered[cursor + 1].x0 - ordered[cursor].x0) < max(8.0, mean_height * 0.8)
                    and ordered[cursor + 1].top < ordered[cursor].top
                    and ordered[cursor + 1].page == ordered[cursor].page
                ):
                    ordered[cursor], ordered[cursor + 1] = ordered[cursor + 1], ordered[cursor]
        merged = []
        current = None
        for box in ordered:
            if current is None:
                current = box.__class__(**asdict(box))
                continue
            if not self._should_merge_heuristic(current, box, mean_height):
                merged.append(current)
                current = box.__class__(**asdict(box))
                continue
            merged_text = (current.text.rstrip() + " " + box.text.lstrip()).strip()
            merged_positions = list(current.positions or [])
            if box.positions:
                merged_positions.extend(box.positions)
            # 同页合并按最终 bbox 重算跨度 tag（对齐 pdf.py _boxes_from_vendored_domain
            # 的合并后重算先例）：引用溯源高亮覆盖整段而非仅首行。启发式路径
            # 判据（_should_merge_heuristic）只同页合并，不存在跨页错位问题。
            merged_tag = (
                f"@@{int(current.page)}\t{min(current.x0, box.x0):.1f}\t"
                f"{max(current.x1, box.x1):.1f}\t{float(current.top):.1f}\t"
                f"{float(box.bottom):.1f}##"
            )
            current = box.__class__(
                page=current.page,
                x0=min(current.x0, box.x0),
                x1=max(current.x1, box.x1),
                top=current.top,
                bottom=box.bottom,
                text=merged_text,
                col_id=current.col_id,
                position_tag=merged_tag,
                positions=merged_positions,
                layout_type=current.layout_type or box.layout_type,
            )
        if current is not None:
            merged.append(current)
        return merged

    def _should_merge_heuristic(self, upper: Any, lower: Any, mean_height: float) -> bool:
        """启发式合并判据：同页同列同版面、垂直间距 <=1.5 倍行高、水平重叠
        >=30%、非编号标题行，且无断段信号（句号结尾）或横向分离。
        """
        # 条目头边界（与 xgb 路径的 dfs 边界同语义）：下框是 [n] 条目头 → 不并。
        if REFERENCE_ENTRY_HEAD_PATTERN.match((lower.text or "").strip()):
            return False
        # 目录条目守卫（与 xgb 路径同款，见 _TOC_ENTRY_PATTERN 注释）。
        if self._is_toc_entry(upper.text or "") or self._is_toc_entry(lower.text or ""):
            return False
        if upper.page != lower.page or upper.col_id != lower.col_id:
            return False
        if (upper.layout_type or "") != (lower.layout_type or ""):
            return False
        if not upper.text.strip() or not lower.text.strip():
            return False
        vertical_gap = lower.top - upper.bottom
        if vertical_gap > mean_height * 1.5:
            return False
        overlap = max(0.0, min(upper.x1, lower.x1) - max(upper.x0, lower.x0))
        min_width = max(1.0, min(upper.x1 - upper.x0, lower.x1 - lower.x0))
        if overlap / min_width < 0.3:
            return False
        if self._match_proj(upper.text) or self._match_proj(lower.text):
            return False
        concatting_features = [
            upper.text.strip()[-1] in ",;:'\"，、‘“；：-",
            len(upper.text.strip()) > 1 and upper.text.strip()[-2] in ",;:'\"，‘“、；：",
            bool(lower.text.strip()) and lower.text.strip()[0] in "。；：？！?”）),，、：",
        ]
        break_features = [
            upper.text.strip()[-1] in "。？！?",
            vertical_gap > mean_height * 1.5,  # 对齐上游 _naive_vertical_merge 阈值（原 1.2 更早断段）
        ]
        detach_features = [upper.x1 < lower.x0, upper.x0 > lower.x1]
        return not ((any(break_features) and not any(concatting_features)) or any(detach_features))

    @staticmethod
    def _state_from_box(box: Any) -> dict[str, Any]:
        """box 转 dict 状态（page 键改 page_number，便于合并中改写）。"""
        state = asdict(box)
        state["page_number"] = state.pop("page")
        return state

    @staticmethod
    def _box_from_state(state: dict[str, Any], box_cls) -> Any:
        """合并后 dict 状态还原回 box 对象（重算坐标字段）。"""
        positions = state.get("positions") or []
        return box_cls(
            page=int(state["page_number"]),
            x0=float(state["x0"]),
            x1=float(state["x1"]),
            top=float(state["top"]),
            bottom=float(state["bottom"]),
            text=str(state.get("text", "")),
            col_id=int(state.get("col_id", 0)),
            position_tag=str(state.get("position_tag", "")),
            positions=[list(pos) for pos in positions] if positions else None,
            layout_type=str(state.get("layout_type", "")),
            layoutno=str(state.get("layoutno", "")),
        )

    @staticmethod
    def _mean_height_by_page(states: Sequence[dict[str, Any]]) -> dict[int, float]:
        """每页框高中位数（行高基准，垂直间距归一用）。"""
        result: dict[int, list[float]] = {}
        for state in states:
            result.setdefault(int(state["page_number"]), []).append(max(float(state["bottom"] - state["top"]), 1.0))
        return {page: median(values) for page, values in result.items()}

    @staticmethod
    def _mean_width_by_page(states: Sequence[dict[str, Any]]) -> dict[int, float]:
        """每页平均字符宽中位数（水平错位归一用）。"""
        result: dict[int, list[float]] = {}
        for state in states:
            width = max(float(state["x1"] - state["x0"]) / max(len(state.get("text", "")), 1), 1.0)
            result.setdefault(int(state["page_number"]), []).append(width)
        return {page: median(values) for page, values in result.items()}

    @staticmethod
    def _merge_block_states(block: Sequence[dict[str, Any]]) -> dict[str, Any]:
        """块内多框并成单框：文本拼接（词边界补空格）、bbox 取联合、
        positions 累积、page 取 min（跨页块页码归首）。"""
        merged = dict(block[0])
        merged_positions = [list(pos) for pos in (merged.get("positions") or [])]
        for state in block[1:]:
            current_text = (merged.get("text", "") or "").strip()
            next_text = (state.get("text", "") or "").strip()
            if not next_text:
                continue
            # 词边界判据对齐上游（VEN naive_merge 同款）：仅 ASCII 字母/数字/点
            # 相邻才补空格。不能用 isalnum()——CJK 字符 isalnum()==True，会把
            # 中文正文拼成「数据 处理」假空格形态（污染分词/embedding；中文金样
            # 断言历来 replace(" ","") 洗掉了该缺陷，英文金样补齐时暴露）。
            if current_text and re.match(r"[0-9a-zA-Z.]", current_text[-1]) and re.match(
                r"[0-9a-zA-Z.]", next_text[0]
            ):
                merged["text"] = current_text + " " + next_text
            else:
                merged["text"] = current_text + next_text
            merged["x0"] = min(float(merged["x0"]), float(state["x0"]))
            merged["x1"] = max(float(merged["x1"]), float(state["x1"]))
            merged["bottom"] = float(state["bottom"])
            merged["page_number"] = min(int(merged["page_number"]), int(state["page_number"]))
            if not merged.get("layout_type") and state.get("layout_type"):
                merged["layout_type"] = state["layout_type"]
            if state.get("positions"):
                merged_positions.extend([list(pos) for pos in state["positions"]])
        merged["positions"] = merged_positions
        # position_tag 重算（对齐 pdf.py _boxes_from_vendored_domain 合并后重算先例）：
        # 同页合并按最终 bbox 重算跨度 tag，引用溯源高亮覆盖整段而非仅首行；
        # 跨页合并保留首片段 tag——坐标是页局部系，跨页造 span 会产生首页上的
        # 错位巨矩形（此处只放行强续行跨页块，全跨度高亮需导出 positions，另行增强）。
        if len(block) > 1:
            pages = {int(state["page_number"]) for state in block}
            if len(pages) == 1:
                merged["position_tag"] = (
                    f"@@{int(merged['page_number'])}\t{float(merged['x0']):.1f}\t"
                    f"{float(merged['x1']):.1f}\t{float(merged['top']):.1f}\t"
                    f"{float(merged['bottom']):.1f}##"
                )
        return merged
