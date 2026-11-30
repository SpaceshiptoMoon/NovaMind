"""阶段级常驻 worker 进程池：公式（CPU）与表格/图 artifact（GPU）分设备并行。

编排契约（parsers/pdf.parse_into_bboxes 使用）：
1. fused（渲染+layout+全页 OCR）完成后，公式与 artifact 两类任务提交本池
   （两进程并行执行，公式固定 CPU、artifact 留 GPU，物理分设备不争用）；
2. 主流程在原消费点 result()；worker 异常/超时/进程死亡一律上抛，由调用方
   回退串行精确路径（失败方向安全）；
3. worker 进程常驻（模型只加载一次，跨解析复用）；进程死亡时下次提交自动
   重建并打可见告警。

worker 用 spawn 上下文（CUDA fork 安全）。公式 worker 以官方 DEEPDOC_DEVICE
旋钮固定 CPU；测试可用 noop/fail/crash 动作验证池机制（不需模型）。
"""
from __future__ import annotations

import atexit
import multiprocessing as mp
import os
import queue
import threading
import time
import uuid
from typing import Any

from collections import defaultdict

from novamind.shared.logging import get_logger

logger = get_logger(__name__)

DEFAULT_STAGE_TIMEOUT_S = 300.0


class StageWorkerError(RuntimeError):
    """worker 任务执行失败（worker 侧异常透传）。"""


class StageWorkerTimeout(StageWorkerError):
    """worker 结果等待超时（进程已被杀掉，下次提交自动重建）。"""


# ---------------------------------------------------------------------------
# worker 侧动作（spawn 子进程内执行；全部模块级函数保证可 pickle）
# ---------------------------------------------------------------------------


def _formula_action(payload: dict[str, Any]) -> dict[str, Any]:
    """公式识别：固定 CPU（官方 DEEPDOC_DEVICE 旋钮），与主进程 GPU 分设备。"""
    os.environ["DEEPDOC_DEVICE"] = "cpu"
    from novamind.engines.document.integrations.deepdoc.parsers.pdf import RAGFlowPdfParser

    parser = RAGFlowPdfParser()
    results, meta = parser._recognize_equation_regions(
        payload["filename"],
        payload["page_layout"],
        zoom_map=payload["zoom_map"],
        enabled=True,
        failure_policy="keep_ocr_text",
    )
    return {"results": results, "meta": meta}


def _artifact_action(payload: dict[str, Any]) -> dict[str, Any]:
    """表格/图 artifact：页渲染 + 单元格 OCR + TSR（GPU）。"""
    from novamind.engines.document.integrations.deepdoc.parsers.pdf import RAGFlowPdfParser

    parser = RAGFlowPdfParser()
    boxes = payload["candidate_boxes"]
    artifacts = parser._extract_artifacts(
        boxes,
        page_images=parser._render_artifact_pages(payload["filename"], boxes, zoom_map=payload["zoom_map"]),
        zoom_map=payload["zoom_map"],
    )
    return {"artifacts": artifacts}


def _noop_action(payload: dict[str, Any]) -> dict[str, Any]:
    """池机制测试动作：原样回显 payload（不加载模型）。"""
    return {"echo": payload}


def _fail_action(payload: dict[str, Any]) -> dict[str, Any]:
    """池机制测试动作：抛异常（验证错误透传）。"""
    raise RuntimeError("intentional failure")


def _crash_action(payload: dict[str, Any]) -> dict[str, Any]:
    """池机制测试动作：os._exit 杀死 worker 进程（验证死亡检测与重建）。"""
    os._exit(1)


def _sleep_action(payload: dict[str, Any]) -> dict[str, Any]:
    """池机制测试动作：睡眠指定秒数（验证超时杀 worker 与重建）。"""
    time.sleep(float(payload.get("sleep_s", 1)))
    return {"echo": payload}


_WORKER_ACTIONS = {
    "formula": _formula_action,
    "artifact": _artifact_action,
    "noop": _noop_action,
    "fail": _fail_action,
    "crash": _crash_action,
    "sleep": _sleep_action,
}


def _worker_loop(stage: str, task_queue: Any, result_queue: Any) -> None:
    """worker 进程主循环：取任务 → 执行 → 回结果；异常打包回传不杀进程。

    启动即把 fd 1/2 重定向到 devnull：CLI 子进程 + subprocess 捕获场景下，
    常驻 worker 继承调用方 stdout/stderr 管道写端且永不退出，父进程
    communicate() 等管道 EOF 永不返回（实测 CLI 测试挂死）。诊断信息走
    result 队列回传，不走 worker 的 stdout/stderr。
    空闲超时：task_queue.get 阻塞等待 600s 无新任务即自杀退出——防主进程
    SIGKILL 后 atexit 未触发导致 worker 变孤儿（实测泄漏 1.97GB/worker）。
    下次提交时池自动重建 worker。"""
    import sys as _sys

    _sys.stdout.flush()
    _sys.stderr.flush()
    devnull_fd = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull_fd, 1)
    os.dup2(devnull_fd, 2)
    os.close(devnull_fd)
    _sys.stdout = open(1, "w", closefd=False)
    _sys.stderr = open(2, "w", closefd=False)

    action = _WORKER_ACTIONS[stage]
    idle_timeout_s = 600.0
    while True:
        try:
            task = task_queue.get(timeout=idle_timeout_s)
        except queue.Empty:
            # 空闲超时自杀：主进程可能已 SIGKILL 退出（atexit 未跑），防止孤儿
            break
        if task is None:
            break
        try:
            data = action(task["payload"])
            result_queue.put({"task_id": task["task_id"], "ok": True, "data": data})
        except Exception as exc:
            result_queue.put(
                {"task_id": task["task_id"], "ok": False, "error": f"{type(exc).__name__}: {exc}"}
            )


