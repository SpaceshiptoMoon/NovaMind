"""文档处理 arq 任务函数与宿主编排：入队/重试观测/终态通知/自愈对账。"""
import traceback
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
from novamind.core.middleware import metrics as pipeline_metrics
from novamind.features.knowledge_ops.services.new_version_detector import (
    detect_new_version_suggestions,
)
from novamind.features.knowledge_space.services.search_cache import invalidate_kb_search_cache
from novamind.shared.logging import get_logger
from novamind.shared.mq.exceptions import TransientBusyError
from novamind.shared.utils.time_utils import now_china
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

if TYPE_CHECKING:
    from novamind.features.knowledge_space.models.document import Document
    from novamind.features.knowledge_space.models.document_task import DocumentTask
    from novamind.features.knowledge_space.repository.document_task_batch_repository import (
        DocumentTaskBatchRepository,
    )


def _get_task_queue_max_tries() -> int:
    """统一读取任务队列最大尝试次数，避免 worker / 启动恢复阈值不一致。"""
    from novamind.setting.yaml_config import get_config

    return get_config().task_queue.max_tries


def _get_task_backend() -> str:
    """解析管道派发后端（task_queue.backend：arq | stream）。"""
    from novamind.setting.yaml_config import get_config

    return get_config().task_queue.backend


def _get_task_queue_retry_delay_seconds() -> int:
    """统一读取任务队列重试间隔。"""
    from novamind.setting.yaml_config import get_config

    return get_config().task_queue.retry_base_delay


def _build_retry_observability(max_tries: int, retry_count: int) -> dict:
    """组装重试观测字段（最大次数/已试/剩余/延迟秒数），写入任务进度便于排查。"""
    retry_delay_seconds = _get_task_queue_retry_delay_seconds()
    remaining_retry_count = max(max_tries - retry_count, 0)
    return {
        "max_tries": max_tries,
        "retry_count": retry_count,
        "retry_delay_seconds": retry_delay_seconds,
        "remaining_retry_count": remaining_retry_count,
        "total_attempts": max_tries,
        "completed_attempts": min(retry_count + 1, max_tries),
    }


async def _notify_document_terminal(
    status: str,
    *,
    user_id: int,
    document_id: int,
    space_id: int,
    kb_id: int,
    filename: str,
    detail: str = "",
) -> None:
    """文档解析终态通知上传者（成功/失败/取消，重试中间态不发）。

    arq 任务侧调用：经 NotificationService.notify（独立会话），失败仅记日志不打断任务编排。
    """
    if status == "completed":
        title = f"文档「{filename}」解析完成"
        content = "文档已解析完成并可检索问答。"
    elif status == "failed":
        title = f"文档「{filename}」解析失败"
        content = detail or "解析失败，请检查文件内容或稍后重试。"
    else:  # cancelled
        title = f"文档「{filename}」已取消处理"
        content = "文档解析已被用户取消。"

    try:
        from novamind.features.notification.services.notification_service import NotificationService
        await NotificationService.notify(
            user_id=user_id,
            type="document_ready",
            title=title,
            content=content,
            link=f"/home/spaces/{space_id}/documents/{document_id}",
            extra_data={
                "document_id": document_id,
                "kb_id": kb_id,
                "space_id": space_id,
                "status": status,
            },
        )
    except Exception as e:
        logger.warning("文档终态通知发送失败", document_id=document_id, error=str(e))


async def _trigger_narrative_if_enabled(*, kb_id: int, space_id: int, document_id: int) -> None:
    """视频文档解析成功后触发叙事合成（KB.config.parsing.video.narrative_synthesis 才入队）。

    独立短会话读 KB 配置；仅 file_type 为视频族时触发。失败不影响文档任务终态。
    """
    from novamind.core.database.database import get_db_session
    from novamind.features.knowledge_space.models.document import Document
    from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBaseStatus
    from novamind.features.knowledge_space.repository.knowledge_base_repository import (
        KnowledgeBaseRepository,
    )

    async with get_db_session() as session:
        kb = await KnowledgeBaseRepository(session).get_by_id(kb_id)
        if not kb or kb.status != KnowledgeBaseStatus.ACTIVE:
            return
        video_config = ((kb.get_config() or {}).get("parsing") or {}).get("video") or {}
        if not video_config.get("narrative_synthesis"):
            return
        doc = await session.get(
            Document,
            document_id,
        )
        file_type = (getattr(doc, "file_type", "") or "").lower()
        video_exts = {"mp4", "mov", "avi", "mkv", "webm"}
        if file_type not in video_exts:
            return
        narrative_model = video_config.get("narrative_llm_model")
        # 模型归属基准传上传者（历史未传 → 任务侧默认 user_id=1 串用他人凭据）
        uploader_id = getattr(doc, "uploader_id", None)

    from novamind.features.knowledge_space.tasks.video_narrative_task import (
        enqueue_narrative_synthesis,
    )

    job_id = await enqueue_narrative_synthesis(
        space_id=space_id, kb_id=kb_id, document_id=document_id,
        llm_model=narrative_model,
        user_id=uploader_id,
    )
    if job_id:
        logger.info("视频叙事合成已入队", kb_id=kb_id, document_id=document_id, job_id=job_id)


async def _trigger_wiki_ingest_if_enabled(*, kb_id: int, space_id: int, document_id: int) -> None:
    """文档解析成功后触发 wiki 生成（KB.config.wiki.enabled 才入队）。

    独立短会话读 KB 配置；REPROCESS/RETRY 成功同样到达此处，增量合并幂等。
    """
    from novamind.core.database.database import get_db_session
    from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBaseStatus
    from novamind.features.knowledge_space.repository.knowledge_base_repository import (
        KnowledgeBaseRepository,
    )

    async with get_db_session() as session:
        kb = await KnowledgeBaseRepository(session).get_by_id(kb_id)
        if not kb or kb.status != KnowledgeBaseStatus.ACTIVE:
            return
        wiki_config = (kb.get_config() or {}).get("wiki") or {}
        if not wiki_config.get("enabled"):
            return

    from novamind.features.knowledge_space.tasks.wiki_tasks import enqueue_wiki_ingest

    job_id = await enqueue_wiki_ingest(kb_id=kb_id, space_id=space_id, document_id=document_id)
    if job_id:
        logger.info("wiki 生成已入队", kb_id=kb_id, document_id=document_id, job_id=job_id)


