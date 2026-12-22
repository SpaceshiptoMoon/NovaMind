<template>
  <div class="document-view">
    <div class="kb-layout">

      <div class="kb-content">
        <!-- 非法 kbId（地址栏手改/坏链接）空态，替代打出 NaN 请求 -->
        <el-empty v-if="kbInvalid" description="知识库不存在或链接无效，请从知识库列表重新进入" />

        <section v-else class="page-head">
          <div class="page-head__main">
            <p class="page-head__eyebrow">知识库</p>
            <h1 class="page-head__title">{{ kbName || '文档管理' }}</h1>
            <p class="page-head__desc" :title="inheritSummary">
              <span class="inherit-dot" :class="{ 'is-off': !embeddingInfo.textModel }"></span>
              <span class="page-head__desc-text">{{ inheritSummary }}</span>
            </p>
          </div>
          <el-button v-if="canEdit" type="primary" class="page-head__cta" @click="showUploadDialog">
            <el-icon><Upload /></el-icon>
            上传文档
          </el-button>
        </section>

        <!-- 单行工具栏：统计（左）+ 批量操作 + 搜索筛选（右），替代旧的两层空条 -->
        <div class="list-toolbar">
          <div class="stats-inline">
            <div class="stats-item">
              <span class="stats-label">文档</span>
              <strong class="stats-value">{{ kbStats.document_count }}</strong>
            </div>
            <span class="stats-divider"></span>
            <div class="stats-item">
              <span class="stats-label">分块</span>
              <strong class="stats-value">{{ kbStats.chunk_count }}</strong>
            </div>
            <span class="stats-divider"></span>
            <div class="stats-item">
              <span class="stats-label">已完成</span>
              <strong class="stats-value">{{ kbStats.completed_documents }}</strong>
            </div>
            <!-- 与知识库卡片同一套三桶：失败 / 处理中（排队+运行）/ 待处理（未触发+已取消），非零才显示 -->
            <template v-if="kbStats.failed_documents > 0">
              <span class="stats-divider"></span>
              <!-- 失败桶可点：跳任务列表并预筛选含失败子项的批次（走查 P0-1 反向定位路径） -->
              <button type="button" class="stats-item stats-item--link" title="查看含失败子项的任务批次" @click="goFailedTasks">
                <span class="stats-label">失败</span>
                <strong class="stats-value is-danger">{{ kbStats.failed_documents }}</strong>
              </button>
            </template>
            <template v-if="activeDocCount > 0">
              <span class="stats-divider"></span>
              <div class="stats-item">
                <span class="stats-label">处理中</span>
                <strong class="stats-value is-warning">{{ activeDocCount }}</strong>
              </div>
            </template>
            <template v-if="idleDocCount > 0">
              <span class="stats-divider"></span>
              <div class="stats-item">
                <span class="stats-label">待处理</span>
                <strong class="stats-value is-muted">{{ idleDocCount }}</strong>
              </div>
            </template>
          </div>
          <div class="right-actions">
            <!-- 本页全选（半选态）：勾选追加当前页全部，取消移除当前页全部，其它页选择保留 -->
            <el-checkbox
              class="select-all-check"
              :model-value="allSelected"
              :indeterminate="someSelected"
              @change="toggleSelectAllPage"
            >
              全选本页
            </el-checkbox>
            <el-button v-if="selectedIds.length > 0 && canEdit" @click="showProcessDialog(selectedIds)">
              批量处理 ({{ selectedIds.length }})
            </el-button>
            <el-input
              v-model="searchKeyword"
              class="search-input"
              placeholder="搜索文件名"
              maxlength="100"
              clearable
              @keyup.enter="handleSearch"
              @clear="handleSearch"
            >
              <template #prefix
                ><el-icon><Search /></el-icon
              ></template>
            </el-input>
            <el-button v-if="selectedIds.length > 0 && canEdit" @click="showProcessDialog(selectedIds)">
              批量处理 ({{ selectedIds.length }})
            </el-button>
          </div>
        </div>

        <!-- 筛选行：状态 + 上传/完成时间范围 + 文件格式，行尾重置（操作行只留动作，筛选全部收拢到本行）。
            每组「标签+控件」包进 filter-group 整体换行，避免标签与控件被 wrap 边界拆开 -->
        <div class="filter-row">
          <div class="filter-group">
            <span class="filter-label">状态</span>
            <el-select
              v-model="statusFilter"
              class="status-filter"
              placeholder="全部状态"
              clearable
              @change="handleStatusFilterChange"
              @clear="handleStatusFilterChange"
            >
              <el-option
                v-for="item in statusOptions"
                :key="item.value"
                :label="item.label"
                :value="item.value"
              />
            </el-select>
          </div>
          <div class="filter-group">
            <span class="filter-label">上传时间</span>
            <el-date-picker
              v-model="uploadedRange"
              type="datetimerange"
              class="range-picker"
              start-placeholder="开始"
              end-placeholder="结束"
              value-format="YYYY-MM-DDTHH:mm:ss"
              clearable
              @change="handleFilterChange"
            />
          </div>
          <div class="filter-group">
            <span class="filter-label">完成时间</span>
            <el-date-picker
              v-model="completedRange"
              type="datetimerange"
              class="range-picker"
              start-placeholder="开始"
              end-placeholder="结束"
              value-format="YYYY-MM-DDTHH:mm:ss"
              clearable
              @change="handleFilterChange"
            />
          </div>
          <div class="filter-group">
            <span class="filter-label">格式</span>
            <el-select
              v-model="fileTypeFilter"
              class="file-type-filter"
              placeholder="全部格式"
              clearable
              filterable
              @change="handleFilterChange"
              @clear="handleFilterChange"
            >
              <el-option
                v-for="ft in fileTypeOptions"
                :key="ft"
                :label="ft.toUpperCase()"
                :value="ft"
              />
            </el-select>
          </div>
          <el-button v-if="hasActiveFilters" class="filter-reset" link @click="handleClearFilters">
            重置筛选
          </el-button>
        </div>

        <!-- 文档列表（Drive/飞书式密集表格：类型图标 + 名称 + 状态点 + 元信息可排序 + 行内操作） -->
        <div v-loading="loading" class="doc-table-wrap">
          <div v-if="documents.length === 0 && !loading" class="doc-table-empty">
            <EmptyState
              :variant="hasActiveFilters ? 'search' : 'data'"
              :headline="hasActiveFilters ? '没有符合条件的文档' : '还没有文档'"
              :description="
                hasActiveFilters
                  ? '换个关键词或清除筛选条件再试'
                  : '上传 PDF、Word、Markdown 等文件，处理后即可检索提问'
              "
            >
              <el-button v-if="hasActiveFilters" @click="handleClearFilters">
                清除筛选条件
              </el-button>
              <el-button v-else type="primary" @click="showUploadDialog">
                <el-icon><Upload /></el-icon>
                上传第一个文档
              </el-button>
            </EmptyState>
          </div>
          <el-table
            v-else
            :data="documents"
            class="doc-table"
            @selection-change="onSelectionChange"
            @row-click="onRowClick"
          >
            <el-table-column type="selection" width="40" />
            <el-table-column label="类型" width="70" align="center">
              <template #default="{ row }">
                <span
                  class="doc-type-icon"
                  :style="{
                    background: getFileTypeStyle(row.file_type).bg,
                    color: getFileTypeStyle(row.file_type).color,
                  }"
                  >{{ row.file_type.toUpperCase().slice(0, 3) }}</span
                >
              </template>
            </el-table-column>
            <el-table-column prop="filename" label="名称" min-width="420" sortable>
              <template #default="{ row }">
                <div class="doc-name-cell">
                  <span class="doc-name" :title="row.filename" @click.stop="goToDetail(row.id)">{{
                    row.filename
                  }}</span>
                  <span class="doc-name-sub">
                    {{ formatFileSize(row.file_size) }}
                    <template v-if="row.chunk_count"> · {{ row.chunk_count }} 分块</template>
                    <template v-if="row.status === DOC_STATUS.COMPLETED && row.completed_at">
                      · 完成 {{ formatShortDate(row.completed_at) }}</template
                    >
                    <template v-else> · {{ formatShortDate(row.created_at) }} 上传</template>
                  </span>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="110">
              <template #default="{ row }">
                <span class="doc-status" :class="`is-s${row.status ?? 0}`">
                  <span class="doc-status-dot"></span>{{ getStatusConfig(row.status).text }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="88" align="center">
              <template #default="{ row }">
                <el-dropdown
                  class="doc-row-kebab"
                  trigger="click"
                  @command="(cmd: string) => handleRowCommand(cmd, row)"
                >
                  <!-- click.stop（D-16）：阻断冒泡到 el-table row-click，否则点击 kebab 直接跳详情，菜单永远打不开 -->
                  <el-button class="is-kebab" :icon="MoreFilled" text size="small" aria-label="文档操作" @click.stop />
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item v-if="canEdit && canProcess(row)" :icon="VideoPlay" command="process">处理</el-dropdown-item>
                      <el-dropdown-item v-if="canEdit && canCancel(row)" :icon="Close" command="cancel">取消处理</el-dropdown-item>
                      <el-dropdown-item v-if="canEdit && canRetry(row)" :icon="RefreshRight" command="retry">重试</el-dropdown-item>
                      <el-dropdown-item :icon="View" command="detail">详情</el-dropdown-item>
                      <el-dropdown-item
                        v-if="canEdit && canDelete(row)"
                        :icon="Delete"
                        command="delete"
                        class="is-danger-item"
                        divided
                        >删除</el-dropdown-item
                      >
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <Pagination
          :page="currentPage"
          :page-size="pageSize"
          :total="total"
          :page-sizes="[10, 20, 50, 100]"
          layout="total, sizes, prev, pager, next"
          @update:page="
            (p: number) => {
              currentPage = p
              fetchDocuments()
            }
          "
          @update:page-size="
            (s: number) => {
              pageSize = s
              currentPage = 1
              fetchDocuments()
            }
          "
        />

        <el-dialog
          v-model="uploadDialogVisible"
          title="上传文档"
          width="680px"
          destroy-on-close
          class="upload-dialog"
        >
          <el-upload
            ref="uploadRef"
            :auto-upload="false"
            :limit="200"
            multiple
            :file-list="fileList"
            :on-change="handleFileChange"
            :on-remove="handleFileRemove"
            :on-exceed="handleExceed"
            :accept="uploadAccept"
            drag
            class="upload-area"
          >
            <div class="upload-inner">
              <el-icon class="upload-icon"><UploadFilled /></el-icon>
              <div class="upload-text">拖拽文件到此处，或<em>点击上传</em></div>
              <div class="upload-tip">
                {{ uploadTipText }}
              </div>
              <el-button
                text
                type="primary"
                class="upload-folder-btn"
                @click.stop="triggerFolderPick"
              >
                <el-icon><FolderOpened /></el-icon>
                选择文件夹
              </el-button>
            </div>
          </el-upload>
          <input
            ref="folderInputRef"
            type="file"
            multiple
            hidden
            class="hidden-folder-input"
            v-bind="{ webkitdirectory: true, directory: true }"
            @change="handleFolderChange"
          />
          <div v-if="uploadProgressVisible" class="chunk-progress">
            <el-progress :percentage="uploadProgress" :stroke-width="10" />
            <div class="chunk-progress-tip">大文件分片上传中，请勿关闭页面</div>
          </div>
          <template #footer>
            <el-button @click="uploadDialogVisible = false">取消</el-button>
            <el-button
              type="primary"
              :loading="uploadLoading"
              @click="handleUpload"
              :disabled="selectedFiles.length === 0"
            >
              上传 ({{ selectedFiles.length }})
            </el-button>
          </template>
        </el-dialog>

        <el-dialog v-model="processDialogVisible" title="处理文档" width="480px" destroy-on-close>
          <p class="process-desc">
            将对选中的 {{ processTargetIds.length }} 个文档执行切分、解析和向量化。
          </p>
          <template #footer>
            <el-button @click="processDialogVisible = false">取消</el-button>
            <el-button type="primary" :loading="processLoading" @click="handleProcess">
              开始处理
            </el-button>
          </template>
        </el-dialog>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 知识库文档管理页。
 *
 * 对应路由 /home/spaces/:id/knowledge-bases/:kbId/documents，展示知识库概览统计与
 * 空间继承能力（embedding/数据类型），承载文档上传（多选 + 文件夹递归）、搜索筛选、
 * 卡片式批量选择、单文档处理/取消/重试/删除，跳详情时携带页码供返回恢复。
 * 存在待处理/处理中文档时每 5s 静默轮询刷新，全部到终态自动停止。
 */

import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Close,
  Delete,
  FolderOpened,
  RefreshRight,
  Search,
  Upload,
  UploadFilled,
  VideoPlay,
  View,
  MoreFilled,
} from '@element-plus/icons-vue'
import type { UploadFile } from 'element-plus'

