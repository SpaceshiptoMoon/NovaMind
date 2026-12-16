"""Wiki 页面写域服务：创建/更新（乐观锁）/软删/回滚/重建/问题登记的写编排。

事务边界：service 内 commit/rollback，repository 用 begin_nested。
"""
from __future__ import annotations

from novamind.core.middleware.structured_logging import get_logger
from novamind.engines.wiki.slug import normalize_slug
from novamind.features.knowledge_space.exceptions import (
    InvalidParameterError,
    KnowledgeSpaceError,
    WikiPageNotFoundError,
    WikiPageVersionConflictError,
)
from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBase
from novamind.features.knowledge_space.models.wiki import (
    WikiEditSource,
    WikiPage,
    WikiPageStatus,
    WikiPageType,
)
from novamind.features.knowledge_space.repository.document_repository import (
    DocumentRepository,
)
from novamind.features.knowledge_space.repository.wiki_repository import (
    WikiPageRepository,
)
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

_ALLOWED_CREATE_TYPES = {
    WikiPageType.ENTITY, WikiPageType.CONCEPT, WikiPageType.SYNTHESIS, WikiPageType.COMPARISON,
}
_ALLOWED_STATUSES = {WikiPageStatus.DRAFT, WikiPageStatus.PUBLISHED, WikiPageStatus.ARCHIVED}


