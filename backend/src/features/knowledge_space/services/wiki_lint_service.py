"""Wiki 质量检查与自动修复（对齐 WeKnora wiki_lint.go）+ 质量问题清单 v2 扩展。

WeKnora 六类：orphan_page / broken_link / stale_ref / missing_cross_ref / empty_content /
duplicate_slug(不可达常量壳)，按 severity 分级，HealthScore 0-100 扣分制。
AutoFix：死链替换为纯文本；空页归档（index 页除外）；失效来源剥 source_ref（无来源整页软删）；修后重建全 KB 链接。

v2 扩展（见 docs/knowledge-space/current/wiki-quality-checklist.md，问题目录 A-F）：
content_dead_link(正文级死链,可自动修) / unidirectional_link / alias_conflict / stale_content /
coverage_gap / hub_overload / aggregation_missing / failed_ingest / manual_edit_consumed /
stale_issue / hot_stale。KB 级问题挂 index 页（无 index 则空 slug）。v2 类型不参与健康分扣分。
"""
import re
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from novamind.core.middleware.structured_logging import get_logger
from novamind.features.knowledge_space.repository.wiki_repository import WikiPageRepository
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

# ---- 六类常量（对齐 WeKnora WikiLintIssueType）----
LINT_ORPHAN_PAGE = "orphan_page"
LINT_BROKEN_LINK = "broken_link"
LINT_STALE_REF = "stale_ref"
LINT_MISSING_CROSS_REF = "missing_cross_ref"
LINT_EMPTY_CONTENT = "empty_content"
LINT_DUPLICATE_SLUG = "duplicate_slug"

# ---- v2 扩展常量（问题清单 wiki-quality-checklist.md）----
LINT_CONTENT_DEAD_LINK = "content_dead_link"        # A1/A2/D3 残留：正文 [[slug]] 指向不存在页
LINT_UNIDIRECTIONAL_LINK = "unidirectional_link"    # A4 单向引用
LINT_ALIAS_CONFLICT = "alias_conflict"              # A5/A6 别名/标题映射歧义
LINT_STALE_CONTENT = "stale_content"                # B1 源文档更新晚于页面
LINT_COVERAGE_GAP = "coverage_gap"                  # B3 新文档未进 wiki
LINT_HUB_OVERLOAD = "hub_overload"                  # C2 枢纽过载
LINT_AGGREGATION_MISSING = "aggregation_missing"    # C3 大分量无聚合层
LINT_FAILED_INGEST = "failed_ingest"                # D1 失败履历/混合代次
LINT_MANUAL_EDIT_CONSUMED = "manual_edit_consumed"  # E1 人工修订被管道重生成合并
LINT_STALE_ISSUE = "stale_issue"                    # E3 问题台账积压
LINT_HOT_STALE = "hot_stale"                        # F1 高频页过期

# 问题登记允许的类型（与人工/agent 的 create_issue 白名单并集来源）
LINT_ISSUE_TYPES = {
    LINT_ORPHAN_PAGE, LINT_BROKEN_LINK, LINT_STALE_REF,
    LINT_MISSING_CROSS_REF, LINT_EMPTY_CONTENT, LINT_DUPLICATE_SLUG,
    LINT_CONTENT_DEAD_LINK, LINT_UNIDIRECTIONAL_LINK, LINT_ALIAS_CONFLICT,
    LINT_STALE_CONTENT, LINT_COVERAGE_GAP, LINT_HUB_OVERLOAD,
    LINT_AGGREGATION_MISSING, LINT_FAILED_INGEST, LINT_MANUAL_EDIT_CONSUMED,
    LINT_STALE_ISSUE, LINT_HOT_STALE,
}

# empty_content 正文阈值（字符，WeKnora <50 runes）
EMPTY_CONTENT_THRESHOLD = 50

