<template>
  <div class="document-detail-view">
    <!-- 文档信息头 -->
    <div v-loading="loading" class="info-section">
      <div class="info-header">
        <div class="info-title-row">
          <div
            class="file-type-badge"
            :style="{
              background: getFileTypeStyle(document?.file_type || '').bg,
              color: getFileTypeStyle(document?.file_type || '').color,
            }"
          >
            {{ (document?.file_type || 'FILE').toUpperCase() }}
          </div>
          <h3 class="doc-filename" :title="document?.filename">
            {{ document?.filename || (loadFailed ? '文档不存在或已删除' : '加载中...') }}
          </h3>
          <!-- 状态随标题行：比埋在元信息网格里更先被看到 -->
          <el-tag
            v-if="document"
            class="doc-status-tag"
            :type="currentStatusConfig.type"
            effect="plain"
            size="small"
          >
            {{ currentStatusConfig.text }}
          </el-tag>
        </div>
        <p
          v-if="latestTask?.error_message && docStatus !== 2"
          class="error-line"
          :title="latestTask.error_message"
          @click="errorExpanded = !errorExpanded"
        >
          {{ errorDisplayText }}
          <!-- 可发现性提示（走查 P0-3：截断文本点击无反应观感）+ 复制全文入口 -->
          <span v-if="latestTask.error_message.length > 60" class="error-line__toggle">{{
            errorExpanded ? '收起 ▴' : '展开全文 ▾'
          }}</span>
          <span
            class="error-line__copy"
            title="复制完整错误"
            @click.stop="copyError(latestTask.error_message)"
          >
            <el-icon :size="12"><CopyDocument /></el-icon>
          </span>
        </p>
      </div>

      

      <!-- 摘要行：封面级关键属性（完整档案表在右栏），行内点号扫读 -->
      <p class="meta-summary">
        <span>{{ formatFileSize(document?.file_size || 0) }}</span>
        <span class="ms-dot">·</span>
        <span>{{ document?.chunk_count ?? 0 }} 分块</span>
        <span class="ms-dot">·</span>
        <span>{{ document?.token_count?.toLocaleString() ?? 0 }} tokens</span>
        <span class="ms-dot">·</span>
        <span>上传于 {{ formatDate(document?.created_at) }}</span>
        <span v-if="document?.embedding_model" class="ms-dot">·</span>
        <span v-if="document?.embedding_model" class="ms-embed">{{ document.embedding_model }}</span>
      </p>
    </div>