import { documentApi, knowledgeBaseApi } from '@/api/knowledge'
import { spaceApi } from '@/api/space'
import type { BatchUploadResponse, Document as DocType, KBStats } from '@/api/types'
import {
  fileTypeStyles,
  getFileMaxSize,
  getFileTypeStyle,
  getUploadAccept,
  hasModality,
  normalizeSpaceTypes,
  taskStatusMap,
} from '@/components/knowledge'
import Pagination from '@/components/common/Pagination.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { useActivityPolling } from '@/composables/useActivityPolling'
import { useSpaceAccess } from '@/composables/useSpaceAccess'
import { formatDuration, formatFileSize, formatShortDate } from '@/utils/format'

const route = useRoute()
const router = useRouter()
// 空间访问上下文：上传/处理/删除按钮渲染唯一依据（UI=API 同源）
const { canEdit } = useSpaceAccess()

/** 失败桶点击：跳任务列表预筛选含失败子项的批次（route query 驱动任务页筛选器） */
function goFailedTasks() {
  void router.push({
    path: `/home/spaces/${spaceId.value}/knowledge-bases/${kbId.value}/tasks`,
    query: { status: 'failed' },
  })
}

const spaceId = computed(() => Number(route.params.id))
// 非法 kbId（手改地址栏/坏链接 → NaN）兜 0；onMounted 拦截后走空态，不打 NaN 请求
const kbId = computed(() => Number(route.params.kbId) || 0)
const kbInvalid = computed(() => kbId.value === 0)


