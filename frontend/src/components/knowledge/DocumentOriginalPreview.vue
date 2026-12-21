<template>
  <div class="original-preview">
    <!-- 文件信息 + 操作 -->
    <div class="preview-section file-info-section">
      <div class="source-info">
        <div :class="['source-icon', `source-icon-${category}`]">
          <el-icon :size="28"><component :is="sourceIcon" /></el-icon>
        </div>
        <div class="source-detail">
          <p class="source-filename">{{ document?.filename }}</p>
          <p class="source-meta">
            {{ formatFileSize(document?.file_size || 0) }} ·
            {{ (document?.file_type || 'FILE').toUpperCase() }}
          </p>
        </div>
      </div>
      <div class="file-actions">
        <!-- 按钮精简（2026-11-27）：查看解析结果由页面「对比预览」承接（左原文右md
            为其超集），此处只保留下载入口且合并为单一下拉，页面可见按钮数最小化 -->
        <el-dropdown
          :disabled="!canViewOriginal"
          @command="handleDownloadCommand"
        >
          <el-button size="small" :disabled="!canViewOriginal" :loading="downloadingSource || downloadingParsed">
            <el-icon><Download /></el-icon>
            下载
            <el-icon class="el-icon--right"><ArrowDown /></el-icon>
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="source">源文件</el-dropdown-item>
              <el-dropdown-item command="parsed">解析 MD</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </div>

    <!-- 图片内联预览 -->
    <div v-if="category === 'image' && previewUrl" class="preview-section image-inline">
      <div class="preview-section-header">
        <h4>原文预览</h4>
      </div>
      <img
        :src="previewUrl"
        :alt="document?.filename"
        class="preview-image"
        loading="lazy"
        @click="imagePreviewVisible = true"
      />
    </div>

    <!-- 音频内联播放 -->
    <div v-if="category === 'audio' && previewUrl" class="preview-section audio-inline">
      <div class="preview-section-header">
        <h4>原文播放</h4>
      </div>
      <audio :src="previewUrl" controls class="audio-player" preload="metadata">
        您的浏览器不支持音频播放
      </audio>
    </div>

    <!-- 视频内联播放：先取播放票据再直连 Range 流式端点（整文件 blob 对 GB 级
         视频不可行，206 分段支持进度条拖动，内存峰值与文件大小解耦）；
         票据请求失败时 section 仍渲染，只显示错误提示 -->
    <div
      v-if="category === 'video' && (videoStreamUrl || videoLoadFailed)"
      class="preview-section video-inline"
    >
      <div class="preview-section-header">
        <h4>原文播放</h4>
      </div>
      <video
        v-if="videoStreamUrl"
        :key="videoStreamUrl"
        :src="videoStreamUrl"
        controls
        preload="metadata"
        class="video-player"
        @error="videoLoadFailed = true"
      >
        您的浏览器不支持视频播放
      </video>
      <p v-if="videoLoadFailed" class="video-error">视频加载失败——票据可能已过期，请关闭后重新打开预览</p>
    </div>

    <!-- 查看原文：居中固定模态窗，半透明遮罩锁背景，固定尺寸，顶部固定内容滚动 -->
    <el-dialog
      v-model="originalDialogVisible"
      width="820px"
      align-center
      :show-close="false"
      destroy-on-close
      class="original-dialog"
      append-to-body
      @opened="handleDialogOpened"
      @close="handleDialogClose"
    >
      <!-- 标题栏：eyebrow + 文件名 + 关闭，可拖动 -->
      <template #header>
        <div class="original-header">
          <div class="original-header__titles">
            <span class="original-header__eyebrow">解析结果</span>
            <span class="original-header__filename" :title="document?.filename || ''">
              {{ document?.filename || '未知文件' }}
            </span>
          </div>
          <button
            type="button"
            class="original-header__close"
            aria-label="关闭原文"
            @click="originalDialogVisible = false"
          >
            <el-icon><Close /></el-icon>
          </button>
        </div>
      </template>

      <!-- 搜索栏 -->
      <div v-if="parsedText" class="search-bar">
        <el-input
          v-model="searchQuery"
          placeholder="搜索解析内容..."
          size="small"
          clearable
          @input="handleSearchInput"
          @keydown.enter="handleSearchKeydown"
        >
          <template #prefix>
            <el-icon><Search /></el-icon>
          </template>
        </el-input>
        <div v-if="searchQuery" class="search-nav">
          <span class="search-count"
            >{{ totalMatches > 0 ? currentMatchIndex : 0 }}/{{ totalMatches }}</span
          >
          <el-button size="small" circle :disabled="totalMatches === 0" @click="prevMatch">
            <el-icon><ArrowUp /></el-icon>
          </el-button>
          <el-button size="small" circle :disabled="totalMatches === 0" @click="nextMatch">
            <el-icon><ArrowDown /></el-icon>
          </el-button>
        </div>
      </div>

      <!-- 内容区 -->
      <div v-loading="textLoading" class="original-dialog-content" ref="contentRef">
        <template v-if="!textLoading">
          <MarkdownRenderer v-if="parsedText" :content="parsedText" />
          <el-empty v-else :description="textError || '暂无解析结果'" :image-size="80" />
        </template>
      </div>
    </el-dialog>

    <!-- 图片放大弹窗 -->
    <el-dialog
      v-model="imagePreviewVisible"
      :show-close="true"
      width="auto"
      class="image-preview-dialog"
      destroy-on-close
    >
      <img
        v-if="previewUrl"
        :src="previewUrl"
        style="max-width: 90vw; max-height: 80vh; object-fit: contain; display: block; margin: auto"
      />
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
/**
 * 解析原文档预览面板
 *
 * 展示文件信息与下载操作，图片/音频经带认证 blob URL 内联预览；
 * 「查看解析结果」弹窗按需拉取解析 Markdown 并提供文内搜索高亮导航。
 */