async def process_document_task(
    ctx: dict,
    document_id: int,
    kb_id: int,
    space_id: int,
    trace_id: str | None = None,
) -> None:
    """
    arq 任务函数：执行完整的文档处理 pipeline

    流程：
    1. 打开独立 DB session
    2. 标记文档状态为 PROCESSING
    3. 从 MinIO 下载文件
    4. 解析 → 切割 → 向量化 → 问题生成 → ES 索引
    5. 标记文档状态为 COMPLETED
    6. 失败时 arq 自动重试
    7. 最终失败时执行事务补偿

    Args:
        ctx: arq 上下文
        document_id: 文档 ID
        kb_id: 知识库 ID
        space_id: 空间 ID
        trace_id: 入队请求的追踪 id（enqueue 侧从日志上下文取出随 job 传递）。
            缺失时 worker 日志沿用 "no-trace"——API→worker 的 trace 链路曾全程
            断裂，异步解析日志只能靠 document_id 人工串联（批次 5 贯通）。
    """
    from novamind.core.database.database import get_db_session
    from novamind.features.knowledge_space.models.document_task import TaskStatus
    from novamind.features.knowledge_space.repository.document_repository import DocumentRepository
    from novamind.features.knowledge_space.repository.document_task_batch_repository import (
        DocumentTaskBatchRepository,
    )
    from novamind.features.knowledge_space.repository.document_task_repository import (
        DocumentTaskRepository,
    )
    from novamind.features.knowledge_space.services.document_pipeline import (
        execute_document_pipeline,
    )
    from novamind.features.knowledge_space.services.document_task_tracking import unbind_job
    from novamind.features.knowledge_space.services.pipeline_steps import (
        DocumentCancelledError,
    )
    from novamind.features.user.services.model_config_service import ModelConfigService


    job_id = ctx.get("job_id", "unknown")

    if trace_id:
        # API 请求的 trace_id 随 job 参数传入并绑定本协程日志上下文（arq 每
        # job 独立 asyncio task，contextvars 天然隔离，无需 unbind）
        structlog.contextvars.bind_contextvars(trace_id=trace_id)

    logger.info(
        "arq 任务开始：文档处理",
        document_id=document_id,
        job_id=job_id,
    )

    async with get_db_session() as session:
        doc_repo = DocumentRepository(session)
        task_repo = DocumentTaskRepository(session)
        batch_repo = DocumentTaskBatchRepository(session)

        # 1. 幂等性校验：仅处理合法状态的任务
        task = await task_repo.get_by_job_id(job_id) if job_id != "unknown" else None
        if not task:
            task = await task_repo.get_by_document_id(document_id)
        if not task:
            logger.warning("任务不存在，跳过处理", document_id=document_id)
            await unbind_job(document_id)
            return

        task_batch_id = task.batch_id
        task_retry_count = task.retry_count or 0

        if task.status not in (
            TaskStatus.PENDING,
            TaskStatus.FAILED,
            TaskStatus.PROCESSING,
        ):
            logger.warning(
                "任务状态不允许处理，跳过",
                document_id=document_id,
                status=task.status,
            )
            await unbind_job(document_id)
            return

        # 加载文档（用于获取存储信息和文件名）
        document = await doc_repo.get_by_id(document_id)
        if not document:
            logger.warning("文档不存在，跳过处理", document_id=document_id)
            await unbind_job(document_id)
            return

        # 2. 标记处理中
        task.mark_processing()
        await session.commit()
        if task.batch_id:
            await batch_repo.refresh_summary(task.batch_id)
            await session.commit()

        # 在首次 commit 后立即固化终态通知入参：后续 rollback 会 expire 实例，
        # rollback 后再访问 document.uploader_id / filename 触发属性 refresh，
        # async 会话下抛 MissingGreenlet，终态通知随之中断。
        notify_ctx = {
            "user_id": document.uploader_id,
            "document_id": document_id,
            "space_id": space_id,
            "kb_id": kb_id,
            "filename": document.filename,
        }

        try:
            # 全量清理仅 REPROCESS 触发：REPROCESS 语义是「配置可能已变，全部重做」，
            # 必须清空所有旧产物（ES 分块 + MinIO 各前缀 + 快照指针）。
            # RETRY/PROCESS/arq 自动重试/孤儿恢复不再预删任何产物——由管道指纹决定
            # 续跑（指纹匹配复用快照）或失效重建（指纹不匹配时管道内级联失效），
            # 保证 embedding 阶段失败的重试不重跑已成功的昂贵解析（VLM/OCR/ASR）。
            force_full_reset = await _resolve_force_full_reset(task, batch_repo)

            if force_full_reset:
                await _reprocess_full_reset(
                    session, document,
                    document_id=document_id, space_id=space_id, job_id=job_id,
                )

            # 3. 从 MinIO 流式下载到本地临时文件 + 4. 执行核心 pipeline。
            # 下载与 pipeline 共用本 except：对象丢失（NoSuchKey/NoSuchBucket）直接
            # 永久终判给直达文案，非 S3 错误原样 re-raise，MemoryError 池重建等
            # 下游分流不受影响。
            downloaded_path: str | None = None
            from novamind.features.knowledge_space.exceptions import PermanentProcessingError

            try:
                downloaded_path = await _download_document_to_tmp(document)

                # 4. 执行核心 pipeline
                # worker 入口点构造具体 ModelConfigService 作为 ModelConfigPort 注入
                # （worker 属于宿主装配层，允许构造具体类；document_pipeline 内部零具体类导入）
                bg_model_config_port = ModelConfigService(session)
                result = await execute_document_pipeline(
                    session=session,
                    document_id=document_id,
                    kb_id=kb_id,
                    space_id=space_id,
                    filename=document.filename,
                    task=task,
                    model_config_port=bg_model_config_port,
                    file_path=downloaded_path,
                )
            except Exception as dl_exc:  # noqa: BLE001
                # 对象丢失（DB 记录在、MinIO 对象不在，如存储被清理）：重试不可能
                # 让键名长出来——直接永久终判给直达文案，不烧 arq 重试次数
                #（doc 96 实测：NoSuchKey 被当可重试错误，白烧 max_tries 次）。
                # 与「缺定位信息」守卫同款永久语义。getattr 判定避开 S3Error
                # 的模块级 import（本文件下载段为懒 import 风格）。
                if getattr(dl_exc, "code", None) in ("NoSuchKey", "NoSuchBucket"):
                    raise PermanentProcessingError(
                        document_id=document_id,
                        error_message=(
                            f"文档 {document.filename} 的存储对象不存在"
                            "（可能已被清理），请重新上传该文档"
                        ),
                    ) from dl_exc
                raise
            finally:
                # 下载中途失败时临时文件由 _download_document_to_tmp 自行清理
                # （此时 downloaded_path 仍为 None，此处跳过）
                if downloaded_path is not None:
                    Path(downloaded_path).unlink(missing_ok=True)

            # 5-9. 成功收尾：标记完成/批次摘要/缓存失效/解绑/通知/下游触发
            await _finalize_document_success(
                session, task, batch_repo, result,
                document_id=document_id, kb_id=kb_id, space_id=space_id, job_id=job_id,
                notify_ctx=notify_ctx,
            )

        except DocumentCancelledError:
            # 用户主动取消
            logger.info("文档处理被用户取消", document_id=document_id, job_id=job_id)
            await _rollback_session_safely(session, document_id=document_id, job_id=job_id)
            await _handle_cancellation(document_id, space_id)
            await _unbind_job_safely(document_id, job_id=job_id)
            # 终态通知上传者
            await _notify_document_terminal(
                "cancelled",
                **notify_ctx,
            )

        except TransientBusyError as asr_busy:
            # 本地 ASR 忙碌（正在转写其它音频），不是错误，延后重入队。
            # 释放当前 Worker 槽位给其它文档任务，避免全部 Worker 卡在 ASR 排队。
            # 捕获中立基类，defer_seconds 由异常携带，worker 不感知 ASR 语义。
            asr_defer_seconds = getattr(asr_busy, "defer_seconds", 30)
            logger.info(
                "本地 ASR 忙碌，任务延后重入队",
                document_id=document_id,
                job_id=job_id,
                defer_seconds=asr_defer_seconds,
            )
            await _rollback_session_safely(session, document_id=document_id, job_id=job_id)

            # 任务状态回退到 PENDING，不累加重试次数
            task.status = TaskStatus.PENDING
            task.started_at = None
            task.step_progress = None  # 延迟重跑从干净节点日志开始（防新旧两轮混线）
            task.error_message = f"[ASR 忙碌，{asr_defer_seconds}s 后重试] {asr_busy.message}"
            await session.commit()

            # 解绑旧 job 映射，让新 job 可以绑定（失败不阻断重新入队，残留由活跃检查自愈）
            await _unbind_job_safely(document_id, job_id=job_id)

            # 延迟重新入队（用 arq 的 _defer_ 参数实现延迟投递）
            from novamind.features.knowledge_space.services.document_task_tracking import (
                bind_job_to_document,
            )
            from novamind.shared.mq import get_arq_pool

            pool = await get_arq_pool()
            new_job = await pool.enqueue_job(
                "process_document_task",
                document_id=document_id,
                kb_id=kb_id,
                space_id=space_id,
                trace_id=structlog.contextvars.get_contextvars().get("trace_id"),
                _defer_by=asr_defer_seconds,
            )
            if new_job:
                await bind_job_to_document(document_id, new_job.job_id)
                logger.info(
                    "ASR 忙碌任务已重新入队",
                    document_id=document_id,
                    old_job_id=job_id,
                    new_job_id=new_job.job_id,
                    defer_seconds=asr_defer_seconds,
                )
            else:
                logger.warning(
                    "ASR 忙碌任务重新入队失败，任务将在 PENDING 状态等待恢复",
                    document_id=document_id,
                )

        except Exception as e:
            logger.error(
                "arq 任务失败：文档处理异常",
                document_id=document_id,
                job_id=job_id,
                error=str(e),
                traceback=traceback.format_exc(),
            )

            if isinstance(e, MemoryError):
                # doc 574 事故三（2026-09-08）：OOM 击穿 session.close（greenlet
                # 中断）后，损坏的 MySQL 连接留在池内，下一次自动重试在坏连接
                # 上首个查询永久挂起，任务卡"处理中"直到 job_timeout。连接池
                # 经历过 MemoryError 即不可信，必须先重建再走重试/终态标记
                # （两者都开新会话，正好落到重建后的干净池上）。
                from novamind.core.database.database import dispose_engine_safely
                disposed = await dispose_engine_safely()
                logger.error(
                    "内存耗尽，已重建数据库连接池",
                    document_id=document_id,
                    job_id=job_id,
                    disposed=disposed,
                )

            # 判断是否为最后一次重试
            job_try = ctx.get("job_try", 1)
            max_tries = ctx.get("task_queue_max_tries", ctx.get("max_tries", _get_task_queue_max_tries()))
            retry_delay_seconds = ctx.get("retry_delay_seconds", _get_task_queue_retry_delay_seconds())
            retry_meta = _build_retry_observability(max_tries, task_retry_count)

            # 永久性错误分流：配置缺失/文件损坏/模型输出无效等确定性失败，
            # 重试不可能成功——直接终判，不再白烧 max_tries-1 次重试（每次
            # 重下文件、重付 VLM/OCR/ASR 调用）。瞬时错误（网络/限流）不变，
            # 仍走下方 job_try < max_tries 的 raise Retry 分支。
            from novamind.features.knowledge_space.exceptions import PermanentProcessingError

            # 额度类错误与永久错误同判（红队多模态审查实测：DashScope 403
            # 免费额度耗尽被当可重试，白烧 2 次重试每次同败——额度不会自愈，
            # 「换有额度的模型」的修复经配置重试路径生效，重试本身无意义）
            from novamind.shared.ai_models.errors import ModelQuotaError

            if isinstance(e, (PermanentProcessingError, ModelQuotaError)):
                # 永久性错误（含额度类）：跳过重试直接终判
                logger.warning(
                    "永久性错误，跳过重试直接终判",
                    document_id=document_id,
                    job_id=job_id,
                    error=str(e),
                )
                await _rollback_session_safely(session, document_id=document_id, job_id=job_id)
                await _ensure_mark_failed(document_id, str(e), job_id=job_id, max_tries=max_tries, retry_count=task_retry_count)
                await _unbind_job_safely(document_id, job_id=job_id)
                await _notify_document_terminal(
                    "failed",
                    **notify_ctx,
                    detail=str(e)[:200],
                )
                return
            if job_try >= max_tries:
                # 最终失败：先回滚 pipeline 残留变更，再标记 FAILED。
                # 回滚用安全版：内存耗尽时 rollback 自身可能 MemoryError，
                # 不能让它冲掉 _ensure_mark_failed（标记走独立会话/裸 SQL，不依赖本会话）
                await _rollback_session_safely(session, document_id=document_id, job_id=job_id)

                # 强制标记 FAILED（优先用独立 session，兜底用 raw SQL；内部三层兜底不会抛出）
                await _ensure_mark_failed(document_id, f"[已重试最大次数] {e}", job_id=job_id, max_tries=max_tries, retry_count=task_retry_count)
                # 批次摘要刷新走主会话，会话可能已不可用——失败只告警，不影响任务终态
                try:
                    if task_batch_id:
                        refreshed = await task_repo.get_by_job_id(job_id) if job_id != "unknown" else None
                        if not refreshed:
                            refreshed = await task_repo.get_by_document_id(document_id)
                        if refreshed and refreshed.batch_id:
                            await batch_repo.refresh_summary(refreshed.batch_id)
                            await session.commit()
                except Exception as summary_err:
                    logger.warning(
                        "批次摘要刷新失败",
                        document_id=document_id,
                        job_id=job_id,
                        error=str(summary_err),
                    )

                # 清理 ES 残留数据（非关键，失败不影响状态）
                try:
                    from novamind.shared.storage.client_factory import ClientFactory
                    es_client = await ClientFactory.get_elasticsearch_client()
                    await es_client.delete_document_chunks(
                        space_id=space_id,
                        document_id=document_id,
                    )
                except Exception as cleanup_err:
                    logger.warning("清理 ES 数据失败", document_id=document_id, error=str(cleanup_err))

                await _unbind_job_safely(document_id, job_id=job_id)
                # 最终失败不再 raise，避免 arq 尝试无效重试
                # 终态通知上传者（重试中间态不发，只在最终失败时发）
                await _notify_document_terminal(
                    "failed",
                    **notify_ctx,
                    detail=str(e)[:200],
                )
            else:
                current_retry_count = task_retry_count + 1
                next_retry_at = now_china() + timedelta(seconds=retry_delay_seconds)
                logger.warning(
                    "arq 任务失败，准备自动重试",
                    document_id=document_id,
                    job_id=job_id,
                    job_try=job_try,
                    next_retry_at=next_retry_at,
                    **retry_meta,
                )
                # 回滚 + 标记重试都不允许阻断 raise Retry：doc 574 事故二中
                # rollback 因 MemoryError 再抛，Retry 没抛出 → arq 按未声明重试的
                # 裸异常直接终判 → 任务行卡 PROCESSING 成孤儿。标记失败也不阻断：
                # 任务行留在 PROCESSING，下次尝试的幂等校验照样放行重跑。
                await _rollback_session_safely(session, document_id=document_id, job_id=job_id)
                try:
                    await _mark_retrying(
                        document_id=document_id,
                        retry_count=current_retry_count,
                        max_tries=max_tries,
                        retry_delay_seconds=retry_delay_seconds,
                        error_message=str(e),
                        job_id=job_id,
                    )
                except Exception as mark_err:
                    logger.warning(
                        "标记自动重试状态失败，仍交由 arq 重试",
                        document_id=document_id,
                        job_id=job_id,
                        error=str(mark_err),
                    )
                from arq import Retry
                pipeline_metrics.inc("retries_scheduled")
                raise Retry(retry_delay_seconds)


