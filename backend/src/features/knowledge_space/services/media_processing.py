"""音视频文档处理管道：视频走关键帧提取加 VLM 逐帧描述，音频走 ASR 转写，之后统一文本切分、embedding 与 ES 入库。"""

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from novamind.engines.document.integrations.mineru import MineruEngineConfig
    from novamind.engines.document.media.ocr import OcrEngineConfig

from novamind.engines.document.media.audio import (
    AsrConnector,
    AsrCredentialsMissingError,
    AsrRoute,
    AudioFileInvalidError,
    resolve_initial_prompt,
)
from novamind.engines.document.media.chunk_time_alignment import (
    build_frame_timeline_map,
    build_segment_timeline_map,
    format_time_anchor,
    merge_audio_into_frame_lines,
)
from novamind.engines.document.media.video import (
    AllFrameDescriptionsFailedError,
    dedup_frame_diff,
    describe_frame_sequence,
    describe_grouped,
    describe_rewrite,
    describe_single,
    describe_video_native,
    extract_frames_adaptive,
    extract_frames_adaptive_from_path,
    extract_frames_fixed,
    extract_frames_fixed_from_path,
    extract_frames_scene,
    extract_frames_scene_from_path,
)
from novamind.features.knowledge_space.exceptions import (
    DocumentProcessingError,
    LocalASRBusyError,
    PermanentProcessingError,
)
from novamind.features.knowledge_space.models.document import Document
from novamind.features.knowledge_space.models.document_task import DocumentTask
from novamind.features.knowledge_space.schemas.enums import ChunkType
from novamind.features.knowledge_space.schemas.knowledge_base_schema import (
    build_runtime_parsing_config,
)
from novamind.features.knowledge_space.services.pipeline_snapshots import (
    build_parse_snapshot_payload,
    compute_parse_fingerprint,
    load_parse_snapshot,
    payload_fingerprint_matches,
    restore_frame_paths,
    restore_time_alignment,
    save_parse_snapshot,
    snapshot_fingerprint,
    snapshots_enabled,
)
from novamind.features.knowledge_space.services.pipeline_steps import (
    PipelineContext,
    TailInputs,
    begin_step,
    check_document_cancelled,
    finish_step_committed,
    load_pipeline_context,
    persist_parsed_text,
    run_post_parse_tail,
)
from novamind.features.user.services.model_config_service import ModelConfigService
from novamind.shared.config import AudioConfig
from novamind.shared.utils.time_utils import now_china
from sqlalchemy.ext.asyncio import AsyncSession

# VLM 配额/鉴权类错误的特征串。这类错误通常不会因重试而恢复，应触发回退或跳过降级，
# 而不是让整个文档任务失败后还被 arq 重试 N 次。
_VLM_QUOTA_OR_AUTH_MARKERS = (
    "allocationquota",
    "freetieronly",
    "free quota",
    "免费额度",
    "quota",
    "exhausted",
    "403",
    "401",
    "unauthorized",
    "authentication",
    "permission denied",
)

def is_vlm_quota_or_auth_error(exc: BaseException) -> bool:
    """判断 VLM 调用异常是否属于配额/鉴权类（可降级，无需重试）。

    公共判定器（无下划线前缀）：视频/图片两条媒体路径共用，经 R2 跨 feature
    公共面规则供同 feature 内 document_pipeline 复用。
    """
    text = str(exc).lower()
    return any(marker in text for marker in _VLM_QUOTA_OR_AUTH_MARKERS)


# 兼容别名：media_processing 模块内部既有调用点沿用旧名
_is_vlm_quota_or_auth_error = is_vlm_quota_or_auth_error


async def _snap_minio():
    """快照读写的 MinIO 客户端获取（懒加载，失败由调用方 fail-open）。"""
    from novamind.shared.storage.client_factory import ClientFactory

    return await ClientFactory.get_minio_client()


def _probe_video_duration(file_path: str | None) -> float | None:
    """探测视频真实时长（秒）。

    Args:
        file_path: 本地视频路径；None（bytes-only 路径/测试）直接不可用。

    Returns:
        时长秒数；探测失败返回 None（能力缺失方向安全——调用方区分
        「探测不可用」与「真实 0 时长」，不做错误兜底值）。
    """
    if not file_path:
        return None
    try:
        from novamind.engines.document.media.video.video_utils import read_video_metadata

        return float(read_video_metadata(file_path).get("duration") or 0) or None
    except Exception:
        return None


def _probe_audio_duration(segments: list[dict[str, Any]]) -> float | None:
    """从 ASR segments 推断音频内容时长（末段结束时刻）。

    Args:
        segments: ASR 转写段列表（元素带 ``end`` 秒）。

    Returns:
        末段 ``end`` 最大值（尾部静音不计——ASR 内容时长是本领域口径）；
        无有效段时 None。
    """
    ends = [float(seg.get("end") or 0) for seg in segments if seg.get("end") is not None]
    return round(max(ends), 2) if ends else None


def _get_asr_connector(
    model_config_port: ModelConfigService | None = None,
) -> AsrConnector:
    """构造 ASR 连接器（每次调用即用即建——连接器无状态，构造零成本）。"""
    return AsrConnector(credentials_port=model_config_port)


async def _resolve_asr_route(
    document: Document,
    model_config_port: ModelConfigService,
    asr_model: str,
) -> tuple[str, str, str | None, str | None]:
    """解析 ASR 模型名到实际路由（连接器薄壳，视频音轨旧签名沿用）。

    本地 faster-whisper 家族不查凭证；云端模型凭证按名字精确匹配，找不到
    即抛错，不取「该用户第一个 ASR 配置」串用（审计 P1#8）。

    Raises:
        PermanentProcessingError: 云端模型凭证缺失或本地档位非法（配置错误）。
    """
    try:
        route = await _get_asr_connector(model_config_port).resolve_route(
            document, asr_model
        )
    except AsrCredentialsMissingError as exc:
        raise PermanentProcessingError(document_id=document.id, error_message=str(exc)) from exc
    api_key, base_url = route.api_key, route.base_url
    # 部署级兜底（发包模式改造上移）：云端协议凭证缺失时回读 YAML asr 段——
    # 此兜底原在引擎函数内回读全局配置，违反「引擎零 setting 依赖、宿主透传」
    # 的发包纪律；上移到宿主路由层后，引擎只消费透传值。
    if route.protocol in ("openai", "dashscope") and not api_key:
        from novamind.setting.yaml_config import get_config

        # getattr 取值：测试桩的配置对象可能只构造了部分段，缺字段视为未配置
        # （与「没选不兜底」一致，不做二次回退）
        asr_cfg = getattr(get_config(), "asr", None)
        api_key = getattr(asr_cfg, "openai_api_key", "") if route.protocol == "openai" else getattr(asr_cfg, "dashscope_api_key", "")
        if route.protocol == "openai" and not base_url:
            base_url = getattr(asr_cfg, "openai_base_url", "") or None
    return route.protocol, route.model, api_key, base_url


def _build_engine_audio_config() -> AudioConfig:
    """从 YAML 构造引擎 AudioConfig（音频文档与视频音轨共用的唯一构造点）。

    引擎侧 audio_utils 不 import setting；宿主在此注入本地 faster-whisper
    全量推理参数（模型档位/目录/设备/量化/束宽/VAD/CPU 线程）。
    """
    from novamind.setting.yaml_config import get_config

    parsing = get_config().knowledge_base.parsing
    # 发包模式改造上移：原引擎第 3 级「YAML asr.local_whisper_model_dir 回退」
    # 收编进宿主构造。优先级保序（红队 P0-1：合并进 dir 字段会反转——
    # 引擎视 dir 为第 1 级，「parsing 配档位名 + asr 配目录」组合下档位名
    # 会被陈旧目录静默覆盖）：仅当 parsing 段既无目录也无档位名时，asr
    # 目录才作为第 2.5 级兜底；档位名存在时保持档位名语义（其缓存目录由
    # 引擎按档位推导）。
    asr_cfg = getattr(get_config(), "asr", None)
    asr_model_dir = getattr(asr_cfg, "local_whisper_model_dir", "") if asr_cfg else ""
    if parsing.local_whisper_model_dir:
        whisper_model_dir: str | None = parsing.local_whisper_model_dir
    elif parsing.local_whisper_model:
        whisper_model_dir = None  # 档位名语义，引擎按档位推导缓存目录
    elif asr_model_dir:
        whisper_model_dir = asr_model_dir
    else:
        whisper_model_dir = None
    return AudioConfig(
        local_whisper_model_dir=whisper_model_dir,
        local_whisper_model=parsing.local_whisper_model,
        local_whisper_cpu_threads=parsing.local_whisper_cpu_threads,
        local_whisper_device=parsing.local_whisper_device,
        local_whisper_compute_type=parsing.local_whisper_compute_type,
        local_whisper_beam_size=parsing.local_whisper_beam_size,
        local_whisper_vad_enabled=parsing.local_whisper_vad_enabled,
        local_whisper_min_speech_dbfs=parsing.local_whisper_min_speech_dbfs,
        local_whisper_empty_result_retry_language=parsing.local_whisper_empty_result_retry_language,
        local_whisper_initial_prompt=parsing.local_whisper_initial_prompt,
    )



def build_engine_ocr_config() -> "OcrEngineConfig":
    """从 YAML 构造引擎 OcrEngineConfig（外部 OCR 接线唯一构造点）。

    引擎侧 ocr 模块不 import setting；宿主在此注入凭据与端点
    （api_key 支持 ${ENV_VAR} 占位符经 ConfigLoader 解析）。
    公开面：同 feature 文档管道（document_pipeline）经此构造连接器配置。
    """
    from novamind.engines.document.media.ocr import OcrEngineConfig
    from novamind.setting.yaml_config import get_config

    ocr = get_config().ocr
    return OcrEngineConfig(
        api_key=ocr.api_key,
        model=ocr.model,
        openai_base_url=ocr.openai_base_url,
        dashscope_base_url=ocr.dashscope_base_url,
        render_dpi=ocr.render_dpi,
        max_page_pixels=ocr.render_max_page_pixels,
        timeout=ocr.timeout,
    )


def build_engine_mineru_config() -> "MineruEngineConfig":
    """从 YAML 构造引擎 MineruEngineConfig（strategy=mineru 接线唯一构造点）。

    引擎侧 integrations/mineru 不 import setting；宿主在此注入命令与参数。
    cli_path 为空 = 引擎未安装，适配层显式上抛 MineruNotAvailableError。
    """
    from novamind.engines.document.integrations.mineru import MineruEngineConfig
    from novamind.setting.yaml_config import get_config

    mineru = get_config().mineru
    return MineruEngineConfig(
        cli_path=mineru.cli_path,
        tier=mineru.tier,
        timeout=mineru.timeout,
        extra_args=tuple(mineru.extra_args),
    )


def _resolve_default_local_asr_model() -> str:
    """解析本地 ASR 默认档位名（faster-whisper-{slug}）。

    与引擎、部署预装同一解析（``resolve_local_whisper_model_slug``）：YAML
    ``knowledge_base.parsing.local_whisper_model`` 显式档位优先；未配置时按推理
    设备选默认档（有 CUDA → large-v3，仅 CPU → small，无 GPU 自动降级）。此名字
    同时用于路由判定、转写日志/pipeline_result 透出与解析快照指纹，保证
    「配置 → 路由 → 产物标注」全链一致——实际生效的档位变了，指纹也随之变化。
    """
    from novamind.engines.document.media.audio import resolve_local_whisper_model_slug

    return f"faster-whisper-{resolve_local_whisper_model_slug(_build_engine_audio_config())}"


async def _run_asr_transcription(
    *,
    file_content: bytes,
    file_type: str,
    protocol: str,
    model: str,
    api_key: str | None,
    base_url: str | None,
    language: str | None,
    engine_audio_config: AudioConfig,
    document: Document,
    hotwords: list[str] | None = None,
    diarization_enabled: bool | None = None,
    speaker_count: int | None = None,
    logger=logging.getLogger(__name__),
) -> list:
    """按协议分发执行一次 ASR 转写（连接器委托薄壳，存量测试桩沿用此入口）。

    本地锁由调用方持有（音频文档/视频音轨均先 acquire 再进本函数），故
    ``lock_held=True``——连接器只负责 finally 释放与协议分发；热词仅本地
    协议生效，说话人分离仅 DashScope 生效——能力边界告警在连接器内统一处理。
    """
    connector = _get_asr_connector()
    route = AsrRoute(
        protocol=protocol, model=model, api_key=api_key, base_url=base_url
    )
    return await connector.transcribe_with_route(
        route,
        file_content=file_content,
        file_type=file_type,
        document=document,
        language=language,
        engine_audio_config=engine_audio_config,
        hotwords=hotwords,
        diarization_enabled=diarization_enabled,
        speaker_count=speaker_count,
        lock_held=True,
    )