class WikiPageService:
    """Wiki 页面写域服务（每请求一实例，绑定调用方 session）。"""

    def __init__(self, db: AsyncSession):
        """每请求一实例：绑定调用方 session 并持有页面仓储。"""
        self.db = db
        self.repo = WikiPageRepository(db)

    async def create_page(
        self,
        *,
        space_id: int,
        kb_id: int,
        slug_raw: str,
        title: str,
        content: str,
        summary: str | None,
        page_type: str,
        aliases: list[str] | None,
        category_path: list[str] | None,
        user_id: int,
    ) -> WikiPage:
        """人工/Agent 新建页面：slug 清洗与类型校验、冲突检查、写版本快照、commit 后返回。

        Args:
            space_id: 空间 ID。
            kb_id: 知识库 ID。
            slug_raw: 原始 slug，清洗后为空抛参数错误。
            title: 页面标题。
            content: Markdown 正文。
            summary: 一句话摘要，None 落空串。
            page_type: 页面类型，summary 类型由管道管理不接受。
            aliases: 可选别名列表。
            category_path: 可选目录路径。
            user_id: 创建者用户 ID。

        Returns:
            commit 后的页面实例（version=1）。
        """
        slug = normalize_slug(slug_raw)
        if not slug:
            raise InvalidParameterError("slug 清洗后为空", field="slug")
        if page_type not in _ALLOWED_CREATE_TYPES:
            raise InvalidParameterError(
                f"page_type 须为 {sorted(t.value for t in _ALLOWED_CREATE_TYPES)}，summary 页由管道管理",
                field="page_type",
            )
        existing = await self.repo.get_by_slug(kb_id, slug)
        if existing:
            raise InvalidParameterError(f"slug {slug} 已存在", field="slug")
        # 新建页正文可能带 [[链接]]：解析入簿记，否则链接图与正文脱同步
        # （图谱/反链/lint 读列不读正文）。管道写页同理由 link_slugs 传入。
        from novamind.engines.wiki.slug import extract_wiki_link_slugs

        content_links = extract_wiki_link_slugs(content or "")
        page, _created = await self.repo.upsert_with_snapshot(
            kb_id, slug,
            space_id=space_id,
            title=title,
            content=content,
            summary=summary,
            page_type=page_type,
            aliases=aliases,
            category_path=category_path,
            source_refs=[],
            chunk_refs=[],
            edit_source=WikiEditSource.USER,
            editor_id=user_id,
            link_slugs=content_links,
        )
        await self.db.commit()
        return page

    async def update_page(
        self,
        *,
        kb_id: int,
        slug: str,
        body_title: str | None,
        body_content: str | None,
        body_summary: str | None,
        body_page_type: str | None,
        body_status: str | None,
        body_aliases: list[str] | None,
        body_category_path: list[str] | None,
        expected_version: int,
        user_id: int,
    ) -> WikiPage:
        """更新页面（乐观锁：expected_version 不符抛 409 异常），仅用户可见字段变化才递增版本。

        Args:
            kb_id: 知识库 ID。
            slug: 页面 slug。
            body_title: 可选新标题，None 保持不变。
            body_content: 可选新正文，None 保持不变。
            body_summary: 可选新摘要，None 保持不变。
            body_page_type: 可选新类型，None 保持不变。
            body_status: 可选新状态，None 保持不变。
            body_aliases: 可选新别名列表，None 保持不变。
            body_category_path: 可选新目录路径，None 保持不变。
            expected_version: 客户端持有的版本号，0 表示不做乐观锁校验。
            user_id: 操作者用户 ID。

        Returns:
            commit 后的页面实例。
        """
        page = await self.repo.get_by_slug(kb_id, slug)
        if not page:
            raise WikiPageNotFoundError(slug)
        if body_status is not None and body_status not in _ALLOWED_STATUSES:
            raise InvalidParameterError(
                f"status 须为 {sorted(_ALLOWED_STATUSES)}", field="status"
            )
        if body_page_type is not None and body_page_type not in (
            WikiPageType.SUMMARY, *_ALLOWED_CREATE_TYPES
        ):
            raise InvalidParameterError("page_type 不合法", field="page_type")
        try:
            await self.repo.update_page_with_lock(
                page,
                title=body_title,
                content=body_content,
                summary=body_summary,
                page_type=body_page_type,
                status=body_status,
                aliases=body_aliases,
                category_path=body_category_path,
                edit_source=WikiEditSource.USER,
                editor_id=user_id,
                expected_version=expected_version,
            )
        except WikiPageVersionConflictError:
            await self.db.rollback()
            raise
        await self.db.commit()
        return page

    async def delete_page(self, *, kb_id: int, slug: str) -> None:
        """软删页面并跑 finalize（清理死链、重对齐 in_links）。

        Args:
            kb_id: 知识库 ID。
            slug: 页面 slug。

        Returns:
            无返回；commit 后软删生效。
        """
        from novamind.features.knowledge_space.services.wiki_graph_service import (
            finalize_links,
        )

        page = await self.repo.get_by_slug(kb_id, slug)
        if not page:
            raise WikiPageNotFoundError(slug)
        await self.repo.soft_delete_page(page)
        # Finalize 语义：清理指向被删页面的死链 + 重对齐 in_links
        await finalize_links(self.repo, kb_id)
        await self.db.commit()

    async def revert_page(
        self, *, kb_id: int, slug: str, version: int, user_id: int
    ) -> tuple[WikiPage, int, int]:
        """回滚页面到指定版本：以该版本内容创建新版本。

        Args:
            kb_id: 知识库 ID。
            slug: 页面 slug。
            version: 回滚目标版本号。
            user_id: 操作者用户 ID。

        Returns:
            (page, reverted_to_version, new_version) 三元组。
        """
        page = await self.repo.get_by_slug(kb_id, slug)
        if not page:
            raise WikiPageNotFoundError(slug)
        if version == page.version:
            raise InvalidParameterError("回滚目标即当前版本，无需回滚", field="version")
        revision = await self.repo.get_revision(page.id, version)
        if not revision:
            raise WikiPageNotFoundError(f"{slug}@v{version}")
        new_version = await self.repo.revert_page(page, revision, editor_id=user_id)
        await self.db.commit()
        return page, version, new_version

    async def rebuild_wiki(
        self,
        *,
        space_id: int,
        kb_id: int,
        document_ids: list[int] | None,
        full: bool = False,
    ) -> dict:
        """对 KB 内已完成解析的文档逐个入队 wiki 生成。

        Args:
            space_id: 空间 ID。
            kb_id: 知识库 ID。
            document_ids: 显式指定的文档 ID 列表（须属本 KB）；None 时按 full 决定范围。
            full: 全量重建（遍历 KB 全部文档）。缺省只入队「最近一次履历失败或从未
                生成过」的文档——已成功的文档不重跑，避免配额类故障恢复后白烧 token。

        Returns:
            enqueued: 实际入队数；candidates: 候选文档总数。
        """
        from novamind.features.knowledge_space.models.document import Document
        from novamind.features.knowledge_space.models.wiki import WikiIngestStatus
        from novamind.features.knowledge_space.repository.wiki_repository import (
            WikiIngestRecordRepository,
        )
        from novamind.features.knowledge_space.tasks.wiki_tasks import enqueue_wiki_ingest
        from sqlalchemy import select

        doc_repo = DocumentRepository(self.db)
        total_candidates = 0
        if document_ids:
            documents = [d for d in await doc_repo.get_by_ids(document_ids)
                         if d and d.kb_id == kb_id]
            total_candidates = len(documents)
        elif full:
            result = await self.db.execute(
                select(Document).where(
                    Document.kb_id == kb_id, Document.deleted_at.is_(None)
                ).limit(500)
            )
            documents = list(result.scalars().all())
            total_candidates = len(documents)
        else:
            # 增量口径：全部候选文档里剔除「最近一次履历已 done」的。
            # 履历行以 per-document 最新一条为准（锁忙碌重入队会产生多条 PENDING，
            # 只有终态 done 才视为成功，failed/pending/running 都值得再入队）。
            result = await self.db.execute(
                select(Document).where(
                    Document.kb_id == kb_id, Document.deleted_at.is_(None)
                ).limit(500)
            )
            candidates = list(result.scalars().all())
            total_candidates = len(candidates)
            record_repo = WikiIngestRecordRepository(self.db)
            ok_doc_ids: set[int] = set()
            for document in candidates:
                latest = await record_repo.get_latest_for_document(document.id)
                if latest and latest.status == WikiIngestStatus.DONE:
                    ok_doc_ids.add(document.id)
            documents = [d for d in candidates if d.id not in ok_doc_ids]

        enqueued = 0
        for document in documents:
            if not (document.get_storage_info() or {}).get("parsed_text_object"):
                continue  # 未完成解析的文档跳过
            try:
                await enqueue_wiki_ingest(
                    kb_id=kb_id, space_id=space_id, document_id=document.id
                )
                enqueued += 1
            except Exception as e:
                logger.warning("wiki 补算入队失败", document_id=document.id, error=str(e))
        await self.db.commit()
        # candidates 语义 = 全部候选文档数（含增量过滤跳过的），前端据此展示「跳过 N 个」
        return {"enqueued": enqueued, "candidates": max(len(documents), total_candidates)}

    # ==================== issue 域 ====================

    async def create_issue(
        self,
        *,
        kb: KnowledgeBase,
        kb_id: int,
        slug: str,
        issue_type: str,
        description: str,
        reported_by: str,
        user_id: int,
    ):
        """登记页面问题（校验问题类型白名单与页面存在），commit 后返回。

        Args:
            kb: 知识库实例（取 space_id）。
            kb_id: 知识库 ID。
            slug: 页面 slug。
            issue_type: 问题类型，须在白名单内。
            description: 问题描述。
            reported_by: 报告者标识；传 user 时自动改写为 user:{id}。
            user_id: 操作者用户 ID。

        Returns:
            commit 后的问题登记行。
        """
        from novamind.features.knowledge_space.repository.wiki_issue_repository import (
            WikiIssueRepository,
        )
        from novamind.features.knowledge_space.services.wiki_lint_service import LINT_ISSUE_TYPES

        allowed_types = {
            "mixed_entities", "contradictory_facts", "out_of_date", "other",
        } | LINT_ISSUE_TYPES
        if issue_type not in allowed_types:
            raise InvalidParameterError(
                "issue_type 须为 " + str(sorted(allowed_types)), field="issue_type"
            )

        page = await self.repo.get_by_slug(kb_id, slug)
        if not page:
            raise WikiPageNotFoundError(slug)

        issue = await WikiIssueRepository(self.db).create({
            "space_id": kb.space_id,
            "kb_id": kb_id,
            "slug": slug,
            "issue_type": issue_type,
            "description": description,
            "reported_by": "user:" + str(user_id) if reported_by == "user" else reported_by,
        })
        await self.db.commit()
        return issue

    async def update_issue_status(
        self, *, kb_id: int, issue_id: str, status: str
    ):
        """流转问题状态（pending/ignored/resolved 映射到对应方法），非法状态抛参数错误。

        Args:
            kb_id: 问题所属知识库 ID，用于归属校验（裸 UUID 直查可跨空间改写他人 issue）。
            issue_id: 问题 UUID。
            status: 目标状态：pending/ignored/resolved。

        Returns:
            commit 后的问题登记行。
        """
        from novamind.features.knowledge_space.repository.wiki_issue_repository import (
            WikiIssueRepository,
        )

        transitions = {"pending": "reopen", "ignored": "ignore", "resolved": "resolve"}
        method_name = transitions.get(status)
        if not method_name:
            raise InvalidParameterError("status 须为 pending/ignored/resolved", field="status")

        repo = WikiIssueRepository(self.db)
        issue = await repo.get_by_id(issue_id)
        if not issue or issue.kb_id != kb_id:
            raise KnowledgeSpaceError(
                "问题 " + issue_id + " 不存在", code="WIKI_ISSUE_NOT_FOUND"
            )
        getattr(issue, method_name)()
        await self.db.commit()
        return issue

