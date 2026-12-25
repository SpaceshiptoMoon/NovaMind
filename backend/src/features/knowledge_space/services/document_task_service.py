"""文档任务/批次服务：批量触发解析、单文档重试、取消处理（Redis 取消标记 + arq abort）、批次概览与状态查询。

构造器精简为 (session)——任务编排不触碰 MinIO/ES/模型配置，管道执行由 document_pipeline 在 worker 侧经端口注入完成。
"""

from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    # 仅用于类型注解（``Optional["DocumentTask"]`` 前向引用），避免运行期循环 import。
    from novamind.features.knowledge_space.models.document_task import DocumentTask

from novamind.core.middleware.structured_logging import get_logger
from novamind.features.knowledge_space.exceptions import (
    DocumentAlreadyProcessingError,
    DocumentNotFoundError,
    InvalidParameterError,
    KnowledgeBaseNotFoundError,
)
from novamind.features.knowledge_space.models.document import Document
from novamind.features.knowledge_space.models.document_task import TaskProcessMode, TaskStatus
from novamind.features.knowledge_space.models.document_task_batch import BatchAction
from novamind.features.knowledge_space.repository.document_repository import DocumentRepository
from novamind.features.knowledge_space.repository.document_task_batch_repository import (
    DocumentTaskBatchRepository,
)
from novamind.features.knowledge_space.repository.document_task_repository import (
    DocumentTaskRepository,
)
from novamind.features.knowledge_space.repository.knowledge_base_repository import (
    KnowledgeBaseRepository,
)
from novamind.shared.utils.time_utils import now_china
from sqlalchemy.ext.asyncio import AsyncSession


def _current_trace_id() -> str | None:
    """取当前请求日志上下文中的 trace_id（无 HTTP 上下文时为 None）。

    API 入队 → worker 执行跨 contextvars 边界（arq job 是独立 asyncio task，
    不继承请求协程上下文），trace_id 需显式随 job 参数传递（批次 5 贯通）。
    """
    return structlog.contextvars.get_contextvars().get("trace_id")

