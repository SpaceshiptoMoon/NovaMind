"""Wiki 质检 v2 全案例测试集：机械 lint 扩展 + 写入修复 + 覆盖率门禁。

对应 docs/knowledge-space/current/wiki-quality-checklist.md 的 26 项问题目录；
机器可读清单 wiki_quality_manifest.py 是覆盖门禁的数据源。每个检测正反两用例
（触发场景 + 相邻正常场景不误伤），防案例特例化漂移。
"""
import uuid
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from novamind.core.database.base import Base
from novamind.features.knowledge_space.exceptions import WikiPageVersionConflictError
from novamind.features.knowledge_space.models.document import Document
from novamind.features.knowledge_space.models.document_task import DocumentTask
from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBase
from novamind.features.knowledge_space.models.wiki import (
    WikiIngestRecord,
    WikiIngestStatus,
    WikiPage,
    WikiPageIssue,
    WikiPageRevision,
)
from novamind.features.knowledge_space.repository.wiki_repository import (
    WikiPageRepository,
)
from novamind.features.knowledge_space.services.wiki_lint_service import (
    WikiLintService,
)
from novamind.features.knowledge_space.services.wiki_page_service import WikiPageService
from sqlalchemy import BigInteger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

pytestmark = pytest.mark.unit

KB, SPACE = 11, 6


@compiles(BigInteger, "sqlite")
def _bigint_to_integer_on_sqlite(type_, compiler, **kw):
    return "INTEGER"


@pytest_asyncio.fixture
async def db():
    tables = [
        KnowledgeBase.__table__,
        Document.__table__,
        DocumentTask.__table__,
        WikiPage.__table__,
        WikiPageRevision.__table__,
        WikiPageIssue.__table__,
        WikiIngestRecord.__table__,
    ]
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=tables))
    Session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as session:
        yield session
    await engine.dispose()


# ---------- 造数工具 ----------

async def _page(
    db: AsyncSession,
    slug: str,
    *,
    title: str | None = None,
    content: str = "",
    page_type: str = "entity",
    status: str = "published",
    out_links: list[str] | None = None,
    in_links: list[str] | None = None,
    aliases: list[str] | None = None,
    source_refs: list[str] | None = None,
    updated_at: datetime | None = None,
    last_edit_source: str = "pipeline",
    version: int = 1,
) -> WikiPage:
    page = WikiPage(
        id=str(uuid.uuid4()), space_id=SPACE, kb_id=KB, slug=slug,
        title=title or slug, page_type=page_type, status=status,
        content=content, summary="s", aliases=aliases or [],
        source_refs=source_refs or [], chunk_refs=[],
        in_links=in_links or [], out_links=out_links or [],
        version=version, last_edit_source=last_edit_source,
    )
    if updated_at is not None:
        page.updated_at = updated_at
    db.add(page)
    await db.flush()
    return page


async def _doc(db: AsyncSession, doc_id: int, updated_at: datetime | None = None) -> Document:
    doc = Document(
        id=doc_id, kb_id=KB, space_id=SPACE, uploader_id=1,
        filename=f"doc{doc_id}.md", file_type="md", file_size=10,
        file_hash=f"h{doc_id}", storage={},
    )
    if updated_at is not None:
        doc.updated_at = updated_at
    db.add(doc)
    await db.flush()
    return doc


async def _revision(db: AsyncSession, page: WikiPage, version: int, edit_source: str) -> WikiPageRevision:
    rev = WikiPageRevision(
        page_id=page.id, kb_id=KB, version=version, slug=page.slug,
        title=page.title, page_type=page.page_type, status=page.status,
        content=page.content, summary=page.summary, aliases=page.aliases or [],
        edit_source=edit_source, editor_id=None,
    )
    db.add(rev)
    await db.flush()
    return rev


async def _issue(db: AsyncSession, slug: str, created_at: datetime, status: str = "pending") -> WikiPageIssue:
    issue = WikiPageIssue(
        space_id=SPACE, kb_id=KB, slug=slug, issue_type="other",
        description="d", status=status, reported_by="user:1",
    )
    if created_at is not None:
        issue.created_at = created_at
    db.add(issue)
    await db.flush()
    return issue


