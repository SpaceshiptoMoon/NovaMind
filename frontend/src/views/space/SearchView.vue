<template>
  <div class="search-view">
    <!-- 命令条：检索后出现（空态时由主区大输入接管主动作），整宽白带 + 居中内容栅格 -->
    <div v-if="hasSearched" class="query-bar">
      <div class="query-bar-inner">
        <el-input
          v-model="searchForm.query"
          placeholder="输入查询内容，按 Enter 检索..."
          maxlength="2000"
          clearable
          class="query-input"
          @keydown.enter.exact.prevent="handleSearch"
        >
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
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
          {{ searching ? '检索中...' : '检索' }}
        </el-button>
      </div>
    </div>

    <!-- 下方：结果 + 参数（居中栅格；参数栏为灰底上的白卡，与文档详情侧栏同语言） -->
    <div class="search-body">
      <div class="search-body-inner">
        <!-- ====== 主区：检索结果 / 空态 hero ====== -->
        <main class="search-main" :class="{ 'is-empty': !hasSearched }">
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
                @locate="locateResult"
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
            <el-button @click="handleResetAll">重置检索</el-button>
          </EmptyState>

          <!-- 未检索：检索首页（居中大输入 + 贴合检索钮为主动作，Enter 与命令条同一处理） -->
          <div v-else class="search-hero">
            <p class="hero-kicker">知识检索</p>
            <h1 class="hero-title">向知识库提问</h1>
            <p v-if="currentKb" class="hero-scope">
              正在检索 {{ currentKb.name
              }}<template v-if="currentKb.stats?.document_count != null"
                > · {{ currentKb.stats.document_count }} 篇文档</template
              >
            </p>
            <p v-else-if="noSpaces" class="hero-scope">还没有知识空间——创建一个，再来检索</p>
            <p v-else class="hero-scope is-warn">当前空间暂无活跃知识库，请先在右侧选择检索范围</p>
            <div class="hero-input-row">
              <el-input
                ref="heroInputRef"
                v-model="searchForm.query"
                placeholder="输入问题，按 Enter 检索..."
                maxlength="2000"
                clearable
                class="hero-input"
                :disabled="!currentKb"
                @keydown.enter.exact.prevent="handleSearch"
              >
                <template #prefix><el-icon><Search /></el-icon></template>
              </el-input>
              <el-button
                type="primary"
                :loading="searching"
                :disabled="!currentKb || !searchForm.query.trim()"
                class="hero-search-btn"
                @click="handleSearch"
              >
                检索
              </el-button>
            </div>
            <button
              v-if="noSpaces"
              type="button"
              class="t t-pri hero-cta"
              @click="router.push('/home/spaces')"
            >
              ＋ 新建知识空间
            </button>
            <div v-if="kbTagOptions.length && currentKb" class="hero-tags">
              <span class="hero-tags-label">按标签过滤</span>
              <button
                v-for="opt in kbTagOptions.slice(0, 6)"
                :key="opt.tag"
                type="button"
                class="hero-tag"
                :class="{ on: searchForm.tags.includes(opt.tag) }"
                @click="toggleHeroTag(opt.tag)"
              >
                {{ opt.tag }}
                <span class="hero-tag-count">{{ opt.count }}</span>
              </button>
            </div>
            <p class="hero-hint">支持关键字 / 语义 / 混合等九种检索模式，可在右侧调整参数</p>
          </div>
        </main>

        <!-- ====== 右侧：检索参数（白卡） ====== -->
        <aside class="search-params">
          <!-- 检索范围：空间 → 该空间下的知识库（选中即路由切换，路由回同步检索目标） -->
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

          <!-- 检索模式：九种模式分组直选（内容/问题/全字段 × 全文/向量/混合），
               模式可用性由 getSearchModes 按 KB 能力裁定，不可用自动降级 -->
          <div class="param-section">
            <label class="param-section-label">检索模式</label>
            <el-select
              v-model="searchForm.search_mode"
              filterable
              placeholder="选择检索模式"
              class="param-full-select"
            >
              <el-option-group v-for="g in groupedModes" :key="g.label" :label="g.label">
                <el-option
                  v-for="mode in g.modes"
                  :key="mode.mode"
                  :label="mode.label"
                  :value="mode.mode"
                  :title="mode.description"
                />
              </el-option-group>
            </el-select>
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

          <!-- LLM 开关 + 模型 + 采样参数（关闭时不露禁用控件，留一行说明） -->
          <div class="param-section">
            <div class="param-row">
              <span class="param-label">LLM 回答</span>
              <el-switch v-model="searchForm.llm_enabled" size="small" />
            </div>
            <template v-if="searchForm.llm_enabled">
              <el-select
                v-model="searchForm.llm_model"
                placeholder="默认模型"
                clearable
                size="small"
                class="param-full-select"
                style="margin-top: var(--space-2)"
              >
                <el-option v-for="m in availableLlmModels" :key="m" :label="m" :value="m" />
              </el-select>
              <div class="adv-row llm-tune-row">
                <span class="adv-label">温度</span>
                <el-slider
                  v-model="searchForm.llm_temperature"
                  :min="0"
                  :max="2"
                  :step="0.1"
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
                  show-input
                  :show-input-controls="false"
                />
              </div>
            </template>
            <div v-else class="param-hint">开启后由大模型生成直接回答，可指定模型与采样参数</div>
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
                      <span class="adv-label">窗口扩展</span>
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
</template>

