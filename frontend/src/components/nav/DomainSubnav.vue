<template>
  <nav v-if="items.length" class="domain-subnav" aria-label="域内导航">
    <template v-for="it in items" :key="it.label">
      <span v-if="it.divider" class="sub-divider" />
      <RouterLink
        v-else
        :to="it.to!"
        class="sub-item"
        :class="{ on: it.active, ctx: it.ctx }"
      >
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
 * 随当前域变化：知识库域列 KB 子页（文档/Wiki/任务/配置）；
 * 检索/测评/运营/管理域有页内范围选择器或页签自明，二级条不渲染。
 * 同时承接原 WorkbenchSidebar 的路由同步副作用（空间上下文/最近访问/
 * KB 登记册拉取），供级联选择器与空间切换器的「最近使用」消费。
 */
import { computed, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useSpaceStore } from '@/stores/space'
import { useUserStore } from '@/stores/user'
import { useBreadcrumbStore } from '@/stores/breadcrumb'
import { usePermissionStore } from '@/stores/permission'
import { useOpsNavStore } from '@/stores/opsNav'
import { useMySpaceRole } from '@/composables/useMySpaceRole'

const route = useRoute()
const spaceStore = useSpaceStore()
const userStore = useUserStore()
const crumbStore = useBreadcrumbStore()
const opsNavStore = useOpsNavStore()
const permStore = usePermissionStore()

const routeSpaceId = computed(() => {
  const raw = route.params.id
  const first = Array.isArray(raw) ? raw[0] : raw
  const id = first == null ? NaN : Number(first)
  return Number.isFinite(id) && id > 0 ? id : null
})
const routeKbId = computed(() => {
  // KB 内检索路由把 kbId 放 query（/spaces/:id/search?kbId=x），params/query 都要认
  const raw = (route.params.kbId as string | undefined) ?? (route.query.kbId as string | undefined)
  const first = Array.isArray(raw) ? raw[0] : raw
  const id = first == null ? NaN : Number(first)
  return Number.isFinite(id) && id > 0 ? id : null
})

// 运营域页签按权限渲染：非管理员不渲染（与 SpaceOpsView 壳层门控同口径，
// 共享 useMySpaceRole 会话级缓存，不产生额外请求）
const { isSpaceAdmin } = useMySpaceRole(computed(() => routeSpaceId.value ?? 0))
const canSeeOps = computed(() => permStore.isAdmin || isSpaceAdmin.value)

const KB_NAMES = new Set(['Documents', 'DocumentTasks', 'KbConfig', 'DocumentDetail', 'KbWiki'])
const ADMIN_NAMES = new Set(['ModelConfig', 'ApiKeyManage', 'UserManage', 'RoleManage'])
const OPS_NAMES = new Set(['SpaceOpsInbox', 'SpaceOpsGaps', 'SpaceOpsQueue', 'SpaceOpsHealth'])

const domain = computed<'kb' | 'search' | 'admin' | 'ops' | null>(() => {
  const n = String(route.name || '')
  if (n === 'GlobalSearch' || n === 'Search' || n === 'SearchHome') return 'search'
  if (ADMIN_NAMES.has(n)) return 'admin'
  if (OPS_NAMES.has(n)) return 'ops'
  if (KB_NAMES.has(n) || n === 'KnowledgeBases') return 'kb'
  return null
})

/** 二级条单项目形：divider 项只有 divider 字段，其余字段可选（联合异形会让模板窄化失败） */
interface SubNavItem {
  label?: string
  to?: string
  ctx?: boolean
  active?: boolean
  divider?: boolean
  badge?: string | number
  badgeRed?: boolean
}

