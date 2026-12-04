/**
 * useActivityPolling 单测：幂等启停 / 终态自动停 / 失败自愈 / 卸载清理 / 超时兜底。
 */
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { effectScope } from 'vue'
import { useActivityPolling } from '../useActivityPolling'

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
})

/** 在 effectScope 中创建轮询（模拟组件 setup 环境，卸载即清理） */
function setup(task: () => Promise<boolean> | boolean, opts?: { intervalMs?: number; maxDurationMs?: number }) {
  const scope = effectScope()
  let api: ReturnType<typeof useActivityPolling>
  scope.run(() => {
    api = useActivityPolling({ task, ...opts })
  })
  return { scope, api: api! }
}

describe('useActivityPolling', () => {
  it('task 返回 false 时自动停止，不再调度', async () => {
    const task = vi.fn().mockResolvedValue(false)
    const { api } = setup(task, { intervalMs: 100 })
    api.start()
    await vi.advanceTimersByTimeAsync(0)
    expect(task).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1000)
    // 终态后不再轮询
    expect(task).toHaveBeenCalledTimes(1)
  })

  it('task 返回 true 时按间隔持续轮询', async () => {
    const task = vi.fn().mockResolvedValue(true)
    const { api } = setup(task, { intervalMs: 100 })
    api.start()
    await vi.advanceTimersByTimeAsync(0)
    expect(task).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(350)
    // 首拍 + 100/200/300 三拍
    expect(task).toHaveBeenCalledTimes(4)
    api.stop()
  })

  it('start 幂等：轮询中重复 start 不叠加 tick', async () => {
    const task = vi.fn().mockResolvedValue(true)
    const { api } = setup(task, { intervalMs: 100 })
    api.start()
    api.start()
    api.start()
    await vi.advanceTimersByTimeAsync(0)
    expect(task).toHaveBeenCalledTimes(1)
    api.stop()
  })

  it('task 抛错不终止轮询（下一拍自愈）', async () => {
    const task = vi.fn().mockRejectedValueOnce(new Error('boom')).mockResolvedValue(false)
    const { api } = setup(task, { intervalMs: 100 })
    api.start()
    await vi.advanceTimersByTimeAsync(0)
    expect(task).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(100)
    expect(task).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(0)
    // 第二拍返回 false → 停
    await vi.advanceTimersByTimeAsync(1000)
    expect(task).toHaveBeenCalledTimes(2)
  })

  it('tick 执行期间调用 stop，完成后不续排', async () => {
    let resolveTask: (v: boolean) => void = () => {}
    const task = vi.fn().mockImplementation(() => new Promise<boolean>((r) => (resolveTask = r)))
    const { api } = setup(task, { intervalMs: 100 })
    api.start()
    api.stop()
    resolveTask(true)
    await vi.advanceTimersByTimeAsync(1000)
    // stop 后即使 task 返回 true 也不继续
    expect(task).toHaveBeenCalledTimes(1)
  })

  it('作用域销毁自动清理', async () => {
    const task = vi.fn().mockResolvedValue(true)
    const { scope, api } = setup(task, { intervalMs: 100 })
    api.start()
    await vi.advanceTimersByTimeAsync(0)
    scope.stop()
    const calls = task.mock.calls.length
    await vi.advanceTimersByTimeAsync(1000)
    expect(task.mock.calls.length).toBe(calls)
  })

  it('maxDurationMs 超时兜底停止', async () => {
    const task = vi.fn().mockResolvedValue(true)
    const { api } = setup(task, { intervalMs: 100, maxDurationMs: 250 })
    api.start()
    await vi.advanceTimersByTimeAsync(0)
    await vi.advanceTimersByTimeAsync(1000)
    const calls = task.mock.calls.length
    await vi.advanceTimersByTimeAsync(1000)
    expect(task.mock.calls.length).toBe(calls)
    expect(calls).toBeLessThanOrEqual(4)
  })
})
