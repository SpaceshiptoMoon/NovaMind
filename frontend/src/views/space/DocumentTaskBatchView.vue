<template>
  <div class="document-task-view">
    <div class="kb-layout">

      <div class="kb-content">
        <!-- 非法 kbId（地址栏手改/坏链接）空态，替代打出 NaN 请求 -->
        <el-empty v-if="kbInvalid" description="知识库不存在或链接无效，请从知识库列表重新进入" />

        <section v-else class="dashboard-panel">
          <div class="dashboard-panel__head">
            <div>
              <p class="dashboard-panel__eyebrow">Task Dashboard</p>
              <h1>任务列表</h1>
              <p class="dashboard-panel__desc">
                这里展示知识库文档处理的完整流水。按任务查看批次状态，展开后追踪到每个文档子项。
              </p>
            </div>

            <el-button class="refresh-button" plain :loading="loading" @click="fetchTasks">
              <el-icon><RefreshRight /></el-icon>
              刷新
            </el-button>
          </div>

          <!-- 统计卡 = 状态筛选器（点击筛选批次），失败 >0 红色警示 -->
          <div class="dashboard-grid">
            <button
              v-for="opt in statusOptions"
              :key="opt.key"
              type="button"
              class="dashboard-stat"
              :class="[
                { 'is-active': statusFilter === opt.key, 'is-primary': opt.key === 'all' },
                { 'is-danger-card': opt.key === 'failed' && (statusCounts.failed ?? 0) > 0 },
              ]"
              @click="setStatusFilter(opt.key)"
            >
              <span class="dashboard-stat__label">{{ opt.label }}</span>
              <strong
                class="dashboard-stat__value"
                :class="{ 'is-danger-text': opt.key === 'failed' && (statusCounts.failed ?? 0) > 0 }"
              >
                {{ statusCounts[opt.key] ?? 0 }}
              </strong>
              <span class="dashboard-stat__note">{{ opt.note }}</span>
            </button>
          </div>
        </section>

        <section class="task-feed">
          <header class="task-feed__header">
            <div>
              <p class="task-feed__eyebrow">Task Feed</p>
              <h2>处理消息流</h2>
            </div>
            <span class="task-feed__hint">点击展开任务，查看内部文档明细</span>
          </header>

          <div v-loading="loading" class="task-feed__body">
            <EmptyState
              v-if="!tasks.length"
              variant="data"
              headline="暂无处理任务"
              description="上传文档或发起批量处理后，任务会显示在这里"
            />
            <template v-else>
              <div class="task-list">
                <article
                  v-for="task in tasks"
                  :key="task.id"
                  class="task-item"
                  :class="[
                    `task-item--${getTaskTone(task.status)}`,
                    { 'task-item--expanded': expandedTaskIds.includes(task.id) },
                  ]"
                >
                  <button class="task-item__summary" type="button" @click="toggleTask(task.id)">
                    <div class="task-item__main">
                      <div class="task-item__title-row">
                        <span
                          class="task-status-dot"
                          :class="`task-status-dot--${getTaskTone(task.status)}`"
                        />
                        <span class="task-id">任务 {{ task.id }}</span>
                        <el-tag
                          :type="getTaskStatusConfig(task.status).type"
                          effect="plain"
                          round
                          size="small"
                        >
                          {{ getTaskStatusConfig(task.status).text }}
                        </el-tag>
                        <span class="task-action">{{ getTaskActionText(task.action) }}</span>
                      </div>

                      <div class="task-item__meta">
                        <span>文档数 {{ task.total_count }}</span>
                        <span>创建于 {{ formatDateTime(task.created_at) }}</span>
                        <span
                          >完成于
                          {{
                            task.completed_at ? formatDateTime(task.completed_at) : '未完成'
                          }}</span
                        >
                      </div>

                      <div class="task-breakdown">
                        <span class="task-breakdown__item"
                          >待处理 {{ task.task_summary?.pending ?? 0 }}</span
                        >
                        <span class="task-breakdown__item is-processing"
                          >处理中 {{ task.task_summary?.processing ?? 0 }}</span
                        >
                        <span class="task-breakdown__item is-success"
                          >已完成 {{ task.task_summary?.completed ?? 0 }}</span
                        >
                        <span class="task-breakdown__item is-danger"
                          >失败 {{ task.task_summary?.failed ?? 0 }}</span
                        >
                        <span class="task-breakdown__item is-muted"
                          >取消 {{ task.task_summary?.cancelled ?? 0 }}</span
                        >
                      </div>

                      <div v-if="getTaskNodeSummary(task).length" class="task-node-summary">
                        <span
                          v-for="node in getTaskNodeSummary(task)"
                          :key="node.label"
                          class="task-node-summary__chip"
                        >
                          {{ node.label }} {{ node.count }}
                        </span>
                      </div>
                    <div
                      v-if="task.items?.length"
                      class="task-item__docs"
                    >
                      <span
                        v-for="item in task.items.slice(0, 3)"
                        :key="item.id"
                        class="task-doc-chip"
                        :class="{ 'is-failed': Number(item.status) === 3 }"
                      >
                        {{ getTaskDocumentName(item.document_id, item.pipeline_result, item.document_name) }}
                      </span>
                      <span v-if="task.total_count > 3" class="task-doc-more">
                        +{{ task.total_count - 3 }}
                      </span>
                    </div>
                    </div>

                    <div class="task-item__side">
                      <div class="task-overview">
                        <span class="task-overview__label">成功率</span>
                        <strong class="task-overview__value"
                          >{{ getTaskSuccessPercent(task) }}%</strong
                        >
                        <el-progress
                          :percentage="getTaskSuccessPercent(task)"
                          :stroke-width="8"
                          :show-text="false"
                          :color="getTaskProgressColor(task.status)"
                        />
                        <span class="task-overview__meta"
                          >已处理 {{ getTaskProcessedCount(task) }} /
                          {{ task.total_count || 0 }}</span
                        >
                      </div>
                      <span class="task-item__toggle">{{
                        expandedTaskIds.includes(task.id) ? '收起详情' : '展开详情'
                      }}</span>
                    </div>
                  </button>

                  <div v-if="expandedTaskIds.includes(task.id)" class="task-item__detail">
                    <div v-if="task.note || task.error_message" class="task-item__notice">
                      <p v-if="task.note">{{ task.note }}</p>
                      <p v-if="task.error_message" class="task-item__error">
                        {{ task.error_message }}
                      </p>
                    </div>

                    <el-table :data="task.items" row-key="id" class="detail-table">
                      <el-table-column type="expand">
                        <template #default="{ row }">
                          <div class="node-log-wrap">
                            <TaskNodeLogTable :step-progress="row.step_progress" />
                          </div>
                        </template>
                      </el-table-column>

                      <el-table-column label="任务项" width="96">
                        <template #default="{ row }">{{ row.id }}</template>
                      </el-table-column>

                      <el-table-column label="文档 ID" width="96" align="center">
                        <template #default="{ row }">{{ row.document_id }}</template>
                      </el-table-column>

                      <el-table-column label="文档" min-width="250">
                        <template #default="{ row }">
                          <div class="doc-cell">
                            <span class="doc-name">{{
                              getTaskDocumentName(
                                row.document_id,
                                row.pipeline_result,
                                row.document_name,
                              )
                            }}</span>
                          </div>
                        </template>
                      </el-table-column>

                      <el-table-column label="状态" width="120" align="center">
                        <template #default="{ row }">
                          <el-tag
                            :type="getItemStatusConfig(row.status).type"
                            effect="plain"
                            round
                            size="small"
                          >
                            {{ getItemStatusConfig(row.status).text }}
                          </el-tag>
                        </template>
                      </el-table-column>

                      <el-table-column label="进度" min-width="220">
                        <template #default="{ row }">
                          <div class="progress-cell">
                            <el-progress
                              :percentage="getTaskProgressPercent(row)"
                              :stroke-width="7"
                              :show-text="false"
                              color="var(--color-success)"
                            />
                            <span>{{ getTaskProgressText(row) }}</span>
                          </div>
                        </template>
                      </el-table-column>

                      <el-table-column prop="retry_count" label="重试" width="84" align="center" />

                      <el-table-column label="完成时间" width="180">
                        <template #default="{ row }">{{
                          row.completed_at ? formatDateTime(row.completed_at) : '-'
                        }}</template>
                      </el-table-column>

                      <el-table-column label="流程日志" min-width="380">
                        <template #default="{ row }">
                          <div v-if="getTaskFlowSegments(row).length" class="flow-log">
                            <el-tooltip
                              v-for="(seg, i) in getTaskFlowSegments(row)"
                              :key="i"
                              :content="seg.error || ''"
                              :disabled="!seg.error"
                              placement="top"
                              effect="dark"
                              :show-after="200"
                              popper-class="task-error-tooltip"
                            >
                              <span
                                class="flow-seg"
                                :class="[
                                  `flow-seg--${seg.tone}`,
                                  { 'flow-seg--copyable': !!seg.error },
                                ]"
                                :title="seg.error ? `${seg.error}（点击复制全文）` : ''"
                                @click="seg.error && copyFlowError(seg.error)"
                              >
                                <span class="flow-seg__icon">{{ seg.icon }}</span>
                                <span v-if="seg.label" class="flow-seg__label">{{
                                  seg.label
                                }}</span>
                                <span v-if="seg.duration" class="flow-seg__dur">{{
                                  seg.duration
                                }}</span>
                                <span v-if="seg.error" class="flow-seg__err"
                                  >: {{ getErrorPreview(seg.error) }}</span
                                >
                              </span>
                            </el-tooltip>
                          </div>
                          <span v-else class="error-text">-</span>
                        </template>
                      </el-table-column>
                    </el-table>
                  </div>

                  <!-- 批次取消操作行：summary 整体是 <button>（按钮不可嵌套），故放卡片底部；
                       左侧按真实 summary 数字生成后果提示，右侧按钮带 loading 防重复提交 -->
                  <div v-if="isBatchActive(task)" class="task-item__actions">
                    <span class="task-item__actions-hint">
                      {{ getCancelHint(task) }}
                    </span>
                    <el-button
                      class="task-cancel"
                      type="danger"
                      plain
                      size="small"
                      :icon="CircleClose"
                      :loading="cancellingTaskId === task.id"
                      :disabled="cancellingTaskId !== null"
                      @click="handleCancelBatch(task)"
                    >
                      取消批次
                    </el-button>
                  </div>
                </article>
              </div>

              <Pagination
                v-model:page="page"
                v-model:page-size="pageSize"
                :total="total"
                :page-sizes="[10, 20, 50]"
                @change="handlePageChange"
              />
            </template>
          </div>
        </section>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 知识库文档处理任务列表页。
 *
 * 对应路由 /home/spaces/:id/knowledge-bases/:kbId/tasks，按批次展示任务看板统计与
 * 处理消息流，任务可展开到文档子项明细（进度/流程日志/节点耗时）。
 * 存在 pending/processing 任务时每 5s 静默轮询刷新（保留用户展开状态），全部到终态自动停止。
 */