import { ref, computed, onMounted, onUnmounted, watch, nextTick } from 'vue'
import {
  Close,
  Download,
  Document,
  Headset,
  VideoCamera,
  Search,
  ArrowUp,
  ArrowDown,
} from '@element-plus/icons-vue'
import { documentApi } from '@/api/knowledge'
import { getFileTypeCategory } from './document'
import { formatFileSize } from '@/utils/format'
import MarkdownRenderer from '@/components/common/MarkdownRenderer.vue'
import type { Document as DocType } from '@/api/types'

const props = defineProps<{
  spaceId: number
  kbId: number
  document: DocType | null
}>()

const category = computed(() => {
  if (!props.document) return 'text'
  return getFileTypeCategory(props.document.file_type)
})

const sourceIcon = computed(() => {
  switch (category.value) {
    case 'image':
      return Document
    case 'video':
      return VideoCamera
    case 'audio':
      return Headset
    default:
      return Document
  }
})

// 是否可以查看原文（文档已完成解析）
const canViewOriginal = computed(() => props.document?.status === 2)

// 下载状态
const downloadingSource = ref(false)
const downloadingParsed = ref(false)

// 原文数据（按需加载）
const parsedText = ref('')
const textLoading = ref(false)
const textError = ref('')

// 查看原文弹窗
const originalDialogVisible = ref(false)

// 搜索状态
const searchQuery = ref('')
const currentMatchIndex = ref(0)
const totalMatches = ref(0)
const contentRef = ref<HTMLElement | null>(null)
let searchTimer: ReturnType<typeof setTimeout> | null = null

// 带认证的预览 Blob URL（图片/音频通过 fetch + token 获取后创建）
const previewUrl = ref('')

// 视频流式播放 URL：不走 blob（GB 级视频整文件进内存不可行），先取播放票据
// 再拼 ?ticket= 直连 Range 端点（H-03）；票据请求失败或 <video> 触发 error
// 时置 videoLoadFailed 提示
const videoLoadFailed = ref(false)
const videoStreamUrl = ref('')

/** 拉取播放票据并装载视频流 URL；失败置 videoLoadFailed（弹窗内提示） */
async function loadVideoStreamUrl() {
  videoStreamUrl.value = ''
  if (!props.document || category.value !== 'video') return
  try {
    videoStreamUrl.value = await documentApi.getVideoStreamUrl(
      props.spaceId,
      props.kbId,
      props.document.id,
    )
  } catch {
    videoLoadFailed.value = true
  }
}

/** 拉取图片/音频的带认证 blob URL 供内联预览，切换文档时先释放旧 URL 防泄漏 */
async function loadPreviewUrl() {
  if (!props.document) return
  if (category.value === 'video') {
    await loadVideoStreamUrl()
    return
  }
  if (category.value !== 'image' && category.value !== 'audio') return
  if (previewUrl.value) {
    window.URL.revokeObjectURL(previewUrl.value)
    previewUrl.value = ''
  }
  try {
    previewUrl.value = await documentApi.getDocumentPreviewBlobUrl(
      props.spaceId,
      props.kbId,
      props.document.id,
    )
  } catch {
    previewUrl.value = ''
  }
}

onMounted(loadPreviewUrl)

