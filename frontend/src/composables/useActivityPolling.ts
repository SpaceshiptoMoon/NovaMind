/**
 * 活跃任务轮询 composable：有活跃任务时定时拉取，到终态自动停止。
 *
 * 统一此前 5 份手写轮询（文档列表/批次任务/评测进度/wiki ingest/叙事合成）的
 * 共同语义：幂等启停、组件卸载自动清理、tick 递归调度（慢请求不重入）、
 * 单次失败不终止（下一轮自愈）。可选 maxDurationMs 兜底后端终态丢失。
 */
import { onScopeDispose } from 'vue'

export interface ActivityPollingOptions {
  /** 单次轮询动作：返回 true 表示仍有活跃任务需继续轮询，false 终止 */
  task: () => Promise<boolean> | boolean
  /** 轮询间隔（毫秒），默认 5000 */
  intervalMs?: number
  /** 总时长上限（毫秒），超时自动停止；不传则不设限 */
  maxDurationMs?: number
}

export function useActivityPolling(options: ActivityPollingOptions) {
  const { task, intervalMs = 5000, maxDurationMs } = options
  // running 与 timer 分离：stop() 发生在 tick 执行中时，in-flight 完成后不得续排
  let running = false
  let timer: ReturnType<typeof setTimeout> | null = null
  let deadline = 0

  function stop(): void {
    running = false
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  async function tick(): Promise<void> {
    let keep = false
    try {
      keep = await task()
    } catch {
      // 单次失败不终止轮询（数据源是事实源，下一轮自愈）；连续失败场景由
      // maxDurationMs（如设）兜底，此处不弹错——请求错误已由拦截器统一提示
      keep = true
    }
    if (!running) return
    if (!keep || (maxDurationMs != null && Date.now() > deadline)) {
      running = false
      timer = null
      return
    }
    timer = setTimeout(tick, intervalMs)
  }

  /** 启动轮询（幂等，已在轮询中不重复启动）；启动即执行首个 tick */
  function start(): void {
    if (running) return
    running = true
    deadline = maxDurationMs ? Date.now() + maxDurationMs : 0
    void tick()
  }

  // 组件卸载/作用域销毁自动清理，调用方无需再写 onUnmounted(stop)
  onScopeDispose(stop)

  return { start, stop }
}
