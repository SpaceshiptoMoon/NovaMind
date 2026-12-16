"""Wiki 语义质量检查（抽样 + LLM 判定）：覆盖机械 lint 不可达的四类问题。

对应问题清单（docs/knowledge-space/current/wiki-quality-checklist.md）：
- semantic_drift  (A3) 链接语义漂移：入链页引用句与目标页当前内容是否仍然相符
- weak_grounding  (D2) 接地复核：页面关键声明是否超出引用材料的支撑范围
- fact_conflict   (B4) 跨页事实冲突：共享实体的页面间取值矛盾
- type_mismatch   (D4) 分类漂移：page_type 与内容特征不符

设计约束：抽样按互链热度加权（top-N），LLM 调用串行且总量封顶；单次判定失败
跳过该项不阻断（质检是诊断不是门禁）；判定为 warning 级、auto_fixable=False，
人工/Agent 走既有问题闭环处理。
"""
import asyncio
import re
from typing import Any

from novamind.core.middleware.structured_logging import get_logger
from novamind.features.knowledge_space.repository.wiki_repository import WikiPageRepository
from novamind.shared.prompts.prompt_manager import PromptManager
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

# 抽样页数上限（按互链热度取前 N；同时约束每类检测的 LLM 调用总量）
DEFAULT_SAMPLE_LIMIT = 8
# 送入 prompt 的正文/引用句截断（字符）——判定不需要全文细节
MAX_CHARS_PER_PAGE_IN_PROMPT = 2000
MAX_CHARS_PER_CITATION = 600

_SEMANTIC_ISSUE_TYPES = {"semantic_drift", "weak_grounding", "fact_conflict", "type_mismatch"}