watch(
  () => props.document?.id,
  () => {
    loadPreviewUrl()
    // 文档切换时重置原文数据与视频错误态（videoStreamUrl 由 loadPreviewUrl
    // 异步重建，:key 变化让 <video> 元素整体重建、丢弃旧加载状态）
    videoLoadFailed.value = false
    parsedText.value = ''
    textError.value = ''
    originalDialogVisible.value = false
  },
)

onUnmounted(() => {
  if (previewUrl.value) {
    window.URL.revokeObjectURL(previewUrl.value)
  }
  if (searchTimer) {
    clearTimeout(searchTimer)
  }
})

// 图片放大弹窗
const imagePreviewVisible = ref(false)

// 点击查看原文
/** 下载下拉分发：source=源文件 / parsed=解析 MD（复用既有下载实现） */
async function handleDownloadCommand(command: string) {
  if (command === 'source') {
    await handleDownloadSource()
  } else if (command === 'parsed') {
    await handleDownloadParsed()
  }
}

async function _handleViewOriginal() {
  originalDialogVisible.value = true
  if (parsedText.value) return

  textLoading.value = true
  textError.value = ''
  try {
    const raw = await documentApi.getDocumentParsedText(
      props.spaceId,
      props.kbId,
      props.document!.id,
    )
    // 后端已在返回前把 figure 短文件名替换为即时预签名 URL（<img> 直连 MinIO）
    parsedText.value = raw
  } catch (err: unknown) {
    const status = (err as { response?: { status?: number } })?.response?.status
    if (status === 404) {
      textError.value = '文档尚未解析完成'
    } else {
      textError.value = '原文加载失败'
    }
    parsedText.value = ''
  } finally {
    textLoading.value = false
  }
}

// 下载源文件
async function handleDownloadSource() {
  if (!props.document) return
  downloadingSource.value = true
  try {
    await documentApi.downloadDocument(
      props.spaceId,
      props.kbId,
      props.document.id,
      props.document.filename,
    )
  } catch {
    // 下载失败已在 interceptor 处理
  } finally {
    downloadingSource.value = false
  }
}

// 下载解析后的 Markdown 全文：文件名 = 原文件名去扩展名 + .md
async function handleDownloadParsed() {
  if (!props.document) return
  downloadingParsed.value = true
  try {
    const stem = props.document.filename?.replace(/\.[^.]*$/, '') || props.document.filename
    await documentApi.downloadDocumentParsedText(
      props.spaceId,
      props.kbId,
      props.document.id,
      `${stem}.md`,
    )
  } catch {
    // 下载失败已在 interceptor 处理
  } finally {
    downloadingParsed.value = false
  }
}

// ===== 搜索功能 =====

function handleDialogOpened() {
  // 弹窗打开后，若已有搜索词，重新应用高亮
  if (searchQuery.value) {
    nextTick(() => applySearch())
  }
}

function handleDialogClose() {
  // 清理搜索状态（DOM 会被 destroy-on-close 销毁）
  totalMatches.value = 0
  currentMatchIndex.value = 0
}

/** 搜索输入防抖 250ms 后重新应用高亮 */
function handleSearchInput() {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    nextTick(() => applySearch())
  }, 250)
}

function handleSearchKeydown(e: KeyboardEvent) {
  e.preventDefault()
  if (e.shiftKey) {
    prevMatch()
  } else {
    nextMatch()
  }
}

/** 在渲染内容中搜索并高亮匹配文本 */
function applySearch() {
  if (!contentRef.value) return
  clearHighlights()

  const query = searchQuery.value.trim()
  if (!query) {
    totalMatches.value = 0
    currentMatchIndex.value = 0
    return
  }

  const lowerQuery = query.toLowerCase()
  const matches: HTMLElement[] = []

  // 收集可搜索的文本节点
  const walker = document.createTreeWalker(contentRef.value, NodeFilter.SHOW_TEXT)
  const textNodes: Text[] = []
  while (walker.nextNode()) {
    const node = walker.currentNode as Text
    const parent = node.parentElement
    if (!parent) continue
    if (parent.tagName === 'SCRIPT' || parent.tagName === 'STYLE') continue
    if (
      parent.classList.contains('search-highlight') ||
      parent.classList.contains('search-highlight-current')
    )
      continue
    if (!node.textContent) continue
    textNodes.push(node)
  }

  // 从后往前替换，避免偏移
  for (let i = textNodes.length - 1; i >= 0; i--) {
    const textNode = textNodes[i]
    if (!textNode) continue
    const text = textNode.textContent || ''
    const lowerText = text.toLowerCase()

    if (!lowerText.includes(lowerQuery)) continue

    const fragment = document.createDocumentFragment()
    let lastIndex = 0
    let pos = lowerText.indexOf(lowerQuery)

    while (pos !== -1) {
      if (pos > lastIndex) {
        fragment.appendChild(document.createTextNode(text.slice(lastIndex, pos)))
      }
      const mark = document.createElement('mark')
      mark.className = 'search-highlight'
      mark.textContent = text.slice(pos, pos + query.length)
      fragment.appendChild(mark)
      matches.push(mark)
      lastIndex = pos + query.length
      pos = lowerText.indexOf(lowerQuery, lastIndex)
    }

    if (lastIndex < text.length) {
      fragment.appendChild(document.createTextNode(text.slice(lastIndex)))
    }

    textNode.parentNode?.replaceChild(fragment, textNode)
  }

  // matches 是从后往前收集的，需要反转以匹配文档顺序
  matches.reverse()
  totalMatches.value = matches.length
  currentMatchIndex.value = matches.length > 0 ? 1 : 0

  if (matches.length > 0) {
    const first = matches[0]
    if (first) {
      first.classList.add('search-highlight-current')
      first.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }
  }
}

