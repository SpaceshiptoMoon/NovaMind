"""视频叙事文档任务：arq 异步合成（解析完成自动入队 / API 按需触发共用）。"""
from novamind.shared.logging import get_logger

logger = get_logger(__name__)


async def process_narrative_task(
    ctx,
    space_id: int,
    kb_id: int,
    document_id: int,
    llm_model: str | None = None,
    user_id: int | None = None,
) -> dict:
    """异步合成视频叙事文档（拉块 → 引擎 Map-Reduce → 落库）。

    Args:
        ctx: arq 上下文（含 job_id）。
        space_id / kb_id / document_id: 目标视频文档归属。
        llm_model: 合成用 LLM 模型名（必填，取知识库视频解析配置的
            narrative_llm_model；严格模式不做默认回退，缺失时任务显式失败）。
        user_id: 触发者用户 ID（模型归属解析基准；None 时回退文档上传者——
            历史默认值 1 是恒真值，会把 uploader 兜底短路成串用他人凭据）。

    Returns:
        {"status": "completed"|"failed", "chunks_used": int, "error": str|None}
    """
    from novamind.core.database.database import get_db_session
    from novamind.features.knowledge_space.services.video_narrative_service import (
        VideoNarrativeService,
    )
    from novamind.features.user.services.model_config_service import ModelConfigService

    async with get_db_session() as session:
        mcs = ModelConfigService(session)
        doc = None
        try:
            from novamind.features.knowledge_space.repository.document_repository import (
                DocumentRepository,
            )
            doc = await DocumentRepository(session).get_by_id(document_id)
        except Exception:
            doc = None
        # 严格模式：叙事合成的 LLM 必须显式配置（KB narrative_llm_model），
        # 不回落用户默认
        if not llm_model:
            raise RuntimeError(
                f"视频叙事合成需配置 LLM 模型（document_id={document_id}），"
                "请在知识库视频解析配置的叙事合成中选择"
            )
        owner_id = user_id or (doc.uploader_id if doc else None)
        if not owner_id:
            # 不再静默落到「用户 1」串用他人凭证：归属不明直接报错
            raise RuntimeError(
                f"无法确定叙事合成的凭证归属用户（document_id={document_id}，"
                "user_id 与文档上传者均缺失）"
            )
        llm_client = await mcs.get_llm_client_by_model(owner_id, llm_model)

        service = VideoNarrativeService(session, llm_client=llm_client, llm_model=llm_model or "")
        return await service.synthesize(
            space_id=space_id, kb_id=kb_id, document_id=document_id,
        )


async def enqueue_narrative_synthesis(
    space_id: int,
    kb_id: int,
    document_id: int,
    llm_model: str | None = None,
    user_id: int | None = None,
) -> str | None:
    """入队叙事合成任务（fire-and-forget：解析完成路径不因入队失败阻断）。"""
    from novamind.shared.mq import get_arq_pool, get_light_queue_name

    try:
        pool = await get_arq_pool()
        job = await pool.enqueue_job(
            "process_narrative_task",
            space_id=space_id, kb_id=kb_id, document_id=document_id,
            llm_model=llm_model, user_id=user_id,
            _queue_name=get_light_queue_name(),
        )
        logger.info(
            "视频叙事合成已入队", kb_id=kb_id, document_id=document_id,
            job_id=job.job_id if job else None,
        )
        return job.job_id if job else None
    except Exception as e:
        logger.warning(
            "视频叙事合成入队失败（不影响解析主流程）",
            kb_id=kb_id, document_id=document_id, error=str(e),
        )
        return None