<script setup lang="ts">
/**
 * 知识检索页（专家检索入口）：/home/spaces/:id/search 与无空间首页
 * /home/spaces/search（SearchHome，零空间账号引导建空间，有空间自动重定向）。
 *
 * 检索首页范式：未检索时主区是居中大输入 + 贴合检索钮（hero），检索后查询框
 * 降级为顶部命令条，结果流与右侧参数白卡同栅格展开；检索模式九种全量直选
 * （关键字/向量/混合 × 内容/问题/全字段，选项附后端描述，AI 问答 = 混合 +
 * LLM 回答开关组合），高级参数收在「高级设置」折叠（LLM 采样参数归拢在顶部
 * 开关区）。检索范围（空间/库）以路由为唯一事实源：?kbId= 回写
 * searchForm.kb_id，切换范围即重置上一轮会话。结果卡片与 AI 回答面板为共享
 * 组件（含关键词高亮）；wiki_page 命中卡片可点击直达对应 Wiki 页面；支持
 * ?q= 深链自动检索。
 */

import { ref, reactive, computed, onMounted, nextTick, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type InputInstance } from 'element-plus'
import { Search, ArrowDown, Collection } from '@element-plus/icons-vue'
import { knowledgeBaseApi, searchApi, documentApi } from '@/api/knowledge'
import { useSpaceStore } from '@/stores/space'
import { useUserStore } from '@/stores/user'
import { trackCitationClick } from '@/api/knowledge/spaceStats'
import { SearchAnswerPanel, SearchResultCard } from '@/components/knowledge'
import type { KnowledgeBase, SearchMode, SearchResultItem, SearchResponse } from '@/api/types'
import EmptyState from '@/components/common/EmptyState.vue'

const route = useRoute()
const router = useRouter()

const spaceId = computed(() => Number(route.params.id))

/** 命中定位：跳文档详情带 chunk_id，详情页反查位置并滚动高亮（也是命中核验埋点） */
function locateResult(result: SearchResultItem) {
  trackCitationClick(spaceId.value, result, searchForm.query ?? '')
  void router.push(
    `/home/spaces/${spaceId.value}/documents/${result.document_id}?kbId=${result.kb_id}&chunk_id=${result.chunk_id}`,
  )
}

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
    // 视频：不切片（ffmpeg 切视频延迟大），#t= 起止由浏览器在流上 seek；
    // 先取播放票据再拼 URL（H-03），失败提示且不改变当前播放态
    try {
      const base = await documentApi.getVideoStreamUrl(spaceId.value, result.kb_id, result.document_id)
      if (playingClipUrl.value) window.URL.revokeObjectURL(playingClipUrl.value)
      playingClipUrl.value = `${base}#t=${start},${end}`
      playingIsVideo.value = true
      playingClipKey.value = key
    } catch {
      ElMessage.error('视频片段获取失败')
    }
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
// 高级参数墙默认收起（用户反馈：整墙平铺太丑）；顶部四组（范围/模式/阈值/LLM）
// 保持常驻，工程参数点开高级设置再看
const advancedCollapsed = ref<string[]>([])