/** 移除全部搜索高亮 mark，把文本合并还原回原文本节点 */
function clearHighlights() {
  if (!contentRef.value) return
  const marks = contentRef.value.querySelectorAll(
    'mark.search-highlight, mark.search-highlight-current',
  )
  marks.forEach((mark) => {
    const parent = mark.parentNode
    if (parent) {
      parent.replaceChild(document.createTextNode(mark.textContent || ''), mark)
      parent.normalize()
    }
  })
}

function nextMatch() {
  if (totalMatches.value === 0) return
  const idx = currentMatchIndex.value % totalMatches.value
  const nextIdx = (idx + 1) % totalMatches.value
  navigateToMatch(nextIdx)
}

function prevMatch() {
  if (totalMatches.value === 0) return
  const idx = currentMatchIndex.value - 1
  const prevIdx = idx <= 0 ? totalMatches.value - 1 : idx - 1
  navigateToMatch(prevIdx)
}

/** 跳到第 index（0 起）处匹配，滚动至视口中央并同步计数显示 */
function navigateToMatch(index: number) {
  if (!contentRef.value) return
  const marks = contentRef.value.querySelectorAll(
    'mark.search-highlight, mark.search-highlight-current',
  )
  if (index < 0 || index >= marks.length) return

  marks.forEach((m) => m.classList.remove('search-highlight-current'))
  const target = marks[index]
  if (!target) return
  target.classList.add('search-highlight-current')
  target.scrollIntoView({ behavior: 'smooth', block: 'center' })
  currentMatchIndex.value = index + 1
}
</script>

<style scoped>
.original-preview {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

.preview-section {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-4);
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-xl);
}

.preview-section-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.preview-section-header h4 {
  margin: 0;
  font-size: var(--text-md);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
}

/* 文件信息 + 操作区 */
.file-info-section {
  gap: var(--space-4);
}

.source-info {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  min-width: 0;
}

.source-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  border-radius: var(--radius-md);
  background: var(--color-bg-hover);
  color: var(--color-text-secondary);
  flex-shrink: 0;
}

.source-icon-image {
  color: var(--color-file-image);
  background: var(--color-file-image-bg);
}
.source-icon-video {
  color: var(--color-file-video);
  background: var(--color-file-video-bg);
}
.source-icon-audio {
  color: var(--color-file-audio);
  background: var(--color-file-audio-bg);
}

.source-detail {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
  min-width: 0;
}

