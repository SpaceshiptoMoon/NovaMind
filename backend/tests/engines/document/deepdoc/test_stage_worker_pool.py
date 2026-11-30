"""阶段级常驻 worker 进程池的池机制回归（不依赖模型：noop/fail/crash 动作）。

覆盖：noop 往返、错误透传、乱序结果关联缓存、worker 崩溃检测与重建。
"""
from __future__ import annotations

import pytest

from novamind.engines.document.integrations.deepdoc.stage_worker_pool import (
    StageWorkerError,
    StageWorkerPool,
    StageWorkerTimeout,
)

pytestmark = pytest.mark.unit


@pytest.fixture()
def pool():
    pool = StageWorkerPool()
    yield pool
    pool.shutdown()


def test_noop_roundtrip(pool):
    """submit → result 关联往返：payload 原样回显。"""
    task_id = pool.submit("noop", {"k": 1, "s": "x"})
    data = pool.result("noop", task_id, timeout_s=30)
    assert data == {"echo": {"k": 1, "s": "x"}}


def test_two_tasks_out_of_order_consumption(pool):
    """乱序消费：先等 B 的结果再取 A，关联缓存不串任务。"""
    id_a = pool.submit("noop", {"k": "A"})
    id_b = pool.submit("noop", {"k": "B"})
    data_b = pool.result("noop", id_b, timeout_s=30)
    data_a = pool.result("noop", id_a, timeout_s=30)
    assert data_a["echo"]["k"] == "A"
    assert data_b["echo"]["k"] == "B"


def test_fail_action_error_propagates(pool):
    """worker 侧异常打包透传为主进程可捕获异常（调用方据此回退串行）。"""
    task_id = pool.submit("fail", {})
    with pytest.raises(StageWorkerError, match="intentional failure"):
        pool.result("fail", task_id, timeout_s=30)


def test_crash_action_detected_and_worker_rebuilt(pool):
    """worker 进程被 os._exit 杀死 → 死亡检测上抛；下次提交自动重建成功。"""
    task_id = pool.submit("crash", {})
    with pytest.raises((StageWorkerError, StageWorkerTimeout)):
        pool.result("crash", task_id, timeout_s=30)
    # 崩溃后池自愈：重建的 worker 可正常服务
    task_id = pool.submit("noop", {"k": "after-crash"})
    data = pool.result("noop", task_id, timeout_s=60)
    assert data["echo"]["k"] == "after-crash"


def test_timeout_kills_worker_and_raises(pool):
    """结果等待超时 → 杀 worker + 上抛超时异常（调用方回退串行）；池自愈后可再服务。"""
    import time

    task_id = pool.submit("sleep", {"sleep_s": 5})
    t0 = time.monotonic()
    with pytest.raises(StageWorkerTimeout):
        pool.result("sleep", task_id, timeout_s=1.0)
    assert time.monotonic() - t0 < 4, "超时应在 1s 预算附近触发，而非等满睡眠"
    # worker 已被杀：自愈重建后正常服务（旧 sleep 任务随旧进程/旧队列消亡）
    task_id = pool.submit("noop", {"after": "crash"})
    data = pool.result("noop", task_id, timeout_s=60)
    assert data["echo"] == {"after": "crash"}