async def _resolve_force_full_reset(task: "DocumentTask", batch_repo: "DocumentTaskBatchRepository") -> bool:
    """判定是否 REPROCESS 全量清理。

    任务级 process_mode=REPROCESS，或所属批次 action=REPROCESS 时成立；
    RETRY/PROCESS 一律返回 False（续跑/失效由管道指纹接管）。
    """
    from novamind.features.knowledge_space.models.document_task import TaskProcessMode
    from novamind.features.knowledge_space.models.document_task_batch import BatchAction

    if task.process_mode == TaskProcessMode.REPROCESS:
        return True
    if task.batch_id:
        batch = await batch_repo.get_by_id(task.batch_id)
        if batch and batch.action == BatchAction.REPROCESS:
            return True
    return False


async def _reprocess_full_reset(
    session: AsyncSession,
    document: "Document",
    *,
    document_id: int,
    space_id: int,
    job_id: str,
) -> None:
    """REPROCESS 全量清理：wiki 生成清洗 + ES 分块删除 + MinIO 旧产物清理。

    wiki 清洗与 MinIO 前缀清理失败仅告警不阻断（能力缺失方向安全）；
    ES 分块清不掉即抛永久错误终判——旧块残留进检索是错误结果方向。

    Raises:
        PermanentProcessingError: 旧 ES 分块清理失败（可手动 RETRY 重走清理）。
    """
    # reparse 队列卫生（对齐 WeKnora scrubWikiPendingIngest）：
    # 取消本文档 pending/running 的 wiki 生成（含 arq 层 job 键
    # 手术），防旧分块触发的生成烧 LLM。不写墓碑不删页——页面
    # 去留由解析成功后新一轮 ingest 的合并更新接管。
    try:
        from novamind.features.knowledge_space.tasks.wiki_tasks import (
            scrub_pending_wiki_ingest,
        )

        await scrub_pending_wiki_ingest(
            session, document_id, "文档重新解析，取消本轮 wiki 生成",
        )
        await session.commit()
    except Exception as wiki_scrub_err:
        logger.warning(
            "reparse 前清洗 pending wiki 生成失败（不阻断）",
            document_id=document_id, error=str(wiki_scrub_err),
        )

    try:
        from novamind.features.knowledge_space.exceptions import (
            PermanentProcessingError,
        )
        from novamind.shared.storage.client_factory import ClientFactory
        es_client = await ClientFactory.get_elasticsearch_client()
        await es_client.delete_document_chunks(
            space_id=space_id,
            document_id=document_id,
        )
        logger.info("重新处理前已清除旧 ES 分块", document_id=document_id, job_id=job_id)
    except PermanentProcessingError:
        raise
    except Exception as cleanup_err:
        # REPROCESS 语义 = 全量重建。旧 ES 分块清不掉就不能进管道：
        # 若新解析分块数变少，旧 chunk 残留进检索且无人再清（错误结果
        # 方向）。永久错误终判 FAILED，可手动 RETRY（重试同样走
        # REPROCESS 全量清理），与"失败方向必须安全"一致。
        logger.error(
            "重新处理前清除旧 ES 分块失败，任务置失败（可手动 RETRY）",
            document_id=document_id, error=str(cleanup_err),
        )
        raise PermanentProcessingError(
            document_id=document_id,
            error_message=f"重处理前清理旧 ES 分块失败: {cleanup_err}",
        ) from cleanup_err

    # 清理 MinIO 旧帧目录（{base_object}_frames/ 前缀）：视频重处理时帧数/idx 可能
    # 变化，主对象覆盖但高序号旧帧成孤儿；delete_document_chunks 只清 ES 不清 MinIO。
    try:
        from novamind.shared.storage.client_factory import ClientFactory
        frame_storage_info = document.get_storage_info()
        frame_bucket = frame_storage_info.get("minio_bucket")
        frame_base = frame_storage_info.get("minio_object_name")
        if frame_bucket and frame_base:
            minio_client = await ClientFactory.get_minio_client()
            deleted = await minio_client.delete_objects_by_prefix(
                frame_bucket, f"{frame_base}_frames/",
            )
            if deleted:
                logger.info(
                    "重处理前已清理旧视频帧", document_id=document_id,
                    deleted_frames=deleted,
                )
            # 同时清理 PDF figure 图片目录（{base_object}_figures/ 前缀）
            deleted_figures = await minio_client.delete_objects_by_prefix(
                frame_bucket, f"{frame_base}_figures/",
            )
            if deleted_figures:
                logger.info(
                    "重处理前已清理旧 PDF figure 图片", document_id=document_id,
                    deleted_figures=deleted_figures,
                )
            # 同步清理解析全文目录（{base_object}_parsed/ 前缀）：
            # 重处理会重新生成 full_text.md，清理避免旧解析产物残留。
            deleted_parsed = await minio_client.delete_objects_by_prefix(
                frame_bucket, f"{frame_base}_parsed/",
            )
            if deleted_parsed:
                logger.info(
                    "重处理前已清理旧解析全文", document_id=document_id,
                    deleted_parsed=deleted_parsed,
                )
            # 清理管道快照目录（{base_object}_artifacts/ 前缀）+ storage 快照指针：
            # REPROCESS 全量重做，旧切分/向量快照不应残留。
            from novamind.engines.document.contracts import artifacts_dir_name

            deleted_artifacts = await minio_client.delete_objects_by_prefix(
                frame_bucket, f"{artifacts_dir_name(frame_base)}/",
            )
            if deleted_artifacts:
                logger.info(
                    "重处理前已清理旧管道快照", document_id=document_id,
                    deleted_artifacts=deleted_artifacts,
                )
            if document.storage and document.storage.get("pipeline_snapshots"):
                document.storage = {
                    **document.storage,
                    "pipeline_snapshots": {},
                }
                await session.commit()
    except Exception as frame_cleanup_err:
        logger.warning(
            "重处理前清理旧视频帧/figure 图片失败", document_id=document_id, error=str(frame_cleanup_err),
        )