async def clean_transcript_lines(
    transcript_lines: list[str],
    llm_client,
    logger,
    *,
    batch_size: int = 30,
    document_id: int | None = None,
) -> tuple[list[str], dict[str, int]]:
    """LLM 逐批清洗转写行（批次②双产物的 clean 侧）。

    行一一对应是硬契约（清洗产物按行号与 raw 锚点对齐）：每批 LLM 输出行数
    与输入不一致 → 该批整体降级用 raw（失败方向安全——宁可不清洗，不丢内容/
    不错位）。单批失败同样降级，文档不失败。

    Args:
        transcript_lines: raw 锚点行（``[HH:MM:SS#idx] text``）。
        llm_client: LLM 客户端（generate_text(prompt=messages, ...)）。
        logger: 日志记录器。
        batch_size: 每批送 LLM 的行数（转写行较短，30 行/批在上下文与
            请求数之间取平衡）。
        document_id: 日志上下文。

    Returns:
        (清洗后行列表——与输入等长，metrics)；
        metrics 键：clean_batches_total/clean_batches_failed/clean_lines_degraded。
    """
    from novamind.shared.prompts.templates import PromptManager

    metrics = {"clean_batches_total": 0, "clean_batches_failed": 0, "clean_lines_degraded": 0}
    if not transcript_lines or llm_client is None:
        return list(transcript_lines), metrics

    prompt_tpl = PromptManager.get_template("audio_transcript_clean")
    cleaned: list[str] = []
    for start in range(0, len(transcript_lines), batch_size):
        batch = transcript_lines[start : start + batch_size]
        metrics["clean_batches_total"] += 1
        try:
            response = await llm_client.generate_text(
                prompt=[{
                    "role": "user",
                    "content": f"{prompt_tpl}\n\n--- 转写行 ---\n" + "\n".join(batch),
                }],
                max_tokens=4096,
                temperature=0.1,
            )
            out_lines = [
                ln for ln in (response or "").splitlines() if ln.strip()
            ]
        except Exception as exc:
            logger.warning(
                "转写清洗 LLM 调用失败，该批降级用 raw",
                document_id=document_id,
                batch=start // batch_size + 1, error=str(exc),
            )
            out_lines = []
        # 行数校验（对齐契约）：不一致 → 该批整体降级
        if len(out_lines) != len(batch):
            if out_lines:
                logger.warning(
                    "转写清洗输出行数不一致（in=%d out=%d），该批降级用 raw",
                    document_id=document_id,
                    batch=start // batch_size + 1,
                    in_lines=len(batch), out_lines=len(out_lines),
                )
            metrics["clean_batches_failed"] += 1
            metrics["clean_lines_degraded"] += len(batch)
            cleaned.extend(batch)
            continue
        cleaned.extend(ln.strip() for ln in out_lines)
    return cleaned, metrics


async def _transcribe_video_audio(
    *,
    document: Document,
    file_path: str | None,
    file_content: bytes | None,
    model_config_port: ModelConfigService,
    asr_model: str,
    language: str | None,
    engine_audio_config: AudioConfig,
    logger,
    hotwords: list[str] | None = None,
) -> list[dict[str, Any]]:
    """视频音轨转写：ffmpeg 提取 + ASR 路由复用（c3 双轨融合的音侧）。

    音轨提取必须有原始文件（归一化产物带 ``-an`` 已丢音轨）：优先
    ``file_path``（worker 落盘路径），否则 ``file_content`` 写临时文件。
    两者均缺时返回空列表（能力缺失方向安全——告警跳过，文档不失败）。

    失败语义（与音频文档的致命语义不同：视频旁白是增强能力，帧描述
    独立可用，旁白获取失败不应拖死文档）：
    - 本地 ASR 忙碌（LocalASRBusyError）原样上抛：延后重入队不吞；
    - 凭证缺失 / 提取失败 / ASR 失败：告警跳过返回空列表。

    Returns:
        ASR segments（可为空列表 = 无音轨/转写失败/无可用输入）。
    """
    # 音轨源文件就位：file_path 直用；bytes 落临时盘
    audio_source: str | None = file_path
    tmp_audio_src: str | None = None
    if audio_source is None and file_content:
        import tempfile
        from pathlib import Path

        suffix = Path(document.filename or "video.mp4").suffix or ".mp4"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(file_content)
            tmp_audio_src = tmp.name
        audio_source = tmp_audio_src
    try:
        if audio_source is None:
            logger.warning(
                "视频音轨转写跳过：无原始文件可用（file_path/file_content 均缺）",
                document_id=document.id,
            )
            return []

        from novamind.engines.document.media.video import (
            AudioTrackExtractionError,
            extract_audio_track,
        )

        try:
            asr_protocol, asr_model, asr_api_key, asr_base_url = await _resolve_asr_route(
                document, model_config_port, asr_model
            )
        except PermanentProcessingError as exc:
            logger.warning(
                "视频音轨 ASR 凭证缺失，跳过音轨（帧描述继续）",
                document_id=document.id, error=str(exc),
            )
            return []

        # 本地 ASR：锁在音轨提取前获取——忙碌重入队时不白跑 ffmpeg 提取
        local_lock_acquired = False
        if asr_protocol == "local":
            from novamind.engines.document.media.audio import (
                acquire_asr_or_busy,
                release_asr_slot,
            )

            if not await acquire_asr_or_busy():
                logger.info("本地 ASR 忙碌，视频音轨延后重入队", document_id=document.id)
                raise LocalASRBusyError(document_id=document.id)
            local_lock_acquired = True
        try:
            audio_bytes = await asyncio.to_thread(extract_audio_track, audio_source)
            if not audio_bytes:
                return []
            return await _run_asr_transcription(
                file_content=audio_bytes,
                file_type="mp3",
                protocol=asr_protocol,
                model=asr_model,
                api_key=asr_api_key,
                base_url=asr_base_url,
                language=language,
                engine_audio_config=engine_audio_config,
                document=document,
                hotwords=hotwords,
                logger=logger,
            )
        except AudioTrackExtractionError as exc:
            logger.warning(
                "视频音轨提取失败，跳过音轨继续帧描述",
                document_id=document.id, error=str(exc),
            )
            return []
        except Exception as exc:
            logger.warning(
                "视频音轨 ASR 失败，跳过音轨继续帧描述（旁白信息缺失但文档不失败）",
                document_id=document.id, error=str(exc),
            )
            return []
        finally:
            if local_lock_acquired:
                from novamind.engines.document.media.audio import release_asr_slot

                await release_asr_slot()
    finally:
        if tmp_audio_src is not None:
            from pathlib import Path as _P

            _P(tmp_audio_src).unlink(missing_ok=True)


def _parse_steps_json(response: str) -> list[dict[str, Any]]:
    """解析步骤综合 LLM 输出的 JSON（容忍 ```json 围栏与前后噪声）。"""
    import json
    import re as _re

    text = (response or "").strip()
    fence = _re.search(r"```(?:json)?\s*(.+?)\s*```", text, _re.DOTALL)
    if fence:
        text = fence.group(1)
    # 前后噪声兜底：截取首个 { 到末个 } 之间
    lbrace = text.find("{")
    rbrace = text.rfind("}")
    if lbrace >= 0 and rbrace > lbrace:
        text = text[lbrace : rbrace + 1]
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return []
    steps = data.get("steps") if isinstance(data, dict) else None
    if not isinstance(steps, list):
        return []
    parsed: list[dict[str, Any]] = []
    for s in steps:
        if not isinstance(s, dict):
            continue
        title = str(s.get("title") or "").strip()
        body = str(s.get("body") or "").strip()
        if not title and not body:
            continue
        try:
            start_idx = int(s.get("start_frame_idx"))
            end_idx = int(s.get("end_frame_idx"))
        except (TypeError, ValueError):
            continue
        if end_idx < start_idx:
            start_idx, end_idx = end_idx, start_idx
        parsed.append({
            "no": len(parsed) + 1,
            "title": title,
            "body": body,
            "start_frame_idx": start_idx,
            "end_frame_idx": end_idx,
        })
    return parsed


def _steps_coverage_gap(
    steps: list[dict[str, Any]],
    anchor_indices: set[int],
    frame_groups: dict[int, list[int]] | None,
) -> set[int]:
    """计算双层覆盖缺口：帧层（全部帧 idx 被步骤区间覆盖）。

    grouped 策略下步骤区间端点是组首帧 idx，经 frame_groups 展开为组内全部帧。
    返回未被任何步骤区间覆盖的帧 idx 集合（空集 = 帧层全覆盖）。
    """
    def _expand(idx: int) -> list[int]:
        if frame_groups and idx in frame_groups:
            return list(frame_groups[idx])
        return [idx]

    covered: set[int] = set()
    for step in steps:
        for i in range(step["start_frame_idx"], step["end_frame_idx"] + 1):
            covered.update(_expand(i))
    return anchor_indices - covered


async def _synthesize_steps(
    *,
    document: Document,
    full_text: str,
    frame_timeline_map: dict[int, tuple[float | None, float | None]],
    frame_groups: dict[int, list[int]] | None,
    llm_client: Any,
    max_steps: int,
    logger,
    document_id: int | None = None,
) -> list[dict[str, Any]] | None:
    """步骤综合 pass：LLM 汇总双轨描述输出带帧区间的操作步骤（批2 c4）。

    双层覆盖率校验（「不遗漏」的机制保证）：
    - 帧层：全部锚点帧 idx 被 steps 的 [start, end] 区间覆盖（grouped 经
      frame_groups 展开）；
    - 旁白层：调用方在归并后保证每个含旁白的帧仍是一个锚点帧，帧层覆盖
      即蕴含旁白层（旁白不单独出现在无帧区间）。

    缺失 → 带清单重试 1 次 → 仍缺 → 返回 None（告警降级，文档不失败，
    保留帧级 chunks——失败方向安全）。

    Returns:
        步骤条目列表（已按 no 排序、idx 区间合法、条数 ≤ max_steps），
        或 None 表示综合失败/全覆盖不可达，调用方跳过步骤 chunks。
    """
    from novamind.shared.prompts.templates import PromptManager

    anchor_indices = set(frame_timeline_map.keys())
    if not anchor_indices:
        return None

    prompt_tpl = PromptManager.get_template("video_steps_synthesis")
    # 输入即双轨描述行本身（含锚点/画面/旁白），LLM 据此输出步骤 JSON
    synthesis_input = full_text
    if len(synthesis_input) > 60_000:
        logger.warning(
            "步骤综合输入过长，截断到 60000 字符（尾部帧可能不被覆盖）",
            document_id=document.id, input_len=len(synthesis_input),
        )
        synthesis_input = synthesis_input[:60_000]

    last_gap: set[int] = set()
    for attempt in range(2):
        messages = [{"role": "user", "content": f"{prompt_tpl}\n\n--- 双轨描述 ---\n{synthesis_input}"}]
        if attempt == 1 and last_gap:
            gap_list = sorted(last_gap)[:50]
            messages.append({
                "role": "user",
                "content": (
                    f"你上一轮输出的步骤未覆盖以下帧序号：{gap_list}。"
                    f"请重新输出完整 JSON，确保每个帧序号都落在某个步骤的 "
                    f"start_frame_idx..end_frame_idx 区间内。"
                ),
            })
        try:
            response = await llm_client.generate_text(
                prompt=messages,
                max_tokens=4096,
                temperature=0.2,
                response_format={"type": "json_object"},
            )
        except Exception as exc:
            logger.warning(
                "步骤综合 LLM 调用失败，跳过步骤 chunks（帧级 chunks 保留）",
                document_id=document.id, attempt=attempt + 1, error=str(exc),
            )
            return None

        steps = _parse_steps_json(response)
        if not steps:
            logger.warning(
                "步骤综合输出解析为空，重试或降级",
                document_id=document.id, attempt=attempt + 1,
                response_preview=(response or "")[:200],
            )
            last_gap = anchor_indices
            continue
        if len(steps) > max_steps:
            steps = steps[:max_steps]
        gap = _steps_coverage_gap(steps, anchor_indices, frame_groups)
        if not gap:
            logger.info(
                "步骤综合完成（帧层全覆盖）",
                document_id=document.id, step_count=len(steps),
            )
            return steps
        last_gap = gap
        logger.warning(
            "步骤综合帧覆盖缺口，重试",
            document_id=document.id, attempt=attempt + 1,
            gap_count=len(gap), gap_sample=sorted(gap)[:20],
        )

    logger.warning(
        "步骤综合重试后仍有帧覆盖缺口，降级跳过步骤 chunks（帧级 chunks 保留）",
        document_id=document.id, gap_count=len(last_gap),
        gap_sample=sorted(last_gap)[:20],
    )
    return None


