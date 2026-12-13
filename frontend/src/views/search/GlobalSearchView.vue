<template>
  <div class="global-search-view">
    <div class="gs-inner">
      <!-- 搜索头：大输入框 + 三档预设 + 返回数量 -->
      <section class="gs-head">
        <h1 class="gs-title">知识检索</h1>
        <p class="gs-subtitle">跨空间搜索你有权限的全部知识：语义 / 混合 / AI 问答</p>
        <div class="gs-search-bar">
          <el-input
            ref="inputRef"
            v-model="query"
            size="large"
            placeholder="输入问题，搜索全部知识空间…"
            maxlength="2000"
            clearable
            class="gs-input"
            @keydown.enter.exact.prevent="handleSearch"
          >
            <template #prefix><el-icon><Search /></el-icon></template>
          </el-input>
          <el-button
            type="primary"
            size="large"
            class="gs-search-btn"
            :loading="searching"
            :disabled="!query.trim()"
            @click="handleSearch"
          >
            {{ searching ? '检索中…' : '搜索' }}
          </el-button>
        </div>
        <div class="gs-controls">
          <el-radio-group v-model="presetKey" size="default" @change="handlePresetChange">
            <el-radio-button v-for="p in SEARCH_PRESETS" :key="p.key" :value="p.key">
              {{ p.label }}
            </el-radio-button>
          </el-radio-group>
          <el-select v-model="topK" size="default" class="gs-topk">
            <el-option :value="10" label="10 条" />
            <el-option :value="20" label="20 条" />
            <el-option :value="30" label="30 条" />
          </el-select>
          <!-- 检索配置：阈值/标签过滤/缓存（非默认时按钮带提示点） -->
          <el-popover placement="bottom-end" :width="340" trigger="click" popper-class="gs-cfg-popper">
            <template #reference>
              <button
                type="button"
                class="gs-cfg-btn"
                :class="{ 'is-active': hasNonDefaultConfig }"
                aria-label="检索配置"
                title="检索配置"
              >
                <el-icon :size="16"><Setting /></el-icon>
                <span v-if="hasNonDefaultConfig" class="gs-cfg-dot" />
              </button>
            </template>
            <div class="gs-cfg">
              <div class="gs-cfg__row">
                <div class="gs-cfg__label">
                  相关度阈值
                  <span class="gs-cfg__val">{{ (scoreThreshold * 100).toFixed(0) }}%</span>
                </div>
                <el-slider
                  v-model="scoreThreshold"
                  :min="0"
                  :max="1"
                  :step="0.05"
                  size="small"
                />
                <p class="gs-cfg__hint">低于该分数的结果被过滤（跨空间时仅库内生效）</p>
              </div>
              <div class="gs-cfg__row">
                <div class="gs-cfg__label">按标签过滤 <span class="gs-cfg__opt">OR 语义，命中任一即保留</span></div>
                <el-select
                  v-model="filterTags"
                  multiple
                  filterable
                  allow-create
                  default-first-option
                  placeholder="输入或选择标签，回车确认"
                  size="small"
                  class="gs-cfg__tags"
                >
                </el-select>
              </div>
              <div class="gs-cfg__row gs-cfg__row--inline">
                <div class="gs-cfg__label">检索缓存</div>
                <el-switch v-model="useCache" size="small" />
              </div>
              <div class="gs-cfg__footer">
                <el-button text size="small" class="gs-cfg__reset" @click="resetConfig">恢复默认</el-button>
              </div>
            </div>
          </el-popover>
        </div>
      </section>

      <!-- 结果区 -->
      <section class="gs-body">
        <template v-if="searchResults.length > 0">
          <div class="gs-results-header">
            <span class="gs-results-meta">
              共 {{ total }} 条 · {{ formatElapsed(elapsedMs) }} · 覆盖 {{ searchedKbs }} 个知识库
              <el-tooltip
                v-if="skippedKbs.length"
                :content="skippedTooltip"
                placement="bottom"
              >
                <el-tag type="info" size="small" effect="plain">
                  {{ skippedKbs.length }} 个库未参与
                </el-tag>
              </el-tooltip>
            </span>
          </div>

          <!-- AI 回答（生成失败时降级提示，不挡检索结果） -->
          <SearchAnswerPanel
            v-if="llmAnswer"
            :answer="llmAnswer"
            :model="answerModel"
            :elapsed-ms="answerElapsedMs"
          />
          <el-alert
            v-else-if="answerError"
            type="warning"
            :closable="false"
            show-icon
            class="gs-answer-error"
            :title="`AI 回答生成失败：${answerError}`"
          />

          <div class="gs-results-list">
            <SearchResultCard
              v-for="(result, index) in searchResults"
              :key="`${result.kb_id}-${result.chunk_id}`"
              :result="result"
              :index="index"
              :score-uniform="scoreUniform"
              :query="lastQuery"
              show-source
              :active-clip-key="playingClipKey"
              :active-clip-url="playingClipUrl"
              :active-clip-is-video="playingIsVideo"
              @play="playClip"
              @stop-clip="stopClip"
              @open-wiki="openWikiResult"
            />
          </div>
        </template>

        <EmptyState
          v-else-if="hasSearched && !searching"
          variant="search"
          title="未找到相关结果"
          description="换个说法，或切换语义 / 混合 / AI 问答再试"
        />

        <div v-else-if="!hasSearched" class="gs-empty">
          <el-icon :size="44" color="var(--color-text-faint)"><Search /></el-icon>
          <p class="gs-empty-title">搜索你有权限的全部空间</p>
          <p class="gs-empty-desc">
            输入问题按 Enter 开始；AI 问答档会基于检索结果生成带来源的回答。
          </p>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 跨空间全局检索页（/home/search）：消费侧一步直达的知识检索入口。
 *
 * 门户 Hero 搜索框与顶栏搜索位的落地页；三档预设（语义/混合/AI 问答）
 * 映射 9 种后端模式（AI 问答 = 混合 + LLM 回答，模型缺省走用户默认），
 * 结果经共享 SearchResultCard 展示（关键词高亮 + 空间/库来源行）。
 * 支持 ?q= 深链自动执行。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Search, Setting } from '@element-plus/icons-vue'
