<template>
  <div class="knowledge-base-view">
    <!-- 页头：左上角空间切换器（主标题级，选空间即切本页 KB 网格）+ 小节标签，右上主 CTA -->
    <div class="page-header">
      <div class="ph-main">
        <div class="switch-row">
          <!-- 空间切换器：命令面板式下拉——面板内搜索框 + 最近使用 + 全部空间 -->
          <el-popover
            v-model:visible="pickerVisible"
            placement="bottom-start"
            :width="360"
            trigger="click"
            popper-class="space-picker-popper"
          >
            <template #reference>
              <button type="button" class="space-switch-trigger" aria-label="选择知识空间">
                <span class="sw-av" :style="{ background: avatarColor(currentSpaceName) }">{{ currentSpaceName.charAt(0) || '·' }}</span>
                <span class="sw-name">{{ currentSpaceName || '选择知识空间' }}</span>
                <el-icon class="sw-caret"><ArrowDown /></el-icon>
              </button>
            </template>
            <div class="sp-panel" @keydown.esc.stop="pickerVisible = false">
              <div class="sp-search">
                <el-icon :size="14"><Search /></el-icon>
                <input
                  ref="spSearchRef"
                  v-model="spKeyword"
                  placeholder="搜索知识空间"
                  @keydown.enter="pickSpace(filteredSpaces[0]?.id ?? recentSpaces[0]?.id ?? null)"
                />
              </div>
              <div class="sp-actions">
                <button type="button" class="sp-action" @click="createVisible = true">
                  <el-icon :size="12"><Plus /></el-icon>
                  新建空间
                </button>
              </div>
              <template v-if="!spKeyword.trim() && recentSpaces.length">
                <p class="sp-group-title">最近使用</p>
                <button
                  v-for="sp in recentSpaces"
                  :key="`r-${sp.id}`"
                  type="button"
                  class="sp-item"
                  :class="{ 'is-current': sp.id === spaceId }"
                  @click="pickSpace(sp.id)"
                >
                  <span class="sp-opt">
                    <span class="sp-opt-av" :style="{ background: avatarColor(sp.name) }">{{ sp.name.charAt(0) }}</span>
                    <span class="sp-opt-nm">{{ sp.name }}</span>
                    <span class="sp-opt-vis">{{ visibilityText(sp.visibility) }}</span>
                  </span>
                  <el-icon v-if="sp.id === spaceId" class="sp-check" :size="14"><Check /></el-icon>
                </button>
              </template>
              <p class="sp-group-title">{{ spKeyword.trim() ? '搜索结果' : '全部空间' }}</p>
              <button
                v-for="sp in filteredSpaces"
                :key="sp.id"
                type="button"
                class="sp-item"
                :class="{ 'is-current': sp.id === spaceId }"
                @click="pickSpace(sp.id)"
              >
                <span class="sp-opt">
                  <span class="sp-opt-av" :style="{ background: avatarColor(sp.name) }">{{ sp.name.charAt(0) }}</span>
                  <span class="sp-opt-nm">{{ sp.name }}</span>
                  <span class="sp-opt-vis">{{ visibilityText(sp.visibility) }}</span>
                </span>
                <el-icon v-if="sp.id === spaceId" class="sp-check" :size="14"><Check /></el-icon>
              </button>
              <p v-if="filteredSpaces.length === 0" class="sp-empty">没有匹配的空间</p>
              <template v-if="filteredPublicSpaces.length">
                <p class="sp-group-title">公开空间 {{ filteredPublicSpaces.length }}</p>
                <button
                  v-for="sp in filteredPublicSpaces"
                  :key="`pub-${sp.id}`"
                  type="button"
                  class="sp-item"
                  :class="{ 'is-current': sp.id === spaceId }"
                  :title="`${sp.name}（公开空间，进入后只读浏览）`"
                  @click="pickSpace(sp.id)"
                >
                  <span class="sp-opt">
                    <span class="sp-opt-av" :style="{ background: avatarColor(sp.name) }">{{ sp.name.charAt(0) }}</span>
                    <span class="sp-opt-nm">{{ sp.name }}</span>
                    <span class="sp-opt-vis">公开</span>
                  </span>
                  <el-icon v-if="sp.id === spaceId" class="sp-check" :size="14"><Check /></el-icon>
                </button>
              </template>
            </div>
          </el-popover>
          <!-- 空间设置入口贴着空间切换器：设置属于当前选中空间，不再上顶栏 -->
          <el-tooltip v-if="canManage" content="空间设置" placement="top">
            <button type="button" class="sw-cfg" aria-label="空间设置" @click="router.push(`/home/spaces/${spaceId}/settings`)">
              <el-icon><Setting /></el-icon>
            </button>
          </el-tooltip>
        </div>
        <div class="ph-line">
          <h2 class="ph-title">知识库</h2>
          <p class="desc">管理空间内的知识库：上传文档、配置解析与检索，或归档不再使用的库</p>
        </div>
      </div>
      <div class="header-actions">
        <!-- 搜索上移到页头操作区：开箱即达，不再沉到统计卡下的工具行 -->
        <el-input
          v-model="searchKeyword"
          placeholder="搜索知识库名称、描述"
          clearable
          :prefix-icon="Search"
          class="header-search"
        />
        <el-button v-if="canEdit" type="primary" @click="showCreateDialog">
          <el-icon><Plus /></el-icon>
          新建知识库
        </el-button>
        <el-button @click="fetchKnowledgeBases">刷新</el-button>
      </div>
    </div>

    <!-- 统计卡条：点击切换归档筛选（第四卡纯展示：文档总数汇总） -->
    <div class="stat-grid">
      <button
        type="button"
        class="stat-card"
        :class="{ 'is-active': statusFilter === '' }"
        @click="setStatusFilter('')"
      >
        <span class="stat-value">{{ knowledgeBases.length }}</span>
        <span class="stat-label">全部知识库</span>
      </button>
      <button
        type="button"
        class="stat-card"
        :class="{ 'is-active': statusFilter === 1 }"
        @click="setStatusFilter(1)"
      >
        <span class="stat-value">{{ activeCount }}</span>
        <span class="stat-label">活跃</span>
      </button>
      <button
        type="button"
        class="stat-card"
        :class="{ 'is-active': statusFilter === 2 }"
        @click="setStatusFilter(2)"
      >
        <span class="stat-value">{{ archivedCount }}</span>
        <span class="stat-label">已归档</span>
      </button>
      <button type="button" class="stat-card is-static">
        <span class="stat-value">{{ totalDocuments }}</span>
        <span class="stat-label">文档总数</span>
      </button>
    </div>

    <div class="section-card">
      <!-- 工具行：计数（搜索已上移页头操作区） -->
      <div class="toolbar">
        <span class="toolbar-meta">共 {{ filteredKBs.length }} 个知识库</span>
      </div>

      <!-- 知识库卡片网格（中性横卡：头像 + 名称/描述 + 元信息） -->
      <div v-loading="loading" class="kb-grid">
        <div
          v-for="kb in filteredKBs"
          :key="kb.id"
          class="kb-card"
          :class="{ 'is-archived': kb.status !== 1 }"
          @click="goToDocuments(kb.id)"
        >
          <!-- 左：首字头像（中性灰底；归档库降透明度） -->
          <div class="kb-avatar">{{ kb.name.charAt(0) }}</div>

          <!-- 右：内容列 -->
          <div class="kb-card-body">
            <div class="kb-title-row">
              <h4 class="kb-name">{{ kb.name }}</h4>
              <span v-if="kb.status !== 1" class="kb-archived-tag">已归档</span>
            </div>
            <p class="kb-desc">{{ kb.config?.description || '暂无描述' }}</p>
            <div class="kb-meta-row">
              <span class="meta-item">
                <el-icon :size="13"><Document /></el-icon>
                {{ kb.stats?.document_count ?? 0 }} 文档
              </span>
              <!-- 三桶按"需要用户关注的程度"排序，非零才显示：
                   失败要去重试 → 处理中等着就行 → 待处理要手动触发 -->
              <span v-if="kbBuckets(kb).failed > 0" class="meta-item meta-danger">
                {{ kbBuckets(kb).failed }} 失败
              </span>
              <span v-if="kbBuckets(kb).active > 0" class="meta-item meta-warn">
                {{ kbBuckets(kb).active }} 处理中
              </span>
              <span v-if="kbBuckets(kb).idle > 0" class="meta-item">
                {{ kbBuckets(kb).idle }} 待处理
              </span>
            </div>
          </div>

          <!-- hover 操作（右上角，不与内容挤一行） -->
          <div class="kb-actions" @click.stop>
            <el-tooltip v-if="canEdit" content="编辑" placement="top">
              <el-button size="small" circle text aria-label="编辑" @click="showEditDialog(kb)">
                <el-icon><Edit /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip content="配置" placement="top">
              <el-button size="small" circle text aria-label="配置" @click="goConfig(kb)">
                <el-icon><Setting /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip v-if="kb.status === 1 && canEdit" content="归档" placement="top">
              <el-button size="small" circle text aria-label="归档" @click="handleArchive(kb)">
                <el-icon><FolderOpened /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip v-else-if="canEdit" content="激活" placement="top">
              <el-button size="small" circle text aria-label="激活" @click="handleUnarchive(kb)">
                <el-icon><FolderAdd /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip v-if="canManage" content="删除" placement="top">
              <el-button
                size="small"
                circle
                text
                aria-label="删除"
                class="danger-btn"
                @click="handleDeleteSingle(kb)"
              >
                <el-icon><Delete /></el-icon>
              </el-button>
            </el-tooltip>
          </div>
        </div>

        <!-- 空状态（区分「真的没有」与「筛选后为空」） -->
        <EmptyState
          v-if="!loading && filteredKBs.length === 0 && knowledgeBases.length > 0"
          variant="search"
          headline="没有匹配的知识库"
          description="换个关键词试试，或清除筛选查看全部"
        >
          <el-button @click="clearFilters">清除搜索与筛选</el-button>
        </EmptyState>
        <EmptyState
          v-if="!loading && loadFailed && knowledgeBases.length === 0"
          variant="default"
          headline="知识库加载失败"
          description="网络或服务暂时不可用，请重试"
        >
          <button type="button" class="t t-pri" style="margin-top: 12px" @click="fetchKnowledgeBases">
            重试
          </button>
        </EmptyState>
        <EmptyState
          v-if="!loading && !loadFailed && knowledgeBases.length === 0"
          variant="default"
          headline="暂无知识库"
          description="创建知识库，上传文档，开始构建你的知识体系"
        >
          <el-button v-if="canEdit" type="primary" @click="showCreateDialog"> 新建知识库 </el-button>
        </EmptyState>
      </div>
    </div>

    <!-- 新建/编辑知识库弹窗 -->
    <el-dialog
      v-model="dialogVisible"
      :title="editKbId ? '编辑知识库' : '新建知识库'"
      width="480px"
      destroy-on-close
    >
      <el-form ref="formRef" :model="formData" :rules="formRules" label-width="80px">
        <el-form-item label="名称" prop="name">
          <el-input v-model="formData.name" placeholder="请输入知识库名称" maxlength="100" />
        </el-form-item>
        <el-form-item label="描述" prop="description">
          <el-input
            v-model="formData.description"
            type="textarea"
            :rows="3"
            placeholder="请输入知识库描述（可选）"
            maxlength="500"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitLoading" @click="handleSubmit"> 保存 </el-button>
      </template>
    </el-dialog>

    <!-- 新建空间（共享弹窗）：成功后直达新空间 KB 列表 -->
    <SpaceCreateDialog v-model:visible="createVisible" @created="onSpaceCreated" />
  </div>
