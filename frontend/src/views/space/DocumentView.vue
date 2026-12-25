<template>
  <div class="document-view">
    <div class="kb-layout">

      <div class="kb-content">
        <!-- 非法 kbId（地址栏手改/坏链接）空态，替代打出 NaN 请求 -->
        <el-empty v-if="kbInvalid" description="知识库不存在或链接无效，请从知识库列表重新进入" />

        <template v-else>
          <!-- 目录卡头（纸面淡彩带）：KB 彩色徽章 + 标题/规格行 + 墨水蓝主 CTA。
              不设 eyebrow——二级条左端已锚定「库名 + 当前页」上下文，页内再标一级
              属于模板 chrome；规格行承接旧继承摘要 + 分块规模 -->
          <section class="page-head">
            <div class="page-head__main">
              <div class="page-head__id-row">
                <span class="kb-badge" :class="`is-h${kbHue}`" aria-hidden="true">{{ kbInitial }}</span>
                <div class="page-head__text">
                  <h1 class="page-head__title">{{ kbName || '文档管理' }}</h1>
                  <p class="page-head__spec" :title="catalogLine">
                    <span class="inherit-dot" :class="{ 'is-off': !embeddingInfo.textModel }"></span>
                    <span class="page-head__spec-text">{{ catalogLine }}</span>
                  </p>
                </div>
              </div>
            </div>
            <el-button v-if="canEdit" type="primary" class="page-head__cta" @click="showUploadDialog">
              <el-icon><Upload /></el-icon>
              上传文档
            </el-button>
          </section>

          <!-- 台账卡：构成条 + 工具栏 + 情境选择条 + 密表 + 分页脚收敛进一张白卡。
              旧版四条漂带（页头/统计行/筛选行/表格）各自为政是 demo 感的主因，
              收敛成单一物件后页面只读「纸面上的卡头 + 卡」两个层级 -->
          <section class="ledger">
            <!-- 状态构成条（签名元素）：比例条 + 图例即筛选。
                段宽 = 各状态文档占比，图例 chip 点击 = 按状态筛选列表（再点取消），
                替代旧「统计数字排 + 状态下拉」两处割裂的同语义控件。
                口径注意：旧头部三桶对齐知识库卡片（排队算处理中），此处必须对齐
                列表筛选 status 0-4（排队/重试等待都落 status 0），两套口径不通用 -->
            <div v-if="totalDocs > 0" class="ledger__ribbon">
              <div class="ribbon-bar" aria-hidden="true">
                <span
                  v-for="seg in statusSegments"
                  :key="seg.key"
                  class="ribbon-seg"
                  :class="`is-k${seg.key}`"
                  :style="{ flexBasis: `${seg.pct}%` }"
                ></span>
              </div>
              <div class="ribbon-legend">
                <button
                  v-for="seg in statusSegments"
                  :key="seg.key"
                  type="button"
                  class="legend-chip"
                  :class="{ 'is-active': statusFilter === seg.key }"
                  :aria-pressed="statusFilter === seg.key"
                  @click="toggleStatusFilter(seg.key)"
                >
                  <span class="legend-dot" :class="`is-k${seg.key}`"></span>
                  <span class="legend-label">{{ seg.label }}</span>
                  <span class="legend-count">{{ seg.count }}</span>
                </button>
              </div>
            </div>

            <!-- 卡头工具栏（Drive/飞书范式）：左侧 全选 + 筛选 chips（点开浮层面板，
                chip 常驻只显当前摘要），右侧搜索。替代旧「标签+控件」裸排 -->
            <div class="ledger__toolbar">
              <!-- 本页全选（半选态）：勾选追加当前页全部，取消移除当前页全部，其它页选择保留 -->
              <el-checkbox
                class="select-all-check"
                :model-value="allSelected"
                :indeterminate="someSelected"
                @change="toggleSelectAllPage"
              >
                全选本页
              </el-checkbox>
              <div class="toolbar-chips">
                <!-- 类型 chip -->
                <el-popover placement="bottom-start" :width="264" trigger="click">
                  <template #reference>
                    <button type="button" class="filter-chip" :class="{ 'is-active': !!fileTypeFilter }">
                      <span class="filter-chip__label">{{
                        fileTypeFilter ? fileTypeFilter.toUpperCase() : '类型'
                      }}</span>
                      <el-icon class="filter-chip__caret"><ArrowDown /></el-icon>
                    </button>
                  </template>
                  <el-select
                    v-model="fileTypeFilter"
                    style="width: 220px"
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
                </el-popover>
                <!-- 上传时间 chip -->
                <el-popover placement="bottom-start" :width="348" trigger="click">
                  <template #reference>
                    <button type="button" class="filter-chip" :class="{ 'is-active': !!uploadedRange }">
                      <span class="filter-chip__label">{{ uploadedRangeLabel }}</span>
                      <el-icon class="filter-chip__caret"><ArrowDown /></el-icon>
                    </button>
                  </template>
                  <el-date-picker
                    v-model="uploadedRange"
                    type="datetimerange"
                    style="width: 316px"
                    start-placeholder="开始"
                    end-placeholder="结束"
                    value-format="YYYY-MM-DDTHH:mm:ss"
                    clearable
                    @change="handleFilterChange"
                  />
                </el-popover>
                <!-- 完成时间 chip -->
                <el-popover placement="bottom-start" :width="348" trigger="click">
                  <template #reference>
                    <button type="button" class="filter-chip" :class="{ 'is-active': !!completedRange }">
                      <span class="filter-chip__label">{{ completedRangeLabel }}</span>
                      <el-icon class="filter-chip__caret"><ArrowDown /></el-icon>
                    </button>
                  </template>
                  <el-date-picker
                    v-model="completedRange"
                    type="datetimerange"
                    style="width: 316px"
                    start-placeholder="开始"
                    end-placeholder="结束"
                    value-format="YYYY-MM-DDTHH:mm:ss"
                    clearable
                    @change="handleFilterChange"
                  />
                </el-popover>
                <el-button v-if="hasActiveFilters" class="filter-reset" link @click="handleClearFilters">
                  重置
                </el-button>
              </div>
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
            </div>

            <!-- 情境选择条：勾选后滑入，承载批量处理唯一入口（旧版工具栏两个重复
                按钮是 D-18 缺陷温床）；跨页累计语义随选择保留 -->
            <transition name="strip">
              <div v-if="selectedIds.length > 0" class="ledger__selection">
                <span class="selection-count">已选 <strong>{{ selectedIds.length }}</strong> 项</span>
                <span class="selection-hint">支持跨页累计</span>
                <span class="selection-actions">
                  <el-button v-if="canEdit" @click="showProcessDialog(selectedIds)">
                    批量处理 ({{ selectedIds.length }})
                  </el-button>
                  <el-button text @click="clearSelection">清除选择</el-button>
                </span>
              </div>
            </transition>

            <!-- 文档密表：真列（名称/状态/分块/大小/时间）替代旧「名称+副行」，
                数字列右对齐 tabular，扫读对位 -->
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
                ref="docTableRef"
                :data="documents"
                class="doc-table"
                :row-class-name="rowClassName"
                @selection-change="onSelectionChange"
                @row-click="onRowClick"
              >
                <el-table-column type="selection" width="40" />
                <el-table-column prop="filename" label="名称" min-width="360" sortable>
                  <template #default="{ row }">
                    <div class="doc-name-cell">
                      <span
                        class="doc-type-icon"
                        :style="{
                          background: getFileTypeStyle(row.file_type).bg,
                          color: getFileTypeStyle(row.file_type).color,
                        }"
                        >{{ row.file_type.toUpperCase().slice(0, 3) }}</span
                      >
                      <span class="doc-name" :title="row.filename" @click.stop="goToDetail(row.id)">{{
                        row.filename
                      }}</span>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column label="状态" width="100">
                  <template #default="{ row }">
                    <span class="doc-status" :class="`is-s${row.status ?? 0}`">
                      <span class="doc-status-dot"></span>{{ getStatusConfig(row.status).text }}
                    </span>
                  </template>
                </el-table-column>
                <!-- 所有者（Drive people 列）：空间成员表反查用户名，首字母彩头像；
                     上传者已不在成员表（退空间/超分页）时静默降级为「—」 -->
                <el-table-column label="所有者" width="150">
                  <template #default="{ row }">
                    <div v-if="ownerName(row.uploader_id)" class="owner-cell">
                      <span class="owner-avatar" :class="`is-h${hueOf(row.uploader_id)}`">{{
                        avatarChar(row.uploader_id)
                      }}</span>
                      <span class="owner-name">{{ ownerName(row.uploader_id) }}</span>
                    </div>
                    <span v-else class="owner-unknown">—</span>
                  </template>
                </el-table-column>
                <el-table-column label="分块" width="76" align="right">
                  <template #default="{ row }">
                    <span class="doc-num">{{ row.chunk_count || '—' }}</span>
                  </template>
                </el-table-column>
                <el-table-column label="大小" width="104" align="right">
                  <template #default="{ row }">
                    <span class="doc-num">{{ formatFileSize(row.file_size) }}</span>
                  </template>
                </el-table-column>
                <el-table-column label="时间" width="116">
                  <template #default="{ row }">
                    <!-- 相对时间为主（Drive/Lark 语言），完成/上传口径与全称进 tooltip -->
                    <span class="doc-time" :title="timeTitle(row)">
                      <span class="doc-time-kind">{{ timeKind(row) }}</span>
                      <span class="doc-time-val">{{ formatRelativeTime(timeIso(row)) }}</span>
                    </span>
                  </template>
                </el-table-column>
                <el-table-column label="" width="64" align="center">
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

            <!-- 卡脚分页：数据脚注收进卡内（旧版悬在卡外漂着） -->
            <footer v-if="total > 0" class="ledger__footer">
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
            </footer>
          </section>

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
        </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 知识库文档管理页（典藏台账布局）。
 *
 * 对应路由 /home/spaces/:id/knowledge-bases/:kbId/documents。页面两带：纸面
 * 目录卡头（KB 名 + 向量模型/可上传类型规格行 + 上传 CTA）与单张台账卡——卡内
 * 依次为状态构成条（比例条 + 图例即筛选，口径对齐文档状态 0-4）、查询工具栏
 * （本页全选/搜索/时间范围/格式）、情境选择条（选中时出现，批量处理唯一入口）、
 * 真列密表（名称/状态/所有者/分块/大小/时间；状态列语义淡彩 pill 分色，失败行首
 * 红线、已取消行内容淡化；所有者为首字母彩头像，时间为相对时间）与卡脚分页。
 * 工具栏为 Drive/飞书范式：筛选 chips（浮层承载控件）+ 右置搜索。
 * 承载文档上传（多选 + 文件夹递归）、单文档处理/取消/重试/删除，跳详情时携带
 * 页码供返回恢复。存在待处理/处理中文档时每 5s 静默轮询刷新，全部到终态自动停止。
 */

