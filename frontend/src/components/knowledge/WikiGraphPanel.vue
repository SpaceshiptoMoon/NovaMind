<template>
  <div class="wiki-graph-panel">
    <div class="graph-canvas-holder" :class="holderClass">
      <canvas
        ref="canvasRef"
        class="graph-canvas"
        @mousemove="onCanvasMove"
        @mousedown="onCanvasDown"
        @dblclick="onCanvasDblClick"
        @wheel="onCanvasWheel"
      ></canvas>

      <!-- 搜索：标题/slug/别名匹配，实时高亮 + 下拉 + Enter 直达 -->
      <div v-if="graph" class="search-box">
        <span class="search-icon">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            stroke-width="2.4" stroke-linecap="round">
            <circle cx="11" cy="11" r="7" /><path d="M20 20l-4.2-4.2" />
          </svg>
        </span>
        <input
          ref="searchInputRef"
          v-model="searchQuery"
          class="search-input"
          type="text"
          placeholder="搜索页面标题 / 别名…"
          autocomplete="off"
          @focus="searchFocused = true"
          @blur="searchFocused = false"
          @keydown="onSearchKeydown"
        />
        <span v-if="searchQuery" class="q-count">{{ matchNodes.length }}/{{ graphNodes.length }}</span>
        <span v-if="searchQuery" class="q-clear" role="button" aria-label="清空搜索" @click="clearSearch">✕</span>
        <div v-if="searchQuery && searchFocused" class="q-results">
          <template v-if="resultList.length">
            <div
              v-for="(item, idx) in resultList"
              :key="item.slug"
              class="q-item"
              :class="{ active: idx === qActive }"
              @mousedown.prevent="jumpToNode(item)"
            >
              <i class="q-dot" :style="{ background: typeColor(item.page_type) }" />
              <span class="q-title">{{ item.title }}</span>
              <span class="q-kind">{{ TYPE_LABELS[item.page_type] ?? item.page_type }}</span>
            </div>
            <div v-if="matchNodes.length > resultList.length" class="q-more">
              +{{ matchNodes.length - resultList.length }} 个更多匹配，继续输入缩小范围
            </div>
          </template>
          <div v-else class="q-empty">没有匹配的页面</div>
        </div>
      </div>

      <!-- 图例即筛选：点击开关类型层，隐藏类型从绘制/命中/搜索中整体剔除；
           on 态实心辉光点，off 态空心描边点 + 弱化文字，玻璃底衬保证密集画布上可读 -->
      <div v-if="graph" class="graph-legend">
        <span
          v-for="t in typeChips"
          :key="t.key"
          class="lg-chip"
          :class="{ off: visibleTypes[t.key] === false }"
          @click="toggleType(t.key)"
        >
          <i
            :style="visibleTypes[t.key] === false
              ? { border: `1.6px solid ${t.color}` }
              : { background: t.color, boxShadow: `0 0 6px ${t.color}` }"
          />{{ t.label }}
          <span class="lg-count">{{ t.count }}</span>
        </span>
        <span
          v-if="orphanCount > 0"
          class="lg-chip lg-orphan"
          :class="{ off: !showOrphans }"
          role="button"
          @click="toggleOrphans"
        >
          <i class="orphan-dot" />孤儿页
          <span class="lg-count">{{ orphanCount }}</span>
        </span>
        <span v-if="anyTypeOff" class="lg-reset" role="button" @click="resetTypes">重置</span>
      </div>

      <!-- 截断/邻域状态条：概览截断时提供加载全部，ego 邻域提供返回全图 -->
      <div v-if="graph && (centerSlug || overviewStatus)" class="graph-status">
        <template v-if="centerSlug">
          <span class="st-text">邻域视图</span>
          <span class="st-act" role="button" @click="backToOverview">返回全图</span>
        </template>
        <template v-else-if="overviewStatus">
          <span class="st-text">已显示 {{ overviewStatus.returned }}/{{ overviewStatus.total }}</span>
          <span
            v-if="overviewStatus.canLoadAll"
            class="st-act"
            :class="{ busy: loadingAll }"
            role="button"
            @click="loadFullGraph"
          >
            {{ loadingAll ? '加载中…' : '加载全部' }}
          </span>
        </template>
      </div>

      <!-- 悬停预览卡：速览层，pointer-events 关闭（点击落到画布节点上） -->
      <div ref="previewRef" class="preview-card" v-show="preview.visible">
        <span class="chip" :style="{ color: preview.color, borderColor: preview.color }">
          {{ preview.typeLabel }}
        </span>
        <h3>{{ preview.title }}</h3>
        <p>{{ preview.summary }}</p>
        <div class="foot">
          <span>互链 <b>{{ preview.linkCount }}</b> 页</span>
          <span class="open">点击节点读全文 →</span>
        </div>
      </div>

      <!-- 阅读抽屉：点击节点后页内展开全文（D1 交互），不跳离图谱 -->
      <aside class="graph-drawer" :class="{ open: drawerOpen }" aria-label="Wiki 页面阅读抽屉">
        <div class="dh">
          <span v-if="drawerPage" class="chip" :style="{ color: drawerColor, borderColor: drawerColor }">
            {{ TYPE_LABELS[drawerPage.page_type] ?? drawerPage.page_type }}
          </span>
          <h3>{{ drawerTitle }}</h3>
          <div class="dmeta">{{ drawerMeta }}</div>
          <el-button class="open-browse" size="small" text type="primary" @click="openInKnowledge">
            在知识模式打开 →
          </el-button>
          <span class="close" role="button" aria-label="关闭抽屉" @click="closeDrawer">✕</span>
        </div>
        <div class="dbody">
          <div v-if="drawerLoading" class="dloading">
            <el-icon class="is-loading"><Loading /></el-icon>
          </div>
          <template v-else-if="drawerPage">
            <div v-if="drawerPage.summary" class="dsum">{{ drawerPage.summary }}</div>
            <!-- 正文：[[slug|title]] 预处理为站内链接后渲染，点击代理跳对应节点 -->
            <!-- eslint-disable-next-line vue/no-v-html -- 产物经 renderMarkdown 消毒（utils/markdown.ts 安全契约）；基线豁免，禁止新增裸点位 -->
            <div class="dcontent markdown-body" v-html="drawerHtml" @click="onDrawerContentClick" />
            <div class="pb-cap">互链页面 · {{ drawerPage.out_links.length + drawerPage.in_links.length }}</div>
            <template v-if="drawerPage.out_links.length">
              <div class="pb-subcap">引用了（出链 {{ drawerPage.out_links.length }}）</div>
              <div class="pb-rels">
                <a
                  v-for="slug in drawerPage.out_links"
                  :key="`out-${slug}`"
                  class="pb-chip"
                  role="button"
                  @click.stop="jumpToSlug(slug)"
                >{{ slugTitle(slug) }}</a>
              </div>
            </template>
            <template v-if="drawerPage.in_links.length">
              <div class="pb-subcap">被引用（入链 {{ drawerPage.in_links.length }}）</div>
              <div class="pb-rels">
                <a
                  v-for="slug in drawerPage.in_links"
                  :key="`in-${slug}`"
                  class="pb-chip is-in"
                  role="button"
                  @click.stop="jumpToSlug(slug)"
                >{{ slugTitle(slug) }}</a>
              </div>
            </template>
            <span
              v-if="!drawerPage.out_links.length && !drawerPage.in_links.length"
              class="pb-empty"
            >暂无互链页面</span>
            <div class="pb-cap">来源溯源 · {{ drawerSources.length }} 个文档</div>
            <div v-for="srcDoc in drawerSources" :key="srcDoc.id" class="pb-src-row">
              <el-icon class="pb-src-icon"><Document /></el-icon>
              <RouterLink
                :to="`/home/spaces/${spaceId}/documents/${srcDoc.id}?kbId=${kbId}`"
                class="pb-src-link"
              >{{ srcDoc.label }}</RouterLink>
            </div>
            <div v-if="!drawerSources.length" class="pb-empty">暂无来源引用</div>
          </template>
        </div>
      </aside>

      <div class="graph-overlay graph-empty">
        <el-empty description="暂无图数据" />
      </div>
      <div class="graph-overlay graph-loading">
        <el-icon class="is-loading"><Loading /></el-icon>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * Wiki 图谱面板（D1 深空发光风格，自绘 canvas 力导向）
 *
 * 物理仿真在 utils/wikiGraphPhysics（纯函数，可单测）；本组件负责渲染、
 * 交互与数据编排。视觉语言：辉光盘节点、发丝边、悬停邻域聚光、
 * 悬停预览卡、点击右侧抽屉读全文、搜索实时高亮、图例筛选类型层。
 * 主题切换经 useTheme 联动：画布色板随 CSS 变量重读，数据与布局不动。
 *
 * 对外契约与 echarts 版一致：props spaceId/kbId/initialCenter，
 * emit select(slug)（改由抽屉「在浏览页打开」触发），expose reload()。
 * 行为变更：单击节点从「上抛 select 切页」改为「页内抽屉读全文」。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { Document, Loading } from '@element-plus/icons-vue'