</template>

<script setup lang="ts">
/**
 * 空间内知识库列表页。
 *
 * 对应路由 /home/spaces/:id/knowledge-bases：页头左上角为可搜索空间下拉（选空间
 * 即切本页 KB 网格，路由驱动）+ 统计卡条（点击筛选活跃/归档）+ 搜索工具行 + 横卡
 * 网格。点击卡片进入文档管理，hover 提供编辑/配置/归档激活/删除操作；新建与空态
 * 快捷创建统一走同一弹窗（名称+描述）。
 */

import { ref, reactive, computed, nextTick, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  ArrowDown,
  Check,
  Document,
  Edit,
  Setting,
  FolderOpened,
  FolderAdd,
  Delete,
  Plus,
  Search,
} from '@element-plus/icons-vue'
import { knowledgeBaseApi } from '@/api/knowledge'
import { useSpaceStore } from '@/stores/space'
import { useSpaceAccess } from '@/composables/useSpaceAccess'
import { useUserStore } from '@/stores/user'
import type { KnowledgeBase, Space } from '@/api/types'
import type { FormInstance, FormRules } from 'element-plus'
import EmptyState from '@/components/common/EmptyState.vue'
import SpaceCreateDialog from '@/components/workbench/SpaceCreateDialog.vue'
import { avatarColor } from '@/components/workbench/avatar'