import { searchApi } from '@/api/knowledge'
import { SearchAnswerPanel, SearchResultCard } from '@/components/knowledge'
import EmptyState from '@/components/common/EmptyState.vue'
import type {
  GlobalSearchResponse,
  GlobalSearchResultItem,
  GlobalSearchSkippedKb,
} from '@/api/types'
import { SEARCH_PRESETS, getPreset, type SearchPresetKey } from '@/utils/searchModes'
import { documentApi } from '@/api/knowledge'
import { trackCitationClick } from '@/api/knowledge/spaceStats'

const route = useRoute()
const router = useRouter()

const query = ref('')
const lastQuery = ref('')
const presetKey = ref<SearchPresetKey>('hybrid')
const topK = ref(10)
const searching = ref(false)
const hasSearched = ref(false)

// ===== 检索配置（GlobalSearchRequest 支持但此前未暴露的字段） =====
const scoreThreshold = ref(0)
const filterTags = ref<string[]>([])
const useCache = ref(true)
const CONFIG_DEFAULTS = { scoreThreshold: 0, filterTags: [] as string[], useCache: true }

/** 存在非默认配置时按钮提示点 */
const hasNonDefaultConfig = computed(
  () =>
    scoreThreshold.value !== CONFIG_DEFAULTS.scoreThreshold ||
    filterTags.value.length > 0 ||
    useCache.value !== CONFIG_DEFAULTS.useCache,
)

function resetConfig() {
  scoreThreshold.value = CONFIG_DEFAULTS.scoreThreshold
  filterTags.value = []
  useCache.value = CONFIG_DEFAULTS.useCache
}

const searchResults = ref<GlobalSearchResultItem[]>([])
const total = ref(0)
const elapsedMs = ref(0)
const searchedKbs = ref(0)
const skippedKbs = ref<GlobalSearchSkippedKb[]>([])
const llmAnswer = ref<string | null>(null)
const answerModel = ref<string | null>(null)
const answerElapsedMs = ref<number | null>(null)
const answerError = ref<string | null>(null)

const inputRef = ref<{ focus: () => void } | null>(null)

const skippedTooltip = ref('')

/** 命中分无区分度（融合归一后全部同顶格）时不展示百分比假信号 */
const scoreUniform = computed(() => {
  const arr = searchResults.value
  if (!arr || arr.length < 2) return false
  const scores = arr.map((r) => r.score)
  return Math.max(...scores) - Math.min(...scores) < 1e-6
})

