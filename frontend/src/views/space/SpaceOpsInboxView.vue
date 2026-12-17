<template>
  <div class="ops-inbox">
    <!-- ① 结论行：健康分 + 子分注线格 + 本周战果（score=null 冷启动降级静态提示） -->
    <div class="conclusion-row">
      <template v-if="health && health.score !== null">
        <div class="score-block">
          <span class="metric-label">健康分</span>
          <div class="score-line">
            <span class="score-value">{{ Math.round(health.score) }}</span>
            <span v-if="isFlatDelta" class="score-delta flat">±{{ Math.abs(health.delta ?? 0).toFixed(1) }}</span>
            <span
              v-else-if="health.delta !== null"
              class="score-delta"
              :class="health.delta >= 0 ? 'up' : 'down'"
            >
              {{ health.delta >= 0 ? '↑' : '↓' }}{{ Math.abs(health.delta).toFixed(1) }}
            </span>
          </div>
        </div>
        <div class="conclusion-subs">
          <!-- F5: 构成规则点击可见（原仅 hover title）；integrity 无事故时不渲染（只罚不奖维度） -->
          <el-popover
            v-for="(sub, key) in health.subs"
            :key="key"
            placement="bottom"
            :width="280"
            trigger="click"
          >
            <template #reference>
              <div v-if="key !== 'integrity' || sub.score !== null" class="metric-block metric-click">
                <span class="metric-label">{{ SUB_LABELS[key] ?? key }}</span>
                <b v-if="sub.score !== null" class="metric-num" :class="{ low: sub.score < 0.6 }">
                  {{ Math.round(sub.score * 100) }}
                </b>
                <b v-else class="metric-num metric-none">待积累</b>
              </div>
            </template>
            <div class="sub-rule-pop">
              <div class="sub-rule-title">{{ SUB_LABELS[key] ?? key }} · 构成规则</div>
              <p class="sub-rule-detail">{{ sub.detail }}</p>
            </div>
          </el-popover>
        </div>
        <div class="metric-block weekly">
          <span class="metric-label">本周战果</span>
          <span class="metric-text">缺口转化 {{ health.weekly.gap_converted ?? 0 }} · 复审确认 {{ health.weekly.review_confirmed ?? 0 }}</span>
          <span v-if="health.weekly.zero_hit_rate !== undefined" class="metric-text">
            零命中率 {{ (health.weekly.zero_hit_rate * 100).toFixed(1) }}%
          </span>
        </div>
      </template>
      <template v-else>
        <div class="score-block">
          <span class="metric-label">健康分</span>
          <div class="score-line">
            <span class="score-value score-value--cold">—</span>
          </div>
        </div>
        <span class="cold-hint">
          暂无行为数据：分数将在用户开始检索后积累；静态体检与待办已可用
        </span>
      </template>
      <el-button size="small" :icon="Refresh" :loading="loading" class="refresh-btn" @click="loadAll">
        刷新
      </el-button>
    </div>

    <!-- ② 主区双栏：左待办流（工作面）+ 右证据栏（冷启动/趋势/账本） -->
        <div class="ops-columns">
      <section class="inbox">
        <div class="inbox-head">
          <span>待处理 {{ todoCount }}</span>
          <span v-if="todoCount > 0" class="inbox-sort">按影响度排序</span>
        </div>
        <div class="inbox-list">
          <OpsTodoCard
            v-for="todo in uiTodos"
            :key="todo.todo_key"
            :kind="todo.kind"
            :title="todo.title"
            :impact="todo.impact"
            :level="impactLevel(todo.weight)"
            :meta="todo.meta ?? undefined"
            :actions="todo.actions"
            :busy="busyKey === todo.todo_key"
            @action="(key) => handleAction(todo, key)"
          />
        </div>
        <div v-if="todoCount === 0 && !loading" class="inbox-zero">
          知识库当前没有待处理的运营信号
        </div>

        <!-- 忽略区：留痕可撤销（跨会话持久） -->
        <div v-if="ignoredTodos.length" class="ignored-box">
          <div class="ignored-title">已忽略 {{ ignoredTodos.length }}（留痕，可撤销）</div>
          <div v-for="item in ignoredTodos" :key="item.todo_key" class="ignored-row">
            <span class="ignored-kind">{{ KIND_LABELS[item.kind] ?? item.kind }}</span>
            <span class="ignored-key">{{ item.todo_key }}</span>
            <span v-if="item.reason" class="ignored-reason">{{ REASON_LABELS[item.reason] ?? item.reason }}</span>
            <el-button link size="small" class="ignored-undo" @click="handleUnignore(item)">撤销</el-button>
          </div>
        </div>
      </section>

      <aside class="side">
        <!-- 冷启动检查清单：stage 就绪后整卡消失 -->
        <div v-if="onboarding && onboarding.stage !== 'ready'" class="side-card onboarding" :class="`stage-${onboarding.stage}`">
          <div class="ob-title">{{ ONBOARDING_TITLES[onboarding.stage] }}</div>
          <div class="ob-next">{{ onboarding.next_step }}</div>
          <div class="ob-checks">
            <div v-for="check in onboarding.checks" :key="check.key" class="ob-check" :class="{ ok: check.ok }">
              <span class="ob-check-dot">{{ check.ok ? '✓' : '○' }}</span>
              <span class="ob-check-label">{{ check.label }}</span>
              <span class="ob-check-detail">{{ check.detail }}</span>
            </div>
          </div>
        </div>

        <OpsTrendChart
          v-if="trendLabels.length"
          title="检索趋势（近 30 天）"
          :subtitle="trendSubtitle"
          :labels="trendLabels"
          :series="trendSeries"
          :height="180"
        />

        <div class="side-card">
          <div class="side-title">资产账本</div>
          <div v-if="overview" class="ledger">
            <div class="ledger-row"><span>生效</span><b>{{ overview.documents.active ?? 0 }}</b></div>
            <div class="ledger-row"><span>草稿</span><b>{{ overview.documents.draft ?? 0 }}</b></div>
            <div class="ledger-row"><span>被替代</span><b>{{ overview.documents.superseded ?? 0 }}</b></div>
            <div class="ledger-row"><span>归档</span><b>{{ overview.documents.archived ?? 0 }}</b></div>
            <div
              class="ledger-row ledger-link"
              :class="{ 'ledger-bad': overview.failed_documents.count > 0 }"
              title="查看知识库列表定位解析失败的库"
              @click="goKbList"
            >
              <span>解析失败</span><b>{{ overview.failed_documents.count }}</b>
            </div>
          </div>
        </div>
      </aside>
    </div>

    <!-- 忽略原因选择：判例是自动分诊的训练燃料 -->
    <el-dialog v-model="ignoreDialogVisible" title="忽略这条待办" width="420px" append-to-body>
      <div class="ignore-dialog-body">
        <p class="ignore-target">{{ ignoreTarget?.title }}</p>
        <p class="ignore-hint">选择忽略原因（留痕可撤销，帮助系统学会自动分诊）：</p>
        <div class="reason-buttons">
          <el-button @click="confirmIgnore('one_shot')">一次性提问</el-button>
          <el-button @click="confirmIgnore('non_kb')">非知识需求</el-button>
          <el-button @click="confirmIgnore('false_positive')">误报</el-button>
        </div>
        <el-button link size="small" class="skip-reason" @click="confirmIgnore(undefined)">
          不选原因，直接忽略
        </el-button>
      </div>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