const route = useRoute()
const router = useRouter()
// 空间访问上下文：写按钮渲染唯一依据（UI=API 同源）
const { canEdit, canManage } = useSpaceAccess()
const spaceStore = useSpaceStore()
const userStore = useUserStore()

const spaceId = computed(() => Number(route.params.id))

/** 切换器头像/标题取当前空间名（spaces 未加载时兜底空串，显示占位符「·」） */
const currentSpaceName = computed(
  () => spaceStore.spaces.find((sp) => sp.id === spaceId.value)?.name || '',
)

/** 页头左上角切换空间：replace 到目标空间 KB 列表（router-view key 含 :id，本页自动重挂载重拉） */
function onSpaceChange(id: number) {
  if (!Number.isFinite(id) || id === spaceId.value) return
  router.replace(`/home/spaces/${id}/knowledge-bases`)
}

// ===== 空间切换器下拉（命令面板式：面板内搜索 + 最近使用 + 全部空间 + 新建空间） =====
const pickerVisible = ref(false)
const createVisible = ref(false)
/** 新建空间成功：关选择器并直达新空间的 KB 列表 */
function onSpaceCreated(space: Space) {
  pickerVisible.value = false
  router.replace(`/home/spaces/${space.id}/knowledge-bases`)
}
const spKeyword = ref('')
const spSearchRef = ref<HTMLInputElement | null>(null)

