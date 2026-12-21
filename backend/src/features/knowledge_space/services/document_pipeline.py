"""文档处理管道执行模块：四模态分流入口 execute_document_pipeline 与模块级静态助手群（图片 OCR/VLM、ES 分块构建、后置收尾、embedding 生成、问题生成
等）。取消语义走 DocumentCancelledError + check_document_cancelled；配置上下文走 PipelineContext + load_pipelin
e_context；解析全文经 persist_parsed_text 入 MinIO 并立即落库。对 media_processing 的调用保持延迟导入，避免顶层循环 import。
"""

import asyncio
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from novamind.core.middleware.structured_logging import get_logger
from novamind.engines.document.contracts import (
    region_placeholder_of,
    replace_figure_placeholders,
)
from novamind.engines.document.media.vlm import (
    build_vlm_image_messages,
    generate_vlm_text_with_fallback,
)

# 页级覆盖率及格线（与 vlm_utils._COVERAGE_PASS 同值；引用其常量）
from novamind.engines.document.media.vlm import transcription_coverage as _vlm_cov_fn
from novamind.engines.document.pipeline import DocumentProcessor
from novamind.engines.document.pipeline.config_defaults import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
)
from novamind.engines.document.pipeline.splitter_factory import extract_splitting_params
from novamind.features.knowledge_space.exceptions import (
    DocumentProcessingError,
    PermanentProcessingError,
)
from novamind.features.knowledge_space.models.document import Document
from novamind.features.knowledge_space.repository.document_repository import DocumentRepository
from novamind.features.knowledge_space.repository.knowledge_base_repository import (
    KnowledgeBaseRepository,
)
from novamind.features.knowledge_space.schemas.enums import ChunkType
from novamind.features.knowledge_space.schemas.knowledge_base_schema import (
    build_runtime_parsing_config,
)
from novamind.features.knowledge_space.services.document_file_types import (
    AUDIO_FILE_TYPES,
    IMAGE_FILE_TYPES,
    VIDEO_FILE_TYPES,
)
from novamind.features.knowledge_space.services.media_processing import (
    is_vlm_quota_or_auth_error,
)
from novamind.features.knowledge_space.services.pipeline_steps import (
    TailInputs,
    begin_step,
    check_document_cancelled,
    extract_parse_metadata_summary,
    finish_step_committed,
    load_pipeline_context,
    persist_parsed_text,
    run_post_parse_tail,
)
from novamind.features.user.services.model_config_service import ModelConfigService
from novamind.shared.utils.time_utils import now_china
from sqlalchemy.ext.asyncio import AsyncSession

# figure 占位符协议：__FIGURE_URL__{salt}_{artifact_id}__（salt 为文档内容
# 绑定盐，解析器生成，见 document_model 协议注释）。替换/剥除均为精确串
# 匹配（目标只来自解析器占位符全集），不做模式匹配——同形正文不可伪造。
# 旧的无盐形态仅存在于盐化之前解析的存量产物，重解析即消亡。

# figure 图片上传门禁：解析路径会产出 figure_regions 的格式全集（含容器
# 格式——zip/eml/msg 的成员图片经重编号合并后走同一上传链）。新增产出
# figure 的格式在此登记，与解析器支持面同步演化。
_FIGURE_UPLOAD_FILE_TYPES = frozenset({
    "pdf", "xlsx", "xls", "docx", "ppt", "pptx", "epub", "zip", "eml", "msg",
})
if TYPE_CHECKING:
    # 仅用于类型注解（``Optional["DocumentTask"]`` 前向引用），避免运行期循环 import。
    from novamind.features.knowledge_space.models.document_task import DocumentTask
    from novamind.features.knowledge_space.services.pipeline_steps import PipelineContext

# 文本文档解析策略合法值域（与 schema PdfParsingConfig/TextParsingConfig 的
# Literal 对齐；schema 校验正常拦截脏值，此处防御绕过 schema 的存量脏数据，
# 如手改 DB）。图片等非文本模态的 strategy 走各自分发，不经此函数。
_TEXT_PARSING_STRATEGIES = frozenset({"default", "deepdoc", "external_ocr", "mineru", "vlm"})


def resolve_text_parsing_strategy(parsing_config: dict[str, Any], document_id: int) -> str:
    """归一并校验文本文档解析策略，未知值显式拒绝（不可重试）。

    缺失/None 归一为 default；未知策略（如手改 DB 写入 "cloud_ocr"）历史上
    会静默落 default 分支按内置 reader 解析——扫描件抽出 0 字符才暴露，且
    错误信息误导用户去切 full 模式。

    Args:
        parsing_config: 运行时解析配置（build_runtime_parsing_config 产物或任务快照）。
        document_id: 文档 id，用于异常上下文。

    Returns:
        合法策略名（default / deepdoc / external_ocr / mineru / vlm）。

    Raises:
        PermanentProcessingError: 策略名不在合法值域（重试不可能成功）。
    """
    strategy = parsing_config.get("strategy")
    strategy = "default" if strategy is None else str(strategy)
    if strategy not in _TEXT_PARSING_STRATEGIES:
        raise PermanentProcessingError(
            document_id=document_id,
            error_message=(
                f"未知解析策略: {strategy}（合法值: {sorted(_TEXT_PARSING_STRATEGIES)}）。"
                "配置可能绕过了 schema 校验，请检查知识库解析配置"
            ),
        )
    return strategy


def _raise_on_empty_parse(
    full_text: str,
    parse_result: Any,
    parsing_config: dict[str, Any],
    document_id: int,
    file_type: str | None = None,
) -> None:
    """解析跑完但 0 字符 → 抛 DocumentProcessingError，不静默当成功。

    文案按格式分化——"检查 OCR 模型"只对 PDF 成立（文字层 + OCR 融合是 PDF
    唯一内置策略的能力面）；其它格式（txt/docx/ofd/eml…）0 字符意味着源文件
    本身没有可提取正文，给 PDF 文案会把用户引向无关的 OCR 排查（doc 952 空 OFD
    夹具实测误导）。

    PDF：文字层+OCR 融合（唯一内置策略）跑完仍 0 字符，意味着文字层为空且 OCR
    也未识别到文字——可能是 OCR 模型未就绪或页面本就是纯无字图片。

    守"没选就不兜底"原则：不自动回退到其它策略，由用户显式切换（保证解析路径可追踪）。

    Args:
        full_text: 解析产出全文。
        parse_result: 解析结果对象（取 metadata 诊断信息）。
        parsing_config: 文本解析配置（strategy）。
        document_id: 文档 ID。
        file_type: 文档扩展名（小写），决定文案走 PDF 分支还是通用分支；None 视作非 PDF。
    """
    if full_text.strip():
        return
    meta = parse_result.metadata or {}
    pages = meta.get("pages")
    strategy = parsing_config.get("strategy", "deepdoc")
    ext = (file_type or "").lower()
    if ext != "pdf":
        label = f"{ext} 文档" if ext else "文档"
        hint = (
            f"解析抽出 0 字符：{label}经 {strategy} 策略解析后没有任何文本内容。"
            f"源文件可能本身没有可提取的正文（空文档、仅占位结构或纯图片内容），"
            f"请检查文件内容是否正确。"
        )
    else:
        ocr_sources = meta.get("ocr_sources") or []
        if strategy == "default":
            # default = Python 库纯文字层：0 字符几乎必然是无文字层的扫描件——
            # 指向 deepdoc 策略而非 OCR 模型排查
            hint = (
                f"解析抽出 0 字符：PDF 走 default 策略（Python 库纯文字层提取）"
                f"未提取到文字层（pages={pages or '?'}）——该文件大概率是扫描件/"
                f"图片型 PDF。请在知识库配置中把 PDF 解析策略切换为 deepdoc"
                f"（文字层+OCR 融合，扫描件适用），或改用外部 OCR。"
            )
        elif strategy == "vlm":
            hint = (
                f"解析抽出 0 字符：VLM 转写线产出为空"
                f"（strategy=vlm, pages={pages or '?'}）——所有页面均未得到可入库"
                f"内容。请检查 VLM 模型是否可用（配置中心 vlm 段连通性）、或换用"
                f"deepdoc/外部 OCR 策略。"
            )
        else:
            hint = (
                f"解析抽出 0 字符：PDF 已完成文字层/OCR 融合解析仍无文本"
                f"（strategy={strategy}, pages={pages or '?'}, ocr_sources={ocr_sources}）——"
                f"文字层为空且 OCR 未识别到文字。请检查 OCR 模型是否就绪"
                f"（运行 scripts/download_deepdoc_models.py --check）或确认页面非纯无字图片。"
            )
    raise PermanentProcessingError(document_id=document_id, error_message=hint)


async def _load_pipeline_targets(
    session: AsyncSession,
    document_id: int,
    kb_id: int,
    space_id: int,
    task: Optional["DocumentTask"],
) -> tuple[Document, "DocumentTask"] | None:
    """管道目标加载段：加载文档、获取/创建任务记录并标记处理中。

    Args:
        session: 数据库会话。
        document_id: 文档 ID。
        kb_id: 知识库 ID（任务缺失自动创建时归属）。
        space_id: 空间 ID（同上）。
        task: 调用方传入的任务记录（None 时按 document_id 查找/创建）。

    Returns:
        (document, task)；文档或知识库缺失时返回 None（调用方直接结束）。
    """
    doc_repo = DocumentRepository(session)
    kb_repo = KnowledgeBaseRepository(session)

    document = await doc_repo.get_by_id(document_id)
    if not document:
        return None

    # 获取或确保任务记录
    from novamind.features.knowledge_space.models.document_task import TaskStatus

    if task is None:
        from novamind.features.knowledge_space.repository.document_task_repository import (
            DocumentTaskRepository,
        )

        _task_repo = DocumentTaskRepository(session)
        task = await _task_repo.get_by_document_id(document_id)
        if task is None:
            task = await _task_repo.create(
                {
                    "document_id": document_id,
                    "kb_id": kb_id,
                    "space_id": space_id,
                    "status": TaskStatus.PENDING,
                    "pipeline_config": None,
                    "queued_at": now_china(),
                }
            )
    if task.status != TaskStatus.PROCESSING:
        task.mark_processing()

    kb = await kb_repo.get_by_id(document.kb_id)
    if not kb:
        return None
    return document, task


