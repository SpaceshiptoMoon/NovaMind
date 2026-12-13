<template>
  <nav v-if="items.length" class="domain-subnav" aria-label="域内导航">
    <template v-for="it in items" :key="it.label">
      <span v-if="it.divider" class="sub-divider" />
      <RouterLink v-else :to="it.to" class="sub-item" :class="{ on: it.active }">
        {{ it.label }}
        <span v-if="it.badge" class="cnt" :class="{ red: it.badgeRed }">{{ it.badge }}</span>
      </RouterLink>
    </template>
    <div class="gapfill" />
    <span v-if="hint" class="sub-hint">{{ hint }}</span>
  </nav>
</template>

<script setup lang="ts">
/**
 * 域内二级横向导航条（F 方向：取代常驻左侧栏）。
 *
 * 随当前域变化：知识库域列 KB 子页（文档/Wiki/本库检索/评测/任务/配置）；
 * 运营域列五模块；检索/管理域列各自入口；列表页与用户级页面不渲染本条。
 * 同时承接原 WorkbenchSidebar 的路由同步副作用（空间上下文/最近访问/
 * KB 登记册拉取），供级联选择器与空间切换器的「最近使用」消费。
 */
import { computed, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useSpaceStore } from '@/stores/space'
import { useUserStore } from '@/stores/user'

const route = useRoute()
const spaceStore = useSpaceStore()
const userStore = useUserStore()

const routeSpaceId = computed(() => {
  const raw = route.params.id
  const first = Array.isArray(raw) ? raw[0] : raw
  const id = first == null ? NaN : Number(first)
  return Number.isFinite(id) && id > 0 ? id : null
})
const routeKbId = computed(() => {
  const raw = route.params.kbId
  const first = Array.isArray(raw) ? raw[0] : raw
  const id = first == null ? NaN : Number(first)
  return Number.isFinite(id) && id > 0 ? id : null
})

const KB_NAMES = new Set(['Documents', 'DocumentTasks', 'KbConfig', 'DocumentDetail'])
const OPS_NAMES = new Set(['SpaceOpsInbox', 'SpaceOpsGaps', 'SpaceOpsQueue', 'SpaceOpsHealth', 'KbEvaluation'])
const ADMIN_NAMES = new Set(['ModelConfig', 'ApiKeyManage', 'UserManage', 'RoleManage'])

const domain = computed<'kb' | 'ops' | 'search' | 'admin' | null>(() => {
  const n = String(route.name || '')
  if (n === 'GlobalSearch' || n === 'Search') return 'search'
  if (OPS_NAMES.has(n)) return 'ops'
  if (ADMIN_NAMES.has(n)) return 'admin'
  if (KB_NAMES.has(n) || n === 'KnowledgeBases') return 'kb'
  return null
})

const kbName = computed(() => spaceStore.currentSpaceKbs.find((k) => k.id === routeKbId.value)?.name || '')

const items = computed(() => {
  const d = domain.value
  if (!d) return []
  const sid = routeSpaceId.value
  const kbid = routeKbId.value
  if (d === 'kb' && sid && kbid) {
    // 知识库域 = 配置与维护：文档/任务/解析配置 + 空间设置。
    // 使用类入口不在此：检索在「检索」域，效果评估在「知识运营」域。
    const base = `/home/spaces/${sid}/knowledge-bases/${kbid}`
    return [
      { label: '文档列表', to: `${base}/documents`, active: route.name === 'Documents' || route.name === 'DocumentDetail' },
      { label: '任务列表', to: `${base}/tasks`, active: route.name === 'DocumentTasks' },
      { label: '解析配置', to: `${base}/config`, active: route.name === 'KbConfig' },
      { label: '空间设置', to: `/home/spaces/${sid}/settings`, active: route.name === 'SpaceSettings' }
    ]
  }
  if (d === 'kb') {
    return [{ label: '知识库列表 —— 从下方选择或新建知识库；⌘/Ctrl+K 全局快找', to: '/home/spaces', active: true }]
  }
  if (d === 'ops' && sid) {
    const base = `/home/spaces/${sid}/ops`
    const evalItems = kbid
      ? [{ label: '效果评估', to: `/home/spaces/${sid}/knowledge-bases/${kbid}/evaluation`, active: route.name === 'KbEvaluation' }]
      : []
    return [
      { label: '统一待办', to: base, active: route.name === 'SpaceOpsInbox' },
      { label: '缺口治理', to: `${base}/gaps`, active: route.name === 'SpaceOpsGaps' },
      { label: '建议队列', to: `${base}/queue`, active: route.name === 'SpaceOpsQueue' },
      { label: '健康报告', to: `${base}/health`, active: route.name === 'SpaceOpsHealth' },
      ...evalItems
    ]
  }
  if (d === 'search') {
    return [
      { label: kbid && sid ? `本库检索 · ${kbName.value}` : '跨空间检索', to: kbid && sid ? `/home/spaces/${sid}/search` : '/home/search', active: true },
      { label: '⌘/Ctrl+K 全局快找', to: '/home/search', active: route.name === 'GlobalSearch', divider: false }
    ]
  }
  if (d === 'admin') {
    return [
      { label: '模型管理', to: '/home/settings/models', active: route.name === 'ModelConfig' },
      { label: 'API 密钥', to: '/home/settings/api-keys', active: route.name === 'ApiKeyManage' },
      { label: '用户管理', to: '/home/admin/users', active: route.name === 'UserManage' },
      { label: '角色与权限', to: '/home/admin/roles', active: route.name === 'RoleManage' }
    ]
  }
  return []
})