.source-filename {
  margin: 0;
  font-size: var(--text-sm);
  font-weight: var(--weight-medium);
  color: var(--color-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.source-meta {
  margin: 0;
  font-size: var(--text-xs);
  color: var(--color-text-muted);
}

.file-actions {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: var(--space-2);
}

/* 两个操作按钮等宽：避免“查看原文/下载源文件”字数不同导致宽度不一，
   以及下载 loading 转圈时图标替换造成的宽度抖动。 */
.file-actions .el-button {
  width: 100%;
  margin: 0;
}

/* 图片内联预览 */
.image-inline {
  padding: var(--space-3);
}

.preview-image {
  max-width: 100%;
  max-height: 400px;
  border-radius: var(--radius-md);
  object-fit: contain;
  cursor: pointer;
  transition: opacity var(--transition-fast);
}

.preview-image:hover {
  opacity: 0.9;
}

/* 音频内联播放 */
.audio-inline {
  padding: var(--space-3);
  align-items: center;
}

.audio-player {
  width: 100%;
  max-width: 320px;
}

/* 视频内联播放 */
.video-inline {
  padding: var(--space-3);
}

.video-player {
  width: 100%;
  max-height: 480px;
  border-radius: var(--radius-md);
  background: #000;
}

.video-error {
  margin: var(--space-2) 0 0;
  font-size: var(--text-xs);
  color: var(--color-danger);
}

/* 标题栏 */
.original-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  padding: var(--space-4) var(--space-5);
  border-bottom: 1px solid var(--color-border-light);
  background: var(--color-bg-card);
}

.original-header__titles {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.original-header__eyebrow {
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--color-primary);
}

.original-header__filename {
  font-family: var(--font-display);
  font-size: var(--text-md);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.original-header__close {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: var(--color-text-muted);
  cursor: pointer;
  transition:
    background var(--transition-fast),
    color var(--transition-fast);
}

.original-header__close:hover {
  background: var(--color-bg-hover);
  color: var(--color-text);
}

.original-header__close:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

/* 搜索栏：紧贴标题栏下方，hairline 分隔 */
.search-bar {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-5);
  border-bottom: 1px solid var(--color-border-light);
  background: var(--color-bg-card);
  flex-shrink: 0;
}

.search-bar :deep(.el-input) {
  flex: 1;
}

.search-nav {
  display: flex;
  align-items: center;
  gap: var(--space-1);
  flex-shrink: 0;
}

.search-count {
  font-size: var(--text-xs);
  color: var(--color-text-muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  min-width: 3em;
  text-align: center;
}

/* 内容区：阅读区，padding 留白 + 精致滚动条 */
.original-dialog-content {
  flex: 1;
  /* flex item 默认 min-height:auto 会被内容撑开，overflow 不触发滚动；
     置 0 才能限制在剩余空间内、内部上下滚动 */
  min-height: 0;
  overflow-y: auto;
  padding: var(--space-5) var(--space-6);
  background: var(--color-bg-card);
  scrollbar-width: thin;
  scrollbar-color: var(--color-border) transparent;
}

.original-dialog-content::-webkit-scrollbar {
  width: 8px;
}

.original-dialog-content::-webkit-scrollbar-thumb {
  background: var(--color-border);
  border-radius: 4px;
  border: 2px solid var(--color-bg-card);
}

.original-dialog-content::-webkit-scrollbar-thumb:hover {
  background: var(--color-text-faint);
}

/* 搜索高亮 */
:deep(.search-highlight) {
  background: rgba(255, 213, 79, 0.6);
  color: inherit;
  padding: 1px 0;
  border-radius: 2px;
}

:deep(.search-highlight-current) {
  background: rgba(255, 171, 0, 0.85);
  color: inherit;
  padding: 1px 0;
  border-radius: 2px;
}

.image-preview-dialog :deep(.el-dialog__body) {
  padding: 0;
}
</style>

<!-- 非 scoped：el-dialog 被 teleport 到 body，scoped 无法命中默认 header；
     覆盖 el-dialog 默认外观（居中模态，遮罩由 el-dialog 默认 modal 提供） -->
<style>
/* 强制 overlay 用 flex 居中，不依赖 align-center prop
   （el-dialog append-to-body teleport 到 body 外，prop 驱动的居中 class 不稳，用全局非 scoped 命中） */
.el-overlay-dialog:has(.original-dialog) {
  display: flex !important;
  align-items: center !important;
  justify-content: center !important;
}

/* 固定长宽窗口：宽 820px（prop）、高 80vh，flex column 让 header 固定、body 占满剩余 */
.original-dialog.el-dialog {
  margin: 0 !important;
  max-width: 92vw;
  height: 80vh;
  max-height: 88vh;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--color-border-light);
  border-radius: 20px;
  background: var(--color-bg-card);
  box-shadow:
    0 24px 60px -16px rgba(15, 23, 42, 0.22),
    0 8px 20px -8px rgba(15, 23, 42, 0.12);
  overflow: hidden;
}

/* 去掉 el-dialog 默认 header padding 与关闭按钮，用自定义 #header slot；
   flex-shrink:0 保证标题栏始终固定、不被压缩 */
.original-dialog .el-dialog__header {
  padding: 0;
  margin: 0;
  border: 0;
  flex-shrink: 0;
}

/* body 占满剩余高度、内部 flex column 容纳搜索栏 + 内容区；
   min-height:0 是 flex item 滚动的关键（teleport 到 body 外，必须用全局非 scoped 样式命中） */
.original-dialog .el-dialog__body {
  padding: 0;
  margin: 0;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--color-bg-card);
}

.original-dialog .el-dialog__headerbtn {
  display: none;
}
</style>
