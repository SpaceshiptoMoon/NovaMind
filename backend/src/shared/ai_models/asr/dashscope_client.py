"""DashScope Paraformer ASR 协议胶水（提交/轮询/解析的唯一实现）。

await_transcription 同步阻塞（SDK wait 无总超时），不得在事件循环内直调；
async 调用方必须改用 await_transcription_async（to_thread 隔离 + 总超时）。
凭据与端点一律逐调用传参，不写 dashscope 模块级全局（多用户进程级互踩）。
"""
from __future__ import annotations

import asyncio
from http import HTTPStatus
from typing import Any

# 轮询总超时（秒）。SDK wait() 无任何超时，任务卡 RUNNING 会永远挂着；
# 长音频（数小时录音）Paraformer 通常分钟级完成，30 分钟已是极宽松上界。
TRANSCRIPTION_WAIT_TIMEOUT_SECONDS = 1800


class DashScopeTranscriptionError(RuntimeError):
    """DashScope 转写提交/轮询/解析失败（携带 status_code 与 message）。"""


def resolve_dashscope_base_address(base_url: str | None) -> str | None:
    """把用户配置的百炼 base URL 归一为 SDK base_address；None/空原样放行。

    Args:
        base_url: 用户填写的百炼 base URL；自动剥离 OpenAI 兼容路径
            /compatible-mode/v1 并补齐 /api/v1 后缀。None/空串返回 None
            （SDK 回落官方默认端点）。

    Returns:
        归一后的 base_address（以 /api/v1 结尾），或 None。
    """
    if not base_url:
        return None
    url = base_url.rstrip("/")
    # 去掉用户误填的兼容模式路径（/compatible-mode/v1 → OpenAI 协议用的）
    if url.endswith("/compatible-mode/v1"):
        url = url[: -len("/compatible-mode/v1")]
    return url if url.endswith("/api/v1") else url + "/api/v1"


def submit_transcription(
    *,
    model: str,
    file_urls: list[str],
    language_hints: list[str] | None = None,
    diarization_enabled: bool | None = None,
    speaker_count: int | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
):
    """提交转写任务（HTTP URL 形态，非 fileid://）。

    凭据与端点逐调用透传，不写进程级全局（多用户同进程下全局写入会互踩，
    audit H-05）：api_key 经 SDK 显式形参传递；base_url 经 ``**kwargs`` 透传
    为 base_address，仅 None 才回落 SDK 全局/默认端点。

    Args:
        model: Paraformer 模型名（如 paraformer-v2）。
        file_urls: 音频文件的公网 HTTP URL 列表。
        language_hints: 语言提示列表（如 zh、en）；None 表示不指定。
        diarization_enabled: 自动说话人分离（批次④）；仅单声道音频支持，
            建议音频 ≤2h。None 表示不传（服务端默认关闭）。
        speaker_count: 说话人数量参考值（2~100），仅在 diarization_enabled
            时生效；None = 自动判断（只是辅助，不保证精确人数）。
        api_key: 调用方（用户/部署）的 DashScope API Key；None 回落 SDK 环境变量。
        base_url: 百炼 base URL；经 resolve_dashscope_base_address 归一。

    Returns:
        DashScope 提交响应对象，task_id 经 output.task_id 获取。

    Raises:
        DashScopeTranscriptionError: 提交失败（output 缺失或状态码非 200）。
    """
    from dashscope.audio.asr import Transcription

    call_kwargs: dict[str, Any] = {
        "model": model,
        "file_urls": file_urls,
        "api_key": api_key or None,
        "base_address": resolve_dashscope_base_address(base_url),
    }
    if language_hints:
        call_kwargs["language_hints"] = language_hints
    if diarization_enabled is not None:
        call_kwargs["diarization_enabled"] = diarization_enabled
    if speaker_count is not None:
        call_kwargs["speaker_count"] = speaker_count

    task_response = Transcription.async_call(**call_kwargs)

    if task_response.output is None:
        raise DashScopeTranscriptionError(
            f"DashScope 转写任务提交失败: status={task_response.status_code}, "
            f"message={getattr(task_response, 'message', 'unknown')}"
        )
    if task_response.status_code != HTTPStatus.OK:
        raise DashScopeTranscriptionError(
            f"DashScope 转写任务提交失败: status={task_response.status_code}, "
            f"message={getattr(task_response, 'message', 'unknown')}"
        )
    return task_response


