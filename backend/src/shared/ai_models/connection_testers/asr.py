"""ASR 连通测试器（local / openai / dashscope 三协议）。

local 只验模型目录与文件完整性及可加载性，不实际推理；openai 发 0.1s 静音 WAV，
仅 2xx 与 400 视为服务可达（400 是静音探测的已知副作用；401/403/404/429/5xx 报错）。
"""
from __future__ import annotations

# OpenAI 协议缺省 base URL（业务层不再各自硬编码；消 model_config_service 的 :815 旧位置）
OPENAI_ASR_DEFAULT_BASE_URL = "https://api.openai.com/v1"
# DashScope 官方示例音频（公开 HTTP URL，与生产转写路径一致）
DASHSCOPE_ASR_SAMPLE_URL = (
    "https://dashscope.oss-cn-beijing.aliyuncs.com/samples/audio/paraformer/hello_world_female2.wav"
)


class ASRConnectionTester:
    """ASR 连接测试（按协议路由）。请求字段（model/api_key/base_url/protocol）由调用方传入。"""

    async def test(self, *, protocol: str | None, model: str, api_key: str, base_url: str | None) -> None:
        """按协议路由到对应连通测试，未知协议显式报错（不静默当 openai）。

        Args:
            protocol: 连通测试协议（local/openai/dashscope）；None 按 openai
                处理（未选择 = 用户无协议偏好，openai 是 ASR 云端默认协议）。
            model: 待测试的 ASR 模型名。
            api_key: 服务方 API Key（local 协议不使用）。
            base_url: 服务 base URL；None 用对应协议的官方默认地址。

        Raises:
            ValueError: 连通失败，消息携带可操作指引（模型目录缺失、API Key
                无效、协议不受支持等）。
        """
        p = protocol or "openai"
        if p == "local":
            await self._test_local(model=model)
        elif p == "dashscope":
            await self._test_dashscope(model=model, api_key=api_key, base_url=base_url)
        elif p == "openai":
            await self._test_openai(model=model, api_key=api_key, base_url=base_url)
        else:
            raise ValueError(
                f"ASR 不支持协议「{p}」：仅支持 local / openai / dashscope，"
                f"请修正该模型配置的协议"
            )

    async def _test_local(self, *, model: str) -> None:
        """测试本地 ASR 模型是否可用（按 model 字段解析目录并检查文件完整性）

        Args:
            model: 待测试的本地 ASR 模型名（如 faster-whisper-small）。

        Raises:
            ValueError: 模型名不是 faster-whisper 家族档位、目录/文件缺失或加载失败。
        """
        from novamind.engines.document.media.audio.audio_utils import (
            default_faster_whisper_cache_dir,
            local_whisper_required_files,
            split_local_whisper_model_name,
        )

        # 与运行时同一事实源：faster-whisper-* 家族名 → 档位 slug → 缓存目录。
        # 非 family 名（用户手填裸档位）按裸档位宽容解析；不支持档位直接报错，
        # 绝不忽略 model 字段——否则配置 large-v3 测试通过、解析时才发现缺模型。
        slug = split_local_whisper_model_name(model)
        if slug is None:
            slug = model
        model_dir = default_faster_whisper_cache_dir(slug)

        if not model_dir.exists():
            raise ValueError(
                f"本地 ASR 模型目录不存在: {model_dir}，"
                f"请先运行 backend/scripts/download_faster_whisper_model.py 下载"
                f"（默认落 backend/.cache/faster-whisper/{slug}）"
            )

        # large-v3 的词表是 vocabulary.json（仓库内没有 vocabulary.txt），清单按档位取
        required_files = local_whisper_required_files(slug)
        missing = [f for f in required_files if not (model_dir / f).exists()]
        if missing:
            raise ValueError(
                f"本地 ASR 模型文件缺失: {missing}，"
                f"模型目录: {model_dir}"
            )

        # 快速验证模型可以加载（不执行实际推理）
        try:
            import asyncio

            from faster_whisper import WhisperModel
            model_obj = await asyncio.to_thread(
                WhisperModel,
                str(model_dir),
                device="cpu",
                compute_type="int8",
                local_files_only=True,
            )
            del model_obj
        except Exception as e:
            raise ValueError(f"本地 ASR 模型加载失败: {e}") from e

    async def _test_openai(self, *, model: str, api_key: str, base_url: str | None) -> None:
        """测试 ASR 连接（OpenAI Whisper API）"""
        import io
        import struct

        import httpx

        # 生成最小有效 WAV：0.1 秒 8000Hz 16-bit 单声道静音
        sample_rate = 8000
        duration = 0.1  # 秒
        num_samples = int(sample_rate * duration)
        pcm_data = b"\x00\x00" * num_samples  # 静音

        wav = io.BytesIO()
        wav.write(b"RIFF")
        wav.write(struct.pack("<I", 36 + len(pcm_data)))
        wav.write(b"WAVE")
        wav.write(b"fmt ")
        wav.write(struct.pack("<IHHIIHH", 16, 1, 1, sample_rate,
                              sample_rate * 2, 2, 16))
        wav.write(b"data")
        wav.write(struct.pack("<I", len(pcm_data)))
        wav.write(pcm_data)
        test_wav = wav.getvalue()

        base = (base_url or OPENAI_ASR_DEFAULT_BASE_URL).rstrip("/")
        url = f"{base}/audio/transcriptions"
        headers = {
            "Authorization": f"Bearer {api_key}",
        }
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                url,
                headers=headers,
                data={"model": model, "response_format": "json"},
                files={"file": ("test.wav", test_wav, "audio/wav")},
            )
            if resp.status_code == 401:
                raise ValueError("ASR API Key 无效（401）")
            if resp.status_code == 403:
                raise ValueError("ASR API Key 无权限（403）")
            if resp.status_code == 404:
                # 模型名/路径错在探针期就该拦下：ASR 保存时不验证，探针是唯一
                # 闸门，放行会拖到音视频解析才暴露（audit L-13）。
                raise ValueError("ASR 模型或接口路径不存在（404），请检查模型名拼写与 Base URL")
            if resp.status_code == 429:
                raise ValueError("ASR 服务触发限流（429），请稍后重试")
            if resp.status_code >= 500:
                raise ValueError(f"ASR 服务端错误（{resp.status_code}）")
            # 仅 2xx 与 400 视为可达：400 是静音探测的已知副作用（部分服务商
            # 对静音样本回 400），配置可用性其余维度已由上述分支覆盖

    async def _test_dashscope(self, *, model: str, api_key: str, base_url: str | None) -> None:
        """测试 ASR 连接（DashScope Paraformer；协议胶水走 shared/ai_models/asr 唯一实现）"""
        from novamind.shared.ai_models.asr import (
            await_transcription_async,
            submit_transcription,
        )

        # 空 key 显式报错：凭据逐调用透传后没有"沿用残留全局"的隐式回退，
        # 无 key 的探测必然失败，早失败并给出可操作指引（audit H-05）。
        if not api_key:
            raise ValueError("DashScope 协议需要 API Key，请在配置中填写后重试")

        # 提交官方示例音频 → 轮询到完成（验证真实可用性，而非仅提交成功）。
        # 轮询走 async 包装：SDK wait 是同步 sleep 循环，直接调用会冻结 API 服务
        # 事件循环导致全部请求无响应（2026-09 链路审计 P0）。
        # 凭据/端点逐调用透传，不写 dashscope 进程级全局（audit H-05）。
        task_response = submit_transcription(
            model=model,
            file_urls=[DASHSCOPE_ASR_SAMPLE_URL],
            language_hints=["zh", "en"],
            api_key=api_key,
            base_url=base_url,
        )
        await await_transcription_async(
            task_response.output.task_id,
            api_key=api_key,
            base_url=base_url,
        )
        # 转写成功 = 连接可达