async def _try_text_snapshot_resume(
    *,
    document: Document,
    session: AsyncSession,
    task: "DocumentTask",
    logger,
    model_config_port: ModelConfigService | None,
    ctx: "PipelineContext",
    splitting_config: dict[str, Any],
) -> tuple[bool, str, Any | None]:
    """文本快照 resume 段：解析指纹匹配即复用快照产物走 resume 尾。

    Args:
        document: 文档 ORM 实例。
        session: 数据库会话。
        task: 处理任务记录。
        logger: 结构化日志器。
        model_config_port: 调用方注入的模型配置服务（resume 尾注入用）。
        ctx: 管道配置上下文。
        splitting_config: 当前生效切分配置（漂移检测与 resume 尾用）。

    Returns:
        (resumed, parse_fingerprint, resume_minio_client)——resumed 为 True
        时快照命中且终态已落库（调用方直接结束）；否则返回计算出的解析
        指纹与快照客户端，供正常路径保存快照复用。
    """
    # 断点续跑：解析指纹匹配即复用快照，跳过昂贵解析（VLM/OCR 可能已付费成功）。
    # fail-open：指纹不匹配/无快照/读失败一律走全量解析路径。
    from novamind.features.knowledge_space.services.pipeline_snapshots import (
        canonical_json,
        compute_parse_fingerprint,
        load_parse_snapshot,
        payload_fingerprint_matches,
        resolve_figure_short_paths,
        restore_frame_paths,
        restore_time_alignment,
        snapshot_fingerprint,
        snapshots_enabled,
    )
    from novamind.shared.storage.client_factory import ClientFactory

    document_id = document.id
    resume_minio_client = None
    parse_fingerprint = ""
    if snapshots_enabled():
        try:
            resume_minio_client = await ClientFactory.get_minio_client()
            parsing_config_for_fp = build_runtime_parsing_config(
                ctx.pipeline_config.get("parsing", {}), document.file_type
            )
            parse_fingerprint = compute_parse_fingerprint(
                parsing_config_for_fp,
                file_hash=document.file_hash or "",
                file_type=document.file_type or "",
            )
        except Exception as fp_exc:
            logger.warning(
                "解析指纹计算失败，本次按无快照处理", document_id=document_id, error=str(fp_exc),
            )

    parse_snapshot_payload: dict[str, Any] | None = None
    if snapshots_enabled() and parse_fingerprint and resume_minio_client is not None:
        if snapshot_fingerprint(document, "parse") == parse_fingerprint:
            snap = await load_parse_snapshot(document, resume_minio_client, logger)
            # payload 内嵌指纹校验（防双 worker 交错写同名对象后指针/内容错配）
            if snap and payload_fingerprint_matches(snap, "parse_fingerprint", parse_fingerprint):
                if isinstance(snap.get("full_text"), str) and snap["full_text"].strip():
                    parse_snapshot_payload = snap

    if parse_snapshot_payload is None:
        return False, parse_fingerprint, resume_minio_client

    # ===== 快照命中：复用解析产物，跳过解析/图片上传 =====
    # 写入侧 build_parse_snapshot_payload 保证 parse_metadata 恒为 dict（or {}），
    # 此处 or {} 兜底后即定型，下游读取点无需再 isinstance 守卫。
    resume_meta = parse_snapshot_payload.get("parse_metadata") or {}
    resume_prechunked = [
        (str(text), dict(meta or {}))
        for text, meta in (parse_snapshot_payload.get("prechunked_items") or [])
    ]
    resumed_time_alignment = parse_snapshot_payload.get("time_alignment")
    resumed_frame_paths = restore_frame_paths(parse_snapshot_payload.get("frame_paths"))

    # 切分配置漂移检测（审计 P1#3）：文本切分实际发生在 parse 阶段内
    # （DeepDoc rechunk），parse 指纹不含切分配置。快照记录了产出
    # prechunked_items 时的生效切分配置，与当前配置不一致时放弃旧分块、
    # 改走 full_text 重切（run_post_parse_tail 的非 prechunked 分支），
    # 贵的解析产物仍然复用。
    snap_splitting = parse_snapshot_payload.get("splitting_config")
    split_config_drifted = (
        snap_splitting is not None
        and canonical_json(snap_splitting) != canonical_json(splitting_config or {})
    )

    # figure 链接短路径化（新快照已在首跑写入短文件名，此处对旧存量快照兜底）：
    # 按 region 的 minio_object_name 补算 image_url = basename。旧快照若存的
    # 是历史预签名 URL（无 minio_object_name 的更旧版本），map 为空按原文复用。
    image_url_map: dict[str, str] = {}
    try:
        image_url_map = resolve_figure_short_paths(
            parse_snapshot_payload, logger,
        )
    except Exception as url_exc:
        logger.warning(
            "figure 短路径补算失败（保留原文）", document_id=document_id, error=str(url_exc),
        )
    full_text = parse_snapshot_payload["full_text"]
    resume_chunks = [text for text, _meta in resume_prechunked]
    # 历史快照/上传失败残留的占位符剥除（不进 embedding/ES content）。
    # 剥除全集 = 快照 region 的占位符串（新快照带盐/旧快照兜底旧形态）；
    # 旧快照正文里已替换的历史预签名 URL 不在占位符形态，无法回收——按原文
    # 复用（过期链接由重解析刷新）。
    snapshot_regions = (
        (parse_snapshot_payload.get("parse_metadata") or {}).get("figure_regions")
        or []
    )
    valid_placeholders = {
        region_placeholder_of(r)
        for r in snapshot_regions
        if isinstance(r, dict) and r.get("artifact_id")
    }
    full_text, resume_chunks = _restore_figure_links(
        full_text, resume_chunks, image_url_map, valid_placeholders
    )

    if split_config_drifted:
        logger.info(
            "切分配置已变更，放弃快照旧分块、按 full_text 重切（解析产物仍复用）",
            document_id=document_id,
        )
        resume_prechunked = None
        resume_chunks = []
        # 重切后 per-chunk 元数据失效，置空防张冠李戴（与批 H 的 rechunk 防错位一致）
        resume_meta = {k: v for k, v in resume_meta.items() if k != "chunk_structure"}

    await begin_step(session, task, "parsed")
    await finish_step_committed(session, task, "parsed", metrics={
                "char_count": len(full_text),
                "chunk_count": len(resume_chunks),
                "parse_strategy": resume_meta.get("strategy") or "resumed",
                "file_type": document.file_type,
                "resumed": True,
                **({"split_config_drifted": True} if split_config_drifted else {}),
    })
    from novamind.core.middleware import metrics as pipeline_metrics
    pipeline_metrics.inc("snapshot_parse_hits")
    logger.info(
        "解析快照命中，复用解析产物（跳过解析）",
        document_id=document_id,
        parse_fingerprint=parse_fingerprint,
        char_count=len(full_text),
        chunk_count=len(resume_chunks) if resume_prechunked is not None else None,
    )
    # resume 路径同样要落解析全文（审计 P2：首跑 persist 失败时无自愈路径；
    # 快照全文是占位符版，重签 URL 后落盘即最终形态）
    await persist_parsed_text(document, full_text, session, logger)
    _resume_tail_result = await run_post_parse_tail(TailInputs(
        document=document,
        session=session,
        task=task,
        model_config_port=model_config_port,
        logger=logger,
        chunk_type=ChunkType.TEXT,
        embedding_config=ctx.embedding_config,
        pipeline_config=ctx.pipeline_config,
        splitting_config=splitting_config,
        # drifted 时 prechunked_items=None + full_text 兜底 → tail 走重切分支
        prechunked_items=resume_prechunked,
        full_text=full_text if resume_prechunked is None else "",
        parse_metadata=resume_meta,
        parse_fingerprint=parse_fingerprint,
        frame_paths=resumed_frame_paths or None,
        time_alignment=restore_time_alignment(resumed_time_alignment),
        user_id=document.uploader_id,
    ))
    parse_summary = extract_parse_metadata_summary(resume_meta)
    # parse_duration_ms 口径 = 本次续跑尾段耗时（started_at 仍是原任务起点，
    # 快照命中的解析阶段被跳过，差额即尾段实际开销），与正常路径的全程口径不同源。
    parse_duration_ms = (
        int((now_china() - task.started_at).total_seconds() * 1000) if task.started_at else None
    )
    _resume_reading_orders = resume_meta.get("reading_order")
    task.mark_completed(
        result=_build_completion_result(
            chunk_count=_resume_tail_result["chunk_count"],
            total_tokens=sum(len(c.split()) for c in resume_chunks),
            parse_strategy=resume_meta.get("strategy") or "",
            splitting_config=splitting_config,
            parse_summary=parse_summary,
            reading_order_count=(
                len(_resume_reading_orders) if _resume_reading_orders
                else parse_summary["reading_order_count"]
            ),
            char_count=len(full_text),
            ctx=ctx,
            parse_duration_ms=parse_duration_ms,
            resumed_from_snapshot=True,
        )
    )
    await session.commit()
    logger.info("文档处理完成（断点续跑）", document_id=document_id, chunk_count=len(resume_chunks))
    return True, parse_fingerprint, resume_minio_client


async def _run_text_parse_and_tail(
    *,
    session: AsyncSession,
    document: Document,
    task: "DocumentTask",
    logger,
    model_config_port: ModelConfigService | None,
    ctx: "PipelineContext",
    splitting_config: dict[str, Any],
    processor: DocumentProcessor,
    file_content: bytes | None,
    file_path: str | None,
    tmp_path: str,
    owns_tmp_path: bool,
    parse_fingerprint: str,
    resume_minio_client: Any | None,
) -> None:
    """文本正常解析段：按策略解析 → figure 上传 → 全文/快照持久化 → 尾段 → 终态。

    Args:
        session: 数据库会话。
        document: 文档 ORM 实例。
        task: 处理任务记录。
        logger: 结构化日志器。
        model_config_port: 调用方注入的模型配置服务。
        ctx: 管道配置上下文。
        splitting_config: 切分配置。
        processor: 文本分支已装配的 DocumentProcessor。
        file_content: 文件字节（file_content 路径透传解析策略）。
        file_path: 本地文件路径（file_path 路径透传解析策略）。
        tmp_path: 文本分支预备段产出的解析源路径。
        owns_tmp_path: tmp_path 是否为本函数职责清理（file_content 落盘产物）。
        parse_fingerprint: _try_text_snapshot_resume 计算的解析指纹。
        resume_minio_client: 快照客户端（未启用快照为 None）。
    """
    document_id = document.id

    # 快照保存所需（resume 段未命中时指纹/客户端由调用方透传回来）
    from novamind.features.knowledge_space.services.pipeline_snapshots import (
        build_parse_snapshot_payload,
        save_parse_snapshot,
        snapshots_enabled,
    )

    # ===== 无快照命中：正常解析路径 =====
    # 先读取原始解析全文，避免将切块结果回拼成"伪全文"再落 MinIO。

    parsing_config = build_runtime_parsing_config(
        ctx.pipeline_config.get("parsing", {}), document.file_type
    )
    logger.info(
        "文档解析配置已生成",
        document_id=document_id,
        file_type=document.file_type,
        parsing_strategy=parsing_config.get("strategy", "default"),
        deepdoc_parser_id=parsing_config.get("deepdoc_parser_id"),
        vlm_description_enabled=parsing_config.get("vlm_description_enabled", False),
        splitting_strategy=splitting_config.get("strategy", "recursive"),
        splitting_chunk_size=splitting_config.get("chunk_size", 1000),
        splitting_chunk_overlap=splitting_config.get("chunk_overlap", 100),
    )
    await begin_step(session, task, "parsed")
    parsing_strategy = resolve_text_parsing_strategy(
        parsing_config, document_id=document_id
    )
    if parsing_strategy == "external_ocr":
        # 扫描件/图片型 PDF：文字层为空，外部 OCR 是唯一可用的文本来源。
        # 产物走与 default 分支相同的 splitter 链路（尊重用户切分配置），
        # 不混入 DeepDoc 的哨兵重切（那套依赖 reading_order 坐标）。
        parse_result = await _parse_pdf_with_external_ocr_static(
            document=document,
            file_content=file_content,
            file_path=file_path,
            parse_config=parsing_config,
            splitting_config=splitting_config,
            processor=processor,
            _logger=logger,
        )
    elif parsing_strategy == "mineru":
        # 外部 MinerU 引擎（独立环境 CLI 子进程）：产物 markdown 走与
        # external_ocr 相同的 splitter 链路；引擎未安装显式终态失败。
        parse_result = await _parse_pdf_with_mineru_static(
            document=document,
            file_content=file_content,
            file_path=file_path,
            parse_config=parsing_config,
            splitting_config=splitting_config,
            processor=processor,
            _logger=logger,
        )
    elif parsing_strategy == "vlm":
        # VLM 文档转写线（pdf/ppt 共入）：逐页视觉化 → 页图入 MinIO →
        # VLM 逐页转写 markdown。图片类型的 vlm_doc 走图片分发口，不经此。
        parse_result = await _parse_pdf_with_vlm_static(
            document=document,
            file_content=file_content,
            file_path=file_path,
            parse_config=parsing_config,
            splitting_config=splitting_config,
            processor=processor,
            model_config_port=model_config_port,
            _logger=logger,
        )
    else:
        parse_result = await processor.parse_document_result(
            tmp_path,
            parsing_config=parsing_config,
            splitting_config=splitting_config,
        )
    # 原始文件已解析完，立即释放临时文件。不把 unlink 挂 try/finally 到整个
    # 管道——此前快照命中分支提前 return 绕过 finally，每个续跑任务泄漏一个
    # tmp 文件；解析抛错时任务行会标 FAILED，OS tmp 目录由系统清理兜底。
    # file_path 模式（worker 落盘文件）由 worker 侧 finally 统一清理，
    # 此处不动——双处 unlink 无害但会掩盖归属。
    if owns_tmp_path:
        try:
            Path(tmp_path).unlink(missing_ok=True)
        except OSError:
            pass
    full_text = parse_result.full_text
    chunks = parse_result.chunks
    logger.info(
        "文档解析结果",
        document_id=document_id,
        file_type=document.file_type,
        char_count=len(full_text),
        chunk_count=len(chunks),
        parse_metadata_keys=list(parse_result.metadata.keys())
        if parse_result.metadata
        else [],
        deepdoc_rechunked=parse_result.metadata.get("deepdoc_rechunked", False)
        if parse_result.metadata
        else False,
    )
    # 空文本检测：解析跑完但 0 字符——不静默当成功（否则前端看到"成功但无内容"的假成功）。
    # 守"没选就不兜底"原则：不自动回退到其它模式，抛错并给出可操作建议，让用户显式切换模式。
    _raise_on_empty_parse(
        full_text, parse_result, parsing_config, document_id, file_type=document.file_type
    )
    await finish_step_committed(session, task, "parsed", metrics={"char_count": len(full_text), "chunk_count": len(chunks), "parse_strategy": parsing_config.get("strategy", "default"), "file_type": document.file_type})

    # 上传 figure 图片到 MinIO 并把占位符替换为短文件名（figure_xxx.png）。
    # PDF full 模式（版面 figure）、Excel/DOCX（嵌入图片）都会产出
    # figure_regions + image_blobs；上传在 persist 之前完成，保证最终落盘的
    # 完整 MD 与 ES chunk content 都已含图片短路径。
    # 短文件名不可变、无时效，快照与最终产物同版，无需再区分「占位符版」。
    figure_regions = list((parse_result.metadata or {}).get("figure_regions") or [])
    image_url_map: dict[str, str] = {}
    if figure_regions and document.file_type.lower() in _FIGURE_UPLOAD_FILE_TYPES:
        from novamind.shared.storage.client_factory import ClientFactory

        minio_client = await ClientFactory.get_minio_client()
        image_url_map = await _upload_figure_images_to_minio(
            document, figure_regions, logger, minio_client=minio_client
        )
    if figure_regions or image_url_map:
        # 剥除全集 = 解析器插入的全部占位符（region 无 placeholder 键的旧契约
        # region 兜底旧形态串——与上传 map 的兜底 key 同构，两种 region 各自命中）
        valid_placeholders = {
            region_placeholder_of(r)
            for r in figure_regions
            if r.get("artifact_id")
        }
        full_text, parse_result.chunks = _restore_figure_links(
            full_text, parse_result.chunks, image_url_map, valid_placeholders
        )
        chunks = parse_result.chunks
    if figure_regions:
        if len(image_url_map) < len(figure_regions):
            logger.warning(
                "部分 PDF figure 图片上传失败，残留占位符已剥除（figure 能力降级）",
                document_id=document_id,
                failed_count=len(figure_regions) - len(image_url_map),
            )
        # 无论上传成败都清原始 PNG bytes：全失败路径若跳过清理，blob 会随
        # parse_metadata 整包序列化进 parse_meta.json 快照（体积 4-6 倍膨胀）
        _prune_figure_blobs(figure_regions)
    if image_url_map:
        logger.info(
            "PDF figure 图片占位符已替换",
            document_id=document_id,
            replaced_count=len(image_url_map),
            figure_region_count=len(figure_regions),
        )

    # 解析全文持久化到 MinIO（切块之前，立刻 commit 落库）
    await persist_parsed_text(document, full_text, session, logger)

    # 检查点 1：文档解析完成之后
    await check_document_cancelled(document_id)
    # 2-5. 切分/向量化/问题生成/索引：交由共享后置尾（文本传结构化 prechunked_items）
    chunk_structure = list((parse_result.metadata or {}).get("chunk_structure") or [])
    # deepdoc rechunk 后 chunk_structure 由 tagged_rechunk 重建（哨兵编码），与
    # chunks 条数一一对应，直接采用。仅当条数与 chunks 不齐（历史快照/旧路径
    # 残留的错位结构）才置空防张冠李戴——按 index 捡错位结构会拿到错误页码。
    if len(chunk_structure) != len(parse_result.chunks):
        if chunk_structure:
            logger.info(
                "chunk_structure 条数与 chunks 不齐，置空防错位",
                document_id=document_id,
                structure_count=len(chunk_structure),
                chunk_count=len(parse_result.chunks),
            )
        chunk_structure = []
    # 关系元数据（sentence_window/parent_child 的 chunk_role/parent_slot/
    # expansion_type，由 parse_document_result 按位透出）：与 chunk_structure
    # 同一防错位逻辑，条数不齐置空。按 index 合并进 prechunked_items 的
    # per-chunk meta——切分快照原样往返，resume 不丢关系。
    structure_meta = list((parse_result.metadata or {}).get("chunk_structure_meta") or [])
    if len(structure_meta) != len(parse_result.chunks):
        if structure_meta:
            logger.info(
                "chunk_structure_meta 条数与 chunks 不齐，置空防错位",
                document_id=document_id,
                meta_count=len(structure_meta),
                chunk_count=len(parse_result.chunks),
            )
        structure_meta = []
    prechunked_items = [
        (
            c,
            {
                **(chunk_structure[i] if i < len(chunk_structure) else {}),
                **(structure_meta[i] if i < len(structure_meta) else {}),
            },
        )
        for i, c in enumerate(parse_result.chunks)
    ]

    # 解析快照：persist 成功后保存（最终版全文 + 元数据 + 结构化分块 + 生效
    # 切分配置），供后续重试在指纹匹配时跳过昂贵解析。figure 短文件名不可变
    # 无时效，快照与最终产物同版。fail-open：保存失败不影响主流程。
    if snapshots_enabled() and parse_fingerprint and resume_minio_client is not None:
        snapshot_payload = build_parse_snapshot_payload(
            parse_fingerprint=parse_fingerprint,
            full_text=full_text,
            parse_metadata=parse_result.metadata,
            prechunked_items=prechunked_items,
            splitting_config=splitting_config or {},
        )
        await save_parse_snapshot(
            document, session, logger,
            minio_client=resume_minio_client,
            parse_fingerprint=parse_fingerprint,
            payload=snapshot_payload,
        )

    tail_result = await run_post_parse_tail(TailInputs(
        document=document,
        session=session,
        task=task,
        model_config_port=model_config_port,
        logger=logger,
        chunk_type=ChunkType.TEXT,
        embedding_config=ctx.embedding_config,
        pipeline_config=ctx.pipeline_config,
        splitting_config=splitting_config,
        prechunked_items=prechunked_items,
        parse_metadata=parse_result.metadata,
        parse_fingerprint=parse_fingerprint,
        user_id=document.uploader_id,
    ))
    parse_summary = extract_parse_metadata_summary(parse_result.metadata)

    # 5. 标记任务完成
    parse_duration_ms = (
        int((now_china() - task.started_at).total_seconds() * 1000) if task.started_at else None
    )
    task.mark_completed(
        result=_build_completion_result(
            chunk_count=tail_result["chunk_count"],
            total_tokens=sum(len(c.split()) for c in chunks),
            parse_strategy=parsing_config.get("strategy", "default"),
            splitting_config=splitting_config,
            parse_summary=parse_summary,
            reading_order_count=parse_summary["reading_order_count"],
            char_count=len(full_text),
            ctx=ctx,
            parse_duration_ms=parse_duration_ms,
        )
    )
    await session.commit()

    logger.info(
        "文档处理完成",
        document_id=document_id,
        chunk_count=len(chunks),
    )