/**
 * 运营收件箱（知识运营区默认子页）：KPI 结论行 + 双栏（左待办流/右证据栏）。
 *
 * 待办来自统一端点（三源聚合/忽略过滤/影响度排序全部后端化）；忽略需选
 * 原因（状态表持久 + 账本留痕，跨会话/跨用户可见），撤销删行恢复可见。
 * 域内导航已上移 DomainSubnav ops 域页签，本页不再自带模块条；处置成功
 * 后同步 opsNav store 使二级导航徽标即时更新。
 */
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import OpsTodoCard, { type TodoAction } from '@/components/knowledge/ops/OpsTodoCard.vue'
import OpsTrendChart from '@/components/knowledge/ops/OpsTrendChart.vue'
import { spaceStatsApi, documentApi } from '@/api/knowledge'
import { useOpsNavStore } from '@/stores/opsNav'
import type {
  IgnoredTodoItem,
  KbOpsHealthReport,
  KbOpsOverview,
  KbOpsTrends,
  OpsOnboarding,
  OpsTodoItem,
  OpsTodoList,
} from '@/api/types'

type IgnoreReason = 'one_shot' | 'non_kb' | 'false_positive'

const route = useRoute()
const router = useRouter()
const opsNavStore = useOpsNavStore()

const spaceId = computed(() => parseInt(String(route.params.id), 10))