# ---------------------------------------------------------------------------
# 主进程侧池
# ---------------------------------------------------------------------------


class StageWorkerPool:
    """两 worker 常驻进程池：submit/result 关联消费，崩溃自动重建。"""

    def __init__(self) -> None:
        self._ctx = mp.get_context("spawn")
        self._lock = threading.Lock()
        self._consume_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._workers: dict[str, dict[str, Any]] = {}
        self._pending: dict[str, str] = {}
        self._buffered: dict[str, dict[str, Any]] = {}
        self._buffer_cap = 32

    def _ensure_worker(self, stage: str) -> dict[str, Any]:
        info = self._workers.get(stage)
        if info is not None and info["proc"].is_alive():
            return info
        if info is not None:
            logger.warning(
                "DeepDoc 阶段 worker 进程死亡，重建（模型将重新加载）",
                stage=stage,
                exitcode=info["proc"].exitcode,
            )
            try:
                info["proc"].join(timeout=1)
            except Exception:
                pass
        task_queue = self._ctx.Queue()
        result_queue = self._ctx.Queue()
        proc = self._ctx.Process(
            target=_worker_loop, args=(stage, task_queue, result_queue), name=f"deepdoc-{stage}-worker", daemon=True
        )
        proc.start()
        info = {"proc": proc, "task_queue": task_queue, "result_queue": result_queue}
        self._workers[stage] = info
        return info

    def submit(self, stage: str, payload: dict[str, Any]) -> str:
        if stage not in _WORKER_ACTIONS:
            raise StageWorkerError(f"unknown stage: {stage}")
        with self._lock:
            info = self._ensure_worker(stage)
            task_id = uuid.uuid4().hex
            self._pending[task_id] = stage
            info["task_queue"].put({"task_id": task_id, "payload": payload})
            return task_id

    def result(self, stage: str, task_id: str, timeout_s: float | None = None) -> Any:
        """阻塞等待指定任务结果；其他任务结果缓存待其消费者取用。"""
        timeout = timeout_s if timeout_s is not None else DEFAULT_STAGE_TIMEOUT_S
        deadline = time.monotonic() + timeout
        with self._consume_locks[stage]:
            buffered = self._buffered.pop(task_id, None)
            if buffered is not None:
                return self._unwrap(buffered)
            info = self._workers.get(stage)
            if info is None:
                raise StageWorkerError(f"no worker for stage {stage}")
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    # 卡死处置：杀掉 worker（下次提交自动重建），调用方回退串行
                    self._kill_worker(stage)
                    raise StageWorkerTimeout(f"stage {stage} task {task_id} timed out after {timeout}s")
                try:
                    msg = info["result_queue"].get(timeout=min(1.0, remaining))
                except queue.Empty:
                    if not info["proc"].is_alive():
                        self._kill_worker(stage)
                        raise StageWorkerError(f"stage {stage} worker died mid-task")
                    continue
                if msg["task_id"] == task_id:
                    self._pending.pop(task_id, None)
                    return self._unwrap(msg)
                # 其他任务的结果（乱序到达）：缓存待其消费者取
                if len(self._buffered) >= self._buffer_cap:
                    self._buffered.clear()
                self._buffered[msg["task_id"]] = msg

    def discard_result(self, task_id: str) -> None:
        """丢弃指定任务的未消费结果（投机路径弃用时防缓存积压）。"""
        self._buffered.pop(task_id, None)
        self._pending.pop(task_id, None)

    @staticmethod
    def _unwrap(msg: dict[str, Any]) -> Any:
        if not msg["ok"]:
            raise StageWorkerError(msg.get("error", "worker task failed"))
        return msg["data"]

    def _kill_worker(self, stage: str) -> None:
        with self._lock:
            info = self._workers.pop(stage, None)
            # 该 worker 上未完成的任务随进程消亡：清簿记，调用方已回退串行
            stale_tasks = [tid for tid, st in self._pending.items() if st == stage]
            for tid in stale_tasks:
                self._pending.pop(tid, None)
        if info is None:
            return
        proc = info["proc"]
        if proc.is_alive():
            proc.kill()
        proc.join(timeout=2)
        logger.warning(
            "DeepDoc 阶段 worker 被终止（超时/死亡），下次提交自动重建",
            stage=stage,
            dropped_tasks=len(stale_tasks),
        )

    def shutdown(self) -> None:
        with self._lock:
            infos = list(self._workers.values())
            self._workers.clear()
        for info in infos:
            try:
                info["task_queue"].put(None)
            except Exception:
                pass
        for info in infos:
            info["proc"].join(timeout=3)
            if info["proc"].is_alive():
                info["proc"].kill()


_POOL: StageWorkerPool | None = None
_POOL_LOCK = threading.Lock()


def get_stage_worker_pool() -> StageWorkerPool:
    """进程级单例访问口（arq/多线程并发解析共享同一池，内部加锁）。"""
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = StageWorkerPool()
            atexit.register(shutdown_stage_worker_pool)
        return _POOL


def shutdown_stage_worker_pool() -> None:
    global _POOL
    with _POOL_LOCK:
        if _POOL is not None:
            _POOL.shutdown()
            _POOL = None