async def _record(
    db: AsyncSession, document_id: int, status: WikiIngestStatus,
    completed_at: datetime | None = None, error: str | None = None,
) -> WikiIngestRecord:
    rec = WikiIngestRecord(
        space_id=SPACE, kb_id=KB, document_id=document_id, status=status,
        completed_at=completed_at, error_message=error,
    )
    db.add(rec)
    await db.flush()
    return rec


async def _lint(db: AsyncSession, heat_top=None) -> dict:
    return await WikiLintService(db, kb_id=KB, space_id=SPACE, heat_top=heat_top).run_lint()


def _of(report: dict, issue_type: str) -> list:
    return [i for i in report["issues"] if i.issue_type == issue_type]


def _types(report: dict) -> set[str]:
    return {i.issue_type for i in report["issues"]}


# ---------- A. 链接与引用 ----------

@pytest.mark.asyncio
async def test_a1_column_dead_link_and_content_residual(db):
    """A1：列级断链与正文级残留各自检出，且同一目标不重复报。"""
    await _page(db, "entity/real", content="正文")
    await _page(db, "entity/p1", content="见 [[entity/ghost]] 与 [[entity/real]]", out_links=["entity/ghost"])
    # p2：out_links 干净但正文残留死链（人工编辑脱同步形态）
    await _page(db, "entity/p2", content="ref [[entity/ghost2]]", out_links=[])
    report = await _lint(db)
    broken = {i.target_slug for i in _of(report, "broken_link")}
    content_dead = {i.target_slug for i in _of(report, "content_dead_link")}
    assert "entity/ghost" in broken
    assert "entity/ghost2" in content_dead
    # entity/ghost 列级已报，正文级不重复
    assert "entity/ghost" not in content_dead
    assert "entity/real" not in broken and "entity/real" not in content_dead


@pytest.mark.asyncio
async def test_a1_autofix_strips_content_dead_link(db):
    """A1 autofix：正文级死链剥为纯文本（两种 wikilink 形态）。正文须超 50 字符避开 empty_content。"""
    filler = "这是一段用于凑足正文字符数的无害说明文字，确保质检不会误判为空页。" * 2
    await _page(db, "entity/p1", content=filler + "见 [[entity/ghost]] 与 [[entity/ghost|别名]]", out_links=[])
    report = await _lint(db)
    assert len(_of(report, "content_dead_link")) == 1  # 同 slug 去重
    result = await WikiLintService(db, kb_id=KB, space_id=SPACE).auto_fix()
    assert result["fixed"] == 1
    page = await WikiPageRepository(db).get_by_slug(KB, "entity/p1")
    assert "[[" not in (page.content or "")
    assert "entity/ghost" in page.content and "别名" in page.content
    assert page.status != "archived"  # 有正常正文不应被空页归档误伤


@pytest.mark.asyncio
async def test_a2_rename_residue_detected(db):
    """A2/D3：改名/重生成后的旧 slug 引用残留 → 正文级死链捕获。"""
    await _page(db, "entity/new-name", content="新页")
    await _page(db, "entity/other", content="引用 [[entity/old-name]] 的说明", out_links=[])
    report = await _lint(db)
    dead = {i.target_slug for i in _of(report, "content_dead_link")}
    assert "entity/old-name" in dead


@pytest.mark.asyncio
async def test_a4_unidirectional_detected(db):
    """A4：A→B 无回链且无公共邻居 → 单向引用。"""
    await _page(db, "entity/a", out_links=["entity/b"])
    await _page(db, "entity/b")
    report = await _lint(db)
    uni = {(i.slug, i.target_slug) for i in _of(report, "unidirectional_link")}
    assert ("entity/a", "entity/b") in uni


@pytest.mark.asyncio
async def test_a4_reciprocal_not_reported(db):
    """A4 反例：有回链不报（相邻正常场景不误伤）。"""
    await _page(db, "entity/a", out_links=["entity/b"])
    await _page(db, "entity/b", out_links=["entity/a"])
    report = await _lint(db)
    assert _of(report, "unidirectional_link") == []