import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { TableInstance } from 'element-plus'
import {
  ArrowDown,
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
import { memberApi } from '@/api/member'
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
import { formatDate, formatFileSize, formatRelativeTime, formatShortDate } from '@/utils/format'

const route = useRoute()
const router = useRouter()
// 空间访问上下文：上传/处理/删除按钮渲染唯一依据（UI=API 同源）
const { canEdit } = useSpaceAccess()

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
const docTableRef = ref<TableInstance | null>(null)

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
 * 支持跨页累积后一次批量处理）。行勾选视觉随后与集合同步——跨页累积模型下
 * el-table 自身的勾选只覆盖当前页，不同步会出现「已选 20 项但行框全空」的矛盾。 */
function toggleSelectAllPage(checked: boolean | string | number) {
  const pageIds = documents.value.map((d) => d.id)
  if (checked) {
    selectedIds.value = [...new Set([...selectedIds.value, ...pageIds])]
  } else {
    selectedIds.value = selectedIds.value.filter((id) => !pageIds.includes(id))
  }
  syncPageSelectionVisual()
}

// 同步期间的 selection-change 是批量对齐的副产品而非用户输入，吞掉防回写
// （toggleRowSelection 逐行触发，会把 selectedIds 覆盖成单行）
let syncingSelectionVisual = false

/** 行勾选视觉与 selectedIds 对齐：翻页/全选/清除后调用（幂等） */
function syncPageSelectionVisual() {
  const table = docTableRef.value
  if (!table) return
  syncingSelectionVisual = true
  try {
    for (const row of documents.value) {
      table.toggleRowSelection(row, selectedIds.value.includes(row.id))
    }
  } finally {
    syncingSelectionVisual = false
  }
}

/** 清除选择：selectedIds 与表格勾选视觉同步清空（只清数组会让勾选框悬留旧态） */
function clearSelection() {
  selectedIds.value = []
  docTableRef.value?.clearSelection()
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

/** 构成条段（图例即筛选）：kbStats 桶 → 文档状态 0-4 映射。
 * 待处理 = 未触发 + 排队（两者 doc.status 都落 0）；处理中 = 运行中（status 1）。
 * 与知识库卡片的「排队算处理中」三桶口径刻意不同——此处口径必须与列表筛选
 * status 0-4 一一对应，图例点击才能等价于状态筛选。全零（统计未达/空库）不渲染。 */
const statusSegments = computed(() => {
  const s = kbStats.value
  const defs = [
    { key: 0, label: '待处理', count: Number(s.unprocessed_documents) + Number(s.pending_documents) },
    { key: 1, label: '处理中', count: Number(s.processing_documents) },
    { key: 2, label: '已完成', count: Number(s.completed_documents) },
    { key: 3, label: '失败', count: Number(s.failed_documents) },
    { key: 4, label: '已取消', count: Number(s.cancelled_documents) },
  ]
  const sum = defs.reduce((acc, d) => acc + d.count, 0) || 1
  return defs
    .filter((d) => d.count > 0)
    .map((d) => ({ ...d, pct: (d.count / sum) * 100 }))
})

const totalDocs = computed(() => Number(kbStats.value.document_count))

/** KB 徽章：库名首字符 + 按 kbId 确定性取 8 族彩底（跨库色彩可区分，同人同色不闪变） */
const kbInitial = computed(() => (kbName.value || '档').trim().charAt(0).toUpperCase())
const kbHue = computed(() => kbId.value % 8)

/** 图例即筛选：点击当前筛选中的段回到全部，否则按段筛选并回第 1 页 */
function toggleStatusFilter(key: number) {
  statusFilter.value = statusFilter.value === key ? undefined : key
  currentPage.value = 1
  fetchDocuments()
}

// ==================== 所有者列（Drive people 列） ====================
// 空间成员表反查上传者用户名；>200 人大空间与已退空间的上传者查不到，降级「—」
const memberMap = ref<Record<number, string>>({})

async function fetchMembers() {
  try {
    const res = await memberApi.getMembersQuiet(spaceId.value, { skip: 0, limit: 200 })
    const map: Record<number, string> = {}
    for (const m of res.items ?? []) map[m.user_id] = m.username
    memberMap.value = map
  } catch {
    // 公开空间非成员拉成员表被拒是预期态：保持空映射，所有者列显「—」
  }
}

function ownerName(uploaderId: number | undefined): string {
  if (uploaderId == null) return ''
  return memberMap.value[uploaderId] ?? ''
}

/** 头像字符：用户名首字符大写；无用户名返回空（外层不渲染头像） */
function avatarChar(uploaderId: number | undefined): string {
  const name = ownerName(uploaderId)
  return name ? name.charAt(0).toUpperCase() : ''
}

/** 头像底色：按用户 id 确定性取 8 族彩底之一（同人同色，稳定不闪变） */
function hueOf(uploaderId: number | undefined): number {
  return (uploaderId ?? 0) % 8
}

// ==================== 时间列（相对时间） ====================
/** 时间口径：已完成显完成时刻，其余显上传时刻（与状态 pill 同源） */
function timeIso(row: DocType): string {
  return row.status === DOC_STATUS.COMPLETED && row.completed_at
    ? row.completed_at
    : row.created_at
}

function timeKind(row: DocType): string {
  return row.status === DOC_STATUS.COMPLETED && row.completed_at ? '完成' : '上传'
}

function timeTitle(row: DocType): string {
  return `${timeKind(row)}于 ${formatDate(timeIso(row))}`
}

// ==================== 筛选 chips 摘要 ====================
const uploadedRangeLabel = computed(() =>
  uploadedRange.value
    ? `${formatShortDate(uploadedRange.value[0])} ~ ${formatShortDate(uploadedRange.value[1])}`
    : '上传时间',
)

const completedRangeLabel = computed(() =>
  completedRange.value
    ? `${formatShortDate(completedRange.value[0])} ~ ${formatShortDate(completedRange.value[1])}`
    : '完成时间',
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

/** 页头规格行：向量模型状态 + 可上传类型 + 分块规模（目录卡头一行摘要） */
const catalogLine = computed(() => {
  const model = embeddingInfo.value.textModel
  const dim = embeddingInfo.value.textDimension
  const modelPart = model ? `${model} · ${dim ?? '?'} 维` : '向量模型未配置'
  const chunks = Number(kbStats.value.chunk_count) || 0
  return `${modelPart} · 可上传 ${readableSpaceTypes.value} · 共 ${chunks} 分块`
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

// 表格勾选：勾选集合跨页累积（情境选择条消费 selectedIds）；
// 批量视觉同步期间的变更事件不回写（见 syncPageSelectionVisual）
function onSelectionChange(rows: DocType[]) {
  if (syncingSelectionVisual) return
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
  clearSelection()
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
    // 数据替换会重置 el-table 勾选视觉，跨页累积的选中集需重新对齐到当前页
    syncPageSelectionVisual()
    syncStatusPolling()
    // 统计与列表同链路刷新（走查 P0-2：上传后「文档 N」与分页器同屏矛盾）
    void fetchStats()
  } finally {
    if (showLoading) loading.value = false
  }
}

/** 拉取 KB 配置/统计（构成条与规格行数据源），容错：失败保留旧值不炸列表。 */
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

/** 行级状态分色：失败行加行首红线（表格内唯一行级强标记，先撞进视线），
 * 已取消行内容降透明（archive 弱存在语义）；其余三态只靠状态列 pill 表达，
 * 行级不再加噪——多数态（已完成）应保持安静。 */
function rowClassName({ row }: { row: DocType }): string {
  const s = row.status ?? 0
  if (s === DOC_STATUS.FAILED) return 'is-row-failed'
  if (s === DOC_STATUS.CANCELLED) return 'is-row-cancelled'
  return ''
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
  // 所有者列数据源非阻塞拉取（失败静默降级，不卡列表首屏）
  void fetchMembers()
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

/* ===== 目录卡头（纸面淡彩带）：标题区铺一层墨水蓝渐变洗，给页面一个彩色场 ===== */
.page-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--space-4);
  flex-wrap: wrap;
  margin: 0 0 var(--space-4);
  padding: 14px 18px;
  border-radius: var(--radius-lg);
  background: linear-gradient(115deg, var(--color-primary-muted), transparent 48%);
}

.page-head__id-row {
  display: flex;
  align-items: center;
  gap: 14px;
  min-width: 0;
}

.page-head__text {
  min-width: 0;
}

/* KB 徽章（飞书知识库范式）：库名首字符 + 家族淡彩底，页面顶部的彩色锚点。
 * 用户定调「淡」：底用淡彩、字用同族深色（与类型章同一语言），不用实色白字 */
.kb-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  border-radius: var(--radius-lg);
  font-size: 20px;
  font-weight: var(--weight-semibold);
  user-select: none;
  flex-shrink: 0;
}

/* 8 族淡彩底+彩字（按 kbId 确定性取色，跨库可区分；随主题语义色翻转） */
.kb-badge.is-h0 { background: var(--color-doctype-pdf-bg); color: var(--color-doctype-pdf); }
.kb-badge.is-h1 { background: var(--color-doctype-word-bg); color: var(--color-doctype-word); }
.kb-badge.is-h2 { background: var(--color-doctype-excel-bg); color: var(--color-doctype-excel); }
.kb-badge.is-h3 { background: var(--color-doctype-ppt-bg); color: var(--color-doctype-ppt); }
.kb-badge.is-h4 { background: var(--color-doctype-image-bg); color: var(--color-doctype-image); }
.kb-badge.is-h5 { background: var(--color-doctype-video-bg); color: var(--color-doctype-video); }
.kb-badge.is-h6 { background: var(--color-doctype-audio-bg); color: var(--color-doctype-audio); }
.kb-badge.is-h7 { background: var(--color-doctype-text-bg); color: var(--color-doctype-text); }

.page-head__title {
  margin: 0;
  font-size: var(--text-2xl);
  letter-spacing: var(--tracking-tight);
}

.page-head__spec {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 6px 0 0;
  color: var(--color-text-secondary);
  font-size: var(--text-sm);
  min-width: 0;
  max-width: 640px;
}

.page-head__main {
  /* flex 链允许收缩（min-width:auto 会拒绝窄于内容），spec 才能收到省略号 */
  min-width: 0;
  flex: 1 1 auto;
}

/* 规格文本单独收敛省略（flex 子项 text-overflow 需挂在文本节点上才生效） */
.page-head__spec-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 规格行状态点：已配置=墨水蓝、未配置=灰（页头一行内的轻量状态锚点） */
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

/* 主 CTA：轻量软按钮（用户定调「淡」）——淡蓝底 + 蓝字 + 蓝描边，
   与筛选 chip/选中态同一语言；token 随主题翻转（暗色=深蓝灰底浅蓝字），
   文字对比 4.9:1（亮）/ 约 5:1（暗） */
.page-head__cta {
  --el-button-bg-color: var(--color-primary-subtle);
  --el-button-hover-bg-color: var(--color-primary-muted);
  --el-button-active-bg-color: var(--color-primary-muted);
  --el-button-border-color: transparent;
  --el-button-hover-border-color: transparent;
  --el-button-text-color: var(--color-primary-soft);
  --el-button-hover-text-color: var(--color-primary);
}

/* ===== 台账卡：构成条 + 工具栏 + 选择条 + 表 + 分页脚收敛进单张白卡 ===== */
.ledger {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-lg);
  /* 圆角裁切表格/选择条直角边缘（下拉类均 portal 到 body，不受裁切影响） */
  overflow: hidden;
}

/* -- 状态构成条：比例条 + 图例即筛选 -- */
.ledger__ribbon {
  padding: 14px 16px 12px;
  border-bottom: 1px solid var(--color-border-light);
}

.ribbon-bar {
  display: flex;
  height: 6px;
  border-radius: var(--radius-full);
  overflow: hidden;
  background: var(--color-bg-hover);
}

.ribbon-seg {
  height: 100%;
  flex-grow: 0;
  flex-shrink: 0;
  transition: flex-basis 0.45s ease-out;
}

.ribbon-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 10px;
}