const loading = ref(false)
const health = ref<KbOpsHealthReport | null>(null)
const overview = ref<KbOpsOverview | null>(null)
const trends = ref<KbOpsTrends | null>(null)
const todoList = ref<OpsTodoList | null>(null)
const onboarding = ref<OpsOnboarding | null>(null)
const busyKey = ref<string | null>(null)
const ignoreDialogVisible = ref(false)
const ignoreTarget = ref<OpsTodoItem | null>(null)

/** 各类型待办的内联动作（按钮是交互层，数据/排序/过滤归后端） */
const KIND_ACTIONS: Record<OpsTodoItem['kind'], TodoAction[]> = {
  gap: [
    { key: 'drill', label: '去归因', primary: true },
    { key: 'ignore', label: '忽略' },
  ],
  review: [
    { key: 'confirm', label: '确认有效', primary: true },
    { key: 'archive', label: '归档', danger: true },
    { key: 'ignore', label: '忽略' },
  ],
  feedback: [
    { key: 'drill-doc', label: '回看文档', primary: true },
    { key: 'ignore', label: '忽略' },
  ],
  evaluation: [
    { key: 'drill-eval', label: '查看报告', primary: true },
    { key: 'ignore', label: '忽略' },
  ],
}

const uiTodos = computed(() =>
  (todoList.value?.items ?? []).map((t) => ({ ...t, actions: KIND_ACTIONS[t.kind] ?? [] })),
)
const todoCount = computed(() => uiTodos.value.length)
const ignoredTodos = computed<IgnoredTodoItem[]>(() => todoList.value?.ignored ?? [])

/** 环比变化小于 ±0.1 视为持平——灰色 ± 前缀，避免「绿色上升箭头表达零变化」的语义矛盾 */
const isFlatDelta = computed(() => health.value?.delta !== null && Math.abs(health.value?.delta ?? 0) < 0.1)

const trendLabels = computed(() => (trends.value?.series ?? []).map((s) => s.date.slice(5)))
const trendSubtitle = computed(() =>
  trendLabels.value.length ? `数据自 ${trendLabels.value[0]} 起` : '',
)
const trendSeries = computed(() => [
  { name: '检索量', data: (trends.value?.series ?? []).map((s) => s.query_total), area: true },
  {
    name: '零命中',
    data: (trends.value?.series ?? []).map((s) => s.zero_hit),
    tone: 'danger' as const,
  },
])

const SUB_LABELS: Record<string, string> = {
  retrieval: '检索',
  freshness: '新鲜',
  feedback: '反馈',
  order: '秩序',
  integrity: '健全',
}

/** F3: 影响度档位可视化——后端 weight 数值映射为可读档位（排序理由可见） */
function impactLevel(weight: number): 'high' | 'mid' | 'low' {
  if (weight >= 8) return 'high'
  if (weight >= 5) return 'mid'
  return 'low'
}

const ONBOARDING_TITLES: Record<string, string> = {
  empty: '运营未起步',
  collecting: '行为数据采集期',
}

const KIND_LABELS: Record<string, string> = {
  gap: '缺口',
  review: '复审',
  feedback: '反馈',
  evaluation: '评测',
}

const REASON_LABELS: Record<string, string> = {
  one_shot: '一次性提问',
  non_kb: '非知识需求',
  false_positive: '误报',
}