<!-- 双栏内容区 -->
    <div class="content-layout">
      <!-- 左栏：分块列表 -->
      <div class="content-main">

      

  <!-- 处理流程：节点级时间线（数据来自 task.step_progress） -->
        <div v-if="hasNodeLogs" class="pipeline-timeline-section">
          <div class="timeline-header" @click="timelineExpanded = !timelineExpanded">
            <h4>处理流程</h4>
            <el-icon class="timeline-toggle" :class="{ 'is-expanded': timelineExpanded }">
              <ArrowRight />
            </el-icon>
          </div>
          <el-collapse-transition>
            <div v-show="timelineExpanded">
              <TaskNodeLogTable :step-progress="latestTask?.step_progress ?? null" />
            </div>
          </el-collapse-transition>
        </div>

        <!-- 视频关键帧：预签名 URL 缩略条，点击大图预览（frames 端点接入） -->
        <div v-if="videoFrames?.frames.length" class="frames-section chunks-section">
          <div class="section-header">
            <h4>视频关键帧</h4>
            <span class="chunk-count">{{ videoFrames.total }} 帧</span>
          </div>
          <div class="frames-strip">
            <el-image
              v-for="f in videoFrames.frames"
              :key="f.index"
              :src="f.url"
              :preview-src-list="videoFrames.frames.map((x) => x.url)"
              :initial-index="f.index"
              fit="cover"
              class="frame-thumb"
              lazy
            >
              <template #placeholder>
                <div class="frame-loading"><el-icon><Loading /></el-icon></div>
              </template>
            </el-image>
          </div>
        </div>

        <!-- 叙事文档（视频专属）：章节化连贯文档，与碎片块并存；按需生成 -->
        <div v-if="isVideoDoc" class="narrative-section chunks-section">
          <div class="section-header">
            <h4>叙事文档</h4>
            <div class="section-header-right">
              <el-tag :type="narrativeTagType" effect="plain" size="small">
                {{ narrativeStatusText }}
              </el-tag>
              <el-button
                v-if="narrativeStatus === 'completed'"
                text
                size="small"
                @click="narrativeExpanded = !narrativeExpanded"
              >
                <el-icon class="section-action-icon"><View /></el-icon>
                {{ narrativeExpanded ? '收起' : '查看章节' }}
              </el-button>
              <el-button
                text
                size="small"
                :loading="narrativeGenerating"
                @click="handleGenerateNarrative"
              >
                {{ narrativeStatus === 'completed' ? '重新生成' : '生成章节文档' }}
              </el-button>
            </div>
          </div>
          <p class="narrative-desc">
            用 LLM 把碎片帧描述合成为章节化连贯叙事（全片梗概 +
            章节时间轴）；问答命中本视频内容时会自动附带章节摘要。
          </p>
          <div v-if="narrativeStatus === 'completed' && narrativeExpanded" class="narrative-body">
            <p v-if="narrative?.overview" class="narrative-overview">{{ narrative.overview }}</p>
            <div v-for="(ch, i) in narrative?.chapters ?? []" :key="i" class="narrative-chapter">
              <div class="chapter-title">
                <span class="chapter-index-badge">{{ i + 1 }}</span>
                <strong>{{ ch.title }}</strong>
                <span v-if="ch.start_time != null" class="meta-tag time-tag">
                  {{ formatDuration(ch.start_time) }}
                  -
                  {{ ch.end_time != null ? formatDuration(ch.end_time) : '末尾' }}
                </span>
              </div>
              <p class="chapter-summary">{{ ch.summary }}</p>
            </div>
          </div>
          <p v-if="narrativeStatus === 'failed'" class="narrative-error">
            {{ narrative?.error_message || '合成失败，可重试' }}
          </p>
        </div>

        <!-- 分块列表：默认折叠，展开时才拉取渲染（开页只加载文件信息） -->
        <div class="chunks-section">
          <div class="section-header chunks-section-toggle" @click="toggleChunksSection">
            <el-icon
              class="chunks-chevron"
              :class="{ 'is-expanded': chunksSectionExpanded }"
            >
              <ArrowRight />
            </el-icon>
            <h4>文档分块</h4>
            <span class="chunk-count">{{ totalChunks }} 个分块</span>
            <div class="section-header-right" @click.stop>
              <el-button text size="small" @click="showCompareDialog = true">
                <el-icon class="section-action-icon"><CopyDocument /></el-icon>
                对比预览
              </el-button>
            </div>
          </div>

          <el-collapse-transition>
          <div v-show="chunksSectionExpanded" class="chunks-body">
          <!-- 无分块空态：未处理/解析失败时不再整块消失，给出明确的下一步引导 -->
          <EmptyState
            v-if="totalChunks === 0 && !loading"
            variant="data"
            headline="暂无分块"
            :description="emptyChunkDescription"
          >
            <el-button @click="router.back()">返回文档列表</el-button>
          </EmptyState>

          <div v-if="chunks.length > 0" class="chunks-list">
            <div
              v-for="chunk in chunks"
              :key="chunk.chunk_id"
              class="chunk-card"
              :class="{
                'chunk-expanded': expandedChunks[chunk.chunk_index],
                'chunk-locate-hit': locateHighlightIndex === chunk.chunk_index,
              }"
              :data-chunk-locate="chunk.chunk_index"
            >
              <div class="chunk-header" @click="toggleChunk(chunk.chunk_index)">
                <span class="chunk-index-badge">{{ chunk.chunk_index + 1 }}</span>
                <div class="chunk-meta">
                  <span
                    v-if="chunkMetaOf(chunk).chunk_role === 'parent'"
                    class="meta-tag chunk-role-tag parent"
                    >父块</span
                  >
                  <span
                    v-else-if="chunkMetaOf(chunk).chunk_role === 'child'"
                    class="meta-tag chunk-role-tag child"
                    >子块</span
                  >
                  <span
                    v-if="chunk.chunk_type && chunk.chunk_type !== 'text'"
                    class="meta-tag chunk-type-tag"
                    >{{ chunkTypeLabels[chunk.chunk_type] || chunk.chunk_type }}</span
                  >
                  <span v-if="chunkMetaOf(chunk).page" class="meta-tag"
                    >第 {{ chunkMetaOf(chunk).page }} 页</span
                  >
                  <span v-if="chunkMetaOf(chunk).section_title" class="meta-tag">{{
                    chunkMetaOf(chunk).section_title
                  }}</span>
                  <span v-if="chunkMetaOf(chunk).start_time != null" class="meta-tag time-tag">
                    {{ formatDuration(chunkMetaOf(chunk).start_time as number) }}
                    -
                    {{ formatDuration(chunkMetaOf(chunk).end_time as number) }}
                  </span>
                  <span v-if="chunk.has_embedding" class="meta-tag embedded">已向量化</span>
                </div>
                <el-icon
                  class="chunk-toggle"
                  :class="{ 'is-expanded': expandedChunks[chunk.chunk_index] }"
                >
                  <ArrowRight />
                </el-icon>
              </div>
              <!-- 折叠态：截断预览 -->
              <div
                v-if="!expandedChunks[chunk.chunk_index]"
                class="chunk-preview"
                @click="toggleChunk(chunk.chunk_index)"
              >
                <template v-if="chunk.chunk_type === 'image'">🖼 图片分块</template>
                <template v-else>{{ truncateContent(chunk.content) }}</template>
              </div>
              <!-- 展开态：完整内容（Markdown 渲染：figure 图片 + TSR 表格 HTML 可视化） -->
              <template v-else>
                <div class="chunk-content">
                  <template v-if="chunk.chunk_type === 'image'">
                    <img
                      v-if="chunk.media_url || chunk.image_url"
                      :src="chunk.media_url || chunk.image_url"
                      :alt="chunk.content"
                      loading="lazy"
                      class="chunk-image"
                      @click="previewImage(chunk)"
                    />
                    <div class="chunk-image-desc">{{ chunk.content }}</div>
                  </template>
                  <!-- 视频帧图缩略图：后端把 metadata.frame_paths 预签名成 frame_urls（与检索
                       结果页同约定）；media_url 指向原视频文件，<img> 渲染不了，不能混用。
                       帧图与正文里的 VLM 描述一一对应，点击放大可翻帧 -->
                  <template v-else-if="frameThumbsOf(chunk).length">
                    <div class="chunk-frames">
                      <el-image
                        v-for="(url, fi) in frameThumbsOf(chunk)"
                        :key="fi"
                        :src="url"
                        :preview-src-list="frameThumbsOf(chunk)"
                        :initial-index="fi"
                        fit="cover"
                        loading="lazy"
                        hide-on-click-modal
                        preview-teleported
                        class="chunk-frame-thumb"
                      />
                    </div>
                    <MarkdownRenderer v-if="document" :content="chunk.content" />
                    <template v-else>{{ chunk.content }}</template>
                  </template>
                  <!-- content 里的 figure 短文件名已由后端 chunks 端点换成即时预签名 URL -->
                  <MarkdownRenderer v-else-if="document" :content="chunk.content" />
                  <template v-else>{{ chunk.content }}</template>
                </div>
                <div v-if="chunk.questions?.length > 0" class="chunk-questions">
                  <el-tag v-for="q in chunk.questions" :key="q" size="small" effect="plain" round>
                    {{ q }}
                  </el-tag>
                </div>
              </template>
            </div>
          </div>

          <div v-if="totalChunks > 0" class="chunks-pagination">
            <Pagination
              :page="chunkCurrentPage"
              :page-size="chunkPageSize"
              :total="totalChunks"
              :page-sizes="[10, 20, 50, 100]"
              layout="total, sizes, prev, pager, next"
              @update:page="
                (p: number) => {
                  chunkCurrentPage = p
                  fetchChunks()
                }
              "
              @update:page-size="
                (s: number) => {
                  chunkPageSize = s
                  chunkCurrentPage = 1
                  fetchChunks()
                }
              "
            />
          </div>
          </div>
          </el-collapse-transition>
        </div>
      </div>

      <!-- 右栏：原文预览（sticky 跟随滚动；关闭后经左栏头部「预览」钮召回） -->
      <div v-if="showOriginalPanel" class="content-sidebar">
        <!-- 档案属性卡：完整元信息（含标签行内编辑），与导出面板同列 sticky -->
        <div class="sidebar-card">
          <div class="sidebar-card__head">
            <h4>文档属性</h4>
          </div>
    <!-- Meta grid：规模/媒体/解析产出统一行内 label 随值，比上标签下值的格子更紧凑扫读 -->
          <div v-if="document" class="meta-grid">
            <div class="meta-item">
              <span class="meta-label">文件大小</span>
              <span class="meta-value">{{ formatFileSize(document.file_size || 0) }}</span>
            </div>
            <div v-if="(document.chunk_count ?? 0) > 0" class="meta-item">
              <span class="meta-label">分块数</span>
              <span class="meta-value">{{ document.chunk_count }}</span>
            </div>
            <div v-if="(document.token_count ?? 0) > 0" class="meta-item">
              <span class="meta-label">Token 数</span>
              <span class="meta-value">{{ document.token_count }}</span>
            </div>
            <div class="meta-item">
              <span class="meta-label">上传时间</span>
              <span class="meta-value">{{ formatDate(document.created_at) }}</span>
            </div>
            <div v-if="document.duration_seconds != null" class="meta-item">
              <span class="meta-label">时长</span>
              <span class="meta-value">{{ formatDuration(document.duration_seconds) }}</span>
            </div>
            <div v-if="document.chunk_type" class="meta-item">
              <span class="meta-label">内容类型</span>
              <span class="meta-value">{{
                chunkTypeLabels[document.chunk_type] || document.chunk_type
              }}</span>
            </div>
            <div v-if="document.frame_count != null" class="meta-item">
              <span class="meta-label">视频帧数</span>
              <span class="meta-value">{{ document.frame_count }}</span>
            </div>
            <div v-if="document.segment_count != null" class="meta-item">
              <span class="meta-label">音频分段数</span>
              <span class="meta-value">{{ document.segment_count }}</span>
            </div>
            <div v-if="document.page_count != null" class="meta-item">
              <span class="meta-label">页数</span>
              <span class="meta-value">{{ document.page_count }}</span>
            </div>
            <div v-if="document.char_count != null" class="meta-item">
              <span class="meta-label">字符数</span>
              <span class="meta-value">{{ document.char_count.toLocaleString() }}</span>
            </div>
            <div v-if="document.outline_count != null" class="meta-item">
              <span class="meta-label">书签数</span>
              <span class="meta-value">{{ document.outline_count }}</span>
            </div>
            <div v-if="document.section_count != null" class="meta-item">
              <span class="meta-label">段落数</span>
              <span class="meta-value">{{ document.section_count }}</span>
            </div>
            <div v-if="document.table_count != null" class="meta-item">
              <span class="meta-label">表格数</span>
              <span class="meta-value">{{ document.table_count }}</span>
            </div>
            <div class="meta-item">
              <span class="meta-label">复审周期</span>
              <span class="meta-value">
                <template v-if="reviewInfo">
                  {{
                    reviewInfo.review_cycle_days != null
                      ? `${reviewInfo.review_cycle_days} 天`
                      : `空间默认 ${reviewInfo.fallback_cycle_days} 天`
                  }}
                </template>
                <template v-else>—</template>
                <el-button
                  v-if="canReview"
                  link
                  size="small"
                  class="review-edit-btn"
                  @click="toggleReviewEdit"
                >
                  改
                </el-button>
              </span>
            </div>
            <div v-if="reviewInfo?.next_review_at" class="meta-item">
              <span class="meta-label">下次复审</span>
              <span class="meta-value">{{ formatDate(reviewInfo.next_review_at) }}</span>
            </div>
            <div v-if="reviewEditVisible" class="review-edit-row">
              <el-select
                v-model="reviewCycleInput"
                size="small"
                style="width: 130px"
                placeholder="选择周期"
              >
                <el-option label="空间默认" :value="null" />
                <el-option v-for="d in [7, 30, 90, 180, 365]" :key="d" :label="`${d} 天`" :value="d" />
              </el-select>
              <el-button
                size="small"
                type="primary"
                :loading="reviewSaving"
                :disabled="reviewCycleInput === (reviewInfo?.review_cycle_days ?? null)"
                @click="saveReviewCycle"
              >
                保存
              </el-button>
            </div>
            <div v-if="document.image_count != null" class="meta-item">
              <span class="meta-label">图片数</span>
              <span class="meta-value">{{ document.image_count }}</span>
            </div>
            <div v-if="document.embedding_model" class="meta-item">
              <span class="meta-label">Embedding</span>
              <span
                class="meta-value meta-value-long"
                :title="
                  document.embedding_model +
                  (document.embedding_dim != null ? ` · ${document.embedding_dim} 维` : '')
                "
              >
                {{ document.embedding_model
                }}<template v-if="document.embedding_dim != null">
                  · {{ document.embedding_dim }} 维</template
                >
              </span>
            </div>
            <div v-if="document.parse_duration_ms != null" class="meta-item">
              <span class="meta-label">解析耗时</span>
              <span class="meta-value">{{ formatDuration(document.parse_duration_ms / 1000) }}</span>
            </div>
            <div v-if="parseQualityWarnings.length > 0" class="meta-item">
              <span class="meta-label">解析质量</span>
              <span class="meta-value quality-warnings" :title="parseQualityWarnings.join('\n')"
                >⚠ {{ parseQualityWarnings.length }} 条降级警告</span
              >
            </div>
            <div v-else-if="document.quality" class="meta-item">
              <span class="meta-label">解析质量</span>
              <span class="meta-value">无警告</span>
            </div>
            <!-- 已纳入 Wiki 反向条：读完原文一步跳到 AI 综合页（读者自然下一步） -->
            <div v-if="wikiRefs.length > 0" class="meta-item">
              <span class="meta-label">Wiki</span>
              <span class="meta-value wiki-refs-value">
                <template v-for="(r, i) in wikiRefs.slice(0, 3)" :key="r.slug">
                  <RouterLink
                    class="wiki-ref-link"
                    :to="`/home/spaces/${spaceId}/knowledge-bases/${kbId}/wiki?page=${encodeURIComponent(r.slug)}`"
                    :title="r.title"
                    >《{{ r.title.length > 18 ? r.title.slice(0, 18) + '…' : r.title }}》</RouterLink
                  ><span v-if="i < Math.min(wikiRefs.length, 3) - 1">、</span>
                </template>
                <span v-if="wikiRefs.length > 3" class="wiki-refs-more">
                  等 {{ wikiRefs.length }} 页 →
                </span>
              </span>
            </div>
            <!-- 用户自定义标签：业务分类过滤维度（检索页可按标签筛选）；行内编辑。
                空态给「打标签」行动按钮（而非消极的「无」），有标签时编辑入口收成铅笔图标 -->
            <div class="meta-item">
              <span class="meta-label">标签</span>
              <span v-if="!tagsEditing" class="meta-value tags-value">
                <template v-if="(document.tags || []).length > 0">
                  <el-tag
                    v-for="t in document.tags"
                    :key="t"
                    size="small"
                    effect="plain"
                    round
                    class="tag-chip"
                    >{{ t }}</el-tag
                  >
                  <el-button
                    text
                    size="small"
                    class="tags-edit-btn"
                    aria-label="编辑标签"
                    title="编辑标签"
                    @click="startEditTags"
                  >
                    <el-icon><Edit /></el-icon>
                  </el-button>
                </template>
                <el-button v-else text size="small" class="tags-add-btn" @click="startEditTags">
                  <el-icon><Plus /></el-icon>
                  打标签
                </el-button>
              </span>
              <span v-else class="meta-value tags-value">
                <el-select
                  v-model="tagsInput"
                  multiple
                  filterable
                  allow-create
                  default-first-option
                  placeholder="输入标签回车，可多个"
                  size="small"
                  class="tags-editor"
                  :max-collapse-tags="10"
                />
                <el-button size="small" type="primary" :loading="tagsSaving" @click="saveTags">
                  保存
                </el-button>
                <el-button size="small" @click="tagsEditing = false">取消</el-button>
              </span>
            </div>
          </div>

      
        </div>

        <div class="sidebar-card">
          <div class="sidebar-card__head sidebar-header">
            <h4>导出</h4>
          </div>
          <DocumentOriginalPreview :space-id="spaceId" :kb-id="kbId" :document="document" />
        </div>
      </div>

      <!-- 原文 / 解析MD 左右对比 -->
      <el-dialog
        v-model="showCompareDialog"
        @close="showCompareDialog = false"
        :title="`对比预览：${document?.filename || ''}`"
        width="95vw"
        destroy-on-close
        class="compare-dialog"
        align-center
      >
        <div class="compare-dialog-body">
          <DocumentCompareView
            :space-id="spaceId"
            :kb-id="kbId"
            :doc-id="docId"
            :filename="document?.filename || ''"
            @close="showCompareDialog = false"
          />
        </div>
      </el-dialog>
    </div>

    <!-- 图片预览弹窗 -->
    <el-dialog
      v-model="previewVisible"
      :show-close="true"
      width="auto"
      class="image-preview-dialog"
      destroy-on-close
    >
      <img
        :src="previewUrl"
        style="max-width: 90vw; max-height: 80vh; object-fit: contain; display: block; margin: auto"
      />
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
/**
 * 文档详情页。
 *
 * 对应路由 /home/spaces/:id/documents/:docId，展示文档元信息、解析失败/处理中的节点级
 * 流程时间线、分块列表（折叠预览 + 展开渲染 Markdown/图片）与右侧原文预览面板。
 * kbId 优先取 query，缺失时先反查归属知识库再加载，失败落「文档不存在」空态。
 */