.legend-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 9px;
  border: none;
  background: transparent;
  border-radius: var(--radius-full);
  font-family: inherit;
  font-size: var(--text-xs);
  color: var(--color-text-muted);
  cursor: pointer;
  transition: background var(--transition-fast), color var(--transition-fast);
}

.legend-chip:hover {
  background: var(--color-bg-hover);
  color: var(--color-text-secondary);
}

.legend-chip.is-active {
  background: var(--color-bg-hover);
  color: var(--color-text);
  font-weight: var(--weight-semibold);
}

.legend-chip:focus-visible {
  outline: 2px solid var(--color-border-focus);
  outline-offset: 1px;
}

.legend-dot {
  width: 8px;
  height: 8px;
  border-radius: var(--radius-full);
  flex-shrink: 0;
}

.legend-count {
  font-variant-numeric: tabular-nums;
  color: var(--color-text-secondary);
}

.legend-chip.is-active .legend-count {
  color: var(--color-text);
}

/* 段与图例点同色语言：语义淡彩只给三态（处理中/完成/失败），
   待处理/已取消用墨阶两档表达「中性/失效」（色彩稀缺法则） */
.ribbon-seg.is-k0,
.legend-dot.is-k0 {
  background: var(--color-text-faint);
}

.ribbon-seg.is-k1,
.legend-dot.is-k1 {
  background: var(--color-warning);
}