import { computed, h, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  CircleClose,
  RefreshRight,
} from '@element-plus/icons-vue'

import { ElMessage, ElMessageBox } from 'element-plus'

import { documentApi } from '@/api/knowledge'
import type { DocumentTask, TaskNodeLog } from '@/api/types'
import { TaskNodeLogTable, taskStatusMap } from '@/components/knowledge'
import Pagination from '@/components/common/Pagination.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { useActivityPolling } from '@/composables/useActivityPolling'
import { formatDate } from '@/utils/format'

const route = useRoute()
const router = useRouter()

// 状态筛选：'all'=全部（统计卡点击联动，route ?status= 同步——文档列表「失败 N」
// 点击直达带预筛选；status_counts 由后端恒返回全量口径做徽标；'all' 发请求时
// 归一为不带 status 参数，后端 pattern 只收 failed/active/completed）
type StatusFilter = 'all' | 'failed' | 'active' | 'completed'
const statusFilter = ref<StatusFilter>('all')
const statusCounts = ref<{ all: number; active: number; completed: number; failed: number }>({
  all: 0, active: 0, completed: 0, failed: 0,
})

const statusOptions: Array<{ key: StatusFilter; label: string; note: string }> = [
  { key: 'all', label: '全部任务', note: '知识库内全部批次' },
  { key: 'active', label: '进行中', note: '含待处理或处理中子项' },
  { key: 'completed', label: '已完成', note: '子项全部完成' },
  { key: 'failed', label: '失败', note: '含失败子项的批次' },
]