/** 最近使用：localStorage 登记册映射到可访问空间（排除已不可达的），至多 5 个 */
const recentSpaces = computed<Space[]>(() => {
  const uid = userStore.getUserIdFromToken()
  const ids = uid != null ? spaceStore.recentSpaceIds(5) : []
  return ids
    .map((id) => spaceStore.spaces.find((s) => s.id === id))
    .filter((s): s is Space => !!s)
})

const filteredSpaces = computed<Space[]>(() => {
  const kw = spKeyword.value.trim().toLowerCase()
  if (!kw) return spaceStore.spaces
  return spaceStore.spaces.filter((sp) => sp.name.toLowerCase().includes(kw))
})

/** 公开空间目录：非成员可进入的公开空间（与 workbench 切换器同一数据源） */
const filteredPublicSpaces = computed<Space[]>(() => {
  const kw = spKeyword.value.trim().toLowerCase()
  const list = spaceStore.publicSpaces
  if (!kw) return list
  return list.filter((sp) => sp.name.toLowerCase().includes(kw))
})

function pickSpace(id: number | null | undefined) {
  if (id == null) return
  pickerVisible.value = false
  onSpaceChange(id)
}

// 每次打开重置关键词并聚焦搜索框；esc 由面板容器拦截关闭
watch(pickerVisible, (open) => {
  if (open) {
    spKeyword.value = ''
    // 打开目录时刷新公开空间列表（失败静默，不影响主体面板）
    void spaceStore.fetchPublicSpaces().catch(() => {})
    void nextTick(() => {
      spSearchRef.value?.focus()
      // 当前项滚入视口（当前项可能排在列表下方，✓ 标记不可见等于没有）
      document.querySelector('.sp-panel .sp-item.is-current')?.scrollIntoView({ block: 'center' })
    })
  }
})

/** 空间下拉选项的可见性文案（0-私有 1-团队 2-公开） */
function visibilityText(v?: number): string {
  if (v === undefined) return '未知'
  return ({ 0: '私有', 1: '团队', 2: '公开' } as Record<number, string>)[v] || '未知'
}

const loading = ref(false)
const submitLoading = ref(false)
const dialogVisible = ref(false)
const editKbId = ref<number | null>(null)
const formRef = ref<FormInstance>()
const knowledgeBases = ref<KnowledgeBase[]>([])
const loadFailed = ref(false)

// 筛选：''=全部 / 1=活跃 / 2=已归档（与统计卡点击联动）
type StatusFilter = '' | 1 | 2
const statusFilter = ref<StatusFilter>('')
const searchKeyword = ref('')

function setStatusFilter(next: StatusFilter) {
  statusFilter.value = statusFilter.value === next ? '' : next
}

function clearFilters() {
  statusFilter.value = ''
  searchKeyword.value = ''
}

const activeCount = computed(() => knowledgeBases.value.filter((kb) => kb.status === 1).length)
const archivedCount = computed(() => knowledgeBases.value.filter((kb) => kb.status !== 1).length)
const totalDocuments = computed(() =>
  knowledgeBases.value.reduce((sum, kb) => sum + Number(kb.stats?.document_count ?? 0), 0),
)

/**
 * 卡片概览把后端六个状态桶压成三类：失败（要重试）/ 处理中（排队与运行中，系统自动消费）/
 * 待处理（从未触发解析与已取消，需用户手动触发）。
 * 后端 stats 数值可能为字符串（"0" 是 truthy），须 Number 归一后再判零。
 */
