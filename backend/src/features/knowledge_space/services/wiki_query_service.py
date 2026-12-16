"""Wiki 读侧查询服务：页面列表/详情/搜索/索引/统计/生成状态/来源证据/版本历史的读编排，路由层只保留参数解析与鉴权。"""
from __future__ import annotations

from novamind.features.knowledge_space.exceptions import (
    KnowledgeBaseNotFoundError,
    WikiPageNotFoundError,
)
from novamind.features.knowledge_space.models.wiki import (
    WikiIngestStatus,
    WikiPage,
    WikiPageStatus,
)
from novamind.features.knowledge_space.repository.document_repository import (
    DocumentRepository,
)
from novamind.features.knowledge_space.repository.wiki_repository import (
    WikiIngestRecordRepository,
    WikiPageRepository,
)
from novamind.features.knowledge_space.schemas.wiki_schema import (
    WikiIndexGroup,
    WikiPageListItem,
)
from sqlalchemy.ext.asyncio import AsyncSession

_STATUS_NAMES = {
    WikiIngestStatus.PENDING: "pending",
    WikiIngestStatus.RUNNING: "running",
    WikiIngestStatus.DONE: "done",
    WikiIngestStatus.FAILED: "failed",
    WikiIngestStatus.CANCELLED: "cancelled",
}


def _to_list_item(page: WikiPage) -> WikiPageListItem:
    """把页面 ORM 行投影为列表项 Schema（不含正文）。"""
    return WikiPageListItem(
        id=page.id, slug=page.slug, title=page.title,
        page_type=page.page_type, status=page.status,
        summary=page.summary or "", aliases=page.aliases or [],
        category_path=page.category_path or [],
        in_links=page.in_links or [], out_links=page.out_links or [],
        version=page.version, last_edit_source=page.last_edit_source or "",
        updated_at=page.updated_at,
    )


async def get_kb_or_fail(db: AsyncSession, kb_id: int, space_id: int):
    """校验 KB 归属（存在 + 属于该空间 + 未删），失败抛 KnowledgeBaseNotFoundError。

    Args:
        db: 数据库会话。
        kb_id: 知识库 ID。
        space_id: 归属空间 ID。

    Returns:
        通过校验的知识库实例。
    """
    from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBaseStatus
    from novamind.features.knowledge_space.repository.knowledge_base_repository import (
        KnowledgeBaseRepository,
    )

    kb = await KnowledgeBaseRepository(db).get_by_id(kb_id)
    if not kb or kb.space_id != space_id or kb.status == KnowledgeBaseStatus.DELETED:
        raise KnowledgeBaseNotFoundError(kb_id)
    return kb


def status_name(status: WikiIngestStatus) -> str:
    """生成状态枚举转小写状态名，未知值回退 unknown。

    Args:
        status: WikiIngestStatus 枚举值。

    Returns:
        pending/running/done/failed/cancelled 之一。
    """
    return _STATUS_NAMES.get(status, "unknown")