const loading = ref(false)
const uploadLoading = ref(false)
const processLoading = ref(false)
const uploadDialogVisible = ref(false)
const processDialogVisible = ref(false)

// 分片上传聚合进度（>100MB 单文件自动走分片路径时展示）
const uploadProgress = ref(0)
const uploadProgressVisible = ref(false)

const spaceTypes = ref<string[]>(['text'])
const kbName = ref('')
const EMPTY_KB_STATS: KBStats = {
  document_count: 0,
  chunk_count: 0,
  total_size_mb: 0,
  unprocessed_documents: 0,
  pending_documents: 0,
  processing_documents: 0,
  completed_documents: 0,
  failed_documents: 0,
  cancelled_documents: 0,
}
const kbStats = ref<KBStats>({ ...EMPTY_KB_STATS })
// 头部三桶与知识库卡片同口径：排队中算"处理中"（系统自动消费），未触发与已取消算"待处理"（需用户动作）
const activeDocCount = computed(
  () => Number(kbStats.value.processing_documents) + Number(kbStats.value.pending_documents),
)
const idleDocCount = computed(
  () => Number(kbStats.value.unprocessed_documents) + Number(kbStats.value.cancelled_documents),
)
const embeddingInfo = ref({
  textModel: '',
  textDimension: null as number | null,
})
const documents = ref<DocType[]>([])
const total = ref(0)
const currentPage = ref(1)
const pageSize = ref(20)
const fileList = ref<UploadFile[]>([])
const selectedFiles = ref<File[]>([])
const folderInputRef = ref<HTMLInputElement | null>(null)
// 单次上传文件数上限（与后端 MAX_BATCH_FILE_COUNT 对齐，支持文件夹整体上传）
const MAX_UPLOAD_COUNT = 200
// 文件夹选择时手动入队的 uid 基数，取负值避免与 el-upload 内部正序 uid 冲突
let folderFileUid = -1
const selectedIds = ref<number[]>([])

/** 全选态：当前页全部已选（列表非空才有全选语义） */
const allSelected = computed(
  () =>
    documents.value.length > 0 && documents.value.every((d) => selectedIds.value.includes(d.id)),
)

/** 半选态：当前页部分已选 */
const someSelected = computed(
  () => !allSelected.value && documents.value.some((d) => selectedIds.value.includes(d.id)),
)

/** 本页全选/清除：勾选追加当前页全部未选 id，取消移除当前页全部 id（其它页选择保留，
 * 支持跨页累积后一次批量处理）。 */
function toggleSelectAllPage(checked: boolean | string | number) {
  const pageIds = documents.value.map((d) => d.id)
  if (checked) {
    selectedIds.value = [...new Set([...selectedIds.value, ...pageIds])]
  } else {
    selectedIds.value = selectedIds.value.filter((id) => !pageIds.includes(id))
  }
}
const processTargetIds = ref<number[]>([])
const statusFilter = ref<number | undefined>(undefined)
// 文件名搜索关键词（回车或清空时提交）
const searchKeyword = ref('')
// 上传时间范围 [start, end]（datetimerange，value-format 已是 ISO8601 字符串）
const uploadedRange = ref<[string, string] | null>(null)
// 处理完成时间范围（按最新任务 completed_at，从未完成的文档被后端排除）
const completedRange = ref<[string, string] | null>(null)
// 文件格式筛选（小写扩展名等值，与后端 file_type 列口径一致）
const fileTypeFilter = ref<string | undefined>(undefined)

const statusOptions = [
  { label: '待处理', value: 0 },
  { label: '处理中', value: 1 },
  { label: '已完成', value: 2 },
  { label: '失败', value: 3 },
  { label: '已取消', value: 4 },
]

// 格式筛选项来源：fileTypeStyles 已枚举全部受支持扩展名
const fileTypeOptions = Object.keys(fileTypeStyles)

/** 是否有任一筛选生效（空态文案与「清除筛选」按钮的判据） */
const hasActiveFilters = computed(
  () =>
    searchKeyword.value.trim() !== '' ||
    statusFilter.value !== undefined ||
    !!uploadedRange.value ||
    !!completedRange.value ||
    fileTypeFilter.value !== undefined,
)

const uploadAccept = computed(() => getUploadAccept(spaceTypes.value))
// 文件夹选择不接受 accept 属性，需按扩展名白名单手动过滤
const allowedExtensions = computed(
  () => new Set(uploadAccept.value.split(',').map((e) => e.trim().toLowerCase())),
)
const readableSpaceTypes = computed(() => {
  const labels: Record<string, string> = {
    text: '文本',
    image: '图片',
    video: '视频',
    audio: '音频',
  }
  return spaceTypes.value.map((item) => labels[item] || item).join(' / ')
})

/** 页头继承能力一行摘要：向量模型状态 + 可用类型（替代旧的双卡占版面） */
const inheritSummary = computed(() => {
  const model = embeddingInfo.value.textModel
  const dim = embeddingInfo.value.textDimension
  const modelPart = model ? `${model}${dim ? `（${dim} 维）` : ''}` : '向量模型未配置'
  return `${modelPart} · 可上传 ${readableSpaceTypes.value}`
})