@pytest.mark.asyncio
async def test_a6_alias_conflict_detected(db):
    """A6：两页共用别名 → 歧义告警。"""
    await _page(db, "entity/a", title="页面甲", aliases=["RAG"])
    await _page(db, "entity/b", title="页面乙", aliases=["RAG"])
    report = await _lint(db)
    conflicts = _of(report, "alias_conflict")
    assert len(conflicts) == 1 and "RAG" in conflicts[0].description


@pytest.mark.asyncio
async def test_a6_unique_alias_not_reported(db):
    """A6 反例：别名唯一不报。"""
    await _page(db, "entity/a", aliases=["RAG"])
    await _page(db, "entity/b", aliases=["检索增强"])
    report = await _lint(db)
    assert _of(report, "alias_conflict") == []


# ---------- B. 内容时效 ----------

T_NOV, T_DEC1, T_DEC2 = datetime(2026, 11, 1, 12, 0), datetime(2026, 12, 1, 12, 0), datetime(2026, 12, 2, 12, 0)


@pytest.mark.asyncio
async def test_b1_stale_content_detected(db):
    """B1：来源文档晚于页面更新 → 过期告警。"""
    await _doc(db, 101, updated_at=T_DEC2)
    await _page(db, "entity/p1", source_refs=["101|a.md"], updated_at=T_DEC1)
    report = await _lint(db)
    stale = {i.slug for i in _of(report, "stale_content")}
    assert "entity/p1" in stale


@pytest.mark.asyncio
async def test_b1_fresh_page_not_reported(db):
    """B1 反例：页面晚于来源更新不报。"""
    await _doc(db, 101, updated_at=T_NOV)
    await _page(db, "entity/p1", source_refs=["101|a.md"], updated_at=T_DEC1)
    report = await _lint(db)
    assert _of(report, "stale_content") == []


@pytest.mark.asyncio
async def test_b2_stale_ref_detected(db):
    """B2：来源文档已删 → stale_ref（既有行为回归锁定）。"""
    await _page(db, "entity/p1", source_refs=["999|deleted.md"])
    report = await _lint(db)
    assert any(i.target_slug == "999" for i in _of(report, "stale_ref"))


@pytest.mark.asyncio
async def test_b3_coverage_gap_detected(db):
    """B3：最近成功生成后更新且未被引用的文档 → 覆盖空洞。"""
    await _record(db, 200, WikiIngestStatus.DONE, completed_at=T_DEC1)
    await _doc(db, 201, updated_at=T_DEC2)   # 未被引用 → 空洞
    await _doc(db, 202, updated_at=T_DEC2)   # 被引用 → 不算
    await _page(db, "entity/p1", source_refs=["202|b.md"])
    report = await _lint(db)
    gaps = _of(report, "coverage_gap")
    assert len(gaps) == 1 and "201" in gaps[0].description


@pytest.mark.asyncio
async def test_b3_referenced_doc_not_reported(db):
    """B3 反例：已被引用的新文档不报。"""
    await _record(db, 200, WikiIngestStatus.DONE, completed_at=T_DEC1)
    await _doc(db, 201, updated_at=T_DEC2)
    await _page(db, "entity/p1", source_refs=["201|a.md"])
    report = await _lint(db)
    assert _of(report, "coverage_gap") == []


@pytest.mark.asyncio
async def test_b3_no_done_ingest_skipped(db):
    """B3 反例：从未成功生成整库起步阶段不算空洞。"""
    await _doc(db, 201, updated_at=T_DEC2)
    report = await _lint(db)
    assert _of(report, "coverage_gap") == []


# ---------- C. 图结构 ----------

@pytest.mark.asyncio
async def test_c1_orphan_detected(db):
    """C1：零互链页 → 孤儿告警（既有行为回归锁定）。"""
    await _page(db, "entity/lonely")
    await _page(db, "entity/linked", out_links=["entity/hub"], in_links=[])
    await _page(db, "entity/hub", in_links=["entity/linked"])
    report = await _lint(db)
    orphans = {i.slug for i in _of(report, "orphan_page")}
    assert "entity/lonely" in orphans and "entity/hub" not in orphans