async function loadAll() {
  loading.value = true
  const sid = spaceId.value
  const [healthR, overviewR, trendsR, todosR, onbR] = await Promise.allSettled([
    spaceStatsApi.getHealthReport(sid),
    spaceStatsApi.getOpsOverview(sid),
    spaceStatsApi.getTrends(sid, { days: 30 }),
    spaceStatsApi.getOpsTodos(sid),
    spaceStatsApi.getOnboarding(sid),
  ])
  if (healthR.status === 'fulfilled') health.value = healthR.value
  if (overviewR.status === 'fulfilled') overview.value = overviewR.value
  if (trendsR.status === 'fulfilled') trends.value = trendsR.value
  if (todosR.status === 'fulfilled') todoList.value = todosR.value
  if (onbR.status === 'fulfilled') onboarding.value = onbR.value
  loading.value = false
}

/** 解析失败行 → 知识库列表（KB 卡上带失败数角标，从那里进入失败库定位文档） */
function goKbList() {
  void router.push(`/home/spaces/${spaceId.value}/knowledge-bases`)
}

/** 只重拉待办面（处置动作后的轻刷新） */
async function reloadTodos() {
  const sid = spaceId.value
  const [todosR, onbR] = await Promise.allSettled([
    spaceStatsApi.getOpsTodos(sid),
    spaceStatsApi.getOnboarding(sid),
  ])
  if (todosR.status === 'fulfilled') todoList.value = todosR.value
  if (onbR.status === 'fulfilled') onboarding.value = onbR.value
  // 二级导航徽标与页内计数同源同步
  opsNavStore.refresh(sid)
}

/** 收件箱动作分发 */
async function handleAction(todo: OpsTodoItem, action: string) {
  const sid = spaceId.value
  if (action === 'ignore') {
    ignoreTarget.value = todo
    ignoreDialogVisible.value = true
    return
  }
  if (todo.kind === 'review' && action === 'confirm') {
    const documentId = Number(todo.payload.document_id)
    const kbId = Number(todo.payload.kb_id)
    if (!documentId || !kbId) return
    busyKey.value = todo.todo_key
    try {
      await documentApi.confirmDocumentReview(sid, kbId, documentId)
      ElMessage.success('已确认复审，到期日已顺延')
      await loadAll()
      opsNavStore.refresh(sid)
    } catch {
      ElMessage.error('确认失败')
    } finally {
      busyKey.value = null
    }
    return
  }
  if (todo.kind === 'review' && action === 'archive') {
    const documentId = Number(todo.payload.document_id)
    const kbId = Number(todo.payload.kb_id)
    if (!documentId || !kbId) return
    busyKey.value = todo.todo_key
    try {
      await documentApi.transitionDocumentLifecycle(sid, kbId, documentId, 'archive')
      ElMessage.success('已归档（退出检索召回）')
      await loadAll()
      opsNavStore.refresh(sid)
    } catch {
      ElMessage.error('归档失败')
    } finally {
      busyKey.value = null
    }
    return
  }
  if (action === 'drill') {
    void router.push(`/home/spaces/${sid}/ops/gaps`)
    return
  }
  if (action === 'drill-doc') {
    void router.push(`/home/spaces/${sid}/knowledge-bases`)
    return
  }
  if (action === 'drill-eval') {
    const kbId = Number(todo.payload.kb_id)
    const taskId = Number(todo.payload.task_id)
    if (kbId) {
      // 深链到具体跑批报告（?taskId 由评测页消费，落地即开报告）
      const query = taskId ? `?taskId=${taskId}` : ''
      void router.push(`/home/spaces/${sid}/knowledge-bases/${kbId}/evaluation${query}`)
    }
  }
}

/** 提交忽略（带原因或跳过），成功后重拉待办面 */
async function confirmIgnore(reason?: IgnoreReason) {
  const todo = ignoreTarget.value
  if (!todo) return
  const sid = spaceId.value
  busyKey.value = todo.todo_key
  try {
    await spaceStatsApi.recordTodoIgnored(sid, {
      kind: todo.kind,
      todo_key: todo.todo_key,
      query: todo.kind === 'gap' ? String(todo.payload.query ?? todo.title) : undefined,
      reason,
    })
    ElMessage.success('已忽略（留痕，不再重复提醒）')
    ignoreDialogVisible.value = false
    ignoreTarget.value = null
    await reloadTodos()
  } catch {
    ElMessage.error('忽略失败')
  } finally {
    busyKey.value = null
  }
}