// ===== 检索范围：跨空间选库（空间 → 库联动；路由为唯一事实源） =====
const spaceStore = useSpaceStore()
const userStore = useUserStore()
const scopeSpaceId = ref<number | null>(Number(route.params.id) || null)
const scopeKbId = ref<number | null>(route.query.kbId ? Number(route.query.kbId) : null)
const scopeKbs = ref<KnowledgeBase[]>([])
const scopeKbLoading = ref(false)
/** 已拉过库列表的空间 id：路由回同步时同空间免重复请求 */
let scopeLoadedFor: number | null = null

/** 当前检索目标库（hero 范围行与输入禁用态消费） */
const currentKb = computed(() => scopeKbs.value.find((k) => k.id === searchForm.kb_id) ?? null)

/** 零空间账号判定（首次空间列表拉取完成后才生效，避免误判引导） */
const spacesReady = ref(false)
const noSpaces = computed(() => spacesReady.value && spaceStore.spaces.length === 0)

/** 拉取空间下活跃库列表（同空间复用缓存，切空间先清再拉） */
async function ensureScopeKbs(sid: number) {
  if (scopeLoadedFor === sid) return
  scopeKbLoading.value = true
  try {
    const data = await knowledgeBaseApi.getKnowledgeBases(sid)
    scopeKbs.value = (data.items || []).filter(
      (kb): kb is KnowledgeBase => kb && typeof kb.id !== 'undefined' && kb.status === 1,
    )
    scopeLoadedFor = sid
  } catch {
    scopeKbs.value = []
    scopeLoadedFor = null
  } finally {
    scopeKbLoading.value = false
  }
}

/** 切空间：先拉该空间库列表供下拉展示（单库自动选中 → 路由回同步接管后续） */
async function handleScopeSpaceChange(sid: number) {
  scopeKbId.value = null
  scopeKbs.value = []
  scopeLoadedFor = null
  if (!sid) return
  await ensureScopeKbs(sid)
  // 该空间只有一个库时直接选中，少一步
  if (scopeKbs.value.length === 1) handleScopeKbChange(scopeKbs.value[0]!.id)
}

/** 选库：replace 路由，由路由 watch 回同步检索目标 */
function handleScopeKbChange(kbid: number) {
  if (!kbid || !scopeSpaceId.value) return
  void router.replace(`/home/spaces/${scopeSpaceId.value}/search?kbId=${kbid}`)
}

/**
 * 路由 → 检索目标回同步：kbId 优先取 URL，否则落到第一个活跃库。
 * 目标变化即重置上一轮会话并重拉标签/模式——范围选择器与实际检索目标由此强绑定。
 * 无空间上下文（SearchHome）时：有空间自动去最近/首个空间的检索页，零空间停留引导。
 */
async function syncScopeFromRoute() {
  if (!spaceStore.spaces.length) {
    try {
      await spaceStore.fetchSpaces()
    } catch {
      // 拉取失败时范围下拉仅有占位；零空间引导不误判（spacesReady 已置真）
    }
  }
  spacesReady.value = true
  const sid = Number(route.params.id) || null
  if (!sid) {
    const uid = userStore.getUserIdFromToken()
    const lastId = uid != null ? spaceStore.getLastSpaceId(uid) : null
    const target = spaceStore.spaces.find((s) => s.id === lastId) ?? spaceStore.spaces[0]
    if (target) void router.replace(`/home/spaces/${target.id}/search`)
    return
  }
  scopeSpaceId.value = sid
  await ensureScopeKbs(sid)
  const raw = route.query.kbId
  const routeKbId = Number(Array.isArray(raw) ? raw[0] : raw)
  scopeKbId.value = scopeKbs.value.some((k) => k.id === routeKbId)
    ? routeKbId
    : (scopeKbs.value[0]?.id ?? null)
  const nextKbId = scopeKbId.value
  if (nextKbId !== searchForm.kb_id) {
    searchForm.kb_id = nextKbId
    resetSession()
    fetchKbTags()
    fetchSearchModes()
  }
}