async def _audio_resume_tail(
    *,
    document: Document,
    session: AsyncSession,
    task: DocumentTask | None,
    logger,
    model_config_port: ModelConfigService | None,
    ctx,
    splitting_config: dict,
    full_text: str,
    snap: dict,
    parse_fingerprint: str,
    pipeline_config: dict,
) -> None:
    """音频解析快照命中后的续跑尾：persist → 切分/向量化/问题生成/索引 → 完成。"""
    resumed_time_alignment = restore_time_alignment(snap.get("time_alignment"))
    # 批次②④：质量元数据聚合数据源。快照不存 segments 原始列表（体积考虑），
    # resume 时无法重聚合——聚合 meta 已在切分快照（chunks.json）里，这里不重复。
    resumed_time_alignment.pop("audio_segments", None)

    await persist_parsed_text(document, full_text, session, logger)

    # 批次②双产物 resume：快照带 clean_text 时重建 clean MinIO 产物并作为
    # 入库文本；快照无 clean_text = 当时未启用清洗，raw 入库（语义一致）。
    clean_text = str(snap.get("clean_text") or "")
    if clean_text.strip():
        from novamind.shared.storage.client_factory import ClientFactory as _CFR

        try:
            clean_minio = await _CFR.get_minio_client()
            clean_object = (
                f"{(document.storage or {}).get('minio_object_name', '')}"
                f"_parsed/clean_text.md"
            )
            await clean_minio.upload_file(
                clean_object,
                clean_text.encode("utf-8-sig"),
                "text/markdown; charset=utf-8",
            )
            document.storage = {
                **(document.storage or {}),
                "clean_text_object": clean_object,
            }
        except Exception as up_exc:
            logger.warning(
                "resume 重建 clean 产物失败（入库仍用 clean 文本）",
                document_id=document.id, error=str(up_exc),
            )

    tail_result = await run_post_parse_tail(TailInputs(
        document=document,
        session=session,
        task=task,
        model_config_port=model_config_port,
        logger=logger,
        chunk_type=ChunkType.AUDIO,
        embedding_config=ctx.embedding_config,
        pipeline_config=pipeline_config,
        splitting_config=splitting_config,
        full_text=clean_text if clean_text.strip() else full_text,
        time_alignment=resumed_time_alignment,
        parse_fingerprint=parse_fingerprint,
        user_id=document.uploader_id,
    ))
    if task:
        completed_result: dict[str, Any] = {
            "chunk_count": tail_result["chunk_count"],
            "chunk_type": ChunkType.AUDIO,
            "resumed_from_snapshot": True,
            "indexed_at": now_china().isoformat(),
        }
        snap_duration = snap.get("duration_seconds")
        if snap_duration:
            completed_result["duration_seconds"] = float(snap_duration)
        task.mark_completed(result=completed_result)
    await session.commit()
    logger.info(
        "音频文档处理完成（断点续跑）", document_id=document.id,
        chunks=tail_result["chunk_count"],
    )


async def _video_resume_tail(
    *,
    document: Document,
    session: AsyncSession,
    task: DocumentTask | None,
    logger,
    model_config_port: ModelConfigService | None,
    ctx,
    splitting_config: dict,
    full_text: str,
    snap: dict,
    parse_fingerprint: str,
    pipeline_config: dict,
) -> None:
    """视频解析快照命中后的续跑尾：persist → 切分/向量化/问题生成/索引 → 完成。

    时间线/帧路径从快照还原（restore_time_alignment 处理 JSON 序列化把 int 键
    变 str 的问题——此前 resume 分支直接传 raw dict，int 键全 miss，对齐静默失效）。
    """
    resumed_time_alignment = restore_time_alignment(snap.get("time_alignment"))
    resumed_frame_paths = restore_frame_paths(snap.get("frame_paths"))

    await persist_parsed_text(document, full_text, session, logger)
    if task:
        await finish_step_committed(session, task, "descriptions_generated", metrics={"resumed": True})

    tail_result = await run_post_parse_tail(TailInputs(
        document=document,
        session=session,
        task=task,
        model_config_port=model_config_port,
        logger=logger,
        chunk_type=ChunkType.VIDEO,
        embedding_config=ctx.embedding_config,
        pipeline_config=pipeline_config,
        splitting_config=splitting_config,
        full_text=full_text,
        frame_paths=resumed_frame_paths or None,
        time_alignment=resumed_time_alignment,
        parse_fingerprint=parse_fingerprint,
        user_id=document.uploader_id,
    ))
    if task:
        completed_result: dict[str, Any] = {
            "chunk_count": tail_result["chunk_count"],
            "chunk_type": ChunkType.VIDEO,
            "resumed_from_snapshot": True,
            "indexed_at": now_china().isoformat(),
        }
        # 还原后的帧路径即全量帧（写入侧按 frame_idx 全量保存），帧数可精确还原
        resumed_frame_count = len(resumed_frame_paths or {})
        if resumed_frame_count:
            completed_result["frame_count"] = resumed_frame_count
        snap_duration = snap.get("duration_seconds")
        if snap_duration:
            completed_result["duration_seconds"] = float(snap_duration)
        task.mark_completed(result=completed_result)
    await session.commit()
    logger.info(
        "视频文档处理完成（断点续跑）", document_id=document.id,
        chunks=tail_result["chunk_count"],
    )


def _assemble_timeline(
    descs: list[tuple[str, float, float, list[int]]],
    skip_empty_anchor: bool = False,
) -> tuple[str, dict[int, list[int]], dict[int, tuple[float | None, float | None]], int]:
    """四元组 (desc, start, end, anchor_idx) 统一组装为全文/组映射/时间轴。

    段落真实 end 直达时间轴，不再经帧时间轴近似（组首帧到下组首帧会把段
    区间截短，末段更是 None）；skip_empty_anchor 时跳过未覆盖任何场景帧的
    片段（video_native 均分兜底片，无锚点可挂）。
    """
    lines: list[str] = []
    frame_groups: dict[int, list[int]] = {}
    timeline_input: list[tuple[str, float, float | None, int]] = []
    for desc, start_ts, end_ts, idx_list in descs:
        if skip_empty_anchor and not idx_list:
            continue
        anchor_idx = idx_list[0]
        lines.append(f"{format_time_anchor(start_ts, anchor_idx)} {desc}")
        frame_groups[anchor_idx] = idx_list
        timeline_input.append((desc, start_ts, end_ts, anchor_idx))
    full_text = "\n\n".join(lines)
    return full_text, frame_groups, build_frame_timeline_map(timeline_input), len(descs)


@dataclass
class _VideoStageContext:
    """process_video_document 六段拆分的共享上下文（video 子配置解析结果）。

    各阶段函数经 stage 引用读取配置旋钮，避免长参数表；字段语义见
    _resolve_video_stage_context 赋值处注释。
    """

    ctx: PipelineContext
    pipeline_config: dict[str, Any]
    parsing_config: dict[str, Any]
    splitting_config: dict[str, Any]
    video_config: dict[str, Any]
    strategy: str
    frame_interval: Any
    max_frames: Any
    vlm_fallback_model: Any
    vlm_skip_on_quota_error: bool
    vlm_concurrency: int
    scene_threshold: Any
    scene_min_interval: Any
    dedup_similarity_threshold: Any
    group_size: Any
    frame_seq_chunk_frames: Any
    video_native_chunk_sec: Any
    video_native_min_tail_sec: Any
    video_native_concurrency: Any
    video_native_fallback_to_frame_seq: bool


async def _resolve_video_stage_context(
    document: Document,
    session: AsyncSession,
    task: DocumentTask | None,
    model_config_port: ModelConfigService | None,
) -> _VideoStageContext:
    """配置解析段：加载管道上下文并解析 video 子配置的全部旋钮。

    Args:
        document: 视频文档 ORM 实例。
        session: 数据库会话。
        task: 处理任务（可空，步骤推进用）。
        model_config_port: 调用方注入的模型配置服务。

    Returns:
        各阶段共享的 _VideoStageContext。
    """
    ctx = await load_pipeline_context(session, document, task)
    pipeline_config = ctx.pipeline_config
    parsing_config = build_runtime_parsing_config(pipeline_config.get("parsing", {}), document.file_type)
    splitting_config = dict(pipeline_config.get("splitting", {}))
    # 显式 null 视同未配置（同 _parsing_media_section 注释）
    video_config = _parsing_media_section(pipeline_config, "video")
    # strategy：6 预设映射到抽帧/去重/描述三阶段（build_runtime_parsing_config 同时扁平化到 video_strategy）
    strategy = video_config.get("strategy") or parsing_config.get("video_strategy") or "simple"
    frame_interval = video_config.get("frame_interval", 5)
    max_frames = video_config.get("max_frames", 60)
    # VLM 降级开关：主模型配额/鉴权失败时回退的备用模型；以及全帧失败时是否跳过 VLM。
    vlm_fallback_model = video_config.get("vlm_fallback_model")
    vlm_skip_on_quota_error = bool(video_config.get("vlm_skip_on_quota_error", False))
    # VLM 逐帧/逐组描述并发数：系统级性能旋钮，由 YAML 配置
    # knowledge_base.parsing.video_vlm_concurrency 控制（默认 4，范围 1~20），
    # 不放每个知识库的 VideoParsingConfig——并发是宿主调优项，非业务配置。
    from novamind.setting.yaml_config import get_config
    vlm_concurrency = max(1, min(20, int(get_config().knowledge_base.parsing.video_vlm_concurrency)))
    # 高级参数（可选，留空用引擎层默认）
    scene_threshold = video_config.get("scene_threshold")
    scene_min_interval = video_config.get("scene_min_interval")
    dedup_similarity_threshold = video_config.get("dedup_similarity_threshold")
    group_size = video_config.get("group_size") or 3
    # 帧序列伪视频每段帧数上限（strategy=frame_seq），留空用引擎默认 512。
    frame_seq_chunk_frames = video_config.get("frame_seq_chunk_frames")
    # S4 视频直输（strategy=video_native）：聚片/降级链旋钮，留空用引擎默认。
    video_native_chunk_sec = video_config.get("video_native_chunk_sec")
    video_native_min_tail_sec = video_config.get("video_native_min_tail_sec")
    video_native_concurrency = video_config.get("video_native_concurrency")
    video_native_fallback_to_frame_seq = bool(
        video_config.get("video_native_fallback_to_frame_seq", True)
    )
    return _VideoStageContext(
        ctx=ctx,
        pipeline_config=pipeline_config,
        parsing_config=parsing_config,
        splitting_config=splitting_config,
        video_config=video_config,
        strategy=strategy,
        frame_interval=frame_interval,
        max_frames=max_frames,
        vlm_fallback_model=vlm_fallback_model,
        vlm_skip_on_quota_error=vlm_skip_on_quota_error,
        vlm_concurrency=vlm_concurrency,
        scene_threshold=scene_threshold,
        scene_min_interval=scene_min_interval,
        dedup_similarity_threshold=dedup_similarity_threshold,
        group_size=group_size,
        frame_seq_chunk_frames=frame_seq_chunk_frames,
        video_native_chunk_sec=video_native_chunk_sec,
        video_native_min_tail_sec=video_native_min_tail_sec,
        video_native_concurrency=video_native_concurrency,
        video_native_fallback_to_frame_seq=video_native_fallback_to_frame_seq,
    )


