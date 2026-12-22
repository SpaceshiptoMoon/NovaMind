"""Wiki 生成 arq 任务：单文档四阶段管道宿主与入队（履历行 + arq job 原子提交）。触发点在文档终态落库、ES 可检索之后；并发模型为 per-KB Redis 锁串行化同 KB
 生成，拿不到锁零 DB 写直接延后重入队（等待便签走 Redis TTL 键）。
"""

from novamind.core.middleware.structured_logging import get_logger
from novamind.features.knowledge_space.services.search_cache import invalidate_kb_search_cache
from novamind.features.knowledge_space.services.wiki_ingest_service import WikiGenerationError
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

WIKI_KB_LOCK_PREFIX = "wiki:kb_lock:"
WIKI_KB_LOCK_TTL = 1800  # 30 分钟，防 worker 崩溃后锁死；管道超时由 arq job_timeout 兜底

WIKI_DEFER_WAIT_PREFIX = "wiki:defer_wait:"

WIKI_INGEST_JOB_TIMEOUT = 1800


async def acquire_kb_lock(kb_id: int) -> str | None:
    """拿 per-KB wiki 生成锁（Redis SET NX EX）。成功返回锁值，失败 None。

    Args:
        kb_id: 知识库 ID。

    Returns:
        抢到锁返回唯一 token（释放时校验用）；已被占用返回 None。
    """
    import uuid

    from novamind.shared.storage.client_factory import get_redis_client

    redis = await get_redis_client()
    raw_client = redis.redis_client
    token = f"wiki-lock-{uuid.uuid4().hex}"
    got = await raw_client.set(f"{WIKI_KB_LOCK_PREFIX}{kb_id}", token, nx=True, ex=WIKI_KB_LOCK_TTL)
    return token if got else None


async def release_kb_lock(kb_id: int, token: str) -> None:
    """释放 per-KB 锁（校验 token 防误删他人锁）。

    Args:
        kb_id: 知识库 ID。
        token: acquire_kb_lock 返回的锁值，不匹配则不删。

    Returns:
        无返回；token 不匹配或锁已过期时静默跳过。
    """
    from novamind.shared.storage.client_factory import get_redis_client

    redis = await get_redis_client()
    raw_client = redis.redis_client
    key = f"{WIKI_KB_LOCK_PREFIX}{kb_id}"
    current = await raw_client.get(key)
    if current and (current.decode() if isinstance(current, bytes) else str(current)) == token:
        await raw_client.delete(key)