const uploadTipText = computed(() => {
  const parts: string[] = []
  if (hasModality(spaceTypes.value, 'text')) parts.push('PDF/DOC/DOCX/TXT/MD/CSV/HTML/JSON')
  if (hasModality(spaceTypes.value, 'image')) parts.push('JPG/PNG/GIF/WebP')
  if (hasModality(spaceTypes.value, 'video')) parts.push('MP4/MOV/AVI/MKV/WebM')
  if (hasModality(spaceTypes.value, 'audio')) parts.push('MP3/WAV/FLAC/AAC/OGG/M4A')
  const maxMB = Math.max(
    ...spaceTypes.value.map((t) => ({ text: 100, image: 100, video: 500, audio: 200 })[t] || 100),
  )
  const docHint = hasModality(spaceTypes.value, 'text') ? '，其中 .doc 会自动转换为 .docx' : ''
  return `支持 ${parts.join(' + ')}${docHint}，视频最大 500MB，音频最大 200MB，其它最大 ${maxMB}MB，最多 ${MAX_UPLOAD_COUNT} 个`
})

// 表格勾选：勾选集合跨页累积（批量处理按钮消费 selectedIds）
function onSelectionChange(rows: DocType[]) {
  selectedIds.value = rows.map((r) => r.id)
}

/** 行点击 → 文档详情（勾选列点击不触发） */
function onRowClick(row: DocType, column?: { type?: string }) {
  if (column?.type === 'selection') return
  goToDetail(row.id)
}

/** 行尾 kebab 命令分发（处理/取消/重试/详情/删除） */
function handleRowCommand(cmd: string, row: DocType) {
  if (cmd === 'process') handleProcessSingle(row)
  else if (cmd === 'cancel') handleCancelSingle(row)
  else if (cmd === 'retry') handleRetrySingle(row)
  else if (cmd === 'delete') handleDelete(row)
  else goToDetail(row.id)
}

/**
 * 校验单个文件（扩展名 + 大小）并加入待上传队列。
 * el-upload 的 on-change 与文件夹选择两条路径共用，避免逻辑分叉。
 * 返回 true 表示入队成功；失败时自行弹出提示，调用方负责回滚 fileList 展示。
 */
function addFile(file: File): boolean {
  const ext = file.name.split('.').pop()?.toLowerCase() || ''
  const maxSizeMB = getFileMaxSize(ext)
  if (file.size > maxSizeMB * 1024 * 1024) {
    ElMessage.error(`文件 "${file.name}" 大小不能超过 ${maxSizeMB}MB`)
    return false
  }
  selectedFiles.value.push(file)
  return true
}

function handleFileChange(file: UploadFile) {
  if (!file.raw) {
    ElMessage.warning('文件读取失败，请重新选择')
    return
  }
  if (!addFile(file.raw)) {
    // 校验失败：el-upload 已把该项加入 fileList，这里移除展示
    fileList.value = fileList.value.filter((f) => f.uid !== file.uid)
  }
}

function handleFileRemove(file: UploadFile) {
  selectedFiles.value = selectedFiles.value.filter(
    (f) => f.name !== file.name || f.lastModified !== file.raw?.lastModified,
  )
}

function handleExceed() {
  ElMessage.warning(`最多只可上传 ${MAX_UPLOAD_COUNT} 个文件`)
}

/** 触发隐藏的文件夹选择 input。点击事件 stop 以免冒泡到 el-upload 打开普通文件选择。 */
function triggerFolderPick() {
  folderInputRef.value?.click()
}

/** 文件夹选择回调：递归收集文件夹下所有文件，按扩展名白名单与大小过滤后入队。 */
function handleFolderChange(e: Event) {
  const input = e.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  if (!files.length) return

  let added = 0
  let skippedType = 0
  let skippedSize = 0
  for (const file of files) {
    if (selectedFiles.value.length >= MAX_UPLOAD_COUNT) {
      ElMessage.warning(`已达单次上传上限 ${MAX_UPLOAD_COUNT} 个文件，其余已忽略`)
      break
    }
    const ext = file.name.split('.').pop()?.toLowerCase() || ''
    if (!allowedExtensions.value.has(`.${ext}`)) {
      skippedType++
      continue
    }
    const maxSizeMB = getFileMaxSize(ext)
    if (file.size > maxSizeMB * 1024 * 1024) {
      skippedSize++
      continue
    }
    selectedFiles.value.push(file)
    fileList.value.push({
      name: file.name,
      uid: folderFileUid--,
      raw: file,
      status: 'ready',
    } as UploadFile)
    added++
  }

  if (added) {
    const detail = [
      skippedType && `${skippedType} 个不支持的类型`,
      skippedSize && `${skippedSize} 个超大小`,
    ]
      .filter(Boolean)
      .join('，')
    ElMessage.success(`已添加 ${added} 个文件${detail ? `（跳过 ${detail}）` : ''}`)
  } else if (skippedType || skippedSize) {
    ElMessage.warning('所选文件夹中没有符合要求的文件')
  }
  // 重置 input.value，否则连续选择同一文件夹不触发 change
  input.value = ''
}

function showUploadDialog() {
  fileList.value = []
  selectedFiles.value = []
  uploadDialogVisible.value = true
}

/** 上传入队文件：单文件走单传接口，多文件走批量接口并逐项播报成败。 */
async function handleUpload() {
  if (selectedFiles.value.length === 0) {
    ElMessage.warning('请选择要上传的文件')
    return
  }

  uploadLoading.value = true
  try {
    const singleFile = selectedFiles.value[0]
    if (selectedFiles.value.length === 1 && !singleFile) {
      ElMessage.warning('未找到可上传文件，请重新选择')
      return
    }
    const filesToSend = selectedFiles.value.length === 1 ? singleFile : selectedFiles.value
    if (!filesToSend) {
      ElMessage.warning('未找到可上传文件，请重新选择')
      return
    }

    // 单文件超阈值自动切分片上传（大视频防单请求巨体；分片天然绕开
    // nginx client_max_body_size，单片 timeout/重试让慢网络可恢复）
    const CHUNKED_THRESHOLD = 100 * 1024 * 1024
    if (!Array.isArray(filesToSend) && filesToSend.size > CHUNKED_THRESHOLD) {
      uploadProgress.value = 0
      uploadProgressVisible.value = true
      try {
        await documentApi.uploadDocumentChunked(
          spaceId.value,
          kbId.value,
          filesToSend,
          (percent) => {
            uploadProgress.value = percent
          },
        )
        ElMessage.success('文档分片上传成功')
        uploadDialogVisible.value = false
        await fetchDocuments()
      } finally {
        uploadProgressVisible.value = false
      }
      return
    }

    const res = await documentApi.uploadDocument(spaceId.value, kbId.value, filesToSend)

    if ('total' in res) {
      const batchRes = res as BatchUploadResponse
      if (batchRes.success.length > 0) {
        ElMessage.success(`${batchRes.success.length} 个文件上传成功`)
      }
      if (batchRes.failed.length > 0) {
        batchRes.failed.forEach((f) => ElMessage.error(`${f.filename}: ${f.error}`))
      }
    } else {
      ElMessage.success('文档上传成功')
    }

    uploadDialogVisible.value = false
    await fetchDocuments()
  } finally {
    uploadLoading.value = false
  }
}