const items = computed<SubNavItem[]>(() => {
  const d = domain.value
  if (!d) return []
  const sid = routeSpaceId.value
  const kbid = routeKbId.value
  if (d === 'kb' && sid && kbid) {
    // KB 子页二级条 = 位置锚点 + 页面 tab（GitHub 仓库页范式）：
    // 左端为面包屑链段去掉末段当前页（末段与 active tab 重复）——文档页只剩
    // KB 名锚点（点击回 KB 列表）；文档详情多一个「文档管理」段（带回进入时页码）
    const kbBase = `/home/spaces/${sid}/knowledge-bases`
    const ctxItems = crumbStore.items
      .slice(0, -1)
      .map((c) => ({ label: c.label, to: c.to || kbBase, ctx: true }))
    return [
      ...ctxItems,
      ...(ctxItems.length ? [{ divider: true }] : []),
      { label: '文档列表', to: `${kbBase}/${kbid}/documents`, active: route.name === 'Documents' || route.name === 'DocumentDetail' },
      { label: '任务列表', to: `${kbBase}/${kbid}/tasks`, active: route.name === 'DocumentTasks' },
      { label: 'Wiki', to: `${kbBase}/${kbid}/wiki`, active: route.name === 'KbWiki' },
      { label: '知识库配置', to: `${kbBase}/${kbid}/config`, active: route.name === 'KbConfig' }
    ]
  }
  if (d === 'kb') {
    // KB 列表页本身：页头左上角已有空间下拉，二级条不再重复渲染（items 为空即不挂载）
    return []
  }
  if (d === 'ops' && sid && canSeeOps.value) {
    // 运营域二级条 = 空间锚点 + 四页签（与 KB 域同语法，GitHub 仓库页范式）。
    // 仅空间管理员/平台 admin 渲染——无权限时整条不出现（避免诱导点击后
    // 撞 403）；徽标计数来自 opsNav store，收件箱处置后由页面调 refresh 同步
    const base = `/home/spaces/${sid}/ops`
    const spaceName = spaceStore.currentSpace?.name
    return [
      ...(spaceName
        ? [{ label: spaceName, to: `/home/spaces/${sid}/knowledge-bases`, ctx: true }, { divider: true }]
        : []),
      {
        label: '收件箱',
        to: base,
        active: route.name === 'SpaceOpsInbox',
        badge: opsNavStore.todoTotal || undefined,
        badgeRed: true,
      },
      { label: '搜索洞察', to: `${base}/gaps`, active: route.name === 'SpaceOpsGaps' },
      {
        label: '建议队列',
        to: `${base}/queue`,
        active: route.name === 'SpaceOpsQueue',
        badge: opsNavStore.queueTotal || undefined,
        badgeRed: true,
      },
      { label: '资产健康', to: `${base}/health`, active: route.name === 'SpaceOpsHealth' },
    ]
  }
  if (d === 'search') {
    // 检索域无子页面切换职责：选库走页内「检索范围」选择器，⌘K 快捷键提示在页头
    // 副标题——二级条整条不渲染（用户确认删除）
    return []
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
  return ''
})

/* ===== 路由同步副作用（自 WorkbenchSidebar 平移） ===== */
// 运营域进入/切空间时拉徽标计数（store 内部带同空间去重）；无权限不发请求
watch(
  () => [domain.value === 'ops', routeSpaceId.value, canSeeOps.value] as const,
  ([isOps, sid, allowed]) => {
    if (isOps && sid && allowed) opsNavStore.ensure(sid)
  },
  { immediate: true },
)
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
  /* 首项文字左缘 = 壳层内容左缘 32px（space-8）：bar padding = 32 - 首项水平内边距 */
  --sub-item-pad-x: 11px;
  height: 42px;
  flex: none;
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 0 var(--space-5, 20px);
  padding-left: calc(var(--space-8, 32px) - var(--sub-item-pad-x));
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
  padding: 5px var(--sub-item-pad-x);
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
.sub-item.ctx {
  color: var(--color-text);
  font-weight: 600;
}
.sub-item.ctx.on {
  color: var(--color-primary);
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
  margin: 0 6px;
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