async def process_wiki_ingest_task(
    ctx: dict,
    kb_id: int,
    space_id: int,
    document_id: int,
) -> dict:
    """单文档 wiki 生成任务（arq worker 入口）。

    流程：校验配置 → 拿 per-KB 锁 → 取输入（MinIO parsed_text + ES chunks）
    → 四阶段管道 → 终态落库 + 通知。所有失败最终标记 record failed，
    不影响文档任务状态。
    """
    from novamind.core.database.database import get_db_session
    from novamind.features.knowledge_space.repository.document_repository import DocumentRepository
    from novamind.features.knowledge_space.repository.knowledge_base_repository import (
        KnowledgeBaseRepository,
    )
    from novamind.features.knowledge_space.repository.wiki_repository import (
        WikiIngestRecordRepository,
    )
    from novamind.features.knowledge_space.services.wiki_ingest_service import (
        WikiGenerationError,
        WikiIngestService,
    )
    from novamind.features.user.services.model_config_service import ModelConfigService
    from novamind.shared.storage.client_factory import ClientFactory

    record_id: int | None = None
    lock_token: str | None = None

    async with get_db_session() as session:
        try:
            # 1. per-KB 锁先行（同 KB 串行）——抢锁失败零 DB 写直接 defer。
            # 拿锁前任何 DB 写都是纯浪费：91 文档排队时约 90 个任务在 60s
            # defer 循环里，先 mark_running 再回退等于每轮 2 次无效写/任务。
            lock_token = await acquire_kb_lock(kb_id)
            if not lock_token:
                defer_seconds = 60
                logger.info(
                    "wiki 生成：同 KB 锁忙碌，任务延后重入队",
                    kb_id=kb_id, document_id=document_id, defer_seconds=defer_seconds,
                )
                await _mark_defer_wait(kb_id, document_id, defer_seconds)
                try:
                    from novamind.shared.mq import get_arq_pool, get_light_queue_name

                    pool = await get_arq_pool()
                    await pool.enqueue_job(
                        "process_wiki_ingest_task",
                        kb_id=kb_id, space_id=space_id, document_id=document_id,
                        _defer_by=defer_seconds,
                        _queue_name=get_light_queue_name(),
                    )
                except Exception as enq_err:
                    logger.warning(
                        "wiki 锁忙碌重入队失败（等待恢复扫描拾起）",
                        document_id=document_id, error=str(enq_err),
                    )
                return {"deferred": True, "defer_seconds": defer_seconds}

            # 2. KB 与配置校验
            kb_repo = KnowledgeBaseRepository(session)
            kb = await kb_repo.get_by_id(kb_id)
            if not kb:
                logger.warning("wiki 生成：KB 不存在，跳过", kb_id=kb_id)
                return {"skipped": "kb_not_found"}
            kb_config = kb.get_config() or {}
            wiki_config = kb_config.get("wiki") or {}
            if not wiki_config.get("enabled"):
                logger.info("wiki 生成：KB 未启用 wiki，跳过", kb_id=kb_id)
                return {"skipped": "wiki_disabled"}

            # 3. 找到本文档的履历行（入队时已创建）
            record_repo = WikiIngestRecordRepository(session)
            record = await _find_pending_record(record_repo, document_id)
            if record is None:
                # reparse 清洗的兜底：purge 没赶上、job 已被 worker pop。
                # 本 job 对应的履历已是 CANCELLED → 直接放弃，不建新行
                # （否则 reparse 语义被绕过，旧分块仍会触发生成）。
                from novamind.features.knowledge_space.models.wiki import WikiIngestStatus

                current_job_id = (ctx or {}).get("job_id")
                for r in await record_repo.list_by_document(document_id):
                    if (
                        r.status == WikiIngestStatus.CANCELLED
                        and current_job_id
                        and r.job_id == current_job_id
                    ):
                        logger.info(
                            "wiki 生成：job 已被 reparse 清洗，放弃",
                            kb_id=kb_id, document_id=document_id, job_id=current_job_id,
                        )
                        return {"skipped": "cancelled_by_reprocess"}
                record = await record_repo.create({
                    "space_id": space_id, "kb_id": kb_id, "document_id": document_id,
                })
            record_id = record.id
            record.mark_running()
            await session.commit()

            # 4. 输入收集：parsed_text（MinIO）+ chunks（ES）
            doc_repo = DocumentRepository(session)
            document = await doc_repo.get_by_id(document_id)
            if not document:
                record.mark_failed("文档不存在")
                await session.commit()
                return {"skipped": "document_not_found"}

            full_text = await _load_parsed_text(document)

            from novamind.shared.storage.client_factory import ClientFactory
            es_client = await ClientFactory.get_elasticsearch_client()
            chunks_result = await es_client.get_document_chunks(space_id, document_id, skip=0, limit=1000)
            chunks = chunks_result.get("items") or []

            # 5. LLM 客户端（KB 配置的模型，缺省回用户默认）
            model_config_service = ModelConfigService(session)
            llm_client = await resolve_llm_client(model_config_service, wiki_config, kb.creator_id)

            # 6. 四阶段管道
            svc = WikiIngestService(
                session,
                llm_client=llm_client,
                minio_client=None,  # P1 输入只走 parsed_text，无需额外 MinIO 操作
                es_client=es_client,
                wiki_config=wiki_config,
                kb_id=kb_id,
                space_id=space_id,
                document_id=document_id,
            )
            svc.bind_record(record)
            outcome = await svc.ingest_document(full_text=full_text, chunks=chunks)

            # 6.5 wiki 页 ES 同步（批5 检索对齐：published 页进向量库参与检索）。
            # KB 级 vector_index_enabled 显式控制：关=仅浏览层（不同步 ES）；
            # 开=embedding 解析/调用失败显式报错（error 日志），不做无向量静默
            # 入库掩盖口径问题。同步失败不影响已生成的页面，重试解析可重新同步。
            try:
                await _sync_wiki_pages_to_es(
                    session, kb_id, space_id,
                    vector_index_enabled=bool(wiki_config.get("vector_index_enabled", True)),
                )
            except Exception as sync_exc:
                logger.error(
                    "wiki 页 ES 同步失败（KB 已启用向量入库，页面已生成；"
                    "请检查 embedding 配置后重试解析触发重新同步）",
                    kb_id=kb_id, space_id=space_id, error=str(sync_exc),
                )

            record.mark_done(outcome.pages_created, outcome.pages_updated)
            await session.commit()
            logger.info(
                "wiki 生成完成",
                kb_id=kb_id, document_id=document_id,
                pages_created=outcome.pages_created, pages_updated=outcome.pages_updated,
                empty_llm_responses=outcome.empty_llm_responses,
            )

            # 7. 终态通知（best-effort，失败不影响结果）
            await _notify_wiki_terminal(
                "completed", user_id=kb.creator_id, kb_id=kb_id, space_id=space_id,
                document_id=document_id, filename=document.filename,
                pages_created=outcome.pages_created, pages_updated=outcome.pages_updated,
            )
            return {
                "pages_created": outcome.pages_created,
                "pages_updated": outcome.pages_updated,
                "truncated": outcome.truncated,
            }

        except WikiGenerationError as e:
            await _fail_record(session, record_id, str(e))
            await _notify_wiki_terminal(
                "failed", user_id=None, kb_id=kb_id, space_id=space_id,
                document_id=document_id, filename="", detail=str(e),
            )
            return {"error": str(e)}
        except Exception as e:
            await _fail_record(session, record_id, f"wiki 生成异常: {e}")
            logger.error("wiki 生成任务失败", kb_id=kb_id, document_id=document_id, error=str(e))
            return {"error": str(e)}
        finally:
            if lock_token:
                await release_kb_lock(kb_id, lock_token)


