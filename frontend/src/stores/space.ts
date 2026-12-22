/**
 * 空间（workspace/space）store
 *
 * 管理空间列表与详情的读取/创建/删除、当前空间选择、
 * 当前空间 KB 登记册与最近空间持久化。
 * 消费方：WorkbenchSidebar、SpaceListView、SpaceSettingsView、SpaceJoinView、BreadcrumbNav。
 */
import { ref } from 'vue'
import { defineStore } from 'pinia'
import { spaceApi } from '@/api/space'
import { knowledgeBaseApi } from '@/api/knowledge'
import type { KnowledgeBase, Space, SpaceConfig } from '@/api/types'

/**
 * 服务端响应补丁：剔除空间配置中遗留的 space_type 字段。
 * space_type 已下放为 KB 级配置，旧数据可能仍带该字段，展示前统一清除。
 */
function patchSpace(space: Space): Space {
  // space_type is now a KB-level config, not a space-level config.
  // Remove any stale space_type from space config if present.
  if (space.config && 'space_type' in space.config) {
    delete (space.config as Record<string, unknown>).space_type
  }
  return space
}

export const useSpaceStore = defineStore('space', () => {
  const spaces = ref<Space[]>([])
  const currentSpace = ref<Space | null>(null)
  // 公开空间目录（/spaces/public；供切换器「公开空间」分组消费——
  // 公开语义的曝光面：登录用户可读可检索，但不在成员列表里）
  const publicSpaces = ref<Space[]>([])

  // fetchSpace 同 id 去重（侧栏与 SpaceListView 壳双 watch 路由 :id）
  const spaceFetchingId = ref<number | null>(null)
  const spaceFetchInFlight = ref<Promise<Space | null> | null>(null)

  // 当前空间的活跃 KB 登记册（全局侧栏消费；归档库不入册）
  const currentSpaceKbs = ref<KnowledgeBase[]>([])
  const kbLoading = ref(false)

  /** 拉取我的空间列表（分页） */
  async function fetchSpaces(params?: { skip?: number; limit?: number }) {
    const data = await spaceApi.getSpaces(params)
    spaces.value = (data.items || []).map(patchSpace)
    return spaces.value
  }

  /**
   * 拉取公开空间目录（分页），剔除我已加入的空间——
   * 已加入的公开空间已在 spaces 列表，目录只展示「可进入但未加入」的。
   */
  async function fetchPublicSpaces(params?: { skip?: number; limit?: number }) {
    const data = await spaceApi.getPublicSpaces(params)
    const memberIds = new Set(spaces.value.map((s) => s.id))
    publicSpaces.value = (data.items || []).filter((s) => !memberIds.has(s.id))
    return publicSpaces.value
  }

  async function fetchSpace(spaceId: number) {
    // 同 id 去重：侧栏与 SpaceListView 壳都 watch 路由 :id，避免双请求
    if (currentSpace.value?.id === spaceId) return currentSpace.value
    if (spaceFetchingId.value === spaceId) return spaceFetchInFlight.value
    spaceFetchingId.value = spaceId
    spaceFetchInFlight.value = (async () => {
      try {
        const space = await spaceApi.getSpace(spaceId)
        currentSpace.value = patchSpace(space)
        return currentSpace.value
      } finally {
        spaceFetchingId.value = null
      }
    })()
    return spaceFetchInFlight.value
  }

  async function createSpace(data: { name: string; visibility?: number; config?: SpaceConfig }) {
    const newSpace = patchSpace(await spaceApi.createSpace(data))
    spaces.value.unshift(newSpace)
    return newSpace
  }

  /**
   * 更新空间并回写本地列表与选中态。
   * 视图直连 spaceApi 会让侧栏切换器/面包屑停留在旧名（fetchSpace 同 id
   * 去重使陈旧 currentSpace 粘住）——改名类更新必须走本 action。
   */
  async function updateSpace(spaceId: number, data: { name?: string; visibility?: number; config?: SpaceConfig }) {
    const updated = patchSpace(await spaceApi.updateSpace(spaceId, data))
    const idx = spaces.value.findIndex((s) => s.id === spaceId)
    if (idx >= 0) spaces.value.splice(idx, 1, updated)
    if (currentSpace.value?.id === spaceId) currentSpace.value = updated
    return updated
  }

  /** 删除空间；若删的是当前空间，清空选中态 */
  async function deleteSpace(spaceId: number) {
    await spaceApi.deleteSpace(spaceId)
    spaces.value = spaces.value.filter((s) => s.id !== spaceId)
    if (currentSpace.value?.id === spaceId) {
      currentSpace.value = null
    }
    forgetRecentSpace(spaceId)
  }

  function clearCurrentSpace() {
    currentSpace.value = null
  }

  /** 拉取当前空间的活跃知识库登记册（侧栏导航用；归档库不入册）。
   *  静默通道：非成员 404 是预期业务态（catch → 空登记册兜底），不走全局 toast。 */
  async function fetchCurrentSpaceKbs(spaceId: number, { force = false } = {}) {
    if (!force && currentSpaceKbs.value[0]?.space_id === spaceId) return currentSpaceKbs.value
    kbLoading.value = true
    try {
      const data = await knowledgeBaseApi.getKnowledgeBasesQuiet(spaceId, { status: 1 })
      currentSpaceKbs.value = (data.items || []).filter(
        (kb): kb is KnowledgeBase => kb && typeof kb.id !== 'undefined',
      )
      return currentSpaceKbs.value
    } catch {
      currentSpaceKbs.value = []
      return currentSpaceKbs.value
    } finally {
      kbLoading.value = false
    }
  }

  /** 删除/归档 KB 后清空登记册缓存，下一次 fetchCurrentSpaceKbs 重拉 */
  function invalidateCurrentSpaceKbs() {
    currentSpaceKbs.value = []
  }

  // ===== 最近空间持久化（首页直达 + 切换器「最近使用」数据源） =====

  const LAST_SPACE_PREFIX = 'novamind:last-space:'
  const RECENT_SPACES_KEY = 'novamind:recent-spaces'

  function readRecentSpaces(): Record<number, number> {
    try {
      const raw = localStorage.getItem(RECENT_SPACES_KEY)
      const parsed = raw ? (JSON.parse(raw) as Record<string, number>) : {}
      const out: Record<number, number> = {}
      for (const [k, v] of Object.entries(parsed)) {
        const id = Number(k)
        if (Number.isFinite(id) && typeof v === 'number') out[id] = v
      }
      return out
    } catch {
      return {}
    }
  }

  // localStorage 的响应式镜像：localStorage 本身不具备响应性，消费方
  // （切换器「最近使用」computed）必须依赖这份 ref 才会在访问记录变化时
  // 重新计算，否则列表在会话内停留在旧顺序
  const recentSpacesMap = ref<Record<number, number>>(readRecentSpaces())

  /** 写回持久层并同步响应式镜像（存储失败静默，镜像仍更新保会话内一致） */
  function persistRecentSpaces(recent: Record<number, number>) {
    try {
      localStorage.setItem(RECENT_SPACES_KEY, JSON.stringify(recent))
    } catch {
      /* 隐私模式等存储失败静默 */
    }
    recentSpacesMap.value = recent
  }

  /** 记录空间访问：写最近时间戳与「最近空间」指针（按用户隔离） */
  function touchSpaceAccess(spaceId: number, userId: number | null) {
    if (userId != null) {
      try {
        localStorage.setItem(`${LAST_SPACE_PREFIX}${userId}`, String(spaceId))
      } catch {
        /* 隐私模式等存储失败静默 */
      }
    }
    const recent = readRecentSpaces()
    recent[spaceId] = Date.now()
    persistRecentSpaces(recent)
  }

  /** 读某用户的最近空间（无记录或存储不可用返回 null） */
  function getLastSpaceId(userId: number): number | null {
    const raw = localStorage.getItem(`${LAST_SPACE_PREFIX}${userId}`)
    const id = raw == null ? NaN : Number(raw)
    return Number.isFinite(id) && id > 0 ? id : null
  }

  /** 最近访问的 n 个空间（切换器「最近使用」组；含当前空间；读响应式镜像） */
  function recentSpaceIds(n: number): number[] {
    return Object.entries(recentSpacesMap.value)
      .sort((a, b) => b[1] - a[1])
      .slice(0, n)
      .map(([id]) => Number(id))
  }

  /** 清理某空间的最近访问记录（删除空间时调用，防幽灵条目累积） */
  function forgetRecentSpace(spaceId: number) {
    if (recentSpacesMap.value[spaceId] == null) return
    const recent = { ...recentSpacesMap.value }
    delete recent[spaceId]
    persistRecentSpaces(recent)
  }

  return {
    spaces,
    publicSpaces,
    currentSpace,
    currentSpaceKbs,
    kbLoading,
    fetchSpaces,
    fetchPublicSpaces,
    fetchSpace,
    fetchCurrentSpaceKbs,
    invalidateCurrentSpaceKbs,
    touchSpaceAccess,
    getLastSpaceId,
    recentSpaceIds,
    createSpace,
    updateSpace,
    deleteSpace,
    clearCurrentSpace,
  }
})