class DocumentTaskService:
    """文档任务/批次服务：处理编排、入队、取消与状态查询。"""

    def __init__(self, session: AsyncSession):
        """构造器精简为 (session)：任务编排不触碰 MinIO/ES/模型配置。"""
        self.session = session
        self.doc_repo = DocumentRepository(session)
        self.kb_repo = KnowledgeBaseRepository(session)
        self.logger = get_logger(__name__)

    # ========== 任务状态管理方法 ==========

    async def get_processing_status(self, document_id: int) -> str:
        """
        获取文档处理状态

        Args:
            document_id: 文档 ID

        Returns:
            状态字符串: "queued" | "in_progress" | "not_found"
        """
        from novamind.features.knowledge_space.services.document_task_tracking import (
            get_job_id_for_document,
        )
        from novamind.shared.mq import get_arq_pool

        # stream 后端下任务不在 arq 队列——由任务行状态判定（与 arq 路径的
        # job_info 探测同语义：活跃任务存在即 in_progress）
        if self._task_backend() == "stream":
            task_repo = DocumentTaskRepository(self.session)
            active = await task_repo.get_active_by_document_id(document_id)
            return "in_progress" if active else "not_found"

        job_id = await get_job_id_for_document(document_id)
        if not job_id:
            return "not_found"

        try:
            pool = await get_arq_pool()
            job_info = await pool.job_info(job_id)
            if not job_info:
                return "not_found"
            # job_info 存在说明任务还在队列中或正在执行
            return "in_progress"
        except Exception as e:
            self.logger.warning("获取处理状态失败", error=str(e))
            return "not_found"

    async def list_batch_overview(
        self,
        kb_id: int,
        skip: int,
        limit: int,
        status_filter: str | None = None,
    ) -> tuple:
        """
        获取知识库的文档处理批次概览（含子任务明细）。

        只读路径：计数字段经只读聚合实时计算（不写批次行、不 commit）——
        写路径（任务生命周期 5 处 refresh_summary）才是冗余字段的维护者，
        GET 轮询不再对 DB 产生写放大。

        Args:
            kb_id: 知识库 ID。
            skip/limit: 分页参数。
            status_filter: 批次内子项状态筛选（failed/active/completed），
                None=全部；透传到 repo 的 EXISTS 聚合谓词（批次行 status 列
                可能滞后，实时口径以子任务聚合为准）。

        Returns:
            (total, entries, status_counts)：entries 为 [(batch, tasks, overlay), ...]，
            overlay 是覆盖在批次行之上的实时计数字典（total_count/
            processed_count/task_summary/status），仅包含有子任务的批次；
            status_counts 为各筛选口径的批次总数（筛选器徽标用，恒全量口径）。
        """
        batch_repo = DocumentTaskBatchRepository(self.session)
        task_repo = DocumentTaskRepository(self.session)
        total = await batch_repo.count_by_kb(kb_id=kb_id, status_filter=status_filter)
        status_counts = {
            "all": await batch_repo.count_by_kb(kb_id=kb_id),
            "active": await batch_repo.count_by_kb(kb_id=kb_id, status_filter="active"),
            "completed": await batch_repo.count_by_kb(kb_id=kb_id, status_filter="completed"),
            "failed": await batch_repo.count_by_kb(kb_id=kb_id, status_filter="failed"),
        }
        batches = await batch_repo.list_by_kb(
            kb_id=kb_id, skip=skip, limit=limit, status_filter=status_filter
        )

        entries: list = []
        for batch in batches:
            tasks = await task_repo.list_by_batch(batch.id)
            if not tasks:
                continue
            counts = await batch_repo.aggregate_status_counts(batch.id)
            status_key = lambda s: counts.get(int(s), 0)  # noqa: E731
            overlay = {
                "total_count": sum(counts.values()),
                "processed_count": (
                    status_key(TaskStatus.COMPLETED)
                    + status_key(TaskStatus.FAILED)
                    + status_key(TaskStatus.CANCELLED)
                ),
                "task_summary": {
                    "pending": status_key(TaskStatus.PENDING),
                    "processing": status_key(TaskStatus.PROCESSING),
                    "completed": status_key(TaskStatus.COMPLETED),
                    "failed": status_key(TaskStatus.FAILED),
                    "cancelled": status_key(TaskStatus.CANCELLED),
                },
                "status": int(batch_repo.derive_batch_status(counts)),
            }
            entries.append((batch, tasks, overlay))

        return total, entries, status_counts

    async def list_tasks_by_document(self, document_id: int) -> list:
        """取指定文档的全部处理任务记录（按时间倒序）。

        将「路由层直接 new DocumentTaskRepository」的层级泄漏收敛到 service。
        """
        task_repo = DocumentTaskRepository(self.session)
        return await task_repo.list_by_document(document_id)

    async def cancel_processing(self, document_id: int, *, kb_id: int, space_id: int) -> bool:
        """
        取消文档处理任务

        通过 Redis 取消标记通知正在运行的 pipeline 终止，
        同时尝试通过 arq abort 取消排队中的任务，
        并更新 Task 记录为 CANCELLED。

        Args:
            document_id: 文档 ID
            kb_id: 知识库 ID（归属校验，防跨知识库越权）
            space_id: 空间 ID（归属校验，防跨空间越权）

        Returns:
            是否成功发送取消信号

        Raises:
            DocumentNotFoundError: 文档不存在或不属于该空间/知识库
            InvalidParameterError: 文档无活跃处理任务
        """
        document = await self.doc_repo.get_by_id(document_id)
        if not document or document.kb_id != kb_id or document.space_id != space_id:
            raise DocumentNotFoundError(document_id)

        # 检查是否有活跃任务
        _task_repo = DocumentTaskRepository(self.session)
        active_task = await _task_repo.get_active_by_document_id(document_id)
        if not active_task:
            raise InvalidParameterError("只能取消处理中的文档", field="document_id")

        from novamind.features.knowledge_space.services.document_task_tracking import (
            get_job_id_for_document,
            mark_document_cancelled,
        )
        from novamind.shared.mq import get_arq_pool


        # 设置取消标记（pipeline 会在检查点检测到）
        await mark_document_cancelled(document_id)

        # 更新任务状态为 CANCELLED
        active_task.mark_cancelled()

        job_id = await get_job_id_for_document(document_id)
        if job_id and self._task_backend() == "arq":
            # stream 后端无 arq job 可 abort（排队中消息由认领门控按 CANCELLED 丢弃）
            try:
                pool = await get_arq_pool()
                await pool.abort_job(job_id)
            except Exception as e:
                self.logger.warning(
                    "arq abort 失败（取消标记已设置）", document_id=document_id, error=str(e)
                )

        self.logger.info("文档取消信号已发送", document_id=document_id, job_id=job_id)
        return True

    async def cancel_batch(self, task_id: int, *, kb_id: int, space_id: int) -> dict[str, Any]:
        """取消整个处理批次：活跃任务项置 CANCELLED 并发取消信号，终态项不动。

        与单文档取消同机制：Redis 取消标记供 pipeline 检查点终止（排队中消息由认领门控丢弃），
        arq 后端额外 abort 移除排队/中断运行中任务；批次行经 refresh_summary 按子任务状态
        收敛（全取消 → BatchStatus.CANCELLED），已完成/失败项保留原状不回滚。

        Args:
            task_id: 批次 ID（document_tasks 主键）
            kb_id: 知识库 ID（归属校验，防跨知识库越权）
            space_id: 空间 ID（归属校验，防跨空间越权）

        Returns:
            {"task_id", "cancelled": 实际取消的活跃项数, "status": 刷新后的批次状态 int}

        Raises:
            DocumentNotFoundError: 批次不存在或不属于该空间/知识库
            InvalidParameterError: 批次内已无活跃任务项（全部处于终态）
        """
        batch_repo = DocumentTaskBatchRepository(self.session)
        batch = await batch_repo.get_by_id(task_id)
        if not batch or batch.space_id != space_id or batch.kb_id != kb_id:
            raise DocumentNotFoundError(task_id)

        task_repo = DocumentTaskRepository(self.session)
        items = await task_repo.list_by_batch(task_id)
        active_items = [
            item for item in items if item.status in (TaskStatus.PENDING, TaskStatus.PROCESSING)
        ]
        if not active_items:
            raise InvalidParameterError("批次已结束，无需取消", field="task_id")

        from novamind.features.knowledge_space.services.document_task_tracking import (
            get_job_id_for_document,
            mark_document_cancelled,
        )
        from novamind.shared.mq import get_arq_pool

        use_arq = self._task_backend() == "arq"
        cancelled = 0
        for item in active_items:
            # Redis 取消标记：排队中消息由认领门控按 CANCELLED 丢弃，运行中 pipeline 在检查点终止
            await mark_document_cancelled(item.document_id)
            item.mark_cancelled()
            cancelled += 1
            if use_arq:
                job_id = await get_job_id_for_document(item.document_id)
                if job_id:
                    try:
                        pool = await get_arq_pool()
                        await pool.abort_job(job_id)
                    except Exception as e:
                        self.logger.warning(
                            "arq abort 失败（取消标记已设置）",
                            document_id=item.document_id,
                            job_id=job_id,
                            error=str(e),
                        )

        # 批次行按子任务状态收敛（含终态时间戳）；列表页另有实时 overlay 兜底陈旧行。
        # 会话为 autoflush=False：先显式 flush 让 refresh_summary 的 SQL 读到新状态
        await self.session.flush()
        refreshed = await batch_repo.refresh_summary(task_id)
        status = int(refreshed.status) if refreshed is not None and refreshed.status is not None else int(batch.status or 0)
        self.logger.info("批次取消信号已发送", task_id=task_id, cancelled=cancelled, batch_status=status)
        return {"task_id": task_id, "cancelled": cancelled, "status": status}

    async def get_active_processing_count(self) -> int:
        """
        获取正在处理的文档数量

        Returns:
            正在处理的数量
        """
        from novamind.features.knowledge_space.services.document_task_tracking import (
            get_active_document_count,
        )


        return await get_active_document_count()

    # ========== 拆分解析方法 ==========

    async def process_kb_documents(
        self,
        kb_id: int,
        user_id: int,
        document_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        """
        批量触发文档拆分解析。
        单文档失败不影响其他文档。

        Args:
            kb_id: 知识库 ID
            document_ids: 文档 ID 列表，为空则处理全部未处理文档
                （无任务或最新任务排队中的文档；COMPLETED 走专门重试端点，不在此列）

        Returns:
            批量处理结果
        """
        results = []

        documents: list[Document] = []
        if not document_ids:
            # 契约语义 = 全部未处理文档：滤最新任务 PENDING（覆盖「从无任务」），
            # 不把 COMPLETED 卷进来误触发 REPROCESS；分页取全量防默认 limit 截断。
            page_size = 200
            skip = 0
            while True:
                page = await self.doc_repo.get_by_kb(
                    kb_id, skip=skip, limit=page_size, status=int(TaskStatus.PENDING)
                )
                documents.extend(page)
                if len(page) < page_size:
                    break
                skip += page_size
            document_ids = [doc.id for doc in documents]
        else:
            document_ids = list(dict.fromkeys(document_ids))
            documents = await self.doc_repo.get_by_ids(document_ids)

        if not document_ids:
            return {
                "task_id": None,
                "total": 0,
                "success": 0,
                "failed": 0,
                "skipped": 0,
                "results": [],
            }

        kb = await self.kb_repo.get_by_id(kb_id)
        if not kb or not kb.is_active():
            raise KnowledgeBaseNotFoundError(kb_id)

        current_pipeline_config = kb.get_config()
        existing_doc_ids = [doc.id for doc in documents]
        locked_documents = await self.doc_repo.lock_active_documents_by_ids(existing_doc_ids)
        document_map = {doc.id: doc for doc in locked_documents}
        task_repo = DocumentTaskRepository(self.session)
        # 锁后复查用 FOR UPDATE 读（原因同 lock_active_by_document_id：普通读在
        # RR 下是旧快照，防重失效）。锁顺序恒为 document → task，与单文档入口一致，无死锁环。
        active_task_map = await task_repo.lock_active_by_document_ids(existing_doc_ids)
        latest_task_map = await task_repo.get_latest_by_document_ids(existing_doc_ids)

        eligible_documents: list[Document] = []
        task_payloads: list[dict[str, Any]] = []
        task_modes: dict[int, str] = {}

        for doc_id in document_ids:
            document = document_map.get(doc_id)
            if not document:
                results.append(
                    {
                        "document_id": doc_id,
                        "status": "failed",
                        "message": str(DocumentNotFoundError(doc_id)),
                    }
                )
                continue

            if document.kb_id != kb_id:
                results.append(
                    {
                        "document_id": doc_id,
                        "status": "failed",
                        "message": "文档不属于该知识库",
                    }
                )
                continue

            if doc_id in active_task_map:
                results.append(
                    {
                        "document_id": doc_id,
                        "status": "skipped",
                        "message": "文档正在处理中，跳过",
                    }
                )
                continue

            latest_task = latest_task_map.get(doc_id)
            process_mode = (
                TaskProcessMode.REPROCESS
                if latest_task and latest_task.status == TaskStatus.COMPLETED
                else TaskProcessMode.PROCESS
            )

            eligible_documents.append(document)
            task_modes[doc_id] = (
                "reprocess" if process_mode == TaskProcessMode.REPROCESS else "process"
            )
            task_payloads.append(
                {
                    "document_id": doc_id,
                    "kb_id": document.kb_id,
                    "space_id": document.space_id,
                    "status": TaskStatus.PENDING,
                    "process_mode": process_mode,
                    "pipeline_config": current_pipeline_config,
                    "retry_count": 0,
                    "queued_at": now_china(),
                    # 严格清空上一轮节点进度：重跑写新节点，不与旧轮混线
                    "step_progress": None,
                }
            )

        if not task_payloads:
            return {
                "task_id": None,
                "total": len(results),
                "success": 0,
                "failed": sum(1 for r in results if r["status"] == "failed"),
                "skipped": sum(1 for r in results if r["status"] == "skipped"),
                "results": results,
            }

        batch_repo = DocumentTaskBatchRepository(self.session)
        batch = await batch_repo.create(
            {
                "space_id": eligible_documents[0].space_id,
                "kb_id": kb_id,
                "creator_id": user_id,
                "action": BatchAction.PROCESS,
                "pipeline_config": current_pipeline_config,
                "total_count": len(task_payloads),
                "note": f"批量处理 {len(task_payloads)} 个文档",
            }
        )
        for payload in task_payloads:
            payload["batch_id"] = batch.id

        created_tasks = await task_repo.create_many(task_payloads)
        await self.session.commit()

        try:
            enqueued_jobs = await self._enqueue_precreated_tasks(created_tasks)
        except Exception as e:
            await self._cancel_batch_enqueue(batch.id, [task.id for task in created_tasks], str(e))
            for document in eligible_documents:
                results.append(
                    {
                        "document_id": document.id,
                        "task_id": batch.id,
                        "status": "failed",
                        "message": f"批量入队失败: {e}",
                    }
                )
            return {
                "task_id": None,
                "total": len(results),
                "success": 0,
                "failed": sum(1 for r in results if r["status"] == "failed"),
                "skipped": sum(1 for r in results if r["status"] == "skipped"),
                "results": results,
            }

        task_by_document_id = {task.document_id: task for task in created_tasks}
        for document in eligible_documents:
            task = task_by_document_id[document.id]
            results.append(
                {
                    "document_id": document.id,
                    "task_id": batch.id,
                    "task_item_id": task.id,
                    "job_id": enqueued_jobs.get(task.id),
                    "status": "processing",
                    "message": "已触发重新解析"
                    if task_modes[document.id] == "reprocess"
                    else "已触发处理",
                }
            )

        return {
            "task_id": batch.id,
            "total": len(results),
            "success": sum(1 for r in results if r["status"] == "processing"),
            "failed": sum(1 for r in results if r["status"] == "failed"),
            "skipped": sum(1 for r in results if r["status"] == "skipped"),
            "results": results,
        }

    async def retry_document(
        self,
        document_id: int,
        *,
        kb_id: int,
        space_id: int,
        batch_id: int | None = None,
        batch_creator_id: int | None = None,
        batch_note: str | None = None,
    ) -> dict[str, Any]:
        """重试文档处理，支持 FAILED、COMPLETED 和 CANCELLED 状态。

        Args:
            document_id: 文档 ID。
            kb_id: 知识库 ID（归属校验用）。
            space_id: 空间 ID（归属校验用）。
            batch_id: 可选复用已有批次；None 且给 batch_creator_id 时新建单文档批次。
            batch_creator_id: 可选新批次的创建人 ID。
            batch_note: 可选批次备注。

        Returns:
            任务信息字典：document/task_id/parent_task_id/task_item_id/job_id。

        Raises:
            DocumentNotFoundError: 文档不存在或不属于该 KB/空间。
            DocumentAlreadyProcessingError: 文档已有活跃处理任务。
            InvalidParameterError: 最新任务状态不在可重试范围内。
        """
        document = await self._validate_document_not_processing(document_id)
        if document.kb_id != kb_id or document.space_id != space_id:
            raise DocumentNotFoundError(document_id)

        _task_repo = DocumentTaskRepository(self.session)
        latest_task = await _task_repo.get_by_document_id(document_id)
        # CANCELLED 可重试：取消后用户改变主意点重试是常规诉求；此前只认
        # FAILED/COMPLETED，而取消终态在 API/worker 双 writer 下可能落 CANCELLED，
        # 用户会撞「只能重试失败或已完成的文档」死路（2026-09 链路审计 P1#6）。
        if not latest_task or latest_task.status not in (
            TaskStatus.FAILED, TaskStatus.COMPLETED, TaskStatus.CANCELLED,
        ):
            raise InvalidParameterError(
                "只能重试失败、已完成或已取消的文档",
                field="document_id",
            )

        # 模型/解析配置修复后重试必须生效（红队实测反馈：用户把 vlm_model
        # 换成有额度的模型后点重试，旧快照 override 使修复永远不生效——
        # 改配置→重试→仍旧配置→失败 的死路）。重试现读 KB 当前配置；
        # process_mode=RETRY 仍保留（worker 端重试语义与配置来源解耦）。
        task_info = await self._enqueue_document_processing(
            document,
            "重试",
            batch_id=batch_id,
            batch_creator_id=batch_creator_id,
            batch_action=BatchAction.RETRY,
            process_mode=TaskProcessMode.RETRY,
            batch_note=batch_note,
            retry_count=0,
        )

        self.logger.info(
            "文档重试已入队",
            document_id=document_id,
            previous_task_id=latest_task.id,
        )
        return {"document": document, **task_info}

    # ---------- 文档处理共享辅助方法 ----------

    async def _validate_document_not_processing(self, document_id: int) -> Document:
        """获取文档并验证无活跃处理任务"""
        document = await self.doc_repo.get_by_id(document_id)
        if not document:
            raise DocumentNotFoundError(document_id)
        _task_repo = DocumentTaskRepository(self.session)
        # FOR UPDATE 读活跃任务行：本查询之后的 enqueue_process_document 会再拿
        # 文档行锁，锁序 document→task 与入队口一致；用锁读保证与本事务快照无关。
        active_task = await _task_repo.lock_active_by_document_id(document_id)
        if active_task:
            raise DocumentAlreadyProcessingError(document_id)
        return document

    async def _enqueue_document_processing(
        self,
        document: Document,
        log_label: str = "处理",
        *,
        batch_id: int | None = None,
        batch_creator_id: int | None = None,
        batch_action: BatchAction = BatchAction.PROCESS,
        process_mode: TaskProcessMode = TaskProcessMode.PROCESS,
        batch_note: str | None = None,
        retry_count: int = 0,
        pipeline_config_override: dict | None = None,
    ):
        """创建任务记录并入队文档处理。"""
        from novamind.features.knowledge_space.services.document_task_tracking import (
            is_document_actively_processing,
            purge_document_jobs,
        )


        if await is_document_actively_processing(document.id):
            # tracker/arq 层显示活跃，但能走到这里说明调用方先做的 DB 活跃任务校验已通过。
            # 复核 DB 区分两种情况（DB 任务行是唯一事实源）：
            # 1. 并发竞态/真实排队——此时 DB 已出现活跃任务行 → 仍按「正在处理」拒绝；
            # 2. job 所属任务行已终结、仅 arq 层残留僵尸 job（worker 崩溃/孤儿恢复未清理，
            #    doc 574 事故）→ 清理后放行，避免文档被永久锁死无法重试。
            # 复核用 FOR UPDATE 读：普通读受本事务 RR 快照限制，看不到并发事务
            # 刚提交的 PENDING 任务行 → 会误把活 job 当僵尸清掉，任务永久 PENDING。
            if await DocumentTaskRepository(self.session).lock_active_by_document_id(document.id):
                raise DocumentAlreadyProcessingError(document.id)
            purged_job_ids = await purge_document_jobs(document.id)
            self.logger.warning(
                "检测到已终结任务残留的僵尸 arq job，已清理并放行",
                document_id=document.id,
                purged_job_ids=purged_job_ids,
            )

        kb = await self.kb_repo.get_by_id(document.kb_id)
        pipeline_config = (
            pipeline_config_override
            if pipeline_config_override is not None
            else (kb.get_config() if kb else None)
        )

        from novamind.features.knowledge_space.tasks.document_tasks import enqueue_process_document

        batch_data = None
        if batch_id is None and batch_creator_id is not None:
            batch_data = {
                "space_id": document.space_id,
                "kb_id": document.kb_id,
                "creator_id": batch_creator_id,
                "action": batch_action,
                "pipeline_config": pipeline_config,
                "total_count": 1,
                "note": batch_note,
            }
        return await enqueue_process_document(
            document_id=document.id,
            kb_id=document.kb_id,
            space_id=document.space_id,
            batch_id=batch_id,
            process_mode=process_mode,
            pipeline_config=pipeline_config,
            retry_count=retry_count,
            trace_id=_current_trace_id(),
            session=self.session,
            batch_data=batch_data,
        )

    def _task_backend(self) -> str:
        """解析管道派发后端（task_queue.backend：arq | stream）。"""
        from novamind.setting.yaml_config import get_config

        return get_config().task_queue.backend

    async def _enqueue_precreated_tasks(self, tasks: list["DocumentTask"]) -> dict[int, str]:
        """批量入队已预创建的任务项：enqueue 失败回滚入队映射，并返回各文档的 job ID。"""
        from novamind.shared.mq import get_arq_pool

        if not tasks:
            return {}

        backend = self._task_backend()

        if backend == "stream":
            from novamind.shared.mq.stream_queue import xadd_parse_task

            pool = await get_arq_pool()
            enqueued: list[tuple[int, int, str]] = []
            try:
                for task in tasks:
                    message_id = await xadd_parse_task(pool, {
                        "task_id": task.id,
                        "document_id": task.document_id,
                        "kb_id": task.kb_id,
                        "space_id": task.space_id,
                        "process_mode": int(task.process_mode or 0),
                        "retry_count": int(task.retry_count or 0),
                        "trace_id": _current_trace_id(),
                    })
                    from novamind.core.middleware import metrics as pipeline_metrics
                    pipeline_metrics.inc("tasks_enqueued")
                    task.job_id = message_id
                    enqueued.append((task.id, task.document_id, message_id))

                await self.session.commit()
                return {task_id: job_id for task_id, _, job_id in enqueued}
            except Exception:
                await self.session.rollback()
                raise

        from arq.jobs import Job
        from novamind.features.knowledge_space.services.document_task_tracking import (
            bind_job_to_document,
            unbind_job,
        )
        from novamind.shared.mq import get_arq_pool


        pool = await get_arq_pool()
        enqueued: list[tuple[int, int, str]] = []
        try:
            for task in tasks:
                job_id = f"doc-task-{task.id}"
                job = await pool.enqueue_job(
                    "process_document_task",
                    document_id=task.document_id,
                    kb_id=task.kb_id,
                    space_id=task.space_id,
                    trace_id=_current_trace_id(),
                    _job_id=job_id,
                )
                if job is None:
                    raise RuntimeError(f"批量任务入队失败: task_id={task.id}")
                from novamind.core.middleware import metrics as pipeline_metrics
                pipeline_metrics.inc("tasks_enqueued")
                task.job_id = job.job_id
                enqueued.append((task.id, task.document_id, job.job_id))

            await self.session.commit()

            for _, document_id, job_id in enqueued:
                await bind_job_to_document(document_id, job_id)

            return {task_id: job_id for task_id, _, job_id in enqueued}
        except Exception:
            await self.session.rollback()
            for _, document_id, job_id in enqueued:
                try:
                    job = Job(job_id, pool, _deserializer=pool.job_deserializer)
                    await job.abort(timeout=0)
                except Exception:
                    self.logger.warning(
                        "批量入队回滚时取消 job 失败", document_id=document_id, job_id=job_id
                    )
                try:
                    await unbind_job(document_id)
                except Exception:
                    self.logger.warning(
                        "批量入队回滚时清理任务映射失败", document_id=document_id, job_id=job_id
                    )
            raise

    async def _cancel_batch_enqueue(
        self, batch_id: int, task_ids: list[int], error_message: str
    ) -> None:
        """入队失败兜底：用独立会话把批次与任务项标记 CANCELLED 并写错误信息。"""
        from novamind.core.database.database import get_db_session
        from novamind.features.knowledge_space.models.document_task import DocumentTask, TaskStatus
        from novamind.features.knowledge_space.models.document_task_batch import (
            BatchStatus,
            DocumentTaskBatch,
        )
        from sqlalchemy import update

        async with get_db_session() as session:
            if task_ids:
                await session.execute(
                    update(DocumentTask)
                    .where(DocumentTask.id.in_(task_ids))
                    .values(
                        status=TaskStatus.CANCELLED,
                        error_message=f"[批量入队失败] {error_message[:300]}",
                        completed_at=now_china(),
                    )
                )
            await session.execute(
                update(DocumentTaskBatch)
                .where(DocumentTaskBatch.id == batch_id)
                .values(
                    status=BatchStatus.FAILED,
                    error_message=f"[批量入队失败] {error_message[:300]}",
                    completed_at=now_china(),
                )
            )
            await session.commit()