async def _mark_defer_wait(kb_id: int, document_id: int, defer_seconds: int) -> None:
    """锁忙碌 defer 的瞬态便签：写 Redis TTL 键（等待信息给前端展示用）。

    等待态是瞬态事实，不落 MySQL——defer 循环每 60s 一轮，写库会让
    等待成本随队列长度线性放大（91 任务 ≈ 3 写/秒的纯轮询写）。
    键过期即自动消失；MySQL 的 error_message 由此恢复单一语义（终态失败原因）。
    """
    try:
        from novamind.shared.storage.client_factory import get_redis_client

        redis = await get_redis_client()
        await redis.redis_client.set(
            f"{WIKI_DEFER_WAIT_PREFIX}{kb_id}:{document_id}",
            f"锁忙碌，{defer_seconds}s 后重试",
            ex=defer_seconds * 2 + 30,
        )
    except Exception as e:
        logger.warning("wiki defer 等待便签写入失败", kb_id=kb_id, document_id=document_id, error=str(e))


async def get_defer_wait(kb_id: int, document_id: int) -> str | None:
    """读文档当前的锁等待便签（前端 ingest/status 轮询时补充展示）。

    Returns:
        等待提示文本；无等待或 Redis 不可用返回 None。
    """
    try:
        from novamind.shared.storage.client_factory import get_redis_client

        redis = await get_redis_client()
        raw = await redis.redis_client.get(f"{WIKI_DEFER_WAIT_PREFIX}{kb_id}:{document_id}")
        if raw is None:
            return None
        return raw.decode() if isinstance(raw, bytes) else str(raw)
    except Exception:
        return None