class WikiQueryService:
    """Wiki 读域服务（每请求一实例，绑定调用方 session）。"""

    def __init__(self, db: AsyncSession):
        """每请求一实例：绑定调用方 session 并持有页面与履历仓储。"""
        self.db = db
        self.repo = WikiPageRepository(db)
        self.record_repo = WikiIngestRecordRepository(db)

    async def list_pages(
        self,
        *,
        kb_id: int,
        page: int,
        page_size: int,
        page_type: str | None,
        status: str | None,
        category: str | None,
        q: str | None,
    ):
        """分页列出页面（支持类型/状态/目录/关键词过滤），返回（列表项，总数）。

        Args:
            kb_id: 知识库 ID。
            page: 页码（1-based）。
            page_size: 每页条数。
            page_type: 可选类型过滤，None 表示不过滤。
            status: 可选状态过滤，None 表示不过滤。
            category: 可选目录标签过滤，命中 category_path 任一标签。
            q: 可选关键词，匹配标题/slug/摘要，None 表示不过滤。

        Returns:
            (列表项数组, 总数) 二元组。
        """
        pages, total = await self.repo.list_pages(
            kb_id, page_type=page_type, status=status, category_label=category,
            query=q, page=page, page_size=page_size,
        )
        return [_to_list_item(p) for p in pages], total

    async def get_page(self, *, kb_id: int, slug: str):
        """按 slug 取存活页面，不存在抛 WikiPageNotFoundError。

        Args:
            kb_id: 知识库 ID。
            slug: 页面 slug。

        Returns:
            页面 ORM 实例。
        """
        page = await self.repo.get_by_slug(kb_id, slug)
        if not page:
            raise WikiPageNotFoundError(slug)
        return page

    async def get_page_freshness(self, page: WikiPage) -> "datetime | None":
        """F2 新鲜度信号：来源文档最近一次更新时间（无存活来源文档返回 None）。

        晚于 page.updated_at 即「页面可能过期」，展示层据此提示。
        """
        from datetime import datetime  # noqa: F401  (类型标注用)

        doc_ids = [int(d) for d in page.source_document_ids() if str(d).isdigit()]
        if not doc_ids:
            return None
        docs = await DocumentRepository(self.db).get_by_ids(doc_ids)
        stamps = [d.updated_at for d in docs if d is not None and d.updated_at is not None]
        return max(stamps) if stamps else None

    async def search_pages(self, *, kb_id: int, q: str, limit: int):
        """按关键词搜索页面（标题/slug/摘要/正文加权排序）。

        Args:
            kb_id: 知识库 ID。
            q: 搜索关键词，空白词返回空列表。
            limit: 返回条数上限（内部截断到 50）。

        Returns:
            带 rank 与 snippet 的搜索结果字典列表。
        """
        return await self.repo.search_pages_ranked(kb_id, q, limit=limit)

    async def get_index(self, *, kb_id: int, per_page: int):
        """索引页组装：五类分组 + 生成状态 + index intro。

        Args:
            kb_id: 知识库 ID。
            per_page: 每组条数上限。

        Returns:
            (分组列表, 是否生成中, index intro 文本) 三元组。
        """
        groups: list[WikiIndexGroup] = []
        # 五类全组：synthesis/comparison 仅 Agent 创建，此前未入侧栏导致读者不可见
        for page_type in ("entity", "concept", "summary", "synthesis", "comparison"):
            items, total = await self.repo.list_pages(
                kb_id, page_type=page_type, status=WikiPageStatus.PUBLISHED,
                page=1, page_size=per_page,
            )
            groups.append(WikiIndexGroup(
                page_type=page_type, total=total,
                items=[_to_list_item(p) for p in items],
            ))

        latest = await self.record_repo.get_latest_for_kb(kb_id)
        is_active = bool(latest and latest.status in (WikiIngestStatus.PENDING, WikiIngestStatus.RUNNING))

        # index 页 intro（KB 简介；无页面或已删则为空）
        index_page = await self.repo.get_by_slug(kb_id, "index")
        intro = (index_page.content if index_page and not index_page.is_deleted else "") or ""

        return groups, is_active, intro

    async def get_stats(self, *, kb_id: int):
        """返回 KB 统计与是否生成中（最新履历处于 PENDING/RUNNING）。

        Args:
            kb_id: 知识库 ID。

        Returns:
            (统计字典, 是否生成中) 二元组。
        """
        stats = await self.repo.get_stats(kb_id)
        latest = await self.record_repo.get_latest_for_kb(kb_id)
        is_active = bool(latest and latest.status in (WikiIngestStatus.PENDING, WikiIngestStatus.RUNNING))
        return stats, is_active

    async def get_ingest_status(self, *, kb_id: int):
        """返回 KB 最新一次生成履历（可能为 None）。

        Args:
            kb_id: 知识库 ID。

        Returns:
            最新履历行；从未生成返回 None。
        """
        return await self.record_repo.get_latest_for_kb(kb_id)

    async def get_page_sources(self, *, kb_id: int, slug: str):
        """来源证据展开：source_refs（"doc_id|filename" 形态）→ 文档批量查询。

        批量消 N+1：先收集全部 doc_id，一次 get_by_ids，再按 ref 顺序组装。
        """
        page = await self.repo.get_by_slug(kb_id, slug)
        if not page:
            raise WikiPageNotFoundError(slug)

        refs = [str(r) for r in page.source_refs or []]
        doc_ids: list[int] = []
        for ref in refs:
            head = ref.split("|", 1)[0].strip()
            if head.isdigit():
                doc_ids.append(int(head))

        doc_map: dict[int, object] = {}
        if doc_ids:
            docs = await DocumentRepository(self.db).get_by_ids(doc_ids)
            doc_map = {d.id: d for d in docs if d is not None}

        source_documents = []
        for ref in refs:
            head = ref.split("|", 1)[0].strip()
            if not head.isdigit():
                continue
            doc_id = int(head)
            document = doc_map.get(doc_id)
            source_documents.append({
                "document_id": doc_id,
                "filename": document.filename if document else (ref.split("|", 1)[1] if "|" in ref else ""),
                "deleted": document is None,
            })

        return page, source_documents, page.chunk_refs or []

    async def get_revision(self, *, kb_id: int, slug: str, version: int):
        """取页面指定版本快照，页面或版本缺失抛 WikiPageNotFoundError。

        Args:
            kb_id: 知识库 ID。
            slug: 页面 slug。
            version: 目标版本号。

        Returns:
            版本快照 ORM 实例。
        """
        page = await self.repo.get_by_slug(kb_id, slug)
        if not page:
            raise WikiPageNotFoundError(slug)
        revision = await self.repo.get_revision(page.id, version)
        if not revision:
            raise WikiPageNotFoundError(f"{slug}@v{version}")
        return revision

    async def list_revisions(self, *, kb_id: int, slug: str):
        """返回页面与其全部版本快照（按版本降序）。

        Args:
            kb_id: 知识库 ID。
            slug: 页面 slug。

        Returns:
            (页面, 快照列表) 二元组。
        """
        page = await self.repo.get_by_slug(kb_id, slug)
        if not page:
            raise WikiPageNotFoundError(slug)
        revisions = await self.repo.list_revisions(page.id)
        return page, revisions

    async def list_issues(self, *, kb_id: int, status: str | None, limit: int):
        """分页列出 KB 问题登记，可按状态过滤。

        Args:
            kb_id: 知识库 ID。
            status: 可选状态过滤（pending/ignored/resolved），None 表示不过滤。
            limit: 返回条数上限。

        Returns:
            按 ID 降序的问题列表。
        """
        from novamind.features.knowledge_space.repository.wiki_issue_repository import (
            WikiIssueRepository,
        )

        return await WikiIssueRepository(self.db).list_by_kb(kb_id, status=status, limit=limit)