async def _try_video_snapshot_resume(
    *,
    document: Document,
    session: AsyncSession,
    task: DocumentTask | None,
    logger,
    model_config_port: ModelConfigService | None,
    stage: _VideoStageContext,
    parse_fingerprint: str,
) -> dict[str, Any] | None:
    """快照 resume 段：解析指纹匹配即复用快照全文走 resume 尾。

    Returns:
        命中并完成 resume 尾时返回其结果；未命中/不可用返回 None
        （调用方继续全量抽帧+VLM）。
    """
    if not (parse_fingerprint and snapshot_fingerprint(document, "parse") == parse_fingerprint):
        return None
    snap = await load_parse_snapshot(document, await _snap_minio(), logger)
    if snap and payload_fingerprint_matches(snap, "parse_fingerprint", parse_fingerprint):
        snap_text = str(snap.get("full_text") or "")
        if snap_text.strip():
            logger.info(
                "视频解析快照命中，复用帧描述（跳过抽帧+VLM）",
                document_id=document.id, char_count=len(snap_text),
            )
            if task:
                await finish_step_committed(session, task, "frames_extracted", metrics={"resumed": True, "frame_count": None})
                await begin_step(session, task, "descriptions_generated")
            return await _video_resume_tail(
                document=document, session=session, task=task, logger=logger,
                model_config_port=model_config_port, ctx=stage.ctx,
                splitting_config=stage.splitting_config,
                full_text=snap_text,
                snap=snap, parse_fingerprint=parse_fingerprint,
                pipeline_config=stage.pipeline_config,
            )
    logger.info("视频解析快照未命中/不可用，走全量抽帧+VLM", document_id=document.id)
    return None


async def _transcribe_video_audio_segments(
    *,
    document: Document,
    file_path: str | None,
    file_content: bytes | None,
    model_config_port: ModelConfigService | None,
    stage: _VideoStageContext,
    logger,
) -> list[dict[str, Any]]:
    """ASR 音轨段：ffmpeg 提取原始视频音轨 → ASR 转写旁白 segments。

    在 VLM 描述前执行——本地 ASR 忙碌上抛重入队时不白烧 VLM 配额；
    凭证缺失/提取失败/转写失败告警跳过（能力缺失方向安全，帧描述独立
    可用）。transcribe_audio 未开启时返回空列表（配置未显式开启时零行为
    变化，直接读 video_config dict）。
    """
    video_config = stage.video_config
    if not bool(video_config.get("transcribe_audio", False)):
        return []
    # 视频 audio 子配置结构独立（video.transcribe_audio 开关 + video.asr_model/
    # video.language），热词沿用同一视频子配置，留空 = 不注入；引擎参数
    # （档位/设备/束宽/VAD）与音频文档共用 YAML 全局配置（_build_engine_audio_config）。
    engine_audio_config = _build_engine_audio_config()
    audio_asr_model = (
        video_config.get("asr_model") or _resolve_default_local_asr_model()
    )
    return await _transcribe_video_audio(
        document=document,
        file_path=file_path,
        file_content=file_content,
        model_config_port=model_config_port,
        asr_model=audio_asr_model,
        language=video_config.get("language"),
        engine_audio_config=engine_audio_config,
        logger=logger,
        hotwords=video_config.get("hotwords") or None,
    )


async def _extract_and_persist_video_frames(
    *,
    document: Document,
    session: AsyncSession,
    task: DocumentTask | None,
    logger,
    stage: _VideoStageContext,
    file_path: str | None,
    file_content: bytes | None,
) -> tuple[list[tuple[bytes, float, int]], dict[int, str], Any, str, float | None]:
    """抽帧+MinIO 持久化段：按 strategy 抽帧、去重并上传帧图到对象存储。

    Args:
        document: 视频文档 ORM 实例。
        session: 数据库会话（帧路径持久化到 storage 后提交）。
        task: 处理任务（可空，frames_extracted 步骤收口用）。
        logger: 结构化日志器。
        stage: 配置解析段产物。
        file_path: 本地文件路径（给出时抽帧吃路径变体）。
        file_content: 文件字节（file_path 缺席时使用）。

    Returns:
        (frames, frame_paths, minio_client, base_object, duration_probed)
        五元组——minio_client/base_object 供 video_native 切片直输复用同一
        客户端与对象命名空间；duration_probed 为真实时长软探测结果
        （file_path 缺席或探测失败为 None，各消费点自行决策）。

    Raises:
        DocumentProcessingError: 抽帧为空或去重后无剩余帧。
    """
    strategy = stage.strategy
    max_frames = stage.max_frames
    frame_interval = stage.frame_interval

    # ===== 抽帧（按 strategy 路由：scene 场景抽帧，其余固定间隔）
    if strategy in ("scene", "video_native"):
        scene_kwargs: dict[str, Any] = {}
        if stage.scene_threshold is not None:
            scene_kwargs["scene_threshold"] = stage.scene_threshold
        if stage.scene_min_interval is not None:
            scene_kwargs["min_interval"] = stage.scene_min_interval
        if file_path is not None:
            frames = await extract_frames_scene_from_path(file_path, max_frames, **scene_kwargs)
        else:
            frames = await extract_frames_scene(file_content, max_frames, **scene_kwargs)
    elif strategy == "adaptive":
        # adaptive（S5 自适应代表帧）：粗采 pHash → FPS 全局选代表 → 按时间戳
        # 精抽。预算即 max_frames，min_interval 用引擎默认（零调参卖点，不透传
        # 用户配置），下游描述策略与时间锚链路零改动。
        if file_path is not None:
            frames = await extract_frames_adaptive_from_path(file_path, max_frames)
        else:
            frames = await extract_frames_adaptive(file_content, max_frames)
    else:
        if file_path is not None:
            frames = await extract_frames_fixed_from_path(file_path, frame_interval, max_frames)
        else:
            frames = await extract_frames_fixed(file_content, frame_interval, max_frames)
    logger.info(
        "视频帧提取完成", document_id=document.id, frame_count=len(frames),
    )

    # 检查点1：帧提取完成
    await check_document_cancelled(document.id)

    if not frames:
        raise DocumentProcessingError(
            document_id=document.id,
            error_message=f"视频 {document.filename} 未能提取到任何帧",
        )

    # 真实时长软探测（展示透出 + video_native 聚片复用一次探测结果）；
    # file_path 缺席或探测失败为 None，后续各消费点自行决策
    video_duration_probed = _probe_video_duration(file_path)

    # 1.5 去重（dedup 策略：相邻帧直方图相似度去重，frame_idx 重映射为连续序号）
    if strategy == "dedup":
        dedup_kwargs: dict[str, Any] = {}
        if stage.dedup_similarity_threshold is not None:
            dedup_kwargs["similarity_threshold"] = stage.dedup_similarity_threshold
        frames = dedup_frame_diff(frames, **dedup_kwargs)
        logger.info(
            "视频帧去重完成", document_id=document.id, kept_frame_count=len(frames),
        )
        if not frames:
            raise DocumentProcessingError(
                document_id=document.id,
                error_message=f"视频 {document.filename} 去重后无剩余帧",
            )

    # 1.5. 帧持久化到 MinIO（在 VLM 调用前上传，避免 VLM 失败后帧丢失）
    from novamind.shared.storage.client_factory import ClientFactory
    minio_client = await ClientFactory.get_minio_client()
    storage_info = document.storage or {}
    base_object = storage_info.get("minio_object_name", "")

    # frame_paths 用 Dict[int, str]（frame_idx → MinIO path），根治抽帧解码失败导致的
    # frame_idx 空洞：engines 抽帧在 read_frame_at 返回 None 或抛错时跳过该帧但 frame_idx
    # 仍递增（video_utils.py / frame_extraction.py 的 enumerate+continue 模式），若 frame_paths
    # 按位置 append 会与 frame_idx 错位 → ES chunk 帧图指向错误帧或丢失。dict 映射让
    # build_es_chunks 按 frame_idx 精确取帧，空洞 idx 自动跳过。dedup 策略因 dedup_frame_diff
    # 已用 len(kept) 重映射连续 idx 而天然免疫，此处 dict 同样兼容。
    frame_paths: dict[int, str] = {}
    for frame_bytes, ts, frame_idx in frames:
        object_name = f"{base_object}_frames/frame_{frame_idx:04d}.jpg"
        try:
            await minio_client.upload_file(object_name, frame_bytes, "image/jpeg")
            frame_paths[frame_idx] = object_name
            logger.debug("帧已上传 MinIO", object_name=object_name, timestamp=ts)
        except Exception as e:
            logger.error("帧上传 MinIO 失败", document_id=document.id,
                         frame_idx=frame_idx, timestamp=ts, error=str(e))
            # 上传失败占位保留 frame_idx→空映射，不丢 idx 对应关系，不阻塞整体
            frame_paths[frame_idx] = ""

    # 帧上传后立即持久化 storage["frames"]，确保后续切分/嵌入/索引（run_post_parse_tail）
    # 失败时帧仍可追踪，配合重处理/删除的 MinIO 前缀清理避免孤儿。storage["frames"] 保持
    # "按 frame_idx 升序的非空 path 列表"格式（get_document_frames 按列表 enumerate 消费）。
    document.storage = {
        **(document.storage or {}),
        "frames": [frame_paths[k] for k in sorted(frame_paths) if frame_paths[k]],
    }
    await session.commit()

    if task:
        await finish_step_committed(session, task, "frames_extracted", metrics={"frame_count": len(frames)})

    return frames, frame_paths, minio_client, base_object, video_duration_probed