async def _find_pending_record(record_repo, document_id: int):
    """找该文档最近一条未终态的履历（入队时创建的 PENDING 行）。

    必须按 document_id 定点查——锁忙碌场景下同 KB 每分钟会新增几十条其他
    文档的重入队履历，list_by_kb 的 ID 倒序窗口很快挤不进本文档的行，
    复用失败会每轮新建履历（存量曾刷出 1 万+ 冗余 PENDING 行）。
    """
    from novamind.features.knowledge_space.models.wiki import WikiIngestStatus

    latest = await record_repo.get_latest_for_document(document_id)
    if latest and latest.status in (WikiIngestStatus.PENDING, WikiIngestStatus.RUNNING):
        return latest
    return None


async def purge_wiki_ingest_jobs(document_id: int) -> list:
    """清理 arq 层指向该文档的 wiki 生成 job（reparse 队列卫生）。

    镜像 document_task_tracking.purge_document_jobs 的 Redis 键手术
    （doc574 已验证手法）：abort 信号 + zrem 队列 + 删 job/retry/
    in-progress 三键。差异仅两点——函数名过滤 process_wiki_ingest_task、
    kwargs 匹配 document_id。不依赖 worker 存活。
    """
    import pickle
    import time

    import arq.constants as arq_constants
    from novamind.shared.mq import get_arq_pool, get_light_queue_name, get_queue_name

    pool = await get_arq_pool()
    # 双队列枚举：wiki ingest 住 arq:light（分槽后）；arq:queue 兼容分槽前
    # 存量 pending job（分槽后无人消费，purge 一并手术清理）
    queue_names = {get_queue_name(pool), get_light_queue_name()}

    purged: list = []
    now_ms = int(time.time() * 1000)
    for queue_name in queue_names:
        for raw_id in await pool.zrange(queue_name, 0, -1):
            job_id = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
            job_def_raw = await pool.get(arq_constants.job_key_prefix + job_id)
            if not job_def_raw:
                continue
            try:
                job_def = pickle.loads(job_def_raw)
            except Exception as e:
                logger.warning("wiki job 定义反序列化失败，跳过", job_id=job_id, error=str(e))
                continue
            if job_def.get("f") != "process_wiki_ingest_task":
                continue
            if (job_def.get("k") or {}).get("document_id") != document_id:
                continue

            await pool.zadd(arq_constants.abort_jobs_ss, {job_id: now_ms})
            await pool.zrem(queue_name, job_id)
            await pool.delete(
                arq_constants.job_key_prefix + job_id,
                arq_constants.retry_key_prefix + job_id,
                arq_constants.in_progress_key_prefix + job_id,
            )
            purged.append(job_id)

    if purged:
        logger.info("已清理文档 pending wiki 生成 job", document_id=document_id, purged=purged)
    return purged


async def scrub_pending_wiki_ingest(session: AsyncSession, document_id: int, reason: str) -> int:
    """reparse 队列卫生：取消该文档 pending/running 的 wiki 生成。

    对齐 WeKnora prepareWikiForReparse 的 scrubWikiPendingIngest——只清洗
    队列与履历，不写墓碑、不删页（页面去留由新一轮 ingest 的合并更新
    接管）。flush-only；调用方负责 commit。返回取消的履历数。
    """
    from novamind.features.knowledge_space.models.wiki import WikiIngestStatus
    from novamind.features.knowledge_space.repository.wiki_repository import (
        WikiIngestRecordRepository,
    )

    record_repo = WikiIngestRecordRepository(session)
    cancelled = 0
    for r in await record_repo.list_by_document(document_id):
        if r.status in (WikiIngestStatus.PENDING, WikiIngestStatus.RUNNING):
            r.mark_cancelled(reason)
            cancelled += 1
    if cancelled:
        logger.info(
            "已取消文档 pending wiki 生成履历", document_id=document_id, cancelled=cancelled,
        )
    return cancelled