function showProcessDialog(ids: number[]) {
  processTargetIds.value = ids
  processDialogVisible.value = true
}

async function handleProcess() {
  // 用户要求（2026-11-27）：点击「开始处理」立即关闭弹窗，提交在后台完成。
  // 弹窗保持关闭；列表随后轮询/刷新兜底。
  processDialogVisible.value = false
  const targetIds = [...processTargetIds.value]
  selectedIds.value = []
  processLoading.value = true
  try {
    const res = await documentApi.batchProcessDocuments(spaceId.value, kbId.value, {
      document_ids: targetIds,
    })
    // 契约防御（D-15）：旧后端可能不下发 results——缺失时跳过逐条失败提示，
    // 成功 toast + 刷新 + 轮询照常走，不能让 TypeError 卡死列表
    const failedMessages = (res.results ?? [])
      .filter((item) => item.status === 'failed')
      .map((item) => item.message)

    if (res.success > 0) {
      const parts = [`已提交 ${res.success} 个文档`]
      if (res.skipped > 0) parts.push(`${res.skipped} 个跳过`)
      ElMessage.success(parts.join('，'))
    }
    if (failedMessages.length > 0) {
      ElMessage.warning(failedMessages[0])
    }

    await fetchDocuments(false)
    // 批处理为异步落态：提交后立即拉取可能仍读到旧终态（任务刚入队），活跃
    // 判定不成立导致轮询不启动、卡片停留旧态。无条件起一轮状态轮询（5s tick
    // 拉取+活跃判定，终态自动停），首个 tick 即收敛显示。
    statusPolling.start()
  } catch (error: unknown) {
    // 拦截器对 403 全局静默（权限域由页面门控兜底）：按钮显隐是第一道闸，
    // 勾选态残留等路径提交 403 时不能退化成无感知的 console 报错（D-18），
    // 此处按状态补一条提示；其余状态（500/网络层）拦截器已统一弹错，不重复。
    const status = (error as { response?: { status?: number } } | null)?.response?.status
    if (status === 403) {
      ElMessage.error('没有权限批量处理文档，需要编辑者及以上角色')
    }
  } finally {
    processLoading.value = false
  }
}

/** 分页拉取文档列表（带状态/关键词/时间范围/格式过滤），并按活跃文档启停状态轮询。 */
async function fetchDocuments(showLoading = true) {
  if (showLoading) loading.value = true
  try {
    const data = await documentApi.getDocuments(spaceId.value, kbId.value, {
      status: statusFilter.value,
      keyword: searchKeyword.value.trim() || undefined,
      uploaded_from: uploadedRange.value?.[0],
      uploaded_to: uploadedRange.value?.[1],
      completed_from: completedRange.value?.[0],
      completed_to: completedRange.value?.[1],
      file_type: fileTypeFilter.value,
      skip: (currentPage.value - 1) * pageSize.value,
      limit: pageSize.value,
    })
    documents.value = data.items || []
    total.value = data.total || 0
    syncStatusPolling()
    // 统计行与列表同链路刷新（走查 P0-2：上传后「文档 N」与分页器同屏矛盾）
    void fetchStats()
  } finally {
    if (showLoading) loading.value = false
  }
}

/** 拉取 KB 配置/统计（头部统计行数据源），容错：失败保留旧值不炸列表。 */
async function fetchStats() {
  try {
    const kbConfig = await knowledgeBaseApi.getConfig(spaceId.value, kbId.value)
    kbName.value = kbConfig.name || ''
    kbStats.value = { ...EMPTY_KB_STATS, ...kbConfig.stats }
    return kbConfig
  } catch {
    return null
  }
}

// ==================== 任务状态轮询 ====================
// 存在待处理/处理中文档时每 5s 静默刷新列表，全部落到终态后自动停止。
function hasActiveDocuments(): boolean {
  // has_active_task 覆盖 arq 重试等待期（status=0 但任务仍活跃），轮询不停
  // 以便取消/落定后列表及时刷新；字段缺席时回退状态判断（旧数据兼容）。
  return documents.value.some(
    (d) =>
      d.has_active_task ??
      ((d.status ?? 0) === DOC_STATUS.PENDING || (d.status ?? 0) === DOC_STATUS.PROCESSING),
  )
}

// 终态通报（走查 P0-2 深化）：对比前后两轮活跃集合，刚落定终态的文档在
// 动作附近给反馈；批量落定合并成一条避免 toast 堆叠。
let lastActiveIds = new Set<number>()

const statusPolling = useActivityPolling({
  task: async () => {
    const prevActive = lastActiveIds
    await fetchDocuments(false)
    const activeDocs = () =>
      documents.value.filter(
        (d) =>
          d.has_active_task ??
          ((d.status ?? 0) === DOC_STATUS.PENDING || (d.status ?? 0) === DOC_STATUS.PROCESSING),
      )
    const nowActive = activeDocs()
    lastActiveIds = new Set(nowActive.map((d) => d.id))

    const settled = documents.value.filter((d) => prevActive.has(d.id) && !lastActiveIds.has(d.id))
    if (settled.length) {
      const done = settled.filter((d) => (d.status ?? 0) === DOC_STATUS.COMPLETED)
      const failed = settled.filter((d) => (d.status ?? 0) === DOC_STATUS.FAILED)
      if (done.length >= 3) ElMessage.success(`${done.length} 篇文档解析完成`)
      else done.forEach((d) => ElMessage.success(`「${d.filename}」解析完成`))
      failed.forEach((d) => ElMessage.error(`「${d.filename}」解析失败，可重试`))
    }
    return lastActiveIds.size > 0
  },
})