import { computed, nextTick, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import MarkdownRenderer from '@/components/common/MarkdownRenderer.vue'
import { useActivityPolling } from '@/composables/useActivityPolling'
import { ArrowRight, View, Edit, Plus, CopyDocument, Loading } from '@element-plus/icons-vue'
import { documentApi, knowledgeBaseApi } from '@/api/knowledge'
import { useUserStore } from '@/stores/user'
import { usePermissionStore } from '@/stores/permission'
import { useMySpaceRole } from '@/composables/useMySpaceRole'
import Pagination from '@/components/common/Pagination.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import DocumentOriginalPreview from '@/components/knowledge/DocumentOriginalPreview.vue'
import DocumentCompareView from '@/components/knowledge/DocumentCompareView.vue'
import { TaskNodeLogTable } from '@/components/knowledge'
import type { DocumentDetail, Chunk, DocumentTaskItem, VideoNarrativeResponse, DocumentReviewResponse, DocumentFramesResponse } from '@/api/types'
import { chunkTypeLabels, getFileTypeStyle, taskStatusMap } from '@/components/knowledge'
import { formatFileSize, formatDate, formatDuration } from '@/utils/format'

const route = useRoute()
const router = useRouter()

const spaceId = computed(() => Number(route.params.id))
const docId = computed(() => Number(route.params.docId))
// kbId 优先取 URL query；缺失（裸链接/收藏夹进入）时先反查归属知识库再加载，
// 反查失败按 0 处理（各加载函数已有 0 短路，不再打出 /knowledge-bases/0/... 请求）
const resolvedKbId = ref(Number(route.query.kbId) || 0)
const kbId = computed(() => resolvedKbId.value)

const loading = ref(false)
const loadFailed = ref(false)
const document = ref<DocumentDetail | null>(null)
const latestTask = ref<DocumentTaskItem | null>(null)
const chunks = ref<Chunk[]>([])
/** 正文预览独立分块集（全量一页拉取，与下方分页管理互不干扰） */
const totalChunks = ref(0)
const chunkCurrentPage = ref(1)
const chunkPageSize = ref(10)
const previewVisible = ref(false)
const previewUrl = ref('')

// 分块展开/折叠
const expandedChunks = ref<Record<number, boolean>>({})

// 分块区整体折叠：打开详情页只加载文件信息，分块列表展开时才拉取渲染
// （分块接口 + Markdown 渲染是详情页最重的加载项，按需加载避免开页卡顿）
const chunksSectionExpanded = ref(false)
const chunksLoaded = ref(false)

async function toggleChunksSection(): Promise<void> {
  chunksSectionExpanded.value = !chunksSectionExpanded.value
  if (chunksSectionExpanded.value && !chunksLoaded.value) {
    await fetchChunks()
    chunksLoaded.value = true
  }
}

// 原文预览面板
const showOriginalPanel = ref(true) // 常驻：无关闭入口（原 × 关闭后无召回）
const showCompareDialog = ref(false)

// 节点级时间线 / 错误全文展开
const timelineExpanded = ref(false)
const errorExpanded = ref(false)


// 处理状态失败/处理中时默认展开时间线，便于直接看到卡在哪个节点
const hasNodeLogs = computed(() => {
  const progress = latestTask.value?.step_progress
  return !!progress && Object.keys(progress).length > 0
})

const errorDisplayText = computed(() => {
  const msg = latestTask.value?.error_message
  if (!msg) return ''
  if (errorExpanded.value || msg.length <= 60) return msg
  return msg.slice(0, 60) + '...'
})

/** 复制完整错误全文（走查 P0-3：诊断指引不应只藏在 tooltip） */
async function copyError(msg: string) {
  try {
    await navigator.clipboard.writeText(msg)
    ElMessage.success('错误全文已复制')
  } catch {
    ElMessage.warning('复制失败，请手动选中复制')
  }
}

/** 解析质量警告明细（engine 层 quality 元数据，截断 50 条由后端保证） */
const parseQualityWarnings = computed(() => document.value?.quality?.warnings ?? [])

// 状态辅助
const docStatus = computed(() => document.value?.status ?? 0)
const currentStatusConfig = computed(
  () => taskStatusMap[docStatus.value] ?? { text: '未知', type: 'info' as const },
)

/** 分块空态描述：按文档状态区分「还没处理」与「处理失败」两种成因 */
const emptyChunkDescription = computed(() => {
  if (docStatus.value === 3) return '解析失败，没有产出分块；可在文档列表重试处理'
  if (docStatus.value === 1 || docStatus.value === 0)
    return '文档尚未完成解析，处理完成后这里会展示分块'
  return '该文档没有产出任何分块'
})

function toggleChunk(index: number): void {
  expandedChunks.value[index] = !expandedChunks.value[index]
}

function truncateContent(content: string, maxLen = 80): string {
  if (!content) return ''
  const firstLine = content.split('\n')[0] || ''
  if (firstLine.length <= maxLen) return firstLine
  return firstLine.slice(0, maxLen) + '...'
}

/** 加载文档详情（含分块总数）并联动首页分块列表；kbId 为 0 时短路不发请求。 */
// ===== 检索命中定位（?chunk_id=）：分块翻页展开高亮，PDF 块带出原文页码 =====
const locateHighlightIndex = ref<number | null>(null)
let locateHighlightTimer: number | undefined

async function locateChunkFromQuery(): Promise<void> {
  const raw = route.query.chunk_id
  const chunkId = Array.isArray(raw) ? raw[0] : raw
  if (!chunkId || resolvedKbId.value === 0) return
  const m = String(chunkId).match(/_(\d+)$/)
  if (!m) return
  const idx = Number(m[1])
  // 展开分块区（懒加载）+ 翻到目标块所在页
  chunksSectionExpanded.value = true
  if (!chunksLoaded.value) {
    await fetchChunks()
    chunksLoaded.value = true
  }
  chunkCurrentPage.value = Math.floor(idx / chunkPageSize.value) + 1
  await fetchChunks()
  expandedChunks.value[idx] = true
  locateHighlightIndex.value = idx
  window.clearTimeout(locateHighlightTimer)
  locateHighlightTimer = window.setTimeout(() => (locateHighlightIndex.value = null), 6000)
  await nextTick()
  // 组件里的 document 是文档数据 ref，全局 DOM 须走 window.document
  window.document
    .querySelector(`[data-chunk-locate="${idx}"]`)
    ?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  // PDF 有坐标块带出原文页码（无坐标/旧文档静默，定位本身已完成）
  try {
    const pos = await documentApi.getChunkPosition(
      spaceId.value,
      kbId.value,
      docId.value,
      String(chunkId),
    )
    if (pos.page != null) {
      ElMessage.info(`已定位到第 ${idx + 1} 块 · 原文第 ${pos.page} 页`)
    }
  } catch {
    // 位置查询失败不影响定位本身
  }
}

// ===== 文档复审（GET/PUT review）：周期展示 + owner/管理员可改 =====
const userStore = useUserStore()
const permStore = usePermissionStore()
const reviewInfo = ref<DocumentReviewResponse | null>(null)
const reviewEditVisible = ref(false)
const reviewSaving = ref(false)
const reviewCycleInput = ref<number | null>(null)
const { isSpaceAdmin } = useMySpaceRole(spaceId)

// ===== 视频关键帧（frames 端点）：视频文档旁路拉取，失败静默 =====
const videoFrames = ref<DocumentFramesResponse | null>(null)
const canReview = computed(
  () =>
    document.value != null &&
    (permStore.isAdmin ||
      isSpaceAdmin.value ||
      document.value.uploader_id === userStore.getUserIdFromToken()),
)

function toggleReviewEdit() {
  reviewCycleInput.value = reviewInfo.value?.review_cycle_days ?? null
  reviewEditVisible.value = !reviewEditVisible.value
}

async function saveReviewCycle() {
  if (!reviewInfo.value) return
  reviewSaving.value = true
  try {
    reviewInfo.value = await documentApi.updateDocumentReview(
      spaceId.value,
      kbId.value,
      docId.value,
      reviewCycleInput.value,
    )
    reviewEditVisible.value = false
    ElMessage.success('复审周期已更新')
  } catch {
    // 权限不足等由拦截器统一提示
  } finally {
    reviewSaving.value = false
  }
}

async function fetchDocument() {
  if (kbId.value === 0) return
  loading.value = true
  try {
    const data = await documentApi.getDocument(spaceId.value, kbId.value, docId.value)
    document.value = data
    totalChunks.value = data.chunk_count || 0
    chunkCurrentPage.value = 1
    // 分块列表改为折叠懒加载：展开时经 toggleChunksSection 拉取，开页不请求
    // 文档类型就绪后才能判定视频文档，再拉叙事状态；已在合成中则续上轮询
    await fetchNarrative()
    void fetchWikiReferences()
    if (narrative.value?.status === 'running') scheduleNarrativePolling()
    // 检索命中定位：kbId 就绪后再定位（翻页拉取依赖它）
    await locateChunkFromQuery()
    // 视频文档旁路拉帧（失败静默，无帧不渲染条）
    if (document.value?.chunk_type === 'video') {
      void documentApi
        .getDocumentFrames(spaceId.value, kbId.value, docId.value)
        .then((r) => (videoFrames.value = r))
        .catch(() => {})
    }
    // 复审状态旁路拉取（失败静默——属性卡显示 '—' 不阻塞主数据）
    void documentApi
      .getDocumentReview(spaceId.value, kbId.value, docId.value)
      .then((r) => (reviewInfo.value = r))
      .catch(() => {})
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
  } finally {
    loading.value = false
  }
}

async function fetchChunks() {
  if (kbId.value === 0) return
  try {
    const data = await documentApi.getDocumentChunks(spaceId.value, kbId.value, docId.value, {
      skip: (chunkCurrentPage.value - 1) * chunkPageSize.value,
      limit: chunkPageSize.value,
    })
    chunks.value = data.items || []
    totalChunks.value = data.total ?? totalChunks.value
  } catch {
    // 分块获取失败不影响页面展示
  }
}

/** 拉取最近一次处理任务，供状态展示与时间线数据（step_progress）使用。 */
async function fetchLatestTask() {
  if (kbId.value === 0) return
  try {
    const res = await documentApi.getDocumentTasks(spaceId.value, kbId.value, docId.value)
    if (res.items && res.items.length > 0 && res.items[0]) {
      latestTask.value = res.items[0]
      maybeAutoExpandTimeline()
    }
  } catch {
    // 任务信息获取失败不影响主页面
  }
}

onMounted(async () => {
  if (resolvedKbId.value === 0) {
    try {
      const { kb_id } = await documentApi.getDocumentKbId(spaceId.value, docId.value)
      resolvedKbId.value = kb_id
    } catch {
      // 反查失败（文档不存在/跨空间）落到明确的空态，不留「加载中」挂死
      loadFailed.value = true
      return
    }
  }
  fetchDocument()
  fetchLatestTask()
  // 正文预览懒加载（阅读=首屏一等公民；失败不影响管理视图）
})


// ===== 视频叙事文档（章节化连贯文档，按需生成） =====

// 与后端 _attach_narrative_chapters 的视频族判定同源（小写扩展名）
const VIDEO_FILE_TYPES = new Set(['mp4', 'mov', 'avi', 'mkv', 'webm'])

const narrative = ref<VideoNarrativeResponse | null>(null)
const narrativeExpanded = ref(false)
const narrativeGenerating = ref(false)
// 叙事轮询：running 状态下 3s 间隔查询直至 completed/failed；
// 上限 15 分钟（10min 视频硬限 + 合成裕量），卸载自动清理
const narrativePolling = useActivityPolling({
  task: async () => {
    await fetchNarrative()
    void fetchWikiReferences()
    const status = narrative.value?.status
    return status !== 'completed' && status !== 'failed'
  },
  intervalMs: 3000,
  maxDurationMs: 15 * 60 * 1000,
})

// 已纳入 Wiki 反向条：按来源文档反查引用它的 wiki 页（失败静默，无引用不显示）
const wikiRefs = ref<{ slug: string; title: string; page_type: string }[]>([])

async function fetchWikiReferences() {
  if (kbId.value === 0 || !document.value) return
  try {
    const data = await documentApi.getWikiReferences(spaceId.value, kbId.value, document.value.id)
    wikiRefs.value = data.items || []
  } catch {
    wikiRefs.value = []
  }
}

// 用户自定义标签：行内编辑状态（保存走 PUT tags，后端规范化并即时同步 ES chunk）
const tagsEditing = ref(false)
const tagsSaving = ref(false)
const tagsInput = ref<string[]>([])

/** chunk 元数据读取：模板侧收敛 as 泛型断言（prettier 3.8.1 无法解析
    mustache 文本里的 `as Record<...>`，属性表达式不受影响） */
function chunkMetaOf(chunk: Chunk): Record<string, unknown> {
  return chunk.metadata ?? {}
}

/** 视频帧图缩略图：后端把 metadata.frame_paths（MinIO 路径）预签名成 frame_urls
    （响应层派生字段，与检索结果页同约定）；无帧图返回空数组不渲染 */
function frameThumbsOf(chunk: Chunk): string[] {
  const raw = chunkMetaOf(chunk).frame_urls
  return Array.isArray(raw) ? raw.filter((u): u is string => typeof u === 'string') : []
}

/** 分块图片点击放大：多语句行内 handler 会被 prettier 重排掉语句分隔符
    （编译报错），一律走方法 */
function previewImage(chunk: Chunk) {
  const url = chunk.media_url || chunk.image_url
  if (!url) return
  previewUrl.value = url
  previewVisible.value = true
}

function startEditTags() {
  tagsInput.value = [...(document.value?.tags || [])]
  tagsEditing.value = true
}

async function saveTags() {
  if (!document.value) return
  tagsSaving.value = true
  try {
    const data = await documentApi.setDocumentTags(
      spaceId.value,
      kbId.value,
      document.value.id,
      tagsInput.value,
    )
    document.value.tags = data.tags
    tagsEditing.value = false
    ElMessage.success('标签已保存，检索过滤即时生效')
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
  } finally {
    tagsSaving.value = false
  }
}

const isVideoDoc = computed(() =>
  VIDEO_FILE_TYPES.has((document.value?.file_type || '').toLowerCase()),
)

const narrativeStatus = computed(() => narrative.value?.status ?? 'not_generated')

const narrativeStatusText = computed(
  () =>
    (
      ({
        not_generated: '未生成',
        running: '合成中',
        completed: '已完成',
        failed: '失败',
        unknown: '未知',
      }) as Record<string, string>
    )[narrativeStatus.value] || '未知',
)

const narrativeTagType = computed(() => {
  if (narrativeStatus.value === 'completed') return 'success' as const
  if (narrativeStatus.value === 'failed') return 'danger' as const
  if (narrativeStatus.value === 'running') return 'warning' as const
  return 'info' as const
})

/** 拉取叙事文档状态；视频文档才发请求。 */
async function fetchNarrative() {
  if (kbId.value === 0 || !isVideoDoc.value) return
  try {
    narrative.value = await documentApi.getNarrative(spaceId.value, kbId.value, docId.value)
  } catch {
    // 状态获取失败不阻塞页面（保持未生成态，按钮仍可触发）
  }
}

/** 合成中轮询：直到终态或页面卸载（composable 负责启停与清理）。 */
function scheduleNarrativePolling() {
  narrativePolling.start()
}

/** 触发叙事合成；重复生成覆盖旧文档（后端语义），弹确认防误覆盖。 */
async function handleGenerateNarrative() {
  if (kbId.value === 0) return
  if (narrativeStatus.value === 'completed') {
    try {
      await ElMessageBox.confirm('重新生成将覆盖现有章节文档，确定继续？', '重新生成叙事文档', {
        type: 'warning',
        confirmButtonText: '重新生成',
        cancelButtonText: '取消',
      })
    } catch {
      return
    }
  }
  narrativeGenerating.value = true
  try {
    // 严格模式：叙事合成 LLM 必须显式配置（KB 视频解析配置的叙事合成模型），
    // 不做默认回退——缺失时提示配置而非入队必失败的任务
    let narrativeModel: string | undefined
    try {
      const kbConf = await knowledgeBaseApi.getConfig(spaceId.value, kbId.value)
      narrativeModel = kbConf.config.parsing?.video?.narrative_llm_model || undefined
    } catch {
      // 配置读取失败不在此阻断；未取到模型时走下方缺配置提示
    }
    if (!narrativeModel) {
      ElMessage.warning('未配置叙事合成模型：请先在知识库配置的「视频解析 → 叙事合成」中选择 LLM')
      return
    }
    await documentApi.generateNarrative(spaceId.value, kbId.value, docId.value, narrativeModel)
    narrative.value = {
      ...(narrative.value ?? { document_id: docId.value, exists: true }),
      status: 'running',
    }
    ElMessage.success('叙事合成已入队')
    scheduleNarrativePolling()
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
  } finally {
    narrativeGenerating.value = false
  }
}

// 任务到达后：失败/处理中的任务默认展开时间线（直接看到卡在哪个节点）
function maybeAutoExpandTimeline() {
  if (docStatus.value === 3 || docStatus.value === 1) {
    timelineExpanded.value = true
  }
}
</script>

<style scoped>
.document-detail-view {
  padding-top: var(--space-2);
}

/* ===== Info Section ===== */

/* 卷宗封面：衬线文件名 + 状态 + 摘要句（+失败横幅），属性全表沉右栏 */
.info-section {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-xl);
  padding: var(--space-5) var(--space-6);
  margin-bottom: var(--space-4);
}

