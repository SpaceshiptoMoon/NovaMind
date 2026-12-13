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
        <button v-if="lastResume" type="button" class="resume-row" @click="enterSpace(lastResume.space.id)">
          <span class="resume-label">继续上次</span>
          <span class="resume-name">{{ lastResume.space.name }}</span>
          <span class="resume-arrow">→</span>
        </button>

        <!-- 空间选择：可搜索下拉（空间折叠为一个选择器，不占页面） -->
        <div class="space-select-row">
          <span class="ssr-label">知识空间</span>
          <el-select
            v-model="pickerSpaceId"
            filterable
            clearable
            placeholder="搜索并选择知识空间"
            class="ssr-select"
            @change="onPickerSpaceChange"
          >
            <el-option v-for="sp in spaceOptions" :key="sp.id" :label="sp.name" :value="sp.id">
              <span class="ssr-opt">
                <span class="ssr-opt-av" :style="{ background: avatarColor(sp.name) }">{{ sp.name.charAt(0) }}</span>
                <span class="ssr-opt-nm">{{ sp.name }}</span>
                <span class="ssr-opt-vis">{{ visibilityText(sp.visibility) }}</span>
              </span>
            </el-option>
          </el-select>
        </div>

        <!-- 该空间的知识库卡片平摊（点卡进工作台，⚙ 配置直达） -->
        <div v-if="pickerSpaceId" class="kb-flat">
          <div class="kb-flat-head">
            <span class="kb-flat-title">{{ pickerSpaceName }}</span>
            <span class="kb-flat-sub">{{ pickerKbs.length }} 个知识库</span>
            <button type="button" class="t" @click="enterSpace(pickerSpaceId)">⚙ 空间设置</button>
          </div>
          <div v-loading="kbLoading" class="kb-flat-grid">
            <button
              v-for="kb in pickerKbs"
              :key="kb.id"
              type="button"
              class="pk-kb"
              :title="kb.config?.description || ''"
              @click="enterKb(pickerSpaceId, kb)"
            >
              <span class="pk-dot" :class="kb.status === 1 ? 'is-ok' : 'is-archived'"></span>
              <span class="pk-kbname">{{ kb.name }}</span>
              <span v-if="kb.stats?.document_count" class="pk-kbmeta">{{ kb.stats.document_count }} 文档</span>
              <span class="pk-cfg" title="知识库配置" @click.stop="router.push(`/home/spaces/${pickerSpaceId}/knowledge-bases/${kb.id}/config`)">⚙</span>
            </button>
            <button v-if="!kbLoading && pickerKbs.length === 0" type="button" class="pk-kb new" @click="router.push(`/home/spaces/${pickerSpaceId}/knowledge-bases`)">＋ 新建知识库</button>
          </div>
        </div>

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
 * 知识空间子路由壳：KB 子路由出口 + 选库落地页 + 面包屑发布。
 *
 * 对应路由 /home/spaces（SpaceList）。未选空间时渲染选库落地页——空间折叠为
 * 可搜索下拉，选中后该空间的知识库卡片平摊（点卡进工作台，⚙ 直达配置）；
 * 已选空间时只承载 router-view。面包屑与页头动作经 breadcrumbStore 发布
 * 到全局顶栏渲染。
 */

import { ref, computed, watchEffect, onMounted, onBeforeUnmount, nextTick, watch } from 'vue'
import { markRaw } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Setting } from '@element-plus/icons-vue'

import { useSpaceStore } from '@/stores/space'
import { useUserStore } from '@/stores/user'
import { useBreadcrumbStore } from '@/stores/breadcrumb'
import { knowledgeBaseApi } from '@/api/knowledge'
import type { KnowledgeBase } from '@/api/types'
import EmptyState from '@/components/common/EmptyState.vue'
import SpaceCreateDialog from '@/components/workbench/SpaceCreateDialog.vue'
import { avatarColor } from '@/components/workbench/avatar'

