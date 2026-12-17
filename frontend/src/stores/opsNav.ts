/**
 * 知识运营区导航徽标 store
 *
 * 运营域二级导航（DomainSubnav ops 域）的计数来源：按空间缓存统一待办
 * 总数与建议队列量（badge-counts + todos 并发一次取），处置动作后由页面
 * 调 refresh() 同步——导航徽标与页内计数同源，避免两处数字对不上。
 * 消费方：DomainSubnav（徽标渲染）、SpaceOpsInboxView（处置后刷新）。
 */
import { ref } from 'vue'
import { defineStore } from 'pinia'
import { spaceStatsApi } from '@/api/knowledge'

export const useOpsNavStore = defineStore('opsNav', () => {
  /** 当前已缓存计数对应的空间 ID（-1 = 尚未拉取） */
  const spaceId = ref(-1)
  /** 统一待办总数（收件箱徽标） */
  const todoTotal = ref(0)
  /** 建议队列量 = 开放建议 + 到期复审（建议队列徽标） */
  const queueTotal = ref(0)
  const loading = ref(false)

  /** 请求序号：只有最新一次响应可落盘，切空间/连续刷新的过期响应直接丢弃 */
  let seq = 0

  /** 拉取指定空间的徽标计数；同空间已缓存且不在加载中则跳过 */
  function ensure(sid: number): void {
    if (sid <= 0) return
    if (spaceId.value === sid && !loading.value) return
    void refresh(sid)
  }

  /** 强制重拉（处置动作后 / 首次进入）；失败静默（徽标保持旧值） */
  async function refresh(sid: number): Promise<void> {
    if (sid <= 0) return
    const mine = ++seq
    loading.value = true
    try {
      const [badgeR, todosR] = await Promise.allSettled([
        spaceStatsApi.getBadgeCounts(sid),
        spaceStatsApi.getOpsTodos(sid),
      ])
      if (mine !== seq) return
      spaceId.value = sid
      if (todosR.status === 'fulfilled') todoTotal.value = todosR.value.total ?? 0
      if (badgeR.status === 'fulfilled') {
        queueTotal.value =
          (badgeR.value.open_suggestions ?? 0) + (badgeR.value.due_reviews ?? 0)
      }
    } finally {
      if (mine === seq) loading.value = false
    }
  }

  return { spaceId, todoTotal, queueTotal, loading, ensure, refresh }
})