function setStatusFilter(next: StatusFilter) {
  if (statusFilter.value === next) return
  statusFilter.value = next
  page.value = 1
  // route query 同步（replace 不留历史），与深链 ?status=failed 互为来源
  void router.replace({
    query: { ...route.query, status: next === 'all' ? undefined : next },
  })
  fetchTasks()
}

const loading = ref(false)
const tasks = ref<DocumentTask[]>([])
const expandedTaskIds = ref<number[]>([])
const page = ref(1)
const pageSize = ref(10)
const total = ref(0)
const errorPreviewLength = 80

const spaceId = computed(() => Number(route.params.id))
// 非法 kbId 兜 0 + 空态，不打 NaN 请求（对齐 DocumentView 模式）
const kbId = computed(() => Number(route.params.kbId) || 0)
const kbInvalid = computed(() => kbId.value === 0)

// 深链预筛选：文档列表「失败 N」点击带 ?status=failed 进入
const queryStatus = route.query.status
if (queryStatus === 'failed' || queryStatus === 'active' || queryStatus === 'completed') {
  statusFilter.value = queryStatus
}


/** 分页拉取批次任务总览；silent=true 为轮询静默刷新，不闪 loading、不重置展开态。 */
async function fetchTasks(silent = false) {
  if (kbInvalid.value) return
  if (!silent) loading.value = true
  try {
    const data = await documentApi.getDocumentTasksOverview(spaceId.value, kbId.value, {
      skip: (page.value - 1) * pageSize.value,
      limit: pageSize.value,
      status: statusFilter.value === 'all' ? undefined : statusFilter.value,
    })

    tasks.value = data.items || []
    total.value = data.total || 0
    if (data.status_counts) statusCounts.value = data.status_counts
    // 任务列表默认全部收起，不自动展开第一个任务（轮询静默刷新时保留用户展开状态）
    if (!silent) expandedTaskIds.value = []
    syncTaskPolling()
  } finally {
    if (!silent) loading.value = false
  }
}

// ==================== 任务状态轮询 ====================
// 存在 pending/processing 任务时每 5s 静默刷新（保留用户展开状态），全部到终态自动停止
function hasActiveTasks(): boolean {
  return tasks.value.some((t) => t.status === 0 || t.status === 1)
}