.info-header {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: var(--space-3);
  margin-bottom: var(--space-4);
}


.info-section > .meta-grid {
  order: 1;
  background: var(--color-bg-hover);
  border-radius: var(--radius-lg);
  padding: var(--space-3) var(--space-4);
}

.info-section > .pipeline-timeline-section {
  order: 3;
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-lg);
  padding: var(--space-3) var(--space-4);
}

/* 封面摘要行：关键属性行内点号分隔，一眼扫完 */
.meta-summary {
  margin: 0;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
  font-size: 12.5px;
  color: var(--color-text-secondary);
  font-variant-numeric: tabular-nums;
}

.meta-summary .ms-dot {
  color: var(--color-text-faint);
}

.meta-summary .ms-embed {
  max-width: 280px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.info-title-row {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  min-width: 0;
}

.file-type-badge {
  min-width: 44px;
  height: 34px;
  padding: 0 var(--space-2);
  border-radius: var(--radius-sm);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  font-weight: var(--weight-bold);
  letter-spacing: 0.04em;
  flex-shrink: 0;
  user-select: none;
}

.doc-filename {
  margin: 0;
  font-family: var(--font-display);
  font-size: 20px;
  font-weight: var(--weight-bold);
  color: var(--color-text);
  letter-spacing: var(--tracking-tight);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 状态随标题：紧随文件名，不可被压缩 */
.doc-status-tag {
  flex-shrink: 0;
}

/* 失败原因独立一行：不再挤在元信息格子里截断 60px，可展开看全文 */
.error-line__toggle {
  margin-left: 6px;
  color: var(--color-text-secondary);
  font-size: 11px;
}

.error-line__copy {
  margin-left: 8px;
  display: inline-flex;
  align-items: center;
  color: var(--color-text-secondary);
  cursor: pointer;
  transition: color var(--transition-fast);
}

.error-line__copy:hover {
  color: var(--color-danger);
}

.error-line {
  margin: 0;
  padding: var(--space-2) var(--space-3);
  font-size: var(--text-xs);
  line-height: 1.6;
  color: var(--color-danger);
  background: var(--color-danger-subtle);
  border-radius: var(--radius-md);
  cursor: pointer;
  word-break: break-word;
}

/* ===== Meta grid ===== */

.meta-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
  gap: var(--space-2) var(--space-4);
}

/* Embedding 这类长值项占两个轨道，避免普通轨道宽度下必然省略号截断 */
.meta-item:has(.meta-value-long) {
  grid-column: span 2;
}

.meta-item {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  min-width: 0;
  /* 行内 label 随值：label 固定宽对齐成列，值收敛省略 */
}

.meta-label {
  font-size: var(--text-xs);
  color: var(--color-text-muted);
  flex-shrink: 0;
  white-space: nowrap;
}

.meta-value {
  font-size: var(--text-sm);
  font-weight: var(--weight-medium);
  color: var(--color-text);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 解析质量警告：琥珀色警示，title 悬停展开明细 */
.quality-warnings {
  color: var(--color-warning, #b45309);
  cursor: help;
}

/* 标签行：展示态 tag 排布 + 行内编辑态控件 */
.tags-value {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.tag-chip {
  margin-right: 0;
}

/* 空态行动按钮：做成「空标签占位 chip」——el-tag 同款尺寸的虚线药丸，
   读作「这里有个空标签位」而非一块矩形按钮，贴行内语境 */
.tags-add-btn {
  height: 22px;
  padding: 0 10px;
  border: 1px dashed var(--color-border);
  border-radius: 999px;
  color: var(--color-text-muted);
  font-size: var(--text-xs);
  font-weight: var(--weight-regular);
}

.tags-add-btn:hover {
  color: var(--color-primary);
  border-color: var(--color-primary);
  background: transparent;
}

/* 有标签时的编辑入口：铅笔 icon-only，弱化但可发现（hover 浮现主色） */
.tags-edit-btn {
  padding: 2px 4px;
  color: var(--color-text-muted);
}

.tags-edit-btn:hover {
  color: var(--color-primary);
}

.tags-editor {
  min-width: 260px;
}

/* 已纳入 Wiki 反向条：主色链接，超出 3 页显示等 N 页 */
.wiki-refs-value {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px;
}

.wiki-ref-link {
  color: var(--color-primary);
  text-decoration: none;
}

.wiki-ref-link:hover {
  text-decoration: underline;
  text-underline-offset: 3px;
}

.wiki-refs-more {
  color: var(--color-text-muted);
}

/* ===== Pipeline Timeline Section ===== */

.pipeline-timeline-section {
  margin-top: var(--space-4);
  padding-top: var(--space-3);
  border-top: 1px solid var(--color-border-light);
}

.timeline-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  cursor: pointer;
  margin-bottom: var(--space-2);
  user-select: none;
}

.timeline-header h4 {
  margin: 0;
  font-size: var(--text-md);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
}

.timeline-toggle {
  color: var(--color-text-muted);
  transition: transform var(--transition-fast);
}

.timeline-toggle.is-expanded {
  transform: rotate(90deg);
}

/* ===== Content Layout ===== */

.content-layout {
  display: flex;
  gap: var(--space-4);
  align-items: flex-start;
}

.content-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}

.compare-dialog-body {
  height: 78vh;
  display: flex;
  flex-direction: column;
}

.compare-dialog-body > * {
  flex: 1;
  min-height: 0;
}

.content-sidebar {
  width: 360px;
  flex-shrink: 0;
  /* 侧栏 sticky 跟随：长分块列表滚动时属性/导出始终在视口内 */
  position: sticky;
  top: var(--space-4);
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

/* 档案属性卡：右栏行式元信息表（label 左 value 右），与导出卡同宽同级 */
.sidebar-card {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-lg);
  padding: var(--space-4);
}

.sidebar-card__head h4 {
  margin: 0 0 var(--space-2);
  font-size: var(--text-sm);
  font-weight: var(--weight-semibold);
  color: var(--color-text-secondary);
}

/* 右栏行式档案表：meta-grid 在窄栏下改两列 label:value 行 */
.sidebar-card .meta-grid {
  /* flex column 而非 grid：原 meta-item 的 grid-column: span 2 在单列 grid
     上会创建隐式列破坏布局（实测），flex 下该声明无效天然规避 */
  display: flex;
  flex-direction: column;
  gap: 0;
}

.sidebar-card .meta-item {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--space-3);
  padding: 7px 0;
  border-bottom: 1px dashed var(--color-border-light);
}

.frames-section {
  margin-top: var(--space-4);
}

.frames-strip {
  display: flex;
  gap: var(--space-2);
  overflow-x: auto;
  padding-bottom: var(--space-2);
}

.frame-thumb {
  width: 128px;
  height: 72px;
  flex: none;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-border-light);
  cursor: zoom-in;
}

