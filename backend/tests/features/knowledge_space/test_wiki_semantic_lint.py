"""语义质检测试集（A3/B4/D2/D4）：mock LLM 判定，正反两用例 + 跳过语义。"""
import uuid
from datetime import datetime

import pytest
import pytest_asyncio
from novamind.core.database.base import Base
from novamind.features.knowledge_space.models.document import Document
from novamind.features.knowledge_space.models.document_task import DocumentTask
from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBase
from novamind.features.knowledge_space.models.wiki import WikiPage
from novamind.features.knowledge_space.services.wiki_semantic_lint import (
    WikiSemanticLintService,
)
from sqlalchemy import BigInteger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

pytestmark = pytest.mark.unit

KB, SPACE = 11, 6

T_DEC1 = datetime(2026, 12, 1, 12, 0)


@compiles(BigInteger, "sqlite")
def _bigint_to_integer_on_sqlite(type_, compiler, **kw):
    return "INTEGER"


class FakeLLM:
    """逐次返回预置响应的 LLM 桩（记录调用供断言）"""

    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.calls: list[dict] = []

    async def generate_text(self, **kwargs) -> str:
        self.calls.append(kwargs)
        return self.responses.pop(0) if self.responses else "{}"


@pytest_asyncio.fixture
async def db():
    tables = [
        KnowledgeBase.__table__,
        Document.__table__,
        DocumentTask.__table__,
        WikiPage.__table__,
    ]
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=tables))
    Session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as session:
        yield session
    await engine.dispose()


async def _page(db: AsyncSession, slug: str, *, content: str = "正文", in_links: list[str] | None = None,
                out_links: list[str] | None = None, aliases: list[str] | None = None,
                title: str | None = None, page_type: str = "entity") -> WikiPage:
    page = WikiPage(
        id=str(uuid.uuid4()), space_id=SPACE, kb_id=KB, slug=slug,
        title=title or slug, page_type=page_type, status="published",
        content=content, summary="s", aliases=aliases or [],
        source_refs=[], chunk_refs=[], in_links=in_links or [],
        out_links=out_links or [], version=1, last_edit_source="pipeline",
    )
    page.updated_at = T_DEC1
    db.add(page)
    await db.flush()
    return page


def _of(report: dict, issue_type: str) -> list[dict]:
    return [i for i in report["issues"] if i["issue_type"] == issue_type]


# ---------- A3 语义漂移 ----------

@pytest.mark.asyncio
async def test_semantic_drift_detected(db):
    """A3：LLM 判引用句已漂移 → semantic_drift。"""
    await _page(db, "entity/target", content="目标页：当前采用 v2 架构", in_links=["entity/src"])
    await _page(db, "entity/src", content="参见 [[entity/target|目标]]，它采用 v1 架构。", out_links=["entity/target"])
    llm = FakeLLM(['{"verdicts": [{"source": "entity/src", "drifted": true, "reason": "版本不一致"}]}'])
    report = await WikiSemanticLintService(db, kb_id=KB, space_id=SPACE, llm_client=llm).run()
    drift = _of(report, "semantic_drift")
    assert len(drift) == 1 and drift[0]["target_slug"] == "entity/target"
    assert any("wiki consistency auditor" in c["prompt"] for c in llm.calls)


@pytest.mark.asyncio
async def test_semantic_consistent_not_reported(db):
    """A3 反例：引用一致不报（不误伤）。"""
    await _page(db, "entity/target", content="目标页：当前采用 v2 架构", in_links=["entity/src"])
    await _page(db, "entity/src", content="参见 [[entity/target|目标]]。", out_links=["entity/target"])
    llm = FakeLLM(['{"verdicts": [{"source": "entity/src", "drifted": false, "reason": ""}]}'])
    report = await WikiSemanticLintService(db, kb_id=KB, space_id=SPACE, llm_client=llm).run()
    assert _of(report, "semantic_drift") == []


# ---------- D2 接地复核 ----------

