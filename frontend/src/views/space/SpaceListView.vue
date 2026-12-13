<template>
  <div class="space-list-view">

    <!-- 主内容区 -->
    <main class="main-content">
      <!-- 面包屑（含空间首页的「空间设置」动作）已全部上移全局顶栏
           （breadcrumbStore → AppHeader），本壳只留子路由出口 -->

      <!-- 子路由内容：key 含 kbId——同空间两个 KB 直跳（侧栏登记册）时强制重挂载，
           否则组件实例被复用、onMounted 拉取不重跑，右侧内容停在旧库 -->
      <div v-if="selectedSpaceId" class="content-body">
        <router-view
          :key="`${route.params.id || ''}-${route.params.kbId || (route.query.kbId as string) || ''}-${kbRefreshKey}`"
        />
      </div>

      <!-- 未选择空间时的选库落地页：空间卡片即第一选择入口（不再指向已移除的侧栏） -->
      <div v-if="!selectedSpaceId" class="space-picker">
        <div class="picker-head">
          <div>
            <h2 class="picker-title">选择知识空间与知识库</h2>
            <p class="picker-sub">知识库 / 检索 / 知识运营 都作用于选中的知识库</p>
          </div>
          <button type="button" class="t t-pri" @click="openCreate">＋ 新建空间</button>
        </div>

        <!-- 继续上次：最近空间的首个知识库，一键回工作台 -->
        <button v-if="lastResume" type="button" class="resume-row" @click="enterKb(lastResume.space.id, lastResume.kb)">
          <span class="resume-label">继续上次</span>
          <span class="resume-name">{{ lastResume.space.name }} › {{ lastResume.kb.name }}</span>
          <span class="resume-arrow">→</span>
        </button>

        <div class="picker-toolbar">
          <div class="picker-search"><input v-model="searchKw" placeholder="搜索空间或知识库名称" /></div>
          <button type="button" class="pk-all-toggle" @click="toggleAllGroups">
            {{ allGroupsOpen ? '全部收起' : '全部展开' }}
          </button>
        </div>

        <div v-if="kbLoading" class="pk-loading">正在加载知识库…</div>

        <template v-else>
          <section
            v-for="g in filteredGroups"
            :key="g.space.id"
            class="pk-group"
            :class="{ 'is-open': isGroupOpen(g) }"
          >
            <div class="pk-group-head" @click="toggleGroup(g.space.id)">
              <span class="card-avatar" :style="{ background: avatarColor(g.space.name) }">{{ g.space.name.charAt(0) }}</span>
              <span class="pk-gname">{{ g.space.name }}</span>
              <span class="pk-gmeta">{{ visibilityText(g.space.visibility) }} · {{ g.kbs.length }} 个知识库</span>
              <span class="gapfill"></span>
              <button type="button" class="t" title="空间设置" @click.stop="router.push(`/home/spaces/${g.space.id}/settings`)">⚙ 空间设置</button>
              <button type="button" class="t" title="进入该空间新建知识库" @click.stop="enterSpace(g.space.id)">＋ 新建知识库</button>
              <span class="pk-chev">▾</span>
            </div>
            <div v-show="isGroupOpen(g)" class="pk-kbs">
              <button
                v-for="kb in g.kbs"
                :key="kb.id"
                type="button"
                class="pk-kb"
                :title="kb.config?.description || ''"
                @click="enterKb(g.space.id, kb)"
              >
                <span class="pk-dot" :class="kb.status === 1 ? 'is-ok' : 'is-archived'"></span>
                <span class="pk-kbname">{{ kb.name }}</span>
                <span v-if="kb.document_count" class="pk-kbmeta">{{ kb.document_count }} 文档</span>
                <span class="pk-cfg" title="知识库配置" @click.stop="router.push(`/home/spaces/${g.space.id}/knowledge-bases/${kb.id}/config`)">⚙</span>
              </button>
              <button v-if="g.kbs.length === 0" type="button" class="pk-kb new" @click="enterSpace(g.space.id)">＋ 新建知识库</button>
            </div>
          </section>
          <div v-if="filteredGroups.length === 0" class="pk-nomatch">没有匹配的空间或知识库</div>
        </template>

        <div v-if="spaces.length === 0" class="none-state">
          <EmptyState
            variant="default"
            headline="还没有知识空间"
            description="新建一个知识空间，再在其中创建知识库，开始管理文档"
          >
            <button type="button" class="t t-pri" style="margin-top: 12px" @click="openCreate">
              ＋ 新建第一个空间
            </button>
          </EmptyState>
        </div>
      </div>
    </main>

    <SpaceCreateDialog v-model:visible="createVisible" />
  </div>
