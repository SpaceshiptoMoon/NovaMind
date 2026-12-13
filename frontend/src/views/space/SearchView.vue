<template>
  <div class="search-view">
    <div class="kb-layout">

      <!-- 右侧内容 -->
      <div class="kb-content">
        <!-- 顶部：检索问题栏（标签筛选并入同行，免独立第二行断层） -->
        <div class="search-query-bar">
          <el-input
            v-model="searchForm.query"
            type="textarea"
            :rows="1"
            placeholder="输入查询内容，按 Enter 检索..."
            maxlength="2000"
            resize="none"
            class="query-input"
            @keydown.enter.exact.prevent="handleSearch"
          />
          <!-- 标签筛选（KB 级聚合数据源；多选 OR 语义，可手输新标签） -->
          <el-select
            v-if="kbTagOptions.length > 0"
            v-model="searchForm.tags"
            multiple
            filterable
            allow-create
            default-first-option
            clearable
            collapse-tags
            collapse-tags-tooltip
            placeholder="按标签过滤"
            class="tags-filter-select"
          >
            <el-option
              v-for="opt in kbTagOptions"
              :key="opt.tag"
              :label="`${opt.tag} (${opt.count})`"
              :value="opt.tag"
            >
              <el-icon class="tags-option-icon"><Collection /></el-icon>
              {{ opt.tag }}
              <span class="tags-option-count">({{ opt.count }})</span>
            </el-option>
          </el-select>
          <el-button
            type="primary"
            :loading="searching"
            :disabled="!searchForm.kb_id || !searchForm.query.trim()"
            class="query-search-btn"
            @click="handleSearch"
          >
            <el-icon><Search /></el-icon>
            {{ searching ? '检索中...' : '检索' }}
          </el-button>
        </div>

        <!-- 下方：结果 + 参数 -->
        <div class="search-body">
          <!-- ====== 中间：检索结果 ====== -->
          <main class="search-main">
            <!-- 有结果 -->
            <template v-if="searchResults.length > 0">
              <!-- 结果头部 -->
              <div class="results-header">
                <h3>检索结果</h3>
                <span class="results-meta">
                  共 {{ totalResults }} 条 · {{ elapsedLabel }}
                  <el-tag v-if="cached" type="success" size="small" effect="plain">缓存</el-tag>
                  <el-tag v-if="modeFallback" type="warning" size="small" effect="plain"
                    >降级: {{ originalMode }}</el-tag
                  >
                </span>
              </div>

              <!-- 查询改写：hyde 返回单条假设文档（限高可展开），sub_query 返回多条子问题（序号 chip 行） -->
              <div v-if="rewrittenQueries?.length" class="rewrite-panel">
                <div class="rewrite-header">
                  <span class="rewrite-label">
                    {{
                      rewriteIsDocument
                        ? '查询改写 · 假设文档（HyDE）'
                        : `查询改写 · 子问题（${rewrittenQueries.length}）`
                    }}
                  </span>
                  <button
                    v-if="rewriteTruncated"
                    type="button"
                    class="rewrite-toggle"
                    :class="{ 'is-expanded': rewriteExpanded }"
                    :aria-expanded="rewriteExpanded"
                    @click="rewriteExpanded = !rewriteExpanded"
                  >
                    {{ rewriteExpanded ? '收起' : '展开全文' }}
                    <el-icon><ArrowDown /></el-icon>
                  </button>
                </div>
                <p
                  v-if="rewriteIsDocument"
                  ref="rewriteTextEl"
                  class="rewrite-doc"
                  :class="{ 'is-clamped': !rewriteExpanded }"
                >
                  {{ rewrittenQueries[0] }}
                </p>
                <div v-else class="rewrite-queries">
                  <span
                    v-for="(q, i) in rewrittenQueries"
                    :key="`${i}-${q}`"
                    class="rewrite-query-chip"
                    :title="q"
                  >
                    <span class="rewrite-query-index">{{ i + 1 }}</span>
                    <span class="rewrite-query-text">{{ q }}</span>
                  </span>
                </div>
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
                class="answer-error-alert"
                :title="`AI 回答生成失败：${answerError}`"
              />

              <!-- 结果卡片列表（共享组件：关键词高亮 + 截断展开 + 片段播放） -->
              <div class="results-list">
                <SearchResultCard
                  v-for="(result, index) in searchResults"
                  :key="result.chunk_id"
                  :result="result"
              :score-uniform="scoreUniform"
                  :index="index"
                  :query="searchForm.query"
                  :active-clip-key="playingClipKey"
                  :active-clip-url="playingClipUrl"
                  :active-clip-is-video="playingIsVideo"
                  @play="playClip"
                  @stop-clip="stopClip"
                  @open-wiki="openWikiResult"
                />
              </div>
            </template>

            <!-- 空状态 -->
            <EmptyState
              v-else-if="hasSearched"
              variant="search"
              title="未找到相关结果"
              description="尝试调整查询内容或检索模式"
            >
              <el-button @click="handleReset">重置检索</el-button>
            </EmptyState>

            <!-- 未检索时的引导 -->
            <div v-else class="search-empty">
              <el-icon :size="48" color="var(--color-text-faint)"><Search /></el-icon>
              <p class="search-empty-title">输入查询内容开始检索</p>
              <p class="search-empty-desc">
                在上方输入查询内容并选择知识库，按 Enter 或点击检索按钮开始搜索。
              </p>
            </div>
          </main>

          <!-- ====== 右侧：检索参数 ====== -->
          <aside class="search-params">
            <!-- 检索范围：空间 → 该空间下的知识库（选中即路由切换，URL 驱动重挂载重拉） -->
            <div class="param-section">
              <label class="param-section-label">检索范围</label>
              <el-select
                v-model="scopeSpaceId"
                filterable
                placeholder="选择知识空间"
                class="param-full-select"
                @change="handleScopeSpaceChange"
              >
                <el-option
                  v-for="sp in spaceStore.spaces"
                  :key="sp.id"
                  :label="sp.name"
                  :value="sp.id"
                />
              </el-select>
              <el-select
                v-model="scopeKbId"
                filterable
                placeholder="选择知识库"
                class="param-full-select"
                style="margin-top: var(--space-2)"
                :loading="scopeKbLoading"
                @change="handleScopeKbChange"
              >
                <el-option
                  v-for="kb in scopeKbs"
                  :key="kb.id"
                  :label="kb.name"
                  :value="kb.id"
                />
              </el-select>
            </div>

            <!-- 检索模式：默认三档预设（消费侧降复杂度），专家模式恢复 9 模式直选 -->
            <div class="param-section">
              <label class="param-section-label">检索模式</label>
              <el-radio-group
                v-if="!expertMode"
                v-model="presetKey"
                size="small"
                class="preset-group"
              >
                <el-radio-button
                  v-for="p in SEARCH_PRESETS"
                  :key="p.key"
                  :value="p.key"
                  :label="p.label"
                />
              </el-radio-group>
              <el-select
                v-else
                v-model="searchForm.search_mode"
                size="small"
                class="param-full-select"
              >
                <el-option
                  v-for="mode in searchModes"
                  :key="mode.mode"
                  :label="mode.label"
                  :value="mode.mode"
                />
              </el-select>
              <div class="expert-row">
                <span class="expert-label">专家模式</span>
                <el-switch v-model="expertMode" size="small" />
              </div>
            </div>

            <!-- 基础参数 -->
            <div class="param-section">
              <div class="param-row">
                <span class="param-label">相似度阈值</span>
                <span class="param-value"
                  >{{ (searchForm.score_threshold * 100).toFixed(0) }}%</span
                >
              </div>
              <el-slider
                v-model="searchForm.score_threshold"
                :min="0"
                :max="1"
                :step="0.05"
                :show-tooltip="false"
              />
              <div class="param-row" style="margin-top: var(--space-3)">
                <span class="param-label">返回数量</span>
                <el-input-number
                  v-model="searchForm.top_k"
                  :min="1"
                  :max="100"
                  size="small"
                  style="width: 100px"
                />
              </div>
            </div>

            <!-- LLM 开关 + 模型选择 -->
            <div class="param-section">
              <div class="param-row">
                <span class="param-label">LLM 回答</span>
                <el-switch v-model="searchForm.llm_enabled" size="small" />
              </div>
              <el-select
                v-model="searchForm.llm_model"
                :disabled="!searchForm.llm_enabled"
                placeholder="默认模型"
                clearable
                size="small"
                class="param-full-select"
                style="margin-top: var(--space-2)"
              >
                <el-option v-for="m in availableLlmModels" :key="m" :label="m" :value="m" />
              </el-select>
            </div>

            <!-- 高级设置折叠（仅专家模式：权重/Rerank/改写等工程参数不暴露给消费侧） -->
            <el-collapse v-model="advancedCollapsed" class="params-collapse">
              <el-collapse-item title="高级设置" name="advanced">
                <!-- 检索参数 -->
                <div class="advanced-section">
                  <div class="section-title">检索参数</div>
                  <div class="adv-row">
                    <span class="adv-label">向量权重</span>
                    <el-slider
                      v-model="searchForm.vector_weight"
                      :min="0"
                      :max="1"
                      :step="0.1"
                      show-input
                      :show-input-controls="false"
                    />
                  </div>
                  <div class="adv-row">
                    <span class="adv-label">BM25权重</span>
                    <el-slider
                      v-model="searchForm.bm25_weight"
                      :min="0"
                      :max="1"
                      :step="0.1"
                      show-input
                      :show-input-controls="false"
                    />
                  </div>
                  <div class="adv-row">
                    <span class="adv-label">内容权重</span>
                    <el-slider
                      v-model="searchForm.content_weight"
                      :min="0"
                      :max="1"
                      :step="0.1"
                      show-input
                      :show-input-controls="false"
                    />
                  </div>
                  <div class="adv-row">
                    <span class="adv-label">问题权重</span>
                    <el-slider
                      v-model="searchForm.question_weight"
                      :min="0"
                      :max="1"
                      :step="0.1"
                      show-input
                      :show-input-controls="false"
                    />
                  </div>
                  <div class="adv-row">
                    <span class="adv-label">RRF K</span>
                    <el-input-number v-model="searchForm.rrf_k" :min="1" :max="200" size="small" />
                  </div>
                  <div class="adv-row">
                    <span class="adv-label">使用缓存</span>
                    <el-switch v-model="searchForm.use_cache" size="small" />
                  </div>
                  <div class="adv-row">
                    <span class="adv-label">模式降级</span>
                    <el-switch v-model="searchForm.fallback_on_unavailable" size="small" />
                  </div>
                </div>

                <!-- 上下文扩展：sentence_window 扩窗 / parent_child 回带父块 / hierarchical 双向追加 -->
                <div class="advanced-section">
                  <div class="section-title">上下文扩展</div>
                  <div class="adv-row">
                    <span class="adv-label">启用扩展</span>
                    <el-switch v-model="searchForm.expansion_enabled" size="small" />
                  </div>
                  <div class="expansion-hint">
                    命中带扩展元数据的分块时自动拼接上下文；关闭后恒返回原始检索单元。
                  </div>
                  <template v-if="searchForm.expansion_enabled">
                    <div class="adv-row">
                      <span class="adv-label">窗口扩窗</span>
                      <el-switch v-model="searchForm.expansion_include_window" size="small" />
                    </div>
                    <div class="adv-row">
                      <span class="adv-label">父子回带</span>
                      <el-switch v-model="searchForm.expansion_include_parent" size="small" />
                    </div>
                    <div class="adv-row">
                      <span class="adv-label">层级双向</span>
                      <el-switch v-model="searchForm.expansion_include_hierarchical" size="small" />
                    </div>
                  </template>
                </div>

                <!-- Rerank -->
                <div class="advanced-section">
                  <div class="section-title">重排序</div>
                  <div class="adv-row">
                    <span class="adv-label">启用 Rerank</span>
                    <el-switch v-model="searchForm.rerank_enabled" size="small" />
                  </div>
                  <div class="adv-row">
                    <span class="adv-label">数量</span>
                    <el-input-number
                      v-model="searchForm.rerank_top_k"
                      :min="1"
                      :max="20"
                      :disabled="!searchForm.rerank_enabled"
                      size="small"
                    />
                  </div>
                  <div class="adv-row">
                    <span class="adv-label">模型</span>
                    <el-select
                      v-model="searchForm.rerank_model"
                      :disabled="!searchForm.rerank_enabled"
                      placeholder="默认"
                      clearable
                      size="small"
                      style="flex: 1"
                    >
                      <el-option
                        v-for="m in availableRerankModels"
                        :key="m"
                        :label="m"
                        :value="m"
                      />
                    </el-select>
                  </div>
                </div>

                <!-- LLM -->
                <div class="advanced-section">
                  <div class="section-title">LLM</div>
                  <div class="adv-row">
                    <span class="adv-label">温度</span>
                    <el-slider
                      v-model="searchForm.llm_temperature"
                      :min="0"
                      :max="2"
                      :step="0.1"
                      :disabled="!searchForm.llm_enabled"
                      show-input
                      :show-input-controls="false"
                    />
                  </div>
                  <div class="adv-row">
                    <span class="adv-label">Top P</span>
                    <el-slider
                      v-model="searchForm.llm_top_p"
                      :min="0"
                      :max="1"
                      :step="0.1"
                      :disabled="!searchForm.llm_enabled"
                      show-input
                      :show-input-controls="false"
                    />
                  </div>
                </div>

                <!-- 查询改写 -->
                <div class="advanced-section">
                  <div class="section-title">查询改写</div>
                  <div class="adv-row">
                    <span class="adv-label">策略</span>
                    <el-select v-model="searchForm.qrw_strategy" size="small" style="flex: 1">
                      <el-option label="不启用" value="" />
                      <el-option label="HyDE" value="hyde" />
                      <el-option label="子问题拆分" value="sub_query" />
                    </el-select>
                  </div>
                  <div v-if="searchForm.qrw_strategy" class="adv-row">
                    <span class="adv-label">模型</span>
                    <el-select
                      v-model="searchForm.qrw_llm_model"
                      placeholder="默认"
                      clearable
                      size="small"
                      style="flex: 1"
                    >
                      <el-option v-for="m in availableLlmModels" :key="m" :label="m" :value="m" />
                    </el-select>
                  </div>
                  <template v-if="searchForm.qrw_strategy === 'sub_query'">
                    <div class="adv-row">
                      <span class="adv-label">子问题数</span>
                      <el-input-number
                        v-model="searchForm.qrw_sub_query_count"
                        :min="2"
                        :max="5"
                        size="small"
                      />
                    </div>
                    <div class="adv-row">
                      <span class="adv-label">合并方式</span>
                      <el-select
                        v-model="searchForm.qrw_sub_query_merge_mode"
                        size="small"
                        style="flex: 1"
                      >
                        <el-option label="RRF 融合" value="rrf" />
                        <el-option label="分数取最大" value="score" />
                      </el-select>
                    </div>
                  </template>
                  <!-- HyDE 策略提示词暂不支持自定义 -->
                </div>

                <el-button size="small" @click="handleReset" style="width: 100%"
                  >重置默认</el-button
                >
              </el-collapse-item>
            </el-collapse>
          </aside>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 知识检索页（专家检索入口）：/home/spaces/:id/search。
 *
 * 左结果右参数三区布局：默认三档预设（语义/混合/AI 问答，消费侧降复杂度），
 * 「专家模式」打开后恢复 9 种检索模式直选与高级参数墙（四路权重 / Rerank /
 * LLM / 查询改写）。结果卡片与 AI 回答面板为共享组件（含关键词高亮）；
 * wiki_page 命中卡片可点击直达对应 Wiki 页面；支持 ?q= 深链自动检索。
 */