async def _dispatch_video_vlm_descriptions(
    *,
    document: Document,
    logger,
    stage: _VideoStageContext,
    model_config_port: ModelConfigService | None,
    frames: list[tuple[bytes, float, int]],
    file_path: str | None,
    file_content: bytes | None,
    minio_client: Any,
    base_object: str,
    duration_probed: float | None,
    vlm_stats: dict[str, int],
) -> tuple[str, dict[int, tuple[float | None, float | None]], dict[int, list[int]] | None, int]:
    """VLM 策略分派段：装配 VLM client 并按 strategy 五分描述。

    Args:
        document: 视频文档 ORM 实例。
        logger: 结构化日志器。
        stage: 配置解析段产物。
        model_config_port: 调用方注入的模型配置服务。
        frames: 抽帧+去重后的帧列表。
        file_path: 本地文件路径（video_native 切片源，缺席时落临时文件）。
        file_content: 文件字节（file_path 缺席时切片源兜底）。
        minio_client: 抽帧段产出的 MinIO 客户端（切片上传/清理复用）。
        base_object: 文档主对象键（切片 vtmp 命名空间前缀）。
        duration_probed: 真实时长软探测结果（video_native 聚片边界用）。
        vlm_stats: VLM 失败帧计数出参（引擎写入 failed 计数，调用方读取透出）。

    Returns:
        (full_text, frame_timeline_map, frame_groups, descriptions_count)。

    Raises:
        PermanentProcessingError: VLM 模型未配置/协议不满足/全帧配额类失败。
        DocumentProcessingError: 全帧描述失败（非配额类）。
    """
    mcs = model_config_port
    strategy = stage.strategy
    frame_interval = stage.frame_interval

    # 2. 装配 VLM client + prompt（features 装配点注入引擎 describe_* 函数）
    # 从视频自身嵌套配置读 vlm_model（video_config = pipeline_config["parsing"]["video"]），
    # 不读扁平 parsing_config["vlm_model"]：build_runtime_parsing_config 把 image.vlm_model
    # 与 video.vlm_model 共写同一扁平 result["vlm_model"]，video 留空时残留 image 的模型，
    # 视频会静默串用图片的 VLM（跨模态污染，且是不可追踪的兜底）。留空即抛错，不回退用户
    # 默认（守"没选不兜底"原则，与图片路径一致）。vlm_fallback_model 是用户显式配置的备用，保留。
    vlm_model_name = stage.video_config.get("vlm_model")
    if not vlm_model_name:
        raise PermanentProcessingError(
            document_id=document.id,
            error_message=(
                f"视频 {document.filename} 解析需配置 VLM 模型，请在知识库视频解析配置中选择 VLM 模型"
            ),
        )
    vlm_client = await mcs.get_vlm_client_by_model(document.uploader_id, vlm_model_name, model_type="vlm_video")
    vlm_fallback_client = None
    if stage.vlm_fallback_model:
        vlm_fallback_client = await mcs.get_vlm_client_by_model(
            document.uploader_id, stage.vlm_fallback_model, model_type="vlm_video"
        )

    from novamind.shared.prompts.templates import PromptManager

    def cancelled_check() -> bool:
        return check_document_cancelled(document.id)
    base_log_ctx: dict[str, Any] = {"document_id": document.id}

    # 双锚点 [HH:MM:SS#frame_idx]：时间戳给人看，#frame_idx 给切分后反查唯一映射回帧时间区间。
    # 帧时间线 {frame_idx: (start_sec, end_sec)}，end = 下一帧 ts（末帧 end=None，末尾开放区间）。
    # 切分后 align_chunk_times 据此把 chunk 反查到的 #idx 映射成 start_time/end_time。
    full_text = ""
    frame_timeline_map: dict[int, tuple[float | None, float | None]] = {}
    frame_groups: dict[int, list[int]] | None = None
    descriptions_count = 0

    async def _describe_frame_sequence() -> list[tuple[str, float, float, list[int]]]:
        """frame_seq 描述全套（prompt/kwargs/fps 构造收敛一处）。

        frame_seq 主策略与 video_native 降级共用；两处各自的协议前置校验
        （generate_text_from_frames）错误文案不同，留在调用点。
        """
        seq_prompt = PromptManager.get_template("video_frame_sequence_description")
        seq_kwargs: dict[str, Any] = {}
        if stage.frame_seq_chunk_frames:
            seq_kwargs["chunk_frames"] = int(stage.frame_seq_chunk_frames)
        return await describe_frame_sequence(
            frames, vlm_client, seq_prompt,
            fps=round(1.0 / max(frame_interval, 1e-6), 4),
            logger=logger, vlm_model=vlm_model_name,
            log_context=base_log_ctx, cancelled_check=cancelled_check,
            stats=vlm_stats, **seq_kwargs,
        )

    try:
        if strategy == "grouped":
            # grouped：每 group_size 帧一组喂 VLM 多图；锚点用组首帧 idx，frame_groups 展开组内所有帧
            grouped_prompt = PromptManager.get_template("video_frame_grouped_description")
            grouped_descs = await describe_grouped(
                frames, stage.group_size, vlm_client, grouped_prompt,
                logger=logger, vlm_model=vlm_model_name,
                vlm_fallback_client=vlm_fallback_client, vlm_fallback_model=stage.vlm_fallback_model,
                is_quota_error=_is_vlm_quota_or_auth_error,
                log_context=base_log_ctx, cancelled_check=cancelled_check,
                concurrency=stage.vlm_concurrency, stats=vlm_stats,
            )
            # 四元组 (desc, start, end, anchor_idx)：段落真实 end 直达时间轴，
            # 不再经帧时间轴近似（组首帧到下组首帧会把段区间截短，末段更是 None）
            full_text, frame_groups, frame_timeline_map, descriptions_count = _assemble_timeline(
                grouped_descs
            )
        elif strategy == "frame_seq":
            # frame_seq（S3 帧序列伪视频）：整段帧以 {"type":"video","video":[...],"fps":N}
            # 喂 VLM，模型感知时序；每段 prompt 注入帧时刻表校准时间定位。
            # 需 VLM 协议配 qwen_video（专用视频客户端），缺失即 fail fast 不兜底。
            if not hasattr(vlm_client, "generate_text_from_frames"):
                raise PermanentProcessingError(
                    document_id=document.id,
                    error_message=(
                        f"视频 {document.filename} frame_seq 策略需 VLM 协议为 qwen_video，"
                        "请在模型管理中把所选 VLM 模型的协议改为 qwen_video"
                    ),
                )
            seq_descs = await _describe_frame_sequence()
            # 四元组同 grouped：段描述产物自带 (start, end)，直送时间轴
            full_text, frame_groups, frame_timeline_map, descriptions_count = _assemble_timeline(
                seq_descs
            )
        elif strategy == "video_native":
            # video_native（S4 视频直输）：切片直输 VLM，慢切换场景最优。
            # 需 VLM 协议配 qwen_video；切片吃本地路径（file_path 缺席时落临时文件）。
            if not hasattr(vlm_client, "generate_text_from_video_url"):
                raise PermanentProcessingError(
                    document_id=document.id,
                    error_message=(
                        f"视频 {document.filename} video_native 策略需 VLM 协议为 qwen_video，"
                        "请在模型管理中把所选 VLM 模型的协议改为 qwen_video"
                    ),
                )

            async def _native_fallback_to_frame_seq() -> list[tuple[str, float, float, list[int]]]:
                """video_native 降级 frame_seq 全套——前置判定与服务商拒绝两条路共用。"""
                if not hasattr(vlm_client, "generate_text_from_frames"):
                    raise PermanentProcessingError(
                        document_id=document.id,
                        error_message=(
                            f"视频 {document.filename} video_native 降级 frame_seq 也需 "
                            "VLM 协议 qwen_video（缺 generate_text_from_frames）"
                        ),
                    )
                return await _describe_frame_sequence()

            if not getattr(minio_client, "public_endpoint", None):
                # 能力前提前置判定：外部 VLM 要能下载切片 URL，依赖 minio.public_endpoint；
                # 没配生成的就是内网地址（127.0.0.1/容器名），服务商必拒——实测返回
                # 400 "URL does not appear to be valid"，不命中 VideoInputNotSupportedError
                # 判据、走不到异常降级，只会白耗重试与配额后 FAILED。前提不满足就一次
                # 外部请求都不发：有降级开关直接降，没有直接终判并给直达文案。
                if not stage.video_native_fallback_to_frame_seq:
                    raise PermanentProcessingError(
                        document_id=document.id,
                        error_message=(
                            f"视频 {document.filename} video_native 策略需配置 minio.public_endpoint"
                            "（外部 VLM 服务可达的对象存储地址），或开启 "
                            "video_native_fallback_to_frame_seq 让其自动降级为帧序列策略"
                        ),
                    )
                logger.warning(
                    "video_native 未配置 minio.public_endpoint，按配置直接降级 frame_seq"
                    "（不发 video_native 请求）",
                    document_id=document.id,
                )
                native_descs = await _native_fallback_to_frame_seq()
            else:
                native_prompt = PromptManager.get_template("video_native_description")
                native_kwargs: dict[str, Any] = {}
                if stage.video_native_chunk_sec:
                    native_kwargs["max_segment_sec"] = float(stage.video_native_chunk_sec)
                if stage.video_native_min_tail_sec is not None:
                    native_kwargs["min_tail_sec"] = float(stage.video_native_min_tail_sec)
                if stage.video_native_concurrency:
                    native_kwargs["concurrency"] = int(stage.video_native_concurrency)

                # 切片源路径：优先 worker 落盘的 file_path；缺席（旧 bytes 路径/测试）落临时文件
                native_video_path = file_path
                tmp_source: Any = None
                if native_video_path is None:
                    import tempfile as _tempfile
                    tmp_source = _tempfile.NamedTemporaryFile(
                        suffix=f"_{document.id}_native_src", delete=False,
                    )
                    tmp_source.write(file_content or b"")
                    tmp_source.close()
                    native_video_path = tmp_source.name

                # 聚片边界的依据：场景帧 ts（extract_frames_scene 产物，含首帧 0）；
                # duration 用真实元数据（末帧 ts + 间隔只是近似，会让末片边界错）。
                # 复用帧提取后的软探测结果；探测不可用（None）时补一次硬探测，
                # 仍失败才报错——聚片边界质量决定描述质量，此处不可静默近似。
                if duration_probed is not None:
                    video_duration = duration_probed
                else:
                    from novamind.engines.document.media.video.video_utils import (
                        read_video_metadata,
                    )
                    try:
                        video_duration = float(read_video_metadata(native_video_path).get("duration") or 0)
                    except Exception as meta_exc:
                        raise DocumentProcessingError(
                            document_id=document.id,
                            error_message=f"视频 {document.filename} 元数据探测失败，无法聚片: {meta_exc}",
                        ) from meta_exc
                if video_duration <= 0:
                    # 元数据缺失时长时退化用末帧近似（能力缺失方向安全，末片边界略保守）
                    video_duration = max(ts for _, ts, _ in frames) + frame_interval
                scene_keyframe_ts = [ts for _, ts, _ in frames]

                # 临时对象命名空间：{base}_vtmp/ 前缀，cleanup 走前缀删除（即用即删）
                vtmp_prefix = f"{base_object}_vtmp/"
                # 桶名取 default_bucket（MinioClient 实际属性；upload_file/get_public_file_url
                # 均按此桶工作，勿用不存在的 bucket_name 属性兜底出错误桶名）
                native_bucket = getattr(minio_client, "default_bucket", None) or "novamind"

                async def _upload_segment(seg_bytes: bytes, seg_idx: int) -> str:
                    seg_object = f"{vtmp_prefix}seg_{seg_idx:03d}.mp4"
                    await minio_client.upload_file(seg_object, seg_bytes, "video/mp4")
                    return await minio_client.get_public_file_url(native_bucket, seg_object)

                async def _cleanup_segments() -> None:
                    await minio_client.delete_objects_by_prefix(native_bucket, vtmp_prefix)

                try:
                    native_descs = await describe_video_native(
                        native_video_path, video_duration, scene_keyframe_ts,
                        vlm_client, native_prompt,
                        upload_segment=_upload_segment,
                        cleanup_segments=_cleanup_segments,
                        logger=logger, vlm_model=vlm_model_name,
                        log_context=base_log_ctx, cancelled_check=cancelled_check,
                        stats=vlm_stats, **native_kwargs,
                    )
                except AllFrameDescriptionsFailedError as native_exc:
                    if not stage.video_native_fallback_to_frame_seq:
                        raise
                    first = native_exc.first_error
                    from novamind.shared.ai_models.llm.openai_compatible_video import (
                        VideoInputNotSupportedError,
                    )
                    if not isinstance(first, VideoInputNotSupportedError):
                        raise
                    # 服务商明确拒绝视频输入 → 降级 frame_seq 全套（告警可观测）
                    logger.warning(
                        "video_native 被服务商拒绝（VideoInputNotSupportedError），"
                        "按配置降级 frame_seq 帧序列策略",
                        document_id=document.id, first_error=str(first),
                    )
                    native_descs = await _native_fallback_to_frame_seq()
                finally:
                    if tmp_source is not None:
                        from pathlib import Path as _P
                        _P(tmp_source.name).unlink(missing_ok=True)

            # 四元组同 grouped：片描述产物自带 (start, end)，直送时间轴
            full_text, frame_groups, frame_timeline_map, descriptions_count = _assemble_timeline(
                native_descs, skip_empty_anchor=True,
            )
        elif strategy == "rewrite":
            # rewrite：逐帧 single 描述 + LLM 重写连贯（保留锚点）；返回 (full_text, descriptions)
            single_prompt = PromptManager.get_template("video_frame_description")
            rewrite_prompt = PromptManager.get_template("video_frame_rewrite_prompt")
            llm_model_name = await mcs.get_user_default_model_name(document.uploader_id, "llm")
            if not llm_model_name:
                raise PermanentProcessingError(
                    document_id=document.id,
                    error_message=f"视频 {document.filename} rewrite 策略需配置 LLM 模型",
                )
            llm_client = await mcs.get_llm_client_by_model(document.uploader_id, llm_model_name)
            full_text, descriptions = await describe_rewrite(
                frames, vlm_client, llm_client, single_prompt, rewrite_prompt,
                logger=logger, vlm_model=vlm_model_name, llm_model=llm_model_name,
                vlm_fallback_client=vlm_fallback_client, vlm_fallback_model=stage.vlm_fallback_model,
                is_quota_error=_is_vlm_quota_or_auth_error,
                log_context=base_log_ctx, cancelled_check=cancelled_check,
                concurrency=stage.vlm_concurrency, stats=vlm_stats,
            )
            frame_timeline_map = build_frame_timeline_map(descriptions)
            descriptions_count = len(descriptions)
        else:  # simple / scene / dedup：逐帧单图描述
            single_prompt = PromptManager.get_template("video_frame_description")
            descriptions = await describe_single(
                frames, vlm_client, single_prompt,
                logger=logger, vlm_model=vlm_model_name,
                vlm_fallback_client=vlm_fallback_client, vlm_fallback_model=stage.vlm_fallback_model,
                is_quota_error=_is_vlm_quota_or_auth_error,
                log_context=base_log_ctx, cancelled_check=cancelled_check,
                concurrency=stage.vlm_concurrency, stats=vlm_stats,
            )
            full_text_lines = [f"{format_time_anchor(ts, idx)} {desc}" for desc, ts, idx in descriptions]
            full_text = "\n\n".join(full_text_lines)
            frame_timeline_map = build_frame_timeline_map(descriptions)
            descriptions_count = len(descriptions)
    except AllFrameDescriptionsFailedError as e:
        # 全帧/全组描述均失败：按 vlm_skip_on_quota_error 决策写占位描述或抛业务异常
        all_quota = e.total_frames > 0 and e.quota_failures == e.total_frames
        if all_quota and not stage.vlm_skip_on_quota_error:
            # 全部帧均为配额/鉴权类失败且未配置跳过：永久错误直接终判——
            # 额度耗尽不会自愈，按可重试白烧 max_tries-1 次 VLM 调用（红队
            # 多模态审查实测：403 额度错误重试 2 次每次同败）
            raise PermanentProcessingError(
                document_id=document.id,
                error_message=f"视频 VLM 描述失败（全部帧为配额/鉴权类错误）: {e.first_error}",
            ) from e
        if stage.vlm_skip_on_quota_error and all_quota:
            logger.warning(
                "视频所有帧VLM描述均失败（配额/鉴权），已按配置跳过并写占位描述",
                document_id=document.id, frame_count=e.total_frames,
                first_error=str(e.first_error) if e.first_error else None,
            )
            first_ts = frames[0][1] if frames else 0.0
            first_idx = frames[0][2] if frames else 0
            full_text = f"{format_time_anchor(first_ts, first_idx)} （视频画面描述因 VLM 配额/鉴权不可用已跳过）"
            frame_timeline_map = {first_idx: (first_ts, None)}
            descriptions_count = 1
        else:
            detail = f"，首个错误: {e.first_error}" if e.first_error else ""
            hint = ""
            if all_quota:
                hint = (
                    "（VLM 配额/鉴权不可用。可在知识库视频解析配置中设置 vlm_fallback_model "
                    "回退备用模型，或开启 vlm_skip_on_quota_error 跳过 VLM。）"
                )
            raise DocumentProcessingError(
                document_id=document.id,
                error_message=f"视频 {document.filename} 所有帧的VLM描述均失败{detail}{hint}",
            )

    return full_text, frame_timeline_map, frame_groups, descriptions_count