</template>

<script setup lang="ts">
/**
 * 知识空间子路由壳（纯壳）：KB 子路由出口 + 面包屑发布。
 *
 * 对应路由 /home/spaces（SpaceList）。空间选择/创建/管理已上提全局侧栏
 * （WorkbenchSidebar），面包屑与页头动作（空间设置）经 breadcrumbStore
 * 发布到全局顶栏渲染——本壳只承载 router-view 与欢迎空态。
 */

import { ref, computed, watchEffect, onMounted, onBeforeUnmount, nextTick, watch } from 'vue'
import { markRaw } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Setting } from '@element-plus/icons-vue'

import { useSpaceStore } from '@/stores/space'
import { useBreadcrumbStore } from '@/stores/breadcrumb'
import { knowledgeBaseApi } from '@/api/knowledge'
import EmptyState from '@/components/common/EmptyState.vue'
import SpaceCreateDialog from '@/components/workbench/SpaceCreateDialog.vue'
import { avatarColor } from '@/components/workbench/avatar'

const route = useRoute()
const router = useRouter()
const spaceStore = useSpaceStore()
const breadcrumbStore = useBreadcrumbStore()

const selectedSpaceId = ref<number | null>(null)
const kbRefreshKey = ref(0)

// ===== 选库落地页：空间（分组）× 知识库（卡片）同屏，一次点击进工作台 =====
const createVisible = ref(false)
function openCreate() {
  createVisible.value = true
}
function enterSpace(spaceId: number) {
  void router.push(`/home/spaces/${spaceId}/knowledge-bases`)
}
function enterKb(spaceId: number, kb: KnowledgeBase) {
  void router.push(`/home/spaces/${spaceId}/knowledge-bases/${kb.id}/documents`)
}
function visibilityText(v?: number): string {
  if (v === undefined) return '未知'
  return ({ 0: '私有', 1: '团队', 2: '公开' } as Record<number, string>)[v] || '未知'
}

const kbLoading = ref(false)
const kbGroups = ref<Array<{ space: Space; kbs: KnowledgeBase[] }>>([])
const searchKw = ref('')
/** 展开的空间 id 集合：默认只展开最近使用的组，其余收起（可手动展开/全部展开） */
const expandedSpaceIds = ref<Set<number>>(new Set())
const searchActive = computed(() => searchKw.value.trim().length > 0)

function isGroupOpen(g: { space: Space; kbs: KnowledgeBase[] }): boolean {
  // 搜索时命中组强制展开，便于直接点选
  if (searchActive.value) return true
  return expandedSpaceIds.value.has(g.space.id)
}

function toggleGroup(spaceId: number) {
  const next = new Set(expandedSpaceIds.value)
  if (next.has(spaceId)) next.delete(spaceId)
  else next.add(spaceId)
  expandedSpaceIds.value = next
}

const allGroupsOpen = computed(() => {
  const groups = filteredGroups.value
  return groups.length > 0 && groups.every((g) => expandedSpaceIds.value.has(g.space.id))
})

function toggleAllGroups() {
  if (allGroupsOpen.value) expandedSpaceIds.value = new Set()
  else expandedSpaceIds.value = new Set(filteredGroups.value.map((g) => g.space.id))
}