const taskPolling = useActivityPolling({
  task: async () => {
    await fetchTasks(true)
    return hasActiveTasks()
  },
})

/** 按活跃任务存在性启停轮询（幂等）。 */
function syncTaskPolling(): void {
  if (hasActiveTasks()) {
    taskPolling.start()
  } else {
    taskPolling.stop()
  }
}

function toggleTask(taskId: number) {
  expandedTaskIds.value = expandedTaskIds.value.includes(taskId)
    ? expandedTaskIds.value.filter((id) => id !== taskId)
    : [...expandedTaskIds.value, taskId]
}

function handlePageChange(nextPage: number, nextPageSize: number) {
  page.value = nextPage
  pageSize.value = nextPageSize
  fetchTasks()
}

function getTaskDocumentName(
  documentId: number,
  pipelineResult?: Record<string, unknown>,
  documentName?: string | null,
) {
  // 优先用后端关联的文档名（Documents.filename），其次用解析结果里的 filename，
  // 都缺失时才回退为占位符「文档 {id}」（仅文档被删除等极端情况）
  if (typeof documentName === 'string' && documentName) return documentName
  const filename = pipelineResult?.filename
  if (typeof filename === 'string' && filename) return filename
  return `文档 ${documentId}`
}

/** 复制流程段错误全文（走查 P0-3：截断文本的完整诊断指引不可达） */
async function copyFlowError(msg: string) {
  try {
    await navigator.clipboard.writeText(msg)
    ElMessage.success('错误全文已复制')
  } catch {
    ElMessage.warning('复制失败，请手动选中复制')
  }
}

function getErrorPreview(errorMessage?: string | null) {
  if (!errorMessage) return '-'
  return errorMessage.length > errorPreviewLength
    ? `${errorMessage.slice(0, errorPreviewLength)}...`
    : errorMessage
}

function getItemStatusConfig(status?: number) {
  return taskStatusMap[status ?? 0] ?? { text: '未知', type: 'info' as const }
}

function getTaskStatusConfig(status?: number) {
  const map: Record<number, { text: string; type: 'info' | 'success' | 'warning' | 'danger' }> = {
    0: { text: '待处理', type: 'info' },
    1: { text: '处理中', type: 'warning' },
    2: { text: '已完成', type: 'success' },
    3: { text: '失败', type: 'danger' },
    4: { text: '部分失败', type: 'danger' },
    5: { text: '已取消', type: 'info' },
  }
  return map[status ?? 0] ?? { text: '未知', type: 'info' }
}

function getTaskActionText(action?: number) {
  const map: Record<number, string> = {
    0: '批量处理',
    1: '重新处理',
    2: '重试处理',
  }
  return map[action ?? 0] ?? '未知动作'
}

/** 批次是否可取消：0 待处理 / 1 处理中（BatchStatus），终态不显示取消钮 */
function isBatchActive(task: DocumentTask): boolean {
  return task.status === 0 || task.status === 1
}

/** 取消后果提示：按真实 summary 数字生成，无明细时回落到通用文案 */
function getCancelHint(task: DocumentTask): string {
  const summary = task.task_summary ?? {}
  const pending = summary.pending ?? 0
  const processing = summary.processing ?? 0
  if (!pending && !processing) return '未开始的文档将移出队列，处理中的将在检查点终止'
  const parts: string[] = []
  if (pending) parts.push(`移出队列 ${pending} 项`)
  if (processing) parts.push(`终止处理中 ${processing} 项`)
  return `取消后将${parts.join('、')}，已完成/失败项不受影响`
}

const cancellingTaskId = ref<number | null>(null)

async function handleCancelBatch(task: DocumentTask) {
  const summary = task.task_summary ?? {}
  const rows: string[] = []
  if (summary.pending) rows.push(`待处理 ${summary.pending} 项——直接移出队列，不再执行`)
  if (summary.processing) rows.push(`处理中 ${summary.processing} 项——在当前步骤检查点终止`)
  rows.push('已完成 / 失败项保留原状；已取消的文档可单独重试')
  try {
    await ElMessageBox.confirm(
      h('div', { class: 'batch-cancel-confirm' }, [
        h('p', { class: 'batch-cancel-confirm__lead' }, `确定取消批次 #${task.id} 吗？`),
        h(
          'ul',
          { class: 'batch-cancel-confirm__list' },
          rows.map((row) => h('li', row)),
        ),
      ]),
      '取消批次',
      {
        confirmButtonText: '取消批次',
        cancelButtonText: '先不取消',
        type: 'warning',
      },
    )
  } catch {
    return // 用户点了先不取消
  }
  cancellingTaskId.value = task.id
  try {
    const res = await documentApi.cancelTaskBatch(spaceId.value, kbId.value, task.id)
    ElMessage.success(`已取消：${res.cancelled} 个任务项终止`)
  } finally {
    cancellingTaskId.value = null
  }
  await fetchTasks()
}