async def _download_document_to_tmp(document: "Document") -> str:
    """从 MinIO 流式下载文档到本地临时文件（8MB 分块写盘，不进内存）。

    大视频（2GB 级）整包 download_document 会把 worker 内存打穿；
    管道按 file_path 消费（视频透传路径/图像音频按需 read_bytes/文本直接
    复用）。成功返回临时文件路径，由调用方 finally 统一清理；下载中途
    失败由本函数自行清理不留半截文件。

    Raises:
        PermanentProcessingError: storage 缺少 MinIO 定位信息（重试无益）。
        DocumentProcessingError: 下载内容为空（0 字节）。
    """
    from novamind.features.knowledge_space.exceptions import (
        DocumentProcessingError,
        PermanentProcessingError,
    )
    storage_info = document.get_storage_info()
    # 边界守卫：无 MinIO 定位信息（桶/对象键）时下载必然失败，且重试
    # 不会让键名长出来——判永久性错误直接终判，而非把 None 透传给
    # MinIO SDK 换来正则匹配 TypeError 的隐晦堆栈。
    if not storage_info.get("minio_bucket") or not storage_info.get("minio_object_name"):
        raise PermanentProcessingError(
            document_id=document.id,
            error_message=(
                f"文档 {document.filename} 缺少对象存储定位信息"
                "（storage.minio_bucket/minio_object_name），无法下载解析"
            ),
        )

    from novamind.shared.storage.client_factory import ClientFactory
    minio_client = await ClientFactory.get_minio_client()

    import tempfile as _tempfile

    from novamind.setting.yaml_config import get_config as _get_config
    download_dir = _get_config().knowledge_base.parsing.download_tmp_dir or None
    _dl_tmp = _tempfile.NamedTemporaryFile(
        suffix=f".{document.file_type or 'bin'}", delete=False, dir=download_dir,
    )
    downloaded_path = _dl_tmp.name
    _dl_tmp.close()
    try:
        downloaded_bytes = await minio_client.download_document_to_file(
            bucket_name=storage_info.get("minio_bucket"),
            object_name=storage_info.get("minio_object_name"),
            dest_path=downloaded_path,
        )
    except Exception:
        # 下载失败不留半截临时文件（异常继续上抛，与原内联 finally 清理同效）
        Path(downloaded_path).unlink(missing_ok=True)
        raise
    if downloaded_bytes <= 0:
        Path(downloaded_path).unlink(missing_ok=True)
        raise DocumentProcessingError(
            document_id=document.id,
            error_message=f"文档 {document.filename} 下载内容为空（0 字节）",
        )
    return downloaded_path