async def _merge_and_finalize_video(
    *,
    document: Document,
    session: AsyncSession,
    task: DocumentTask | None,
    logger,
    model_config_port: ModelConfigService | None,
    stage: _VideoStageContext,
    audio_segments: list[dict[str, Any]],
    full_text: str,
    frame_timeline_map: dict[int, tuple[float | None, float | None]],
    frame_groups: dict[int, list[int]] | None,
    vlm_stats: dict[str, int],
    descriptions_count: int,
    frames: list[tuple[bytes, float, int]],
    frame_paths: dict[int, str],
    video_parse_fp: str,
    duration_probed: float | None,
) -> None:
    """归并收尾段：双轨归并 → 步骤综合 → 持久化/快照 → 尾段切分索引 → 终态。

    Args:
        document: 视频文档 ORM 实例。
        session: 数据库会话。
        task: 处理任务（可空，步骤推进与终态结果用）。
        logger: 结构化日志器。
        model_config_port: 调用方注入的模型配置服务（尾段注入用）。
        stage: 配置解析段产物。
        audio_segments: ASR 音轨段产出的旁白 segments。
        full_text: VLM 分派段产出的帧描述全文。
        frame_timeline_map: 帧时间线（frame_idx → (start, end)）。
        frame_groups: 分组策略的锚点展开（grouped/frame_seq/native 有值）。
        vlm_stats: VLM 失败帧计数（分派段出参，metrics 透出用）。
        descriptions_count: 描述条目数。
        frames: 抽帧+去重后的帧列表。
        frame_paths: frame_idx → MinIO 帧图路径。
        video_parse_fp: 解析指纹（快照保存与尾段续跑指针用）。
        duration_probed: 真实时长软探测结果（快照与终态透出用）。
    """
    mcs = model_config_port
    frame_interval = stage.frame_interval

    # ===== c3 双轨归并：ASR 旁白 segments 注入帧描述行（画面+旁白同锚点）。
    # 归并计数进 task metrics（audio_segments_total/merged/dropped），旁白
    # 有无丢失可观测；dropped>0 时告警日志（帧区间空洞外的 segment 被丢弃）。
    audio_merge_metrics: dict[str, int] = {}
    if audio_segments:
        desc_lines = full_text.split("\n\n")
        merged_lines, audio_merge_metrics = merge_audio_into_frame_lines(
            desc_lines, audio_segments, frame_timeline_map
        )
        full_text = "\n\n".join(merged_lines)
        if audio_merge_metrics.get("dropped"):
            logger.warning(
                "视频旁白 segments 未全部归入帧区间（帧区间空洞外被丢弃）",
                document_id=document.id, **audio_merge_metrics,
            )
        logger.info(
            "视频双轨归并完成", document_id=document.id, **audio_merge_metrics,
        )

    # ===== c4 步骤综合：LLM 汇总双轨描述 → 带帧区间的操作步骤条目。
    # 双层覆盖率校验（帧层全覆盖；旁白已归并进锚点行，帧覆盖即旁白覆盖）；
    # 失败/缺口重试 1 次后降级 None（帧级 chunks 保留，文档不失败）。
    steps_items: list[tuple[str, dict[str, Any]]] | None = None
    if bool(stage.video_config.get("steps_enabled", False)):
        steps_llm_name = stage.video_config.get("steps_llm_model")
        if not steps_llm_name:
            steps_llm_name = await mcs.get_user_default_model_name(document.uploader_id, "llm")
        if steps_llm_name:
            try:
                steps_llm_client = await mcs.get_llm_client_by_model(document.uploader_id, steps_llm_name)
            except Exception as exc:
                logger.warning(
                    "步骤综合 LLM 客户端装配失败，跳过步骤 chunks（帧级 chunks 保留）",
                    document_id=document.id, model=steps_llm_name, error=str(exc),
                )
            else:
                max_steps = int(stage.video_config.get("steps_max_steps") or 30)
                steps = await _synthesize_steps(
                    document=document,
                    full_text=full_text,
                    frame_timeline_map=frame_timeline_map,
                    frame_groups=frame_groups,
                    llm_client=steps_llm_client,
                    max_steps=max_steps,
                    logger=logger,
                )
                if steps:
                    # 步骤条目带首帧锚点进 chunk：对齐后获得 start/end/frame_indices，
                    # 锚点被剥离，section 标记步骤类型供前端区分展示
                    steps_items = []
                    for step in steps:
                        anchor = format_time_anchor(
                            frame_timeline_map[step["start_frame_idx"]][0] or 0.0,
                            step["start_frame_idx"],
                        )
                        title = step["title"] or f"步骤 {step['no']}"
                        body = f"{title}\n{step['body']}"[:2000]
                        steps_items.append((f"{anchor} {body}", {"section": "steps"}))
                    logger.info(
                        "步骤 chunks 构造完成", document_id=document.id, step_count=len(steps_items),
                    )

    # 帧描述全文 MD 持久化到 MinIO（立刻 commit 落库）
    await persist_parsed_text(document, full_text, session, logger)

    # 断点续跑：复用开头已计算的解析指纹（实参相同，重复计算是纯冗余），
    # 保存带 time_alignment/frame_paths 的解析快照（resume 时据此免重跑 VLM 描述）。
    # video_parse_fp 为空 = 快照未启用或指纹计算失败（开头已告警），不保存。
    if video_parse_fp:
        from novamind.shared.storage.client_factory import ClientFactory as _CF

        try:
            snap_minio = await _CF.get_minio_client()
            await save_parse_snapshot(
                document, session, logger,
                minio_client=snap_minio,
                parse_fingerprint=video_parse_fp,
                payload=build_parse_snapshot_payload(
                    parse_fingerprint=video_parse_fp,
                    full_text=full_text,
                    parse_metadata=None,
                    time_alignment={
                        "timeline_map": frame_timeline_map,
                        "is_video": True,
                        **({"frame_groups": frame_groups} if frame_groups is not None else {}),
                    },
                    frame_paths=frame_paths,
                    duration_seconds=duration_probed,
                ),
            )
        except Exception as snap_exc:
            logger.warning("视频解析快照保存失败（不影响主流程）", document_id=document.id, error=str(snap_exc))

    if task:
        desc_metrics: dict[str, Any] = {"description_count": descriptions_count}
        if vlm_stats.get("failed"):
            # 单帧 VLM 失败从静默留洞变可观测（与音轨归并 metrics 同面板）
            desc_metrics["vlm_failed_frames"] = vlm_stats["failed"]
            logger.warning(
                "部分帧 VLM 描述失败（已跳过留洞）",
                document_id=document.id, failed_frames=vlm_stats["failed"],
            )
        if audio_merge_metrics:
            desc_metrics.update(audio_merge_metrics)
        await finish_step_committed(session, task, "descriptions_generated", metrics=desc_metrics)

    # 3-5. 切分/向量化/问题生成/索引：交由共享后置尾
    tail_result = await run_post_parse_tail(TailInputs(
        document=document,
        session=session,
        task=task,
        model_config_port=model_config_port,
        logger=logger,
        chunk_type=ChunkType.VIDEO,
        embedding_config=stage.ctx.embedding_config,
        pipeline_config=stage.pipeline_config,
        splitting_config=stage.splitting_config,
        full_text=full_text,
        steps_items=steps_items,
        frame_paths=frame_paths,
        time_alignment={
            "timeline_map": frame_timeline_map,
            "is_video": True,
            **({"frame_groups": frame_groups} if frame_groups is not None else {}),
        },
        parse_fingerprint=video_parse_fp or None,
        user_id=document.uploader_id,
    ))

    # 5. 写入处理结果到 Task（storage["frames"] 已在帧上传后立即持久化，此处不再重写）
    if task:
        # 展示透出：优先真实探测时长；探测不可用时退末帧 ts + 间隔近似（与
        # video_native 聚片兜底同方向，展示用途可接受）
        if duration_probed and duration_probed > 0:
            video_duration_out = round(duration_probed, 2)
        else:
            video_duration_out = round(max(ts for _, ts, _ in frames) + frame_interval, 2)
        task.mark_completed(result={
            "chunk_count": tail_result["chunk_count"],
            "chunk_type": ChunkType.VIDEO,
            "frame_count": len(frames),
            "duration_seconds": video_duration_out,
            "indexed_at": now_china().isoformat(),
        })
    await session.commit()

    logger.info(
        "视频文档处理完成", document_id=document.id,
        chunks=tail_result["chunk_count"], frames=len(frames), frame_paths=len(frame_paths),
    )


async def process_video_document(
    document: Document,
    file_content: bytes | None,
    session: AsyncSession,
    logger,
    task: DocumentTask | None = None,
    model_config_port: ModelConfigService | None = None,
    file_path: str | None = None,
) -> None:
    """
    视频文档处理管道

    1. 提取关键帧（按 pipeline 配置的间隔和最大帧数）
    2. 逐帧调 VLM 生成描述
    3. MD 拼接全文 → 上传 MinIO
    4. 统一文本切分
    5. Embedding → ES 索引

    批次 5b：model_config_port 由调用方（execute_document_pipeline）注入，
    不再内部自建 ModelConfigService。

    大文件路径：file_path 给出时抽帧直接吃文件路径（引擎 *_from_path 变体），
    file_content 仅在 file_path 缺席时使用（二者由 execute_document_pipeline
    互斥保证至少一个在场）。
    """
    # ===== 六段拆分编排：配置解析 → 快照 resume → ASR 音轨 → 抽帧持久化
    # → VLM 策略分派 → 归并收尾。各段为模块级私有函数，共享配置经
    # _VideoStageContext 传递；对外行为/日志/异常与本函数拆分前逐行等价。
    stage = await _resolve_video_stage_context(document, session, task, model_config_port)
    mcs = model_config_port

    # 1. 提取帧（按 strategy 路由：scene 场景抽帧，其余固定间隔）。
    # 步骤标记与开始日志先于快照检查（resume 命中也会收口 frames_extracted 步骤）。
    logger.info(
        "视频帧提取开始", document_id=document.id,
        strategy=stage.strategy, interval=stage.frame_interval, max_frames=stage.max_frames,
    )
    if task:
        await begin_step(session, task, "frames_extracted")

    # ===== 解析快照命中检查（审计 P1#2：此前音视频快照只写不读，RETRY 时
    # VLM 描述全量白烧）。指纹计算结果同时供归并收尾段保存快照/尾段续跑指针复用。
    video_parse_fp = ""
    if snapshots_enabled():
        try:
            video_parse_fp = compute_parse_fingerprint(
                stage.parsing_config,
                file_hash=document.file_hash or "",
                file_type=document.file_type or "",
            )
        except Exception as fp_exc:
            logger.warning("视频解析指纹计算失败，不启用快照", document_id=document.id, error=str(fp_exc))

    resume_result = await _try_video_snapshot_resume(
        document=document, session=session, task=task, logger=logger,
        model_config_port=model_config_port, stage=stage,
        parse_fingerprint=video_parse_fp,
    )
    if resume_result is not None:
        return resume_result

    # ===== c3 音轨 ASR 融合（旁白）
    audio_segments = await _transcribe_video_audio_segments(
        document=document, file_path=file_path, file_content=file_content,
        model_config_port=mcs, stage=stage, logger=logger,
    )

    # 1-1.5 抽帧 + 去重 + MinIO 帧图持久化（含 cancelled 检查点与空帧终判）
    frames, frame_paths, minio_client, base_object, video_duration_probed = (
        await _extract_and_persist_video_frames(
            document=document, session=session, task=task, logger=logger,
            stage=stage, file_path=file_path, file_content=file_content,
        )
    )

    if task:
        await begin_step(session, task, "descriptions_generated")

    # 2. VLM 策略分派（装配 client + 五分描述 + 全帧失败处理，vlm_stats 出参回传）
    vlm_stats: dict[str, int] = {}
    full_text, frame_timeline_map, frame_groups, descriptions_count = (
        await _dispatch_video_vlm_descriptions(
            document=document, logger=logger, stage=stage, model_config_port=mcs,
            frames=frames, file_path=file_path, file_content=file_content,
            minio_client=minio_client, base_object=base_object,
            duration_probed=video_duration_probed, vlm_stats=vlm_stats,
        )
    )

    # 3-5. 双轨归并 + 步骤综合 + 全文/快照持久化 + 尾段切分索引 + 终态
    await _merge_and_finalize_video(
        document=document, session=session, task=task, logger=logger,
        model_config_port=model_config_port, stage=stage,
        audio_segments=audio_segments,
        full_text=full_text,
        frame_timeline_map=frame_timeline_map,
        frame_groups=frame_groups,
        vlm_stats=vlm_stats,
        descriptions_count=descriptions_count,
        frames=frames,
        frame_paths=frame_paths,
        video_parse_fp=video_parse_fp,
        duration_probed=video_duration_probed,
    )