import { wikiApi } from '@/api/knowledge'
import { useTheme } from '@/composables/useTheme'
import { renderMarkdown } from '@/utils/markdown'
import {
  approach,
  matchQuery,
  nodeRadius,
  pickLabelSlugs,
  stepSimulation,
  type PhysLink,
  type PhysNode,
} from '@/utils/wikiGraphPhysics'
import type { WikiGraphResponse, WikiGraphNode, WikiPage, WikiPageListItem } from '@/api/types'

const props = defineProps<{
  spaceId: number
  kbId: number
  initialCenter?: string
}>()

const emit = defineEmits<{ select: [slug: string] }>()

const TYPE_LABELS: Record<string, string> = {
  entity: '实体',
  concept: '概念',
  summary: '摘要',
  synthesis: '综合',
  comparison: '对比',
}

// 类型 → base.css 语义色（与浏览页类型徽章同一色系，light/dark 成对）
const TYPE_COLOR_VARS: Record<string, string> = {
  entity: '--color-primary',
  concept: '--color-success',
  summary: '--color-warning',
  synthesis: '--color-danger',
  comparison: '--color-info',
}

const { theme } = useTheme()

function cssVar(name: string, fallback: string): string {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return value || fallback
}

/** 抽屉/标签垫底的玻璃面参数：light/dark 各一组（辉光强度也随主题变化） */
const GLASS = {
  light: {
    halo: 'rgba(240, 243, 250, 0.9)',
    glowAlpha: '78',
  },
  dark: {
    halo: 'rgba(7, 10, 24, 0.85)',
    glowAlpha: 'b3',
  },
} as const

// ============ 图数据与状态 ============

const centerSlug = ref(props.initialCenter ?? '')
const graph = ref<WikiGraphResponse | null>(null)
const loading = ref(false)

/** 全量页面轻量列表：ego 中心下拉 + 预览卡摘要 + 搜索别名的数据源 */
const allPages = ref<WikiPageListItem[]>([])
const nodesLoading = ref(true)

/** 仿真节点（slug → PhysNode），重建图数据时按 slug 继承旧坐标（布局记忆） */
let physNodes: PhysNode[] = []
let physLinks: PhysLink[] = []
let alpha = 0

const visibleTypes = reactive<Record<string, boolean>>({
  entity: true,
  concept: true,
  summary: true,
  synthesis: true,
  comparison: true,
})

/** 孤儿页显隐开关：概览按连通度排序，零互链页垫底被截断不可见；全量加载后成片出现，可一键显隐 */
const showOrphans = ref(true)
/** 全量加载进行中：按钮转 busy，防重复触发 */
const loadingAll = ref(false)

// 焦点态链：双击聚焦 > 固定（抽屉） > 悬停，取第一个非空者作聚光中心
const hoverSlug = ref('')
const pinSlug = ref('')
const focusSlug = ref('')

const searchQuery = ref('')
const searchFocused = ref(false)
const qActive = ref(0)

// 抽屉：slug + 页面详情缓存（会话级，避免反复拉全文）
const drawerOpen = ref(false)
const drawerSlug = ref('')
const drawerLoading = ref(false)
const drawerPage = ref<WikiPage | null>(null)
const drawerHtml = ref('')
const pageCache = new Map<string, WikiPage>()

/** 画布容器状态类：加载/空态覆盖层 + 暗色主题（星云晕与辉光强度切换） */
const holderClass = computed(() => ({
  'is-loading': loading.value,
  'is-empty': !graph.value && !loading.value,
  'is-dark': theme.value === 'dark',
}))

// ============ 派生数据 ============

const graphNodes = computed(() => graph.value?.nodes ?? [])

/** slug → 标题（图节点优先，回退全量列表，再回退 slug 本身） */
const titleMap = computed(() => {
  const map = new Map<string, string>()
  for (const p of allPages.value) map.set(p.slug, p.title)
  for (const n of graphNodes.value) map.set(n.slug, n.title)
  return map
})

function slugTitle(slug: string): string {
  return titleMap.value.get(slug) ?? slug
}

const aliasMap = computed(() => {
  const map = new Map<string, string[]>()
  for (const p of allPages.value) map.set(p.slug, p.aliases ?? [])
  return map
})

const summaryMap = computed(() => {
  const map = new Map<string, string>()
  for (const p of allPages.value) map.set(p.slug, p.summary ?? '')
  return map
})