watch(
  () => [route.params.id, route.query.kbId],
  () => {
    void syncScopeFromRoute()
  },
)

/** 上一轮会话清空：结果、回答、改写与播放中的片段（范围切换/重置检索共用） */
function resetSession() {
  searchResults.value = []
  totalResults.value = 0
  elapsedMs.value = 0
  cached.value = false
  modeFallback.value = false
  rewrittenQueries.value = null
  rewriteExpanded.value = false
  llmAnswer.value = null
  answerModel.value = null
  answerElapsedMs.value = null
  answerError.value = null
  originalMode.value = null
  hasSearched.value = false
  stopClip()
}

/** hero 标签 chip 开关：与命令条标签筛选同一数据源（多选 OR） */
function toggleHeroTag(tag: string) {
  const i = searchForm.tags.indexOf(tag)
  if (i >= 0) searchForm.tags.splice(i, 1)
  else searchForm.tags.push(tag)
}

const searchModes = ref<SearchMode[]>([])

/** 九模式按字段维度分组（内容/问题/全字段）：下拉分组展示，行保持单行紧凑 */
const groupedModes = computed(() => {
  const prefixLabel: Record<string, string> = {
    content_: '内容检索',
    question_: '问题检索',
    all_: '全字段检索',
  }
  const groups = new Map<string, SearchMode[]>()
  for (const m of searchModes.value) {
    const key = Object.keys(prefixLabel).find((p) => m.mode.startsWith(p)) ?? ''
    const label = prefixLabel[key] ?? '其他'
    if (!groups.has(label)) groups.set(label, [])
    groups.get(label)!.push(m)
  }
  return Array.from(groups.entries()).map(([label, modes]) => ({ label, modes }))
})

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

/** 参数复位到默认（保留检索目标与当前结果；会话级清空走 handleResetAll） */
function handleReset() {
  const kbId = searchForm.kb_id
  Object.assign(searchForm, { ...defaultSearchForm, kb_id: kbId, query: searchForm.query })
}