async def _finalize_document_success(
    session: AsyncSession,
    task: "DocumentTask",
    batch_repo: "DocumentTaskBatchRepository",
    result: dict[str, Any],
    *,
    document_id: int,
    kb_id: int,
    space_id: int,
    job_id: str,
    notify_ctx: dict[str, Any],
) -> None:
    """成功收尾：标记完成 → 批次摘要 → 失效缓存 → 解绑 → 通知 → 下游触发。

    各下游触发（wiki/叙事/新版识别）失败均只告警，不影响已完成的任务终态。
    """
    # 5. 成功：标记任务完成
    pipeline_metrics.inc("documents_completed")
    task.mark_completed(result)
    await session.commit()
    if task.batch_id:
        await batch_repo.refresh_summary(task.batch_id)
        await session.commit()

    # 6. 失效搜索缓存（旁路入口统一走 search_cache；失败在 helpers 层
    #    告警 + TTL 兜底，此处仅在确有删除时报成功，不误报）
    deleted = await invalidate_kb_search_cache(kb_id)
    if deleted:
        logger.info("搜索缓存已失效", kb_id=kb_id, deleted=deleted)

    # 7. 移除追踪映射（任务已 COMMIT 成功，unbind 失败不应让 arq 把
    #    已完成的 job 标记为失败；残留映射由活跃检查自愈）
    await _unbind_job_safely(document_id, job_id=job_id)
    logger.info("arq 任务完成：文档处理成功", document_id=document_id, job_id=job_id)
    # 终态通知上传者（commit 后）
    await _notify_document_terminal(
        "completed",
        **notify_ctx,
    )

    # 8. Wiki 生成触发（KB 开启 wiki 才入队；失败不影响文档任务终态）
    try:
        await _trigger_wiki_ingest_if_enabled(
            kb_id=kb_id, space_id=space_id, document_id=document_id,
        )
    except Exception as wiki_err:
        logger.warning(
            "wiki 生成入队失败（不影响文档任务）",
            document_id=document_id, kb_id=kb_id, error=str(wiki_err),
        )

    # 8b. 视频叙事合成触发（KB 开启 narrative_synthesis 且为视频族才入队）
    try:
        await _trigger_narrative_if_enabled(
            kb_id=kb_id, space_id=space_id, document_id=document_id,
        )
    except Exception as narrative_err:
        logger.warning(
            "视频叙事合成入队失败（不影响文档任务）",
            document_id=document_id, kb_id=kb_id, error=str(narrative_err),
        )

    # 9. kb-ops 新版识别（B2 旁路：判定失败不影响上传；只建议不自动）
    try:
        await detect_new_version_suggestions(
            space_id=space_id, kb_id=kb_id, new_doc_id=document_id,
        )
    except Exception as nv_err:
        logger.warning(
            "新版识别判定异常（已忽略）",
            document_id=document_id, kb_id=kb_id, error=str(nv_err),
        )