/** 搜索命中：可见类型内按标题/slug/别名匹配，按连接数降序 */
const matchNodes = computed(() => {
  const q = searchQuery.value
  if (!q) return []
  return graphNodes.value
    .filter(
      (n) =>
        !isFiltered(n) &&
        matchQuery({ ...n, aliases: aliasMap.value.get(n.slug) }, q),
    )
    .sort((a, b) => b.link_count - a.link_count)
})
const resultList = computed(() => matchNodes.value.slice(0, 8))
const matchSet = computed(() => new Set(matchNodes.value.map((n) => n.slug)))

const typeChips = computed(() => {
  void paletteVersion.value // 色板非响应式，主题切换靠版本号驱动图例重算
  return Object.keys(TYPE_COLOR_VARS).map((key) => ({
    key,
    label: TYPE_LABELS[key] ?? key,
    color: typeColor(key),
    count: graphNodes.value.filter((n) => n.page_type === key).length,
  }))
})
const anyTypeOff = computed(() => Object.values(visibleTypes).some((v) => v === false))

/** 孤儿页计数：当前图数据里零互链的页面（截断概览下恒为 0，chip 自动隐藏） */
const orphanCount = computed(() => graphNodes.value.filter((n) => n.link_count === 0).length)

/** 概览截断态：还有页面未进图。已达图谱单次拉取上限（后端 query 校验 limit ≤ 500）时仅提示不加按钮 */
const GRAPH_LIMIT_MAX = 500
const overviewStatus = computed(() => {
  const meta = graph.value?.meta
  if (!meta || meta.mode !== 'overview') return null
  if (!meta.truncated) return null
  return { returned: meta.returned, total: meta.total, canLoadAll: meta.returned < GRAPH_LIMIT_MAX }
})

// ============ 主题色板（canvas 每帧取用，theme 变化时整体重读） ============

const palette: Record<string, string> = {}
const paletteVersion = ref(0)
let glass: { halo: string; glowAlpha: string } = GLASS.light

function readPalette() {
  const keys = new Set<string>([
    ...Object.values(TYPE_COLOR_VARS),
    '--color-text',
    '--color-text-secondary',
    '--color-bg-card',
    '--color-primary',
  ])
  for (const key of keys) palette[key] = cssVar(key, '#3f3f46')
  glass = theme.value === 'dark' ? GLASS.dark : GLASS.light
  paletteVersion.value++
}

function typeColor(pageType: string): string {
  return palette[TYPE_COLOR_VARS[pageType] ?? '--color-primary'] ?? '#3f3f46'
}

// ============ 视口 / 相机 ============

const canvasRef = ref<HTMLCanvasElement | null>(null)
const previewRef = ref<HTMLDivElement | null>(null)
let ctx: CanvasRenderingContext2D | null = null
let W = 0
let H = 0
let DPR = 1
const view = { x: 0, y: 0, k: 1 }
let panTween: { x: number; y: number } | null = null
const DRAWER_W = 480

function resizeCanvas() {
  const el = canvasRef.value
  if (!el || !el.clientWidth || !el.clientHeight) return
  DPR = Math.min(window.devicePixelRatio || 1, 2)
  W = el.clientWidth
  H = el.clientHeight
  el.width = W * DPR
  el.height = H * DPR
  ctx = el.getContext('2d')
}

function toScreen(wx: number, wy: number): [number, number] {
  return [(wx - view.x) * view.k, (wy - view.y) * view.k]
}

function toWorld(sx: number, sy: number): [number, number] {
  return [sx / view.k + view.x, sy / view.k + view.y]
}

/** 可视区中心的世界坐标（扣除打开的抽屉宽度），作为力模型向心点 */
function viewCenterWorld(): [number, number] {
  const cx = (W - (drawerOpen.value ? DRAWER_W : 0)) / 2
  return toWorld(cx, H / 2)
}

/** 镜头缓动：把某节点带到可视区中心 */
function centerOn(slug: string) {
  const n = physNodes.find((p) => p.slug === slug)
  if (!n) return
  const cx = (W - (drawerOpen.value ? DRAWER_W : 0)) / 2
  panTween = { x: n.x - cx / view.k, y: n.y - H / 2 / view.k }
}

function setZoom(k: number) {
  view.k = Math.min(2.6, Math.max(0.45, k))
}

// ============ 交互状态机 ============

let dragging: PhysNode | null = null
let panning = false
let downX = 0
let downY = 0
let clickSlug: string | null = null
// ReturnType 而非写死 number：裸 setTimeout 在 DOM 工程返回 number、
// 在 vitest 工程（types 含 node）返回 Timeout，写死会在后者编译失败
let clickTimer: ReturnType<typeof setTimeout> | null = null
let needsDraw = true
let rafId = 0

/** 当前聚光中心 slug（双击聚焦 > 固定 > 悬停） */
function actSlug(): string {
  if (focusSlug.value) return focusSlug.value
  if (pinSlug.value) return pinSlug.value
  return hoverSlug.value
}

/** 节点是否被筛选层隐藏（类型层 + 孤儿页层），绘制/命中/搜索共用同一判据 */
function isFiltered(n: { page_type: string; link_count: number }): boolean {
  if (visibleTypes[n.page_type] === false) return true
  return !showOrphans.value && n.link_count === 0
}

/** 节点目标透明度：搜索态 > 聚光态 > 全亮 */
function targetAlpha(n: PhysNode): number {
  if (isFiltered(n)) return 0
  if (searchQuery.value) return matchSet.value.has(n.slug) ? 1 : 0.05
  const h = actSlug()
  if (!h) return 1
  return n.slug === h || adjacency.get(h)?.has(n.slug) ? 1 : 0.07
}

/** slug → 邻接集合（每次图数据变化重建） */
let adjacency = new Map<string, Set<string>>()

function rebuildAdjacency() {
  adjacency = new Map()
  for (const n of physNodes) adjacency.set(n.slug, new Set())
  for (const l of physLinks) {
    adjacency.get(l.s.slug)?.add(l.t.slug)
    adjacency.get(l.t.slug)?.add(l.s.slug)
  }
}

function rebuildPhys(data: WikiGraphResponse, keepLayout: boolean) {
  const old = new Map(physNodes.map((n) => [n.slug, n]))
  const cx = W ? W / 2 : 600
  const cy = H ? H / 2 : 400
  const slugs = new Set(data.nodes.map((n) => n.slug))
  physNodes = data.nodes.map((n, i) => {
    const prev = keepLayout ? old.get(n.slug) : undefined
    if (prev) {
      // 布局记忆：同 slug 节点保留旧位置与透明度，重解析/切模式不重洗
      return { ...prev, title: n.title, page_type: n.page_type, link_count: n.link_count }
    }
    const ang = (i / Math.max(data.nodes.length, 1)) * Math.PI * 2
    return {
      slug: n.slug,
      title: n.title,
      page_type: n.page_type,
      link_count: n.link_count,
      x: cx + Math.cos(ang) * (140 + (i % 4) * 46),
      y: cy + Math.sin(ang) * (116 + (i % 3) * 40),
      vx: 0,
      vy: 0,
      fixed: false,
      ca: 0, // 新节点从透明淡入
    }
  })
  physLinks = data.edges
    .filter((e) => slugs.has(e.source) && slugs.has(e.target))
    .map((e) => ({
      s: physNodes.find((n) => n.slug === e.source)!,
      t: physNodes.find((n) => n.slug === e.target)!,
    }))
    .filter((l) => l.s && l.t)
  rebuildAdjacency()
  alpha = 1
  needsDraw = true
}