def _audio_asr_fingerprint_params(
    protocol: str,
    model: str,
    engine_audio_config: AudioConfig,
    hotwords: list[str] | None,
    diarization_enabled: bool = False,
    speaker_count: int | None = None,
    initial_prompt: str | None = None,
) -> dict[str, Any]:
    """音频 ASR 快照指纹的引擎参数块（命中检查与保存侧共用的单一事实源）。

    影响转写产物的所有引擎参数必须进指纹：任一变化 → 指纹变化 → 快照失效
    → RETRY 正确重转写（不会复用旧配置的旧转写产物）。``initial_prompt`` 传
    解析后的实际注入值（``resolve_initial_prompt`` 输出）——配置值、解析规则
    或 language 任一变化都会反映到注入值上。

    Returns:
        并入解析指纹 computing dict 的 ``asr_engine`` 键值。
    """
    return {
        "protocol": protocol,
        "model": model,
        "model_dir": str(getattr(engine_audio_config, "local_whisper_model_dir", None) or ""),
        "model_slug": getattr(engine_audio_config, "local_whisper_model", None),
        "device": getattr(engine_audio_config, "local_whisper_device", None),
        "compute_type": getattr(engine_audio_config, "local_whisper_compute_type",
                                None),
        "beam_size": getattr(engine_audio_config, "local_whisper_beam_size", None),
        "vad_enabled": getattr(engine_audio_config, "local_whisper_vad_enabled", True),
        "min_speech_dbfs": getattr(engine_audio_config, "local_whisper_min_speech_dbfs", None),
        "empty_result_retry_language": getattr(
            engine_audio_config, "local_whisper_empty_result_retry_language", None
        ),
        "initial_prompt": initial_prompt,
        "hotwords": sorted(hotwords or []),
        "diarization_enabled": diarization_enabled,
        "speaker_count": speaker_count,
    }


def _audio_clean_fingerprint_params(audio_config: dict[str, Any]) -> dict[str, Any]:
    """音频清洗配置指纹块（命中检查与保存侧共用的单一事实源）。

    清洗改变入库文本（clean 检索、raw 溯源），开关/模型任一变化必须使
    解析快照失效——RETRY 时按新配置重新清洗而非复用旧产物。

    Returns:
        并入解析指纹 computing dict 的 ``asr_clean`` 键值。
    """
    return {
        "clean_enabled": bool(audio_config.get("clean_enabled")),
        "clean_llm_model": str(audio_config.get("clean_llm_model") or ""),
    }


def _space_asr_cfg(space_config: dict | None) -> dict:
    """取空间默认 ASR 配置节，显式 null 视同未配置。

    历史空间行的 config 可能存显式 "asr": null（旧创建序列化未 exclude_none），
    而 dict.get(key, default) 的默认值只对键缺失生效、对显式 null 不生效——
    直接 .get("asr", {}).get("model") 会对未配置 ASR 的新空间 AttributeError
    （2026-10 配置矩阵真测暴露），故统一在此 or {} 归一。
    """
    return (space_config or {}).get("asr") or {}


def _parsing_media_section(pipeline_config: dict | None, name: str) -> dict:
    """取解析配置的媒体模态配置节（audio/video/image），显式 null 视同未配置。

    kb 配置经 PATCH 局部更新后，序列化结果会保留 "audio": null 这类
    显式 null 键；dict.get(key, {}) 的默认值只对键缺失生效、对显式 null
    不生效，直接链式 .get 会让下游在 None 上 AttributeError（2026-10-29
    端到端实测：未配 audio/video 的知识库上传音频/视频必崩）。统一在此
    ``or {}`` 归一，读法与 :func:`_space_asr_cfg` 同款。
    """
    parsing = (pipeline_config or {}).get("parsing", {}) or {}
    return parsing.get(name) or {}