async def _mark_retrying(
    document_id: int,
    retry_count: int,
    max_tries: int,
    retry_delay_seconds: int,
    error_message: str,
    *,
    job_id: str | None = None,
) -> None:
    """把任务项更新为自动重试中的可见状态。"""
    from novamind.core.database.database import get_db_session
    from novamind.features.knowledge_space.models.document_task import TaskStatus
    from novamind.features.knowledge_space.repository.document_task_batch_repository import (
        DocumentTaskBatchRepository,
    )
    from novamind.features.knowledge_space.repository.document_task_repository import (
        DocumentTaskRepository,
    )

    async with get_db_session() as session:
        repo = DocumentTaskRepository(session)
        batch_repo = DocumentTaskBatchRepository(session)
        task = await repo.get_by_job_id(job_id) if job_id else None
        if not task:
            task = await repo.get_by_document_id(document_id)
        if not task:
            return

        task.retry_count = retry_count
        task.status = TaskStatus.PENDING
        task.step_progress = None  # 自动重试从干净节点日志开始（防新旧两轮混线）
        task.error_message = f"[自动重试 {retry_count}/{max_tries}, 间隔 {retry_delay_seconds}s] {error_message[:300]}"
        task.queued_at = now_china()
        task.started_at = None
        task.completed_at = None
        if task.batch_id:
            await batch_repo.refresh_summary(task.batch_id)
        await session.commit()


async def _rollback_session_safely(session: AsyncSession, *, document_id: int, job_id: str | None) -> None:
    """回滚会话；失败不抛出。

    整机内存耗尽时 rollback 自身要分配内存，可能再抛 MemoryError（doc 574 事故二）：
    它一旦冲出异常处理器，`raise Retry` / 标记 FAILED 都不会执行，arq 按未声明
    重试的裸异常直接终判，任务行被留在 PROCESSING 成孤儿。故回滚只尽力而为，
    绝不阻断后续终态动作（标记用的是独立会话/裸 SQL，不依赖本会话可用）。
    """
    try:
        await session.rollback()
    except Exception as rollback_err:
        logger.warning(
            "会话回滚失败，继续执行任务终态标记",
            document_id=document_id,
            job_id=job_id,
            error=str(rollback_err),
        )


async def _unbind_job_safely(document_id: int, *, job_id: str | None) -> None:
    """移除 tracker 映射；失败不抛出（残留映射由活跃检查发现终判结果时自愈清理）。"""
    from novamind.features.knowledge_space.services.document_task_tracking import unbind_job


    try:
        await unbind_job(document_id)
    except Exception as unbind_err:
        logger.warning(
            "移除任务映射失败，将由活跃检查自愈",
            document_id=document_id,
            job_id=job_id,
            error=str(unbind_err),
        )


async def _ensure_mark_failed(
    document_id: int,
    error_message: str,
    *,
    job_id: str | None = None,
    max_tries: int | None = None,
    retry_count: int | None = None,
) -> None:
    """强制将文档标记为 FAILED（三层兜底），_ensure_mark_terminal 的 FAILED 特化。"""
    from novamind.features.knowledge_space.models.document_task import TaskStatus

    pipeline_metrics.inc("documents_failed")

    await _ensure_mark_terminal(
        document_id, error_message,
        job_id=job_id, max_tries=max_tries, retry_count=retry_count,
        target_status=TaskStatus.FAILED,
    )


async def _ensure_mark_terminal(
    document_id: int,
    error_message: str,
    *,
    job_id: str | None = None,
    max_tries: int | None = None,
    retry_count: int | None = None,
    target_status: int | None = None,
) -> None:
    """
    强制将文档任务标记为终态（FAILED 或 CANCELLED），三层兜底确保状态一定更新

    1. 尝试用 ORM 独立 session 更新
    2. ORM 失败则用 raw SQL 更新
    3. 都失败则记录严重告警（等待 recover_orphan_documents 在下次启动时处理）

    target_status: 终态（TaskStatus.FAILED / TaskStatus.CANCELLED），默认 FAILED。
    双 writer 统一：取消路径必须写 CANCELLED，否则 API 侧写的 CANCELLED 会被
    worker 侧的 FAILED 覆盖（last-write-wins），终态随机且 CANCELLED 无法重试。
    """
    from novamind.features.knowledge_space.models.document_task import TaskStatus

    status = target_status if target_status is not None else TaskStatus.FAILED
    failed_msg = error_message

    # 第 1 层：ORM 独立 session
    try:
        from novamind.core.database.database import get_db_session
        from novamind.features.knowledge_space.repository.document_task_batch_repository import (
            DocumentTaskBatchRepository,
        )
        from novamind.features.knowledge_space.repository.document_task_repository import (
            DocumentTaskRepository,
        )

        async with get_db_session() as independent_session:
            repo = DocumentTaskRepository(independent_session)
            batch_repo = DocumentTaskBatchRepository(independent_session)
            task = await repo.get_by_job_id(job_id) if job_id else None
            if not task:
                task = await repo.get_by_document_id(document_id)
            if task:
                # 先把最后一个 running 节点标记为 failed + error，让节点日志显示「卡在哪个节点」
                task.mark_last_running_step_failed(error_message)
                task.status = status
                task.error_message = failed_msg
                task.completed_at = now_china()
                if task.batch_id:
                    await batch_repo.refresh_summary(task.batch_id)
                await independent_session.commit()
                logger.error(
                    "arq 任务终态标记",
                    document_id=document_id,
                    job_id=job_id,
                    retry_count=retry_count,
                    max_tries=max_tries,
                    error=error_message,
                    target_status=int(status),
                    failure_stage="orm",
                )
                logger.info("任务已标记终态 %s（ORM）", TaskStatus(status).name, document_id=document_id)
                return
    except Exception as e:
        logger.warning("ORM 标记终态失败，尝试 raw SQL", document_id=document_id, error=str(e))

    # 第 2 层：Raw SQL（下沉 DocumentTaskRepository.mark_failed_independent）
    try:
        from novamind.features.knowledge_space.repository.document_task_repository import (
            DocumentTaskRepository,
        )

        terminal_at = now_china()
        await DocumentTaskRepository.mark_failed_independent(
            document_id,
            failed_msg,
            job_id=job_id,
            completed_at=terminal_at,
            failed_status=int(status),
        )
        logger.error(
            "arq 任务终态标记",
            document_id=document_id,
            job_id=job_id,
            retry_count=retry_count,
            max_tries=max_tries,
            error=error_message,
            target_status=int(status),
            failure_stage="raw_sql",
        )
        logger.info("任务已标记终态 status=%s（raw SQL）", int(status), document_id=document_id)
        return
    except Exception as e:
        logger.error("raw SQL 标记终态也失败", document_id=document_id, error=str(e))

    # 第 3 层：记录严重告警，等待启动时 recover_orphan_documents 处理
    logger.critical(
        "任务状态更新全部失败，任务将卡在 PROCESSING 直到服务重启",
        document_id=document_id,
        job_id=job_id,
        retry_count=retry_count,
        max_tries=max_tries,
        error=error_message,
    )