@pytest.mark.asyncio
async def test_c2_hub_overload_detected(db):
    """C2：星型拓扑枢纽占边 100% → 枢纽过载。"""
    hub = await _page(db, "entity/hub", content="hub", out_links=[f"entity/n{i}" for i in range(20)])
    assert hub.version == 1
    for i in range(20):
        await _page(db, f"entity/n{i}")
    report = await _lint(db)
    hubs = {i.slug for i in _of(report, "hub_overload")}
    assert "entity/hub" in hubs


@pytest.mark.asyncio
async def test_c2_balanced_graph_not_reported(db):
    """C2 反例：均匀环形拓扑无过载。"""
    n = 12
    for i in range(n):
        nxt = f"entity/r{(i + 1) % n}"
        await _page(db, f"entity/r{i}", out_links=[nxt])
    report = await _lint(db)
    assert _of(report, "hub_overload") == []


@pytest.mark.asyncio
async def test_c2_small_kb_skipped(db):
    """C2 反例：页数低于门槛跳过检测。"""
    await _page(db, "entity/hub", out_links=[f"entity/n{i}" for i in range(6)])
    for i in range(6):
        await _page(db, f"entity/n{i}")
    report = await _lint(db)
    assert _of(report, "hub_overload") == []


async def _chain(db, n: int, extra_type_page: str | None = None):
    """构造 n 页链式分量（p_i → p_{i+1}），可选注入一个聚合页。"""
    for i in range(n):
        out = [f"entity/p{i + 1}"] if i < n - 1 else []
        ptype = "synthesis" if extra_type_page == f"entity/p{i}" else "entity"
        await _page(db, f"entity/p{i}", page_type=ptype, out_links=out)


@pytest.mark.asyncio
async def test_c3_aggregation_missing_detected(db):
    """C3：15 页分量全是 entity → 聚合缺位。"""
    await _chain(db, 15)
    report = await _lint(db)
    assert len(_of(report, "aggregation_missing")) == 1


@pytest.mark.asyncio
async def test_c3_component_with_synthesis_not_reported(db):
    """C3 反例：分量内有 synthesis 聚合页不报。"""
    await _chain(db, 15, extra_type_page="entity/p3")
    report = await _lint(db)
    assert _of(report, "aggregation_missing") == []


@pytest.mark.asyncio
async def test_c4_self_link_detected(db):
    """C4：自链 → broken_link 自指分支（既有行为回归锁定）。"""
    await _page(db, "entity/a", out_links=["entity/a"])
    report = await _lint(db)
    self_links = [i for i in _of(report, "broken_link") if i.target_slug == "entity/a"]
    assert self_links and "自指" in self_links[0].description


# ---------- D. 生成过程 ----------

@pytest.mark.asyncio
async def test_d1_failed_ingest_detected(db):
    """D1：存在失败履历 → 混合代次告警。"""
    await _record(db, 300, WikiIngestStatus.FAILED, error="LLM 调用失败: 模型或接口路径不存在")
    await _page(db, "entity/p1")
    report = await _lint(db)
    failed = _of(report, "failed_ingest")
    assert len(failed) == 1 and "1 条失败生成履历" in failed[0].description


@pytest.mark.asyncio
async def test_d1_no_failed_records_not_reported(db):
    """D1 反例：全部成功不报。"""
    await _record(db, 300, WikiIngestStatus.DONE, completed_at=T_DEC1)
    await _page(db, "entity/p1")
    report = await _lint(db)
    assert _of(report, "failed_ingest") == []


# ---------- E. 人机协作 ----------

@pytest.mark.asyncio
async def test_e1_manual_edit_consumed_detected(db):
    """E1：人工修订版本之后管道又写过 → 提示复核。"""
    page = await _page(db, "entity/p1", version=3, last_edit_source="pipeline")
    await _revision(db, page, version=2, edit_source="user")
    report = await _lint(db)
    consumed = {i.slug for i in _of(report, "manual_edit_consumed")}
    assert "entity/p1" in consumed


@pytest.mark.asyncio
async def test_e1_current_manual_edit_not_reported(db):
    """E1 反例：当前版本就是人工编辑不报。"""
    page = await _page(db, "entity/p1", version=3, last_edit_source="user")
    await _revision(db, page, version=2, edit_source="user")
    report = await _lint(db)
    assert _of(report, "manual_edit_consumed") == []