function kbBuckets(kb: KnowledgeBase): { failed: number; active: number; idle: number } {
  const n = (v: unknown): number => Number(v ?? 0) || 0
  const s = kb.stats
  return {
    failed: n(s?.failed_documents),
    active: n(s?.processing_documents) + n(s?.pending_documents),
    idle: n(s?.unprocessed_documents) + n(s?.cancelled_documents),
  }
}

// 搜索 + 状态筛选后的列表
const filteredKBs = computed(() => {
  let list = knowledgeBases.value
  if (searchKeyword.value) {
    const keyword = searchKeyword.value.toLowerCase()
    list = list.filter(
      (kb) =>
        kb.name.toLowerCase().includes(keyword) ||
        (kb.config?.description || '').toLowerCase().includes(keyword),
    )
  }
  if (statusFilter.value !== '') {
    list = list.filter((kb) => kb.status === statusFilter.value)
  }
  return list
})

const formData = reactive({
  name: '',
  description: '',
})

const formRules: FormRules = {
  name: [
    { required: true, message: '请输入知识库名称', trigger: 'blur' },
    { min: 1, max: 100, message: '名称长度 1-100 字符', trigger: 'blur' },
  ],
}

// === 跳转配置向导页 ===

function goConfig(kb: KnowledgeBase) {
  router.push({ name: 'KbConfig', params: { id: spaceId.value, kbId: kb.id } })
}

// === 知识库列表 ===

/** 加载空间下知识库列表（含文档数统计与归档状态）。 */
async function fetchKnowledgeBases() {
  loading.value = true
  loadFailed.value = false
  try {
    const data = await knowledgeBaseApi.getKnowledgeBases(spaceId.value)
    knowledgeBases.value = data.items || []
  } catch {
    // 失败与「确实没有」区分展示：空态引导创建，失败态给重试
    loadFailed.value = true
  } finally {
    loading.value = false
  }
}

// === 新建/编辑（统一弹窗：空态快捷创建与页头新建共用） ===

function showCreateDialog() {
  editKbId.value = null
  formData.name = ''
  formData.description = ''
  dialogVisible.value = true
}

function showEditDialog(kb: KnowledgeBase) {
  editKbId.value = kb.id
  formData.name = kb.name
  formData.description = kb.config?.description || ''
  dialogVisible.value = true
}

/** 新建或保存编辑：描述空串也显式提交，避免 config 缺失导致清空操作静默失效。 */
async function handleSubmit() {
  if (!formRef.value) return

  await formRef.value.validate(async (valid) => {
    if (!valid) return

    submitLoading.value = true
    try {
      if (editKbId.value) {
        await knowledgeBaseApi.updateKnowledgeBase(spaceId.value, editKbId.value, {
          name: formData.name,
          // 描述为空也要显式传 ""，否则 config 整个不发送，清空操作静默失效
          config: { description: formData.description },
        })
        ElMessage.success('知识库更新成功')
      } else {
        await knowledgeBaseApi.createKnowledgeBase(spaceId.value, {
          name: formData.name.trim(),
          config: { description: formData.description },
        })
        ElMessage.success('知识库创建成功')
      }
      // 写操作影响侧栏 KB 登记册（新建/改名直接可见），失效缓存触发重拉
      spaceStore.invalidateCurrentSpaceKbs()
      dialogVisible.value = false
      fetchKnowledgeBases()
    } catch {
      // 请求失败已由拦截器统一提示（唯一 toast 点）
    } finally {
      submitLoading.value = false
    }
  })
}

// === 归档/激活 ===

async function handleArchive(kb: KnowledgeBase) {
  try {
    await ElMessageBox.confirm(`确定要归档知识库 "${kb.name}" 吗？`, '提示', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning',
    })
    await knowledgeBaseApi.updateKnowledgeBase(spaceId.value, kb.id, { status: 2 })
    // 归档库退出登记册（status=1 过滤），失效缓存让侧栏立即移除
    spaceStore.invalidateCurrentSpaceKbs()
    ElMessage.success('知识库已归档')
    fetchKnowledgeBases()
  } catch {
    // 取消或请求失败：请求类错误已由拦截器统一提示
  }
}

async function handleUnarchive(kb: KnowledgeBase) {
  try {
    await knowledgeBaseApi.updateKnowledgeBase(spaceId.value, kb.id, { status: 1 })
    // 激活库重新入登记册，失效缓存让侧栏立即出现
    spaceStore.invalidateCurrentSpaceKbs()
    ElMessage.success('知识库已激活')
    fetchKnowledgeBases()
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
  }
}