# ---- v2 阈值（清单文档含推导说明）----
# A4/A6/B3 展开型检测的封顶：防大库噪音淹没问题抽屉（超出部分合并计数提示）
LINT_EXPANSION_REPORT_CAP = 50
# C2 枢纽过载：页数 ≥ HUB_MIN_PAGES 且 top-10% 节点占边比 > 60%
HUB_MIN_PAGES = 10
HUB_TOP_SHARE_THRESHOLD = 0.6
HUB_MAX_REPORT = 10
# C3 聚合缺位：连通分量 ≥ 15 页且无 synthesis/comparison
AGGREGATION_COMPONENT_MIN = 15
AGGREGATION_MAX_REPORT = 10
# E3 台账积压 SLA（天）
STALE_ISSUE_SLA_DAYS = 7
# F1 热度采样条数
HEAT_TOP_LIMIT = 20
# D1 失败履历扫描条数
FAILED_INGEST_SCAN_LIMIT = 100

# HealthScore 扣分参数（对齐 WeKnora）
HEALTH_ORPHAN_RATIO_MILD = 0.25   # >25% -10
HEALTH_ORPHAN_RATIO_SEVERE = 0.50  # >50% -25
HEALTH_ORPHAN_MILD_PENALTY = 10
HEALTH_ORPHAN_SEVERE_PENALTY = 25
HEALTH_BROKEN_PENALTY_EACH = 5
HEALTH_NO_LINKS_PENALTY = 15
HEALTH_EMPTY_PENALTY_EACH = 3

# lint 持久化时 reported_by 标识
LINT_REPORTER = "lint"


class WikiLintIssue:
    """单条 lint 结果"""

    __slots__ = ("issue_type", "severity", "slug", "target_slug", "description", "auto_fixable")

    def __init__(self, issue_type: str, severity: str, slug: str,
                 description: str, target_slug: str = "", auto_fixable: bool = False):
        """构造单条 lint 结果（类型/严重度/页面/描述/关联目标/可自动修）。"""
        self.issue_type = issue_type
        self.severity = severity
        self.slug = slug
        self.target_slug = target_slug
        self.description = description
        self.auto_fixable = auto_fixable


