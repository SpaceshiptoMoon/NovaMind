"""文档仓储：仅负责 Document（文件元数据）的 CRUD。

处理状态已迁至 DocumentTask，状态统计通过 LEFT JOIN document_tasks
取最新任务实现。分块数据仅存 ES，不在 MySQL。
"""

import hashlib
from datetime import datetime
from typing import Any

from novamind.core.middleware.structured_logging import get_logger
from novamind.features.knowledge_space.models.document import Document
from novamind.features.knowledge_space.models.document_task import DocumentTask, TaskStatus
from novamind.shared.cache.helpers import get_or_load
from novamind.shared.storage.client_factory import get_redis_client
from novamind.shared.utils.time_utils import now_china
from sqlalchemy import Integer, case, cast, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import outerjoin

logger = get_logger(__name__)


# 缓存 TTL 常量
DOCUMENT_HASH_CACHE_TTL = 1209600  # 14 天
DOCUMENT_CACHE_TTL = 7200  # 2 小时


class DocumentRepository:
    """
    文档仓储

    处理文档的 CRUD 操作，支持知识库层级。
    处理状态统计通过 LEFT JOIN document_tasks 获取最新 Task 状态。
    """

    def __init__(self, session: AsyncSession):
        self.session = session
        self._cache = None
        self.logger = logger

    async def _get_cache(self):
        """获取 Redis 缓存客户端"""
        if self._cache is None:
            self._cache = await get_redis_client()
        return self._cache

    def _get_doc_hash_cache_key(self, kb_id: int, uploader_id: int, file_hash: str) -> str:
        """生成文档哈希缓存键（去重范围：知识库 + 上传者）"""
        return f"doc:hash:{kb_id}:{uploader_id}:{file_hash}"

    def _get_doc_cache_key(self, document_id: int) -> str:
        """生成文档缓存键"""
        return f"doc:id:{document_id}"

    async def cache_document_hash(
        self,
        kb_id: int,
        uploader_id: int,
        file_hash: str,
        exists: bool,
    ) -> None:
        """缓存文档哈希检查结果。

        Args:
            kb_id: 知识库 ID（去重范围的一部分）。
            uploader_id: 上传者用户 ID。
            file_hash: 文件内容哈希。
            exists: 该哈希在库内是否已有文档。

        Returns:
            无返回；写缓存失败仅告警不影响主流程。
        """
        try:
            cache = await self._get_cache()
            cache_key = self._get_doc_hash_cache_key(kb_id, uploader_id, file_hash)
            await cache.set(cache_key, {"exists": exists}, expire=DOCUMENT_HASH_CACHE_TTL)
        except Exception as e:
            self.logger.warning(
                "缓存文档哈希失败",
                kb_id=kb_id,
                uploader_id=uploader_id,
                file_hash=file_hash[:16],
                error=str(e),
            )

    async def _invalidate_document_cache(self, document_id: int) -> None:
        """失效文档缓存"""
        try:
            cache = await self._get_cache()
            await cache.delete(self._get_doc_cache_key(document_id))
        except Exception as e:
            self.logger.warning("失效文档缓存失败", document_id=document_id, error=str(e))

    # ========== CRUD ==========

    async def create(self, data: dict[str, Any]) -> Document:
        """
        创建文档

        Args:
            data: 文档数据字典

        Returns:
            创建的文档实例
        """
        if "storage" not in data or data["storage"] is None:
            data = {**data, "storage": {}}

        document = Document(**data)
        self.session.add(document)
        await self.session.flush()
        await self.session.refresh(document)
        return document

    async def get_by_id(
        self,
        document_id: int,
    ) -> Document | None:
        """
        根据 ID 获取文档

        注意：分块数据存储在 Elasticsearch 中，不在 MySQL 中
        如需获取分块，请使用 DocumentQueryService.get_document_chunks()

        Args:
            document_id: 文档 ID

        Returns:
            文档实例或 None
        """
        query = select(Document).where(
            Document.id == document_id,
            Document.deleted_at.is_(None),
        )

        result = await self.session.execute(query)
        document = result.scalar_one_or_none()
        if document:
            await self._attach_latest_tasks([document])
        return document

    async def lock_active_document_by_id(self, document_id: int) -> Document | None:
        """FOR UPDATE 行锁读取未删文档，锁保持至事务提交，用于入队防重等临界区。

        Args:
            document_id: 文档 ID。

        Returns:
            命中返回文档实例；未命中返回 None。
        """
        query = (
            select(Document).where(
                Document.id == document_id,
                Document.deleted_at.is_(None),
            ).with_for_update()
        )
        result = await self.session.execute(query)
        return result.scalar_one_or_none()

    async def get_by_ids(self, document_ids: list[int]) -> list[Document]:
        """批量按主键查询未删文档并附带最新任务，按入参顺序返回存在项。

        Args:
            document_ids: 文档 ID 列表。

        Returns:
            按入参顺序的文档列表，缺失的 ID 跳过；空列表返回空列表。
        """
        if not document_ids:
            return []
        query = select(Document).where(
            Document.id.in_(document_ids),
            Document.deleted_at.is_(None),
        )
        result = await self.session.execute(query)
        documents = list(result.scalars().all())
        document_map = {doc.id: doc for doc in documents}
        ordered = [document_map[doc_id] for doc_id in document_ids if doc_id in document_map]
        if ordered:
            await self._attach_latest_tasks(ordered)
        return ordered

    async def get_filename_map_by_ids(self, document_ids: list[int]) -> dict[int, str]:
        """批量获取 {文档ID: 文件名} 映射，用于任务列表展示文档名。

        仅查询 id 与 filename 两列，轻量且不附带任务信息；
        软删除的文档不返回（其任务项将回退为占位名）。
        """
        if not document_ids:
            return {}
        query = select(Document.id, Document.filename).where(
            Document.id.in_(document_ids),
            Document.deleted_at.is_(None),
        )
        result = await self.session.execute(query)
        return {doc_id: filename for doc_id, filename in result.all() if filename}

    async def lock_active_documents_by_ids(self, document_ids: list[int]) -> list[Document]:
        """批量 FOR UPDATE 行锁读取未删文档，用于批量操作的并发防重。

        Args:
            document_ids: 文档 ID 列表。

        Returns:
            锁定的未删文档列表；锁保持至事务提交。
        """
        if not document_ids:
            return []
        query = (
            select(Document).where(
                Document.id.in_(document_ids),
                Document.deleted_at.is_(None),
            ).with_for_update()
        )
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def get_by_kb(
        self,
        kb_id: int,
        skip: int = 0,
        limit: int = 100,
        status: int | None = None,
        keyword: str | None = None,
        uploaded_from: datetime | None = None,
        uploaded_to: datetime | None = None,
        completed_from: datetime | None = None,
        completed_to: datetime | None = None,
        file_type: str | None = None,
        exclude_ids: list[int] | None = None,
    ) -> list[Document]:
        """获取知识库内的文档列表（keyword 非空时按文件名子串模糊匹配）。

        Args:
            kb_id: 知识库 ID。
            skip: 分页偏移量。
            limit: 单页条数上限。
            status: 可选任务状态过滤，None 表示不过滤。
            keyword: 可选文件名子串匹配，None 表示不过滤。
            uploaded_from/uploaded_to: 可选上传时间范围（含边界），None 表示不限。
            completed_from/completed_to: 可选处理完成时间范围（含边界，按最新任务
                的 completed_at），从未完成的文档被排除，None 表示不限。
            file_type: 可选文件格式过滤（小写扩展名等值），None 表示不过滤。
            exclude_ids: 可选文档 ID 排除清单（文档级权限 hidden_doc_ids），
                None 表示不排除。

        Returns:
            按创建时间倒序的文档列表，附每文档最新任务。
        """
        return await self._list_by_parent(
            Document.kb_id, kb_id, skip, limit,
            status=status, keyword=keyword,
            uploaded_from=uploaded_from, uploaded_to=uploaded_to,
            completed_from=completed_from, completed_to=completed_to,
            file_type=file_type, exclude_ids=exclude_ids,
        )

    async def get_by_space(
        self,
        space_id: int,
        skip: int = 0,
        limit: int = 100,
    ) -> list[Document]:
        """获取空间内的文档列表。

        Args:
            space_id: 空间 ID。
            skip: 分页偏移量。
            limit: 单页条数上限。

        Returns:
            按创建时间倒序的文档列表，附每文档最新任务。
        """
        return await self._list_by_parent(Document.space_id, space_id, skip, limit)

    async def get_by_hash(
        self,
        kb_id: int,
        uploader_id: int,
        file_hash: str,
        use_cache: bool = True,
    ) -> Document | None:
        """
        根据文件哈希获取文档（用于去重，带缓存）

        去重范围：同知识库 + 同上传者。不同成员可各自上传同一文件。

        Args:
            kb_id: 知识库 ID
            uploader_id: 上传者用户 ID
            file_hash: 文件哈希值
            use_cache: 是否使用缓存

        Returns:
            文档实例或 None
        """
        # 1. 尝试从缓存获取
        if use_cache:
            try:
                cache = await self._get_cache()
                cache_key = self._get_doc_hash_cache_key(kb_id, uploader_id, file_hash)
                cached = await cache.get(cache_key)

                if cached is not None:
                    self.logger.debug(
                        "文档哈希缓存命中", kb_id=kb_id, uploader_id=uploader_id, file_hash=file_hash[:16]
                    )
                    if not cached.get("exists", False):
                        return None
                    result = await self.session.execute(
                        select(Document).where(
                            Document.kb_id == kb_id,
                            Document.uploader_id == uploader_id,
                            Document.file_hash == file_hash,
                            Document.deleted_at.is_(None),
                        )
                    )
                    return result.scalar_one_or_none()
            except Exception as e:
                self.logger.warning(
                    "读取文档哈希缓存失败",
                    kb_id=kb_id,
                    uploader_id=uploader_id,
                    file_hash=file_hash[:16],
                    error=str(e),
                )

        # 2. 从数据库查询（排除已软删除的文档）
        result = await self.session.execute(
            select(Document).where(
                Document.kb_id == kb_id,
                Document.uploader_id == uploader_id,
                Document.file_hash == file_hash,
                Document.deleted_at.is_(None),
            )
        )
        document = result.scalar_one_or_none()

        # 3. 缓存结果
        if use_cache:
            try:
                cache = await self._get_cache()
                cache_key = self._get_doc_hash_cache_key(kb_id, uploader_id, file_hash)
                await cache.set(
                    cache_key,
                    {"exists": document is not None},
                    expire=DOCUMENT_HASH_CACHE_TTL,
                )
            except Exception as e:
                self.logger.warning(
                    "缓存文档哈希失败",
                    kb_id=kb_id,
                    uploader_id=uploader_id,
                    file_hash=file_hash[:16],
                    error=str(e),
                )

        return document

    async def get_deleted_by_hash(
        self, kb_id: int, uploader_id: int, file_hash: str
    ) -> Document | None:
        """根据文件哈希获取已软删除的文档（用于复活，限同上传者）。

        Args:
            kb_id: 知识库 ID。
            uploader_id: 上传者用户 ID。
            file_hash: 文件内容哈希。

        Returns:
            最近软删的一条文档；无则返回 None。
        """
        result = await self.session.execute(
            select(Document).where(
                Document.kb_id == kb_id,
                Document.uploader_id == uploader_id,
                Document.file_hash == file_hash,
                Document.deleted_at.isnot(None),
            ).order_by(Document.deleted_at.desc()).limit(1)
        )
        return result.scalar_one_or_none()

    async def delete(self, document_id: int) -> bool:
        """
        软删除文档（设置 deleted_at，同时失效缓存）

        Args:
            document_id: 文档 ID

        Returns:
            是否成功
        """
        document = await self.get_by_id(document_id)
        if not document:
            return False

        # 失效哈希缓存（键含 uploader_id，与新唯一约束范围一致）
        try:
            cache = await self._get_cache()
            hash_cache_key = self._get_doc_hash_cache_key(
                document.kb_id, document.uploader_id, document.file_hash
            )
            await cache.delete(hash_cache_key)
        except Exception as e:
            self.logger.warning(
                "失效文档哈希缓存失败",
                document_id=document_id,
                error=str(e),
            )

        # 软删除：设置 deleted_at，修改 file_hash 以解除唯一约束
        deleted_hash = func.concat(
            func.substring(Document.file_hash, 1, 48),
            f"_del_{document_id}",
        )
        result = await self.session.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(
                deleted_at=now_china(),
                file_hash=deleted_hash,
            )
        )
        success = result.rowcount > 0

        if success:
            await self._invalidate_document_cache(document_id)

        return success

    async def delete_by_kb(self, kb_id: int) -> int:
        """
        软删除知识库内的所有文档

        注意：不级联软删除 DocumentTask，查询时通过 document.deleted_at IS NOT NULL 排除。

        Args:
            kb_id: 知识库 ID

        Returns:
            软删除的文档数量
        """
        result = await self.session.execute(
            update(Document)
            .where(Document.kb_id == kb_id, Document.deleted_at.is_(None))
            .values(deleted_at=now_china())
        )
        return result.rowcount

    async def count_by_kb(
        self,
        kb_id: int,
        status: int | None = None,
        keyword: str | None = None,
        uploaded_from: datetime | None = None,
        uploaded_to: datetime | None = None,
        completed_from: datetime | None = None,
        completed_to: datetime | None = None,
        file_type: str | None = None,
        exclude_ids: list[int] | None = None,
    ) -> int:
        """
        统计知识库内的文档数量

        Args:
            kb_id: 知识库 ID
            status: 状态过滤
            keyword: 文件名模糊搜索关键词
            uploaded_from/uploaded_to: 可选上传时间范围（含边界），None 表示不限
            completed_from/completed_to: 可选处理完成时间范围（含边界），从未完成的文档被排除
            file_type: 可选文件格式过滤（小写扩展名等值），None 表示不过滤
            exclude_ids: 可选文档 ID 排除清单（与 get_by_kb 同源，保证 total 一致）

        Returns:
            文档数量
        """
        query = select(func.count(Document.id)).where(
            Document.kb_id == kb_id,
            Document.deleted_at.is_(None),
        )
        # 与 _list_by_parent 共享同一套条件，保证 list/count total 一致
        query = self._apply_document_filters(
            query, status=status, keyword=keyword,
            uploaded_from=uploaded_from, uploaded_to=uploaded_to,
            completed_from=completed_from, completed_to=completed_to,
            file_type=file_type, exclude_ids=exclude_ids,
        )
        result = await self.session.execute(query)
        return result.scalar() or 0

    @staticmethod
    def _escape_ilike(keyword: str) -> str:
        """转义 ilike 通配符，使用户输入的 % _ \\ 按字面匹配"""
        return keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    async def get_storage_size(self, kb_id: int) -> int:
        """
        获取知识库的存储使用量（所有未删除文档的文件大小之和）

        Args:
            kb_id: 知识库 ID

        Returns:
            存储大小（字节）
        """
        result = await self.session.execute(
            select(func.sum(Document.file_size)).where(
                Document.kb_id == kb_id,
                Document.deleted_at.is_(None),
            )
        )
        return result.scalar() or 0

    # ========== 统计查询 ==========

    # KB 六桶统计缓存：列表/详情页高频读取，解析期间状态高频变化，主动失效
    # 等于不缓存，60s TTL 自然过期即可（前端本就轮询处理状态）
    KB_STATS_CACHE_TTL = 60

    async def get_kb_realtime_stats(self, kb_id: int) -> dict[str, Any]:
        """实时统计知识库信息（排除软删除文档），通过 LEFT JOIN document_tasks 获取状态。

        带 60s 缓存：实时聚合是全表 JOIN，KB 详情/列表高频读取；数据对分钟级
        延迟不敏感（处理状态本就靠前端轮询刷新）。

        Args:
            kb_id: 知识库 ID。

        Returns:
            统计字典：文档数/分块数/存储 MB 与各处理状态计数。
        """
        return await get_or_load(
            f"kbstats:{kb_id}",
            self.KB_STATS_CACHE_TTL,
            lambda: self._query_kb_realtime_stats(kb_id),
        )

    async def _query_kb_realtime_stats(self, kb_id: int) -> dict[str, Any]:
        stmt = self._build_stats_select().where(
            Document.kb_id == kb_id,
            Document.deleted_at.is_(None),
        )
        row = (await self.session.execute(stmt)).one()
        return self._row_to_stats_dict(row)

    async def batch_get_kb_stats(self, kb_ids: list[int]) -> dict[int, dict[str, Any]]:
        """批量统计多个知识库信息（单条 SQL，解决 N+1 问题），60s 缓存。

        Args:
            kb_ids: 知识库 ID 列表。

        Returns:
            {kb_id: 统计字典} 映射；入参为空返回空字典。
        """
        if not kb_ids:
            return {}
        ids_sig = hashlib.md5(
            ",".join(str(i) for i in sorted(kb_ids)).encode("utf-8")
        ).hexdigest()
        return await get_or_load(
            f"kbstats:batch:{ids_sig}",
            self.KB_STATS_CACHE_TTL,
            lambda: self._query_batch_kb_stats(kb_ids),
        )

    async def _query_batch_kb_stats(self, kb_ids: list[int]) -> dict[int, dict[str, Any]]:
        stmt = self._build_stats_select(with_kb_id=True).where(
            Document.kb_id.in_(kb_ids),
            Document.deleted_at.is_(None),
        ).group_by(Document.kb_id)
        result = await self.session.execute(stmt)
        return {row.kb_id: self._row_to_stats_dict(row) for row in result.all()}

    async def get_space_realtime_stats(self, space_id: int) -> dict[str, Any]:
        """实时统计空间内文档信息（排除软删除文档）

        注意：chunk_count 从 document_tasks 的最新 COMPLETED 任务的 pipeline_result 聚合。
        """
        # 子查询：每个文档最新 COMPLETED 任务的 pipeline_result
        latest_completed_subq = (
            select(
                DocumentTask.document_id,
                DocumentTask.pipeline_result,
                func.row_number().over(
                    partition_by=DocumentTask.document_id,
                    order_by=DocumentTask.id.desc(),
                ).label("rn"),
            )
            .where(DocumentTask.status == TaskStatus.COMPLETED)
            .subquery()
        )

        latest_completed = (
            select(
                latest_completed_subq.c.document_id,
                latest_completed_subq.c.pipeline_result,
            )
            .where(latest_completed_subq.c.rn == 1)
            .subquery("latest_completed")
        )

        result = await self.session.execute(
            select(
                func.count(Document.id).label("document_count"),
                func.coalesce(func.sum(
                    cast(func.json_extract(latest_completed.c.pipeline_result, "$.chunk_count"), Integer)
                ), 0).label("chunk_count"),
                func.coalesce(func.sum(Document.file_size), 0).label("total_size_bytes"),
            )
            .select_from(
                outerjoin(
                    Document,
                    latest_completed,
                    latest_completed.c.document_id == Document.id,
                )
            )
            .where(
                Document.space_id == space_id,
                Document.deleted_at.is_(None),
            )
        )
        row = result.one()
        return {
            "document_count": row.document_count,
            "chunk_count": row.chunk_count,
            "total_size_mb": round(row.total_size_bytes / (1024 * 1024), 2),
        }

    # ---------- 私有方法 ----------

    async def _list_by_parent(
        self,
        column,
        parent_id: int,
        skip: int = 0,
        limit: int = 100,
        status: int | None = None,
        keyword: str | None = None,
        uploaded_from: datetime | None = None,
        uploaded_to: datetime | None = None,
        completed_from: datetime | None = None,
        completed_to: datetime | None = None,
        file_type: str | None = None,
        exclude_ids: list[int] | None = None,
    ) -> list[Document]:
        """按父级字段（kb_id 或 space_id）查询文档列表"""
        query = select(Document).where(
            column == parent_id,
            Document.deleted_at.is_(None),
        )
        query = self._apply_document_filters(
            query, status=status, keyword=keyword,
            uploaded_from=uploaded_from, uploaded_to=uploaded_to,
            completed_from=completed_from, completed_to=completed_to,
            file_type=file_type, exclude_ids=exclude_ids,
        )
        # id 作次级键：同刻并列（批量导入/测试同刻插入）时排序仍确定，
        # 分页无全序键会跨页重复/漏行
        query = query.order_by(Document.created_at.desc(), Document.id.desc()).offset(skip).limit(limit)
        result = await self.session.execute(query)
        documents = list(result.scalars().all())
        await self._attach_latest_tasks(documents)
        return documents

    def _apply_document_filters(
        self,
        query,
        status: int | None,
        keyword: str | None,
        uploaded_from: datetime | None,
        uploaded_to: datetime | None,
        completed_from: datetime | None,
        completed_to: datetime | None,
        file_type: str | None,
        exclude_ids: list[int] | None = None,
    ):
        """列表/计数共用的筛选条件（同源保证分页 total 与列表一致）。

        完成时间区间依赖最新任务子查询：与 status 过滤共用同一次 LEFT JOIN，
        任一需要任务维度过滤时才 join。completed_at 列语义是「任务终态时间」
        （FAILED 也写值），故完成时间区间隐含限定最新任务 status=COMPLETED，
        排除失败/取消文档；LEFT JOIN 下 NULL completed_at（无任务/待处理）
        同样不落区间。
        """
        if exclude_ids:
            # 文档级权限排除清单（hidden_doc_ids）；非空才加条件，零成本直通
            query = query.where(Document.id.not_in(exclude_ids))
        if keyword:
            # 转义通配符，用户输入的 % _ \ 按字面匹配
            query = query.where(
                Document.filename.ilike(f"%{self._escape_ilike(keyword)}%", escape="\\")
            )
        if file_type:
            query = query.where(Document.file_type == file_type)
        if uploaded_from is not None:
            query = query.where(Document.created_at >= uploaded_from)
        if uploaded_to is not None:
            query = query.where(Document.created_at <= uploaded_to)
        if status is not None or completed_from is not None or completed_to is not None:
            latest = self._latest_task_status_subquery()
            query = query.select_from(outerjoin(Document, latest, latest.c.doc_id == Document.id))
            if status is not None:
                status_value = int(status)
                if status_value == int(TaskStatus.PENDING):
                    query = query.where(
                        (latest.c.doc_id.is_(None)) | (latest.c.task_status == status_value)
                    )
                else:
                    query = query.where(latest.c.task_status == status_value)
            if completed_from is not None or completed_to is not None:
                # completed_at 列在失败时也写值：区间语义收紧为「成功完成」
                query = query.where(latest.c.task_status == int(TaskStatus.COMPLETED))
                if completed_from is not None:
                    query = query.where(latest.c.task_completed_at >= completed_from)
                if completed_to is not None:
                    query = query.where(latest.c.task_completed_at <= completed_to)
        return query

    @staticmethod
    def _latest_task_status_subquery():
        """构造每文档最新任务状态的子查询（按任务 ID 倒序取第一条，带完成时间）。"""
        ranked = (
            select(
                DocumentTask.document_id,
                DocumentTask.status,
                DocumentTask.completed_at,
                func.row_number().over(
                    partition_by=DocumentTask.document_id,
                    order_by=DocumentTask.id.desc(),
                ).label("rn"),
            ).subquery()
        )
        return (
            select(
                ranked.c.document_id.label("doc_id"),
                ranked.c.status.label("task_status"),
                ranked.c.completed_at.label("task_completed_at"),
            )
            .where(ranked.c.rn == 1)
            .subquery("latest_task")
        )

    async def _attach_latest_tasks(self, documents: list[Document]) -> None:
        """Attach each document's latest task item for document-page status reads."""
        if not documents:
            return

        document_ids = [doc.id for doc in documents]
        ranked = (
            select(
                DocumentTask.id.label("task_id"),
                DocumentTask.document_id,
                func.row_number().over(
                    partition_by=DocumentTask.document_id,
                    order_by=DocumentTask.id.desc(),
                ).label("rn"),
            )
            .where(DocumentTask.document_id.in_(document_ids))
            .subquery()
        )
        latest_task_ids = select(ranked.c.task_id).where(ranked.c.rn == 1)
        result = await self.session.execute(
            select(DocumentTask).where(DocumentTask.id.in_(latest_task_ids))
        )
        task_map = {task.document_id: task for task in result.scalars().all()}

        for document in documents:
            setattr(document, "task", task_map.get(document.id))

    @staticmethod
    def _build_stats_select(with_kb_id: bool = False):
        """
        构建统计查询的 select 子句

        通过 LEFT JOIN document_tasks（窗口函数取每个文档的最新一条 Task）
        获取当前处理状态和 chunk_count。

        六个状态桶互斥且完备（之和恒等于 document_count）：
        unprocessed（无 Task，上传后从未触发解析）/ pending（最新 Task 排队中）/
        processing / completed / failed / cancelled。"无 Task" 与"排队中"分开计，
        前者需要用户动作、后者系统会自动消费，概览位不能混成一个数。
        """
        # 子查询：按 document_id 分区，取每个文档的最新 Task 记录
        ranked = (
            select(
                DocumentTask.document_id,
                DocumentTask.status,
                DocumentTask.pipeline_result,
                func.row_number().over(
                    partition_by=DocumentTask.document_id,
                    order_by=DocumentTask.id.desc(),
                ).label("rn"),
            ).subquery()
        )

        latest = (
            select(
                ranked.c.document_id.label("doc_id"),
                ranked.c.status.label("task_status"),
                ranked.c.pipeline_result.label("pipeline_result"),
            )
            .where(ranked.c.rn == 1)
            .subquery("latest_task")
        )

        columns = []
        if with_kb_id:
            columns.append(Document.kb_id)

        columns.extend([
            func.count(Document.id).label("document_count"),
            func.coalesce(func.sum(
                cast(func.json_extract(latest.c.pipeline_result, "$.chunk_count"), Integer)
            ), 0).label("chunk_count"),
            func.coalesce(func.sum(Document.file_size), 0).label("total_size_bytes"),
            # LEFT JOIN 未命中时 task_status 为 NULL，与任何枚举值比较都不成立，
            # 所以 unprocessed 与其余五桶天然互斥。
            func.coalesce(func.sum(case(
                (latest.c.doc_id.is_(None), 1), else_=0
            )), 0).label("unprocessed"),
            func.coalesce(func.sum(case(
                (latest.c.task_status == TaskStatus.PENDING, 1), else_=0
            )), 0).label("pending"),
            func.coalesce(func.sum(case(
                (latest.c.task_status == TaskStatus.PROCESSING, 1), else_=0
            )), 0).label("processing"),
            func.coalesce(func.sum(case(
                (latest.c.task_status == TaskStatus.COMPLETED, 1), else_=0
            )), 0).label("completed"),
            func.coalesce(func.sum(case(
                (latest.c.task_status == TaskStatus.FAILED, 1), else_=0
            )), 0).label("failed"),
            func.coalesce(func.sum(case(
                (latest.c.task_status == TaskStatus.CANCELLED, 1), else_=0
            )), 0).label("cancelled"),
        ])

        return select(*columns).select_from(
            outerjoin(Document, latest, latest.c.doc_id == Document.id)
        )

    @staticmethod
    def empty_stats() -> dict[str, Any]:
        """返回零值统计字典（键集与 _row_to_stats_dict 一致，供无文档的库兜底）。"""
        return {
            "document_count": 0,
            "chunk_count": 0,
            "total_size_mb": 0,
            "unprocessed_documents": 0,
            "pending_documents": 0,
            "processing_documents": 0,
            "completed_documents": 0,
            "failed_documents": 0,
            "cancelled_documents": 0,
        }

    @staticmethod
    def _row_to_stats_dict(row) -> dict[str, Any]:
        """将统计查询结果行转为字典（六个状态桶之和等于 document_count）。"""
        return {
            "document_count": row.document_count,
            "chunk_count": row.chunk_count,
            "total_size_mb": round(row.total_size_bytes / (1024 * 1024), 2),
            "unprocessed_documents": row.unprocessed,
            "pending_documents": row.pending,
            "processing_documents": row.processing,
            "completed_documents": row.completed,
            "failed_documents": row.failed,
            "cancelled_documents": row.cancelled,
        }
