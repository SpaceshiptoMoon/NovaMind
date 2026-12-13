<template>
  <!-- 空间 › 知识库 两段式级联 chip：唯一上下文选择器（选库 → 干活） -->
  <div class="kb-cascade">
    <el-popover
      v-model:visible="panelVisible"
      placement="bottom-start"
      :width="480"
      :show-arrow="false"
      popper-class="cascade-popper"
      trigger="click"
    >
      <template #reference>
        <button type="button" class="cascade-chip" :title="chipTitle">
          <span class="chip-avatar" :style="{ background: avatarColor(space?.name || '') }">{{
            space?.name.charAt(0) || '—'
          }}</span>
          <span class="chip-space">{{ space?.name || '选择空间' }}</span>
          <template v-if="currentKb">
            <span class="chip-sep">›</span>
            <span class="chip-kb">{{ currentKb.name }}</span>
          </template>
          <el-icon :size="12" class="chip-chevron"><ArrowDown /></el-icon>
        </button>
      </template>

      <div class="cascade-panel">
        <!-- 左列：空间 -->
        <div class="cas-col">
          <div class="cas-search">
            <el-input v-model="spaceSearch" size="small" placeholder="搜索空间" clearable :prefix-icon="Search" />
          </div>
          <div class="cas-list">
            <button
              v-for="s in filteredSpaces"
              :key="s.id"
              type="button"
              class="cas-row"
              :class="{ 'is-picked': s.id === pickedSpaceId, current: s.id === currentSpace?.id }"
              :title="s.name"
              @click="pickSpace(s.id)"
            >
              <span class="row-avatar" :style="{ background: avatarColor(s.name) }">{{ s.name.charAt(0) }}</span>
              <span class="row-name">{{ s.name }}</span>
              <span v-if="s.id === currentSpace?.id" class="row-mark">当前</span>
              <span
                class="row-cfg"
                title="空间设置"
                @click.stop="openSpaceSettings(s)"
              >⚙</span>
            </button>
            <div v-if="filteredSpaces.length === 0" class="cas-empty">没有匹配的空间</div>
          </div>
          <div class="cas-foot">
            <button type="button" class="foot-link" @click="openCreate">
              <el-icon :size="12"><Plus /></el-icon>新建空间
            </button>
          </div>
        </div>
        <!-- 右列：所选空间的知识库 -->
        <div class="cas-col">
          <div class="cas-h">{{ pickedSpaceName }} · 知识库</div>
          <div class="cas-list">
            <div v-if="kbLoading" class="cas-empty">加载中…</div>
            <template v-else>
              <button
                v-for="kb in pickedKbs"
                :key="kb.id"
                type="button"
                class="cas-row"
                :class="{ current: kb.id === currentKbId }"
                :title="kb.name"
                @click="pickKb(kb)"
              >
                <span class="dot" :class="kb.status === 1 ? 'dot-ok' : 'dot-err'" />
                <span class="row-name">{{ kb.name }}</span>
                <span class="cnt">{{ kb.document_count }} 文档</span>
                <span
                  class="row-cfg"
                  title="解析配置"
                  @click.stop="openKbConfig(kb)"
                >⚙</span>
              </button>
              <div v-if="pickedKbs.length === 0" class="cas-empty">该空间暂无知识库</div>
            </template>
          </div>
          <div class="cas-foot">
            <span class="foot-hint">选中知识库后，知识库 / 检索 / 知识运营均作用于它</span>
          </div>
        </div>
      </div>
    </el-popover>

    <SpaceCreateDialog v-model:visible="createVisible" />
  </div>
</template>