.frame-loading {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--color-text-faint);
}

.chunk-locate-hit {
  animation: locate-hit 6s ease-out;
  border-color: var(--color-primary);
  box-shadow: 0 0 0 2px var(--color-primary-muted);
}

@keyframes locate-hit {
  0%,
  40% {
    background: var(--color-primary-muted);
  }
  100% {
    background: transparent;
  }
}

.review-edit-btn {
  margin-left: var(--space-2);
  padding: 0 2px;
}

.review-edit-row {
  grid-column: 1 / -1;
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

.sidebar-card .meta-item:last-child {
  border-bottom: none;
}

/* 长值项（Embedding 等）上下两行式：label 与长值同行右对齐会贴死截断（评审实测） */
.sidebar-card .meta-item:has(.meta-value-long) {
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
}

.sidebar-card .meta-item .meta-value-long {
  max-width: 100%;
  word-break: break-all;
  white-space: normal;
  line-height: 1.5;
}

.sidebar-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--space-3);
}

.sidebar-header h4 {
  margin: 0;
  font-size: var(--text-md);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
}

/* ===== Chunks Section ===== */

.chunks-section {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-xl);
  padding: var(--space-5);
}

.section-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  margin-bottom: var(--space-4);
}

.section-header h4 {
  margin: 0;
  font-size: var(--text-md);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
  font-family: var(--font-display);
}

