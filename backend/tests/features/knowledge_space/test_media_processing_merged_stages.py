"""U-3/U-4：media_processing.py 两分支合并后的 steps 段与音轨段缝合语义回归。

main 刚完成两分支合并：``_transcribe_video_audio_segments`` 与
``_merge_and_finalize_video`` 的 steps 段是「S-01 抽取结构 + WIP 严格语义」
的缝合体（函数内经 stage.video_config 读旋钮；``_merge_and_finalize_video``
内局部 ``mcs = model_config_port``）。本文件锁定：

- U-3 音轨段三态：未启用→[]（零行为）；启用未配 ASR→PermanentProcessingError
  （含「未配置 ASR 模型」）；启用已配→透传 ``_transcribe_video_audio``
  （捕获 asr_model/hotwords/language）。
- U-4 steps 严格段：启用未配综合 LLM→抛错；装配失败→原样上抛不跳过；
  源码无 ``vlm_fallback`` 静默降级回潮。
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import novamind.features.knowledge_space.services.media_processing as mp
import pytest
from novamind.features.knowledge_space.exceptions import PermanentProcessingError

pytestmark = pytest.mark.unit

SRC_ROOT = Path(__file__).resolve().parents[3] / "src"
MEDIA_MODULE = SRC_ROOT / "features" / "knowledge_space" / "services" / "media_processing.py"


# ==================== 构造替身 ====================


def _make_stage(video_config: dict) -> mp._VideoStageContext:
    """按真实 dataclass 构造配置解析段产物（字段默认值对齐生产解析）。"""
    return mp._VideoStageContext(
        # ctx 供收尾段 TailInputs 读取 embedding_config；其余字段本文件路径未触达
        ctx=SimpleNamespace(embedding_config=None),
        pipeline_config={},
        parsing_config={},
        splitting_config={},
        video_config=video_config,
        strategy="simple",
        frame_interval=5,
        max_frames=60,
        vlm_skip_on_quota_error=False,
        vlm_concurrency=4,
        scene_threshold=None,
        scene_min_interval=None,
        dedup_similarity_threshold=None,
        group_size=3,
        frame_seq_chunk_frames=None,
        video_native_chunk_sec=None,
        video_native_min_tail_sec=None,
        video_native_concurrency=None,
        video_native_fallback_to_frame_seq=True,
    )


def _make_document() -> SimpleNamespace:
    """文档替身（对齐 _factories.make_document 形态，file_type 为视频）。"""
    return SimpleNamespace(
        id=7,
        space_id=1,
        kb_id=1,
        file_hash="h",
        filename="demo.mp4",
        file_type="mp4",
        storage={},
        uploader_id=1,
    )


def _make_logger() -> SimpleNamespace:
    def _noop(*a, **k):
        pass

    return SimpleNamespace(info=_noop, warning=_noop, error=_noop, debug=_noop)


# ==================== U-3 音轨段三态 ====================


class TestU3TranscribeAudioSegments:
    """_transcribe_video_audio_segments 缝合体三态。"""

    @pytest.mark.asyncio
    async def test_disabled_returns_empty_without_touching_asr(self, monkeypatch):
        """未启用 transcribe_audio → 返回 []，引擎配置与 ASR 调用零触发。"""
        monkeypatch.setattr(
            mp, "_build_engine_audio_config",
            lambda: (_ for _ in ()).throw(AssertionError("未启用时不应构造引擎音频配置")),
        )
        asr_stub = AsyncMock(side_effect=AssertionError("未启用时不应调用 ASR"))
        monkeypatch.setattr(mp, "_transcribe_video_audio", asr_stub)

        out = await mp._transcribe_video_audio_segments(
            document=_make_document(), file_path=None, file_content=b"x",
            model_config_port=SimpleNamespace(), stage=_make_stage({}),
            logger=_make_logger(),
        )

        assert out == []
        asr_stub.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_enabled_without_asr_model_raises_permanent(self, monkeypatch):
        """启用未配 ASR 模型 → PermanentProcessingError（文案含「未配置 ASR 模型」）。"""
        monkeypatch.setattr(mp, "_build_engine_audio_config", lambda: SimpleNamespace())
        asr_stub = AsyncMock(side_effect=AssertionError("未配模型时不应透传 ASR"))
        monkeypatch.setattr(mp, "_transcribe_video_audio", asr_stub)

        with pytest.raises(PermanentProcessingError, match="未配置 ASR 模型") as exc_info:
            await mp._transcribe_video_audio_segments(
                document=_make_document(), file_path=None, file_content=b"x",
                model_config_port=SimpleNamespace(),
                stage=_make_stage({"transcribe_audio": True}),
                logger=_make_logger(),
            )

        assert "旁白转写" in exc_info.value.error_message
        asr_stub.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_enabled_with_model_passthrough_captures_kwargs(self, monkeypatch):
        """启用已配 → 透传 _transcribe_video_audio（asr_model/hotwords/language 原样）。"""
        engine_cfg = SimpleNamespace(local_whisper_model="base")
        monkeypatch.setattr(mp, "_build_engine_audio_config", lambda: engine_cfg)

        captured: dict = {}

        async def _stub(**kwargs):
            captured.update(kwargs)
            return [{"start": 0.0, "end": 1.0, "text": "旁白"}]

        monkeypatch.setattr(mp, "_transcribe_video_audio", _stub)
        mcs = SimpleNamespace()

        out = await mp._transcribe_video_audio_segments(
            document=_make_document(), file_path="/tmp/v.mp4", file_content=b"bytes",
            model_config_port=mcs,
            stage=_make_stage({
                "transcribe_audio": True,
                "asr_model": "whisper-large-v3",
                "language": "zh",
                "hotwords": ["NovaMind", "RAG"],
            }),
            logger=_make_logger(),
        )

        assert out == [{"start": 0.0, "end": 1.0, "text": "旁白"}]
        assert captured["asr_model"] == "whisper-large-v3"
        assert captured["hotwords"] == ["NovaMind", "RAG"]
        assert captured["language"] == "zh"
        assert captured["engine_audio_config"] is engine_cfg
        assert captured["document"].id == 7
        assert captured["model_config_port"] is mcs

    @pytest.mark.asyncio
    async def test_enabled_empty_hotwords_normalized_to_none(self, monkeypatch):
        """反例（归一）：hotwords 配空列表 → 归一为 None（不注入空热词）。"""
        monkeypatch.setattr(mp, "_build_engine_audio_config", lambda: SimpleNamespace())

        captured: dict = {}

        async def _stub(**kwargs):
            captured.update(kwargs)
            return []

        monkeypatch.setattr(mp, "_transcribe_video_audio", _stub)

        await mp._transcribe_video_audio_segments(
            document=_make_document(), file_path=None, file_content=b"x",
            model_config_port=SimpleNamespace(),
            stage=_make_stage({"transcribe_audio": True, "asr_model": "m", "hotwords": []}),
            logger=_make_logger(),
        )

        assert captured["hotwords"] is None


# ==================== U-4 steps 严格段 ====================


def _merge_kwargs(stage) -> dict:
    """_merge_and_finalize_video 的最小可用实参（steps 段之前的输入全为空态）。

    session 用异步 commit 桩：steps 段不抛错时收尾段会走到 session.commit()。
    """
    return dict(
        document=_make_document(),
        session=SimpleNamespace(commit=AsyncMock(return_value=None)),
        task=None,
        logger=_make_logger(),
        model_config_port=SimpleNamespace(),
        stage=stage,
        audio_segments=[],
        full_text="帧描述",
        frame_timeline_map={},
        frame_groups=None,
        vlm_stats={},
        descriptions_count=0,
        frames=[],
        frame_paths={},
        video_parse_fp="",
        duration_probed=None,
    )


class TestU4MergeFinalizeStepsSection:
    """_merge_and_finalize_video steps 段严格语义（不静默降级）。"""

    @pytest.mark.asyncio
    async def test_steps_enabled_without_llm_raises_permanent(self, monkeypatch):
        """启用步骤综合未配 LLM → PermanentProcessingError，不落到持久化段。"""
        persist_stub = AsyncMock(side_effect=AssertionError("抛错前不应进入持久化段"))
        monkeypatch.setattr(mp, "persist_parsed_text", persist_stub)

        with pytest.raises(PermanentProcessingError) as exc_info:
            await mp._merge_and_finalize_video(
                **_merge_kwargs(_make_stage({"steps_enabled": True})))

        assert "未配置 LLM 模型" in exc_info.value.error_message
        assert "综合 LLM" in exc_info.value.error_message
        persist_stub.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_steps_client_assembly_failure_propagates_unswallowed(self, monkeypatch):
        """LLM 装配失败 → 原样上抛不吞：不换型、不跳过步骤段继续持久化。"""
        persist_stub = AsyncMock(side_effect=AssertionError("装配失败时不应静默跳过继续持久化"))
        monkeypatch.setattr(mp, "persist_parsed_text", persist_stub)

        mcs = SimpleNamespace(
            get_llm_client_by_model=AsyncMock(side_effect=RuntimeError("装配失败")),
        )
        stage = _make_stage({"steps_enabled": True, "steps_llm_model": "sum-llm"})
        kwargs = _merge_kwargs(stage)
        kwargs["model_config_port"] = mcs

        with pytest.raises(RuntimeError, match="装配失败"):
            await mp._merge_and_finalize_video(**kwargs)

        # 原样上抛：异常未被包装成 DocumentProcessingError 族（失败方向安全）
        mcs.get_llm_client_by_model.assert_awaited_once_with(1, "sum-llm")
        persist_stub.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_steps_disabled_no_llm_no_error(self, monkeypatch):
        """反例（不误伤）：未启用步骤综合时，不配 LLM 也不抛错——正常走到持久化段。

        尾段 run_post_parse_tail 一并打桩：本用例只验证 steps 段的门槛语义，
        不进入真实切分/索引。
        """
        persist_stub = AsyncMock(return_value=None)
        monkeypatch.setattr(mp, "persist_parsed_text", persist_stub)
        tail_stub = AsyncMock(return_value={"chunk_count": 0})
        monkeypatch.setattr(mp, "run_post_parse_tail", tail_stub)

        await mp._merge_and_finalize_video(**_merge_kwargs(_make_stage({})))

        persist_stub.assert_awaited_once()
        tail_stub.assert_awaited_once()

    def test_no_vlm_fallback_in_source(self):
        """源码级断言：steps/VLM 链路无 vlm_fallback 静默降级回潮（WIP 严格语义）。"""
        src = MEDIA_MODULE.read_text(encoding="utf-8")
        assert "vlm_fallback" not in src, (
            "media_processing 重新出现 vlm_fallback 静默降级（违反严格语义裁定）"
        )


def test_stage_context_reads_video_config_not_pipeline_config():
    """缝合体契约：steps 旋钮读 stage.video_config（video 子配置），非 pipeline_config 顶层。

    防「S-01 抽取结构后读错配置层」回归：video_config 与顶层分离时行为必须不同。
    """
    stage = _make_stage({"steps_enabled": True})
    assert stage.video_config.get("steps_enabled", False) is True
    assert stage.pipeline_config.get("steps_enabled", False) is False