function getTaskTone(status?: number) {
  if (status === 2) return 'success'
  if (status === 1) return 'warning'
  if (status === 3 || status === 4) return 'danger'
  return 'neutral'
}

function getTaskProgressColor(status?: number) {
  const map: Record<string, string> = {
    success: 'var(--color-success)',
    warning: 'var(--color-warning)',
    danger: 'var(--color-danger)',
    neutral: 'var(--color-text-muted)',
  }
  return map[getTaskTone(status)]
}

function getTaskSettledCount(task: DocumentTask) {
  const summary = task.task_summary
  return (summary?.completed ?? 0) + (summary?.failed ?? 0) + (summary?.cancelled ?? 0)
}

// 批次节点汇总展示顺序 + 中文标签（覆盖文本/音频/视频三套管道节点）
const NODE_LABELS: { key: string; label: string }[] = [
  { key: 'parsed', label: '解析' },
  { key: 'transcription_done', label: '转写' },
  { key: 'frames_extracted', label: '抽帧' },
  { key: 'descriptions_generated', label: '画面描述' },
  { key: 'split', label: '切分' },
  { key: 'text_split', label: '切分' },
  { key: 'embedded', label: '向量化' },
  { key: 'question_generation', label: '问题生成' },
  { key: 'indexed', label: '索引' },
]

/** 读取节点状态，兼容新结构体 {status:'done'} 与旧扁平字符串 'done'。 */
function getNodeStatus(stepProgress: Record<string, unknown>, key: string): string | undefined {
  const entry = stepProgress[key]
  if (entry == null) return undefined
  if (typeof entry === 'string') return entry
  if (typeof entry === 'object' && entry !== null) {
    const status = (entry as TaskNodeLog).status
    return typeof status === 'string' ? status : undefined
  }
  return undefined
}

/** 从 task.items 聚合各节点已完成文档数，仅返回该批实际出现过的节点。 */
function getTaskNodeSummary(task: DocumentTask): { label: string; count: number }[] {
  const counts: Record<string, number> = {}
  for (const item of task.items ?? []) {
    const sp = item.step_progress
    if (!sp) continue
    for (const { key } of NODE_LABELS) {
      if (getNodeStatus(sp, key) === 'done') {
        counts[key] = (counts[key] ?? 0) + 1
      }
    }
  }
  return NODE_LABELS.filter(({ key }) => counts[key]).map(({ key, label }) => ({
    label,
    count: counts[key] ?? 0,
  }))
}

/** 批次已处理文档数：优先用后端冗余列，回退到 task_summary 现算。 */
function getTaskProcessedCount(task: DocumentTask): number {
  if (typeof task.processed_count === 'number') return task.processed_count
  return getTaskSettledCount(task)
}

interface FlowSegment {
  label: string
  icon: string
  tone: 'success' | 'warning' | 'danger' | 'muted'
  duration?: string
  error?: string
}