// 标签 LOD 直标集合：图数据变化时重算
let labelSlugs = new Set<string>()
function rebuildLabels() {
  const counts = new Map(physNodes.map((n) => [n.slug, n.link_count]))
  labelSlugs = pickLabelSlugs(physNodes, counts)
}

// ============ 渲染循环 ============

const FONT_LABEL =
  '12px -apple-system, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'

function frame() {
  rafId = requestAnimationFrame(frame)
  if (!ctx || !W || !H || !graph.value) return

  // 镜头缓动：搜索/内链跳转的居中平移
  if (panTween) {
    view.x += (panTween.x - view.x) * 0.14
    view.y += (panTween.y - view.y) * 0.14
    if (Math.hypot(panTween.x - view.x, panTween.y - view.y) < 0.6) panTween = null
  }

  // 物理推进；alpha 归零后力场静止（停帧依据之一）
  const [cx, cy] = viewCenterWorld()
  alpha = stepSimulation(physNodes, physLinks, { alpha, cx, cy }).alpha

  // 透明度缓动，并判定是否全部收敛
  let caBusy = false
  for (const n of physNodes) {
    const next = approach(n.ca, targetAlpha(n))
    if (next !== n.ca) caBusy = true
    n.ca = next
  }

  // 停帧：布局静止、无镜头任务、透明度全部收敛、无待绘标记时跳过绘制——
  // 页面常驻时 RAF 空转近乎零开销，不再常吃 CPU
  if (alpha <= 0.001 && !panTween && !caBusy && !needsDraw && !dragging && !preview.visible) return
  needsDraw = false

  ctx.setTransform(DPR, 0, 0, DPR, 0, 0)
  ctx.clearRect(0, 0, W, H)

  // 边：发丝线；聚光时相邻边亮起（两端透明度取 min，随节点淡入淡出）
  const h = actSlug()
  for (const l of physLinks) {
    const o = Math.min(l.s.ca, l.t.ca)
    if (o < 0.03) continue
    const on = !!h && (l.s.slug === h || l.t.slug === h)
    const [x1, y1] = toScreen(l.s.x, l.s.y)
    const [x2, y2] = toScreen(l.t.x, l.t.y)
    ctx.globalAlpha = on ? 0.65 : 0.3 * o
    ctx.strokeStyle = on ? palette['--color-primary'] ?? '#3f3f46' : palette['--color-text-secondary'] ?? '#616161'
    ctx.lineWidth = on ? 1.6 : 1
    ctx.beginPath()
    ctx.moveTo(x1, y1)
    ctx.lineTo(x2, y2)
    ctx.stroke()
  }
  ctx.globalAlpha = 1

  // 节点：辉光盘（彩色柔光环 = 同色半透明 shadow）
  const glowAlpha = glass.glowAlpha
  for (const n of physNodes) {
    if (n.ca < 0.03) continue
    const [sx, sy] = toScreen(n.x, n.y)
    const r = nodeRadius(n.link_count) * view.k
    const color = typeColor(n.page_type)
    const isAct = !!h && n.slug === h
    ctx.globalAlpha = n.ca
    ctx.shadowColor = color + glowAlpha
    ctx.shadowBlur = (isAct ? 30 : 16) * view.k
    ctx.fillStyle = color
    ctx.beginPath()
    ctx.arc(sx, sy, r, 0, 7)
    ctx.fill()
    ctx.shadowBlur = 0
    // 内芯高光：圆点有体积感而非平涂
    ctx.fillStyle = 'rgba(255, 255, 255, 0.5)'
    ctx.beginPath()
    ctx.arc(sx - r * 0.25, sy - r * 0.28, Math.max(r * 0.2, 1), 0, 7)
    ctx.fill()
    ctx.globalAlpha = 1
  }

  // 标签：hub 常显 + 聚光邻域浮现 + 放大淡入；底色描边保证压线可读
  ctx.font = FONT_LABEL
  ctx.textAlign = 'center'
  for (const n of physNodes) {
    if (n.ca < 0.05) continue
    const show =
      labelSlugs.has(n.slug) ||
      n.slug === h ||
      (h ? (adjacency.get(h)?.has(n.slug) ?? false) : false) ||
      view.k > 1.25
    if (!show) continue
    const [sx, sy] = toScreen(n.x, n.y)
    const r = nodeRadius(n.link_count) * view.k
    const a = (labelSlugs.has(n.slug) ? 0.9 : 0.7) * n.ca
    ctx.lineWidth = 3
    ctx.strokeStyle = glass.halo
    ctx.globalAlpha = a
    ctx.strokeText(n.title, sx, sy - r - 7)
    ctx.fillStyle = palette['--color-text'] ?? '#303133'
    ctx.fillText(n.title, sx, sy - r - 7)
    ctx.globalAlpha = 1
  }

  // 悬停预览卡跟随节点屏幕位置（直接操作 DOM，避免逐帧触发 Vue patch）
  if (preview.visible && previewSlug) {
    const n = physNodes.find((p) => p.slug === previewSlug)
    const el = previewRef.value
    if (n && el) {
      const [sx, sy] = toScreen(n.x, n.y)
      const r = nodeRadius(n.link_count) * view.k
      const bw = el.offsetWidth || 296
      const bh = el.offsetHeight || 150
      let x = sx + r + 18
      let y = sy - 24
      if (x + bw > W - 14) x = sx - r - 18 - bw
      x = Math.max(14, Math.min(W - bw - 14, x))
      y = Math.max(14, Math.min(H - bh - 14, y))
      el.style.left = `${x}px`
      el.style.top = `${y}px`
    }
  }
}

// ============ 悬停预览卡 ============

const preview = reactive({
  visible: false,
  title: '',
  typeLabel: '',
  color: '',
  summary: '',
  linkCount: 0,
})
let previewSlug = ''

function showPreview(n: PhysNode) {
  previewSlug = n.slug
  preview.title = n.title
  preview.typeLabel = TYPE_LABELS[n.page_type] ?? n.page_type
  preview.color = typeColor(n.page_type)
  preview.linkCount = n.link_count
  preview.summary = summaryMap.value.get(n.slug) || '暂无摘要'
  preview.visible = true
  needsDraw = true
}