function statusDotClass(kb: KnowledgeBase): string {
  // 状态点：绿=活跃可工作，灰=已归档（仅注册语义，不做假数字）
  return kb.status === 1 ? 'is-ok' : 'is-archived'
}

function docCount(kb: KnowledgeBase): number | null {
  const n = kb.stats?.document_count
  return typeof n === 'number' ? n : null
}

const spaces = computed(() => spaceStore.spaces)

/** 进落地页即拉全量：每个空间的活跃 KB（并行，进组排序最近优先） */
async function loadLanding() {
  if (spaceStore.spaces.length === 0) {
    try {
      await spaceStore.fetchSpaces()
    } catch {
      return
    }
  }
  kbLoading.value = true
  try {
    const order = spaceStore.recentSpaceIds(999)
    const list = [...spaceStore.spaces].sort((a, b) => {
      const ia = order.indexOf(a.id)
      const ib = order.indexOf(b.id)
      if (ia !== -1 && ib !== -1) return ia - ib
      if (ia !== -1) return -1
      if (ib !== -1) return 1
      return a.name.localeCompare(b.name, 'zh')
    })
    const groups = await Promise.all(
      list.map(async (sp) => {
        try {
          const data = await knowledgeBaseApi.getKnowledgeBases(sp.id, { status: 1 })
          return { space: sp, kbs: data.items || [] }
        } catch {
          return { space: sp, kbs: [] as KnowledgeBase[] }
        }
      }),
    )
    kbGroups.value = groups
    // 默认展开最近使用的组（列表首位）；用户手动展开过的组保持不变
    if (expandedSpaceIds.value.size === 0 && groups[0]) {
      expandedSpaceIds.value = new Set([groups[0].space.id])
    }
  } finally {
    kbLoading.value = false
  }
}

// 回到落地页（选中空间被清空）即刷新文档数等数据
watch(selectedSpaceId, (v) => {
  if (!v) void loadLanding()
}, { immediate: true })

/** 搜索：空间名命中显全组；否则组内按 KB 名过滤 */
const filteredGroups = computed(() => {
  const kw = searchKw.value.trim().toLowerCase()
  if (!kw) return kbGroups.value
  return kbGroups.value
    .map((g) => {
      const spaceHit = g.space.name.toLowerCase().includes(kw)
      const kbs = spaceHit ? g.kbs : g.kbs.filter((k) => k.name.toLowerCase().includes(kw))
      return { space: g.space, kbs, spaceHit }
    })
    .filter((g) => g.spaceHit || g.kbs.length > 0)
})

/** 继续上次：最近空间的首个知识库 */
const lastResume = computed(() => {
  const g = kbGroups.value[0]
  if (!g || g.kbs.length === 0) return null
  return { space: g.space, kb: g.kbs[0] }
})

// === 空间选择（侧栏列表） ===

// === 知识库上下文 ===

// 是否处于空间首页（KB 列表）——决定显示完整空间栏还是极简返回栏
const isSpaceHome = computed(() => !selectedSpaceId.value || route.name === 'KnowledgeBases')

// 子页面极简返回栏的返回目标（按路由名精确判定，不依赖 activeTab 字符串匹配）。
// 规则统一：空间级页面返回 KB 列表；KB 级页面返回 KB 列表；文档详情返回文档列表
const navBack = computed<{ label: string; to: string } | null>(() => {
  const sid = selectedSpaceId.value
  if (!sid) return null
  const kbIdParam =
    (route.params.kbId as string | undefined) ?? (route.query.kbId as string | undefined)
  const kbBase = `/home/spaces/${sid}/knowledge-bases`
  const docBase = kbIdParam ? `${kbBase}/${kbIdParam}/documents` : ''
  const name = route.name
  if (name === 'DocumentDetail') {
    // 从文档详情返回时，带上进入详情时的页码（详情页通过 query.fromPage 透传），
    // 让列表页恢复到进入时的页，而不是第 1 页。
    const fromPage = route.query.fromPage
    const pageSuffix = fromPage ? `?page=${fromPage}` : ''
    return kbIdParam
      ? { label: '返回文档管理', to: `${docBase}${pageSuffix}` }
      : { label: '返回知识库', to: kbBase }
  }
  // 其余全部子页面（文档管理/任务列表/知识检索/评估/配置向导/空间设置）统一返回 KB 列表
  return { label: '返回知识库', to: kbBase }
})