/** 按活跃文档存在性启停轮询（幂等）。 */
function syncStatusPolling(): void {
  if (hasActiveDocuments()) {
    statusPolling.start()
  } else {
    statusPolling.stop()
  }
}

function handleStatusFilterChange() {
  currentPage.value = 1
  fetchDocuments()
}

// 时间范围/格式筛选变更：回到第 1 页重新拉取
function handleFilterChange() {
  currentPage.value = 1
  fetchDocuments()
}

// 回车或清空时提交搜索，回到第 1 页
function handleSearch() {
  currentPage.value = 1
  fetchDocuments()
}

/** 空态一键清除全部筛选（搜索词/状态/时间范围/格式） */
function handleClearFilters() {
  searchKeyword.value = ''
  statusFilter.value = undefined
  uploadedRange.value = null
  completedRange.value = null
  fileTypeFilter.value = undefined
  currentPage.value = 1
  fetchDocuments()
}

function goToDetail(docId: number) {
  // 携带当前页码，详情页“返回文档管理”时回到进入时的页，而非第 1 页
  router.push(
    `/home/spaces/${spaceId.value}/documents/${docId}?kbId=${kbId.value}&fromPage=${currentPage.value}`,
  )
}

async function handleDelete(doc: DocType) {
  try {
    await ElMessageBox.confirm(`确定要删除文档 "${doc.filename}" 吗？此操作不可恢复。`, '警告', {
      confirmButtonText: '确定删除',
      cancelButtonText: '取消',
      type: 'error',
    })
    await documentApi.deleteDocument(spaceId.value, kbId.value, doc.id)
    ElMessage.success('文档已删除')
    await fetchDocuments()
  } catch (error: unknown) {
    if ((error as string) !== 'cancel') {
      return
    }
  }
}

function getStatusConfig(status: number | undefined) {
  return taskStatusMap[status ?? 0] ?? { text: '未知', type: 'info' as const }
}

// 文档状态枚举（与后端 TaskStatus / 前端 taskStatusMap 对齐：
// 0 待处理 / 1 处理中 / 2 已完成 / 3 失败 / 4 已取消）
const DOC_STATUS = {
  PENDING: 0,
  PROCESSING: 1,
  COMPLETED: 2,
  FAILED: 3,
  CANCELLED: 4,
} as const

/**
 * 各状态可执行操作（与后端校验严格对齐，避免按钮可见却报错）：
 * - 0 待处理：无活跃任务时 首次处理/详情/删除；有活跃任务（arq 自动重试等待期
 *   status 回落 0）时 取消/详情——后端活跃判定以 has_active_task 为准
 * - 1 处理中：取消 / 详情            （delete 被后端 DocumentAlreadyProcessingError 拒绝）
 * - 2 已完成：重新处理 / 详情 / 删除
 * - 3 失败：重试 / 详情 / 删除
 * - 4 已取消：重新处理 / 详情 / 删除
 */
function canProcess(doc: DocType): boolean {
  // 首次处理：从未入队解析的文档（仅状态 0 且无活跃任务；重试等待期点了会 409）
  return (doc.status ?? 0) === DOC_STATUS.PENDING && !doc.has_active_task
}

function canReprocess(doc: DocType): boolean {
  // 重新处理：已跑过一次（已完成或已取消）后再次触发
  const s = doc.status ?? 0
  return s === DOC_STATUS.COMPLETED || s === DOC_STATUS.CANCELLED
}

function canCancel(doc: DocType): boolean {
  // 与后端 cancel 接口的活跃判定（PENDING/PROCESSING）同源：覆盖处理中
  // 与 arq 自动重试等待期（status 回落 0 但任务仍可取消）
  return doc.has_active_task ?? (doc.status ?? 0) === DOC_STATUS.PROCESSING
}

function canRetry(doc: DocType): boolean {
  return (doc.status ?? 0) === DOC_STATUS.FAILED
}

function canDelete(doc: DocType): boolean {
  // 有活跃任务的文档后端拒绝删除（DocumentAlreadyProcessingError），不显示必失败按钮
  return !doc.has_active_task
}

async function handleProcessSingle(doc: DocType) {
  const res = await documentApi.batchProcessDocuments(spaceId.value, kbId.value, {
    document_ids: [doc.id],
  })
  // 契约防御（D-15）：results 缺失时跳过逐条定位，仍按成功路径 toast + 刷新 + 轮询
  const item = (res.results ?? []).find((result) => result.document_id === doc.id)
  if (item?.status === 'processing') {
    ElMessage.success(`文档 "${doc.filename}" 已加入任务项 #${item.task_item_id ?? '-'}`)
  } else if (item?.message) {
    ElMessage.warning(item.message)
  } else {
    ElMessage.success(`文档 "${doc.filename}" 已提交处理`)
  }
  await fetchDocuments()
  // 同批处理：无条件起一轮状态轮询，提交竞态由 tick 收敛（终态自动停）
  statusPolling.start()
}