.section-header-right {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  min-width: 0;
}

.section-action-icon {
  margin-right: var(--space-1);
}

/* ===== Narrative Section（视频叙事文档） ===== */

.narrative-desc {
  margin: 0 0 var(--space-3);
  font-size: var(--text-sm);
  color: var(--color-text-muted);
}

.narrative-overview {
  margin: 0 0 var(--space-4);
  padding: var(--space-3) var(--space-4);
  background: var(--color-bg-hover);
  border-radius: var(--radius-lg);
  font-size: var(--text-sm);
  line-height: 1.7;
  color: var(--color-text);
}

.narrative-chapter {
  padding: var(--space-3) 0;
  border-top: 1px solid var(--color-border-light);
}

.chapter-title {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: var(--space-1);
}

.chapter-summary {
  margin: 0;
  font-size: var(--text-sm);
  line-height: 1.7;
  color: var(--color-text-secondary);
}

.narrative-error {
  margin: 0;
  font-size: var(--text-sm);
  color: var(--color-danger);
}

.chunk-count {
  font-size: var(--text-sm);
  color: var(--color-text-muted);
  white-space: nowrap;
  margin-left: auto;
}

/* 分块区折叠头：可点击展开/收起（懒加载分块，开页只加载文件信息） */
.chunks-section-toggle {
  cursor: pointer;
  user-select: none;
  border-radius: var(--radius-md);
  margin: calc(var(--space-5) * -1) calc(var(--space-5) * -1) 0;
  padding: var(--space-3) var(--space-5);
}