/** 撤销忽略：删状态行，待办恢复可见 */
async function handleUnignore(item: IgnoredTodoItem) {
  const sid = spaceId.value
  try {
    await spaceStatsApi.unignoreTodo(sid, {
      kind: item.kind as 'gap' | 'review' | 'feedback',
      todo_key: item.todo_key,
    })
    ElMessage.success('已撤销，待办恢复可见')
    await reloadTodos()
  } catch {
    ElMessage.error('撤销失败')
  }
}

onMounted(() => {
  void loadAll()
})
</script>

<style scoped>
.ops-inbox {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}

/* ① 结论行：白卡一行，注线式数字格（与资产健康页生命周期格同语言） */
.conclusion-row {
  display: flex;
  align-items: stretch;
  gap: var(--space-4);
  flex-wrap: wrap;
  padding: var(--space-3) var(--space-4);
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
}

.score-block {
  display: flex;
  flex-direction: column;
  gap: 2px;
  justify-content: center;
  padding-right: var(--space-4);
}

.metric-label {
  font-size: var(--text-xs);
  color: var(--color-text-muted);
  white-space: nowrap;
}

.score-line {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
}

.score-value {
  font-family: var(--font-display);
  font-size: 32px;
  font-weight: var(--weight-bold);
  font-variant-numeric: tabular-nums;
  color: var(--color-text);
  line-height: 1;
}

.score-value--cold {
  color: var(--color-text-faint);
}

.score-delta {
  font-size: var(--text-sm);
  font-weight: var(--weight-semibold);
  font-variant-numeric: tabular-nums;
}

.score-delta.flat {
  color: var(--color-text-faint);
  font-weight: var(--weight-normal);
}

.score-delta.up {
  color: var(--color-success);
}

.score-delta.down {
  color: var(--color-danger);
}

/* 子分注线格：竖发丝线分隔，数字自带上色 */
.conclusion-subs {
  display: flex;
  align-items: stretch;
}

.metric-block {
  display: flex;
  flex-direction: column;
  gap: 4px;
  justify-content: center;
  padding: 2px var(--space-4);
  min-width: 64px;
}

.metric-block + .metric-block,
.conclusion-subs + .metric-block {
  border-left: 1px solid var(--color-border-light);
}

.metric-num {
  font-size: 20px;
  font-weight: var(--weight-semibold);
  font-variant-numeric: tabular-nums;
  color: var(--color-text);
  line-height: 1.1;
}

.metric-num.low {
  color: var(--color-warning);
}

.metric-none {
  font-size: var(--text-sm);
  font-weight: var(--weight-normal);
  color: var(--color-text-faint);
  line-height: 1.6;
}

.metric-text {
  font-size: var(--text-xs);
  color: var(--color-text-secondary);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* 子分格可点开构成规则（F5）：轻点击态，不做按钮化 */
.metric-click {
  cursor: pointer;
  border-radius: var(--radius-sm);
  transition: background var(--transition-fast);
}

.metric-click:hover {
  background: var(--color-bg-hover);
}

.sub-rule-pop .sub-rule-title {
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
  margin-bottom: 6px;
}

.sub-rule-pop .sub-rule-detail {
  margin: 0;
  font-size: var(--text-xs);
  color: var(--color-text-secondary);
  line-height: 1.6;
}

.cold-hint {
  align-self: center;
  font-size: var(--text-sm);
  color: var(--color-text-muted);
}

.refresh-btn {
  margin-left: auto;
  flex-shrink: 0;
  align-self: center;
}

/* ② 双栏：左工作面自适应 + 右证据栏固定宽 */
.ops-columns {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 320px;
  gap: var(--space-4);
  align-items: start;
}

.inbox {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  min-width: 0;
}

.inbox-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  font-size: var(--text-md);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
  padding-bottom: var(--space-1);
}

.inbox-sort {
  font-size: var(--text-sm);
  font-weight: var(--weight-normal);
  color: var(--color-text-faint);
}