// 面包屑发布到全局顶栏（store 桥接）：所有空间页面统一上移——
// 空间首页链路短（仅空间名段）+ 附「空间设置」动作；子页面带返回目标。
// isSpaceHome / 链路 / 返回目标任一变化即整体覆盖
watchEffect(() => {
  if (!selectedSpaceId.value) {
    breadcrumbStore.clear()
    return
  }
  const isHome = isSpaceHome.value
  breadcrumbStore.set(
    crumbItems.value,
    isHome ? null : navBack.value,
    isHome
      ? {
          label: '空间设置',
          to: `/home/spaces/${selectedSpaceId.value}/settings`,
          icon: markRaw(Setting),
        }
      : null,
  )
})

// 离开空间壳时清空顶栏面包屑，避免其他页面残留上一页的链路
onBeforeUnmount(() => breadcrumbStore.clear())

// 分段面包屑链（顶栏切换器已承载空间名，链路自 KB 级起）：
// KB 子页面「KB 实体名 → 功能名」，空间级子页「功能名」；空间首页为空
// （仅余「空间设置」动作）——链路长度随层级走，头部不虚占
const crumbItems = computed(() => {
  const items: Array<{ label: string; to?: string }> = []
  const sid = selectedSpaceId.value
  if (!sid) return items

  const kbIdParam =
    (route.params.kbId as string | undefined) ?? (route.query.kbId as string | undefined)
  const kbBase = `/home/spaces/${sid}/knowledge-bases`

  // KB 级页面：KB 实体段（真实名；映射未命中时异步拉取后自动更新）
  if (kbIdParam) {
    const kbIdNum = Number(kbIdParam)
    items.push({
      label: kbNameMap.value[kbIdNum] || currentKbName.value || '知识库',
      to: kbBase,
    })
  }

  if (route.name === 'Documents') items.push({ label: '文档管理' })
  if (route.name === 'DocumentDetail') {
    // 末段带 to 即可点（BreadcrumbNav 约定）；从详情返回文档列表时恢复进入时的页码
    const fromPage = route.query.fromPage
    items.push({
      label: '文档管理',
      to: `${kbBase}/${kbIdParam}/documents${fromPage ? `?page=${fromPage}` : ''}`,
    })
  }
  if (route.name === 'Search') items.push({ label: '知识检索' })
  if (route.name === 'SpaceSettings') items.push({ label: '空间设置' })
  if (route.name === 'KbEvaluation') items.push({ label: '评估' })
  if (route.name === 'DocumentTasks') items.push({ label: '任务列表' })
  if (route.name === 'KbConfig') items.push({ label: '配置向导' })
  if (route.name === 'KbWiki') items.push({ label: 'Wiki' })

  // 知识运营区四子页：共用「知识运营」段（可点回区首）+ 当前页名段
  const opsPageNames: Record<string, string> = {
    SpaceOpsOverview: '工作台',
    SpaceOpsGaps: '缺口与失败',
    SpaceOpsQueue: '待办队列',
    SpaceOpsHealth: '资产健康',
  }
  const opsPage = opsPageNames[String(route.name)]
  if (opsPage) {
    items.push({ label: '知识运营', to: `/home/spaces/${sid}/ops` })
    items.push({ label: opsPage })
  }

  return items
})