.chunks-section-toggle:hover {
  background: var(--color-bg-hover);
}

.chunks-chevron {
  color: var(--color-text-muted);
  transition: transform var(--transition-fast);
  flex-shrink: 0;
}

.chunks-chevron.is-expanded {
  transform: rotate(90deg);
}

.chunks-body {
  padding-top: var(--space-2);
}

.chunks-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

.chunk-card {
  background: var(--color-bg-card-elevated);
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-lg);
  padding: var(--space-4);
  transition: all var(--transition-fast);
}

.chunk-card.chunk-expanded {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 1px var(--color-primary-muted);
}

.chunk-header {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  cursor: pointer;
}

.chunk-index-badge {
  width: 28px;
  height: 28px;
  border-radius: var(--radius-full);
  background: var(--color-primary-subtle);
  color: var(--color-primary);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: var(--text-xs);
  font-weight: var(--weight-bold);
  flex-shrink: 0;
}

.chunk-meta {
  display: flex;
  gap: var(--space-2);
  flex-wrap: wrap;
  flex: 1;
  min-width: 0;
}

.chunk-toggle {
  margin-left: auto;
  color: var(--color-text-muted);
  transition: transform var(--transition-fast);
  flex-shrink: 0;
}

.chunk-toggle.is-expanded {
  transform: rotate(90deg);
}