/* 完成态不用绿（用户明确不要绿色）：改墨水蓝——全站链接/选中 accent 同源，
   与 待处理灰/处理中琥珀/失败红/已取消无底 仍两两可辨 */
.ribbon-seg.is-k2,
.legend-dot.is-k2 {
  background: var(--color-primary);
}

.ribbon-seg.is-k3,
.legend-dot.is-k3 {
  background: var(--color-danger);
}

.ribbon-seg.is-k4,
.legend-dot.is-k4 {
  background: var(--color-border);
}

/* -- 卡头工具栏：全选 + 筛选 chips（左）与搜索（右） -- */
.ledger__toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 16px;
  padding: 10px 16px;
  border-bottom: 1px solid var(--color-border-light);
}

.select-all-check {
  margin-right: 2px;
}

.select-all-check :deep(.el-checkbox__label) {
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
}

.toolbar-chips {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

/* Drive 式筛选 chip：常驻只显摘要，浮层承载控件；激活显墨水蓝 */
.filter-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-full);
  background: var(--color-bg-card);
  font-family: inherit;
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
  cursor: pointer;
  transition: background var(--transition-fast), color var(--transition-fast),
    border-color var(--transition-fast);
}

.filter-chip:hover {
  background: var(--color-bg-hover);
  color: var(--color-text);
}

