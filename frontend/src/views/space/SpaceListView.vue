<template>
  <div class="space-list-view">

    <!-- 主内容区 -->
    <main class="main-content">

      <!-- 子路由内容：key 含 kbId——同空间两个 KB 直跳（侧栏登记册）时强制重挂载，
           否则组件实例被复用、onMounted 拉取不重跑，右侧内容停在旧库 -->
      <div v-if="selectedSpaceId" class="content-body">
        <!-- 页面面包屑（原顶栏 crumb-nav 下放）：返回键 + 实体名链段 + 当前段。
             KB 列表页 items 与 back 皆空；KB 四子页的锚点已并入二级条左端，
             不再单独渲染（避免位置信息出现两遍） -->
        <div v-if="showPageCrumb" class="page-crumb">
          <BreadcrumbNav
            :items="breadcrumbStore.items"
            :back-label="breadcrumbStore.back?.label"
            @back="breadcrumbStore.back && router.push(breadcrumbStore.back.to)"
            @navigate="(to: string) => router.push(to)"
          />
        </div>
        <router-view
          :key="`${route.params.id || ''}-${route.params.kbId || (route.query.kbId as string) || ''}-${kbRefreshKey}`"
        />
      </div>

      <!-- /home/spaces 无 :id 时直达 KB 列表页（重定向见脚本，选库入口已并入
           KB 页头左上角空间下拉）；仅零空间空态在此落地 -->
      <div v-if="!selectedSpaceId" class="space-picker">
        <div v-if="initialLoading" class="boot-state">加载中…</div>
        <div v-else-if="spaces.length === 0" class="none-state">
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
 * 知识空间子路由壳：KB 子路由出口 + 面包屑发布 + 零空间空态。
 *
 * 对应路由 /home/spaces（SpaceList）。无 :id 时不再有独立选库落地页——直接重定向
 * 到最近（或首个）空间的 KB 列表页，选库入口是 KB 页头左上角的空间下拉；仅当
 * 账号零空间时在此落空态引导创建。面包屑与页头动作经 breadcrumbStore 发布到
 * 全局顶栏渲染。
 */

import { ref, computed, watchEffect, onMounted, onBeforeUnmount, nextTick, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { useSpaceStore } from '@/stores/space'
import { useUserStore } from '@/stores/user'
import { useBreadcrumbStore } from '@/stores/breadcrumb'
import { knowledgeBaseApi } from '@/api/knowledge'
import EmptyState from '@/components/common/EmptyState.vue'
import SpaceCreateDialog from '@/components/workbench/SpaceCreateDialog.vue'
import BreadcrumbNav from '@/components/common/BreadcrumbNav.vue'

const route = useRoute()
const router = useRouter()
const spaceStore = useSpaceStore()
const userStore = useUserStore()
const breadcrumbStore = useBreadcrumbStore()

const selectedSpaceId = ref<number | null>(null)
const kbRefreshKey = ref(0)

// ===== 零空间空态与自动重定向 =====
const createVisible = ref(false)
function openCreate() {
  createVisible.value = true
}

const spaces = computed(() => spaceStore.spaces)
const initialLoading = ref(true)

// /home/spaces 无 :id 时直达 KB 列表页：优先最近访问空间（需仍在可访问列表内），
// 否则首个空间。KB 页头左上角的空间下拉承接后续切换
watchEffect(() => {
  if (selectedSpaceId.value || route.params.id) return
  if (initialLoading.value || !spaces.value.length) return
  const uid = userStore.getUserIdFromToken()
  const lastId = uid != null ? spaceStore.getLastSpaceId(uid) : null
  const target =
    lastId != null && spaces.value.some((s) => s.id === lastId) ? lastId : spaces.value[0]!.id
  void router.replace(`/home/spaces/${target}/knowledge-bases`)
})

// === 空间选择（侧栏列表） ===

// === 知识库上下文 ===

// 是否处于空间首页（KB 列表）——决定显示完整空间栏还是极简返回栏
const isSpaceHome = computed(() => !selectedSpaceId.value || route.name === 'KnowledgeBases')

// KB 四子页（文档/详情/任务/配置）的位置锚点已并入 DomainSubnav 左端；
// 运营五页同理——二级条 ctx「空间名（空间范围）」+ 模块 tab 已承载位置与切换，
// 独立面包屑条只剩孤立返回键（走查 P2 实测观感）。条只服务设置/评估/Wiki 等页面
const KB_SUBNAV_NAMES = new Set(['Documents', 'DocumentDetail', 'DocumentTasks', 'KbConfig', 'KbWiki'])
const OPS_SUBNAV_NAMES = new Set([
  'SpaceOpsInbox', 'SpaceOpsGaps', 'SpaceOpsQueue', 'SpaceOpsHealth',
])
// 检索页（无论有无 kbId）不渲染面包屑条：检索页定位为独立工具页，
// 选库走页内范围选择器、返回走顶栏「知识库」tab——面包屑只剩孤立键与
// 单段文字，无信息量（用户确认整块删除）
const isSearchPage = computed(() => route.name === 'Search')
const EVAL_SUBNAV_NAMES = new Set(['KbEvaluation'])
const showPageCrumb = computed(
  () =>
    (breadcrumbStore.items.length > 0 || !!breadcrumbStore.back) &&
    !KB_SUBNAV_NAMES.has(String(route.name || '')) &&
    !OPS_SUBNAV_NAMES.has(String(route.name || '')) &&
    !EVAL_SUBNAV_NAMES.has(String(route.name || '')) &&
    !isSearchPage.value,
)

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

// 面包屑发布到全局顶栏（store 桥接）：子页面带返回目标；空间首页（KB 列表页）
// 链路与动作皆空——「空间设置」入口在 KB 页头空间切换器旁，不上顶栏
watchEffect(() => {
  if (!selectedSpaceId.value) {
    breadcrumbStore.clear()
    return
  }
  const isHome = isSpaceHome.value
  breadcrumbStore.set(
    crumbItems.value,
    isHome ? null : navBack.value,
    null,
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
// 空间列表拉取与「未带 :id 跳第一个空间」均已上提：前者归 DomainSubnav 的路由
// 同步副作用（原 WorkbenchSidebar 职责平移），后者归 /home 路由守卫（直达最近空间）。

onMounted(async () => {
  // 空间列表：重定向目标与零空间空态的数据源
  if (spaceStore.spaces.length === 0) {
    try {
      await spaceStore.fetchSpaces()
    } catch {
      // 失败时停留空态（可重试/新建）
    }
  }
  initialLoading.value = false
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

/* 页面面包屑条：内容区顶部、页头卡之上，导航件不占卡片 */
.page-crumb {
  margin-bottom: var(--space-3);
}

.space-picker {
  width: 100%;
  max-width: 860px;
  margin: 0 auto;
  padding-top: 4vh;
}

/* /home/spaces 直达重定向前的瞬时加载态（正常一闪而过） */
.boot-state {
  padding: 60px 0;
  text-align: center;
  font-size: 13px;
  color: var(--color-text-secondary);
}

.none-state {
  margin-top: 8vh;
}

</style>