class WikiSemanticLintService:
    """Wiki 语义质检（每请求一实例，绑定调用方 session 与 LLM 客户端）"""

    def __init__(
        self,
        session: AsyncSession,
        *,
        kb_id: int,
        space_id: int,
        llm_client: Any,
        sample_limit: int = DEFAULT_SAMPLE_LIMIT,
    ):
        """依赖注入：session + LLM 客户端（KB 配置的模型，缺省回用户默认）。"""
        self.session = session
        self.kb_id = kb_id
        self.space_id = space_id
        self.llm = llm_client
        self.sample_limit = max(1, sample_limit)
        self.page_repo = WikiPageRepository(session)

    async def run(self) -> dict[str, Any]:
        """执行全部语义检测，返回 {issues, sampled, summary}。

        页面为空或 LLM 未配置时返回空结果（不伪装成健康，summary 说明原因）。
        """
        pages = [
            p for p in await self.page_repo.all_live_pages(self.kb_id)
            if p.status != "archived"
        ]
        if not pages:
            return {"issues": [], "sampled": 0, "summary": "知识库暂无 Wiki 页面"}
        if self.llm is None:
            return {"issues": [], "sampled": 0, "summary": "LLM 未配置，语义检测跳过"}

        # 抽样：互链热度降序取前 N（20/80——高频页的语义问题杀伤最大）
        pages.sort(key=lambda p: len(p.in_links or []) + len(p.out_links or []), reverse=True)
        sample = pages[: self.sample_limit]
        issues: list[dict[str, Any]] = []

        issues.extend(await self._check_semantic_drift(sample, pages))
        issues.extend(await self._check_weak_grounding(sample))
        issues.extend(await self._check_fact_conflicts(sample, pages))
        issues.extend(await self._check_type_mismatch(sample))

        summary = f"语义抽样 {len(sample)} 页，检出 {len(issues)} 项语义问题"
        return {"issues": issues, "sampled": len(sample), "summary": summary}

    # ---------- 检测项 ----------

    async def _check_semantic_drift(self, sample: list[Any], pages: list[Any]) -> list[dict[str, Any]]:
        """A3：入链页的引用句 vs 目标页当前内容——句子级 LLM 相符性判定。"""
        page_by_slug = {p.slug: p for p in pages}
        findings: list[dict[str, Any]] = []
        for target in sample:
            citations: list[tuple[str, str]] = []
            for page in pages:
                if page.slug == target.slug:
                    continue
                if target.slug not in (page.out_links or []):
                    continue
                for para in re.split(r"\n\s*\n", page.content or ""):
                    if f"[[{target.slug}" in para or target.title and target.title in para:
                        citations.append((page.slug, para.strip()[:MAX_CHARS_PER_CITATION]))
            if not citations:
                continue
            citations = citations[:5]
            citations_xml = "\n".join(
                f'<citation source="{slug}">{text}</citation>' for slug, text in citations
            )
            prompt = PromptManager.format_prompt(
                "wiki_semantic_drift_user",
                target_title=target.title,
                target_content=(target.content or "")[:MAX_CHARS_PER_PAGE_IN_PROMPT],
                citations_xml=citations_xml,
            )
            raw = await self._call_llm_json(prompt)
            for verdict in (raw or {}).get("verdicts") or []:
                if not isinstance(verdict, dict) or not verdict.get("drifted"):
                    continue
                findings.append({
                    "slug": str(verdict.get("source") or (citations[0][0] if citations else "")),
                    "issue_type": "semantic_drift",
                    "severity": "warning",
                    "description": f"链接语义漂移：对「{target.title}」的引用描述已与目标页当前内容不符——{verdict.get('reason', '')}"[:300],
                    "target_slug": target.slug,
                    "auto_fixable": False,
                })
        return findings

    async def _check_weak_grounding(self, sample: list[Any]) -> list[dict[str, Any]]:
        """D2：页面关键声明是否超出引用材料（source_refs/chunk_refs 证据面）支撑。"""
        findings: list[dict[str, Any]] = []
        for page in sample:
            prompt = PromptManager.format_prompt(
                "wiki_semantic_grounding_user",
                page_title=page.title,
                page_content=(page.content or "")[:MAX_CHARS_PER_PAGE_IN_PROMPT],
                source_refs=", ".join((page.source_refs or [])[:10]) or "（无）",
            )
            raw = await self._call_llm_json(prompt)
            if raw and raw.get("grounded") is False:
                claims = "；".join(str(c) for c in (raw.get("uncovered_claims") or [])[:3])
                findings.append({
                    "slug": page.slug,
                    "issue_type": "weak_grounding",
                    "severity": "warning",
                    "description": f"接地存疑：以下关键声明缺乏来源材料支撑——{claims}"[:300],
                    "target_slug": "",
                    "auto_fixable": False,
                })
        return findings

    async def _check_fact_conflicts(self, sample: list[Any], pages: list[Any]) -> list[dict[str, Any]]:
        """B4：共享标题/别名实体的页面间事实比对。"""
        page_by = {p.slug: p for p in pages}
        surface_map: dict[str, list[str]] = {}
        for p in pages:
            for surface in (p.title, *(p.aliases or [])):
                name = str(surface or "").strip()
                if len(name) >= 2:
                    surface_map.setdefault(name, []).append(p.slug)
        checked: set[frozenset] = set()
        findings: list[dict[str, Any]] = []
        comparisons = 0
        for surface, slugs_all in sorted(surface_map.items()):
            slugs = sorted(set(slugs_all))
            for i in range(len(slugs) - 1):
                pair = frozenset({slugs[i], slugs[i + 1]})
                if pair in checked:
                    continue
                checked.add(pair)
                if comparisons >= self.sample_limit:
                    break  # LLM 调用总量封顶
                pa, pb = page_by.get(slugs[i]), page_by.get(slugs[i + 1])
                if pa is None or pb is None:
                    continue
                comparisons += 1
                prompt = PromptManager.format_prompt(
                    "wiki_semantic_facts_user",
                    entity=surface,
                    page_a_title=pa.title,
                    page_a_content=(pa.content or "")[:1200],
                    page_b_title=pb.title,
                    page_b_content=(pb.content or "")[:1200],
                )
                raw = await self._call_llm_json(prompt)
                if raw and raw.get("conflict"):
                    findings.append({
                        "slug": slugs[i],
                        "issue_type": "fact_conflict",
                        "severity": "warning",
                        "description": (
                            f"跨页事实冲突（实体「{surface}」）：{raw.get('claim', '')}"
                            f"——对比页 {slugs[i + 1]}"
                        )[:300],
                        "target_slug": slugs[i + 1],
                        "auto_fixable": False,
                    })
        return findings

    async def _check_type_mismatch(self, sample: list[Any]) -> list[dict[str, Any]]:
        """D4：page_type 与内容特征的一致性判定。"""
        findings: list[dict[str, Any]] = []
        for page in sample:
            prompt = PromptManager.format_prompt(
                "wiki_semantic_type_user",
                page_title=page.title,
                page_type=page.page_type,
                page_content=(page.content or "")[:MAX_CHARS_PER_PAGE_IN_PROMPT],
            )
            raw = await self._call_llm_json(prompt)
            if raw and raw.get("matches") is False:
                suggested = str(raw.get("suggested_type") or "")
                findings.append({
                    "slug": page.slug,
                    "issue_type": "type_mismatch",
                    "severity": "warning",
                    "description": f"分类存疑：标注为 {page.page_type}，内容特征更接近 {suggested or '其他类型'}——{raw.get('reason', '')}"[:300],
                    "target_slug": suggested,
                    "auto_fixable": False,
                })
        return findings

    # ---------- 工具 ----------

    async def _call_llm_json(self, prompt: str) -> dict | None:
        """JSON mode 调用（单次，不重试——语义质检是诊断不是门禁，失败跳过）。"""
        try:
            async with asyncio.Semaphore(2):
                response = await self.llm.generate_text(
                    prompt=prompt,
                    max_tokens=1024,
                    temperature=0.0,
                    response_format={"type": "json_object"},
                )
        except Exception as e:
            logger.warning("语义 lint LLM 调用失败（跳过该项）", kb_id=self.kb_id, error=str(e))
            return None
        if not response or not response.strip():
            return None
        from novamind.shared.utils.llm_response import extract_json_obj

        parsed = extract_json_obj(response)
        return parsed if isinstance(parsed, dict) else None