async def execute_document_pipeline(
    session: AsyncSession,
    document_id: int,
    kb_id: int,
    space_id: int,
    filename: str,
    task: Optional["DocumentTask"] = None,
    model_config_port: ModelConfigService | None = None,
    *,
    file_content: bytes | None = None,
    file_path: str | None = None,
) -> None:
    """执行文档处理的核心 pipeline（独立函数，可被 arq worker 或直接调用）。

    Args:
        session: 数据库会话
        document_id: 文档 ID
        kb_id: 知识库 ID
        space_id: 空间 ID
        filename: 文件名
        task: 文档任务记录（None 时自动查找/创建）
        file_content: 文件内容（整包路径，与 file_path 二选一）
        file_path: 本地文件路径（大文件路径：worker 下载落盘后传路径，
            管道内按需 read_bytes，避免整包驻留内存；与 file_content 二选一）

    Raises:
        ValueError: file_content 与 file_path 同时给出或都缺失。
    """
    if (file_content is None) == (file_path is None):
        raise ValueError("file_content 与 file_path 必须二选一")

    _logger = get_logger(__name__)

    targets = await _load_pipeline_targets(session, document_id, kb_id, space_id, task)
    if targets is None:
        return
    document, task = targets

    # ===== 图片文档分支 =====
    file_ext = document.file_type.lower() if document.file_type else ""

    # 大文件路径（file_path 给出）时按分支按需读取：视频分支透传路径给引擎
    # （抽帧/归一化全程用文件句柄），图像/音频分支一次性 read_bytes（后续
    # 管道本就要整包 bytes），文本分支直接复用路径（本就写临时文件）。
    image_content = file_content
    audio_content = file_content
    if file_path is not None:
        if file_ext in IMAGE_FILE_TYPES:
            image_content = await asyncio.to_thread(Path(file_path).read_bytes)
        elif file_ext in AUDIO_FILE_TYPES:
            audio_content = await asyncio.to_thread(Path(file_path).read_bytes)

    if file_ext in IMAGE_FILE_TYPES:
        await _process_image_document_static(
            document, image_content, session, _logger, task=task,
            model_config_port=model_config_port,
        )
        return

    # ===== 视频文档分支（新增） =====
    if file_ext in VIDEO_FILE_TYPES:
        from novamind.features.knowledge_space.services.media_processing import (
            process_video_document,
        )

        await process_video_document(
            document, file_content, session, _logger, task=task,
            model_config_port=model_config_port,
            file_path=file_path,
        )
        return

    # ===== 音频文档分支（新增） =====
    if file_ext in AUDIO_FILE_TYPES:
        from novamind.features.knowledge_space.services.media_processing import (
            process_audio_document,
        )

        await process_audio_document(
            document, audio_content, session, _logger, task=task,
            model_config_port=model_config_port,
        )
        return

    # ===== 文本文档分支（现有逻辑）=====
    # 统一加载管道配置（space/kb/pipeline_config/embedding_config）
    ctx = await load_pipeline_context(session, document, task)

    # 获取 DocumentProcessor（传入空间配置的嵌入模型，确保语义切分使用正确模型）
    processor = await _get_document_processor_static(
        session, user_id=ctx.space_owner_id, model_name=ctx.embedding_model_name,
        model_config_port=model_config_port,
    )
    kb_config = ctx.pipeline_config
    splitting_config = kb_config.get("splitting", {})
    suffix = f".{document.file_type}"
    # 写盘入线程池：嵌入式 worker 与 API 共享事件循环，最大 100MB 的同步写
    # 会卡住全部并发请求（评审 P2-2）。file_path 已给出时直接复用（worker
    # 下载落盘的临时文件，消费方管线不变），不再复制一份。
    if file_path is not None:
        tmp_path = file_path
        _owns_tmp_path = False
    else:
        def _write_tmp() -> str:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(file_content)
                return tmp.name
        tmp_path = await asyncio.to_thread(_write_tmp)
        _owns_tmp_path = True

    # 断点续跑：解析指纹匹配即复用快照，跳过昂贵解析（VLM/OCR 可能已付费成功）。
    # fail-open：指纹不匹配/无快照/读失败一律走全量解析路径。
    # 指纹/快照客户端同时供正常路径的快照保存（_run_text_parse_and_tail）复用。
    resumed, parse_fingerprint, resume_minio_client = await _try_text_snapshot_resume(
        document=document, session=session, task=task, logger=_logger,
        model_config_port=model_config_port,
        ctx=ctx, splitting_config=splitting_config,
    )
    if resumed:
        return

    await _run_text_parse_and_tail(
        session=session, document=document, task=task, logger=_logger,
        model_config_port=model_config_port,
        ctx=ctx, splitting_config=splitting_config, processor=processor,
        file_content=file_content, file_path=file_path,
        tmp_path=tmp_path, owns_tmp_path=_owns_tmp_path,
        parse_fingerprint=parse_fingerprint,
        resume_minio_client=resume_minio_client,
    )


def _restore_figure_links(
    full_text: str,
    chunks: list[str],
    image_url_map: dict[str, str],
    valid_placeholders: set[str] | None = None,
) -> tuple[str, list[str]]:
    """figure 占位符统一处理（正常/resume 双分支共享，批次 4）：有 map 先替换
    为短路径 URL，再精确剥除「解析器插入但上传失败」的占位符（审计 P1#7，
    占位符进 embedding 污染向量、检索命中原样返回给用户/LLM）。

    Args:
        valid_placeholders: 解析器插入的占位符全集（figure_regions 全量提取）；
            None 时不剥除（map 内已含全部可替换项的场景）。剥除目标=全集-已
            替换，精确串匹配，正文同形文本不受影响。
    """
    if image_url_map:
        full_text = replace_figure_placeholders(full_text, image_url_map)
        chunks = [replace_figure_placeholders(c, image_url_map) for c in chunks]
    if valid_placeholders:
        full_text = replace_figure_placeholders(full_text, {}, strip_targets=valid_placeholders)
        chunks = [
            replace_figure_placeholders(c, {}, strip_targets=valid_placeholders)
            for c in chunks
        ]
    return full_text, chunks


def _build_completion_result(
    *,
    chunk_count: int,
    total_tokens: int,
    parse_strategy: str,
    splitting_config: dict[str, Any],
    parse_summary: dict[str, Any],
    reading_order_count: int,
    char_count: int,
    ctx: "PipelineContext",
    parse_duration_ms: int | None,
    resumed_from_snapshot: bool = False,
) -> dict[str, Any]:
    """构造 mark_completed 的 result dict（正常/resume 双分支共享，批次 4）。

    此前两分支各写一份近 30 键 dict，新增键需双处人工同步——resume 侧漏改
    无编译期报错，前端展示契约静默缺键。两分支全部差异点已参数化（策略名、
    reading_order 兜底、resumed 标记）。

    Args:
        parse_summary: extract_parse_metadata_summary 产物（parser_class 等
            字符串键与各 count 均从中取，与原两分支逐键等价）。
        reading_order_count: reading_order 键数；resume 分支带快照兜底逻辑，
            正常分支传 parse_summary 的同名值。
    """
    result: dict[str, Any] = {
        "chunk_count": chunk_count,
        "total_tokens": total_tokens,
        "parse_strategy": parse_strategy,
        "split_strategy": splitting_config.get("strategy", "recursive"),
        "chunk_size": splitting_config.get("chunk_size", DEFAULT_CHUNK_SIZE),
        "chunk_overlap": splitting_config.get("chunk_overlap", DEFAULT_CHUNK_OVERLAP),
        "parser_class": parse_summary["parser_class"],
        "pdf_mode": parse_summary["pdf_mode"],
        "layout_source": parse_summary["layout_source"],
        "vision_strategy": parse_summary["vision_strategy"],
        "table_region_count": parse_summary["table_region_count"],
        "figure_region_count": parse_summary["figure_region_count"],
        "reading_order_count": reading_order_count,
        "page_count": parse_summary["page_count"],
        "outline_count": parse_summary["outline_count"],
        "section_count": parse_summary["section_count"],
        "table_count": parse_summary["table_count"],
        "image_count": parse_summary["image_count"],
        "quality": parse_summary["quality"],
        "char_count": char_count,
        "embedding_model": ctx.embedding_model_name,
        "embedding_dim": ctx.embedding_dim,
        "parse_duration_ms": parse_duration_ms,
        "indexed_at": now_china().isoformat(),
    }
    if resumed_from_snapshot:
        result["resumed_from_snapshot"] = True
    return result


def _prune_figure_blobs(figure_regions: list[dict[str, Any]]) -> None:
    """清除 figure_regions 内的原始 PNG bytes（原地修改）。

    上传循环成功后已逐 region 清理；此函数兜底**全部/部分失败**的 region——
    bytes 若残留在 parse_metadata，会被整包 JSON 序列化进 parse_meta.json 快照
    （default=str 把 bytes 转义成巨串，体积膨胀约 4-6 倍）并驻留 worker 内存。
    """
    for region in figure_regions:
        region.pop("image_blobs", None)