async def _sync_wiki_pages_to_es(
    session, kb_id: int, space_id: int, *, vector_index_enabled: bool = True,
) -> int:
    """把本 KB 的 published wiki 页同步进 ES（全量收敛，幂等）。

    逐页生成 embedding 后 upsert（wp-{page_id}）。``vector_index_enabled``
    （KB wiki 配置）为 False 时显式跳过——页面仅浏览层，不进向量检索。
    为 True 时 embedding 解析/调用失败抛错（由调用方 error 日志暴露），
    不做无向量静默入库——掩盖口径问题的兜底已按用户裁定移除。
    完成后失效该 KB 的检索缓存。
    """
    if not vector_index_enabled:
        logger.info("wiki ES 同步跳过：KB 配置关闭向量入库（仅浏览层）", kb_id=kb_id)
        return 0
    try:
        from novamind.features.knowledge_space.models.wiki import WikiPageStatus
        from novamind.features.knowledge_space.repository.wiki_repository import WikiPageRepository
        from novamind.features.knowledge_space.services.wiki_es_sync import WikiEsSyncService
        from novamind.features.user.services.model_config_service import ModelConfigService
        from novamind.shared.storage.client_factory import ClientFactory

        repo = WikiPageRepository(session)
        pages = [
            p for p in await repo.all_live_pages(kb_id)
            if p.status == WikiPageStatus.PUBLISHED and (p.content or "").strip()
        ]
        if not pages:
            return 0

        # 页面向量：用空间 embedding 模型对「title+summary+content 摘样」生成。
        # 内容采样 2000 字符（embedding 输入有长度上限，采样足够检索定位）。
        space_repo = None
        try:
            from novamind.features.knowledge_space.repository.space_repository import (
                SpaceRepository as _SpaceRepo,
            )
            space_repo = _SpaceRepo(session)
            space = await space_repo.get_by_id(space_id, use_cache=True)
            embedding_model = space.embedding_model if space else None
        except Exception:
            space = None
            embedding_model = None
        if not embedding_model:
            # 严格模式：空间未绑定 embedding 直接报错暴露（不回落用户默认——
            # 默认模型随用户设置漂移会掩盖口径问题）。若不希望 wiki 参与检索，
            # 请在知识库 Wiki 配置关闭向量入库
            raise RuntimeError(
                "wiki ES 同步失败：空间未绑定 Embedding 模型，请在空间设置中绑定；"
                "若不希望 wiki 参与检索，请在知识库 Wiki 配置关闭向量入库"
            )

        model_config_service = ModelConfigService(session)
        # 凭证按空间属主解析（与 document_pipeline 的 ctx.space_owner_id 同口径）：
        # user_id=0 恒查不到配置致同步静默跳过，wiki 页永不进向量检索
        embedding_client = await model_config_service.get_embedding_client_by_model(
            user_id=space.owner_id if space else 0, model=embedding_model,
        )
        if not embedding_client:
            raise RuntimeError(
                f"wiki ES 同步失败：embedding 客户端解析失败（model={embedding_model}），"
                "请检查该模型的凭证配置"
            )

        es_client = await ClientFactory.get_elasticsearch_client()
        sync_svc = WikiEsSyncService(session, es_client)

        # 向量化一次批量生成（逐页单条调用在页多时是纯串行 HTTP 往返）。
        # 失败直接抛错暴露（调用方 error 日志），不做无向量静默入库。
        page_texts = [f"{p.title}\n{p.summary or ''}\n{(p.content or '')[:2000]}" for p in pages]
        vectors = await embedding_client.generate_embeddings_batch(page_texts)

        synced = 0
        for p, vector in zip(pages, vectors):
            embedding = vector if vector else None
            try:
                ok = await sync_svc.sync_page(space_id, p, embedding=embedding)
                if ok:
                    synced += 1
            except Exception as e:
                logger.warning("wiki 页 ES 同步失败", slug=p.slug, error=str(e))

        if synced:
            await invalidate_kb_search_cache(kb_id)
            logger.info("wiki 页 ES 同步完成", kb_id=kb_id, synced=synced, total=len(pages))
        return synced
    except Exception as e:
        # 不吞错：记录后原样重抛，由调用方（process_wiki_ingest_task）以
        # error 级别暴露——embedding 失败静默 return 0 会掩盖口径/凭证问题
        logger.warning("wiki 页 ES 同步失败", kb_id=kb_id, error=str(e))
        raise