// KB 名映射（直跳子页面时异步拉取；DocumentView/KbConfigView 自行取名不受影响）
const kbNameMap = ref<Record<number, string>>({})
const currentKbName = ref('')

async function ensureKbName(kbId: number, sid: number) {
  if (kbNameMap.value[kbId]) return
  try {
    const kb = await knowledgeBaseApi.getKnowledgeBase(sid, kbId)
    kbNameMap.value = { ...kbNameMap.value, [kbId]: kb.name }
  } catch {
    // 拉取失败保留兜底文案
  }
}

watch(
  () => [route.params.kbId, route.params.id] as const,
  async ([kbId, id]) => {
    // 空间 id 必须取路由真实值：级联切库时 selectedSpaceId 尚未跟上，
    // 用它会拼出「旧空间 id + 新 kb id」的 404 请求并误弹报错
    if (kbId && id) {
      ensureKbName(Number(kbId), Number(id))
    }
  },
  { immediate: true },
)

// === 路由同步 ===

/** 跟随 :id 参数同步选中空间；空间不存在时区分「无 KB 直跳 KB 列表」与「回空间列表」。 */
watch(
  () => route.params.id,
  async (id) => {
    if (!id) {
      selectedSpaceId.value = null
      spaceStore.clearCurrentSpace()
      return
    }

    const nextSpaceId = Number(id)
    selectedSpaceId.value = nextSpaceId

    try {
      await spaceStore.fetchSpace(nextSpaceId)
    } catch {
      const exists = spaceStore.spaces.some((space) => space.id === nextSpaceId)
      selectedSpaceId.value = null
      spaceStore.clearCurrentSpace()

      if (route.params.id === id) {
        await router.replace(
          exists ? `/home/spaces/${nextSpaceId}/knowledge-bases` : '/home/spaces',
        )
      }
    }
  },
  { immediate: true },
)

// 路由切换时主动释放焦点，避免页面上残留闪烁光标
watch(
  () => route.fullPath,
  () => {
    nextTick(() => {
      if (document.activeElement && document.activeElement !== document.body) {
        ;(document.activeElement as HTMLElement).blur()
      }
    })
  },
)

// === 初始化 ===
// 空间列表拉取与「未带 :id 跳第一个空间」均已上提：前者归 WorkbenchSidebar，
// 后者归 /home 路由守卫（直达最近空间）。

onMounted(() => {
  // 避免浏览器自动聚焦第一个输入框导致页面上出现闪烁光标
  nextTick(() => {
    if (document.activeElement && document.activeElement !== document.body) {
      ;(document.activeElement as HTMLElement).blur()
    }
  })
})
</script>

<style scoped>
.space-list-view {
  display: flex;
  height: 100%;
}

/* ===== Main Content ===== */

.main-content {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  overflow-y: auto;
  background: var(--color-bg);
}

.content-body {
  flex: 1;
  padding: var(--space-6) var(--space-8);
  overflow-y: auto;
}

/* 窄视口：内容区留白收紧，给双侧栏让位 */
@media (max-width: 1100px) {
  .content-body {
    padding: var(--space-4) var(--space-3);
  }
}

.space-picker {
  width: 100%;
  max-width: 860px;
  margin: 0 auto;
  padding-top: 4vh;
}

.picker-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--space-4);
  margin-bottom: 20px;
}

.picker-title {
  font-size: 19px;
  font-weight: 700;
  color: var(--color-text);
}

.picker-sub {
  margin-top: 4px;
  font-size: 13px;
  color: var(--color-text-secondary);
}

.resume-row {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  border: 1px solid var(--color-primary);
  background: var(--color-primary-subtle, #e8f1f8);
  border-radius: 10px;
  padding: 11px 16px;
  margin-bottom: 20px;
  cursor: pointer;
  font-size: 13.5px;
  transition: box-shadow var(--transition-base);
}

.resume-row:hover {
  box-shadow: 0 3px 12px rgba(32, 97, 143, 0.16);
}

.resume-label {
  font-size: 12px;
  color: var(--color-text-secondary);
}

.resume-name {
  font-weight: 700;
  color: var(--primary-ink, var(--color-primary));
}

.resume-arrow {
  margin-left: auto;
  color: var(--color-primary);
}

.picker-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 20px;
}