async def _upload_figure_images_to_minio(
    document: Document,
    figure_regions: list[dict[str, Any]],
    logger,
    minio_client,
) -> dict[str, str]:
    """上传 PDF figure 图片到 MinIO，返回 {artifact_id: figure 短文件名}。

    每个 figure region 必须有 ``image_blobs``（PNG bytes 列表），取首张
    （``_encode_crops`` 的合成图或单页图）上传。上传成功后在 region 字典
    里写入 ``minio_object_name``（完整对象路径）和 ``image_url``（短文件名，
    相对 ``{base}_figures/`` 目录）；首个成功上传同时把目录锚点
    ``figures_object_dir`` 写进 ``document.storage``，figure 代理端点据此
    把短文件名还原成完整 object name。
    """
    image_url_map: dict[str, str] = {}
    storage = document.storage or {}
    base = storage.get("minio_object_name", "")
    if not base:
        # 静默 return 曾把「图片白传」变成无日志之谜——必须可观测
        logger.warning(
            "figure 上传跳过：document.storage 缺 minio_object_name 锚点",
            document_id=document.id,
            figure_count=len(figure_regions),
        )
        return image_url_map
    if not figure_regions:
        return image_url_map

    from io import BytesIO

    from novamind.engines.document.contracts import figures_dir_name
    from PIL import Image as PILImage

    figures_dir = figures_dir_name(base)

    for region in figure_regions:
        artifact_id = str(region.get("artifact_id") or "")
        if not artifact_id:
            logger.warning(
                "figure region 缺 artifact_id，跳过上传",
                document_id=document.id,
                region_keys=sorted(region.keys()),
            )
            continue
        blobs = list(region.get("image_blobs") or [])
        if not blobs:
            # 静默 continue 曾把「图片白传」变成无日志之谜——必须可观测
            logger.warning(
                "figure region 无 image_blobs，跳过上传",
                document_id=document.id,
                artifact_id=artifact_id,
                region_keys=sorted(region.keys()),
            )
            continue
        image_bytes = blobs[0]
        if len(image_bytes) < 100:
            logger.warning(
                "PDF figure 图片数据量过小，跳过上传",
                document_id=document.id,
                artifact_id=artifact_id,
                size_bytes=len(image_bytes),
                min_bytes=100,
            )
            continue
        try:
            img = PILImage.open(BytesIO(image_bytes))
            if img.width < 32 or img.height < 32:
                logger.warning(
                    "PDF figure 图片尺寸过小，跳过上传",
                    document_id=document.id,
                    artifact_id=artifact_id,
                    width=img.width,
                    height=img.height,
                )
                continue
        except Exception as exc:
            logger.warning(
                "PDF figure 图片格式检测失败，跳过上传",
                document_id=document.id,
                artifact_id=artifact_id,
                error=str(exc),
            )
            continue

        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", artifact_id)
        page = int(region.get("page_start") or 0)
        figure_file = f"figure_{safe_id}_{page}.png"
        object_name = f"{figures_dir}/{figure_file}"
        # map key = 完整占位符串（契约权威读取：region.placeholder 优先，含
        # 内容绑定盐；无 placeholder 键的旧 region 兜底无盐形态——替换函数
        # 按 key 原文替换，正文形态与 key 形态由 contracts 保证同构）
        placeholder = region_placeholder_of(region)
        try:
            await minio_client.upload_file(object_name, image_bytes, "image/png")
            # image_url 存短文件名（相对文档 figure 目录），不再存预签名 URL：
            # 签名串 ~300 字符且 1 小时过期，进 MD/ES/embedding 既污染检索与
            # 向量又必然失效。原始完整路径在 minio_object_name / figures_object_dir，
            # 渲染方经 figure 代理端点拼接。上传失败剥占位符语义不变。
            region["minio_object_name"] = object_name
            region["image_url"] = figure_file
            image_url_map[placeholder] = figure_file
            region.pop("image_blobs", None)
            # MySQL 目录锚点（幂等写入）：figure 代理端点按它把短文件名还原成
            # 完整 object name；persist_parsed_text 随后的 commit 一并落库。
            if storage.get("figures_object_dir") != figures_dir:
                document.storage = {**storage, "figures_object_dir": figures_dir}
                storage = document.storage
            logger.info(
                "PDF figure 图片上传成功",
                document_id=document.id,
                artifact_id=artifact_id,
                object_name=object_name,
            )
        except Exception as exc:
            logger.warning(
                "PDF figure 图片上传失败",
                document_id=document.id,
                artifact_id=artifact_id,
                object_name=object_name,
                error=str(exc),
            )
            continue

    return image_url_map




async def _process_image_document_static(
    document: Document,
    file_content: bytes,
    session,
    _logger,
    task=None,
    model_config_port: ModelConfigService | None = None,
):
    """图片文档解析：VLM 描述或 OCR 转文本后走文本 embedding

    支持两种策略：
    - vlm: 通过 VLM 生成图片描述文本，再走文本 Embedding 索引到 ES
    - deepdoc_ocr: 通过 DeepDoc OCR 提取图片文字，再走文本 Embedding 索引到 ES

    批次 5b：model_config_port 由调用方（execute_document_pipeline）注入，
    本模块级静态助手不再内部自建 ModelConfigService，以满足引擎接缝（零具体类导入）。
    """
    # 1. 统一加载管道配置（space/kb/pipeline_config/embedding_config）
    ctx = await load_pipeline_context(session, document, task)
    if not ctx.space:
        return
    embedding_config = ctx.embedding_config
    model_name = ctx.embedding_model_name
    if not model_name and model_config_port is not None:
        # 空间未配置 embedding 时回退用户默认模型——与文本分支
        # （_get_document_processor_static 的 user_default 回退）及 UI effectiveEmbeddingModel
        # 语义对齐；此前仅图片分支无回退，空间配置为 None 时图片文档必然失败
        model_name = await model_config_port.get_user_default_model_name(
            document.owner_id, "embedding"
        )

    if not model_name:
        raise PermanentProcessingError(
            document_id=document.id,
            error_message="该空间未配置嵌入模型，无法处理图片文件",
        )

    # 读取图片解析策略（从知识库的解析配置读取，优先 task.pipeline_config 快照）
    parsing_config = build_runtime_parsing_config(
        ctx.pipeline_config.get("parsing", {}), document.file_type
    )
    image_strategy = parsing_config.get("image_strategy", "vlm")

    # VLM 模型名只认嵌套 image.vlm_model：扁平 result["vlm_model"] 被 image/video
    # 共写（video 后写覆盖 image），图片文档解析时 video 留空不覆盖、但 video 配了
    # 模型时图片会静默串用视频的 VLM（跨模态污染、路径不可追踪）。与视频路径 B10
    # 修复同款：媒体各模态只读自己的嵌套配置，不读共享扁平键。
    image_nested_cfg = (ctx.pipeline_config.get("parsing", {}) or {}).get("image", {}) or {}
    image_vlm_model = str(image_nested_cfg.get("vlm_model") or "")
    # 备用 VLM 与配额失败跳过（批次2 配置对齐：与视频路径同名参数同语义）。
    # fallback：主模型配额/鉴权失败换备用重试一次；skip_on_quota：主备均失败时
    # 写占位描述继续（文档不失败）。默认关闭=fail fast 可修复配置后重试。
    image_vlm_fallback_model = str(image_nested_cfg.get("vlm_fallback_model") or "") or None
    image_vlm_skip_on_quota = bool(image_nested_cfg.get("vlm_skip_on_quota_error", False))

    # 检查点 0：配置读取后
    await check_document_cancelled(document.id)

    # ===== 断点续跑：解析快照命中即复用描述文本，跳过 VLM/OCR 昂贵调用 =====
    # fail-open：指纹不匹配/无快照/读失败一律走全量解析路径。此前图片路径只写
    # 快照、从不做命中检查（「只写不读」），RETRY 永远重跑 VLM/OCR——与文本分支
    # 同型的 P1#2 缺口。命中判定（重算指纹 → DB 指针 → payload 内嵌指纹三重校验）
    # 与 execute_document_pipeline 文本分支完全同构。
    from novamind.features.knowledge_space.services.pipeline_snapshots import (
        build_parse_snapshot_payload as _build_snap_payload,
    )
    from novamind.features.knowledge_space.services.pipeline_snapshots import (
        compute_parse_fingerprint as _compute_parse_fp,
    )
    from novamind.features.knowledge_space.services.pipeline_snapshots import (
        load_parse_snapshot as _load_parse_snap,
    )
    from novamind.features.knowledge_space.services.pipeline_snapshots import (
        payload_fingerprint_matches as _fp_matches,
    )
    from novamind.features.knowledge_space.services.pipeline_snapshots import (
        save_parse_snapshot as _save_parse_snap,
    )
    from novamind.features.knowledge_space.services.pipeline_snapshots import (
        snapshot_fingerprint as _snapshot_fp,
    )
    from novamind.features.knowledge_space.services.pipeline_snapshots import (
        snapshots_enabled as _snap_enabled,
    )
    from novamind.shared.storage.client_factory import ClientFactory as _SnapCF

    # 图片解析指纹（VLM/OCR 描述昂贵，重试时指纹匹配即免重跑）。指纹入参注入
    # 策略名+主 VLM 模型+备用 VLM 模型（全部读嵌套 image.*，与消费侧同源——
    # 扁平 vlm_model 被 video 覆盖后会把指纹也带偏），命中检查与保存侧共用同一次
    # 计算。调用必须走 keyword 形态（file_hash/file_type 为 keyword-only）：签名
    # 失配会 TypeError 并被下方 except 吞成 warning，导致快照链整体静默失效
    # （历史 bug）。skip_on_quota 只影响失败时的降级行为不影响成功产物，不进指纹。
    image_parse_fp = ""
    snap_minio = None
    if _snap_enabled:
        try:
            snap_minio = await _SnapCF.get_minio_client()
            image_fp_cfg = dict(parsing_config)
            image_fp_cfg["strategy"] = (
                f"image:{image_strategy}:{image_vlm_model}:{image_vlm_fallback_model or ''}"
                f":{image_nested_cfg.get('ocr_task') or ''}"
            )
            image_parse_fp = _compute_parse_fp(
                image_fp_cfg,
                file_hash=document.file_hash or "",
                file_type=document.file_type or "",
            )
        except Exception as fp_exc:
            _logger.warning("图片解析指纹计算失败，不启用快照", document_id=document.id, error=str(fp_exc))

    resumed_description = ""
    if image_parse_fp and snap_minio is not None and _snapshot_fp(document, "parse") == image_parse_fp:
        snap = await _load_parse_snap(document, snap_minio, _logger)
        # payload 内嵌指纹校验：防双 worker 交错写同名对象后指针/内容错配（与文本分支一致）
        if snap and _fp_matches(snap, "parse_fingerprint", image_parse_fp):
            snap_text = str(snap.get("full_text") or "")
            if snap_text.strip():
                resumed_description = snap_text
                _logger.info(
                    "图片解析快照命中，复用描述文本（跳过 VLM/OCR）",
                    document_id=document.id,
                    description_length=len(resumed_description),
                )

    # 图片「解析」阶段 = VLM/OCR 提取描述文本（等价文本管道的 parsed）。
    # 此前图片路径全程不写 step_progress，导致任务列表流程日志显示「-」。
    await begin_step(session, task, "parsed")

    # 2. 根据策略选择文本提取方式（快照命中即复用，跳过 VLM/OCR 调用）
    description_text = resumed_description
    resumed = bool(resumed_description)

    if resumed:
        pass  # 快照命中：描述文本已复用，跳过 VLM/OCR 调用
    elif image_strategy == "deepdoc_ocr":
        description_text = await _process_image_ocr_static(
            document=document,
            file_content=file_content,
            session=session,
            _logger=_logger,
        )
    elif image_strategy == "external_ocr":
        description_text = await _process_image_ocr_external_static(
            document=document,
            file_content=file_content,
            session=session,
            _logger=_logger,
            ocr_task=image_nested_cfg.get("ocr_task"),
        )
    elif image_strategy == "vlm_doc":
        # VLM 文档转写：图片即单页文档页 → 转写为 markdown（文档数字化语义，
        # 与 vlm 描述语义正交）。共用 pdf/ppt 的逐页转写核心；页图即原图
        # （上传时已入 MinIO，不再重复存页图）。
        if not image_vlm_model:
            raise PermanentProcessingError(
                document_id=document.id,
                error_message="vlm_doc 策略需要 VLM 模型：请在知识库解析配置中选择模型",
            )
        if model_config_port is None:
            raise PermanentProcessingError(
                document_id=document.id,
                error_message="模型配置服务不可用，无法解析 VLM 客户端（内部错误）",
            )
        vlm_client = await model_config_port.get_vlm_client_by_model(
            document.uploader_id, image_vlm_model
        )
        result = await _vlm_transcribe_pages(
            document=document,
            pages=[(file_content or b"", 1)],
            vlm_client=vlm_client,
            vlm_model_name=image_vlm_model,
            splitting_config={},
            processor=None,
            _logger=_logger,
            split=False,
            truth_texts=None,
            coverage_source="none",
        )
        description_text = result.full_text
    elif image_strategy == "combined":
        # OCR + VLM caption 合并：逐字层（图中文字/实体）双通道交叉、语义层来自
        # caption，重叠以 OCR 全文为准去重。VLM 失败时降级纯 OCR（失败方向安全：
        # 能力缺失而非错误结果），OCR 也失败才让文档失败。
        description_text = await _process_image_combined_static(
            document=document,
            file_content=file_content,
            session=session,
            _logger=_logger,
            model_config_port=model_config_port,
            vlm_model_name=image_vlm_model,
            vlm_fallback_model=image_vlm_fallback_model,
            task=task,
        )
        if not description_text:
            raise PermanentProcessingError(
                document_id=document.id,
                error_message="combined 策略下 OCR 与 VLM 均未产出文本",
            )
    else:
        # VLM 路径（默认）。vlm_model 必须由用户在解析配置中显式选择；
        # 不做"留空回退用户默认 VLM"的兜底——兜底会让解析路径不可追踪
        # （无法从配置看出实际用了哪个模型）。留空即显式抛错。
        vlm_model_name = image_vlm_model

        if not vlm_model_name:
            raise PermanentProcessingError(
                document_id=document.id,
                error_message="图片文档处理需要 VLM（视觉语言模型）来生成描述文本，请在知识库解析配置中启用 VLM 描述并选择模型",
            )

        # 批次 5b：用注入的 ModelConfigService，不再内部自建 ModelConfigService
        mcs = model_config_port
        try:
            description_text = await _generate_image_description(
                file_content=file_content,
                document=document,
                mcs=mcs,
                _logger=_logger,
                vlm_model_name=vlm_model_name,
                vlm_fallback_model=image_vlm_fallback_model,
            )
        except Exception as vlm_exc:
            # 主备均失败且用户开启跳过：写占位描述继续（文档不失败）。占位文本
            # 进索引但内容自述无信息量——失败方向安全（用户显式选择了降级），
            # 任务 metrics 记录供 kb-ops 质量基线统计。未开启则原样上抛 fail fast。
            if not image_vlm_skip_on_quota or not is_vlm_quota_or_auth_error(vlm_exc):
                raise
            _logger.warning(
                "图片VLM主备模型均配额/鉴权失败，按配置写占位描述继续",
                error=str(vlm_exc),
                document_id=document.id,
            )
            description_text = (
                "【主体描述】图片描述生成失败（VLM 配额/鉴权错误），当前为占位内容，"
                "请重试解析以获取真实描述。\n【图中文字】无\n【图表数据】无\n"
                "【实体】无\n【视觉特征】无\n【场景类型】照片"
            )

        if not description_text:
            raise PermanentProcessingError(
                document_id=document.id,
                error_message=f"VLM 模型 {vlm_model_name} 未能生成图片描述文本",
            )

    # 3. 图片文本持久化到 MinIO（立刻 commit 落库）
    await persist_parsed_text(document, description_text, session, _logger)
    if task:
        await finish_step_committed(session, task, "parsed", metrics={
                    "image_strategy": image_strategy,
                    "description_length": len(description_text),
                })

    # 断点续跑：快照未命中（全量解析完成）时保存解析快照。命中侧与保存侧共用
    # 上方同一 image_parse_fp/snap_minio 变量（同一变量贯穿两侧，非结构保证——
    # 指纹计算签名失配曾使整条快照链静默失效，见上方注释）。
    if image_parse_fp and not resumed and snap_minio is not None:
        try:
            await _save_parse_snap(
                document, session, _logger,
                minio_client=snap_minio,
                parse_fingerprint=image_parse_fp,
                payload=_build_snap_payload(
                    parse_fingerprint=image_parse_fp,
                    full_text=description_text,
                    parse_metadata={"strategy": image_strategy},
                ),
            )
        except Exception as snap_exc:
            _logger.warning("图片解析快照保存失败（不影响主流程）", document_id=document.id, error=str(snap_exc))

    _logger.info(
        "图片文本提取成功",
        document_id=document.id,
        image_strategy=image_strategy,
        description_length=len(description_text),
    )

    # 4. 空 OCR/VLM 结果：文档以空内容完成
    if not description_text or not description_text.strip():
        _logger.warning(
            "图片文本提取结果为空，文档将以空内容完成",
            document_id=document.id,
            filename=document.filename,
            image_strategy=image_strategy,
        )
        if task:
            task.mark_completed(result={
                "chunk_count": 0,
                "chunk_type": ChunkType.IMAGE,
                "image_strategy": image_strategy,
                "indexed_at": now_china().isoformat(),
            })
        await session.commit()
        return

    # 5-8. 切分/向量化/问题生成/索引：交由共享后置尾（与文本/音频/视频同路径）
    #      图片经 VLM/OCR 归一为描述文本后，后续逻辑全部共享，自动获得 question_generation
    #      等共享能力——修复此前图片路径自写 embedded/indexed 导致相似问不生成的缺口。
    #      切分统一走顶层通用策略（recursive/markdown/fixed_size/semantic），不再有模态子键
    #      覆盖。防御性丢弃遗留脏 image 子键（如旧版 image.strategy="single"），避免历史配置
    #      残留干扰；audio/video 子键同理由 SplittingConfig extra=ignore 在配置层丢弃。
    splitting_config = dict(ctx.pipeline_config.get("splitting", {}))
    splitting_config.pop("image", None)
    tail_result = await run_post_parse_tail(TailInputs(
        document=document,
        session=session,
        task=task,
        model_config_port=model_config_port,
        logger=_logger,
        chunk_type=ChunkType.IMAGE,
        embedding_config=embedding_config,
        pipeline_config=ctx.pipeline_config,
        splitting_config=splitting_config,
        full_text=description_text,
        parse_fingerprint=image_parse_fp or None,
        user_id=document.uploader_id,
    ))

    # 9. 标记任务完成
    result = {
        "chunk_count": tail_result["chunk_count"],
        "indexed_at": now_china().isoformat(),
        "chunk_type": ChunkType.IMAGE,
        "image_strategy": image_strategy,
        "description_length": len(description_text),
        "total_questions": tail_result.get("total_questions", 0),
    }
    if task:
        task.mark_completed(result=result)
    await session.commit()

    _logger.info(
        "图片文档处理完成",
        document_id=document.id,
        model=model_name,
        image_strategy=image_strategy,
        description_length=len(description_text),
        chunks=tail_result["chunk_count"],
    )