function hidePreview() {
  if (!preview.visible) return
  preview.visible = false
  previewSlug = ''
  needsDraw = true
}

// ============ 抽屉：页内读全文 ============

const drawerTitle = computed(() =>
  drawerPage.value ? drawerPage.value.title : slugTitle(drawerSlug.value),
)
const drawerColor = computed(() => (drawerPage.value ? typeColor(drawerPage.value.page_type) : ''))
/** source_refs（"id|filename"）解析为可跳转的来源文档；文件名缺失时兜底显示文档号 */
const drawerSources = computed(() => {
  const refs = drawerPage.value?.source_refs ?? []
  return refs.map((raw) => {
    const sep = raw.indexOf('|')
    const id = sep >= 0 ? raw.slice(0, sep) : raw
    const name = sep >= 0 ? raw.slice(sep + 1) : ''
    return { id, name, label: name || `文档 ${id}` }
  })
})

const drawerMeta = computed(() => {
  const p = drawerPage.value
  if (!p) return ''
  return `引用 ${p.source_refs.length} 个文档 · 互链 ${p.out_links.length + p.in_links.length} 页 · 版本 v${p.version}`
})

/** [[slug|title]] → 站内链接（与浏览页同一预处理约定），再走统一 Markdown 渲染 */
const WIKILINK_RE = /\[\[([^\]|]+)\|([^\]]+)\]\]/g

async function openDrawer(slug: string) {
  drawerSlug.value = slug
  drawerOpen.value = true
  needsDraw = true
  const cached = pageCache.get(slug)
  if (cached) {
    drawerPage.value = cached
    renderDrawerContent(cached)
    return
  }
  drawerLoading.value = true
  drawerPage.value = null
  drawerHtml.value = ''
  try {
    const page = await wikiApi.getPage(props.spaceId, props.kbId, slug)
    pageCache.set(slug, page)
    // 竞态防护：异步期间用户已切到其他页面则丢弃本次结果
    if (drawerSlug.value !== slug) return
    drawerPage.value = page
    renderDrawerContent(page)
  } catch {
    if (drawerSlug.value === slug) {
      drawerPage.value = null
      drawerHtml.value = ''
    }
  } finally {
    if (drawerSlug.value === slug) drawerLoading.value = false
  }
}

function renderDrawerContent(page: WikiPage) {
  const md = page.content.replace(WIKILINK_RE, '<a class="wiki-link" data-slug="$1">$2</a>')
  drawerHtml.value = renderMarkdown(md)
}

function closeDrawer() {
  drawerOpen.value = false
  pinSlug.value = ''
  needsDraw = true
}

/** 抽屉内点击代理：[[slug]] 站内链接跳对应节点（固定 + 镜头居中） */
function onDrawerContentClick(e: MouseEvent) {
  const el = (e.target as HTMLElement).closest('[data-slug]')
  if (!el) return
  e.preventDefault()
  jumpToSlug(el.getAttribute('data-slug') ?? '')
}

function jumpToSlug(slug: string) {
  if (!slug || slug === drawerSlug.value) return
  pinSlug.value = slug
  focusSlug.value = ''
  void openDrawer(slug)
  centerOn(slug)
}

/** 抽屉 → 知识模式（上抛 select，父组件切模式并定位页面） */
function openInKnowledge() {
  if (drawerSlug.value) emit('select', drawerSlug.value)
}

// ============ 搜索 ============

const searchInputRef = ref<HTMLInputElement | null>(null)

function clearSearch() {
  searchQuery.value = ''
  qActive.value = 0
  searchInputRef.value?.focus()
}

function onSearchKeydown(e: KeyboardEvent) {
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    // 键盘在结果间移动
    e.preventDefault()
    if (!resultList.value.length) return
    qActive.value =
      (qActive.value + (e.key === 'ArrowDown' ? 1 : -1) + resultList.value.length) % resultList.value.length
  } else if (e.key === 'Enter') {
    const pick = resultList.value[qActive.value] ?? matchNodes.value[0]
    if (pick) jumpToNode(pick)
  } else if (e.key === 'Escape') {
    clearSearch()
    searchInputRef.value?.blur()
  }
}

/** 搜索跳转：命中节点在当前图内则页内聚焦，否则切换 ego 中心拉取邻域 */
function jumpToNode(item: WikiGraphNode) {
  searchFocused.value = false
  if (physNodes.some((n) => n.slug === item.slug)) {
    pinSlug.value = item.slug
    focusSlug.value = ''
    void openDrawer(item.slug)
    centerOn(item.slug)
  } else if (centerSlug.value !== item.slug) {
    // 不在当前图：切 ego 中心拉取该页邻域，同时直接开抽屉读全文
    centerSlug.value = item.slug
    pinSlug.value = item.slug
    void loadGraph()
    void openDrawer(item.slug)
  }
}

// ============ 类型筛选 ============

function toggleType(key: string) {
  visibleTypes[key] = visibleTypes[key] === false
  // 聚焦/固定的节点被隐藏时，先收回对应状态
  const focusN = physNodes.find((n) => n.slug === focusSlug.value)
  if (focusN && visibleTypes[focusN.page_type] === false) focusSlug.value = ''
  if (pinSlug.value) {
    const pinN = physNodes.find((n) => n.slug === pinSlug.value)
    if (pinN && visibleTypes[pinN.page_type] === false) closeDrawer()
  }
  needsDraw = true
}

function resetTypes() {
  for (const k of Object.keys(visibleTypes)) visibleTypes[k] = true
  needsDraw = true
}

function toggleOrphans() {
  showOrphans.value = !showOrphans.value
  // 孤儿页整体隐藏时，固定/聚焦的孤儿节点先收回对应状态
  if (!showOrphans.value) {
    const focusN = physNodes.find((n) => n.slug === focusSlug.value)
    if (focusN && focusN.link_count === 0) focusSlug.value = ''
    if (pinSlug.value) {
      const pinN = physNodes.find((n) => n.slug === pinSlug.value)
      if (pinN && pinN.link_count === 0) closeDrawer()
    }
  }
  needsDraw = true
}

/** 重置布局：丢弃布局记忆，节点回到初始环排布重跑力导向，视图复位 */
function resetLayout() {
  if (!graph.value) return
  rebuildPhys(graph.value, false)
  view.x = 0
  view.y = 0
  setZoom(1)
}

// ============ 数据加载 ============

async function loadGraph() {
  loading.value = true
  hidePreview()
  try {
    const params = centerSlug.value
      ? { mode: 'ego', center: centerSlug.value, depth: 1, limit: 80 }
      : { mode: 'overview', limit: 80 }
    const data = await wikiApi.getGraph(props.spaceId, props.kbId, params)
    graph.value = data
    rebuildPhys(data, true)
    rebuildLabels()
    // 固定/聚焦节点不在新图里时收回状态
    if (pinSlug.value && !physNodes.some((n) => n.slug === pinSlug.value)) closeDrawer()
    if (focusSlug.value && !physNodes.some((n) => n.slug === focusSlug.value)) focusSlug.value = ''
  } catch {
    graph.value = null
    physNodes = []
    physLinks = []
  } finally {
    loading.value = false
  }
}