async def _load_parsed_text(document) -> str:
    """从 MinIO 读解析全文（storage.parsed_text_object 指针）"""
    from novamind.shared.storage.client_factory import ClientFactory

    storage = document.get_storage_info()
    object_name = storage.get("parsed_text_object")
    if not object_name:
        return ""
    try:
        minio_client = await ClientFactory.get_minio_client()
        data = await minio_client.download_document(
            bucket_name=storage.get("minio_bucket"),
            object_name=object_name,
        )
        return data.decode("utf-8-sig", errors="replace")
    except Exception as e:
        logger.warning("解析全文读取失败", document_id=document.id, error=str(e))
        return ""


async def resolve_llm_client(model_config_service, wiki_config: dict, fallback_user_id: int | None):
    """解析 Wiki LLM 客户端（wiki 生成任务与语义质检路由共用的公共入口）。

    严格模式：必须显式配置 wiki.llm.model，不回落创建者默认 LLM。

    Args:
        model_config_service: 模型配置服务。
        wiki_config: KB 的 wiki 配置节。
        fallback_user_id: 凭证归属用户（KB 创建者）。

    Returns:
        LLM 客户端。

    Raises:
        WikiGenerationError: wiki.llm.model 未配置或客户端解析失败。
    """
    llm_config = wiki_config.get("llm") or {}
    model_name = llm_config.get("model")
    if not model_name:
        raise WikiGenerationError(
            "未配置 Wiki LLM 模型，请在知识库配置的 Wiki 分区中选择 LLM 模型"
        )
    return await model_config_service.get_llm_client_by_model(user_id=fallback_user_id or 0, model=model_name)


async def _fail_record(session: AsyncSession, record_id: int | None, error: str) -> None:
    """履历标记失败（独立容错：失败处理本身不能抛）"""
    try:
        if record_id is None:
            return
        from novamind.features.knowledge_space.repository.wiki_repository import (
            WikiIngestRecordRepository,
        )

        record_repo = WikiIngestRecordRepository(session)
        record = await record_repo.get_by_id(record_id)
        if record:
            record.mark_failed(error[:2000])
            await session.commit()
    except Exception as e:
        logger.warning("wiki 履历标记失败", record_id=record_id, error=str(e))


async def _notify_wiki_terminal(
    status: str,
    *,
    user_id: int | None,
    kb_id: int,
    space_id: int,
    document_id: int,
    filename: str = "",
    pages_created: int = 0,
    pages_updated: int = 0,
    detail: str = "",
) -> None:
    """wiki 生成终态通知（仿 _notify_document_terminal，失败静默）"""
    if not user_id:
        return
    if status == "completed":
        title = "Wiki 更新完成"
        content = f"本次生成新增 {pages_created} 页、更新 {pages_updated} 页。"
    else:
        title = "Wiki 生成失败"
        content = detail or "Wiki 生成出现问题，请稍后重试或联系管理员。"

    try:
        from novamind.features.notification.services.notification_service import NotificationService
        await NotificationService.notify(
            user_id=user_id,
            type="wiki_ready",
            title=title,
            content=content,
            link=f"/home/spaces/{space_id}/knowledge-bases/{kb_id}/wiki",
            extra_data={
                "kb_id": kb_id, "space_id": space_id, "document_id": document_id,
                "status": status,
            },
        )
    except Exception as e:
        logger.warning("wiki 终态通知发送失败", kb_id=kb_id, error=str(e))