// === 单个删除 ===

async function handleDeleteSingle(kb: KnowledgeBase) {
  try {
    await ElMessageBox.confirm(
      `确定要删除知识库「${kb.name}」吗？此操作将删除该知识库下的所有文档，且不可恢复。`,
      '删除知识库',
      {
        confirmButtonText: '确定删除',
        cancelButtonText: '取消',
        type: 'error',
      },
    )
  } catch {
    return
  }

  try {
    await knowledgeBaseApi.deleteKnowledgeBase(spaceId.value, kb.id)
    // 删除库退出登记册，失效缓存让侧栏立即移除（否则缓存守卫永不重拉）
    spaceStore.invalidateCurrentSpaceKbs()
    ElMessage.success(`已删除知识库「${kb.name}」`)
    fetchKnowledgeBases()
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
  }
}

function goToDocuments(kbId: number) {
  router.push(`/home/spaces/${spaceId.value}/knowledge-bases/${kbId}/documents`)
}

onMounted(() => {
  fetchKnowledgeBases()
  // 空间下拉数据源兜底：正常由 DomainSubnav 预取，深链直进时此处补拉
  if (!spaceStore.spaces.length) {
    void spaceStore.fetchSpaces().catch(() => {
      // 失败时下拉仅显示当前空间
    })
  }
  // 侧栏 KB 登记册的「新建知识库」入口经 ?create=1 触发本页弹窗
  if (route.query.create === '1') {
    showCreateDialog()
  }
})

// 同页 push（已在 KB 列表页时侧栏入口改 query）不重挂载组件，onMounted 不会
// 再触发——必须 watch query 变化才能响应；消费后清掉 create 防止刷新重复弹窗
watch(
  () => route.query.create,
  (v) => {
    if (v === '1') {
      showCreateDialog()
      void router.replace({ query: { ...route.query, create: undefined } })
    }
  },
)
</script>

<style scoped>
.knowledge-base-view {
  /* flex column 容器内 margin:auto 会吞掉 stretch 致整页退化 fit-content 宽（实测坑），显式撑满 */
  width: 100%;
}

/* ===== 页头（与用户管理/角色管理同款） ===== */
.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: var(--space-4);
  flex-wrap: wrap;
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-xl);
  padding: var(--space-5) var(--space-6);
  margin-bottom: var(--space-4);
}

/* 切换器 + 空间设置同行；设置入口为 28px 幽灵钮 */
.switch-row {
  display: flex;
  align-items: center;
  gap: var(--space-1);
  min-width: 0;
}

.sw-cfg {
  flex: none;
  width: 28px;
  height: 28px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: none;
  background: none;
  border-radius: var(--radius-md);
  color: var(--color-text-faint);
  cursor: pointer;
  transition: color var(--transition-fast), background var(--transition-fast);
}

.sw-cfg:hover {
  color: var(--color-primary);
  background: var(--color-primary-muted);
}

/* 左上角空间切换器：主标题级（工作区切换器范式），无框、悬浮显底、头像+大字+caret */
.ph-main {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
  min-width: 0;
}

/* 自绘切换器 trigger：头像 + 20px 加粗空间名 + caret，无框悬浮显底 */
.space-switch-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 220px;
  max-width: 100%;
  min-height: 40px;
  padding: 4px 10px 4px 6px;
  border: none;
  background: transparent;
  border-radius: var(--radius-lg);
  cursor: pointer;
  text-align: left;
  margin-left: -6px; /* 视觉对齐下方文本（抵消内边距） */
  transition: background var(--transition-fast);
}

.space-switch-trigger:hover {
  background: var(--color-bg-hover);
}