/** 截断概览一键加载全量：以 meta.total 为 limit 重拉（上限 500 对齐后端校验），已有节点经布局记忆保持位置 */
async function loadFullGraph() {
  if (loadingAll.value || centerSlug.value || !graph.value?.meta.truncated) return
  loadingAll.value = true
  hidePreview()
  try {
    const total = Math.min(graph.value.meta.total, GRAPH_LIMIT_MAX)
    const data = await wikiApi.getGraph(props.spaceId, props.kbId, { mode: 'overview', limit: total })
    graph.value = data
    rebuildPhys(data, true)
    rebuildLabels()
  } catch {
    // 拉取失败保持截断视图不变
  } finally {
    loadingAll.value = false
  }
}

/** 退出 ego 邻域回到全库概览；固定/聚焦节点不在概览里时由 loadGraph 收回 */
function backToOverview() {
  if (!centerSlug.value) return
  centerSlug.value = ''
  void loadGraph()
}

async function loadAllPages() {
  nodesLoading.value = true
  try {
    const data = await wikiApi.listPages(props.spaceId, props.kbId, { page_size: 100 })
    allPages.value = data.pages
  } catch {
    allPages.value = []
  } finally {
    nodesLoading.value = false
  }
}

watch(
  () => props.initialCenter,
  (slug) => {
    if (slug && slug !== centerSlug.value) {
      centerSlug.value = slug
      void loadGraph()
    }
  },
)

// 主题切换：色板整体重读 + 强制重绘（数据与布局不动，图例经 paletteVersion 重算）
watch(theme, () => {
  readPalette()
  needsDraw = true
})

// ============ 画布交互 ============

function hitNode(sx: number, sy: number): PhysNode | null {
  for (const n of physNodes) {
    if (isFiltered(n) || n.ca < 0.1) continue
    const [nx, ny] = toScreen(n.x, n.y)
    if ((sx - nx) ** 2 + (sy - ny) ** 2 < (nodeRadius(n.link_count) * view.k + 7) ** 2) return n
  }
  return null
}

function canvasXY(e: MouseEvent): [number, number] | null {
  const rect = canvasRef.value?.getBoundingClientRect()
  if (!rect) return null
  return [e.clientX - rect.left, e.clientY - rect.top]
}

function onCanvasMove(e: MouseEvent) {
  const pos = canvasXY(e)
  if (!pos) return
  const [sx, sy] = pos
  if (dragging) {
    const [wx, wy] = toWorld(sx, sy)
    dragging.x = wx
    dragging.y = wy
    dragging.fixed = true
    alpha = Math.max(alpha, 0.35)
    needsDraw = true
    return
  }
  if (panning) {
    view.x -= e.movementX / view.k
    view.y -= e.movementY / view.k
    needsDraw = true
    return
  }
  const hit = hitNode(sx, sy)
  const newSlug = hit?.slug ?? ''
  if (newSlug !== hoverSlug.value) {
    hoverSlug.value = newSlug
    if (hit && newSlug !== pinSlug.value) showPreview(hit)
    else hidePreview()
    needsDraw = true
  }
}

function onCanvasDown(e: MouseEvent) {
  const pos = canvasXY(e)
  if (!pos) return
  panTween = null
  downX = e.clientX
  downY = e.clientY
  const hit = hitNode(pos[0], pos[1])
  clickSlug = hit?.slug ?? null
  if (hit) {
    dragging = hit
    hidePreview()
  } else {
    panning = true
  }
}

function onWindowUp(e: MouseEvent) {
  if (dragging) dragging = null
  panning = false
  const dist = Math.hypot(e.clientX - downX, e.clientY - downY)
  if (dist <= 4 && clickSlug) {
    // 4px 内算点击；延迟 240ms 分发，双击（邻域聚焦）时单击动作作废
    const slug = clickSlug
    if (clickTimer !== null) clearTimeout(clickTimer)
    clickTimer = setTimeout(() => {
      if (pinSlug.value === slug) {
        closeDrawer()
      } else {
        pinSlug.value = slug
        focusSlug.value = ''
        void openDrawer(slug)
      }
      needsDraw = true
    }, 240)
  }
  clickSlug = null
}

function onCanvasDblClick(e: MouseEvent) {
  e.preventDefault()
  if (clickTimer !== null) clearTimeout(clickTimer)
  const pos = canvasXY(e)
  if (!pos) return
  const hit = hitNode(pos[0], pos[1])
  if (hit) {
    // 双击节点 = ego 邻域（服务端模式，保留原 echarts 版语义）
    hidePreview()
    if (centerSlug.value !== hit.slug) {
      centerSlug.value = hit.slug
      void loadGraph()
    }
  } else {
    resetLayout()
  }
}

function onCanvasWheel(e: WheelEvent) {
  e.preventDefault()
  panTween = null
  const pos = canvasXY(e)
  if (!pos) return
  const [wx, wy] = toWorld(pos[0], pos[1])
  setZoom(view.k * (e.deltaY < 0 ? 1.12 : 0.89))
  view.x = wx - pos[0] / view.k
  view.y = wy - pos[1] / view.k
  needsDraw = true
}

function onGlobalKeydown(e: KeyboardEvent) {
  if (document.activeElement === searchInputRef.value) return // 输入框有自己的 Esc 语义
  if (e.key !== 'Escape') return
  if (focusSlug.value) {
    focusSlug.value = ''
  } else if (drawerOpen.value) {
    closeDrawer()
  } else if (searchQuery.value) {
    clearSearch()
  }
  needsDraw = true
}

// ============ 生命周期 ============

let resizeObserver: ResizeObserver | null = null

onMounted(async () => {
  readPalette()
  resizeCanvas()
  resizeObserver = new ResizeObserver(() => {
    if (!canvasRef.value || !canvasRef.value.clientWidth || !canvasRef.value.clientHeight) return
    resizeCanvas()
    needsDraw = true
  })
  if (canvasRef.value) resizeObserver.observe(canvasRef.value)
  rafId = requestAnimationFrame(frame)
  // pane lazy 挂载时可能为 0 尺寸：数据先行加载，首绘由 observer 拿到尺寸后驱动
  await loadGraph()
  void loadAllPages()
  addEventListener('mouseup', onWindowUp)
  addEventListener('keydown', onGlobalKeydown)
})

onBeforeUnmount(() => {
  cancelAnimationFrame(rafId)
  resizeObserver?.disconnect()
  if (clickTimer !== null) clearTimeout(clickTimer)
  removeEventListener('mouseup', onWindowUp)
  removeEventListener('keydown', onGlobalKeydown)
})