async def _process_image_ocr_static(
    document: Document,
    file_content: bytes,
    session,
    _logger,
) -> str:
    """使用 DeepDoc OCR 提取图片文字。

    通过 DeepDoc 的 RAGFlowFigureParser（内含 PaddleOCR）提取图片中的文字，
    返回提取的文本。OCR 推理在独立线程中执行（asyncio.to_thread）。
    """
    from novamind.engines.document.integrations.deepdoc.core.engine import DeepDocParser

    file_type = (document.file_type or "png").lower()
    _logger.info(
        "DeepDoc OCR 图片解析开始",
        document_id=document.id,
        file_type=file_type,
    )

    engine = DeepDocParser()

    try:
        # DeepDocParser 按 file_type 扩展名路由到 _parse_figure_sync（runtime_parser.py:156），
        # 不接受 parser_id 参数；此前误调 aparse_bytes（DeepDocEngine 的方法）导致
        # AttributeError 被下方 except 静默吞成空文本，文档以 0 chunk"成功"完成。
        result = await engine.parse_bytes(
            file_bytes=file_content,
            file_type=file_type,
        )
    except Exception as exc:
        # 不再静默吞错：依赖缺失（figure.py 顶层 import cv2 失败）、引擎异常等必须上抛为
        # 任务 FAILED，让用户看到清晰错误而非"成功但空内容"。图片本身无文字（result 为空）
        # 不是异常，由调用方 _process_image_document_static:467 的"空内容完成"分支处理。
        raise DocumentProcessingError(
            document_id=document.id,
            error_message=f"DeepDoc OCR 解析失败：{exc}",
        ) from exc

    ocr_text = result.full_text.strip() if result else ""

    _logger.info(
        "DeepDoc OCR 图片解析完成",
        document_id=document.id,
        char_count=len(ocr_text),
        chunk_count=len(result.chunks) if result else 0,
    )

    return ocr_text


# combined 策略下并入 caption 的 OCR 文本上限（字符）。OCR 全文超过该值时截尾
# 并入——图片内文字量超过 3000 字符属极端场景（整页文档照片），保护性截断防止
# caption+OCR 合并文本爆掉切分与 embedding。
_COMBINED_OCR_MAX_CHARS = 3000


async def _process_image_ocr_external_static(
    document: Document,
    file_content: bytes,
    session,
    _logger,
    ocr_task: str | None = None,
) -> str:
    """使用外部 OCR 服务（配置中心 ocr 段，如 qwen3.5-ocr）提取文字。

    统一经 OcrConnector：PDF 走 document_parsing 整本直传（版面结构经
    render_markdown 转入库文本），图片走 multi_lan 单图识别。异常映射与
    ASR 路径同风格——配置错/文件损坏为永久性，服务瞬时失败为可重试。
    """
    from novamind.engines.document.media.ocr import (
        OcrConnector,
        OcrCredentialsMissingError,
        OcrFileInvalidError,
        OcrRequestError,
    )
    from novamind.features.knowledge_space.services.media_processing import (
        build_engine_ocr_config,
    )

    file_type = (document.file_type or "png").lower()
    _logger.info(
        "外部 OCR 图片解析开始",
        document_id=document.id,
        file_type=file_type,
        ocr_task=ocr_task or "auto",
    )

    connector = OcrConnector(build_engine_ocr_config())
    try:
        result = await connector.recognize(
            file_content=file_content, file_type=file_type, ocr_task=ocr_task
        )
    except (OcrCredentialsMissingError, OcrFileInvalidError) as exc:
        raise PermanentProcessingError(
            document_id=document.id,
            error_message=f"外部 OCR 配置或文件错误：{exc}",
        ) from exc
    except OcrRequestError as exc:
        raise DocumentProcessingError(
            document_id=document.id,
            error_message=f"外部 OCR 服务调用失败（可重试）：{exc}",
        ) from exc

    text = result.render_markdown().strip()
    _logger.info(
        "外部 OCR 图片解析完成",
        document_id=document.id,
        protocol=result.protocol,
        page_count=result.page_count,
        char_count=len(text),
    )
    return text


def _guard_pdf_payload(
    content: bytes, *, document: Document, strategy: str, file_type: str = "pdf"
) -> None:
    """外部 PDF/PPT 解析分支的前置载荷快检（魔数 + 打开密码），失败即终态。

    external_ocr/mineru/vlm 把原始字节直交外部服务/子进程/VLM，坏文档会白耗
    外部算力后才失败；deepdoc 分支的同款防线在 pdf.py 入口，此处对齐。只做
    零成本快检，不替代外部引擎自身的文件校验。

    Args:
        file_type: ppt/pptx 走 OOXML zip 魔数快检并跳过 PDF 打开密码检查
            （转换交 soffice，加密 pptx 由其报错）；其余按 PDF 检查。

    Raises:
        PermanentProcessingError: 魔数不符（伪格式/损坏包，重试无益）
            或 needs_pass 加密（打开密码，页数据不可访问）。权限密码
            （owner password）不拦，与 pdf.py 判据一致。
    """
    import fitz

    if file_type in ("ppt", "pptx"):
        # OOXML（pptx）为 PK zip；老 .ppt 为 OLE2 头。只做存在性快检，
        # 结构合法性交 soffice 转换报错
        stripped = content.lstrip()
        if not (stripped.startswith(b"PK") or stripped.startswith(b"\xd0\xcf\x11\xe0")):
            raise PermanentProcessingError(
                document_id=document.id,
                error_message=(
                    f"解析策略 {strategy} 仅支持 PPT/PPTX，但文件内容不是"
                    " PowerPoint 文档（魔数缺失，可能是其它格式改名或文件损坏）"
                ),
            )
        return

    if not content.lstrip().startswith(b"%PDF-"):
        raise PermanentProcessingError(
            document_id=document.id,
            error_message=(
                f"解析策略 {strategy} 仅支持 PDF，但文件内容不是 PDF"
                "（魔数缺失，可能是其它格式改名或文件损坏）"
            ),
        )
    try:
        doc = fitz.open(stream=content, filetype="pdf")
    except Exception:
        # 打开类失败不在此定性——加密检测是前置快检，损坏细节交外部引擎
        # 报出，避免双重报错口径
        return
    try:
        if doc.needs_pass:
            raise PermanentProcessingError(
                document_id=document.id,
                error_message="PDF 文档已加密（打开密码），请解密后上传",
            )
    finally:
        doc.close()