import { ref, reactive, computed, onMounted, nextTick, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Search, ArrowDown, Collection } from '@element-plus/icons-vue'
import { knowledgeBaseApi, searchApi, documentApi } from '@/api/knowledge'
import { useSpaceStore } from '@/stores/space'
import { trackCitationClick } from '@/api/knowledge/spaceStats'
import { SearchAnswerPanel, SearchResultCard } from '@/components/knowledge'
import type { KnowledgeBase, SearchMode, SearchResultItem, SearchResponse } from '@/api/types'
import EmptyState from '@/components/common/EmptyState.vue'
import { SEARCH_PRESETS, getPreset, type SearchPresetKey } from '@/utils/searchModes'

const route = useRoute()
const router = useRouter()

const spaceId = computed(() => Number(route.params.id))
// ===== 三档预设与专家模式 =====
// 默认三档（语义/混合/AI 问答）映射 9 模式；专家模式直选原始模式 + 高级参数墙。
// 关闭专家模式时按当前预设档回写（显式降级，不保留专家选择的 question_* 等模式）。
const expertMode = ref(false)
const presetKey = ref<SearchPresetKey>('hybrid')

function applyPreset(key: SearchPresetKey) {
  const preset = getPreset(key)
  searchForm.search_mode = preset.mode
  searchForm.llm_enabled = preset.llmEnabled
}