async function handleCancelSingle(doc: DocType) {
  try {
    await ElMessageBox.confirm(
      `确定要取消文档 "${doc.filename}" 的处理吗？已完成的解析步骤会保留。`,
      '取消处理',
      {
        confirmButtonText: '确定取消',
        cancelButtonText: '继续处理',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  await documentApi.cancelDocument(spaceId.value, kbId.value, doc.id)
  ElMessage.success(`已取消文档 "${doc.filename}" 的处理`)
  await fetchDocuments()
}

async function handleRetrySingle(doc: DocType) {
  const res = await documentApi.retryDocument(spaceId.value, kbId.value, doc.id)
  ElMessage.success(`文档 "${doc.filename}" 已重新加入任务项 #${res.task_item_id ?? '-'}`)
  await fetchDocuments()
}

/** 初始化：恢复详情页带回的页码，加载文档列表，再拉 KB 配置/统计与空间继承信息。 */
onMounted(async () => {
  // 非法 kbId：不再发任何请求（文档列表/KB 配置都依赖 kbId），落到模板空态
  if (kbInvalid.value) return
  // 从详情页返回时，恢复进入时的页码（由详情页 back 按钮通过 query.page 带回）
  const queryPage = Number(route.query.page)
  if (Number.isFinite(queryPage) && queryPage > 0) {
    currentPage.value = queryPage
  }
  await fetchDocuments()
  const kbConfig = await fetchStats()
  try {
    if (
      kbConfig?.config?.space_type &&
      Array.isArray(kbConfig.config.space_type) &&
      kbConfig.config.space_type.length > 0
    ) {
      spaceTypes.value = kbConfig.config.space_type
    }

    const space = await spaceApi.getSpace(spaceId.value)
    if (
      !kbConfig?.config?.space_type ||
      !Array.isArray(kbConfig.config.space_type) ||
      kbConfig.config.space_type.length === 0
    ) {
      spaceTypes.value = normalizeSpaceTypes(space.config)
    }
    embeddingInfo.value = {
      textModel: space.config?.embedding?.model || '',
      textDimension: space.config?.embedding?.dimension ?? null,
    }
  } catch {
    // 空间信息拉取失败：保留 KB 配置已取到的默认值
  }
})
</script>

<style scoped>
/* 与其余 KB 子页面同款满高根容器（不带根级 padding），保证 KbSidebar 跨模块切换高度一致；
   顶部呼吸感由 .kb-content 自身 padding 提供 */
.document-view {
  height: 100%;
}

.kb-layout {
  display: flex;
  height: 100%;
}

/* 窄屏：KB 二级侧栏改横向滚动条（WikiBrowserView 960px 同款降级思路，
   侧栏不再挤压主内容） */
@media (max-width: 960px) {
  .kb-layout {
    flex-direction: column;
  }

  .kb-layout :deep(.kb-sidebar) {
    width: 100%;
    flex-direction: row;
    overflow-x: auto;
    border-right: none;
    border-bottom: 1px solid var(--color-border-light);
    padding: var(--space-2) var(--space-3);
  }

  .kb-layout :deep(.sidebar-item.active)::before {
    display: none;
  }
}

.kb-content {
  flex: 1;
  min-width: 0;
  /* 左 padding 归 0：内容左缘统一到壳层 content-body 32px（与二级条首项对齐） */
  padding: var(--space-4) var(--space-5) var(--space-4) 0;
  overflow-y: auto;
}

/* ===== 紧凑页头：左标题+继承摘要，右主 CTA（对齐 ModelConfigView page-header 骨架） ===== */
.page-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--space-4);
  flex-wrap: wrap;
  margin: 0 0 var(--space-4);
}

.page-head__eyebrow {
  margin: 0 0 2px;
  font-size: 12px;
  font-weight: var(--weight-semibold);
  letter-spacing: 0.1em;
  color: var(--color-text-faint);
}

.page-head__title {
  margin: 0;
  font-size: var(--text-2xl);
  letter-spacing: var(--tracking-tight);
}

.page-head__desc {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 4px 0 0;
  color: var(--color-text-secondary);
  font-size: var(--text-sm);
  min-width: 0;
  max-width: 560px;
}

.page-head__main {
  /* flex 链允许收缩（min-width:auto 会拒绝窄于内容），desc 才能收到省略号 */
  min-width: 0;
  flex: 1 1 auto;
}

/* 摘要文本单独收敛省略（flex 子项 text-overflow 需挂在文本节点上才生效） */
.page-head__desc-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 继承能力状态点：已配置=墨水蓝、未配置=灰（页头一行内的轻量状态锚点） */
.inherit-dot {
  width: 6px;
  height: 6px;
  border-radius: var(--radius-full);
  background: var(--color-text-muted);
  flex-shrink: 0;
}

.inherit-dot.is-off {
  background: var(--color-text-faint);
}

/* ===== 单行工具栏：统计（左）+ 搜索筛选（右），无框融进页面（替代旧的双层空条） ===== */
.list-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--space-4);
  flex-wrap: wrap;
  margin: 0 0 var(--space-4);
}

.stats-inline {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-4);
}

.stats-item {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

/* 失败桶可点：同数值样式 + hover 提示可交互（按钮语义，无默认钮样式残留） */
.stats-item--link {
  border: none;
  background: none;
  padding: 0;
  cursor: pointer;
  font: inherit;
  transition: opacity var(--transition-fast);
}

.stats-item--link:hover {
  opacity: 0.75;
}

.stats-label {
  color: var(--color-text-muted);
  font-size: var(--text-xs);
}

.stats-value {
  font-family: var(--font-display);
  font-size: var(--text-lg);
  font-weight: var(--weight-semibold);
  letter-spacing: var(--tracking-tight);
  line-height: 1.2;
  font-variant-numeric: tabular-nums;
}

.stats-value.is-warning {
  color: var(--color-warning);
}

.stats-value.is-danger {
  color: var(--color-danger);
}

.stats-value.is-muted {
  color: var(--color-text-muted);
}

.stats-divider {
  align-self: stretch;
  width: 1px;
  background: var(--color-border-light);
}

.right-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

/* 本页全选：与批量处理按钮同排 */
.select-all-check {
  margin-right: 2px;
}

.select-all-check :deep(.el-checkbox__label) {
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
}

.filter-label {
  color: var(--color-text-muted);
  font-size: 13px;
  font-weight: 600;

  margin-right: var(--space-2);
}

.status-filter {
  width: 160px;
}

.search-input {
  width: 220px;
}

/* 筛选行：状态/时间范围/格式收拢一行，与操作行（全选/搜索）语义分组；
   wrap 兜窄视口（按 filter-group 整组换行），重置按钮行尾收尾 */
.filter-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: var(--space-4);
}

/* 「标签+控件」不可分单元：wrap 时整组换行，标签不会被留在上一行行尾 */
.filter-group {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* el-date-picker 的 class 落在 tooltip trigger 内层，带不上本组件 scope 属性，
   必须 :deep() 穿透才能命中；同时显式关掉 EP 给 .el-range-editor 的
   flex-grow:1（不关会把整行撑满） */
.filter-row :deep(.range-picker) {
  width: 300px;
  flex-grow: 0;
}

.file-type-filter {
  width: 130px;
}

.filter-reset {
  margin-left: auto;
}

.text-muted {
  font-size: var(--text-sm);
  color: var(--color-text-muted);
}

.upload-area :deep(.el-upload-dragger) {
  padding: var(--space-10) var(--space-6);
  border-radius: var(--radius-xl);
  border: 2px dashed var(--color-border);
  background: var(--color-bg-card-elevated);
  transition: all var(--transition-base);
}

.upload-area :deep(.el-upload-dragger:hover) {
  border-color: var(--color-primary);
  background: var(--color-primary-subtle);
}

.upload-inner {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-3);
}

.upload-icon {
  font-size: var(--text-4xl);
  color: var(--color-text-faint);
}

.upload-text {
  font-size: var(--text-base);
  color: var(--color-text-secondary);
}