@pytest.mark.asyncio
async def test_e2_optimistic_lock_conflict(db):
    """E2：乐观锁版本不符 → 冲突异常（既有行为回归锁定）。"""
    page = await _page(db, "entity/p1", version=3)
    repo = WikiPageRepository(db)
    with pytest.raises(WikiPageVersionConflictError):
        await repo.update_page_with_lock(page, content="x", expected_version=99)


@pytest.mark.asyncio
async def test_e3_stale_issue_detected(db):
    """E3：pending 问题超 SLA → 台账积压告警。"""
    # 相对 now 取「SLA 外」时刻：硬编码日期与 now() 比较会随墙钟漂移
    await _issue(db, "entity/p1", created_at=datetime.now() - timedelta(days=30))
    report = await _lint(db)
    stale = _of(report, "stale_issue")
    assert len(stale) == 1 and "1 条问题登记超过 7 天" in stale[0].description


@pytest.mark.asyncio
async def test_e3_fresh_issue_not_reported(db):
    """E3 反例：新登记不报。"""
    # 相对 now 取「SLA 内」时刻：硬编码「7 天前」会在 SLA 边界自然过期成
    # 假失败（2026-12-23 实证：12-16 08:00 + 7 天恰在当日 08:00 过阈）
    await _issue(db, "entity/p1", created_at=datetime.now() - timedelta(days=1))
    report = await _lint(db)
    assert _of(report, "stale_issue") == []


# ---------- F. 信号回路 ----------

@pytest.mark.asyncio
async def test_f1_hot_stale_detected(db):
    """F1：热度 top ∩ 过期页 → 高优先告警（error 级）。"""
    await _doc(db, 101, updated_at=T_DEC2)
    await _page(db, "entity/hot", source_refs=["101|a.md"], updated_at=T_DEC1)

    async def heat_top(limit: int) -> list[str]:
        return ["entity/hot"]

    report = await _lint(db, heat_top=heat_top)
    hot = _of(report, "hot_stale")
    assert len(hot) == 1 and hot[0].severity == "error" and hot[0].slug == "entity/hot"


@pytest.mark.asyncio
async def test_f1_no_heat_data_skipped(db):
    """F1 反例：无热度数据（信号缺失）不产生误报。"""
    await _doc(db, 101, updated_at=T_DEC2)
    await _page(db, "entity/hot", source_refs=["101|a.md"], updated_at=T_DEC1)

    async def heat_top(limit: int) -> list[str]:
        return []

    report = await _lint(db, heat_top=heat_top)
    assert _of(report, "hot_stale") == []


@pytest.mark.asyncio
async def test_f2_freshness_helper_returns_latest_source(db):
    """F2：新鲜度 helper 返回来源文档最新更新时间；无来源返回 None。"""
    from novamind.features.knowledge_space.services.wiki_query_service import WikiQueryService

    await _doc(db, 101, updated_at=T_DEC1)
    await _doc(db, 102, updated_at=T_DEC2)
    page = await _page(db, "entity/p1", source_refs=["101|a.md", "102|b.md"])
    result = await WikiQueryService(db).get_page_freshness(page)
    assert result is not None and result.replace(tzinfo=None) == T_DEC2
    empty = await _page(db, "entity/p2", source_refs=[])
    assert await WikiQueryService(db).get_page_freshness(empty) is None


@pytest.mark.asyncio
async def test_expansion_checks_capped(db):
    """F4：展开型检测（A4）封顶 50 条，防大库噪音淹没。"""
    await _page(db, "entity/common", content="common")
    for i in range(60):
        await _page(db, f"entity/l{i}", out_links=["entity/common"])
    report = await _lint(db)
    assert len(_of(report, "unidirectional_link")) == 50


# ---------- 写入修复回归 ----------