.sw-name {
  flex: 1;
  min-width: 0;
  font-size: 20px;
  font-weight: var(--weight-bold);
  color: var(--color-text);
  font-family: var(--font-display);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sw-caret {
  flex: none;
  font-size: 14px;
  color: var(--color-text-faint);
}

/* 命令面板式下拉本体（el-popover 内，宽度 360 由 popper prop 定） */
.sp-actions {
  display: flex;
  padding: 2px 6px 6px;
}

.sp-action {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: inherit;
  font-size: var(--text-sm);
  cursor: pointer;
}

.sp-action:hover {
  background: rgba(255, 255, 255, 0.08);
}

.sp-panel {
  max-height: 380px;
  overflow-y: auto;
  margin: -8px -12px;
  padding-bottom: 8px; /* 滚动底缘防半行裁切 */
}

.sp-search {
  display: flex;
  align-items: center;
  gap: 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: 7px 10px;
  margin: 6px 8px;
  color: var(--color-text-faint);
}

.sp-search input {
  flex: 1;
  border: none;
  outline: none;
  background: none;
  font-size: 13px;
  color: var(--color-text);
}

.sp-group-title {
  margin: 6px 12px 2px;
  font-size: 11px;
  color: var(--color-text-faint);
}

.sp-item {
  display: flex;
  align-items: center;
  width: calc(100% - 16px);
  margin: 0 8px;
  padding: 6px 8px;
  border: none;
  background: none;
  border-radius: var(--radius-md);
  cursor: pointer;
  text-align: left;
  transition: background var(--transition-fast);
}

.sp-item:hover {
  background: var(--color-bg-hover);
}

.sp-item.is-current {
  background: var(--color-primary-muted);
}

.sp-check {
  flex: none;
  color: var(--color-primary);
}

.sp-empty {
  padding: 14px 12px 10px;
  font-size: 12.5px;
  color: var(--color-text-secondary);
  text-align: center;
}

.sw-av {
  flex: none;
  width: 28px;
  height: 28px;
  border-radius: var(--radius-md);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  /* avatarColor 是全站灰阶色板（Neutral Minimal），必须配深字，白字会隐形 */
  color: var(--color-text-secondary);
  font-size: 13px;
  font-weight: var(--weight-semibold);
}

/* 小节标签 + 描述合并为一行，让位给切换器 */
.ph-line {
  display: flex;
  align-items: baseline;
  gap: var(--space-3);
  flex-wrap: wrap;
  padding-left: 6px;
}

/* el-option 内容随 popper 传送至 body，但 slot 编译自本组件、携带 scoped 属性，scoped 可命中 */
.sp-opt {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.sp-opt-av {
  flex: none;
  width: 24px;
  height: 24px;
  border-radius: 6px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  /* 同 sw-av：灰阶底配深字 */
  color: var(--color-text-secondary);
  font-size: 12px;
  font-weight: 600;
}

.sp-opt-nm {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sp-opt-vis {
  flex: none;
  font-size: 11.5px;
  color: var(--color-text-faint);
}

.page-header .ph-title {
  margin: 0;
  font-size: 12px;
  font-weight: var(--weight-semibold);
  letter-spacing: 0.12em;
  color: var(--color-text-faint);
}

.page-header .desc {
  color: var(--color-text-muted);
  font-size: var(--text-sm);
  margin: 0;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex-shrink: 0;
}

/* 页头内联搜索：与操作钮同高一行，窄屏随 flex-wrap 折行 */
.header-search {
  width: 240px;
  max-width: 100%;
}

/* ===== 统计卡条 ===== */
.stat-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--space-3);
  margin-bottom: var(--space-4);
}

.stat-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--space-1);
  padding: var(--space-4);
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  cursor: pointer;
  transition:
    border-color var(--transition-fast),
    box-shadow var(--transition-fast);
}

.stat-card:hover {
  border-color: var(--color-border-focus);
  background: var(--color-bg-hover);
}

.stat-card.is-active {
  border-color: var(--color-border-focus);
  box-shadow: var(--shadow-sm);
}

/* 纯展示卡不做选中描边 */
.stat-card.is-static {
  cursor: default;
}

.stat-value {
  font-size: var(--text-2xl);
  font-weight: var(--weight-bold);
  color: var(--color-text);
  font-variant-numeric: tabular-nums;
  line-height: 1.1;
}

.stat-label {
  font-size: var(--text-xs);
  color: var(--color-text-muted);
}

/* ===== 列表区 ===== */
.section-card {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-xl);
  padding: var(--space-5) var(--space-6);
}

.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--space-3);
  flex-wrap: wrap;
  margin-bottom: var(--space-4);
}

.toolbar-meta {
  font-size: var(--text-sm);
  color: var(--color-text-muted);
  font-variant-numeric: tabular-nums;
}

/* ===== 知识库卡片网格 ===== */
.kb-grid {
  display: grid;
  /* 下限 280px：一行可容 4 卡（1512 视口内容区 ~1140px）；横卡（头像+双行文本+
     hover 操作）低于此宽度会挤压换行；上限用卡片自身 max-width 收，不用轨道 max
     （auto-repeat 按 max 计数轨道，实测坑）。auto-fit（非 fill）：卡少时空轨
     折叠、现有卡摊满整行，不留右侧空白 */
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: var(--space-3);
  min-height: 120px;
}