async def _parse_pdf_with_external_ocr_static(
    document: Document,
    file_content: bytes | None,
    file_path: str | None,
    parse_config: dict[str, Any],
    splitting_config: dict[str, Any],
    processor,
    _logger,
):
    """PDF strategy=external_ocr：整本对外部 OCR 识别后按用户切分配置分块。

    与图片分支的区别在于产物必须与文本分支同构——后续 figure/快照/切分
    快照/后置尾复用同一条链路，因此这里产出 DeepDocParseResult 而非裸文本。
    file_path 由调用方透传：大文件（worker 落盘）直接读盘，避免整包驻留内存。
    """
    from novamind.engines.document.integrations.deepdoc.core.models import DeepDocParseResult
    from novamind.engines.document.media.ocr import (
        OcrConnector,
        OcrCredentialsMissingError,
        OcrFileInvalidError,
        OcrRequestError,
    )
    from novamind.features.knowledge_space.services.media_processing import (
        build_engine_ocr_config,
    )

    ocr_task = parse_config.get("pdf_ocr_task")
    _logger.info(
        "外部 OCR PDF 解析开始",
        document_id=document.id,
        file_type=document.file_type,
        ocr_task=ocr_task or "document_parsing",
    )

    if file_path is not None:
        content = await asyncio.to_thread(Path(file_path).read_bytes)
    else:
        content = file_content or b""
    _guard_pdf_payload(content, document=document, strategy="external_ocr")

    connector = OcrConnector(build_engine_ocr_config())
    try:
        ocr_result = await connector.recognize(
            file_content=content,
            file_type=(document.file_type or "pdf").lower(),
            ocr_task=ocr_task,
        )
    except (OcrCredentialsMissingError, OcrFileInvalidError) as exc:
        raise PermanentProcessingError(
            document_id=document.id,
            error_message=f"外部 OCR 配置或文件错误：{exc}",
        ) from exc
    except OcrRequestError as exc:
        raise DocumentProcessingError(
            document_id=document.id,
            error_message=f"外部 OCR 服务调用失败（可重试）：{exc}",
        ) from exc

    full_text = ocr_result.render_markdown().strip()
    split_items = await processor.split_text_items(
        full_text,
        strategy=str(splitting_config.get("strategy", "recursive")),
        **extract_splitting_params(splitting_config),
    )
    chunks = [t for t, _meta in split_items]
    chunk_structure_meta = [m for _t, m in split_items]
    metadata: dict[str, Any] = {
        "parser": "external_ocr",
        "file_type": (document.file_type or "pdf").lower(),
        "split_strategy": str(splitting_config.get("strategy", "recursive")),
        "ocr_protocol": ocr_result.protocol,
        "ocr_page_count": ocr_result.page_count,
    }
    # 关系元数据仅在非空时写键，与 parse_document_result 的默认分支同约定
    if any(chunk_structure_meta):
        metadata["chunk_structure_meta"] = chunk_structure_meta
    _logger.info(
        "外部 OCR PDF 解析完成",
        document_id=document.id,
        protocol=ocr_result.protocol,
        page_count=ocr_result.page_count,
        char_count=len(full_text),
        chunk_count=len(chunks),
    )
    return DeepDocParseResult(full_text=full_text, chunks=chunks, metadata=metadata)


async def _parse_pdf_with_mineru_static(
    document: Document,
    file_content: bytes | None,
    file_path: str | None,
    parse_config: dict[str, Any],
    splitting_config: dict[str, Any],
    processor,
    _logger,
):
    """PDF strategy=mineru：交外部 MinerU 引擎（独立环境 CLI 子进程）解析。

    与 external_ocr 分支同构——产物必须与文本分支同构，后续快照/切分/后置
    尾复用同一条链路，因此这里产出 DeepDocParseResult。引擎未安装（cli_path
    为空）属配置错误不可重试；子进程执行失败（超时/崩溃/产物缺失）可重试。
    file_path 由调用方透传：大文件（worker 落盘）直接读盘，避免整包驻留内存。
    """
    from novamind.engines.document.integrations.deepdoc.core.models import DeepDocParseResult
    from novamind.engines.document.integrations.mineru import (
        MineruExecutionError,
        MineruNotAvailableError,
        parse_pdf,
    )
    from novamind.features.knowledge_space.services.media_processing import (
        build_engine_mineru_config,
    )

    config = build_engine_mineru_config()
    _logger.info(
        "MinerU 解析开始",
        document_id=document.id,
        tier=config.tier,
        timeout=config.timeout,
    )

    if file_path is not None:
        content = await asyncio.to_thread(Path(file_path).read_bytes)
    else:
        content = file_content or b""
    _guard_pdf_payload(content, document=document, strategy="mineru")

    try:
        result = await parse_pdf(
            content=content,
            file_name=document.filename or "input.pdf",
            config=config,
        )
    except MineruNotAvailableError as exc:
        raise PermanentProcessingError(
            document_id=document.id,
            error_message=f"MinerU 引擎不可用（不可重试）：{exc}",
        ) from exc
    except MineruExecutionError as exc:
        raise DocumentProcessingError(
            document_id=document.id,
            error_message=f"MinerU 解析失败（可重试）：{exc}",
        ) from exc

    full_text = result.full_text.strip()
    split_items = await processor.split_text_items(
        full_text,
        strategy=str(splitting_config.get("strategy", "recursive")),
        **extract_splitting_params(splitting_config),
    )
    chunks = [t for t, _meta in split_items]
    chunk_structure_meta = [m for _t, m in split_items]
    metadata: dict[str, Any] = {
        "parser": "mineru",
        "file_type": (document.file_type or "pdf").lower(),
        "split_strategy": str(splitting_config.get("strategy", "recursive")),
        "mineru_page_count": result.page_count,
        # 产物图片契约与 deepdoc figure_regions 同构：markdown 相对引用已替换
        # 为带盐占位符，下面的统一上传链（门禁含 pdf）照常处理
        "figure_regions": list(result.figures),
    }
    # 关系元数据仅在非空时写键，与 parse_document_result 的默认分支同约定
    if any(chunk_structure_meta):
        metadata["chunk_structure_meta"] = chunk_structure_meta
    _logger.info(
        "MinerU 解析完成",
        document_id=document.id,
        page_count=result.page_count,
        char_count=len(full_text),
        chunk_count=len(chunks),
    )
    return DeepDocParseResult(full_text=full_text, chunks=chunks, metadata=metadata)


# VLM 转写线的单页并发上限：页间相互独立，4 并发在单用户配置中心的 VLM
# 速率限制内已足够；页序由 gather 前的索引映射保证，不依赖完成顺序。
_VLM_TRANSCRIBE_CONCURRENCY = 4
# 页标记契约与 mineru 产物一致（<!-- page N of M -->），入库前剥除
_VLM_PAGE_MARK = re.compile(r"<!--\s*page\s+\d+\s+of\s+(\d+)\s*-->")

# 页级覆盖率及格线（低于触发单页重试；重试后仍低于仅标记不失败）
_VLM_COVERAGE_PASS = 0.95


async def _upload_vlm_page_images(
    document: Document,
    pages: Iterator[tuple[bytes, int]],
    _logger,
) -> int:
    """流式消费页图迭代器，逐页持久化到 MinIO（{base}_pages/page_NNNN.jpg）。

    页图是辅助产物（重解析/审计用）：storage 无 minio 锚点时告警跳过，
    不阻断解析主链（失败方向安全：产物缺失 ≠ 解析失败）。每页的 MinIO
    地址写入 document.storage["pages"]（page + object_name 清单），MySQL
    侧可直接按页定位，不依赖命名约定反推；目录锚点 pages_object_dir 保留。

    M-08：页图源为流式渲染产出，此处逐页拉取（渲染重活在 to_thread）→
    上传 → 再拉下一页，渲染位图随产出即释放，无全量渲染列表二次驻留；
    迭代器由本函数耗尽（无锚点降级路径同样耗尽——调用方收集侧依赖流动
    产出，渲染器持有的 PDF 句柄也须走完 finally 释放）。

    Args:
        document: 文档行（storage 携带 minio_object_name 锚点）。
        pages: [(页图 JPEG 字节, 页号从 1 起)] 迭代器。
        _logger: 结构化日志器。

    Returns:
        页数（含上传失败页），供日志与文字层真值对账。
    """
    storage = dict(document.storage or {})
    base = storage.get("minio_object_name")
    page_source = iter(pages)
    total = 0
    if not base:
        while await asyncio.to_thread(next, page_source, None) is not None:
            total += 1
        _logger.warning(
            "VLM 页图未持久化：文档缺少 MinIO 锚点",
            document_id=document.id,
        )
        return total
    from novamind.engines.document.contracts import page_image_object_name as _obj_name
    from novamind.shared.storage.client_factory import ClientFactory

    minio_client = await ClientFactory.get_minio_client()
    # 逐页地址清单进 documents.storage：MySQL 侧可直接按页取 MinIO 地址，
    # 不依赖命名约定反推（页图目录仍保留作前缀锚点）
    page_records: list[dict[str, Any]] = []
    uploaded = 0
    while True:
        item = await asyncio.to_thread(next, page_source, None)
        if item is None:
            break
        page_bytes, page_number = item
        total += 1
        object_name = _obj_name(base, page_number)
        try:
            await minio_client.upload_file(object_name, page_bytes, "image/jpeg")
            uploaded += 1
            page_records.append({"page": page_number, "object_name": object_name})
        except Exception as exc:  # noqa: BLE001 - 单页上传失败不阻断解析主链
            _logger.warning(
                "VLM 页图上传失败（跳过）",
                document_id=document.id,
                page=page_number,
                error=str(exc),
            )
    document.storage = {
        **storage,
        "pages_object_dir": f"{base}_pages",
        "pages": page_records,
    }
    _logger.info(
        "VLM 页图已持久化",
        document_id=document.id,
        uploaded=uploaded,
        total=total,
    )
    return total


async def _parse_pdf_with_vlm_static(
    document: Document,
    file_content: bytes | None,
    file_path: str | None,
    parse_config: dict[str, Any],
    splitting_config: dict[str, Any],
    processor,
    model_config_port,
    _logger,
):
    """VLM 文档转写线入口（pdf/ppt 共用）：视觉化 → 页图入 MinIO → 逐页转写。

    视觉化：pdf 直接逐页渲染（fitz）；ppt/pptx 先 soffice 转 PDF 再渲染
    （环境缺 soffice → 终态失败并给安装指引）。模型名按文件类型取对应
    直通键（pdf_vlm_model / ppt_vlm_model），留空 → 终态失败要求显式选择。

    Args:
        document: 文档行。
        file_content: 文件字节（inline 上传路径）。
        file_path: worker 落盘路径（二选一）。
        parse_config: 运行时解析配置。
        splitting_config: 用户切分配置。
        processor: DocumentProcessor（切分链）。
        model_config_port: 模型配置服务（VLM 客户端解析）。
        _logger: 结构化日志器。

    Returns:
        DeepDocParseResult（full_text/chunks/metadata），与 external 分支同构。
    """
    from novamind.engines.document.converters.ppt_converter import (
        PptConversionError,
        convert_ppt_to_pdf,
    )
    from novamind.engines.document.media.ocr.qwen import OcrFileInvalidError
    from novamind.setting.yaml_config.loader import get_config

    file_type = (document.file_type or "pdf").lower()
    if file_path:
        content = await asyncio.to_thread(Path(file_path).read_bytes)
    else:
        content = file_content or b""
    _guard_pdf_payload(content, document=document, strategy="vlm", file_type=file_type)

    # 模型名按文件类型取直通键（pdf/ppt 分别注入，避免与 image 平面 vlm_model 交叉）
    model_key = "ppt_vlm_model" if file_type in ("ppt", "pptx") else "pdf_vlm_model"
    vlm_model_name = str(parse_config.get(model_key) or "")
    if not vlm_model_name:
        raise PermanentProcessingError(
            document_id=document.id,
            error_message=(
                f"VLM 转写未选择模型：请在知识库解析配置中为"
                f"{'PPT' if file_type in ('ppt', 'pptx') else 'PDF'} 的 VLM 策略"
                f"选择 VLM 模型（配置中心 vlm 类型），不做默认回退"
            ),
        )
    if model_config_port is None:
        raise PermanentProcessingError(
            document_id=document.id,
            error_message="模型配置服务不可用，无法解析 VLM 客户端（内部错误）",
        )
    vlm_client = await model_config_port.get_vlm_client_by_model(
        document.uploader_id, vlm_model_name
    )

    # 视觉化：ppt 先 soffice 转 PDF（缺 soffice → 终态失败带安装指引），再统一逐页渲染
    if file_type in ("ppt", "pptx"):
        try:
            content = await convert_ppt_to_pdf(content, document.filename or "input.pptx")
        except PptConversionError as exc:
            raise PermanentProcessingError(
                document_id=document.id,
                error_message=f"PPT 视觉化失败（不可重试）：{exc}",
            ) from exc
    # M-08 流式渲染：逐页钳制像素预算→逐页上传→逐页收集待转写（转写阶段
    # 仍需全量页图，但渲染位图随产出释放，无整本渲染列表先驻留）。渲染侧
    # 错误在产出包装层归一为 OcrFileInvalidError，经调用方映射终态失败
    # （与原整本渲染失败语义对齐）；存储侧故障与页图上传失败不在此列，
    # 保持原语义（可重试 / 逐页跳过不阻断）
    render_budget = int(getattr(get_config().ocr, "render_max_page_pixels", 0) or 0)
    pages: list[tuple[bytes, int]] = []

    def _stream_pages_1based() -> Iterator[tuple[bytes, int]]:
        """产出即收集：页图进待转写列表，同时把渲染错误归一为载荷无效。"""
        from novamind.engines.document.media.ocr import qwen as qwen_mod

        page_iter = qwen_mod.iter_render_pdf_page_images(
            content, 144, max_page_pixels=render_budget
        )
        while True:
            try:
                blob, idx = next(page_iter)
            except StopIteration:
                return
            except Exception as exc:
                raise OcrFileInvalidError(f"PDF 页渲染失败: {exc}") from exc
            pages.append((blob, idx + 1))
            yield blob, idx + 1

    try:
        page_count = await _upload_vlm_page_images(
            document, _stream_pages_1based(), _logger
        )
    except OcrFileInvalidError as exc:
        raise PermanentProcessingError(
            document_id=document.id,
            error_message=f"PDF 页渲染失败（不可重试）：{exc}",
        ) from exc
    _logger.info(
        "VLM 转写视觉化完成",
        document_id=document.id,
        file_type=file_type,
        page_count=page_count,
        vlm_model=vlm_model_name,
    )

    # 覆盖率自检真值：视觉化所用的 PDF（含 ppt 转出的 PDF）逐页文字层；
    # 纯图片页（扫描件/图片型 PDF，文字层全空）→ DeepDoc OCR 对页图独立
    # 读取作代理真值（弱真值，宽及格线）——扫描件同样获得「检出→重试→标记」
    # 兜底；OCR 不可用/无文字 → 哨兵模式（覆盖率 None，只查空产出）
    from novamind.engines.document.media.ocr.qwen import extract_pdf_page_texts
    truth_texts = await asyncio.to_thread(extract_pdf_page_texts, content)
    if len(truth_texts) != page_count:
        truth_texts = None  # 页数不一致（异常防御）：退化为哨兵模式
        coverage_source = "none"
    coverage_pass = _VLM_COVERAGE_PASS
    coverage_source = "text_layer"
    if truth_texts and all(not (t or "").strip() for t in truth_texts):
        coverage_source = "none"
        try:
            from novamind.engines.document.media.vlm.vlm_utils import ocr_page_text_proxy

            proxy = [
                await asyncio.to_thread(ocr_page_text_proxy, blob) for blob, _num in pages
            ]
            if any((t or "").strip() for t in proxy):
                truth_texts = proxy
                coverage_pass = 0.70  # OCR 自身有小错：弱真值用宽及格线
                coverage_source = "ocr_proxy"
                _logger.info(
                    "文字层为空：启用 DeepDoc OCR 代理真值做覆盖率自检",
                    document_id=document.id,
                    pages=len(pages),
                    proxy_pages=sum(1 for t in proxy if (t or "").strip()),
                )
        except Exception as exc:  # noqa: BLE001 - 代理真值失败退回哨兵模式
            _logger.warning(
                "OCR 代理真值不可用，退回哨兵模式",
                document_id=document.id,
                error=str(exc),
            )

    return await _vlm_transcribe_pages(
        document=document,
        pages=pages,
        vlm_client=vlm_client,
        vlm_model_name=vlm_model_name,
        splitting_config=splitting_config,
        processor=processor,
        _logger=_logger,
        truth_texts=truth_texts,
        coverage_pass=coverage_pass,
        coverage_source=coverage_source,
    )