<script setup lang="ts">
/**
 * 空间 › 知识库 两段式级联选择器（顶栏唯一上下文选择器）。
 *
 * 交互模型（F 方向定稿）：先选定知识库，顶栏的知识库/检索/知识运营三个跳转
 * 直接作用于它。左列空间（搜索/新建），右列所选空间的 KB 列表（状态点 + 文档
 * 数）；点 KB 即切上下文并跳转其文档列表。选空间只刷新右列，面板保持打开。
 */
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowDown, Plus, Search } from '@element-plus/icons-vue'
import { useSpaceStore } from '@/stores/space'
import { knowledgeBaseApi } from '@/api/knowledge'
import type { KnowledgeBase, Space } from '@/api/types'
import { avatarColor } from './avatar'
import SpaceCreateDialog from './SpaceCreateDialog.vue'

const route = useRoute()
const router = useRouter()
const spaceStore = useSpaceStore()

const panelVisible = ref(false)
const spaceSearch = ref('')
const createVisible = ref(false)

/** 面板内挑中的空间（默认当前空间）；右列展示它的 KB 列表 */
const pickedSpaceId = ref<number | null>(null)
const pickedKbs = ref<KnowledgeBase[]>([])
const kbLoading = ref(false)

const space = computed(() => spaceStore.currentSpace)
const currentKb = computed(() => spaceStore.currentSpaceKbs.find((k) => k.id === currentKbId.value) || null)

/** 当前 KB id：路由 :kbId 优先，无路由参数（列表页/其它域）时取登记册第一个 */
const currentKbId = computed(() => {
  const raw = route.params.kbId
  const first = Array.isArray(raw) ? raw[0] : raw
  const id = first == null ? NaN : Number(first)
  if (Number.isFinite(id) && id > 0) return id
  return spaceStore.currentSpaceKbs[0]?.id ?? null
})
const currentSpaceId = computed(() => space.value?.id ?? null)

const chipTitle = computed(() =>
  currentKb.value ? `${space.value?.name || ''} › ${currentKb.value.name}` : (space.value?.name || '选择空间'),
)

const filteredSpaces = computed(() => {
  const kw = spaceSearch.value.trim().toLowerCase()
  const list = [...spaceStore.spaces].sort((a, b) => a.name.localeCompare(b.name, 'zh'))
  if (!kw) return list
  return list.filter((sp) => sp.name.toLowerCase().includes(kw))
})

const pickedSpaceName = computed(
  () => spaceStore.spaces.find((s) => s.id === pickedSpaceId.value)?.name || '',
)

/** 打开面板时确保空间与当前空间 KB 已加载 */
watch(panelVisible, async (open) => {
  if (!open) return
  if (!spaceStore.spaces.length) {
    try {
      await spaceStore.fetchSpaces()
    } catch {
      return
    }
  }
  const target = space.value?.id ?? spaceStore.spaces[0]?.id ?? null
  if (target != null) await pickSpace(target, { silent: true })
})

async function loadKbs(spaceId: number) {
  kbLoading.value = true
  try {
    pickedKbs.value = await knowledgeBaseApi.getKnowledgeBases(spaceId, { status: 1 }).then((d) => d.items || [])
  } catch {
    pickedKbs.value = []
  } finally {
    kbLoading.value = false
  }
}

/** 左列点空间：仅刷新右列 KB 列表，面板保持打开 */
async function pickSpace(spaceId: number, { silent = false } = {}) {
  pickedSpaceId.value = spaceId
  await loadKbs(spaceId)
  void silent
}

/** 右列点 KB：切换上下文并跳转其文档列表（fetchSpace/fetchCurrentSpaceKbs 由路由 watch 链接管） */
function pickKb(kb: KnowledgeBase) {
  panelVisible.value = false
  const sid = pickedSpaceId.value ?? space.value?.id
  if (sid == null || kb.id === currentKbId.value) return
  void router.push(`/home/spaces/${sid}/knowledge-bases/${kb.id}/documents`)
}

function openCreate() {
  panelVisible.value = false
  createVisible.value = true
}

/** 重新配置入口：KB 解析配置 / 空间设置（面板内直达，不改变当前选择） */
function openKbConfig(kb: KnowledgeBase) {
  panelVisible.value = false
  const sid = pickedSpaceId.value ?? space.value?.id
  if (sid == null) return
  void router.push(`/home/spaces/${sid}/knowledge-bases/${kb.id}/config`)
}