watch(presetKey, (key) => applyPreset(key))
watch(expertMode, (on) => {
  if (!on) applyPreset(presetKey.value)
})

function openWikiResult(result: SearchResultItem) {
  const meta = (result.metadata as Record<string, unknown> | null) ?? {}
  const slug = typeof meta.wiki_slug === 'string' ? meta.wiki_slug : ''
  if (!slug) return
  // 命中被点击核验 → 引用点击埋点（旁路记账，失败静默）
  trackCitationClick(spaceId.value, result, searchForm.query ?? '')
  void router.push({
    path: `/home/spaces/${spaceId.value}/knowledge-bases/${result.kb_id}/wiki`,
    query: { page: slug },
  })
}

// ===== 批次④：chunk 区间回跳播放（父级单实例；卡片发 play 事件） =====
// 音频：服务端切片取 blob；视频：走 /stream Range 流式 + #t= 媒体片段定区间
// （video 元素同样带不上 Authorization 头，复用 stream 端点的 query token）
const playingClipKey = ref<string | null>(null)
const playingClipUrl = ref<string | null>(null)
const playingIsVideo = ref(false)

function clipKeyOf(result: SearchResultItem): string {
  const meta = (result.metadata as Record<string, unknown> | null) ?? {}
  return `${result.document_id}:${meta.start_time ?? ''}`
}