.inbox-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}

.inbox-zero {
  padding: var(--space-8);
  text-align: center;
  font-size: var(--text-sm);
  color: var(--color-text-faint);
  background: var(--color-bg-card);
  border: 1px dashed var(--color-border);
  border-radius: var(--radius-lg);
}

/* 右侧证据栏 */
.side {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  min-width: 0;
}

.side-card {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  padding: var(--space-3) var(--space-4);
}

.side-title {
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  color: var(--color-text-muted);
  margin-bottom: var(--space-2);
}

/* 冷启动卡（右栏收窄版）：中性卡面，警示只上标题色 */
.onboarding {
  border-left: 3px solid var(--color-warning);
}

.ob-title {
  font-size: var(--text-sm);
  font-weight: var(--weight-semibold);
  color: var(--color-warning);
}

.stage-collecting .ob-title {
  color: var(--color-text-secondary);
}

.ob-next {
  margin-top: 2px;
  font-size: var(--text-xs);
  color: var(--color-text-secondary);
}

.ob-checks {
  margin-top: var(--space-2);
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
}

.ob-check {
  /* 悬挂缩进：✓/○ 绝对定位，长值换行后与首行文字对齐（不顶到卡片左缘） */
  position: relative;
  padding-left: 14px;
  font-size: var(--text-xs);
}

.ob-check.ok {
  color: var(--color-text-faint);
}

.ob-check:not(.ok) {
  color: var(--color-text);
}

.ob-check-dot {
  position: absolute;
  left: 0;
  top: 0;
  font-size: var(--text-xs);
  color: var(--color-success);
}

.ob-check:not(.ok) .ob-check-dot {
  color: var(--color-text-faint);
}

.ob-check-label {
  font-weight: var(--weight-medium);
  min-width: 4em;
}

.ob-check-detail {
  color: var(--color-text-muted);
  font-variant-numeric: tabular-nums;
}

/* 资产账本：label/value 行 */
.ledger {
  display: flex;
  flex-direction: column;
}

.ledger-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 6px 0;
  border-bottom: 1px solid var(--color-border-light);
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
}

.ledger-row:last-child {
  border-bottom: none;
}

.ledger-row b {
  font-variant-numeric: tabular-nums;
  font-weight: var(--weight-semibold);
  color: var(--color-text);
}

.ledger-bad b {
  color: var(--color-danger);
}

/* 解析失败行可点：进入知识库列表定位失败库 */
.ledger-link {
  cursor: pointer;
  transition: color var(--transition-fast);
}

.ledger-link:hover span {
  color: var(--color-primary);
}

/* 忽略区 */
.ignored-box {
  margin-top: var(--space-2);
  padding: var(--space-2) var(--space-4);
  background: var(--color-bg-card);
  border: 1px dashed var(--color-border);
  border-radius: var(--radius-lg);
}

.ignored-title {
  font-size: var(--text-xs);
  color: var(--color-text-faint);
  margin-bottom: var(--space-1);
}

.ignored-row {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  font-size: var(--text-sm);
  padding: var(--space-1) 0;
}

.ignored-kind {
  color: var(--color-text-muted);
  flex-shrink: 0;
}

.ignored-key {
  color: var(--color-text-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ignored-reason {
  color: var(--color-warning);
  font-size: var(--text-xs);
  flex-shrink: 0;
}

.ignored-undo {
  margin-left: auto;
  flex-shrink: 0;
}

/* 忽略原因弹窗 */
.ignore-dialog-body {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

.ignore-target {
  font-size: var(--text-sm);
  color: var(--color-text);
  font-weight: var(--weight-medium);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ignore-hint {
  font-size: var(--text-xs);
  color: var(--color-text-muted);
}

.reason-buttons {
  display: flex;
  gap: var(--space-2);
}

.skip-reason {
  align-self: flex-start;
  color: var(--color-text-faint);
}

@media (max-width: 1000px) {
  .ops-columns {
    grid-template-columns: 1fr;
  }

  .conclusion-subs {
    flex-wrap: wrap;
    row-gap: var(--space-2);
  }
}
</style>