@pytest.mark.asyncio
async def test_manual_edit_reparses_links(db):
    """修复回归：人工编辑改 [[链接]] 后 out_links/in_links 双向对齐（此前脱同步）。"""
    a = await _page(db, "entity/a", out_links=["entity/b"])
    await _page(db, "entity/b", in_links=["entity/a"])
    await _page(db, "entity/c")
    repo = WikiPageRepository(db)
    await repo.update_page_with_lock(
        a, content="改指 [[entity/c]]", expected_version=a.version,
    )
    assert a.out_links == ["entity/c"]
    b = await repo.get_by_slug(KB, "entity/b")
    c = await repo.get_by_slug(KB, "entity/c")
    assert b.in_links == [] and c.in_links == ["entity/a"]


@pytest.mark.asyncio
async def test_create_page_parses_links(db):
    """修复回归：新建页正文里的 [[链接]] 进链接簿记（此前恒空）。"""
    await _page(db, "entity/b")
    service = WikiPageService(db)
    page = await service.create_page(
        space_id=SPACE, kb_id=KB, slug_raw="entity/new",
        title="新页", content="见 [[entity/b]]", summary=None,
        page_type="entity", aliases=None, category_path=None, user_id=1,
    )
    assert page.out_links == ["entity/b"]


# ---------- 覆盖率门禁 ----------

def test_catalog_coverage_full():
    """门禁：26 项问题目录齐备，每项有防护或检测，检测引用的常量真实存在，用例不缺位。"""
    from novamind.features.knowledge_space.services import wiki_lint_service

    from tests.features.knowledge_space.wiki_quality_manifest import (
        CATALOG,
        LINT_TYPE_CONSTANTS,
    )

    expected = {f"{c}{i}" for c, n in (("A", 6), ("B", 4), ("C", 4), ("D", 4), ("E", 4), ("F", 4)) for i in range(1, n + 1)}
    assert set(CATALOG) == expected, f"目录不齐：缺 {expected - set(CATALOG)}，多 {set(CATALOG) - expected}"

    for pid, entry in CATALOG.items():
        assert entry["title"] and entry["category"], f"{pid} 元数据缺失"
        assert entry["guard"] or entry["detection"], f"{pid} 既无防护也无检测"
        if not entry["tests"] and entry.get("exempt"):
            continue
        assert entry["tests"], f"{pid} 缺锁定用例"
        for part in entry["detection"].split(" + "):
            part = part.strip()
            if not part.startswith("lint:"):
                continue
            lint_type = part[5:]
            const_name = LINT_TYPE_CONSTANTS.get(lint_type)
            assert const_name, f"{pid} 的检测 {lint_type} 未登记常量映射"
            assert const_name.startswith("SEMANTIC") or hasattr(wiki_lint_service, const_name), (
                f"{pid} 引用的常量 {const_name} 不存在于 lint 服务"
            )
            if not const_name.startswith("SEMANTIC"):
                assert getattr(wiki_lint_service, const_name) == lint_type, f"{pid} 常量 {const_name} 值错位"


def test_all_v2_types_registered_in_issue_whitelist():
    """门禁：v2 全部类型进入问题登记白名单（create_issue 可人工登记同类问题）。"""
    from novamind.features.knowledge_space.services.wiki_lint_service import (
        LINT_AGGREGATION_MISSING,
        LINT_ALIAS_CONFLICT,
        LINT_CONTENT_DEAD_LINK,
        LINT_COVERAGE_GAP,
        LINT_FAILED_INGEST,
        LINT_HOT_STALE,
        LINT_HUB_OVERLOAD,
        LINT_ISSUE_TYPES,
        LINT_MANUAL_EDIT_CONSUMED,
        LINT_STALE_CONTENT,
        LINT_STALE_ISSUE,
        LINT_UNIDIRECTIONAL_LINK,
    )

    for const in (
        LINT_CONTENT_DEAD_LINK, LINT_UNIDIRECTIONAL_LINK, LINT_ALIAS_CONFLICT,
        LINT_STALE_CONTENT, LINT_COVERAGE_GAP, LINT_HUB_OVERLOAD,
        LINT_AGGREGATION_MISSING, LINT_FAILED_INGEST, LINT_MANUAL_EDIT_CONSUMED,
        LINT_STALE_ISSUE, LINT_HOT_STALE,
    ):
        assert const in LINT_ISSUE_TYPES