async def enqueue_wiki_ingest(
    kb_id: int,
    space_id: int,
    document_id: int,
) -> str | None:
    """入队 wiki 生成任务。

    WikiIngestRecord(PENDING) 行与 arq enqueue 原子提交（失败一起回滚），
    仿 enqueue_process_document 的原子性论证。已有非终态履历时复用该行
    （只换绑 job_id），不新增——反复 rebuild/锁忙碌重入队不再堆积履历行。
    """
    from novamind.core.database.database import get_db_session
    from novamind.features.knowledge_space.models.wiki import WikiIngestStatus
    from novamind.features.knowledge_space.repository.wiki_repository import (
        WikiIngestRecordRepository,
    )
    from novamind.shared.mq import get_arq_pool, get_light_queue_name

    pool = await get_arq_pool()

    async with get_db_session() as session:
        record_repo = WikiIngestRecordRepository(session)
        latest = await record_repo.get_latest_for_document(document_id)
        if latest and latest.status == WikiIngestStatus.PENDING:
            record = latest  # 复用 PENDING 行（只换绑 job_id）：反复 rebuild 不再堆积履历
        else:
            # 终态或 RUNNING 都新开行：RUNNING 复用会让旧 job 的终态写进新 job 的履历
            record = await record_repo.create({
                "space_id": space_id, "kb_id": kb_id, "document_id": document_id,
                "status": WikiIngestStatus.PENDING,
            })
        try:
            job = await pool.enqueue_job(
                "process_wiki_ingest_task",
                kb_id=kb_id, space_id=space_id, document_id=document_id,
                _queue_name=get_light_queue_name(),
            )
        except Exception:
            await session.rollback()
            raise
        if job is None:
            # job_id 冲突等场景 enqueue 返回 None
            await session.rollback()
            logger.warning("wiki 任务入队返回 None", kb_id=kb_id, document_id=document_id)
            return None
        record.job_id = job.job_id
        await session.commit()
        return job.job_id


async def process_wiki_retract_task(
    ctx: dict,
    kb_id: int,
    space_id: int,
    document_id: int,
) -> dict:
    """wiki 来源回收任务（arq worker 入口，幂等可重试）。

    删除文档时 delete_document 已同步对账一次；本任务作为异步兜底再跑一遍
    （覆盖同步路径失败/竞态窗口漏网的页面）。失败由 arq 重试，对账幂等。
    """
    from novamind.core.database.database import get_db_session
    from novamind.features.knowledge_space.services.wiki_retract_service import WikiRetractService

    async with get_db_session() as session:
        svc = WikiRetractService(session, kb_id=kb_id, space_id=space_id)
        result = await svc.reconcile_document_removal(document_id)
        await session.commit()

        # 被删页面的 ES 向量一并清理（best-effort，helper 内逐页 warn 不抛）
        if result["deleted"]:
            from novamind.features.knowledge_space.services.wiki_es_sync import (
                delete_pages_vectors,
            )

            page_ids = []
            for slug in result["deleted"]:
                # slug → page_id：软删页需 include_deleted 才查得到
                page = await svc.page_repo.get_by_slug(kb_id, slug, include_deleted=True)
                if page:
                    page_ids.append(page.id)
            await delete_pages_vectors(space_id, page_ids)

        if result["deleted"] or result["stripped"]:
            logger.info(
                "wiki retract 对账完成",
                kb_id=kb_id, document_id=document_id,
                deleted=len(result["deleted"]), stripped=len(result["stripped"]),
            )
        return result


async def enqueue_wiki_retract(
    kb_id: int,
    space_id: int,
    document_id: int,
) -> str | None:
    """入队 wiki retract 任务（fire-and-forget：删除主流程不因入队失败阻断）。

    Args:
        kb_id: 知识库 ID。
        space_id: 空间 ID。
        document_id: 被删除的来源文档 ID。

    Returns:
        入队成功返回 job ID；失败告警并返回 None。
    """
    from novamind.shared.mq import get_arq_pool, get_light_queue_name

    try:
        pool = await get_arq_pool()
        job = await pool.enqueue_job(
            "process_wiki_retract_task",
            kb_id=kb_id, space_id=space_id, document_id=document_id,
            _queue_name=get_light_queue_name(),
        )
        return job.job_id if job else None
    except Exception as e:
        logger.warning(
            "wiki retract 入队失败（同步对账仍在）",
            kb_id=kb_id, document_id=document_id, error=str(e),
        )
        return None