.picker-toolbar .pk-all-toggle {
  border: 1px solid var(--color-border);
  background: var(--color-bg-card);
  border-radius: 8px;
  padding: 6px 12px;
  font-size: 12px;
  color: var(--color-text-secondary);
  cursor: pointer;
}

.picker-toolbar .pk-all-toggle:hover {
  color: var(--color-primary);
  border-color: var(--color-primary);
}

.picker-search {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 9px;
  border: 1px solid var(--color-border);
  background: var(--color-bg-card);
  border-radius: 10px;
  padding: 8px 14px;
  color: var(--color-text-faint);
}

.picker-search input {
  flex: 1;
  border: none;
  outline: none;
  background: none;
  color: var(--color-text);
  font-size: 13.5px;
}

.pk-group {
  margin-bottom: 6px;
  border: 1px solid var(--line2);
  border-radius: 12px;
  background: var(--color-bg-card);
  overflow: hidden;
}

.pk-group.is-open {
  border-color: var(--color-border);
}

.pk-group-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 14px;
  cursor: pointer;
  user-select: none;
  transition: background var(--transition-fast);
}

.pk-group-head:hover {
  background: var(--color-primary-muted);
}

.pk-chev {
  margin-left: 2px;
  color: var(--color-text-faint);
  font-size: 11px;
  transition: transform var(--transition-fast);
}

.pk-group.is-open .pk-chev {
  transform: rotate(180deg);
}

.pk-kbs {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 10px;
  padding: 4px 12px 14px;
}

.pk-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: none;
}

.pk-dot.is-ok {
  background: var(--ok-color, #1a7f4b);
}

.pk-dot.is-archived {
  background: var(--color-border);
}

.pk-loading,
.pk-nomatch {
  padding: 40px 0;
  text-align: center;
  color: var(--color-text-secondary);
  font-size: 13px;
}

.pk-group {
  margin-bottom: 26px;
}

.pk-group-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line2);
  margin-bottom: 12px;
}

.pk-gname {
  font-size: 15px;
  font-weight: 700;
  color: var(--ink);
}

.pk-gmeta {
  font-size: 12px;
  color: var(--ink3);
}

.gapfill {
  flex: 1;
}

.pk-kbs {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 12px;
}

.pk-kb {
  display: flex;
  align-items: center;
  gap: 10px;
  border: 1px solid var(--color-border);
  background: var(--color-bg-card);
  border-radius: 11px;
  padding: 12px 15px;
  cursor: pointer;
  text-align: left;
  transition: border-color var(--transition-fast), box-shadow var(--transition-base), transform var(--transition-fast);
  min-width: 0;
}

.pk-kb:hover {
  border-color: var(--color-primary);
  box-shadow: 0 4px 14px rgba(32, 97, 143, 0.13);
  transform: translateY(-1px);
}

.pk-kb.new {
  border-style: dashed;
  color: var(--color-text-secondary);
  justify-content: center;
}

.pk-kb.new:hover {
  color: var(--color-primary);
}

.pk-kbname {
  flex: 1;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pk-kbmeta {
  font-size: 11.5px;
  color: var(--ink3);
  flex: none;
  font-variant-numeric: tabular-nums;
}

.pk-cfg {
  flex: none;
  font-size: 12px;
  color: var(--ink3);
  border-radius: 6px;
  padding: 2px 6px;
  cursor: pointer;
  transition: color var(--transition-fast), background var(--transition-fast);
}

.pk-cfg:hover {
  color: var(--primary);
  background: var(--primary-muted);
}

.none-state {
  margin-top: 8vh;
}

/* ===== Dialog shared ===== */

</style>