@pytest.mark.asyncio
async def test_semantic_weak_grounding_detected(db):
    """D2：LLM 判关键声明无支撑 → weak_grounding。"""
    await _page(db, "entity/p1", content="该组件端口固定为 99987。", in_links=["entity/x"])
    llm = FakeLLM(['{"grounded": false, "uncovered_claims": ["端口固定为 99987"]}'])
    report = await WikiSemanticLintService(db, kb_id=KB, space_id=SPACE, llm_client=llm).run()
    assert len(_of(report, "weak_grounding")) == 1


@pytest.mark.asyncio
async def test_semantic_grounded_not_reported(db):
    """D2 反例：接地正常不报。"""
    await _page(db, "entity/p1", content="正文", in_links=["entity/x"])
    llm = FakeLLM(['{"grounded": true, "uncovered_claims": []}'])
    report = await WikiSemanticLintService(db, kb_id=KB, space_id=SPACE, llm_client=llm).run()
    assert _of(report, "weak_grounding") == []


# ---------- B4 事实冲突 ----------

@pytest.mark.asyncio
async def test_semantic_fact_conflict_detected(db):
    """B4：共享别名两页取值矛盾 → fact_conflict。"""
    await _page(db, "entity/rag-a", title="RAG 检索", aliases=["RAG"], content="RAG 默认 top-k 为 8。",
                in_links=["entity/x"])
    await _page(db, "entity/rag-b", title="RAG 引擎", aliases=["RAG"], content="RAG 默认 top-k 为 5。",
                in_links=["entity/y"])
    # 调用次序：grounding 先于 facts（drift 无引用句不调用），前两个响应是 filler
    llm = FakeLLM(['{}', '{}', '{"conflict": true, "claim": "top-k 取值 8 与 5 矛盾"}'])
    report = await WikiSemanticLintService(db, kb_id=KB, space_id=SPACE, llm_client=llm).run()
    conflict = _of(report, "fact_conflict")
    assert len(conflict) == 1 and conflict[0]["target_slug"] == "entity/rag-b"


# ---------- D4 分类漂移 ----------

@pytest.mark.asyncio
async def test_semantic_type_mismatch_detected(db):
    """D4：LLM 判类型不符 → type_mismatch。"""
    await _page(db, "concept/thing", page_type="entity", content="这是一套抽象方法论……", in_links=["entity/x"])
    # 调用次序：grounding 先于 type，首个响应是 filler
    llm = FakeLLM(['{}', '{"matches": false, "suggested_type": "concept", "reason": "抽象方法非实体"}'])
    report = await WikiSemanticLintService(db, kb_id=KB, space_id=SPACE, llm_client=llm).run()
    mismatch = _of(report, "type_mismatch")
    assert len(mismatch) == 1 and mismatch[0]["slug"] == "concept/thing"


# ---------- 跳过语义 ----------

@pytest.mark.asyncio
async def test_semantic_no_llm_skips_openly(db):
    """LLM 未配置：显式跳过（不伪装成健康），零 issue。"""
    await _page(db, "entity/p1", in_links=["entity/x"])
    report = await WikiSemanticLintService(db, kb_id=KB, space_id=SPACE, llm_client=None).run()
    assert report["issues"] == [] and report["sampled"] == 0
    assert "跳过" in report["summary"]


@pytest.mark.asyncio
async def test_semantic_empty_kb(db):
    """空库：零抽样零问题。"""
    report = await WikiSemanticLintService(
        db, kb_id=KB, space_id=SPACE, llm_client=FakeLLM([]),
    ).run()
    assert report["issues"] == [] and report["sampled"] == 0


@pytest.mark.asyncio
async def test_semantic_llm_failure_skips_item(db):
    """LLM 调用异常：该项跳过不阻断其余检测（质检是诊断不是门禁）。"""
    await _page(db, "entity/p1", in_links=["entity/x"])

    class BoomLLM:
        async def generate_text(self, **kwargs):
            raise RuntimeError("LLM down")

    report = await WikiSemanticLintService(
        db, kb_id=KB, space_id=SPACE, llm_client=BoomLLM(),
    ).run()
    assert report["issues"] == []