.chunk-preview {
  font-size: var(--text-sm);
  color: var(--color-text-muted);
  line-height: 1.5;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  cursor: pointer;
  padding-top: var(--space-2);
}

.meta-tag {
  font-size: var(--text-xs);
  color: var(--color-text-muted);
  background: var(--color-bg-hover);
  padding: 2px 8px;
  border-radius: var(--radius-sm);
}

.meta-tag.embedded {
  color: var(--color-success);
  background: var(--color-success-subtle);
}

.meta-tag.chunk-type-tag {
  color: var(--color-primary);
  background: var(--color-primary-subtle);
  font-weight: var(--weight-medium);
}

/* 父子分块角色徽标：父块=回带容器（无向量不召回），子块=检索单元 */
.meta-tag.chunk-role-tag.parent {
  color: var(--color-warning);
  background: var(--color-warning-subtle);
  font-weight: var(--weight-medium);
}

.meta-tag.chunk-role-tag.child {
  color: var(--color-info);
  background: var(--color-info-subtle);
  font-weight: var(--weight-medium);
}

.meta-tag.time-tag {
  color: var(--color-text-secondary);
  background: var(--color-bg-hover);
  font-family: var(--font-mono);
}

.chunk-content {
  font-size: var(--text-sm);
  line-height: 1.7;
  color: var(--color-text);
  font-family: var(--font-mono);
  white-space: pre-wrap;
  word-break: break-word;
  background: var(--color-bg-hover);
  padding: var(--space-3);
  border-radius: var(--radius-md);
  /* 320px 视口可读高度下限；纯文本超长滚动，Markdown 图片类不受 max-height 限制自然撑开 */
  max-height: 420px;
  overflow-y: auto;
  border: 1px solid var(--color-border-light);
  margin-top: var(--space-3);
}

/* Markdown 渲染的展开态不做内部滚动（图片/表格在受限内滚区里体验差），交给页面滚动 */
.chunk-content :deep(.markdown-body) {
  font-family: var(--font-body);
  white-space: normal;
}

.chunk-image {
  max-width: 100%;
  max-height: 400px;
  border-radius: var(--radius-md);
  object-fit: contain;
  cursor: pointer;
  transition: opacity var(--transition-fast);
}

.chunk-image:hover {
  opacity: 0.9;
}

/* 视频帧图缩略图条：规格同 SearchView .result-frames（16:9 缩略图），置于帧描述正文之上 */
.chunk-frames {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}

.chunk-frame-thumb {
  width: 120px;
  height: 68px;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-border-light);
  cursor: zoom-in;
}

.chunk-image-desc {
  margin-top: var(--space-2);
  font-size: var(--text-sm);
  line-height: 1.7;
  color: var(--color-text-secondary);
  font-family: var(--font-mono);
  white-space: pre-wrap;
  word-break: break-word;
}

.image-preview-dialog :deep(.el-dialog__body) {
  padding: 0;
}

.chunk-questions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-top: var(--space-3);
  padding-top: var(--space-3);
  border-top: 1px solid var(--color-border-light);
}

.chunks-pagination {
  display: flex;
  justify-content: center;
  margin-top: var(--space-4);
}

/* ===== Responsive ===== */

@media (max-width: 1100px) {
  .content-layout {
    flex-direction: column;
  }

  /* 纵向堆叠时两栏各自全宽（align-items: flex-start 在 column 下会收缩内容宽） */
  .content-main {
    width: 100%;
  }

  /* 纵向堆叠时属性栏居中放置：限宽不横拉（用户确认中间位置可接受） */
  .content-sidebar {
    width: 100%;
    max-width: 720px;
    /* 纵向堆叠后不再 sticky（会遮住内容尾部） */
    position: static;
  }
}

@media (max-width: 640px) {
  .info-section,
  .chunks-section {
    padding: var(--space-4);
  }

  /* 标题行降级：徽章 + 名字换行，状态标签随行 */
  .info-title-row {
    flex-wrap: wrap;
  }

  .doc-filename {
    white-space: normal;
    word-break: break-all;
  }

  .meta-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  /* Embedding 这类长值在 2 列网格里放不下，单独占满整行 */
  .meta-item:has(.meta-value-long) {
    grid-column: 1 / -1;
  }
}

@media (max-width: 480px) {
  /* 极窄视口 2 列放不下值（"2.6 KB" 都被截断），降单列保读性 */
  .meta-grid {
    grid-template-columns: 1fr;
  }
}

.pv-toggle:hover {
  color: var(--color-primary);
  border-color: var(--color-primary);
}

.pv-body {
  padding: 14px 18px;
  max-height: 560px;
  overflow-y: auto;
}

.pv-body.is-collapsed {
  max-height: 220px;
}

.pv-chunk {
  display: flex;
  gap: 10px;
  padding: 7px 0;
  border-bottom: 1px dashed var(--color-border-light);
}

.pv-chunk:last-child {
  border-bottom: none;
}

.pv-idx {
  flex: none;
  font-size: 11px;
  color: var(--color-text-faint);
  font-variant-numeric: tabular-nums;
  padding-top: 2px;
}

.pv-text {
  font-size: 13px;
  line-height: 1.8;
  color: var(--color-text);
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