.filter-chip:focus-visible {
  outline: 2px solid var(--color-border-focus);
  outline-offset: 1px;
}

.filter-chip.is-active {
  background: var(--color-primary-subtle);
  border-color: var(--color-primary);
  color: var(--color-primary);
  font-weight: var(--weight-medium);
}

.filter-chip__caret {
  font-size: 12px;
  color: var(--color-text-faint);
}

.filter-chip:hover .filter-chip__caret {
  color: var(--color-text-secondary);
}

.filter-chip.is-active .filter-chip__caret {
  color: var(--color-primary);
}

.search-input {
  width: 210px;
  margin-left: auto;
}

.filter-reset {
  margin-left: 2px;
}

/* -- 情境选择条：勾选后滑入，批量处理唯一入口 -- */
.ledger__selection {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 8px 16px;
  background: var(--color-bg-hover);
  border-bottom: 1px solid var(--color-border-light);
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
}

.selection-count {
  color: var(--color-text);
}

.selection-count strong {
  font-variant-numeric: tabular-nums;
}

.selection-hint {
  font-size: var(--text-xs);
  color: var(--color-text-faint);
}

.selection-actions {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.selection-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.strip-enter-active {
  transition: opacity 0.16s ease, transform 0.16s ease;
}

.strip-leave-active {
  transition: opacity 0.12s ease, transform 0.12s ease;
}

.strip-enter-from,
.strip-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

/* ===== 文档密表 ===== */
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

/* 行距放宽：富表格呼吸感（40px→~48px），数据仍单行不破版 */
.doc-table :deep(.el-table__cell) {
  padding: 10px 0;
}

.doc-table :deep(.cell) {
  line-height: 1.5;
}

/* 表头降噪：小号灰字即可（列名是辅助信息，数据才是主角） */
.doc-table :deep(th.el-table__cell) {
  font-size: var(--text-xs);
  font-weight: var(--weight-medium);
  color: var(--color-text-faint);
}

/* 名称列：类型章 + 单行省略文件名（整行点击也进详情） */
.doc-name-cell {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

/* 淡彩类型章（Notion 式）：圆角方块 + 淡彩底彩字（用户定调「淡」，
   颜色取 --color-doctype-* 的 bg/color 对，随主题翻转） */
.doc-type-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: var(--radius-md);
  font-size: 11px;
  font-weight: var(--weight-bold);
  letter-spacing: 0.02em;
  user-select: none;
  flex-shrink: 0;
}

.doc-name {
  color: var(--color-text);
  cursor: pointer;
  font-size: var(--text-base);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.doc-name:hover {
  color: var(--color-primary);
  text-decoration: underline;
  text-underline-offset: 2px;
}

/* 所有者列（Drive people 列）：首字母彩头像 + 用户名 */
.owner-cell {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.owner-avatar {
  width: 24px;
  height: 24px;
  border-radius: var(--radius-full);
  font-size: 12px;
  font-weight: var(--weight-semibold);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  user-select: none;
}

/* 8 族淡彩底+彩字（与类型章同语言，同人同色稳定不变） */
.owner-avatar.is-h0 { background: var(--color-doctype-pdf-bg); color: var(--color-doctype-pdf); }
.owner-avatar.is-h1 { background: var(--color-doctype-word-bg); color: var(--color-doctype-word); }
.owner-avatar.is-h2 { background: var(--color-doctype-excel-bg); color: var(--color-doctype-excel); }
.owner-avatar.is-h3 { background: var(--color-doctype-ppt-bg); color: var(--color-doctype-ppt); }
.owner-avatar.is-h4 { background: var(--color-doctype-image-bg); color: var(--color-doctype-image); }
.owner-avatar.is-h5 { background: var(--color-doctype-video-bg); color: var(--color-doctype-video); }
.owner-avatar.is-h6 { background: var(--color-doctype-audio-bg); color: var(--color-doctype-audio); }
.owner-avatar.is-h7 { background: var(--color-doctype-text-bg); color: var(--color-doctype-text); }

.owner-name {
  font-size: 13px;
  color: var(--color-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.owner-unknown {
  color: var(--color-text-faint);
}

/* 数字列：tabular 右对齐（台账语言），空值用 — 不用 0（未处理无分块可数） */
.doc-num {
  font-variant-numeric: tabular-nums;
  font-size: 13px;
  color: var(--color-text-secondary);
  white-space: nowrap;
}

.doc-time {
  font-size: 13px;
  white-space: nowrap;
}

.doc-time-kind {
  margin-right: 6px;
  font-size: var(--text-xs);
  color: var(--color-text-faint);
}

.doc-time-val {
  font-variant-numeric: tabular-nums;
  color: var(--color-text-secondary);
}

/* 状态：语义淡彩 pill（token 直取 Notion 四组淡彩），五态拉开梯度——
   失败红底/处理中琥珀底/完成绿底、待处理灰底、已取消无底淡字（另配合行级淡化）。
   替代旧「裸色点+灰字」：色点太轻，同屏扫读分不出失败与完成 */
.doc-status {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 1px 8px;
  border-radius: var(--radius-full);
  font-size: var(--text-xs);
  line-height: 18px;
  white-space: nowrap;
  flex-shrink: 0;
}

.doc-status.is-s0 {
  background: var(--color-info-subtle);
  color: var(--color-text-secondary);
}

.doc-status.is-s1 {
  background: var(--color-warning-subtle);
  color: var(--color-warning);
}

/* 完成态不用绿：墨水蓝淡底 + 蓝字（与构成条完成段同色） */
.doc-status.is-s2 {
  background: var(--color-primary-subtle);
  color: var(--color-primary);
}

.doc-status.is-s3 {
  background: var(--color-danger-subtle);
  color: var(--color-danger);
}

.doc-status.is-s4 {
  color: var(--color-text-faint);
}

.doc-status-dot {
  width: 7px;
  height: 7px;
  border-radius: var(--radius-full);
  background: var(--color-text-faint);
  flex-shrink: 0;
}

/* 处理中：琥珀点脉冲（活跃态的唯一动效） */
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

.doc-status.is-s2 .doc-status-dot {
  background: var(--color-primary);
}

.doc-status.is-s3 .doc-status-dot {
  background: var(--color-danger);
}

/* 失败行：行首 3px 危险色标（贯穿行高的左缘墨条） */
.doc-table :deep(.el-table__row.is-row-failed) .el-table__cell:first-child {
  position: relative;
}

.doc-table :deep(.el-table__row.is-row-failed) .el-table__cell:first-child::before {
  content: '';
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 3px;
  background: var(--color-danger);
}

/* 已取消行：内容降透明（archive 语义）；勾选框/操作钮保持原样可用 */
.doc-table :deep(.el-table__row.is-row-cancelled) .doc-name,
.doc-table :deep(.el-table__row.is-row-cancelled) .doc-num,
.doc-table :deep(.el-table__row.is-row-cancelled) .doc-time {
  opacity: 0.55;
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

/* -- 卡脚分页 -- */
.ledger__footer {
  display: flex;
  justify-content: flex-end;
  padding: 10px 16px;
}

/* -- 空态 -- */
.doc-table-empty {
  padding: 40px 0 48px;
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

.document-view :deep(.el-upload-list) {
  max-height: 300px;
  overflow-y: auto;
}

/* 动效尊重系统减弱偏好：构成条/选择条/状态脉冲一次性关停 */
@media (prefers-reduced-motion: reduce) {
  .ribbon-seg,
  .strip-enter-active,
  .strip-leave-active,
  .doc-status.is-s1 .doc-status-dot {
    transition: none;
    animation: none;
  }
}

@media (max-width: 1100px) {
  /* 中窄视口：内容区留白收紧 */
  .kb-content {
    padding: var(--space-4) var(--space-3);
  }

  .search-input {
    margin-left: 0;
  }
}

@media (max-width: 900px) {
  /* 密集表格窄屏兜底：列多时容器内横向滚动（不挤压换行破版） */
  .doc-table-wrap {
    overflow-x: auto;
  }

  .doc-table {
    min-width: 960px;
  }

  .search-input {
    width: 100%;
    min-width: 140px;
    flex: 1;
  }
}

@media (max-width: 768px) {
  .kb-content {
    padding: var(--space-3);
  }

  .search-input {
    width: 100%;
  }
}
</style>