async def _vlm_transcribe_pages(
    document: Document,
    pages: list[tuple[bytes, int]],
    vlm_client,
    vlm_model_name: str,
    splitting_config: dict[str, Any],
    processor,
    _logger,
    *,
    split: bool = True,
    truth_texts: list[str | None] | None = None,
    coverage_pass: float = _VLM_COVERAGE_PASS,
    coverage_source: str = "text_layer",
):
    """VLM 逐页转写核心：并发受控、页序保持、页标记契约与 mineru 对齐。

    Args:
        document: 文档行。
        pages: [(页图 JPEG 字节, 页号从 1 起)]。
        vlm_client: 已解析的 VLM 客户端（BaseLLM）。
        vlm_model_name: 模型名（进 metadata 与日志）。
        splitting_config: 用户切分配置。
        processor: DocumentProcessor（切分链）。
        _logger: 结构化日志器。

    Args:
        split: 是否在核心内完成用户切分（pdf/ppt True；图片流 False——下游
            run_post_parse_tail 统一切分，传 processor=None）。
        truth_texts: 逐页真值（文字层/幻灯片文本，页序对齐；None 或含 None 的
            页跳过自检）。覆盖率 < 0.95 的页自动重试一次取较优产出；重试后
            仍不达标只把覆盖率写进元数据标记，不失败（失败方向安全）。

    Returns:
        DeepDocParseResult（full_text/chunks/metadata；split=False 时 chunks 为空）。

    Raises:
        DocumentProcessingError: 任一页转写失败/空产出（可重试）。
    """
    from novamind.engines.document.integrations.deepdoc.core.models import (
        DeepDocParseResult,
    )
    from novamind.shared.prompts.prompt_manager import PromptManager

    total = len(pages)
    prompt = PromptManager.get_template("vlm_transcribe_page")
    semaphore = asyncio.Semaphore(_VLM_TRANSCRIBE_CONCURRENCY)

    page_truth: dict[int, str | None] = {}
    if truth_texts:
        for idx, (blob, num) in enumerate(pages):
            t = truth_texts[idx] if idx < len(truth_texts) else None
            page_truth[num] = (t or "").strip() or None

    async def _call_vlm(page_bytes: bytes, page_number: int) -> str:
        # 大页图先降采样（与图片线同一 VLM 输入口径）
        small, down_mime = _downscale_image_for_vlm(page_bytes)
        mime = down_mime or "image/jpeg"
        messages = build_vlm_image_messages(file_bytes=small, mime_type=mime, text_prompt=prompt)
        async with semaphore:
            try:
                text = await generate_vlm_text_with_fallback(
                    vlm_client=vlm_client,
                    messages=messages,
                    max_tokens=8192,
                    temperature=0.1,
                    logger=_logger,
                    vlm_model=vlm_model_name,
                    log_context={"document_id": document.id, "page": page_number},
                )
            except Exception as exc:
                raise RuntimeError(f"第 {page_number} 页 VLM 调用失败: {exc}") from exc
        return (text or "").strip()

    async def _transcribe_one(page_bytes: bytes, page_number: int) -> tuple[int, str, float | None]:
        """转写一页：有真值时覆盖率自检，不达标自动重试一次取较优。"""
        truth = page_truth.get(page_number)
        text = await _call_vlm(page_bytes, page_number)
        cov = _vlm_cov_fn(text, truth)
        if cov is not None and cov < coverage_pass:
            _logger.warning(
                "VLM 页转写覆盖率不达标，自动重试一次",
                document_id=document.id,
                page=page_number,
                coverage=round(cov, 3),
                vlm_model=vlm_model_name,
            )
            text2 = await _call_vlm(page_bytes, page_number)
            cov2 = _vlm_cov_fn(text2, truth)
            if cov2 is not None and cov2 > cov:
                text, cov = text2, cov2
        return page_number, text, cov

    try:
        results = await asyncio.gather(
            *(_transcribe_one(blob, num) for blob, num in pages)
        )
    except Exception as exc:
        raise DocumentProcessingError(
            document_id=document.id,
            error_message=f"VLM 转写失败（可重试）：{exc}，模型={vlm_model_name}",
        ) from exc
    by_page = {num: text for num, text, _cov in results}
    coverages = {num: cov for num, _text, cov in results}
    missing = [num for num in range(1, total + 1) if not by_page.get(num)]
    if missing:
        raise DocumentProcessingError(
            document_id=document.id,
            error_message=(
                f"VLM 转写失败（可重试）：第 {missing} 页未产出内容"
                f"（空返回），模型={vlm_model_name}"
            ),
        )
    # 低覆盖页只标记不失败：重试后仍不达标说明是该页的系统性形态差异
    # （公式/表格 LaTeX 化等），覆盖数值进元数据供检索侧降权与质量统计
    flagged = [num for num, cov in coverages.items() if cov is not None and cov < coverage_pass]
    if flagged:
        _logger.warning(
            "VLM 页转写覆盖率重试后仍不达标（已标记）",
            document_id=document.id,
            pages=flagged,
            coverages={str(n): round(coverages[n], 3) for n in sorted(coverages)},
            vlm_model=vlm_model_name,
        )

    # 拼接（页标记与 mineru 产物同契约）→ 提页数 → 剥标记
    joined_parts = []
    for blob, num in pages:
        page_block = f"<!-- page {num} of {total} -->\n{by_page[num]}"
        joined_parts.append(page_block)
    full_text = "\n\n".join(joined_parts)
    page_count = total
    full_text = _VLM_PAGE_MARK.sub("", full_text).strip()
    if not full_text:
        raise DocumentProcessingError(
            document_id=document.id,
            error_message=f"VLM 转写产出为空（共 {total} 页），模型={vlm_model_name}",
        )

    chunks: list[str] = []
    chunk_structure_meta: list = []
    split_strategy: str | None = None
    if split:
        split_items = await processor.split_text_items(
            full_text,
            strategy=str(splitting_config.get("strategy", "recursive")),
            **extract_splitting_params(splitting_config),
        )
        chunks = [t for t, _meta in split_items]
        chunk_structure_meta = [m for _t, m in split_items]
        split_strategy = str(splitting_config.get("strategy", "recursive"))
    metadata: dict[str, Any] = {
        "parser": "vlm",
        "file_type": (document.file_type or "pdf").lower(),
        "vlm_page_count": page_count,
        "vlm_model": vlm_model_name,
        # 逐页覆盖率（None=该页无真值，哨兵模式）；kb-ops 质量基线可统计
        "vlm_page_coverages": [coverages.get(num) for _blob, num in pages],
        "vlm_coverage_source": coverage_source,
        "vlm_coverage_pass": coverage_pass,
    }
    if split_strategy:
        metadata["split_strategy"] = split_strategy
    if any(chunk_structure_meta):
        metadata["chunk_structure_meta"] = chunk_structure_meta
    _logger.info(
        "VLM 转写完成",
        document_id=document.id,
        page_count=page_count,
        char_count=len(full_text),
        chunk_count=len(chunks),
        vlm_model=vlm_model_name,
    )
    return DeepDocParseResult(full_text=full_text, chunks=chunks, metadata=metadata)


async def _process_image_combined_static(
    document: Document,
    file_content: bytes,
    session,
    _logger,
    model_config_port,
    vlm_model_name: str | None = None,
    vlm_fallback_model: str | None = None,
    task=None,
) -> str:
    """combined 策略：DeepDoc OCR + VLM 结构化 caption 合并入库。

    组合逻辑：
    - VLM caption 成功：merged = 结构化 caption + OCR 补充段（caption 中
      【图中文字】已逐字转录的常规场景下 OCR 补充多为空——按重叠词去重）。
      caption 的【实体】【图表数据】中数字/型号在 OCR 全文完全无踪 → 幻觉
      信号写日志与任务 metrics（warning-only，不改写入库文本）。
    - VLM 失败（含配额类全部失败）：降级纯 OCR 继续（能力缺失方向安全）。
    - OCR 失败：不阻塞——caption 单独可用（与 vlm 策略等价）。
    - 双双失败：返回空串，由调用方抛错。

    Returns:
        合并后的入库文本；双失败返回空串。
    """
    # 1. OCR 先行（本地推理、无配额；失败不阻塞 caption 通道）
    ocr_text = ""
    try:
        ocr_text = await _process_image_ocr_static(
            document=document,
            file_content=file_content,
            session=session,
            _logger=_logger,
        )
    except Exception as ocr_exc:
        _logger.warning(
            "combined 策略 OCR 失败，降级纯 VLM caption",
            document_id=document.id,
            error=str(ocr_exc),
        )

    # 2. VLM caption（与 vlm 策略同一生成函数，fallback/空描述语义一致）
    caption_text = ""
    try:
        if not vlm_model_name:
            raise ValueError("combined 策略需要 VLM 模型，请在解析配置中选择")
        caption_text = await _generate_image_description(
            file_content=file_content,
            document=document,
            mcs=model_config_port,
            _logger=_logger,
            vlm_model_name=vlm_model_name,
            vlm_fallback_model=vlm_fallback_model,
        )
    except Exception as vlm_exc:
        _logger.warning(
            "combined 策略 VLM caption 失败，降级纯 OCR",
            document_id=document.id,
            error=str(vlm_exc),
        )
        if task is not None and hasattr(task, "metrics") and isinstance(task.metrics, dict):
            task.metrics["image_combined_vlm_failed"] = True

    # 3. 双失败：空串交由调用方抛错
    if not caption_text and not ocr_text:
        return ""

    # 4. 单通道成功：直接用（失败方向安全——有一路真实产物就不丢文档）
    if not caption_text:
        return ocr_text
    if not ocr_text:
        return caption_text

    # 5. 双通道成功：caption + OCR 补充（重叠去重）+ 幻觉交叉校验
    caption_body = _extract_caption_text_portion(caption_text)
    merged_parts = [caption_text]
    if not _text_subsumed(caption_body, ocr_text):
        merged_parts.append("【OCR 补充】" + ocr_text[:_COMBINED_OCR_MAX_CHARS])

    hallucination_signals = _check_caption_hallucination(caption_text, ocr_text)
    if hallucination_signals:
        _logger.warning(
            "图片 caption 与 OCR 交叉校验发现幻觉信号（warning-only，不改写入库文本）",
            document_id=document.id,
            signals=hallucination_signals,
        )
        if task is not None and hasattr(task, "metrics") and isinstance(task.metrics, dict):
            task.metrics["image_caption_hallucination_signals"] = hallucination_signals
    return "\n".join(merged_parts)


def _extract_caption_text_portion(caption_text: str) -> str:
    """取 caption 的【图中文字】段体（与 OCR 全文做重叠判定的基准）。无该段返回全文。"""
    for name, body in _split_image_caption_sections(caption_text):
        if name == "【图中文字】":
            return body
    return caption_text


def _text_subsumed(caption_portion: str, ocr_text: str, min_overlap_ratio: float = 0.6) -> bool:
    """OCR 全文是否已被 caption 基本覆盖（重叠词比例判定）。

    对 OCR 全文按长度 ≥2 的片段抽样（中文 4 字滑窗 + 英数 token），统计出现在
    caption 中的比例；≥ min_overlap_ratio 视为 caption 已转录了 OCR 内容，
    不再并入【OCR 补充】（防同内容双份入库稀释 embedding）。纯标点/空白
    OCR 结果视为已覆盖（无可补充内容）。

    Args:
        caption_portion: caption 的【图中文字】段体（比对基准）。
        ocr_text: OCR 全文。
        min_overlap_ratio: 覆盖率阈值，默认 0.6。

    Returns:
        True = caption 已基本覆盖 OCR 内容，无需并入补充段。
    """
    import re as _re

    cleaned_ocr = ocr_text.strip()
    if not cleaned_ocr:
        return True
    # 归一：去空白后比对（OCR 常见多余空格/换行）
    caption_norm = _re.sub(r"\s+", "", caption_portion)
    ocr_norm = _re.sub(r"\s+", "", cleaned_ocr)
    if not ocr_norm:
        return True

    # 中文字符滑窗（4 字）+ 英数连续段（≥2 字符）
    tokens = _re.findall(r"[一-鿿]{4}|[A-Za-z0-9]{2,}", ocr_norm)
    if not tokens:
        # 短 OCR（不足一个 4 字窗也无英数 token）：整串包含判定
        return ocr_norm in caption_norm
    hits = sum(1 for t in tokens if t in caption_norm)
    return hits / len(tokens) >= min_overlap_ratio