function formatDurationMs(ms?: number | null): string {
  if (ms == null) return ''
  if (ms < 1000) return `${ms}ms`
  const seconds = ms / 1000
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)}s`
  const minutes = Math.floor(seconds / 60)
  const rest = Math.round(seconds % 60)
  return `${minutes}m${rest}s`
}

function _segmentFromStatus(
  label: string,
  status: string | undefined,
  node: TaskNodeLog | null,
): FlowSegment {
  let icon = '·'
  let tone: FlowSegment['tone'] = 'muted'
  let duration: string | undefined
  let error: string | undefined
  if (status === 'done') {
    icon = '✓'
    tone = 'success'
    duration = formatDurationMs(node?.duration_ms)
  } else if (status === 'running') {
    icon = '⟳'
    tone = 'warning'
  } else if (status === 'failed') {
    icon = '✗'
    tone = 'danger'
    duration = formatDurationMs(node?.duration_ms)
    error = node?.error ?? undefined
  } else if (status === 'skipped') {
    icon = '⊘'
    tone = 'muted'
  }
  return { label, icon, tone, duration, error }
}

/**
 * 把单文档的 step_progress 渲染成内联流程日志段数组：
 * 解析✓2s · 切分✓0.3s · 向量化✓5s · 索引✗ ES写入失败
 * 无节点日志但有 task 级 error_message 时，用一条失败段兜底显示。
 */
function getTaskFlowSegments(row?: {
  step_progress?: Record<string, unknown>
  error_message?: string | null
}): FlowSegment[] {
  const sp = row?.step_progress
  if (!sp || !Object.keys(sp).length) {
    if (row?.error_message) {
      return [{ label: '', icon: '✗', tone: 'danger', error: row.error_message }]
    }
    return []
  }

  const segments: FlowSegment[] = []
  const seen = new Set<string>()
  for (const { key, label } of NODE_LABELS) {
    if (!(key in sp)) continue
    seen.add(key)
    const raw = sp[key]
    const node = typeof raw === 'object' && raw !== null ? (raw as TaskNodeLog) : null
    segments.push(_segmentFromStatus(label, getNodeStatus(sp, key), node))
  }
  // 向前兼容：追加 NODE_LABELS 未列出的新节点键
  for (const [key, raw] of Object.entries(sp)) {
    if (seen.has(key)) continue
    const node = typeof raw === 'object' && raw !== null ? (raw as TaskNodeLog) : null
    segments.push(_segmentFromStatus(key, getNodeStatus(sp, key), node))
  }
  return segments
}

function getTaskSuccessPercent(task: DocumentTask) {
  const totalCount = task.total_count || 0
  if (!totalCount) return 0

  const summary = task.task_summary
  const completedCount = summary?.completed ?? 0
  return Math.min(100, Math.round((completedCount / totalCount) * 100))
}

/** 单文档进度百分比：终态直接满格，否则按四主节点（解析/切分/向量化/索引）完成数折算。 */
function getTaskProgressPercent(row?: {
  status?: number
  step_progress?: Record<string, unknown>
}) {
  // 终态优先：已完成则满格，避免 step_progress 为空或媒体步骤键不被识别时显示 0%。
  if (row?.status === 2) return 100
  const stepProgress = row?.step_progress
  if (!stepProgress) return 0
  const steps = ['parsed', 'split', 'embedded', 'indexed']
  const doneCount = steps.filter((step) => getNodeStatus(stepProgress, step) === 'done').length
  return Math.round((doneCount / steps.length) * 100)
}

function getTaskProgressText(row?: { status?: number; step_progress?: Record<string, unknown> }) {
  // 终态优先：与状态列保持一致，避免「已完成」行显示「未开始」等矛盾文案。
  if (row?.status === 2) return '已完成'
  if (row?.status === 4) return '已取消'
  const stepProgress = row?.step_progress
  if (!stepProgress) return '未开始'

  const labels: Record<string, string> = {
    parsed: '已解析',
    split: '已切分',
    embedded: '已向量化',
    indexed: '已入索引',
  }

  const doneSteps = Object.entries(labels)
    .filter(([key]) => getNodeStatus(stepProgress, key) === 'done')
    .map(([, label]) => label)

  return doneSteps.join(' / ') || '处理中'
}

function formatDateTime(value?: string | null) {
  return value ? formatDate(value) : '-'
}

watch([spaceId, kbId], () => {
  page.value = 1
  expandedTaskIds.value = []
  fetchTasks()
})

onMounted(fetchTasks)
</script>

<style scoped>
/* 与其余 KB 子页面同款满高根容器（不带根级 padding），保证 KbSidebar 跨模块切换高度一致；
   顶部呼吸感由 .kb-content 自身 padding 提供 */
.document-task-view {
  height: 100%;
}

.kb-layout {
  display: flex;
  height: 100%;
}

.kb-content {
  flex: 1;
  min-width: 0;
  /* 左 padding 归 0：内容左缘统一到壳层 content-body 32px（与二级条首项对齐） */
  padding: var(--space-4) var(--space-5) var(--space-4) 0;
  overflow-y: auto;
  background: var(--color-bg);
}

.dashboard-panel,
.task-feed {
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-3xl);
  background: var(--color-bg-card);
  box-shadow: var(--shadow-lg);
}

.dashboard-panel {
  margin-bottom: 16px;
  padding: 24px;
}

.dashboard-panel__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 18px;
}

.refresh-button {
  border-color: var(--color-border);
  background: var(--color-bg-card);
}

.dashboard-panel__eyebrow,
.task-feed__eyebrow {
  margin: 0 0 6px;
  color: var(--color-primary);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.dashboard-panel h1,
.task-feed h2 {
  margin: 0;
  color: var(--color-text);
  font-family: var(--font-display);
}

.dashboard-panel h1 {
  font-size: var(--text-3xl);
  line-height: 1.1;
}

.dashboard-panel__desc {
  margin: 8px 0 0;
  color: var(--color-text-secondary);
  font-size: 14px;
}

.dashboard-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}

.dashboard-stat {
  position: relative;
  overflow: hidden;
  padding: 18px 18px 16px;
  border-radius: var(--radius-2xl);
  background: var(--color-bg-card-elevated);
  border: 1px solid var(--color-border-light);
  /* 统计卡即状态筛选器（button 语义）：hover 提边框、选中描边 */
  cursor: pointer;
  text-align: left;
  transition: border-color var(--transition-fast), box-shadow var(--transition-fast);
}

.dashboard-stat:hover {
  border-color: var(--color-border-focus);
}

.dashboard-stat.is-active {
  border-color: var(--color-primary);
  box-shadow: var(--shadow-sm);
}

/* 失败筛选卡有失败项时红色数字（描边 chip 纪律：色不过底） */
.dashboard-stat__value.is-danger-text {
  color: var(--color-danger);
}

/* 主统计卡走 --color-btn-primary（亮色灰-500、暗色抬高深灰），
   两种主题下白字对比度均成立，且随主题切换自动反转 */
.dashboard-stat--primary {
  background: var(--color-btn-primary);
  border-color: transparent;
}



.dashboard-stat__label,
.dashboard-stat__note {
  position: relative;
  z-index: 1;
  display: block;
  font-size: 12px;
}

.dashboard-stat__label {
  color: var(--color-text-secondary);
}

.dashboard-stat--primary .dashboard-stat__label,
.dashboard-stat--primary .dashboard-stat__note {
  color: rgba(255, 255, 255, 0.78);
}

.dashboard-stat__value {
  position: relative;
  z-index: 1;
  display: block;
  margin: 8px 0 6px;
  color: var(--color-text);
  font-size: var(--text-3xl);
  line-height: 1;
  font-weight: 700;
}

.dashboard-stat--primary .dashboard-stat__value {
  color: #ffffff;
}

.dashboard-stat__note {
  color: var(--color-text-muted);
}

.task-feed__header {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  padding: 22px 24px 16px;
  border-bottom: 1px solid var(--color-border-light);
}

.task-feed__hint {
  color: var(--color-text-muted);
  font-size: 13px;
}

.task-feed__body {
  padding: 16px 16px 8px;
}

.task-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.task-item {
  position: relative;
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-2xl);
  background: var(--color-bg-card);
  overflow: hidden;
  transition:
    transform 0.18s ease,
    box-shadow 0.18s ease,
    border-color 0.18s ease;
}

.task-item:hover {
  transform: translateY(-1px);
  box-shadow: var(--shadow-md);
}

.task-item--expanded {
  box-shadow: var(--shadow-lg);
}

.task-item__actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 18px;
  border-top: 1px solid var(--color-border-light);
}

.task-item__actions-hint {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--color-text-muted);
  font-size: 12px;
}

.task-cancel {
  flex-shrink: 0;
}

.task-item--success {
  border-color: var(--color-text-faint);
}

.task-item--warning {
  border-color: rgba(245, 158, 11, 0.26);
}

.task-item--danger {
  border-color: rgba(239, 68, 68, 0.24);
}

.task-item__summary {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 16px 18px;
  border: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
}

.task-item__main {
  min-width: 0;
  flex: 1;
}

.task-item__title-row,
.task-item__meta,
.task-breakdown {
  display: flex;
  gap: 10px;
  align-items: center;
}

.task-item__title-row {
  margin-bottom: 6px;
}

.task-status-dot {
  width: 10px;
  height: 10px;
  border-radius: var(--radius-full);
  background: var(--color-text-faint);
  box-shadow: 0 0 0 4px rgba(156, 163, 175, 0.14);
}

.task-status-dot--success {
  background: var(--color-success);
  box-shadow: 0 0 0 4px rgba(156, 163, 175, 0.16);
}

.task-status-dot--warning {
  background: var(--color-warning);
  box-shadow: 0 0 0 4px rgba(245, 158, 11, 0.12);
}

.task-status-dot--danger {
  background: var(--color-danger);
  box-shadow: 0 0 0 4px rgba(239, 68, 68, 0.12);
}

.task-id {
  color: var(--color-text);
  font-size: var(--text-md);
  font-weight: 700;
}

.task-action {
  display: inline-flex;
  align-items: center;
  min-height: 24px;
  padding: 0 9px;
  border-radius: var(--radius-full);
  background: var(--color-bg-hover);
  color: var(--color-text-secondary);
  font-size: 11px;
  font-weight: 600;
}

.task-item__meta,
.task-breakdown__item,
.task-item__toggle,
.error-text,
.progress-cell span {
  color: var(--color-text-muted);
  font-size: 12px;
}

.error-cell {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.error-text {
  flex: 1;
  min-width: 0;
  line-height: 1.5;
  overflow: hidden;
  word-break: break-word;
}

.task-breakdown {
  margin-top: 10px;
  flex-wrap: nowrap;
  gap: 12px;
  overflow: hidden;
}

.task-breakdown__item {
  display: inline-flex;
  align-items: center;
  font-weight: 600;
  white-space: nowrap;
  flex-shrink: 0;
}

.task-breakdown__item::before {
  content: '';
  width: 6px;
  height: 6px;
  margin-right: 6px;
  border-radius: var(--radius-full);
  background: var(--color-text-faint);
  flex-shrink: 0;
}

.task-breakdown__item.is-processing {
  color: var(--color-warning);
}

.task-breakdown__item.is-processing::before {
  background: var(--color-warning);
}

.task-breakdown__item.is-success {
  color: var(--color-success);
}

.task-breakdown__item.is-success::before {
  background: var(--color-success);
}

.task-breakdown__item.is-danger {
  color: var(--color-danger);
}

.task-breakdown__item.is-danger::before {
  background: var(--color-danger);
}

.task-breakdown__item.is-muted {
  color: var(--color-text-muted);
}

.task-breakdown__item.is-muted::before {
  background: var(--color-text-muted);
}

.task-node-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.task-node-summary__chip {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border-radius: var(--radius-full);
  background: var(--color-bg-hover);
  color: var(--color-text-secondary);
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}

.node-log-wrap {
  padding: 12px 16px;
  background: var(--color-bg-card-elevated);
}

.task-item__docs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 2px 0 0;
}

.task-doc-chip {
  max-width: 220px;
  padding: 2px 9px;
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-full);
  background: var(--color-bg-card);
  font-size: 12px;
  color: var(--color-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-doc-chip.is-failed {
  border-color: var(--color-danger);
  color: var(--color-danger);
}

.task-doc-more {
  padding: 2px 9px;
  font-size: 12px;
  color: var(--color-text-faint);
  font-variant-numeric: tabular-nums;
}

.task-item__side {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 10px;
  width: 168px;
  flex-shrink: 0;
}

.task-overview {
  width: 100%;
  padding: 10px 12px;
  border-radius: var(--radius-xl);
  background: var(--color-bg-card-elevated);
  border: 1px solid var(--color-border-light);
}

.task-overview__label {
  display: block;
  color: var(--color-text-muted);
  font-size: 12px;
}

.task-overview__value {
  display: block;
  margin: 4px 0 8px;
  color: var(--color-text);
  font-size: var(--text-2xl);
  line-height: 1;
}

.task-overview__meta {
  display: block;
  margin-top: 6px;
  color: var(--color-text-muted);
  font-size: 12px;
}

.task-item__toggle {
  display: inline-flex;
  align-items: center;
  min-height: 26px;
  padding: 0 10px;
  border-radius: var(--radius-full);
  background: var(--color-bg-hover);
  font-weight: 600;
}

.task-item__detail {
  padding: 0 14px 14px;
}

.task-item__notice {
  margin: 0 0 12px;
  padding: 14px 16px;
  border-radius: var(--radius-xl);
  background: var(--color-bg-card-elevated);
  border: 1px solid var(--color-border-light);
}

.task-item__notice p {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: 13px;
}

.task-item__notice p + p {
  margin-top: 6px;
}

.task-item__error {
  color: var(--color-danger);
}

.detail-table {
  width: 100%;
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-xl);
  overflow: hidden;
}

.detail-table :deep(.el-table__inner-wrapper::before) {
  display: none;
}

.detail-table :deep(th.el-table__cell) {
  background: var(--color-bg-card-elevated);
  color: var(--color-text-secondary);
  font-size: 12px;
  font-weight: 700;
}

.doc-cell {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.doc-name {
  color: var(--color-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.progress-cell {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.flow-log {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 8px;
  line-height: 1.6;
}

.flow-seg--copyable {
  cursor: pointer;
}

.flow-seg--copyable:hover .flow-seg__err {
  text-decoration: underline;
}

.flow-seg {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 7px;
  border-radius: var(--radius-full);
  background: var(--color-bg-hover);
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}

.flow-seg__icon {
  font-size: 12px;
  line-height: 1;
}

.flow-seg__label {
  color: var(--color-text-secondary);
}

.flow-seg__dur {
  color: var(--color-text-muted);
  font-weight: 500;
}

.flow-seg__err {
  color: var(--color-danger);
  font-weight: 500;
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
}

.flow-seg--success {
  background: var(--color-primary-muted);
}

.flow-seg--success .flow-seg__icon {
  color: var(--color-success);
}

.flow-seg--warning {
  background: rgba(245, 158, 11, 0.12);
}

.flow-seg--warning .flow-seg__icon {
  color: var(--color-warning);
}

.flow-seg--danger {
  background: rgba(239, 68, 68, 0.1);
}

.flow-seg--danger .flow-seg__icon {
  color: var(--color-danger);
}

.flow-seg--muted .flow-seg__icon {
  color: var(--color-text-muted);
}

@media (max-width: 1100px) {
  .dashboard-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 768px) {
  .kb-content {
    padding: var(--space-3);
  }

  .dashboard-panel__head,
  .task-feed__header,
  .task-item__summary {
    flex-direction: column;
    align-items: flex-start;
  }

  .dashboard-grid {
    grid-template-columns: 1fr;
  }

  .task-item__side {
    align-items: flex-start;
    width: 100%;
  }

  .task-breakdown {
    flex-wrap: wrap;
  }

  .task-overview {
    max-width: 220px;
  }
}
</style>

<!-- 非 scoped：el-tooltip 的 popper 被 teleport 到 body，scoped 样式无法命中 -->
<style>
.task-error-tooltip.el-popper {
  max-width: 420px;
  white-space: normal;
  word-break: break-word;
  line-height: 1.5;
}

/* 批次取消确认弹窗：ElMessageBox 渲染在 body 层，scoped 不生效，放全局块 */
.batch-cancel-confirm__lead {
  margin: 0 0 10px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.batch-cancel-confirm__list {
  margin: 0;
  padding-left: 18px;
  color: var(--el-text-color-regular);
}

.batch-cancel-confirm__list li {
  margin: 4px 0;
  font-size: 13px;
  line-height: 1.6;
}
</style>