/** 耗时展示：秒级取一位小数，毫秒级取整 */
function formatElapsed(ms: number): string {
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms)}ms`
}
function buildSkippedTooltip(items: GlobalSearchSkippedKb[]) {
  const label = (r: string) => (r === 'fan_out_limit' ? '超出本次检索的覆盖上限，未参与' : '检索失败，未参与')
  skippedTooltip.value = items
    .slice(0, 6)
    .map((s) => `${s.kb_name}：${label(s.reason)}`)
    .join('；')
}

/** 三档切换：已有结果时立即按新档重跑（AI 档开启 LLM，模型缺省走用户默认配置） */
async function handlePresetChange() {
  await reSearch()
}

async function handleSearch() {
  const q = query.value.trim()
  if (!q) return
  if (searching.value) return

  searching.value = true
  hasSearched.value = true
  const preset = getPreset(presetKey.value)
  stopClip()

  try {
    const data: GlobalSearchResponse = await searchApi.globalSearch({
      query: q,
      search_mode: preset.mode,
      top_k: topK.value,
      score_threshold: scoreThreshold.value,
      filters: filterTags.value.length ? { tags: filterTags.value } : undefined,
      use_cache: useCache.value,
      llm: preset.llmEnabled ? { enabled: true } : undefined,
    })
    searchResults.value = data.results || []
    total.value = data.total || 0
    elapsedMs.value = data.elapsed_ms || 0
    searchedKbs.value = data.searched_kbs || 0
    skippedKbs.value = data.skipped_kbs || []
    buildSkippedTooltip(skippedKbs.value)
    llmAnswer.value = data.answer || null
    answerModel.value = data.answer_model || null
    answerElapsedMs.value = data.answer_elapsed_ms || null
    answerError.value = data.answer_error || null
    lastQuery.value = q
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
    searchResults.value = []
    llmAnswer.value = null
    answerError.value = null
  } finally {
    searching.value = false
  }
}

/** 预设切换后带当前查询立即重跑（尚未检索过则只影响下一次） */
async function reSearch() {
  if (hasSearched.value && query.value.trim()) await handleSearch()
}

// ===== 片段回跳播放（父级单实例；URL 生命周期与空间内检索页同构） =====
const playingClipKey = ref<string | null>(null)
const playingClipUrl = ref<string | null>(null)
const playingIsVideo = ref(false)

function clipKeyOf(result: GlobalSearchResultItem): string {
  const start = (result.metadata as Record<string, unknown> | null)?.start_time
  return `${result.document_id}:${start ?? ''}`
}

async function playClip(result: GlobalSearchResultItem) {
  const meta = (result.metadata as Record<string, unknown> | null) ?? {}
  if (meta.start_time == null) return
  const key = clipKeyOf(result)
  if (playingClipKey.value === key) {
    stopClip()
    return
  }
  const spaceId = result.space_id
  if (!spaceId) return
  // 片段播放也是命中被点击核验 → 引用点击埋点（旁路记账，失败静默）
  trackCitationClick(spaceId, result, query.value)
  const start = Number(meta.start_time)
  const end = Number(meta.end_time ?? start + 30)
  if (result.chunk_type === 'video') {
    if (playingClipUrl.value) window.URL.revokeObjectURL(playingClipUrl.value)
    const base = documentApi.getVideoStreamUrl(spaceId, result.kb_id, result.document_id)
    playingClipUrl.value = `${base}#t=${start},${end}`
    playingIsVideo.value = true
    playingClipKey.value = key
    return
  }
  try {
    const url = await documentApi.getAudioClipBlobUrl(
      spaceId,
      result.kb_id,
      result.document_id,
      start,
      end,
    )
    if (playingClipUrl.value) window.URL.revokeObjectURL(playingClipUrl.value)
    playingClipUrl.value = url
    playingIsVideo.value = false
    playingClipKey.value = key
  } catch {
    ElMessage.error('音频片段获取失败')
  }
}

function stopClip() {
  if (playingClipUrl.value) window.URL.revokeObjectURL(playingClipUrl.value)
  playingClipUrl.value = null
  playingClipKey.value = null
}

/** wiki 命中直达对应空间的 Wiki 页（slug 在 metadata.wiki_slug） */
function openWikiResult(result: GlobalSearchResultItem) {
  const slug = (result.metadata as Record<string, unknown> | null)?.wiki_slug
  if (!slug || !result.space_id) return
  // 命中被点击核验 → 引用点击埋点（旁路记账，失败静默）
  trackCitationClick(result.space_id, result, query.value)
  void router.push({
    path: `/home/spaces/${result.space_id}/knowledge-bases/${result.kb_id}/wiki`,
    query: { page: String(slug) },
  })
}