const route = useRoute()
const router = useRouter()
const spaceStore = useSpaceStore()
const userStore = useUserStore()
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
/** 选库下拉所选空间（null = 未选择）；KB 卡片随它加载（fetchCurrentSpaceKbs 共享） */
const pickerSpaceId = ref<number | null>(null)
const spaceOptions = computed(() => spaceStore.spaces)
const pickerSpaceName = computed(
  () => spaceStore.spaces.find((sp) => sp.id === pickerSpaceId.value)?.name || '',
)
const pickerKbs = computed(() => spaceStore.currentSpaceKbs)

/** 下拉选空间 → 拉该空间信息与 KB 登记册（fetchCurrentSpaceKbs 带缓存守卫） */
async function onPickerSpaceChange(spaceId: number) {
  if (spaceId == null) return
  pickerSpaceId.value = spaceId
  await spaceStore.fetchSpace(spaceId)
  await spaceStore.fetchCurrentSpaceKbs(spaceId, { force: true })
}

const spaces = computed(() => spaceStore.spaces)

const lastResume = computed(() => {
  const id = spaceStore.recentSpaceIds(1)[0] ?? null
  const sp = id != null ? spaceStore.spaces.find((x) => x.id === id) || null : null
  return sp ? { space: sp } : null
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

onMounted(async () => {
  // 空间列表：下拉选择器与「继续上次」的数据源（原侧栏的取数职责平移至此）
  if (spaceStore.spaces.length === 0) {
    void spaceStore.fetchSpaces().catch(() => {
      // 失败时下拉显示「选择空间」占位
    })
  }
  // 避免浏览器自动聚焦第一个输入框导致页面上出现闪烁光标
  nextTick(() => {
    if (document.activeElement && document.activeElement !== document.body) {
      ;(document.activeElement as HTMLElement).blur()
    }
  })
  // 预选最近空间：下拉即显其知识库卡片（用户可下拉随时切换）
  const lastId = spaceStore.getLastSpaceId(userStore.getUserIdFromToken())
  if (lastId != null) {
    pickerSpaceId.value = lastId
    kbLoading.value = true
    try {
      await spaceStore.fetchSpace(lastId)
      await spaceStore.fetchCurrentSpaceKbs(lastId)
    } catch {
      // 最近空间已不可达：清回未选态，走通用下拉流程
      pickerSpaceId.value = null
    } finally {
      kbLoading.value = false
    }
  }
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

/* ===== 空间可搜索下拉 ===== */

.space-select-row {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 24px;
}

.ssr-label {
  font-size: 13px;
  color: var(--color-text-secondary);
  flex: none;
}

.ssr-select {
  width: 380px;
}

/* el-option 内容随 popper 传送至 body，但 slot 编译自本组件、携带 scoped 属性，scoped 可命中 */
.ssr-opt {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.ssr-opt-av {
  flex: none;
  width: 24px;
  height: 24px;
  border-radius: 6px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  font-size: 12px;
  font-weight: 600;
}

.ssr-opt-nm {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ssr-opt-vis {
  flex: none;
  font-size: 11.5px;
  color: var(--color-text-faint);
}

/* ===== 知识库卡片平摊区 ===== */

.kb-flat {
  margin-top: 4px;
}

.kb-flat-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--color-border-light);
  margin-bottom: 14px;
}

.kb-flat-title {
  font-size: 15px;
  font-weight: 700;
  color: var(--color-text);
}

.kb-flat-sub {
  font-size: 12px;
  color: var(--color-text-faint);
  flex: 1;
}

.kb-flat-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 12px;
}

.pk-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: none;
}

.pk-dot.is-ok {
  background: var(--color-success, #1a7f4b);
}

.pk-dot.is-archived {
  background: var(--color-border);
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
  color: var(--color-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pk-kbmeta {
  flex: none;
  font-size: 11.5px;
  color: var(--color-text-faint);
  font-variant-numeric: tabular-nums;
}

.pk-cfg {
  flex: none;
  font-size: 12px;
  color: var(--color-text-faint);
  border-radius: 6px;
  padding: 2px 6px;
  cursor: pointer;
  transition: color var(--transition-fast), background var(--transition-fast);
}

.pk-cfg:hover {
  color: var(--color-primary);
  background: var(--color-primary-muted);
}

.none-state {
  margin-top: 8vh;
}

</style>