async def _handle_cancellation(document_id: int, space_id: int) -> None:
    """
    用户取消文档处理后的事务补偿
    """
    from novamind.features.knowledge_space.models.document_task import TaskStatus
    from novamind.features.knowledge_space.services.document_task_tracking import clear_cancel_flag

    # 清除取消标记
    await clear_cancel_flag(document_id)

    # 标记 CANCELLED（对齐 API 侧 cancel_processing 的终态语义）：
    # 此前 worker 侧取消走 FAILED 标记——API（CANCELLED）与 worker（FAILED）
    # 双 writer last-write-wins，终态随机；且 retry 原本只认 FAILED/COMPLETED，
    # 落 CANCELLED 的行会被误清活 job 后锁死不可重试。这里三层兜底统一写 CANCELLED。
    pipeline_metrics.inc("documents_cancelled")
    await _ensure_mark_terminal(document_id, "[用户取消] 文档处理已被用户取消", target_status=TaskStatus.CANCELLED)

    # 清理 ES 残留数据（非关键）
    try:
        from novamind.shared.storage.client_factory import ClientFactory
        es_client = await ClientFactory.get_elasticsearch_client()
        await es_client.delete_document_chunks(
            space_id=space_id,
            document_id=document_id,
        )
    except Exception as e:
        logger.warning("取消后清理 ES 数据失败", document_id=document_id, error=str(e))


async def _job_still_alive(job_id: str | None) -> bool:
    """按 arq 三层键判断 job 是否仍在排队或执行。

    Redis 查询异常时保守返回 True（无法验证时不收编，宁可下次启动再看，
    也不误杀长队列里正常排队的任务）。

    Args:
        job_id: arq job ID；None/空直接视为不存活。

    Returns:
        job 在队列 zset、job 定义键或 in-progress 键任一存在返回 True。
    """
    if not job_id:
        return False
    try:
        import arq.constants as arq_constants
        from novamind.shared.mq import get_arq_pool, get_queue_name

        pool = await get_arq_pool()
        queue_name = get_queue_name(pool)
        if await pool.zscore(queue_name, job_id) is not None:
            return True
        key_exists = await pool.exists(
            arq_constants.job_key_prefix + job_id,
            arq_constants.in_progress_key_prefix + job_id,
        )
        return bool(key_exists)
    except Exception as e:
        logger.warning("无法验证 PENDING 任务 job 存活，保守跳过", job_id=job_id, error=str(e))
        return True


async def recover_orphan_documents() -> int:
    """
    恢复孤儿文档：查询所有 PROCESSING 状态的文档，重新入队

    场景：服务意外重启后，之前正在处理的文档需要恢复。
    健康门（容错从宽）拦截两类明确病态，直接标记 FAILED：
    1. 已重试次数过多（retry_count 超限），避免无限循环；
    2. PROCESSING 停留超龄（task_queue.max_orphan_age_hours，默认 24h），
       避免病态空转任务跨重启被原样续跑。PENDING 超龄不在此列——
       那是排队被冷落，收编重入队即自愈。

    Returns:
        恢复的文档数量
    """
    from novamind.core.database.database import get_db_session
    from novamind.features.knowledge_space.models.document_task import TaskStatus
    from novamind.features.knowledge_space.repository.document_task_repository import (
        DocumentTaskRepository,
    )
    from novamind.setting.yaml_config import get_config

    recovered = 0
    max_tries = get_config().task_queue.max_tries
    max_age_hours = get_config().task_queue.max_orphan_age_hours

    async with get_db_session() as session:
        repo = DocumentTaskRepository(session)
        tasks = await repo.get_processing_tasks()
        # PENDING 孤儿：任务行停在 PENDING 但 arq 层 job 已消失（job 键 TTL 过期
        # 或 Redis 被清）——无人消费也无人收编，文档永久卡「处理中」（doc574/item755
        # 卡 25 天事故）。时间只是粗筛；长队列排队数小时属正常，必须逐个用
        # Redis 事实复核——job 三层键全不存在才是真孤儿，仍在队列/执行中的跳过。
        stale_pending = await repo.get_stale_pending_tasks()
        pending_orphans = [t for t in stale_pending if not await _job_still_alive(t.job_id)]
        tasks.extend(pending_orphans)
        if stale_pending and not pending_orphans:
            logger.info(
                "超龄 PENDING 任务均在队列中，不误收编",
                checked=len(stale_pending),
            )

        if not tasks:
            logger.info("无需恢复的孤儿文档")
            return 0

        for task in tasks:
            # 健康门（容错从宽）：只拦截两类明确病态——恢复次数超限、PROCESSING
            # 停留超龄。年龄门仅对 PROCESSING 生效：started_at 锚点计的是"本轮
            # 实际磨了多久"，超龄即病态空转（超时→重试雪崩跨重启被原样续跑，
            # 实测 12h 零产出事故）；PENDING 超龄只说明排队被冷落（doc574 卡
            # 25 天事故），收编重入队即自愈，不判失败。正常长批次不应被误杀。
            retry_count = task.retry_count or 0
            fail_reason: str | None = None
            if retry_count >= max_tries:
                fail_reason = "[自动重试次数超限，需人工介入]"
            elif task.status == TaskStatus.PROCESSING:
                age_anchor = task.started_at or task.queued_at
                if age_anchor is not None:
                    # tz 归一：列是 naive DateTime，now_china() 带时区；SQLite
                    # 回读可能带 offset、MySQL 恒 naive——统一剥 tz 后按中国
                    # 墙钟比较（写入侧本就来自 now_china()）
                    anchor_naive = (
                        age_anchor.replace(tzinfo=None) if age_anchor.tzinfo else age_anchor
                    )
                    age_hours = (
                        now_china().replace(tzinfo=None) - anchor_naive
                    ).total_seconds() / 3600
                    if age_hours >= max_age_hours:
                        fail_reason = (
                            f"[恢复时判定任务超龄（处理中已 {age_hours:.1f}h ≥ "
                            f"{max_age_hours}h），终止空转，请人工确认后重跑]"
                        )

            if fail_reason is not None:
                task.mark_last_running_step_failed(fail_reason)
                task.mark_failed(fail_reason)
                task.retry_count = retry_count + 1
                await session.commit()
                # 标记失败的同时必须清理 arq 层残留（tracker 映射 + 队列/in-progress 僵尸 job）。
                # 此前只改 DB：job 永久残留在 arq 队列会让文档被误判「正在处理」而无法重试，
                # 且被 worker 消费后还会复活本已失败的任务重跑（doc 574 事故）。
                from novamind.features.knowledge_space.services.document_task_tracking import (
                    purge_document_jobs,
                    unbind_job,
                )


                await unbind_job(task.document_id)
                await purge_document_jobs(task.document_id)
                logger.warning(
                    "孤儿任务恢复健康门拦截，已标记失败",
                    document_id=task.document_id,
                    retry_count=retry_count,
                    reason=fail_reason,
                )
                continue

            try:
                from novamind.features.knowledge_space.services.document_task_tracking import (
                    bind_job_to_document,
                )
                from novamind.shared.mq import get_arq_pool


                pool = await get_arq_pool()
                job = await pool.enqueue_job(
                    "process_document_task",
                    document_id=task.document_id,
                    kb_id=task.kb_id,
                    space_id=task.space_id,
                    trace_id=structlog.contextvars.get_contextvars().get("trace_id"),
                )

                # 复用原 task item，仅更新恢复后的入队状态。
                # 严格清空上一轮节点进度（2026-12-19 用户裁定修复）：不清空的话，
                # 新旧两轮的节点记录混在同一张时间线里——上一轮「切分完成 03:29」+
                # 本轮「解析处理中 22:14」会被渲染成「未解析就切分」的矛盾状态。
                # 重跑的阶段由 begin_step 重新写入，不依赖残留记录。
                task.retry_count = retry_count + 1
                task.job_id = job.job_id
                task.status = TaskStatus.PENDING
                task.queued_at = now_china()
                task.started_at = None
                task.completed_at = None
                task.error_message = None
                task.step_progress = None
                await session.commit()
                await bind_job_to_document(task.document_id, job.job_id)
                # 清理旧残留 job（含 job_id 已不被任何 DB 字段引用的旧 job，如 doc-task-{task_id}），
                # 防止旧 job 复活本任务或与新 job 并发处理同一文档（doc-task-752 僵尸事故）
                from novamind.features.knowledge_space.services.document_task_tracking import (
                    purge_document_jobs,
                )


                await purge_document_jobs(task.document_id, exclude_job_id=job.job_id)

                recovered += 1
                logger.info(
                    "孤儿文档已重新入队",
                    document_id=task.document_id,
                    kb_id=task.kb_id,
                    retry_count=retry_count + 1,
                    max_tries=max_tries,
                    job_id=job.job_id,
                )
            except Exception as e:
                logger.error(
                    "孤儿文档恢复失败",
                    document_id=task.document_id,
                    error=str(e),
                )

    logger.info("孤儿文档恢复完成", recovered=recovered)
    return recovered