const hint = computed(() => {
  if (domain.value === 'search') return '⌘/Ctrl+K 全局快找 · 面板底部可转深度检索'
  if (domain.value === 'kb' && routeKbId.value) return kbName.value ? `当前知识库：${kbName.value}` : ''
  return ''
})

/* ===== 路由同步副作用（自 WorkbenchSidebar 平移） ===== */
watch(
  routeSpaceId,
  async (spaceId) => {
    if (spaceId) {
      const uid = userStore.getUserIdFromToken()
      spaceStore.touchSpaceAccess(spaceId, uid)
      try {
        await spaceStore.fetchSpace(spaceId)
        await spaceStore.fetchCurrentSpaceKbs(spaceId)
      } catch {
        // 空间不存在/无权限：页面级兜底接管
      }
      return
    }
    if (!spaceStore.currentSpace) {
      const uid = userStore.getUserIdFromToken()
      const lastId = uid != null ? spaceStore.getLastSpaceId(uid) : null
      const fallback = lastId ?? spaceStore.spaces[0]?.id ?? null
      if (!fallback) return
      if (!spaceStore.spaces.length) {
        try {
          await spaceStore.fetchSpaces()
        } catch {
          return
        }
      }
      try {
        await spaceStore.fetchSpace(fallback)
        await spaceStore.fetchCurrentSpaceKbs(fallback)
      } catch {
        // 最近空间已不可达：保持「选择空间」占位
      }
    }
  },
  { immediate: true },
)

onMounted(() => {
  if (!spaceStore.spaces.length) {
    void spaceStore.fetchSpaces().catch(() => {
      // 切换器显示「选择空间」占位
    })
  }
})
</script>

<style scoped>
.domain-subnav {
  height: 42px;
  flex: none;
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 0 var(--space-5, 20px);
  border-bottom: 1px solid var(--color-border-light);
  background: var(--color-bg-card);
  overflow-x: auto;
}
.domain-subnav::-webkit-scrollbar {
  height: 0;
}
.sub-item {
  border: none;
  background: none;
  font-size: 13px;
  padding: 5px 13px;
  border-radius: 8px;
  color: var(--color-text-secondary);
  cursor: pointer;
  white-space: nowrap;
  text-decoration: none;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  transition: color var(--transition-fast), background var(--transition-fast);
}
.sub-item:hover {
  color: var(--color-text);
  background: var(--color-bg-hover);
}
.sub-item.on {
  color: var(--color-primary);
  background: var(--color-primary-muted);
  font-weight: 600;
}
.cnt {
  font-size: 11px;
  color: var(--color-text-faint);
  font-variant-numeric: tabular-nums;
}
.cnt.red {
  color: var(--color-danger, #c2372f);
}
.sub-divider {
  width: 1px;
  height: 18px;
  background: var(--color-border);
  margin: 0 4px;
  flex: none;
}
.gapfill {
  flex: 1;
}
.sub-hint {
  font-size: 12px;
  color: var(--color-text-faint);
  white-space: nowrap;
}
</style>