// ===== 深链 ?q= 与同页二次推入（门户/顶栏在已在检索页时改 q） =====
function applyRouteQuery() {
  const raw = route.query.q
  const q = Array.isArray(raw) ? raw[0] : raw
  if (q && q.trim() && q.trim() !== lastQuery.value) {
    query.value = q.trim()
    void handleSearch()
  } else {
    void nextTick(() => inputRef.value?.focus())
  }
}

watch(
  () => route.query.q,
  () => {
    if (route.name === 'GlobalSearch') applyRouteQuery()
  },
)

onMounted(applyRouteQuery)
</script>

<style scoped>
.global-search-view {
  min-height: 100%;
  padding: var(--space-8) var(--space-6) var(--space-10);
  display: flex;
  justify-content: center;
}

.gs-inner {
  width: 100%;
  max-width: 860px;
  display: flex;
  flex-direction: column;
}

/* ===== 搜索头 ===== */
.gs-head {
  margin-bottom: var(--space-6);
}

.gs-title {
  font-family: var(--font-display);
  font-size: var(--text-2xl);
  font-weight: var(--weight-bold);
  color: var(--color-text);
  margin: 0 0 var(--space-1);
}

.gs-subtitle {
  font-size: var(--text-sm);
  color: var(--color-text-muted);
  margin: 0 0 var(--space-5);
}

.gs-search-bar {
  display: flex;
  gap: var(--space-2);
}

.gs-input {
  flex: 1;
}

.gs-search-btn {
  flex-shrink: 0;
  min-width: 96px;
}

.gs-controls {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  margin-top: var(--space-3);
}

/* 检索配置按钮：非默认配置时带提示点 */
.gs-cfg-btn {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 32px;
  border: 1px solid var(--color-border);
  background: var(--color-bg-card);
  border-radius: var(--radius-md);
  color: var(--color-text-secondary);
  cursor: pointer;
  transition: color var(--transition-fast), border-color var(--transition-fast);
}

.gs-cfg-btn:hover,
.gs-cfg-btn.is-active {
  color: var(--color-primary);
  border-color: var(--color-primary);
}

.gs-cfg-dot {
  position: absolute;
  top: -3px;
  right: -3px;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--color-primary);
}

/* 配置面板内容 */
.gs-cfg__row {
  padding: 10px 0;
}

.gs-cfg__row + .gs-cfg__row {
  border-top: 1px solid var(--color-border-light);
}

.gs-cfg__row--inline {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.gs-cfg__label {
  font-size: var(--text-sm);
  color: var(--color-text);
  margin-bottom: 8px;
}

.gs-cfg__row--inline .gs-cfg__label {
  margin-bottom: 0;
}

.gs-cfg__val {
  color: var(--color-primary);
  font-variant-numeric: tabular-nums;
  margin-left: 6px;
}

.gs-cfg__opt {
  font-size: 11px;
  color: var(--color-text-faint);
  margin-left: 6px;
}

.gs-cfg__hint {
  margin: 6px 0 0;
  font-size: 11.5px;
  color: var(--color-text-faint);
}

.gs-cfg__tags {
  width: 100%;
}

.gs-cfg__footer {
  display: flex;
  justify-content: flex-end;
  padding-top: 8px;
  border-top: 1px solid var(--color-border-light);
}

.gs-cfg__reset {
  color: var(--color-text-secondary);
}

.gs-topk {
  width: 96px;
  flex-shrink: 0;
}

/* ===== 结果区 ===== */
.gs-results-header {
  display: flex;
  justify-content: flex-end;
  margin-bottom: var(--space-3);
}

.gs-results-meta {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
  font-size: var(--text-sm);
  color: var(--color-text-muted);
}

.gs-answer-error {
  margin-bottom: var(--space-4);
}

.gs-results-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

/* 未检索引导 */
.gs-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: var(--space-16) 0;
  gap: var(--space-3);
}

.gs-empty-title {
  font-size: var(--text-lg);
  font-weight: var(--weight-semibold);
  color: var(--color-text-muted);
  margin: 0;
}

.gs-empty-desc {
  font-size: var(--text-sm);
  color: var(--color-text-faint);
  margin: 0;
}

@media (max-width: 640px) {
  .global-search-view {
    padding: var(--space-5) var(--space-4);
  }

  .gs-search-bar {
    flex-direction: column;
  }

  .gs-controls {
    flex-wrap: wrap;
  }
}
</style>