defineExpose({ reload: loadGraph })
</script>

<style scoped>
.wiki-graph-panel {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
  flex: 1;
}

.graph-canvas-holder {
  position: relative;
  flex: 1;
  min-height: 320px;
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-2xl);
  overflow: hidden;
  /* D1 环境：两角极淡星云晕，环境光不与节点争辉 */
  background: var(--color-bg-card);
  transition: opacity var(--transition-base);
}

.graph-canvas-holder.is-dark {
  background:
    radial-gradient(ellipse 70% 55% at 20% 16%, rgba(76, 96, 255, 0.1), transparent 62%),
    radial-gradient(ellipse 62% 52% at 84% 88%, rgba(148, 88, 255, 0.07), transparent 64%),
    var(--color-bg-card);
}

.graph-canvas {
  position: absolute;
  inset: 0;
  /* canvas 是 replaced element：absolute + inset:0 不会拉伸（保持 300×150
     内建默认尺寸），必须显式 100%×100% 才充满 holder——否则物理仿真、
     命中检测、ResizeObserver 全部基于错误的视口尺寸运行 */
  width: 100%;
  height: 100%;
  cursor: grab;
}

.graph-canvas-holder.is-loading .graph-canvas {
  opacity: 0.55;
  pointer-events: none;
}

/* ── 搜索胶囊 ── */
.search-box {
  position: absolute;
  top: 14px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 3;
  width: 264px;
}

.search-icon {
  position: absolute;
  left: 12px;
  top: 50%;
  transform: translateY(-50%);
  color: var(--color-text-muted);
  pointer-events: none;
  display: grid;
  place-items: center;
}

.search-input {
  width: 100%;
  padding: 8px 46px 8px 34px;
  border-radius: 999px;
  border: 1px solid var(--color-border);
  background: var(--color-bg-input, var(--color-bg-card-elevated));
  color: var(--color-text);
  font-size: 12.5px;
  outline: none;
  transition: border-color 0.15s, box-shadow 0.15s;
}

.search-input:focus {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-muted);
}

.search-input::placeholder {
  color: var(--color-text-faint);
}

.q-count {
  position: absolute;
  right: 34px;
  top: 50%;
  transform: translateY(-50%);
  font-size: 11px;
  color: var(--color-text-muted);
  font-variant-numeric: tabular-nums;
  pointer-events: none;
}

.q-clear {
  position: absolute;
  right: 12px;
  top: 50%;
  transform: translateY(-50%);
  width: 18px;
  height: 18px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  color: var(--color-text-muted);
  cursor: pointer;
  font-size: 11px;
  line-height: 1;
}

.q-clear:hover {
  background: var(--color-bg-hover);
  color: var(--color-text);
}

.q-results {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  right: 0;
  background: var(--color-bg-card-elevated);
  border: 1px solid var(--color-border);
  border-radius: 12px;
  box-shadow: 0 12px 36px rgba(0, 0, 0, 0.12);
  padding: 6px;
}

.q-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border-radius: 8px;
  cursor: pointer;
  font-size: 12.5px;
  color: var(--color-text);
}

.q-item:hover,
.q-item.active {
  background: var(--color-primary-muted);
}

.q-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: none;
}

.q-title {
  flex: 1;
}

.q-kind {
  font-size: 11px;
  color: var(--color-text-muted);
}

.q-more,
.q-empty {
  padding: 8px 10px;
  font-size: 11.5px;
  color: var(--color-text-muted);
}

/* ── 图例筛选：玻璃底衬胶囊，密集画布上保持可读（与搜索框同一表面语言） ── */
.graph-legend {
  position: absolute;
  bottom: 12px;
  left: 16px;
  z-index: 3;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 14px;
  max-width: calc(100% - 232px);
  padding: 6px 14px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--color-bg-card-elevated) 88%, transparent);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid var(--color-border);
  box-shadow: 0 6px 24px rgba(0, 0, 0, 0.08);
  font-size: 12px;
  color: var(--color-text);
}

.lg-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  font-weight: 500;
  transition: opacity 0.15s, color 0.15s;
  user-select: none;
}

.lg-chip:hover {
  opacity: 0.82;
}

.lg-chip i {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
  flex: none;
}

.lg-count {
  font-size: 11px;
  font-weight: 400;
  color: var(--color-text-muted);
}

/* off 态：空心描边点（模板换 inline style）+ 弱化文字，与实心辉光形成明确对照 */
.lg-chip.off {
  color: var(--color-text-muted);
  font-weight: 400;
}

.lg-chip.off .lg-count {
  opacity: 0.72;
}

.lg-reset {
  color: var(--color-primary);
  cursor: pointer;
}

.lg-orphan .orphan-dot {
  border: 1.5px dashed var(--color-text-muted);
  background: transparent;
}

/* ── 截断/邻域状态条：与图例同款玻璃胶囊 ── */
.graph-status {
  position: absolute;
  bottom: 12px;
  right: 16px;
  z-index: 3;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 14px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--color-bg-card-elevated) 88%, transparent);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid var(--color-border);
  box-shadow: 0 6px 24px rgba(0, 0, 0, 0.08);
  font-size: 12px;
  color: var(--color-text);
}

.st-act {
  cursor: pointer;
  color: var(--color-primary);
  user-select: none;
  transition: opacity 0.15s;
}

.st-act:hover {
  text-decoration: underline;
}

.st-act.busy {
  opacity: 0.55;
  pointer-events: none;
}

/* ── 悬停预览卡 ── */
.preview-card {
  position: absolute;
  z-index: 3;
  width: 296px;
  padding: 14px 16px 12px;
  border-radius: 12px;
  background: var(--color-bg-card-elevated);
  border: 1px solid var(--color-border);
  box-shadow: 0 14px 44px rgba(0, 0, 0, 0.14);
  pointer-events: none;
}

.preview-card .chip {
  display: inline-block;
  font-size: 11px;
  letter-spacing: 1.5px;
  padding: 1px 10px;
  border-radius: 999px;
  border: 1px solid;
}

.preview-card h3 {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--color-text);
  margin: 8px 0 7px;
}