class WikiLintService:
    """wiki 健康巡检 + 自动修复"""

    def __init__(self, session: AsyncSession, *, kb_id: int, space_id: int,
                 heat_top: Callable[[int], Any] | None = None):
        """绑定会话与 KB/空间上下文，内部持有页面仓储。

        Args:
            heat_top: 可选热度提供器 ``async (limit) -> [slug]``（按访问热度降序），
                供 hot_stale（F1 高频页过期）检测；None 跳过该检测。
        """
        self.session = session
        self.kb_id = kb_id
        self.space_id = space_id
        self.heat_top = heat_top
        self.page_repo = WikiPageRepository(session)

    # ---------- 检查 ----------

    async def run_lint(self) -> dict[str, Any]:
        """全 KB 巡检，返回 {issues, health_score, stats, summary}"""
        from novamind.features.knowledge_space.repository.document_repository import (
            DocumentRepository,
        )

        # archived 页已由 auto_fix 归档（空页修复路径），不再是可检对象——
        # 不排除会导致"归档→复检→又报空页"的死循环。all_live_pages 的语义是
        # "未软删"（finalize/graph 共用），archived 过滤放此处局部做。
        pages = [
            p for p in await self.page_repo.all_live_pages(self.kb_id)
            if p.status != "archived"
        ]
        live_slugs = {p.slug for p in pages}

        # 已删文档检查（stale_ref 用）：一次批量查存活文档 id 集合
        doc_repo = DocumentRepository(self.session)
        ref_doc_ids = sorted({d for d in (
            self._doc_id_of(ref) for p in pages for ref in (p.source_refs or [])
        ) if d is not None})
        existing_docs = await doc_repo.get_by_ids(ref_doc_ids) if ref_doc_ids else []
        live_doc_ids = {d.id for d in existing_docs}

        issues: list[WikiLintIssue] = []
        seen_targets: set[str] = set()

        for page in pages:
            is_index = page.page_type == "index"

            # broken_link：出链指向不存在/自指
            for target in page.out_links or []:
                if target not in live_slugs:
                    issues.append(WikiLintIssue(
                        LINT_BROKEN_LINK, "error", page.slug,
                        f"指向不存在页面的链接：[[{target}]]",
                        target_slug=target, auto_fixable=True,
                    ))
                elif target == page.slug:
                    issues.append(WikiLintIssue(
                        LINT_BROKEN_LINK, "error", page.slug,
                        f"自指链接：[[{target}]]",
                        target_slug=target, auto_fixable=True,
                    ))

            # stale_ref：source_ref 指向已删文档
            for ref in page.source_refs or []:
                doc_id = self._doc_id_of(ref)
                if doc_id and doc_id not in live_doc_ids:
                    issues.append(WikiLintIssue(
                        LINT_STALE_REF, "error", page.slug,
                        f"来源文档已被删除：{ref}",
                        target_slug=str(doc_id), auto_fixable=True,
                    ))

            if not is_index and not (page.in_links or []):
                issues.append(WikiLintIssue(
                    LINT_ORPHAN_PAGE, "warning", page.slug,
                    "孤儿页面：没有任何入链",
                ))

            content_len = len((page.content or "").strip())
            if not is_index and content_len < EMPTY_CONTENT_THRESHOLD:
                issues.append(WikiLintIssue(
                    LINT_EMPTY_CONTENT, "warning", page.slug,
                    f"空页面：正文不足 {EMPTY_CONTENT_THRESHOLD} 字符",
                    auto_fixable=True,
                ))

            # missing_cross_ref：正文提及他页标题/别名但未链（info，启发式）
            for other in pages:
                if other.slug == page.slug or other.page_type in ("index", "summary"):
                    continue
                if other.slug in (page.out_links or []):
                    continue
                for name in (other.title, *(other.aliases or [])):
                    if name and len(name) >= 2 and name in (page.content or "") and (page.slug, other.slug) not in seen_targets:
                        seen_targets.add((page.slug, other.slug))
                        issues.append(WikiLintIssue(
                            LINT_MISSING_CROSS_REF, "info", page.slug,
                            f"正文提及「{name}」但未建立链接",
                            target_slug=other.slug,
                        ))
                        break

        # ---- v2 扩展检测（问题清单 A-F；KB 级问题挂 index 页）----
        doc_map = {d.id: d for d in existing_docs}
        kb_slug = "index" if any(p.slug == "index" for p in pages) else ""

        # A1/A2/D3 残留：正文级死链（out_links 列与正文脱同步的残留，
        # 典型成因：人工编辑改了 [[链接]] 而链接簿记未重解析、改名/删除残留）
        issues.extend(self._check_content_dead_links(pages, live_slugs))

        # A4 单向引用（导航死角）
        issues.extend(self._check_unidirectional_links(pages))

        # A5/A6 别名/标题映射歧义
        issues.extend(self._check_alias_conflicts(pages))

        # B1 源文档更新晚于页面 → 页面可能过期
        stale_slugs = self._check_stale_content(pages, doc_map, issues)

        # B3 新文档未进 wiki（覆盖空洞）
        issues.extend(await self._check_coverage_gap(self.session, pages, kb_slug))

        # C2 枢纽过载 / C3 聚合缺位
        issues.extend(self._check_hub_overload(pages))
        issues.extend(self._check_aggregation_missing(pages, kb_slug))

        # D1 失败生成履历（混合代次）/ E1 人工修订被合并 / E3 台账积压
        issues.extend(await self._check_failed_ingest(kb_slug))
        issues.extend(await self._check_manual_edit_consumed(pages))
        issues.extend(await self._check_stale_issues(kb_slug))

        # F1 高频页过期（热度 ∩ 过期；无热度数据时自动跳过）
        issues.extend(await self._check_hot_stale(pages, stale_slugs))

        # duplicate_slug：MySQL (kb_id, slug, deleted_flag) 唯一约束下不可达，
        # 保留类型常量与检测壳供未来存储更换后的对齐（当前恒不触发）
        health_score = self._health_score(pages, issues)
        summary = self._summary(len(pages), issues, health_score)
        return {
            "issues": issues,
            "health_score": health_score,
            "stats": await self.page_repo.get_stats(self.kb_id),
            "summary": summary,
        }

    @staticmethod
    def _doc_id_of(ref: str) -> int | None:
        """source_ref "docid|filename" → docid"""
        try:
            return int(str(ref).split("|", 1)[0])
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _naive(dt: Any) -> Any:
        """时间戳 tz 归一化：sqlite 回读可能带 tzinfo，MySQL 恒 naive——比较前统一剥除。"""
        return dt.replace(tzinfo=None) if dt is not None and getattr(dt, "tzinfo", None) else dt

    # ---------- v2 扩展检测 ----------

    @staticmethod
    def _content_link_targets(content: str) -> list[str]:
        """正文里的全部 [[slug]] 目标（含自指；规范化、保序去重）。

        解析复用 linkify 的 slug 提取（与写入侧同一实现点，避免第二套解析方言）。
        """
        from novamind.engines.wiki.linkify import extract_wiki_slug
        from novamind.engines.wiki.slug import normalize_slug

        targets: list[str] = []
        for m in re.finditer(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", content or ""):
            slug = normalize_slug(extract_wiki_slug(m.group(1)))
            if slug and slug not in targets:
                targets.append(slug)
        return targets

    def _check_content_dead_links(self, pages: list[Any], live_slugs: set[str]) -> list[WikiLintIssue]:
        """A1/A2/D3 残留：正文 [[slug]] 指向不存在页面（broken_link 列级检测的补充）。

        out_links 列在写入时由白名单过滤，正文里的死链可能被列级检测漏掉
        （典型：人工编辑改链接、页删除/改名后的残留）。已报 broken_link 的
        目标不重复报（列级优先，正文级只补漏）。
        """
        issues: list[WikiLintIssue] = []
        for page in pages:
            col_broken = {t for t in (page.out_links or []) if t not in live_slugs}
            for target in self._content_link_targets(page.content or ""):
                if target == page.slug:
                    continue  # 自指由 broken_link 自指分支负责
                if target in live_slugs or target in col_broken:
                    continue
                issues.append(WikiLintIssue(
                    LINT_CONTENT_DEAD_LINK, "error", page.slug,
                    f"正文链接指向不存在页面：[[{target}]]（链接簿记与正文脱同步）",
                    target_slug=target, auto_fixable=True,
                ))
        return issues

    def _check_unidirectional_links(self, pages: list[Any]) -> list[WikiLintIssue]:
        """A4 单向引用：A→B 存在但无 B→A 且无公共邻居（导航死角）。info 级，封顶防噪。"""
        adjacency: dict[str, set[str]] = {
            p.slug: set(p.out_links or []) for p in pages
        }
        issues: list[WikiLintIssue] = []
        reported = 0
        for page in sorted(pages, key=lambda p: p.slug):
            for target in sorted(adjacency[page.slug]):
                back = adjacency.get(target)
                if back is None:
                    continue  # 死链由 broken_link/content_dead_link 负责
                if page.slug in back:
                    continue
                if adjacency[page.slug] & back:
                    continue
                if reported >= LINT_EXPANSION_REPORT_CAP:
                    return issues
                reported += 1
                issues.append(WikiLintIssue(
                    LINT_UNIDIRECTIONAL_LINK, "info", page.slug,
                    f"单向引用 [[{target}]]：对方未回链且无公共邻居，从目标页无法导航回本页",
                    target_slug=target,
                ))
        return issues

    def _check_alias_conflicts(self, pages: list[Any]) -> list[WikiLintIssue]:
        """A5/A6 别名/标题歧义：同一 surface（标题或别名）映射 ≥2 个 slug。

        linkify 按 title/alias 注入链接，歧义 surface 会命中不确定目标。
        每个冲突 surface 报一条（slug 取字典序最小涉事页），封顶防噪。
        """
        surface_slugs: dict[str, set[str]] = defaultdict(set)
        for page in pages:
            for surface in (page.title, *(page.aliases or [])):
                name = str(surface or "").strip()
                if len(name) >= 2:
                    surface_slugs[name].add(page.slug)
        issues: list[WikiLintIssue] = []
        for surface in sorted(surface_slugs):
            slugs = surface_slugs[surface]
            if len(slugs) < 2:
                continue
            if len(issues) >= LINT_EXPANSION_REPORT_CAP:
                break
            issues.append(WikiLintIssue(
                LINT_ALIAS_CONFLICT, "warning", sorted(slugs)[0],
                f"「{surface}」同时映射到 {len(slugs)} 个页面（{', '.join(sorted(slugs))}），互链解析歧义",
                target_slug="",
            ))
        return issues

    def _check_stale_content(self, pages: list[Any], doc_map: dict[int, Any],
                             issues: list[WikiLintIssue]) -> set[str]:
        """B1 源文档更新晚于页面 → 页面可能过期。每页一条（列前 3 个滞后来源）。

        返回过期页 slug 集合，供 hot_stale（F1）复用。
        """
        stale_slugs: set[str] = set()
        for page in pages:
            lagging: list[str] = []
            for raw_id in page.source_document_ids():
                try:
                    doc_id = int(str(raw_id))
                except ValueError:
                    continue  # 非数字 doc 标识（历史脏数据）跳过
                doc = doc_map.get(doc_id)
                if doc is None or doc.updated_at is None or page.updated_at is None:
                    continue
                if self._naive(doc.updated_at) > self._naive(page.updated_at):
                    lagging.append(f"文档 {doc_id}({doc.filename})")
            if lagging:
                stale_slugs.add(page.slug)
                shown = "、".join(lagging[:3]) + ("…" if len(lagging) > 3 else "")
                issues.append(WikiLintIssue(
                    LINT_STALE_CONTENT, "warning", page.slug,
                    f"页面可能过期：来源文档晚于页面更新（{shown}）",
                    target_slug=str(page.source_document_ids()[0]) if page.source_document_ids() else "",
                ))
        return stale_slugs

    async def _check_coverage_gap(self, session: AsyncSession, pages: list[Any],
                                  kb_slug: str) -> list[WikiLintIssue]:
        """B3 覆盖空洞：最近一次成功 ingest 之后更新/新建、且未被任何页面引用的 live 文档。"""
        from novamind.features.knowledge_space.models.document import Document
        from novamind.features.knowledge_space.models.wiki import WikiIngestStatus
        from novamind.features.knowledge_space.repository.wiki_repository import (
            WikiIngestRecordRepository,
        )
        records = await WikiIngestRecordRepository(session).list_by_kb(
            self.kb_id, limit=FAILED_INGEST_SCAN_LIMIT
        )
        last_done = next(
            (r for r in records if r.status == WikiIngestStatus.DONE and r.completed_at),
            None,
        )
        if last_done is None:
            return []  # 从未成功生成过：整库尚未起步，不算覆盖空洞

        result = await session.execute(
            select(Document).where(
                Document.kb_id == self.kb_id, Document.deleted_at.is_(None)
            ).limit(1000)
        )
        referenced: set[int] = set()
        for page in pages:
            for raw_id in page.source_document_ids():
                if str(raw_id).isdigit():
                    referenced.add(int(raw_id))
        issues: list[WikiLintIssue] = []
        uncovered = 0
        for doc in result.scalars():
            if doc.updated_at is None or last_done.completed_at is None:
                continue
            if self._naive(doc.updated_at) <= self._naive(last_done.completed_at):
                continue
            if doc.id in referenced:
                continue
            uncovered += 1
            if len(issues) >= LINT_EXPANSION_REPORT_CAP:
                continue
            issues.append(WikiLintIssue(
                LINT_COVERAGE_GAP, "warning", kb_slug,
                f"覆盖空洞：文档 {doc.id}({doc.filename}) 在最近一次成功生成后更新，尚未纳入任何 Wiki 页面",
                target_slug=str(doc.id),
            ))
        if uncovered > LINT_EXPANSION_REPORT_CAP:
            issues.append(WikiLintIssue(
                LINT_COVERAGE_GAP, "warning", kb_slug,
                f"另有 {uncovered - LINT_EXPANSION_REPORT_CAP} 篇文档未纳入（超出展示上限）",
            ))
        return issues

    def _check_hub_overload(self, pages: list[Any]) -> list[WikiLintIssue]:
        """C2 枢纽过载：top-10% 节点占边比 > 60% 时逐枢纽告警。"""
        n = len(pages)
        if n < HUB_MIN_PAGES:
            return []
        degrees = {
            p.slug: len(set(p.out_links or [])) + len(set(p.in_links or []))
            for p in pages
        }
        total_edges = sum(len(set(p.out_links or [])) for p in pages)
        if total_edges == 0:
            return []
        ranked = sorted(degrees.items(), key=lambda kv: kv[1], reverse=True)
        top_count = max(1, int(n * 0.1))
        top = ranked[:top_count]
        share = sum(d for _, d in top) / total_edges
        if share <= HUB_TOP_SHARE_THRESHOLD:
            return []
        issues: list[WikiLintIssue] = []
        for slug, degree in top[:HUB_MAX_REPORT]:
            issues.append(WikiLintIssue(
                LINT_HUB_OVERLOAD, "warning", slug,
                f"枢纽过载：该页连接 {degree} 条边，top-10% 页面占全库边数 {share:.0%}，长尾页可达性受损",
            ))
        return issues

    def _check_aggregation_missing(self, pages: list[Any], kb_slug: str) -> list[WikiLintIssue]:
        """C3 聚合缺位：大连通分量内全是 entity/concept（无 synthesis/comparison 聚合层）。"""
        parent: dict[str, str] = {}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for p in pages:
            parent.setdefault(p.slug, p.slug)
        for p in pages:
            for target in (p.out_links or []):
                if target in parent:
                    ra, rb = find(p.slug), find(target)
                    if ra != rb:
                        parent[ra] = rb

        members: dict[str, list[Any]] = defaultdict(list)
        for p in pages:
            members[find(p.slug)].append(p)
        issues: list[WikiLintIssue] = []
        for root, group in sorted(members.items(), key=lambda kv: -len(kv[1])):
            if len(group) < AGGREGATION_COMPONENT_MIN:
                continue
            if any(p.page_type in ("synthesis", "comparison") for p in group):
                continue
            if len(issues) >= AGGREGATION_MAX_REPORT:
                break
            issues.append(WikiLintIssue(
                LINT_AGGREGATION_MISSING, "warning", kb_slug or min(p.slug for p in group),
                f"聚合缺位：{len(group)} 页的连通分量内没有任何 synthesis/comparison 聚合页，导航仅靠搜索",
            ))
        return issues

    async def _check_failed_ingest(self, kb_slug: str) -> list[WikiLintIssue]:
        """D1 失败生成履历：FAILED 履历 + 库内已有产出 → 可能混合代次。"""
        from novamind.features.knowledge_space.models.wiki import WikiIngestStatus
        from novamind.features.knowledge_space.repository.wiki_repository import (
            WikiIngestRecordRepository,
        )

        records = await WikiIngestRecordRepository(self.session).list_by_kb(
            self.kb_id, limit=FAILED_INGEST_SCAN_LIMIT
        )
        failed = [r for r in records if r.status == WikiIngestStatus.FAILED]
        if not failed:
            return []
        latest_err = (failed[0].error_message or "")[:80]
        return [WikiLintIssue(
            LINT_FAILED_INGEST, "warning", kb_slug,
            f"存在 {len(failed)} 条失败生成履历（最近：{latest_err}），KB 可能存在混合代次，建议增量重建",
        )]

    async def _check_manual_edit_consumed(self, pages: list[Any]) -> list[WikiLintIssue]:
        """E1 人工/Agent 修订被管道重生成合并：提示复核（合并更新已尽量保留，不阻断）。"""
        manual_map = await self.page_repo.max_manual_revision_versions(self.kb_id)
        issues: list[WikiLintIssue] = []
        for page in pages:
            manual_version = manual_map.get(page.id)
            if manual_version is None:
                continue
            if (page.last_edit_source or "") != "pipeline":
                continue
            if (page.version or 1) <= manual_version:
                continue
            issues.append(WikiLintIssue(
                LINT_MANUAL_EDIT_CONSUMED, "info", page.slug,
                f"人工/Agent 修订（v{manual_version}）已被管道重生成合并（当前 v{page.version}），请复核合并结果",
            ))
        return issues

    async def _check_stale_issues(self, kb_slug: str) -> list[WikiLintIssue]:
        """E3 台账积压：pending 问题登记超过 SLA 天数，聚合计数告警。"""
        from datetime import timedelta

        from novamind.features.knowledge_space.repository.wiki_issue_repository import (
            WikiIssueRepository,
        )
        from novamind.shared.utils.time_utils import now_china

        pending = await WikiIssueRepository(self.session).list_by_kb(
            self.kb_id, status="pending", limit=500
        )
        now = self._naive(now_china())
        threshold = now - timedelta(days=STALE_ISSUE_SLA_DAYS)
        aged = [i for i in pending if i.created_at and self._naive(i.created_at) < threshold]
        if not aged:
            return []
        return [WikiLintIssue(
            LINT_STALE_ISSUE, "warning", kb_slug,
            f"台账积压：{len(aged)} 条问题登记超过 {STALE_ISSUE_SLA_DAYS} 天未处理（最早 "
            f"{min(i.created_at for i in aged).strftime('%Y-%m-%d')}），问题闭环失效风险",
        )]

    async def _check_hot_stale(self, pages: list[Any], stale_slugs: set[str]) -> list[WikiLintIssue]:
        """F1 高频页过期：热度 top-N ∩ stale_content（20/80 法则的落地形态）。

        无热度数据（Redis 空/未配置 heat_top）时自动跳过——信号缺失不伪装成健康。
        """
        if not self.heat_top or not stale_slugs:
            return []
        try:
            hot_slugs = await self.heat_top(HEAT_TOP_LIMIT)
        except Exception as e:
            logger.warning("wiki 热度读取失败，跳过 hot_stale 检测", error=str(e))
            return []
        page_by_slug = {p.slug: p for p in pages}
        issues: list[WikiLintIssue] = []
        for slug in hot_slugs or []:
            page = page_by_slug.get(slug)
            if page is None or slug not in stale_slugs:
                continue
            issues.append(WikiLintIssue(
                LINT_HOT_STALE, "error", slug,
                "高频页面过期：该页处于访问热度前列且来源文档已更新，优先处理（20/80：高频页过期杀伤最大）",
            ))
        return issues

    @staticmethod
    def _health_score(pages: list[Any], issues: list[WikiLintIssue]) -> int:
        """HealthScore 0-100（对齐 WeKnora 扣分规则）"""
        score = 100
        n = len(pages)
        orphans = [i for i in issues if i.issue_type == LINT_ORPHAN_PAGE]
        broken = [i for i in issues if i.issue_type == LINT_BROKEN_LINK]
        empty = [i for i in issues if i.issue_type == LINT_EMPTY_CONTENT]

        if n:
            ratio = len(orphans) / n
            if ratio > HEALTH_ORPHAN_RATIO_SEVERE:
                score -= HEALTH_ORPHAN_SEVERE_PENALTY
            elif ratio > HEALTH_ORPHAN_RATIO_MILD:
                score -= HEALTH_ORPHAN_MILD_PENALTY
        score -= len(broken) * HEALTH_BROKEN_PENALTY_EACH
        if n and not any(p.out_links or p.in_links for p in pages):
            score -= HEALTH_NO_LINKS_PENALTY
        score -= len(empty) * HEALTH_EMPTY_PENALTY_EACH
        return max(0, min(100, score))

    @staticmethod
    def _summary(n_pages: int, issues: list[WikiLintIssue], score: int) -> str:
        """拼装「页数/健康分/错误警告数」的单行巡检摘要。"""
        if not n_pages:
            return "知识库暂无 Wiki 页面"
        errors = sum(1 for i in issues if i.severity == "error")
        warnings = sum(1 for i in issues if i.severity == "warning")
        return f"共 {n_pages} 页，健康分 {score}/100，{errors} 个错误、{warnings} 个警告"

    # ---------- 自动修复 ----------

    async def auto_fix(self) -> dict[str, Any]:
        """修复所有 auto_fixable 问题（对齐 WeKnora AutoFix），返回明细"""
        report = await self.run_lint()
        fixed = 0
        details: list[str] = []
        # 被软删页的 page_id：修完后 best-effort 清 ES 向量（与 retract 同根源：
        # 只删 DB 不删 wp-{page_id} 向量会让检索继续命中已删页）
        deleted_page_ids: list[str] = []

        for issue in report["issues"]:
            if not issue.auto_fixable:
                continue
            page = await self.page_repo.get_by_slug(self.kb_id, issue.slug)
            if page is None or page.is_deleted:
                continue

            if issue.issue_type in (LINT_BROKEN_LINK, LINT_CONTENT_DEAD_LINK):
                target = issue.target_slug
                # [[target]] → target；[[target|display]] → display（保文字去链接）
                content = (page.content or "").replace(f"[[{target}]]", target)
                content = re.sub(
                    r"\[\[" + re.escape(target) + r"\|([^\]]+)\]\]", r"\1", content,
                )
                if content != page.content:
                    await self.page_repo.update_auto_linked_content(page, content)
                    fixed += 1
                    details.append(f"{page.slug}: 剥除死链 [[{target}]]")

            elif issue.issue_type == LINT_EMPTY_CONTENT:
                if page.page_type != "index":
                    page.status = "archived"  # meta 写：归档而非删除
                    await self.session.flush()
                    fixed += 1
                    details.append(f"{page.slug}: 空页归档")

            elif issue.issue_type == LINT_STALE_REF:
                doc_id = self._doc_id_of(issue.target_slug) or self._doc_id_of(issue.description)
                remaining = [
                    r for r in (page.source_refs or [])
                    if self._doc_id_of(r) != doc_id
                ]
                if not remaining:
                    deleted_page_ids.append(page.id)
                    await self.page_repo.soft_delete_page(page)
                    fixed += 1
                    details.append(f"{page.slug}: 无剩余来源，页面删除")
                else:
                    page.source_refs = remaining
                    prefix = f"{doc_id}_" if doc_id is not None else ""
                    if prefix:
                        page.chunk_refs = [
                            r for r in (page.chunk_refs or []) if not str(r).startswith(prefix)
                        ]
                    await self.session.flush()
                    fixed += 1
                    details.append(f"{page.slug}: 剥除失效来源 {issue.target_slug}")

        # 修后重建全 KB 链接（对齐 WeKnora RebuildLinks）；事务边界：service 内 commit
        if fixed:
            await self.page_repo.rebuild_links(self.kb_id)
        await self.session.commit()

        # 被软删页的 ES 向量清理（best-effort，helper 内 warn 不抛）
        if deleted_page_ids:
            from novamind.features.knowledge_space.services.wiki_es_sync import (
                delete_pages_vectors,
            )

            await delete_pages_vectors(self.space_id, deleted_page_ids)
        return {"fixed": fixed, "details": details}