def await_transcription(
    task_id: str,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    """轮询等待转写完成，返回 dict 化 output（兼容 SDK 返回对象/字典两形态）。

    凭据与端点逐调用透传（与 submit_transcription 同策略，不写进程级全局）。

    Args:
        task_id: 提交返回的转写任务 ID。
        api_key: 调用方（用户/部署）的 DashScope API Key；None 回落 SDK 环境变量。
        base_url: 百炼 base URL；经 resolve_dashscope_base_address 归一。

    Returns:
        dict 化的转写 output。

    同步阻塞（SDK wait 内部 time.sleep 轮询）——只允许在 to_thread/executor 内跑，
    async 代码请用 ``await_transcription_async``。
    """
    from dashscope.audio.asr import Transcription

    transcribe_response = Transcription.wait(
        task=task_id,
        api_key=api_key or None,
        base_address=resolve_dashscope_base_address(base_url),
    )
    if transcribe_response.status_code != HTTPStatus.OK:
        raise DashScopeTranscriptionError(
            f"DashScope 转写失败: status={transcribe_response.status_code}, "
            f"message={getattr(transcribe_response, 'message', 'unknown')}"
        )
    output = transcribe_response.output
    if isinstance(output, dict):
        return output
    return {k: v for k, v in output.__dict__.items() if not k.startswith("_")}


async def await_transcription_async(
    task_id: str,
    *,
    timeout_seconds: int = TRANSCRIPTION_WAIT_TIMEOUT_SECONDS,
    api_key: str | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    """await_transcription 的 async 包装：轮询下放线程池 + 总超时。

    凭据与端点逐调用透传（与 submit_transcription 同策略，不写进程级全局）。

    Args:
        task_id: 提交返回的转写任务 ID。
        timeout_seconds: 轮询总超时（秒）；任务卡 RUNNING 时到期抛错。
        api_key: 调用方（用户/部署）的 DashScope API Key；None 回落 SDK 环境变量。
        base_url: 百炼 base URL；经 resolve_dashscope_base_address 归一。

    Raises:
        DashScopeTranscriptionError: 轮询超过 timeout_seconds 仍未完成。

    事件循环安全：同步轮询经 ``asyncio.to_thread`` 隔离，转写全程不再冻结
    worker/API 的事件循环；asyncio.timeout 保证任务卡 RUNNING 时也不会永远挂住
    （超时抛 ``TimeoutError``，由调用方转译为业务错误）。
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(await_transcription, task_id, api_key=api_key, base_url=base_url),
            timeout=timeout_seconds,
        )
    except TimeoutError as exc:
        raise DashScopeTranscriptionError(
            f"DashScope 转写轮询超时（>{timeout_seconds}s），task_id={task_id}"
        ) from exc


def _as_dict(obj: Any) -> dict[str, Any]:
    """dict 直传 / SDK 对象转 dict。"""
    if isinstance(obj, dict):
        return obj
    return {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}


def extract_segments(output_dict: dict[str, Any]) -> list[dict]:
    """解析 output 为句子级时间戳段落；任务 FAILED 抛 DashScopeTranscriptionError。

    Returns:
        [{"text": "...", "start": 0.0, "end": 5.2}, ...]
        （无 sentences 时回退整段 transcription，start/end 为 0）
    """
    results = output_dict.get("results", [])

    task_status = output_dict.get("task_status", "")
    if task_status == "FAILED":
        error_code = output_dict.get("code", "UNKNOWN")
        detail_parts: list[str] = []
        for item in results:
            item_dict = _as_dict(item)
            item_code = item_dict.get("code", "")
            item_status = item_dict.get("subtask_status", "")
            if item_code or item_status:
                detail_parts.append(f"subtask[{item_code or item_status}]")
            output_data = item_dict.get("output", {})
            if isinstance(output_data, dict):
                inner_results = output_data.get("results", [])
            elif hasattr(output_data, "results"):
                inner_results = getattr(output_data, "results", [])
            else:
                inner_results = []
            for ir in inner_results:
                ir_dict = _as_dict(ir)
                ir_code = ir_dict.get("code", "")
                ir_status = ir_dict.get("subtask_status", "")
                if ir_code or ir_status:
                    detail_parts.append(f"inner[{ir_code or ir_status}]")
        detail = ", ".join(detail_parts) if detail_parts else "no details"
        raise DashScopeTranscriptionError(
            f"DashScope 转写任务失败: code={error_code}, "
            f"task_id={output_dict.get('task_id', 'unknown')}, "
            f"details={detail}"
        )

    segments: list[dict] = []
    for item in results:
        item_dict = _as_dict(item)
        sentences = item_dict.get("sentences", [])
        if sentences:
            for sent in sentences:
                sent_dict = _as_dict(sent)
                text = sent_dict.get("text", "").strip()
                if text:
                    seg: dict = {
                        "text": text,
                        "start": sent_dict.get("begin_time", 0) / 1000.0,
                        "end": sent_dict.get("end_time", 0) / 1000.0,
                    }
                    # 说话人分离（diarization_enabled=true）时服务端返回
                    # speaker_id（0 起始整数）；未开启时字段不出现，不写键。
                    if sent_dict.get("speaker_id") is not None:
                        seg["speaker_id"] = sent_dict["speaker_id"]
                    segments.append(seg)
        else:
            text = item_dict.get("transcription", "").strip()
            if text:
                segments.append({
                    "text": text,
                    "start": 0.0,
                    "end": 0.0,
                })
    return segments


__all__ = [
    "DashScopeTranscriptionError",
    "TRANSCRIPTION_WAIT_TIMEOUT_SECONDS",
    "resolve_dashscope_base_address",
    "submit_transcription",
    "await_transcription",
    "await_transcription_async",
    "extract_segments",
]