async function playClip(result: SearchResultItem) {
  const meta = (result.metadata as Record<string, unknown> | null) ?? {}
  if (meta.start_time == null) return
  const key = clipKeyOf(result)
  // 已在播放同一段 → 再次点击停止
  if (playingClipKey.value === key) {
    stopClip()
    return
  }
  // 片段播放也是命中被点击核验 → 引用点击埋点（旁路记账，失败静默）
  trackCitationClick(spaceId.value, result, searchForm.query ?? '')
  const start = Number(meta.start_time)
  const end = Number(meta.end_time ?? start + 30)
  if (result.chunk_type === 'video') {
    // 视频：不切片（ffmpeg 切视频延迟大），#t= 起止由浏览器在流上 seek
    if (playingClipUrl.value) window.URL.revokeObjectURL(playingClipUrl.value)
    const base = documentApi.getVideoStreamUrl(spaceId.value, result.kb_id, result.document_id)
    playingClipUrl.value = `${base}#t=${start},${end}`
    playingIsVideo.value = true
    playingClipKey.value = key
    return
  }
  try {
    const url = await documentApi.getAudioClipBlobUrl(
      spaceId.value,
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

const searching = ref(false)
const hasSearched = ref(false)
// 高级参数全部平铺可见（走查反馈：配置不应藏在专家模式里）
const advancedCollapsed = ref<string[]>(['advanced'])
const knowledgeBases = ref<KnowledgeBase[]>([])

// ===== 检索范围：跨空间选库（空间 → 库联动；选中即 replace 路由） =====
const spaceStore = useSpaceStore()
const scopeSpaceId = ref<number | null>(Number(route.params.id) || null)
const scopeKbId = ref<number | null>((route.query.kbId as string) ? Number(route.query.kbId) : null)
const scopeKbs = ref<KnowledgeBase[]>([])
const scopeKbLoading = ref(false)

/** 切空间：拉该空间活跃库列表（清空库选择，等用户选库后路由切换） */
async function handleScopeSpaceChange(sid: number) {
  scopeKbId.value = null
  scopeKbs.value = []
  if (!sid) return
  scopeKbLoading.value = true
  try {
    const data = await knowledgeBaseApi.getKnowledgeBases(sid)
    scopeKbs.value = (data.items || []).filter(
      (kb): kb is KnowledgeBase => kb && typeof kb.id !== 'undefined' && kb.status === 1,
    )
    // 该空间只有一个库时直接选中，少一步
    if (scopeKbs.value.length === 1) handleScopeKbChange(scopeKbs.value[0]!.id)
  } finally {
    scopeKbLoading.value = false
  }
}

/** 选库：replace 路由（router-view key 含 kbId，本页重挂载按新范围重拉） */
function handleScopeKbChange(kbid: number) {
  if (!kbid || !scopeSpaceId.value) return
  void router.replace(`/home/spaces/${scopeSpaceId.value}/search?kbId=${kbid}`)
}

/** 初始化范围空间下拉数据源 + 与路由同步初始库列表 */
async function initScope() {
  if (!spaceStore.spaces.length) {
    try {
      await spaceStore.fetchSpaces()
    } catch {
      // 失败时下拉仅显示当前空间范围
    }
  }
  const sid = Number(route.params.id) || scopeSpaceId.value
  if (!sid) return
  scopeSpaceId.value = sid
  scopeKbLoading.value = true
  try {
    const data = await knowledgeBaseApi.getKnowledgeBases(sid)
    scopeKbs.value = (data.items || []).filter(
      (kb): kb is KnowledgeBase => kb && typeof kb.id !== 'undefined' && kb.status === 1,
    )
  } finally {
    scopeKbLoading.value = false
  }
}
const searchModes = ref<SearchMode[]>([])
const searchResults = ref<SearchResultItem[]>([])

/** 命中分无区分度（融合归一后全部同顶格）时不展示百分比假信号 */
const scoreUniform = computed(() => {
  const arr = searchResults.value
  if (!arr || arr.length < 2) return false
  const scores = arr.map((r) => r.score)
  return Math.max(...scores) - Math.min(...scores) < 1e-6
})
const totalResults = ref(0)
const elapsedMs = ref(0)

/** 耗时展示：秒级一位小数 / 毫秒取整（与全局检索同口径，不裸露浮点） */
const elapsedLabel = computed(() => {
  const ms = elapsedMs.value
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms)}ms`
})
const cached = ref(false)
const modeFallback = ref(false)
const availableLlmModels = ref<string[]>([])
const availableRerankModels = ref<string[]>([])
const defaultLlmModel = ref('')
const defaultRerankModel = ref('')
const rewrittenQueries = ref<string[] | null>(null)

// 查询改写两种形态：单条 = HyDE 假设文档（整段长文本，限高可展开）；
// 多条 = 子问题拆分（短句列表）。无改写时后端返回 null。
const rewriteExpanded = ref(false)
const rewriteTruncated = ref(false)
const rewriteTextEl = ref<HTMLElement | null>(null)
const rewriteIsDocument = computed(() => (rewrittenQueries.value?.length ?? 0) === 1)

/** 实测假设文档是否被 3 行截断（scrollHeight > clientHeight），截断才显示展开按钮。 */
async function measureRewriteTruncation() {
  rewriteTruncated.value = false
  await nextTick()
  const el = rewriteTextEl.value
  if (!el) return
  rewriteTruncated.value = el.scrollHeight > el.clientHeight + 1
}
const llmAnswer = ref<string | null>(null)
const answerModel = ref<string | null>(null)
const answerElapsedMs = ref<number | null>(null)
const answerError = ref<string | null>(null)
const originalMode = ref<string | null>(null)

// 默认检索参数
const defaultSearchForm = {
  kb_id: null as number | null,
  query: '',
  tags: [] as string[],
  search_mode: 'content_hybrid',
  top_k: 10,
  vector_weight: 0.7,
  bm25_weight: 0.3,
  content_weight: 0.6,
  question_weight: 0.4,
  rrf_k: 60,
  score_threshold: 0,
  rerank_enabled: false,
  rerank_top_k: 3,
  rerank_model: '',
  llm_enabled: false,
  llm_model: '',
  llm_temperature: 0.7,
  llm_top_p: 0.9,
  qrw_strategy: '',
  qrw_sub_query_count: 3,
  qrw_sub_query_merge_mode: 'rrf' as 'rrf' | 'score',
  qrw_llm_model: '',
  use_cache: true,
  fallback_on_unavailable: true,
  expansion_enabled: true,
  expansion_include_window: true,
  expansion_include_parent: true,
  expansion_include_hierarchical: true,
}

const searchForm = reactive({ ...defaultSearchForm })

/** 拉取空间知识库列表并默认选中第一个，联动加载该库的检索模式。 */
async function fetchKnowledgeBases() {
  try {
    const data = await knowledgeBaseApi.getKnowledgeBases(spaceId.value)
    knowledgeBases.value = (data.items || []).filter(
      (kb): kb is KnowledgeBase => kb && typeof kb.id !== 'undefined',
    )

    if (knowledgeBases.value.length > 0 && !searchForm.kb_id) {
      searchForm.kb_id = knowledgeBases.value[0]!.id
      fetchSearchModes()
      fetchKbTags()
    }
  } catch {
    ElMessage.error('获取知识库列表失败')
  }
}

const kbTagOptions = ref<{ tag: string; count: number }[]>([])

/** 拉取当前知识库的标签聚合（KB 级作用域），供标签筛选器取值。 */
async function fetchKbTags() {
  if (!searchForm.kb_id) return
  try {
    const data = await documentApi.getKbTags(spaceId.value, searchForm.kb_id)
    kbTagOptions.value = data.items || []
  } catch {
    kbTagOptions.value = []
  }
}

/** 拉取当前知识库可用的检索模式列表与 LLM/Rerank 模型配置（含默认模型）。 */
async function fetchSearchModes() {
  if (!searchForm.kb_id) return

  try {
    const data = await searchApi.getSearchModes(spaceId.value, searchForm.kb_id)
    searchModes.value = data.modes || []
  } catch (e) {
    console.error('获取检索模式失败:', e)
    ElMessage.error('获取检索模式失败，请检查知识库状态')
  }

  try {
    const config = await searchApi.getModelConfig(spaceId.value, searchForm.kb_id)
    availableLlmModels.value = config.available_llm_models || []
    availableRerankModels.value = config.available_rerank_models || []
    defaultLlmModel.value = config.default_llm_model || ''
    defaultRerankModel.value = config.default_rerank_model || ''
  } catch (e) {
    console.error('获取模型配置失败:', e)
  }
}

function handleKbChange() {
  fetchKbTags()
  fetchSearchModes()
}

function handleReset() {
  const kbId = searchForm.kb_id
  Object.assign(searchForm, { ...defaultSearchForm, kb_id: kbId })
  // 预设档复位到混合（与 defaultSearchForm 的 content_hybrid + llm off 对齐）
  presetKey.value = 'hybrid'
}

/** 组装完整检索请求（权重/Rerank/LLM/查询改写按开关条件性携带）并渲染结果与 AI 回答。 */
async function handleSearch() {
  if (!searchForm.kb_id || !searchForm.query.trim()) {
    ElMessage.warning('请选择知识库并输入查询内容')
    return
  }

  searching.value = true
  hasSearched.value = true

  const queryRewrite = searchForm.qrw_strategy
    ? {
        strategy: searchForm.qrw_strategy as 'hyde' | 'sub_query',
        ...(searchForm.qrw_strategy === 'sub_query'
          ? {
              sub_query_count: searchForm.qrw_sub_query_count,
              sub_query_merge_mode: searchForm.qrw_sub_query_merge_mode,
            }
          : {}),
        ...(searchForm.qrw_llm_model ? { llm_model: searchForm.qrw_llm_model } : {}),
      }
    : undefined

  try {
    const data: SearchResponse = await searchApi.search(spaceId.value, searchForm.kb_id, {
      query: searchForm.query,
      search_mode: searchForm.search_mode,
      top_k: searchForm.top_k,
      filters: searchForm.tags.length ? { tags: searchForm.tags } : undefined,
      weights: {
        vector_weight: searchForm.vector_weight,
        bm25_weight: searchForm.bm25_weight,
        content_weight: searchForm.content_weight,
        question_weight: searchForm.question_weight,
        rrf_k: searchForm.rrf_k,
      },
      score_threshold: searchForm.score_threshold,
      rerank: {
        enabled: searchForm.rerank_enabled,
        top_k: searchForm.rerank_top_k,
        model: searchForm.rerank_model || undefined,
      },
      llm: searchForm.llm_enabled
        ? {
            enabled: true,
            ...(searchForm.llm_model ? { model: searchForm.llm_model } : {}),
            temperature: searchForm.llm_temperature,
            top_p: searchForm.llm_top_p,
          }
        : undefined,
      query_rewrite: queryRewrite,
      use_cache: searchForm.use_cache,
      fallback_on_unavailable: searchForm.fallback_on_unavailable,
      expansion: {
        enabled: searchForm.expansion_enabled,
        include_window: searchForm.expansion_include_window,
        include_parent: searchForm.expansion_include_parent,
        include_hierarchical: searchForm.expansion_include_hierarchical,
      },
    })

    searchResults.value = data.results || []
    totalResults.value = data.total || 0
    elapsedMs.value = data.elapsed_ms || 0
    cached.value = data.cached || false
    modeFallback.value = data.mode_fallback || false
    rewrittenQueries.value = data.rewritten_queries || null
    rewriteExpanded.value = false
    if (rewrittenQueries.value) void measureRewriteTruncation()
    llmAnswer.value = data.answer || null
    answerModel.value = data.answer_model || null
    answerElapsedMs.value = data.answer_elapsed_ms || null
    answerError.value = null
    originalMode.value = data.original_mode || null
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
    searchResults.value = []
    llmAnswer.value = null
    answerModel.value = null
    answerElapsedMs.value = null
    answerError.value = null
    originalMode.value = null
  } finally {
    searching.value = false
  }
}

onMounted(async () => {
  await fetchKnowledgeBases()
  void initScope()
  // ?q= 深链：门户/顶栏带查询直达时自动执行（等 KB 默认选中就绪）
  const raw = route.query.q
  const q = Array.isArray(raw) ? raw[0] : raw
  if (q && q.trim()) {
    searchForm.query = q.trim()
    void handleSearch()
  }
})
</script>

<style scoped>
/* ===== Root Layout ===== */
.search-view {
  height: 100%;
}

/* ===== KB Layout: Sidebar + Content ===== */
.kb-layout {
  display: flex;
  height: 100%;
}

/* ===== Right Content ===== */
.kb-content {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

/* ===== Top: Search Query Bar ===== */
.search-query-bar {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-4);
  border-bottom: 1px solid var(--color-border);
  background: var(--color-bg-card);
  flex-shrink: 0;
}

/* 标签筛选：并入检索行（输入框与检索按钮之间），collapse-tags 保持紧凑 */
.tags-filter-select {
  width: 220px;
  flex-shrink: 0;
}

/* 下拉选项：tag 图标 + 名称 + 计数右对齐（计数弱化） */
.tags-option-icon {
  margin-right: 6px;
  vertical-align: -2px;
  color: var(--color-text-muted);
}

.tags-option-count {
  float: right;
  color: var(--color-text-faint);
  font-size: var(--text-xs);
  padding-left: var(--space-3);
}

.query-input {
  flex: 1;
}

.query-input :deep(.el-textarea__inner) {
  border-radius: var(--radius-lg);
  font-size: var(--text-sm);
  line-height: 1.5;
  padding: 8px 14px;
}

.query-search-btn {
  flex-shrink: 0;
  height: 38px;
  border-radius: var(--radius-lg);
  font-weight: var(--weight-semibold);
  padding: 0 var(--space-5);
}

/* ===== Below: Results + Params ===== */
.search-body {
  display: flex;
  flex: 1;
  overflow: hidden;
}

/* ===== Main: Search Results ===== */
.search-main {
  flex: 1;
  overflow-y: auto;
  padding: var(--space-5);
  background: var(--color-bg);
}

/* ===== Right: Search Params ===== */
.search-params {
  width: 280px;
  flex-shrink: 0;
  background: var(--color-bg-card);
  border-left: 1px solid var(--color-border);
  display: flex;
  flex-direction: column;
  overflow-y: auto;
}

.param-section {
  padding: var(--space-3) var(--space-4);
  border-bottom: 1px solid var(--color-border);
}

.param-section-label {
  display: block;
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  color: var(--color-text-muted);
  text-transform: uppercase;
  margin-bottom: var(--space-2);
}

.param-full-select {
  width: 100%;
}

/* Param rows */
.param-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.param-label {
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
}

.param-value {
  font-size: var(--text-xs);
  color: var(--color-text-muted);
  font-weight: var(--weight-medium);
  min-width: 32px;
  text-align: right;
}

/* Params collapse (advanced) */
.params-collapse {
  border: none;
  border-bottom: 1px solid var(--color-border);
}

.params-collapse :deep(.el-collapse-item__header) {
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  color: var(--color-text-muted);
  text-transform: uppercase;
  padding: 0 var(--space-4);
  height: 44px;
  background: transparent;
  border: none;
}

.params-collapse :deep(.el-collapse-item__wrap) {
  background: transparent;
  border: none;
}

.params-collapse :deep(.el-collapse-item__content) {
  padding: 0 var(--space-4) var(--space-4);
}

/* Advanced sections inside collapse */
.advanced-section {
  margin-bottom: var(--space-3);
}

.section-title {
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  color: var(--color-text-secondary);
  margin-bottom: var(--space-2);
  padding-bottom: var(--space-1);
  padding-left: var(--space-2);
  border-bottom: 1px solid var(--color-border);
  border-left: 3px solid var(--color-primary);
}

.adv-row {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}

.adv-row .adv-label {
  font-size: var(--text-xs);
  color: var(--color-text-muted);
  white-space: nowrap;
  min-width: 60px;
}

.adv-row :deep(.el-slider) {
  flex: 1;
}

/* 扩展开关下的小字说明：与 adv-row 同缩进，两行内自动换行 */
.expansion-hint {
  margin: 0 0 var(--space-2);
  padding-left: 0;
  font-size: 11px;
  line-height: 1.5;
  color: var(--color-text-muted);
  overflow-wrap: anywhere;
}

/* Results header */
.results-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--space-4);
}

.results-header h3 {
  margin: 0;
  font-size: var(--text-lg);
  font-weight: var(--weight-semibold);
  font-family: var(--font-display);
}

.results-meta {
  font-size: var(--text-sm);
  color: var(--color-text-muted);
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

/* Query rewrite panel：白卡浅边中性面——紧邻的 AI 回答已用 primary 左边框，
   这里若再用蓝 tint 面积过半；accent 留给展开按钮与序号 */
.rewrite-panel {
  margin-bottom: var(--space-4);
  padding: var(--space-3) var(--space-4);
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
}

.rewrite-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}

.rewrite-label {
  font-size: var(--text-xs);
  /* muted 档而非 faint：12px 小字须过 4.5:1（faint light 下仅 3.36:1，评审 P2） */
  color: var(--color-text-muted);
  font-weight: var(--weight-medium);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rewrite-toggle {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
  border: none;
  background: none;
  padding: 2px 4px;
  font-size: var(--text-xs);
  color: var(--color-primary);
  cursor: pointer;
  border-radius: var(--radius-sm);
  transition: background var(--transition-fast);
}

.rewrite-toggle:hover {
  background: var(--color-bg-hover);
}

.rewrite-toggle .el-icon {
  font-size: 12px;
  transition: transform var(--transition-fast);
}

.rewrite-toggle.is-expanded .el-icon {
  transform: rotate(180deg);
}

/* HyDE 假设文档：3 行截断，展开后不限高 */
.rewrite-doc {
  margin: 0;
  font-size: var(--text-sm);
  line-height: 1.6;
  color: var(--color-text-secondary);
  overflow-wrap: anywhere;
  white-space: pre-line;
}

.rewrite-doc.is-clamped {
  display: -webkit-box;
  -webkit-line-clamp: 3;
  line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* Sub query：序号 chip 行，中性边框，压缩时折行且单条内部不换行 */
.rewrite-queries {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
}

.rewrite-query-chip {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
  max-width: 100%;
  padding: 3px 10px 3px 4px;
  background: var(--color-bg);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-full);
}

.rewrite-query-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  flex-shrink: 0;
  border-radius: var(--radius-full);
  background: var(--color-primary-muted);
  color: var(--color-primary);
  font-size: 11px;
  font-weight: var(--weight-medium);
}

.rewrite-query-text {
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* Results list */
.results-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

/* 三档预设按钮组：全宽分段控件 */
.preset-group {
  width: 100%;
  display: flex;
}

.preset-group :deep(.el-radio-button) {
  flex: 1;
}

.preset-group :deep(.el-radio-button__inner) {
  width: 100%;
  padding: 6px 0;
  font-size: var(--text-xs);
}

/* 专家模式行：分段控件/模式下拉与开关同区收尾 */
.expert-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: var(--space-2);
}

.expert-label {
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
}

/* AI 回答失败降级提示（生成失败不挡检索结果） */
.answer-error-alert {
  margin-bottom: var(--space-4);
}

/* Search empty state (before search) */
.search-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  height: 100%;
  gap: var(--space-3);
}

.search-empty-title {
  font-size: var(--text-lg);
  font-weight: var(--weight-semibold);
  color: var(--color-text-muted);
  margin: 0;
}

.search-empty-desc {
  font-size: var(--text-sm);
  color: var(--color-text-faint);
  margin: 0;
}
</style>