async def process_audio_document(
    document: Document,
    file_content: bytes,
    session: AsyncSession,
    logger,
    task: DocumentTask | None = None,
    model_config_port: ModelConfigService | None = None,
) -> None:
    """
    音频文档处理管道

    1. ASR 转写（OpenAI Whisper API，带时间戳）
    2. MD 文本拼接 → 上传 MinIO
    3. 统一文本切分
    4. Embedding → ES 索引
    """
    ctx = await load_pipeline_context(session, document, task)
    pipeline_config = ctx.pipeline_config
    audio_config = _parsing_media_section(pipeline_config, "audio")
    space_asr_cfg = _space_asr_cfg(ctx.space.config if ctx.space else None)
    # 默认本地 ASR（用户裁定 2026-09-23）：未显式选 ASR 模型时默认走本地
    # faster-whisper（本地推理免费，部署期预装模型，见 deploy.sh
    # prepare_local_whisper_model）——这不是「串用别的云端配置」的静默兜底，
    # 而是有明确默认语义的降级路径；转写日志会记录实际生效的 protocol:model。
    # 显式配置了云端模型但凭证缺失时仍然抛错（不串用其它配置，审计 P1#8）。
    # 默认档位来自 YAML local_whisper_model（留空时按推理设备自动选择：有 CUDA →
    # large-v3，仅 CPU → small）。
    asr_model = (
        audio_config.get("asr_model")
        or space_asr_cfg.get("model")
        or _resolve_default_local_asr_model()
    )
    language = audio_config.get("language")
    # ASR 热词：仅本地协议生效（云端协议在 _run_asr_transcription 内告警忽略）
    asr_hotwords: list[str] | None = audio_config.get("hotwords") or None
    # 说话人分离（批次④）：仅 DashScope 协议生效；本地协议告警忽略。
    asr_diarization = bool(audio_config.get("diarization_enabled"))
    asr_speaker_count = audio_config.get("speaker_count")

    # 引擎侧 audio_utils 不再 import setting；宿主在此从 YAML 构造 AudioConfig
    # 注入本地 faster-whisper 全量推理参数（档位/目录/设备/量化/束宽/VAD），
    # 切断 shared/knowledge -> setting 的导入边。
    engine_audio_config = _build_engine_audio_config()

    # 1. ASR 转写（根据协议路由：openai → Whisper / dashscope → Paraformer / local → faster-whisper）
    # 检查点：ASR 调用前（转写可能耗时较长，允许用户在此处取消）
    await check_document_cancelled(document.id)

    # ===== 批次 5b：用注入的 ModelConfigService，不再内部自建 ModelConfigService
    mcs = model_config_port

    # 凭证解析与协议分发抽成模块级函数（视频音轨复用同一路由）
    asr_protocol, asr_model, asr_api_key, asr_base_url = await _resolve_asr_route(
        document, mcs, asr_model
    )

    # ===== 解析快照命中检查（审计 P1#2：音频快照此前只写不读，RETRY 时 ASR
    # 全量白烧）。指纹形状与保存侧一致（audio:{protocol}:{model} 策略名 +
    # asr_engine 引擎参数块 + asr_clean 清洗配置块，两侧共用同一构造函数），
    # 匹配即复用转写全文与时间线，跳过 ASR。
    audio_parse_fp = ""
    if snapshots_enabled():
        audio_runtime_parsing = dict(pipeline_config.get("parsing", {}) or {})
        audio_runtime_parsing["strategy"] = f"audio:{asr_protocol}:{asr_model}"
        audio_runtime_parsing["asr_engine"] = _audio_asr_fingerprint_params(
            asr_protocol, asr_model, engine_audio_config, asr_hotwords,
            diarization_enabled=asr_diarization, speaker_count=asr_speaker_count,
            initial_prompt=resolve_initial_prompt(engine_audio_config, language),
        )
        audio_runtime_parsing["asr_clean"] = _audio_clean_fingerprint_params(audio_config)
        try:
            audio_parse_fp = compute_parse_fingerprint(
                audio_runtime_parsing,
                file_hash=document.file_hash or "",
                file_type=document.file_type or "",
            )
        except Exception as fp_exc:
            logger.warning("音频解析指纹计算失败，不启用快照", document_id=document.id, error=str(fp_exc))

    if audio_parse_fp and snapshot_fingerprint(document, "parse") == audio_parse_fp:
        snap = await load_parse_snapshot(document, await _snap_minio(), logger)
        if snap and payload_fingerprint_matches(snap, "parse_fingerprint", audio_parse_fp):
            snap_text = str(snap.get("full_text") or "")
            if snap_text.strip():
                logger.info(
                    "音频解析快照命中，复用转写全文（跳过 ASR）",
                    document_id=document.id, char_count=len(snap_text),
                )
                if task:
                    await begin_step(session, task, "transcription_done")
                    await finish_step_committed(session, task, "transcription_done", metrics={"resumed": True})
                return await _audio_resume_tail(
                    document=document, session=session, task=task, logger=logger,
                    model_config_port=model_config_port, ctx=ctx,
                    splitting_config=dict(pipeline_config.get("splitting", {})),
                    full_text=snap_text, snap=snap,
                    parse_fingerprint=audio_parse_fp,
                    pipeline_config=pipeline_config,
                )
        logger.info("音频解析快照未命中/不可用，走全量 ASR", document_id=document.id)
        audio_parse_fp = ""  # 未命中置空：下方正常路径保存时按实际 protocol/model 重算

    logger.info(
        "音频转写开始", document_id=document.id,
        file_type=document.file_type, model=asr_model, protocol=asr_protocol,
    )

    # 本地/云端失败语义在调用方（锁获取/永久错误归因），此处只做协议分发
    async def _run_asr(
        protocol: str,
        model: str,
        api_key: str | None,
        base_url: str | None,
    ) -> list:
        """以本流程解析出的凭证与质量参数（热词/说话人分离）执行一次转写。"""
        return await _run_asr_transcription(
            file_content=file_content,
            file_type=document.file_type,
            protocol=protocol,
            model=model,
            api_key=api_key,
            base_url=base_url,
            language=language,
            engine_audio_config=engine_audio_config,
            document=document,
            hotwords=asr_hotwords,
            diarization_enabled=asr_diarization,
            speaker_count=asr_speaker_count,
            logger=logger,
        )

    if task:
        await begin_step(session, task, "transcription_done")
    if asr_protocol == "local":
        # 本地 faster-whisper 模型 — 无需 API Key，无需网络。
        # 本地 ASR 忙碌时：直接抛 LocalASRBusyError，由 arq worker 延后重入队，
        # 不排队、不溢出云端，释放 Worker 槽位给其它文档处理任务。
        #
        # 关键：用 acquire_asr_or_busy() 非阻塞原子获取锁，消除竞态窗口。
        # 获取不到锁 = ASR 忙碌。
        from novamind.engines.document.media.audio import acquire_asr_or_busy

        asr_acquired = await acquire_asr_or_busy()
        if not asr_acquired:
            # ASR 忙碌：不排队也不溢出云端，直接延后重入队，
            # 释放 Worker 槽位给其它文档处理任务
            logger.info(
                "本地 ASR 忙碌，延后重入队",
                document_id=document.id,
            )
            raise LocalASRBusyError(document_id=document.id)
        else:
            # ASR 空闲，锁已获取。转写完成后在 finally 释放。
            try:
                segments = await _run_asr("local", asr_model, asr_api_key, asr_base_url)
            except AudioFileInvalidError as local_exc:
                # 文件本身损坏/过小/格式不支持是永久性错误——回退云端也救不了
                # （云端要解码同一个损坏文件，或文件根本不是有效音频），且会把根因
                # 藏到云端 FILE_DOWNLOAD_FAILED 之后让用户误以为是网络/MinIO 问题。
                # 直接抛清晰错误引导用户重新上传。
                raise PermanentProcessingError(
                    document_id=document.id,
                    error_message=(
                        f"音频文件损坏或不完整，无法转写: {local_exc}。"
                        f"请重新上传完整的音频文件。"
                    ),
                ) from local_exc
            except Exception as local_exc:
                # 本地 ASR 失败（模型缺失/加载失败等）：显式报错，不自动回退云端
                # ——自动回退会烧用户未授权的云端费用且解析路径不可追踪（审计
                # P1#8，与图片/视频路径的 no-fallback 决策对齐）。错误信息给出
                # 可操作的修复指引。
                raise PermanentProcessingError(
                    document_id=document.id,
                    error_message=(
                        f"本地 ASR 不可用: {local_exc}。请在配置 "
                        f"knowledge_base.parsing.local_whisper_model_dir 中补齐本地模型路径，"
                        f"或将知识库音频解析配置切换为云端 ASR 模型（dashscope/openai）。"
                    ),
                ) from local_exc
            finally:
                # 无论成功失败都释放 ASR 锁，让下一个任务可以进入
                from novamind.engines.document.media.audio import release_asr_slot
                await release_asr_slot()
    else:
        segments = await _run_asr(asr_protocol, asr_model, asr_api_key, asr_base_url)
    logger.info(
        "音频转写完成", document_id=document.id, segment_count=len(segments),
    )

    # 检查点1：ASR 转写完成
    await check_document_cancelled(document.id)

    if not segments:
        # 转写结果为空不是错误——模型能力不足、音频质量差等都是正常情况。
        # 正常完成文档，0 chunk，不触发 arq 重试。
        logger.warning(
            "音频转写结果为空，文档将以空内容完成",
            document_id=document.id, filename=document.filename,
        )
        await persist_parsed_text(document, "", session, logger)
        if task:
            await finish_step_committed(session, task, "transcription_done", metrics={"segment_count": 0, "asr_protocol": asr_protocol})
        if task:
            task.mark_completed(result={
                "chunk_count": 0,
                "chunk_type": ChunkType.AUDIO,
                "segment_count": 0,
                "indexed_at": now_china().isoformat(),
            })
        await session.commit()
        return

    # 转写全文 MD 拼接并持久化到 MinIO（立刻 commit 落库）
    # 双锚点 [HH:MM:SS#seg_idx]：seg_idx 用 enumerate 原始 segments 顺序（跳过空文本仍占原序号，
    # 保持 anchor #idx 与 segment_timeline_map 键一致），切分后反查映射回 segment 时间区间。
    # 说话人标签（批次④，DashScope diarization 提供）：行内追加 [说话人N]，
    # 锚点剥离时一并从检索文本剥掉（人可读，不进 embedding）。
    transcript_lines = []
    transcript_line_by_seg: dict[int, str] = {}
    for seg_idx, seg in enumerate(segments):
        if not seg.get("text", "").strip():
            continue
        speaker_tag = (
            f" [说话人{seg['speaker_id']}]" if seg.get("speaker_id") is not None else ""
        )
        line = (
            f"{format_time_anchor(seg.get('start', 0), seg_idx)}{speaker_tag} {seg['text']}"
        )
        transcript_lines.append(line)
        transcript_line_by_seg[seg_idx] = line
    segment_timeline_map = build_segment_timeline_map(segments)
    if not transcript_lines:
        logger.warning(
            "音频转写段落均为空文本，文档将以空内容完成",
            document_id=document.id, filename=document.filename,
        )
        await persist_parsed_text(document, "", session, logger)
        if task:
            await finish_step_committed(session, task, "transcription_done", metrics={"segment_count": len(segments), "asr_protocol": asr_protocol})
        if task:
            task.mark_completed(result={
                "chunk_count": 0,
                "chunk_type": ChunkType.AUDIO,
                "segment_count": len(segments),
                "indexed_at": now_china().isoformat(),
            })
        await session.commit()
        return

    full_text = "\n".join(transcript_lines)
    await persist_parsed_text(document, full_text, session, logger)

    # ===== 批次②双产物：LLM 清洗（可选开关）→ clean 全文持久化 =====
    # raw 全文已落 MinIO（persist_parsed_text）；clean_enabled 开启时逐批清洗，
    # 失败逐批降级 raw（失败方向安全）。clean 配置进指纹（clean_fingerprint_params），
    # 开关/模型变化 → 指纹变化 → RETRY 重新清洗。
    clean_metrics: dict[str, int] = {}
    clean_enabled = bool(audio_config.get("clean_enabled"))
    clean_full_text = ""
    if clean_enabled:
        clean_llm_model = str(audio_config.get("clean_llm_model") or "")
        try:
            if not clean_llm_model:
                clean_llm_model = await mcs.get_user_default_model_name(
                    document.uploader_id, "llm"
                ) or ""
            clean_llm = (
                await mcs.get_llm_client_by_model(document.uploader_id, clean_llm_model)
                if clean_llm_model else None
            )
        except Exception as llm_exc:
            logger.warning(
                "清洗 LLM 客户端获取失败，本次跳过清洗（raw 入库）",
                document_id=document.id, model=clean_llm_model, error=str(llm_exc),
            )
            clean_llm = None
        if clean_llm is not None:
            cleaned_lines, clean_metrics = await clean_transcript_lines(
                transcript_lines, clean_llm, logger, document_id=document.id,
            )
            clean_full_text = "\n".join(cleaned_lines)
            if clean_full_text.strip() and clean_full_text != full_text:
                from novamind.shared.storage.client_factory import ClientFactory as _CFC

                try:
                    clean_minio = await _CFC.get_minio_client()
                    clean_object = (
                        f"{(document.storage or {}).get('minio_object_name', '')}"
                        f"_parsed/clean_text.md"
                    )
                    await clean_minio.upload_file(
                        clean_object,
                        clean_full_text.encode("utf-8-sig"),
                        "text/markdown; charset=utf-8",
                    )
                    document.storage = {
                        **(document.storage or {}),
                        "clean_text_object": clean_object,
                    }
                    logger.info(
                        "清洗全文已上传 MinIO", document_id=document.id,
                        object_name=clean_object, size_chars=len(clean_full_text),
                    )
                except Exception as up_exc:
                    logger.warning(
                        "清洗全文上传 MinIO 失败（raw 不受影响）",
                        document_id=document.id, error=str(up_exc),
                    )
            else:
                logger.info(
                    "清洗产物与 raw 一致或为空，跳过 clean 产物写入",
                    document_id=document.id,
                )

    # 断点续跑：计算解析指纹 + 保存带 time_alignment 的解析快照（resume 时免重跑 ASR）。
    # clean 配置进指纹：开关/模型变化 → 指纹变化 → RETRY 重新清洗并重建产物。
    audio_parse_fp = ""
    if snapshots_enabled():
        audio_runtime_parsing = dict(pipeline_config.get("parsing", {}) or {})
        audio_runtime_parsing["strategy"] = f"audio:{asr_protocol}:{asr_model}"
        audio_runtime_parsing["asr_engine"] = _audio_asr_fingerprint_params(
            asr_protocol, asr_model, engine_audio_config, asr_hotwords,
            diarization_enabled=asr_diarization, speaker_count=asr_speaker_count,
            initial_prompt=resolve_initial_prompt(engine_audio_config, language),
        )
        audio_runtime_parsing["asr_clean"] = _audio_clean_fingerprint_params(audio_config)
        try:
            audio_parse_fp = compute_parse_fingerprint(
                audio_runtime_parsing,
                file_hash=document.file_hash or "",
                file_type=document.file_type or "",
            )
        except Exception as fp_exc:
            logger.warning("音频解析指纹计算失败，不启用快照", document_id=document.id, error=str(fp_exc))
        if audio_parse_fp:
            from novamind.shared.storage.client_factory import ClientFactory as _CF

            try:
                snap_minio = await _CF.get_minio_client()
                await save_parse_snapshot(
                    document, session, logger,
                    minio_client=snap_minio,
                    parse_fingerprint=audio_parse_fp,
                    payload=build_parse_snapshot_payload(
                        parse_fingerprint=audio_parse_fp,
                        full_text=full_text,
                        parse_metadata=None,
                        time_alignment={"timeline_map": segment_timeline_map, "is_video": False},
                        duration_seconds=_probe_audio_duration(segments),
                        clean_text=clean_full_text or None,
                    ),
                )
            except Exception as snap_exc:
                logger.warning("音频解析快照保存失败（不影响主流程）", document_id=document.id, error=str(snap_exc))

    if task:
        await finish_step_committed(
            session, task, "transcription_done",
            metrics={
                "segment_count": len(segments), "asr_protocol": asr_protocol,
                "language": language, **clean_metrics,
            },
        )

    # 2-4. 切分/向量化/问题生成/索引：交由共享后置尾
    # 入库文本取 clean（双产物语义：clean 检索、raw 溯源）；clean 缺失/失败
    # 降级 raw——切分输入行数与 timeline 一致由清洗的行数契约保证。
    # time_alignment 附带 audio_segments（批次②④质量元数据聚合的数据源）。
    # split_mode=pause_topic（批次③）：segment 停顿边界聚组产出 prechunked
    # items 走 structural 切分路径（边界永不落 segment 中间）；None/recursive
    # 维持通用切分（line_aware 锚点行累积）。
    indexing_text = clean_full_text if clean_full_text.strip() else full_text
    splitting_config = dict(pipeline_config.get("splitting", {}))
    pause_gap = audio_config.get("pause_gap_seconds")
    prechunked_items = None
    if audio_config.get("split_mode") == "pause_topic":
        from novamind.engines.document.media.audio import group_transcript_segments

        groups = group_transcript_segments(
            segments,
            target_chunk_size=int(splitting_config.get("chunk_size") or 800),
            pause_gap_seconds=float(pause_gap) if pause_gap is not None else 0.8,
        )
        # 组直接映射到锚点行（transcript_line_by_seg：seg_idx → 行文本，跳空段）：
        # 组内每行带原锚点（切分后 align_chunk_times 反查时间），行间 \n 连接。
        prechunked_items = [
            ("\n".join(transcript_line_by_seg[i] for i in group), {}) for group in groups
        ]
        logger.info(
            "音频停顿边界切分", document_id=document.id,
            segments=len(segments), groups=len(groups),
        )
    tail_result = await run_post_parse_tail(TailInputs(
        document=document,
        session=session,
        task=task,
        model_config_port=model_config_port,
        logger=logger,
        chunk_type=ChunkType.AUDIO,
        embedding_config=ctx.embedding_config,
        pipeline_config=pipeline_config,
        splitting_config=splitting_config,
        full_text=indexing_text,
        prechunked_items=prechunked_items,
        time_alignment={
            "timeline_map": segment_timeline_map,
            "is_video": False,
            "audio_segments": segments,
        },
        parse_fingerprint=audio_parse_fp or None,
        user_id=document.uploader_id,
    ))

    # 4. 写入处理结果到 Task
    if task:
        completed_result: dict[str, Any] = {
            "chunk_count": tail_result["chunk_count"],
            "chunk_type": ChunkType.AUDIO,
            "segment_count": len(segments),
            "indexed_at": now_china().isoformat(),
            **({"cleaned": True} if clean_full_text.strip() else {}),
        }
        audio_duration = _probe_audio_duration(segments)
        if audio_duration:
            completed_result["duration_seconds"] = audio_duration
        task.mark_completed(result=completed_result)
    await session.commit()

    logger.info(
        "音频文档处理完成", document_id=document.id,
        chunks=tail_result["chunk_count"], segments=len(segments),
    )


# ========== 统一文本切分 ==========