.preview-card p {
  font-size: 12px;
  line-height: 1.8;
  color: var(--color-text-secondary);
  margin: 0 0 10px;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.preview-card .foot {
  font-size: 11px;
  color: var(--color-text-muted);
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-variant-numeric: tabular-nums;
}

.preview-card .foot b {
  color: var(--color-text);
  font-weight: 500;
}

.preview-card .foot .open {
  color: var(--color-primary);
}

/* ── 阅读抽屉 ── */
.graph-drawer {
  position: absolute;
  z-index: 4;
  top: 0;
  right: 0;
  bottom: 0;
  width: 480px;
  background: var(--color-bg-card-elevated);
  border-left: 1px solid var(--color-border);
  box-shadow: -24px 0 60px rgba(0, 0, 0, 0.14);
  transform: translateX(105%);
  transition: transform 0.32s cubic-bezier(0.22, 0.8, 0.3, 1);
  display: flex;
  flex-direction: column;
}

.graph-drawer.open {
  transform: none;
}

.graph-drawer .dh {
  padding: 20px 24px 14px;
  border-bottom: 1px solid var(--color-border-light);
  position: relative;
  flex-shrink: 0;
}

.graph-drawer .dh h3 {
  font-size: 17px;
  font-weight: 600;
  color: var(--color-text);
  margin: 10px 0 6px;
  padding-right: 60px;
}

.graph-drawer .dmeta {
  font-size: 11.5px;
  color: var(--color-text-muted);
  font-variant-numeric: tabular-nums;
  padding-right: 60px;
}

.graph-drawer .dh .chip {
  display: inline-block;
  font-size: 11px;
  letter-spacing: 1.5px;
  padding: 1px 10px;
  border-radius: 999px;
  border: 1px solid;
}

.graph-drawer .open-browse {
  position: absolute;
  bottom: 8px;
  right: 52px;
}

.graph-drawer .close {
  position: absolute;
  top: 16px;
  right: 16px;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  display: grid;
  place-items: center;
  color: var(--color-text-muted);
  cursor: pointer;
  font-size: 15px;
}

.graph-drawer .close:hover {
  background: var(--color-bg-hover);
  color: var(--color-text);
}

.dbody {
  flex: 1;
  overflow-y: auto;
  padding: 18px 24px 30px;
  min-height: 0;
}

.dloading {
  display: grid;
  place-items: center;
  padding: 48px 0;
  color: var(--color-text-muted);
  font-size: 22px;
}

.dsum {
  font-size: 12.5px;
  line-height: 1.9;
  color: var(--color-text-secondary);
  padding: 10px 14px;
  border-radius: 10px;
  background: var(--color-bg-stripe);
  margin-bottom: 14px;
}

.dcontent {
  font-size: 13px;
  line-height: 1.95;
  color: var(--color-text);
}

/* 站内链接（[[slug|title]] 预处理产物）与浏览页 wiki-link 同款观感 */
.dcontent :deep(a),
.pb-chip {
  color: var(--color-primary);
  text-decoration: none;
  cursor: pointer;
}

.dcontent :deep(a) {
  border-bottom: 1px dotted var(--color-primary);
}

.dcontent :deep(a:hover) {
  color: var(--color-primary-hover);
}

.pb-cap {
  font-size: 11px;
  letter-spacing: 2px;
  color: var(--color-text-muted);
  margin: 18px 0 10px;
}

.pb-rels {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.pb-chip {
  font-size: 11.5px;
  padding: 4px 12px;
  border-radius: 999px;
  border: 1px solid var(--color-border);
  color: var(--color-text-secondary);
}

.pb-chip:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.pb-chip.is-in {
  border-style: dashed;
}

.pb-empty {
  font-size: 11.5px;
  color: var(--color-text-faint);
}

.pb-subcap {
  margin: 10px 0 6px;
  color: var(--color-text-faint);
  font-size: 10.5px;
  letter-spacing: 0.05em;
}

.pb-src-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 0;
  border-bottom: 1px dashed var(--color-border-light);
}

.pb-src-icon {
  color: var(--color-text-faint);
  font-size: 13px;
}

.pb-src-link {
  color: var(--color-text-secondary);
  font-size: 11.5px;
  font-family: ui-monospace, 'SF Mono', Menlo, Consolas, monospace;
  text-decoration: none;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pb-src-link:hover {
  color: var(--color-primary);
}

/* ── 抽屉正文排版：markdown-body 全局基座 + 窄列（480px）适配 ── */
.dcontent :deep(h1) {
  margin: 4px 0 10px;
  font-size: 19px;
  font-weight: var(--weight-bold);
  letter-spacing: var(--tracking-tight);
}

.dcontent :deep(h2) {
  margin: 16px 0 8px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--color-border-light);
  font-size: 15.5px;
  font-weight: var(--weight-semibold);
}

.dcontent :deep(h3) {
  margin: 12px 0 6px;
  font-size: 13.5px;
  font-weight: var(--weight-semibold);
}

.dcontent :deep(p) {
  margin: 0 0 9px;
}

.dcontent :deep(ul),
.dcontent :deep(ol) {
  margin: 0 0 9px;
  padding-left: 18px;
}

.dcontent :deep(li) {
  margin: 2px 0;
}

.dcontent :deep(strong) {
  color: var(--color-text);
}

/* 行内代码：窄列内紧凑 mono */
.dcontent :deep(code:not(.hljs)) {
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--color-bg-hover);
  color: var(--color-text);
  font-family: ui-monospace, 'SF Mono', Menlo, Consolas, monospace;
  font-size: 11.5px;
}

/* 代码块：窄列下横向滚动 + 限高 */
.dcontent :deep(.code-block) {
  margin: 10px 0;
  border-radius: 8px;
  overflow: hidden;
}

.dcontent :deep(.code-block pre) {
  max-height: 340px;
  margin: 0;
  overflow: auto;
}

.dcontent :deep(.code-block pre code) {
  display: block;
  overflow-x: auto;
  font-size: 11.5px;
  line-height: 1.65;
  white-space: pre;
}

/* 表格：窄列下整块横向滚动，紧凑单元格 */
.dcontent :deep(table) {
  display: block;
  width: 100%;
  margin: 10px 0;
  overflow-x: auto;
  border-collapse: collapse;
  font-size: 11.5px;
}

.dcontent :deep(th),
.dcontent :deep(td) {
  padding: 5px 9px;
  border: 1px solid var(--color-border-light);
  text-align: left;
  white-space: nowrap;
}

.dcontent :deep(th) {
  background: var(--color-bg-hover);
  font-weight: var(--weight-semibold);
}

.dcontent :deep(hr) {
  margin: 14px 0;
  border: none;
  border-top: 1px solid var(--color-border-light);
}

/* 空态/加载覆盖层：常驻 DOM，visibility 切换（不增删节点，规避 patch 冲突） */
.graph-overlay {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  pointer-events: none;
  visibility: hidden;
  z-index: 1;
}

.graph-canvas-holder.is-empty .graph-empty {
  visibility: visible;
}

.graph-canvas-holder.is-loading .graph-loading {
  visibility: visible;
  color: var(--color-text-muted);
  font-size: 24px;
}
</style>

<style>
/* 中心下拉的 teleported popper 挂在 body 下，scoped 样式够不到，须用全局块。
   EP 默认 .el-select-dropdown__wrap 固定 max-height:274px，矮视口（如 F12 停靠后）
   flip 四个候选位置都放不下时会选「溢出最小」处顶出屏幕；改视口扣减让弹层始终放得下 */</style>