async def enqueue_process_document(
    document_id: int,
    kb_id: int,
    space_id: int,
    *,
    batch_id: int | None = None,
    process_mode: int = 0,
    pipeline_config: dict | None = None,
    retry_count: int = 0,
    session: AsyncSession | None = None,
    batch_data: dict[str, Any] | None = None,
    trace_id: str | None = None,
) -> dict:
    """
    将文档处理任务入队

    Args:
        document_id: 文档 ID
        kb_id: 知识库 ID
        space_id: 空间 ID

    Returns:
        job_id: arq 任务 ID
    """
    from novamind.core.database.database import get_db_session
    from novamind.features.knowledge_space.exceptions import (
        DocumentAlreadyProcessingError,
        DocumentNotFoundError,
    )
    from novamind.features.knowledge_space.models.document_task import TaskStatus
    from novamind.features.knowledge_space.repository.document_repository import DocumentRepository
    from novamind.features.knowledge_space.repository.document_task_batch_repository import (
        DocumentTaskBatchRepository,
    )
    from novamind.features.knowledge_space.repository.document_task_repository import (
        DocumentTaskRepository,
    )
    from novamind.features.knowledge_space.services.document_task_tracking import (
        bind_job_to_document,
    )
    from novamind.shared.mq import get_arq_pool
    from novamind.shared.utils.time_utils import now_china

    pool = await get_arq_pool()

    if session is None:
        async with get_db_session() as session:
            return await enqueue_process_document(
                document_id=document_id,
                kb_id=kb_id,
                space_id=space_id,
                batch_id=batch_id,
                process_mode=process_mode,
                pipeline_config=pipeline_config,
                retry_count=retry_count,
                session=session,
                batch_data=batch_data,
            )

    doc_repo = DocumentRepository(session)
    task_repo = DocumentTaskRepository(session)
    batch_repo = DocumentTaskBatchRepository(session)
    document = await doc_repo.lock_active_document_by_id(document_id)
    if not document:
        raise DocumentNotFoundError(document_id)
    # 锁后复查必须用 FOR UPDATE 读：文档行锁（最新提交）+ 任务行普通读（RR 旧快照）
    # 混用会让并发事务刚提交的 PENDING 任务行不可见，防重失效（双跑/误清活 job）。
    active_task = await task_repo.lock_active_by_document_id(document_id)
    if active_task:
        raise DocumentAlreadyProcessingError(document_id)

    try:
        if batch_id is None and batch_data is not None:
            created_batch = await batch_repo.create(batch_data)
            batch_id = created_batch.id

        task = await task_repo.create({
            "batch_id": batch_id,
            "document_id": document_id,
            "kb_id": kb_id,
            "space_id": space_id,
            "status": TaskStatus.PENDING,
            "process_mode": process_mode,
            "pipeline_config": pipeline_config,
            "retry_count": retry_count,
            "queued_at": now_china(),
        })
        # 注意：不在 enqueue 前 commit。批次与任务项必须与入队结果原子：
        # 若 enqueue 失败，rollback 撤销两者；若先 commit 再 enqueue 失败，
        # 会留下永远拿不到 job_id 的 PENDING 孤儿任务（无恢复路径）。
        # enqueue 成功后进程在 commit 前崩溃 → job 运行时发现任务不存在，正常跳过。
        if _get_task_backend() == "stream":
            # stream 派发：消息只带 ID 信封（配置快照等已在任务行），
            # message_id 回写 job_id 列保持审计链
            from novamind.shared.mq.stream_queue import xadd_parse_task

            message_id = await xadd_parse_task(pool, {
                "task_id": task.id,
                "document_id": document_id,
                "kb_id": kb_id,
                "space_id": space_id,
                "process_mode": process_mode,
                "retry_count": retry_count,
                "trace_id": trace_id,
            })
            job_id = message_id
        else:
            job = await pool.enqueue_job(
                "process_document_task",
                document_id=document_id,
                kb_id=kb_id,
                space_id=space_id,
                trace_id=trace_id,
            )
            job_id = job.job_id
        task.job_id = job_id
        await session.commit()
    except Exception:
        await session.rollback()
        raise

    # 4. 绑定 Redis 追踪映射
    await bind_job_to_document(document_id, job_id)

    logger.info(
        "文档处理任务已入队",
        document_id=document_id,
        task_id=task.id,
        job_id=job_id,
    )
    return {"job_id": job_id, "task_id": task.id, "parent_task_id": batch_id}