function openSpaceSettings(s: Space) {
  panelVisible.value = false
  void router.push(`/home/spaces/${s.id}/settings`)
}
</script>

<style scoped>
.kb-cascade {
  position: relative;
  display: inline-flex;
}
.cascade-chip {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  border: 1px solid var(--color-border);
  background: var(--color-bg-card);
  border-radius: var(--radius-md, 8px);
  padding: 4px 12px;
  font-size: 13px;
  color: var(--color-text);
  cursor: pointer;
  transition: border-color var(--transition-fast), box-shadow var(--transition-base);
  max-width: 360px;
}
.cascade-chip:hover {
  border-color: var(--color-primary);
}
.chip-avatar {
  width: 18px;
  height: 18px;
  border-radius: 5px;
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  display: flex;
  align-items: center;
  justify-content: center;
  flex: none;
}
.chip-space {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.chip-sep {
  color: var(--color-text-faint);
}
.chip-kb {
  color: var(--color-primary);
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.chip-chevron {
  color: var(--color-text-faint);
  flex: none;
}
.cascade-panel {
  display: flex;
  width: 100%;
  min-height: 240px;
}
.cas-col {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.cas-col + .cas-col {
  border-left: 1px solid var(--color-border-light);
}
.cas-search {
  padding: 4px 8px 8px;
}
.cas-h {
  font-size: 11px;
  color: var(--color-text-faint);
  padding: 4px 10px 8px;
  letter-spacing: 0.4px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.cas-list {
  flex: 1;
  overflow-y: auto;
  padding: 0 6px;
  max-height: 280px;
}
.cas-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  border: none;
  background: none;
  padding: 6px 9px;
  border-radius: 8px;
  font-size: 13px;
  color: var(--color-text);
  cursor: pointer;
  text-align: left;
  transition: background var(--transition-fast);
}
.cas-row:hover {
  background: var(--color-bg-hover);
}
.cas-row.is-picked {
  background: var(--color-primary-muted);
}
.cas-row.current {
  color: var(--color-primary);
  font-weight: 600;
}
.row-avatar {
  width: 18px;
  height: 18px;
  border-radius: 5px;
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  display: flex;
  align-items: center;
  justify-content: center;
  flex: none;
}
.row-name {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.row-mark {
  font-size: 11px;
  color: var(--color-primary);
}
.dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: none;
}
.dot-ok {
  background: var(--ok-color, #1a7f4b);
}
.dot-err {
  background: var(--err-color, #c2372f);
}
.cnt {
  font-size: 11px;
  color: var(--color-text-faint);
  font-variant-numeric: tabular-nums;
  flex: none;
}
.row-cfg {
  flex: none;
  font-size: 12px;
  color: var(--color-text-faint);
  border-radius: 6px;
  padding: 2px 5px;
  cursor: pointer;
  transition: color var(--transition-fast), background var(--transition-fast);
}
.row-cfg:hover {
  color: var(--color-primary);
  background: var(--color-primary-muted);
}
.cas-empty {
  padding: 10px;
  font-size: 12px;
  color: var(--color-text-faint);
  text-align: center;
}
.cas-foot {
  border-top: 1px solid var(--color-border-light);
  padding: 8px 10px;
}
.foot-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border: none;
  background: none;
  font-size: 12.5px;
  color: var(--color-primary);
  cursor: pointer;
  padding: 2px 4px;
  border-radius: 6px;
}
.foot-link:hover {
  background: var(--color-primary-muted);
}
.foot-hint {
  font-size: 11px;
  color: var(--color-text-faint);
  line-height: 1.5;
}
</style>

<style>
/* popper 挂 body（append-to-body 默认）：面板内列布局走全局类 */
.cascade-popper {
  padding: 0 !important;
  min-width: 460px !important;
}
.cascade-popper .cascade-panel {
  width: 100%;
}
</style>