/** 会话级重置（空态「重置检索」）：参数复位 + 清查询 + 回检索首页 */
function handleResetAll() {
  handleReset()
  searchForm.query = ''
  searchForm.tags = []
  resetSession()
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

const heroInputRef = ref<InputInstance | null>(null)

onMounted(async () => {
  await syncScopeFromRoute()
  // ?q= 深链：门户/顶栏带查询直达时自动执行（等检索目标就绪）
  const raw = route.query.q
  const q = Array.isArray(raw) ? raw[0] : raw
  if (q && q.trim()) {
    searchForm.query = q.trim()
    void handleSearch()
    return
  }
  // 检索首页：主动作输入框自动聚焦
  void nextTick(() => heroInputRef.value?.focus())
})
</script>

<style scoped>
/* ===== Root：纵向壳 = 命令条（检索后） + 内容区 ===== */
.search-view {
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

/* ===== 命令条：整宽白带，内容与下方结果区同一栅格（左右缘对齐） ===== */
.query-bar {
  flex: none;
  background: var(--color-bg-card);
  /* hairline 用标准 border 档：条带白与画布灰亮度差仅 ~4%，light 档边线会隐形（评审） */
  border-bottom: 1px solid var(--color-border);
  animation: query-bar-in 160ms ease-out;
}

@keyframes query-bar-in {
  from {
    opacity: 0;
    transform: translateY(-6px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .query-bar,
  .results-list {
    animation: none;
  }
}

.query-bar-inner {
  max-width: 1264px;
  margin: 0 auto;
  padding: var(--space-3) var(--space-8, 32px);
  display: flex;
  align-items: center;
  gap: var(--space-3);
}

.query-input {
  flex: 1;
  min-width: 0;
}

.query-input :deep(.el-input__wrapper) {
  height: 38px;
  border-radius: var(--radius-lg);
}

.query-input :deep(.el-input__inner) {
  font-size: var(--text-sm);
}

.query-input :deep(.el-input__prefix .el-icon) {
  color: var(--color-text-faint);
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

.query-search-btn {
  flex-shrink: 0;
  height: 38px;
  border-radius: var(--radius-lg);
  font-weight: var(--weight-semibold);
  padding: 0 var(--space-5);
}

/* ===== 内容区：居中栅格（~876px 结果流 + 300px 参数卡），灰底留白 ===== */
.search-body {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.search-body-inner {
  height: 100%;
  max-width: 1264px;
  margin: 0 auto;
  padding: var(--space-5) var(--space-8, 32px) 0;
  display: flex;
  gap: var(--space-6);
  min-height: 0;
}

/* ===== 主区：结果流 / hero ===== */
.search-main {
  flex: 1;
  min-width: 0;
  overflow-y: auto;
  padding: 4px 0 var(--space-8, 32px);
}

/* 空态（检索首页）：hero 在主区内垂直水平居中 */
.search-main.is-empty {
  display: flex;
}

.search-main.is-empty::-webkit-scrollbar {
  width: 0;
}

/* ===== 检索首页 hero：纯排版构图，衬线大标题 + 大输入 ===== */
.search-hero {
  margin: auto;
  width: 100%;
  max-width: 620px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: var(--space-6) 0;
}

.hero-kicker {
  margin: 0 0 var(--space-3);
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  letter-spacing: 0.2em;
  color: var(--color-text-muted);
}

.hero-title {
  margin: 0 0 var(--space-3);
  font-family: var(--font-display);
  font-size: 30px;
  font-weight: var(--weight-semibold);
  color: var(--color-text);
  line-height: 1.3;
}

.hero-scope {
  margin: 0 0 var(--space-6);
  font-size: var(--text-sm);
  color: var(--color-text-muted);
}

.hero-scope.is-warn {
  color: var(--color-warning, #b07d2b);
}

.hero-input-row {
  width: 100%;
  display: flex;
  align-items: stretch;
}

.hero-input {
  flex: 1;
  min-width: 0;
}

.hero-input :deep(.el-input__wrapper) {
  height: 48px;
  border-radius: var(--radius-lg) 0 0 var(--radius-lg);
  padding: 0 16px;
}

.hero-input :deep(.el-input__inner) {
  font-size: var(--text-base, 14px);
}

.hero-input :deep(.el-input__prefix .el-icon) {
  font-size: 18px;
  color: var(--color-text-faint);
}

/* 贴合检索钮：与输入框拼成一体（左圆右直），鼠标用户也有可点提交目标 */
.hero-search-btn {
  height: 48px;
  margin-left: -1px;
  border-radius: 0 var(--radius-lg) var(--radius-lg) 0;
  padding: 0 var(--space-5);
  font-size: var(--text-sm);
  font-weight: var(--weight-semibold);
}

.hero-cta {
  margin-top: var(--space-4);
}

/* hero 标签 chips：真实 KB 标签聚合，点击即加入筛选（与命令条同数据源） */
.hero-tags {
  margin-top: var(--space-4);
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: var(--space-2);
}

.hero-tags-label {
  font-size: var(--text-xs);
  color: var(--color-text-faint);
  margin-right: 2px;
}

.hero-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 12px;
  font-size: var(--text-xs);
  color: var(--color-text-secondary);
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-full);
  cursor: pointer;
  transition: color var(--transition-fast), border-color var(--transition-fast),
    background var(--transition-fast);
}

.hero-tag:hover {
  color: var(--color-text);
  border-color: var(--color-border-strong, var(--color-border));
  background: var(--color-bg-hover);
}

.hero-tag.on {
  color: var(--color-primary);
  border-color: var(--color-primary);
  background: var(--color-primary-muted);
}

.hero-tag-count {
  font-size: 11px;
  color: var(--color-text-faint);
  font-variant-numeric: tabular-nums;
}

.hero-tag.on .hero-tag-count {
  color: var(--color-primary);
}

.hero-hint {
  margin: var(--space-5) 0 0;
  font-size: var(--text-xs);
  color: var(--color-text-faint);
}

/* ===== 参数栏：灰底上的白卡（sticky 语言的独立滚动列） ===== */
.search-params {
  width: 300px;
  flex-shrink: 0;
  align-self: flex-start;
  max-height: 100%;
  overflow-y: auto;
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-xs);
}

/* 卡底渐隐遮罩：滚动裁切停在控件中间时读作「还有内容」而非渲染 bug（评审 P1）。
   sticky 常驻可视底缘；内容不溢出时叠在卡底白上无视觉痕迹 */
.search-params::after {
  content: '';
  position: sticky;
  bottom: 0;
  display: block;
  height: 24px;
  background: linear-gradient(to bottom, transparent, var(--color-bg-card));
  pointer-events: none;
}

.param-section {
  padding: var(--space-4) var(--space-5);
  border-bottom: 1px solid var(--color-border-light);
}

.param-section-label {
  display: block;
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  color: var(--color-text-muted);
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
}

.params-collapse :deep(.el-collapse-item__header) {
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  color: var(--color-text-muted);
  padding: 0 var(--space-5);
  height: 48px;
  background: transparent;
  border: none;
}

.params-collapse :deep(.el-collapse-item__wrap) {
  background: transparent;
  border: none;
}

.params-collapse :deep(.el-collapse-item__content) {
  padding: var(--space-2) var(--space-5) var(--space-5);
}

/* Advanced sections inside collapse：纯文字小节标题，去蓝条装饰 */
.advanced-section {
  margin-bottom: var(--space-4);
}

.section-title {
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  color: var(--color-text-secondary);
  margin-bottom: var(--space-2);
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

/* LLM 采样行并入顶部开关区后，与模型下拉拉开一档 */
.llm-tune-row {
  margin-top: var(--space-3);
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

/* Results list：结果流入场淡入（hero → 结果态切换的连续性；单次渲染播一次） */
.results-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  animation: results-in 200ms ease-out;
}

@keyframes results-in {
  from {
    opacity: 0;
    transform: translateY(4px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

/* 检索模式下拉：分组标题小字弱化，行保持单行紧凑（描述走 title 悬停提示） */
.param-section :deep(.el-select-group__title) {
  font-size: 11px;
  font-weight: var(--weight-semibold);
  color: var(--color-text-faint);
  padding-left: var(--space-3);
}

/* LLM 关闭时的一行说明（替代禁用态死控件） */
.param-hint {
  margin-top: var(--space-2);
  font-size: 11px;
  line-height: 1.5;
  color: var(--color-text-muted);
}

/* AI 回答失败降级提示（生成失败不挡检索结果） */
.answer-error-alert {
  margin-bottom: var(--space-4);
}

/* ===== 窄屏：栅格纵向堆叠（结果在上、参数卡全宽在下），命令条折行 ===== */
@media (max-width: 1100px) {
  /* 命令条内容与结果流共享同一 inset（780 限宽 + space-5 内距），两缘各自对齐 */
  .query-bar-inner {
    max-width: 780px;
    padding-left: var(--space-5);
    padding-right: var(--space-5);
  }

  .search-body {
    overflow-y: auto;
  }

  .search-body-inner {
    height: auto;
    max-width: 780px;
    padding: var(--space-4) var(--space-5) var(--space-6);
    flex-direction: column;
    gap: var(--space-5);
  }

  .search-main {
    overflow: visible;
    padding-bottom: 0;
    min-height: 340px;
  }

  .search-main.is-empty {
    display: block;
  }

  .search-hero {
    margin: 0 auto;
    padding: var(--space-6) 0;
  }

  .search-params {
    width: 100%;
    max-height: none;
    overflow: visible;
  }
}

@media (max-width: 720px) {
  .query-bar-inner {
    flex-wrap: wrap;
  }

  .query-input {
    flex: 1 1 100%;
  }

  .tags-filter-select {
    flex: 1;
    width: auto;
    min-width: 0;
  }
}
</style>
