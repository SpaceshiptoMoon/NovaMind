<template>
  <aside class="provider-sidebar">
    <el-input
      v-model="filter"
      placeholder="搜索厂商"
      clearable
      size="default"
      :prefix-icon="Search"
    />
    <div class="sidebar-list" role="listbox">
      <!-- 已配置厂商（绿点）：搜索时与匹配的未配置厂商一起平铺 -->
      <button
        v-for="p in visibleConfigured"
        :key="p.provider"
        type="button"
        class="provider-row"
        :class="{ 'is-active': selected === p.provider }"
        role="option"
        :aria-selected="selected === p.provider"
        @click="emit('select', p.provider)"
      >
        <span class="provider-avatar">{{ avatarLetter(p.label) }}</span>
        <span class="provider-name">{{ p.label }}</span>
        <span class="green-dot" title="已配置实例" />
        <span class="provider-count">{{ p.instance_count }}</span>
      </button>

      <!-- 未配置厂商：默认折叠进「更多厂商」；搜索时平铺参与结果 -->
      <template v-if="visibleOthers.length > 0">
        <button
          v-if="!searching"
          type="button"
          class="group-toggle"
          :aria-expanded="othersExpanded"
          @click="othersExpanded = !othersExpanded"
        >
          <span class="group-label">更多厂商</span>
          <span class="group-count">{{ visibleOthers.length }}</span>
          <el-icon class="chevron" :class="{ 'is-expanded': othersExpanded }"><ArrowDown /></el-icon>
        </button>
        <template v-if="searching || othersExpanded">
          <button
            v-for="p in visibleOthers"
            :key="p.provider"
            type="button"
            class="provider-row"
            :class="{ 'is-active': selected === p.provider }"
            role="option"
            :aria-selected="selected === p.provider"
            @click="emit('select', p.provider)"
          >
            <span class="provider-avatar">{{ avatarLetter(p.label) }}</span>
            <span class="provider-name">{{ p.label }}</span>
          </button>
        </template>
      </template>

      <!-- 经典配置兜底分组：仅存量回填跳过的内联凭据行存在时显示 -->
      <button
        v-if="legacyCount > 0"
        type="button"
        class="provider-row legacy-row"
        :class="{ 'is-active': selected === LEGACY_PROVIDER_KEY }"
        @click="emit('select', LEGACY_PROVIDER_KEY)"
      >
        <span class="provider-avatar legacy-avatar">⌗</span>
        <span class="provider-name">经典配置</span>
        <span class="provider-count">{{ legacyCount }}</span>
      </button>

      <div v-if="visibleConfigured.length === 0 && visibleOthers.length === 0 && legacyCount === 0" class="sidebar-empty">
        无匹配厂商
      </div>
    </div>
  </aside>
</template>

<script setup lang="ts">
/**
 * 模型管理页厂商侧栏（ragflow 同款左列表）：已配置厂商排前，未配置折叠进
 * 「更多厂商」分组减少噪音；搜索时全量平铺匹配结果。
 *
 * 经典配置（回填后仍内联持凭据的存量行）以兜底分组钉在列表尾部，
 * 仅在 legacyCount > 0 时出现；选中经 select 事件上抛（厂商键或 LEGACY_PROVIDER_KEY）。
 */
import { ref, computed } from 'vue'
import { Search, ArrowDown } from '@element-plus/icons-vue'
import type { ModelProviderInfo } from '@/api/types'
import { LEGACY_PROVIDER_KEY } from './modelDisplay'

const props = defineProps<{
  providers: ModelProviderInfo[]
  /** 当前选中：厂商键或 LEGACY_PROVIDER_KEY */
  selected: string | null
  /** 经典配置内联行数量 */
  legacyCount: number
}>()

const emit = defineEmits<{
  select: [provider: string | null]
}>()

const filter = ref('')
const othersExpanded = ref(false)

const searching = computed(() => filter.value.trim() !== '')

/** 名称大小写不敏感过滤（label 与目录键都参与匹配）。 */
function matches(p: ModelProviderInfo, kw: string): boolean {
  return p.label.toLowerCase().includes(kw) || p.provider.toLowerCase().includes(kw)
}

/** 已配置厂商（组内保持目录声明顺序）。 */
const visibleConfigured = computed(() => {
  const kw = filter.value.trim().toLowerCase()
  const list = props.providers.filter((p) => p.has_instance)
  return kw ? list.filter((p) => matches(p, kw)) : list
})

/** 未配置厂商（默认折叠，搜索时平铺）。 */
const visibleOthers = computed(() => {
  const kw = filter.value.trim().toLowerCase()
  const list = props.providers.filter((p) => !p.has_instance)
  return kw ? list.filter((p) => matches(p, kw)) : list
})

function avatarLetter(label: string): string {
  return (label.trim()[0] || '?').toUpperCase()
}
</script>

<style scoped>
.provider-sidebar {
  width: 260px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

.sidebar-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  overflow-y: auto;
  max-height: 560px;
}

.provider-row,
.group-toggle {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  width: 100%;
  padding: var(--space-2) var(--space-3);
  border: 1px solid transparent;
  border-radius: var(--radius-lg);
  background: transparent;
  cursor: pointer;
  text-align: left;
  transition: background var(--transition-fast);
}

.provider-row:hover {
  background: var(--color-bg-card);
}

.provider-row.is-active {
  background: var(--color-bg-card);
  border-color: var(--color-primary);
}

.provider-avatar {
  width: 28px;
  height: 28px;
  border-radius: var(--radius-md);
  background: var(--color-bg-card, #f4f5f7);
  border: 1px solid var(--color-border);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  font-weight: var(--weight-semibold);
  color: var(--color-text-secondary);
  flex-shrink: 0;
}

.provider-avatar.legacy-avatar {
  color: var(--color-text-faint);
}

.provider-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--text-sm);
  color: var(--color-text);
}

.green-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--color-success, #67c23a);
  flex-shrink: 0;
}

.provider-count {
  font-size: 12px;
  color: var(--color-text-faint);
  font-variant-numeric: tabular-nums;
}

/* ===== 「更多厂商」折叠分组 ===== */
.group-toggle {
  color: var(--color-text-muted);
}

.group-toggle:hover {
  background: var(--color-bg-card);
}

.group-label {
  flex: 1;
  min-width: 0;
  font-size: 12px;
  color: var(--color-text-faint);
}

.group-count {
  font-size: 12px;
  color: var(--color-text-faint);
  font-variant-numeric: tabular-nums;
}

.chevron {
  color: var(--color-text-faint);
  font-size: 12px;
  transition: transform var(--transition-fast);
}

.chevron.is-expanded {
  transform: rotate(180deg);
}

.legacy-row .provider-name {
  color: var(--color-text-muted);
}

.sidebar-empty {
  padding: var(--space-4);
  text-align: center;
  color: var(--color-text-faint);
  font-size: var(--text-sm);
}
</style>