.upload-text em {
  color: var(--color-primary);
  font-style: normal;
}

.upload-tip {
  font-size: var(--text-sm);
  color: var(--color-text-faint);
}

.upload-folder-btn {
  margin-top: var(--space-2);
  font-size: var(--text-sm);
}

/* el-upload 内嵌按钮触发 dragger hover 高亮，禁用其 pointer-events 干扰 */
.upload-folder-btn :deep(span) {
  align-items: center;
  gap: var(--space-1);
}

.hidden-folder-input {
  display: none;
}

/* 分片上传聚合进度（大文件） */
.chunk-progress {
  margin-top: var(--space-3);
}

.chunk-progress-tip {
  margin-top: var(--space-1);
  font-size: var(--text-sm);
  color: var(--color-text-faint);
}

.process-desc {
  margin: 0 0 var(--space-4);
  font-size: var(--text-base);
  color: var(--color-text-secondary);
  line-height: var(--leading-relaxed);
}


/* ===== 文档列表（Drive/飞书式密集表格） ===== */
.doc-table-wrap {
  min-height: 200px;
}

.doc-table {
  width: 100%;
}

.doc-table :deep(.el-table__row) {
  cursor: pointer;
}

.doc-table :deep(.cell) {
  line-height: 1.5;
}

/* 行首类型图标：小尺寸彩色字母章（与卡片同色语言，尺寸收敛到表格密度） */
.doc-type-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 26px;
  border-radius: var(--radius-md);
  font-size: 10px;
  font-weight: var(--weight-bold);
  letter-spacing: 0.04em;
  user-select: none;
}

/* 名称：单行省略 + 悬浮下划线（整行点击也进详情） */
.doc-name {
  color: var(--color-text);
  cursor: pointer;
}

.doc-name:hover {
  color: var(--color-primary);
  text-decoration: underline;
  text-underline-offset: 2px;
}

/* 行内操作：默认隐藏，hover 行时浮现（Drive ⋯ 同语义）；触屏视口常显 */
.doc-row-actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  opacity: 0;
  transition: opacity var(--transition-fast);
}

.doc-table :deep(.el-table__row:hover) .doc-row-actions {
  opacity: 1;
}

@media (hover: none) {
  .doc-row-actions {
    opacity: 1;
  }
}

.doc-row-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

/* 图标配色语义：默认墨阶灰（EP 文字钮默认主色蓝，5 个蓝图标/行是高饱和噪点），
   hover 才显主色；删除 hover 显 danger（语义色只出现在交互反馈，不常驻） */
.doc-row-actions :deep(.el-button) {
  color: var(--color-text-secondary);
}

.doc-row-actions :deep(.el-button:hover) {
  color: var(--color-primary);
  background: var(--color-primary-subtle);
}

.doc-row-actions :deep(.el-button.is-danger-quiet) {
  color: var(--color-text-muted);
}

.doc-row-actions :deep(.el-button.is-danger-quiet:hover) {
  color: var(--color-danger);
  background: var(--color-danger-subtle);
}

/* 状态：轻量「色点+文字」语言（替代 tag 框）——完成绿点/处理中琥珀脉冲/失败红点 */
.doc-status {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--text-xs);
  color: var(--color-text-secondary);
  white-space: nowrap;
  flex-shrink: 0;
}

.doc-status-dot {
  width: 7px;
  height: 7px;
  border-radius: var(--radius-full);
  background: var(--color-text-faint);
  flex-shrink: 0;
}

.doc-status.is-s1 .doc-status-dot {
  background: var(--color-warning);
  animation: doc-status-halo 2s ease-in-out infinite;
}

@keyframes doc-status-halo {
  0%,
  100% {
    box-shadow: 0 0 0 0 rgba(149, 100, 0, 0.35);
  }
  50% {
    box-shadow: 0 0 0 3px rgba(149, 100, 0, 0.12);
  }
}

/* 名称副行：大小 · 分块 · 时间（Drive/飞书式次级信息位） */
.doc-name-sub {
  display: block;
  margin-top: 2px;
  font-size: var(--text-xs);
  color: var(--color-text-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.doc-name-cell {
  min-width: 0;
}

/* 行尾 kebab：常驻低强调（35% 不透明度），hover 行提亮 */
.doc-row-kebab {
  opacity: 0.35;
  transition: opacity var(--transition-fast);
}

.el-table__row:hover .doc-row-kebab,
.doc-row-kebab:focus-visible {
  opacity: 1;
}

:deep(.el-table__cell) .doc-row-kebab :deep(.el-button) {
  color: var(--color-text-secondary);
}

:deep(.el-table__cell) .doc-row-kebab :deep(.el-button:hover) {
  color: var(--color-primary);
  background: var(--color-primary-subtle);
}

/* 下拉删除项危险色 */
:deep(.el-dropdown-menu__item.is-danger-item) {
  color: var(--color-danger);
}

:deep(.el-dropdown-menu__item.is-danger-item:hover) {
  background: var(--color-danger-subtle);
}

.doc-status.is-s2 .doc-status-dot {
  background: var(--color-success);
}

.doc-status.is-s3 .doc-status-dot {
  background: var(--color-danger);
}

@keyframes doc-status-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.4;
  }
}

.document-view :deep(.el-upload-list) {
  max-height: 300px;
  overflow-y: auto;
}

@media (max-width: 1100px) {
  /* 中窄视口：内容区留白收紧 */
  .kb-content {
    padding: var(--space-4) var(--space-3);
  }
}

@media (max-width: 900px) {
  /* 密集表格窄屏兜底：列多时容器内横向滚动（不挤压换行破版） */
  .doc-table-wrap {
    overflow-x: auto;
  }

  .doc-table {
    min-width: 640px;
  }

  .list-toolbar {
    flex-direction: column;
    align-items: stretch;
  }

  .stats-inline {
    padding: 0 var(--space-1);
  }

  .right-actions {
    flex-wrap: wrap;
    gap: var(--space-2);
  }

  .search-input {
    width: 100%;
    min-width: 140px;
    flex: 1;
  }

  .status-filter {
    width: 120px;
  }
}

@media (max-width: 768px) {
  .kb-content {
    padding: var(--space-3);
  }

  .right-actions {
    justify-content: space-between;
  }

  .status-filter {
    width: 100%;
  }

  .search-input {
    width: 100%;
  }
}

/* 极窄视口（≤480px）：触屏无 hover，行内操作常显（入口仍可达） */
@media (max-width: 480px) {
  .doc-row-actions {
    opacity: 1;
  }
}
</style>