/* 空状态需横跨所有列，否则只占一个单元格、图标视觉偏左不居中 */
.kb-grid > :deep(.empty-state) {
  grid-column: 1 / -1;
}

/* 矮视口下空态按钮落在内滚折叠线下（评审 P3-1）：压缩空态垂直留白，
   常见笔记本视口一屏可见操作按钮（仅本页网格内收，不动全站组件） */
.kb-grid > :deep(.empty-state) {
  padding: var(--space-3) 0;
}

.kb-grid > :deep(.empty-illustration) {
  margin-bottom: var(--space-2);
  opacity: 0.8;
}

.kb-grid > :deep(.empty-headline) {
  margin-bottom: var(--space-1);
}

.kb-grid > :deep(.empty-actions) {
  margin-top: var(--space-3);
}

/* 紧凑横卡：左头像 + 右内容列；hover 只提边框不上浮（扁平原则）；
   高度由内容决定（标题+描述+元信息三行 ~60px），不被网格行拉伸 */
.kb-card {
  position: relative;
  display: flex;
  gap: var(--space-3);
  max-width: 560px;
  padding: var(--space-3) var(--space-4);
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-lg);
  cursor: pointer;
  transition: border-color var(--transition-fast);
}

.kb-card:hover {
  border-color: var(--color-border-focus);
}

/* 归档库：整体降存在感（头像与文字降透明度），区别于活跃库 */
.kb-card.is-archived .kb-avatar,
.kb-card.is-archived .kb-name {
  opacity: 0.55;
}

/* 首字头像：中性灰底（紧凑卡用 36px） */
.kb-avatar {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 36px;
  border-radius: var(--radius-md);
  background: var(--color-bg-hover);
  color: var(--color-text-secondary);
  font-family: var(--font-display);
  font-size: 15px;
  font-weight: var(--weight-semibold);
  flex-shrink: 0;
  user-select: none;
}

.kb-card-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.kb-title-row {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
}

.kb-name {
  margin: 0;
  font-size: var(--text-md);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kb-archived-tag {
  flex-shrink: 0;
  font-size: 11px;
  color: var(--color-text-muted);
  background: var(--color-bg-hover);
  padding: 1px 8px;
  border-radius: var(--radius-full);
}

.kb-desc {
  margin: 0;
  font-size: var(--text-xs);
  color: var(--color-text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 1;
  -webkit-box-orient: vertical;
  line-height: var(--leading-normal);
}

.kb-meta-row {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  margin-top: 2px;
}

.meta-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: var(--text-xs);
  color: var(--color-text-muted);
  font-variant-numeric: tabular-nums;
}

/* 状态桶文字：语义色不上底色（克制）；待处理沿用 .meta-item 的 muted 色 */
.meta-warn {
  color: var(--color-warning);
}

.meta-danger {
  color: var(--color-danger);
}

/* hover 操作：右上角浮层；紧凑卡（~92px 高）无头部余量，绝对定位必压标题行，
   改挂右下角与元信息行同排（meta 行 18px 高，28px 操作行垂直溢出由卡 padding 吸收） */
.kb-actions {
  position: absolute;
  bottom: 4px;
  right: var(--space-2);
  display: flex;
  align-items: center;
  /* 常驻可见（编辑=改名/描述是高频管理动作，隐藏式 hover 在触屏上不可达）；
     悬停卡片时升到全不透明作强调 */
  opacity: 0.55;
  transition: opacity var(--transition-base);
}

.kb-card:hover .kb-actions {
  opacity: 1;
}

/* 删除按钮：hover 才显danger色，平时跟随中性 */
.danger-btn:hover {
  color: var(--color-danger);
}

/* 窄屏：统计卡 4→2 列，网格降单列下限 */
@media (max-width: 960px) {
  .stat-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 560px) {
  .section-card {
    padding: var(--space-4);
  }

  .kb-grid {
    grid-template-columns: 1fr;
  }

  /* 窄屏：绝对定位的右上操作会叠印在标题上（评审 P2-1 实测），改为卡片底部
     常显操作行——wrap 换行占独立文档流位置，头像/正文保持并排不重叠 */
  .kb-card {
    flex-wrap: wrap;
  }

  .kb-actions {
    position: static;
    width: 100%;
    opacity: 1;
    margin: 0 calc(-1 * var(--space-4)) calc(-1 * var(--space-4));
    padding: var(--space-2) var(--space-4);
    padding-left: calc(var(--space-4) + 40px + var(--space-3));
    border-top: 1px solid var(--color-border-light);
  }
}
</style>