def _check_caption_hallucination(caption_text: str, ocr_text: str) -> list[str]:
    """caption↔OCR 交叉校验：caption 逐字段中的实体/数字在 OCR 全文无踪 → 幻觉信号。

    只校验「OCR 全文非空且 caption 声称图中文字丰富」的场景——OCR 为空时无
    反证基准（可能是图片真无文字，也可能 OCR 漏检），不产信号（失败方向安全：
    宁漏报不误报）。返回信号列表（human-readable），空列表=无信号。
    """
    import re as _re

    if not ocr_text.strip():
        return []

    ocr_norm = _re.sub(r"\s+", "", ocr_text)
    sections = dict(_split_image_caption_sections(caption_text))
    entities = sections.get("【实体】", "")
    # 「无」/空段不是声称，跳过
    if not entities or entities.strip() in ("无", ""):
        return []

    # 实体段按顿号/逗号拆项，逐项在 OCR 全文中找踪迹（子串归一匹配）
    items = [x.strip() for x in _re.split(r"[、，,;；]", entities) if x.strip() and x.strip() != "无"]
    missing = [
        item for item in items
        if len(_re.sub(r"\s+", "", item)) >= 2 and _re.sub(r"\s+", "", item) not in ocr_norm
    ]
    if not missing:
        return []
    # OCR 全文很短时反证力弱（漏检概率高），只报显著缺失（≥3 项缺失才产信号）
    if len(items) >= 3 and len(missing) < 3:
        return []
    return [f"caption 实体 {len(missing)}/{len(items)} 项在 OCR 全文无踪: {'、'.join(missing[:5])}"]








async def _get_document_processor_static(
    session: AsyncSession,
    user_id: int | None = None,
    model_name: str | None = None,
    model_config_port: ModelConfigService | None = None,
) -> DocumentProcessor:
    """获取文档处理器（静态方法用）

    批次 5b：model_config_port 由调用方注入，不再内部自建 ModelConfigService。
    """
    model_config_service = model_config_port
    if not model_name and user_id:
        model_name = await model_config_service.get_user_default_model_name(user_id, "embedding")
    if not model_name:
        raise PermanentProcessingError(
            document_id=0,
            error_message="未配置 Embedding 模型，请在模型配置中添加",
        )
    effective_user_id = user_id or 0
    embedding_client = await model_config_service.get_embedding_client_by_model(
        user_id=effective_user_id, model=model_name
    )
    return DocumentProcessor(embedding_client=embedding_client)





# 结构化 caption 的分段标题（与 image_description 模板严格对应）。
# 逐字层段落（图中文字/实体/图表数据）是 BM25 精确命中的来源，截断时必须保留。
_IMAGE_CAPTION_LITERAL_SECTIONS = ("【图中文字】", "【实体】", "【图表数据】")
_IMAGE_CAPTION_SECTIONS = ("【主体描述】",) + _IMAGE_CAPTION_LITERAL_SECTIONS + (
    "【视觉特征】", "【场景类型】",
)


def _truncate_image_description(text: str, _logger) -> str:
    """结构化 caption 的保护性截断（分段感知，非硬切尾）。

    超限时先砍最长的可牺牲段（主体描述/视觉特征——语义层信息在向量检索里
    有容错），保逐字层段落（图中文字/实体/图表数据——BM25 精确命中的唯一
    来源，砍掉即该图的型号/数字永远检索不到）。全部段都在限内时原样返回。

    Args:
        text: VLM 输出的结构化 caption。
        _logger: 日志器。

    Returns:
        截断后的文本；无分段结构时退化为尾部硬切（旧格式兼容）。
    """
    max_chars = _image_caption_max_chars()
    if len(text) <= max_chars:
        return text

    sections = _split_image_caption_sections(text)
    # 无分段结构（旧模板产物/模型不守格式）：退化为尾部硬切，不报错
    if len(sections) <= 1:
        _logger.warning(
            "图片描述超限且无分段结构，退化尾部硬切",
            original_len=len(text),
            max_chars=max_chars,
        )
        return text[:max_chars]

    # 保护性裁剪：逐字层不可动；非逐字段从最长者开始整段丢弃（整段丢弃保持
    # 段落结构完整——半段比缺段更伤害检索与阅读）
    dropped: list[str] = []
    flexible = [
        name for name, _body in sections if name not in _IMAGE_CAPTION_LITERAL_SECTIONS
    ]
    kept = dict(sections)
    while sum(len(v) for v in kept.values()) > max_chars and flexible:
        longest = max(flexible, key=lambda n: len(kept[n]))
        dropped.append(longest)
        del kept[longest]
        flexible.remove(longest)

    result = "".join(f"{name}{body}" for name, body in kept.items())
    if dropped:
        _logger.warning(
            "图片描述超限触发保护性截断（丢弃非逐字段）",
            dropped_sections=dropped,
            original_len=len(text),
            truncated_len=len(result),
            max_chars=max_chars,
        )
    # 全部可牺牲段丢光仍超限（逐字段自身巨大）：按段序保前 N 段，尾部硬切兜底
    if len(result) > max_chars:
        result = result[:max_chars]
    return result


def _split_image_caption_sections(text: str) -> list[tuple[str, str]]:
    """把结构化 caption 按【段名】切成 (段名, 段体) 列表（保序）。

    无任何已知段名时返回空列表（调用方退化尾部硬切）。同段名二次出现时，
    其段体并入**前一个保留段**尾部（就近归属，语义与首段一致）。
    """
    positions: list[tuple[int, str]] = []
    for name in _IMAGE_CAPTION_SECTIONS:
        idx = 0
        while True:
            idx = text.find(name, idx)
            if idx < 0:
                break
            positions.append((idx, name))
            idx += len(name)
    if not positions:
        return []
    positions.sort()
    # 同段名只保留首次位置；二次出现位置不作为切段边界（其文本归前一段）
    seen: set[str] = set()
    boundaries: list[tuple[int, str]] = []
    for pos, name in positions:
        if name not in seen:
            seen.add(name)
            boundaries.append((pos, name))
    if not boundaries:
        return []
    sections: list[tuple[str, str]] = []
    for i, (pos, name) in enumerate(boundaries):
        end = boundaries[i + 1][0] if i + 1 < len(boundaries) else len(text)
        body = text[pos + len(name):end]
        sections.append((name, body))
    return sections


def _image_caption_max_chars() -> int:
    """图片描述入库文本上限（字符）。YAML knowledge_base.parsing 配置，默认 4000。

    结构化 caption（含图中文字逐字转录）比旧自由文本长，2000 硬顶会把
    【实体】【图表数据】整段切掉。上限是宿主资源旋钮（embedding token 限制
    /索引体积），生产可按 embedding 模型上下文调整。
    """
    from novamind.setting.yaml_config.loader import get_config

    parsing_cfg = getattr(getattr(get_config(), "knowledge_base", None), "parsing", None)
    configured = getattr(parsing_cfg, "image_caption_max_chars", None) if parsing_cfg else None
    if configured and int(configured) > 0:
        return int(configured)
    return 4000


_VLM_IMAGE_MAX_LONG_EDGE = 2000


def _downscale_image_for_vlm(file_content: bytes) -> tuple[bytes, str | None]:
    """超长边大图等比降采样到 VLM 友好区间（仅 VLM 通道；OCR 保持原分辨率）。

    服务商对超大图会做服务端压缩（算法不可控，密集小字直接丢失）；主动做
    LANCZOS 降采样可控保真。EXIF 方向先转正（避免 VLM 看到旋转图）。
    解码失败原样返回（由服务商兜底，不在本地引入新的失败面）。

    Returns:
        (图片字节, 生效时的 mime 覆盖值)；未降采样时 mime 覆盖为 None。
    """
    from io import BytesIO

    from PIL import Image, ImageOps

    try:
        img = Image.open(BytesIO(file_content))
        img = ImageOps.exif_transpose(img)
        img.load()
    except Exception:
        return file_content, None
    long_edge = max(img.size)
    if long_edge <= _VLM_IMAGE_MAX_LONG_EDGE:
        if img.mode in ("RGB", "RGBA", "L", "P", "1"):
            return file_content, None
        # 非常规色彩空间（印刷图 CMYK 等）：小图也转 RGB 重编码——服务商对
        # CMYK JPEG 支持差（色彩反转），与降采样路径保持同一色彩
        buf = BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=92)
        return buf.getvalue(), "image/jpeg"
    scale = _VLM_IMAGE_MAX_LONG_EDGE / long_edge
    new_size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
    converted = img if img.mode in ("RGB", "L") else img.convert("RGB")
    resized = converted.resize(new_size, Image.LANCZOS)
    buf = BytesIO()
    resized.save(buf, format="JPEG", quality=92)
    return buf.getvalue(), "image/jpeg"


async def _generate_image_description(
    file_content: bytes,
    document: Document,
    mcs,  # ModelConfigService
    _logger,
    vlm_model_name: str | None = None,
    vlm_fallback_model: str | None = None,
) -> str:
    """调用 VLM 生成图片描述文本（结构化 caption，保护性截断，配额失败回退备用模型）

    Args:
        file_content: 图片二进制内容
        document: 文档对象
        mcs: ModelConfigService 实例
        _logger: 日志器
        vlm_model_name: VLM 主模型名（调用方保证非空，不兜底）
        vlm_fallback_model: 备用 VLM 模型名；主模型因配额/鉴权类错误失败时
            换该模型重试一次（与视频路径同名参数语义一致）。空/未配置不回退。

    Returns:
        结构化描述文本（经 _truncate_image_description 保护性截断）

    Raises:
        ValueError: VLM 未配置或返回空描述。
        Exception: 主/备模型均失败（调用方按 vlm_skip_on_quota_error 决定占位或抛错）。
    """
    from novamind.shared.prompts.templates import PromptManager

    # 1. 获取 VLM 客户端。vlm_model_name 由调用方 _process_image_document_static 保证非空
    #    （留空时已抛 DocumentProcessingError）；此处不做"回退用户默认 VLM"兜底，保证
    #    解析路径可追踪。
    if not vlm_model_name:
        raise ValueError("未配置 VLM 模型，请在模型配置中添加视觉模型")

    vlm_client = await mcs.get_vlm_client_by_model(document.uploader_id, vlm_model_name)

    file_ext = (document.file_type or "png").lower()
    mime_type = f"image/{file_ext}" if file_ext != "jpg" else "image/jpeg"

    # 大图降采样（仅 VLM 通道）：超长边主动 LANCZOS 缩到 2000px，防服务商
    # 端不可控压缩丢小字；未超限原样上送
    file_content, downscale_mime = _downscale_image_for_vlm(file_content)
    if downscale_mime:
        mime_type = downscale_mime
        _logger.info(
            "图片VLM输入已降采样",
            document_id=document.id,
            max_long_edge=_VLM_IMAGE_MAX_LONG_EDGE,
        )

    # 2. 获取结构化 caption prompt（固定分段：主体/文字/图表/实体/视觉/场景类型）
    description_prompt = PromptManager.get_template("image_description")

    # 3. 构建多模态消息（OpenAI 兼容格式）
    messages = build_vlm_image_messages(
        file_bytes=file_content,
        mime_type=mime_type,
        text_prompt=description_prompt,
    )

    # 4. 调用 VLM 生成描述。max_tokens 上限给足结构化分段空间
    #    （主体+逐字文字转录+图表数据+实体，密集表格图可到 2-3k tokens）
    log_ctx = {
        "document_id": document.id,
        "file_type": document.file_type,
    }
    try:
        description = await generate_vlm_text_with_fallback(
            vlm_client=vlm_client,
            messages=messages,
            max_tokens=3072,
            temperature=0.3,
            logger=_logger,
            vlm_model=vlm_model_name,
            log_context=log_ctx,
        )
    except Exception as exc:
        # 主模型配额/鉴权类失败且配置了备用模型：惰性取备用 client 重试一次
        # （与视频 describe_single 的 fallback 语义一致；非配额错误不触碰备用
        # 模型凭证）。其它错误原样上抛。
        if not (is_vlm_quota_or_auth_error(exc) and vlm_fallback_model):
            raise
        _logger.warning(
            "图片VLM主模型配额/鉴权失败，回退备用模型重试",
            fallback_model=vlm_fallback_model,
            error=str(exc),
            **log_ctx,
        )
        vlm_fallback_client = await mcs.get_vlm_client_by_model(
            document.uploader_id, vlm_fallback_model
        )
        description = await generate_vlm_text_with_fallback(
            vlm_client=vlm_fallback_client,
            messages=messages,
            max_tokens=3072,
            temperature=0.3,
            logger=_logger,
            vlm_model=vlm_fallback_model or "",
            log_context=log_ctx,
        )

    if not description or not description.strip():
        raise ValueError(f"VLM 返回空描述，模型: {vlm_model_name}")

    # 5. 保护性截断（分段感知，非硬切）
    return _truncate_image_description(description.strip(), _logger)


