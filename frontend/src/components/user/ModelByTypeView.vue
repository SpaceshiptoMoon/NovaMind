<template>
  <div class="by-type-view">
    <!-- 类型分类切换：点胶囊切换对应页面 -->
    <div class="type-nav" role="tablist">
      <button
        v-for="t in MODEL_TYPE_ORDER"
        :key="t"
        type="button"
        role="tab"
        class="type-pill"
        :class="{ 'is-active': selectedType === t }"
        :aria-selected="selectedType === t"
        @click="selectedType = t"
      >
        {{ MODEL_TYPE_LABELS[t] }}
        <span class="pill-count">{{ boundCount(t) }}</span>
      </button>
    </div>

    <!-- 选中类型的页面：支持协议 → 绑定的模型配置 -->
    <section class="type-block">
      <div class="block-head">
        <div class="head-left">
          <h3>{{ MODEL_TYPE_LABELS[selectedType] }}</h3>
          <p class="block-hint">{{ MODEL_TYPE_HINTS[selectedType] }}</p>
          <div class="protocol-chips">
            <span class="chips-label">支持协议</span>
            <el-tag
              v-for="proto in supportedProtocols(selectedType)"
              :key="proto"
              size="small"
              effect="plain"
              class="proto-chip"
              >{{ proto }}</el-tag
            >
            <span v-if="supportedProtocols(selectedType).length === 0" class="no-protocol">
              目录中暂无厂商支持该类型
            </span>
          </div>
        </div>
        <el-button
          type="primary"
          size="small"
          :disabled="supportedProtocols(selectedType).length === 0"
          @click="emit('bind', selectedType)"
          >+ 绑定模型配置</el-button
        >
      </div>

      <div class="table-toolbar">
        <el-input
          v-model="searchKeyword"
          placeholder="搜索模型名 / Base URL"
          clearable
          :prefix-icon="Search"
          size="small"
          class="search-input"
        />
        <el-select
          v-model="protocolFilter"
          placeholder="全部协议"
          clearable
          size="small"
          class="protocol-filter"
        >
          <el-option v-for="p in protocolsInRows" :key="p" :label="p" :value="p" />
        </el-select>
        <span class="result-count">{{ filteredRows.length }} 个模型</span>
      </div>

      <el-table
        :data="filteredRows"
        size="small"
        class="rows-table"
        empty-text="无匹配模型（调整协议筛选或搜索词）"
      >
        <el-table-column prop="model" label="模型" min-width="200" show-overflow-tooltip>
          <template #default="{ row }: { row: ModelConfig }">
            <span class="mono-text">{{ row.model }}</span>
            <el-tag v-if="row.is_default" type="success" size="small" class="default-tag">默认</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="protocol" label="协议" width="130">
          <template #default="{ row }: { row: ModelConfig }">
            <el-tag size="small" effect="plain" class="proto-chip">{{ row.protocol }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="selectedType === 'embedding'" label="信息" min-width="90">
          <template #default="{ row }: { row: ModelConfig }">
            <span v-if="row.extra_config?.dimension != null" class="mono-text text-muted">
              dim={{ row.extra_config?.dimension }}
            </span>
            <span v-else class="text-muted">-</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="64" align="center">
          <template #default="{ row }: { row: ModelConfig }">
            <el-dropdown trigger="click" @command="(cmd: string) => handleRowCommand(cmd, row)">
              <el-button
                link
                type="primary"
                size="small"
                :icon="MoreFilled"
                :aria-label="`模型操作：${row.model}`"
              />
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="test">测试</el-dropdown-item>
                  <el-dropdown-item command="edit">编辑</el-dropdown-item>
                  <el-dropdown-item command="default" :disabled="row.is_default">设为默认</el-dropdown-item>
                  <el-dropdown-item command="delete" divided class="danger-item">删除</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
        </el-table-column>
        <template #empty>
          <span class="empty-rows">
            尚未绑定模型配置——点右上「+ 绑定模型配置」按协议注册
          </span>
        </template>
      </el-table>
    </section>
  </div>
</template>

<script setup lang="ts">
/**
 * 按数据类型聚合的主视图：顶部类型分类胶囊切换页面，单类型页内
 * 展示 支持协议 → 绑定的模型配置（跨实例聚合，含经典内联行）。
 * 「+ 绑定模型配置」打开向导并预选类型；行为全部上抛父层。
 */
import { computed, ref, watch } from 'vue'
import { MoreFilled, Search } from '@element-plus/icons-vue'
import type { ModelConfig, ModelType } from '@/api/types'
import { MODEL_TYPE_HINTS, MODEL_TYPE_LABELS, MODEL_TYPE_ORDER } from './modelDisplay'

const props = defineProps<{
  providers: { model_types: ModelType[]; type_protocols: Partial<Record<ModelType, string>>; protocol: string }[]
  /** 全部模型配置行（单表内联，每行自带 base_url/api_key） */
  configs: ModelConfig[]
}>()

const emit = defineEmits<{
  bind: [type: ModelType]
  test: [config: ModelConfig]
  edit: [config: ModelConfig]
  delete: [config: ModelConfig]
  'set-default': [config: ModelConfig]
}>()

const selectedType = ref<ModelType>('llm')
/** 协议筛选（切类型自动复位——不同类型的协议集合不同） */
const protocolFilter = ref('')
/** 搜索词：匹配模型名或 Base URL（不区分大小写），切类型保留 */
const searchKeyword = ref('')

function rowsForType(t: ModelType): ModelConfig[] {
  return props.configs.filter((m) => m.model_type === t)
}

/** 当前类型行（应用协议筛选与搜索词后的表格数据） */
const filteredRows = computed(() => {
  const kw = searchKeyword.value.trim().toLowerCase()
  return rowsForType(selectedType.value).filter((m) => {
    if (protocolFilter.value && m.protocol !== protocolFilter.value) return false
    if (!kw) return true
    return (
      m.model.toLowerCase().includes(kw) || (m.base_url ?? '').toLowerCase().includes(kw)
    )
  })
})

/** 当前类型已绑定行中实际出现的协议集合（筛选下拉选项，保持出现序） */
const protocolsInRows = computed(() => {
  const seen: string[] = []
  for (const m of rowsForType(selectedType.value)) {
    if (!seen.includes(m.protocol)) seen.push(m.protocol)
  }
  return seen
})

// 切类型时复位协议筛选（协议集合随类型变化，保留旧值会出现空筛选结果）
watch(selectedType, () => {
  protocolFilter.value = ''
})

function boundCount(t: ModelType): number {
  return rowsForType(t).length
}

/** 该类型支持的协议集合（承接厂商按 type_protocols 解析后去重，保持目录顺序） */
function supportedProtocols(t: ModelType): string[] {
  const seen = new Set<string>()
  for (const p of props.providers) {
    if (!p.model_types.includes(t)) continue
    seen.add(p.type_protocols?.[t] ?? p.protocol)
  }
  return [...seen]
}

function handleRowCommand(cmd: string, row: ModelConfig) {
  if (cmd === 'test') emit('test', row)
  else if (cmd === 'edit') emit('edit', row)
  else if (cmd === 'default') emit('set-default', row)
  else if (cmd === 'delete') emit('delete', row)
}
</script>

<style scoped>
/* ===== 类型分类胶囊 ===== */
.type-nav {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-bottom: var(--space-4);
}

.type-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 14px;
  border: 1px solid #d9d9d9;
  border-radius: 6px;
  background: #fff;
  cursor: pointer;
  font-size: 14px;
  color: rgba(0, 0, 0, 0.65);
  transition: border-color 0.2s, color 0.2s, background 0.2s;
}

/* 暗色对账 + 色板收编（评审 M1/G2）：AntD #1677ff/#e6f4ff 并入全局墨水蓝 token */
html[data-theme='dark'] .type-pill {
  border-color: var(--color-border);
  background: var(--color-bg-card);
  color: var(--color-text-secondary);
}

html[data-theme='dark'] .type-pill:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

html[data-theme='dark'] .type-pill.is-active {
  border-color: var(--color-primary);
  background: var(--color-primary-muted);
  color: var(--color-primary);
}

html[data-theme='dark'] .type-block {
  background: var(--color-bg-card);
  border-color: var(--color-border);
}

.type-pill:hover {
  border-color: #1677ff;
  color: #1677ff;
}

.type-pill.is-active {
  border-color: #1677ff;
  background: #e6f4ff;
  color: #1677ff;
  font-weight: 500;
}

.pill-count {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  opacity: 0.75;
}

/* ===== 类型页面 ===== */
.type-block {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-light);
  border-radius: 8px;
  padding: 16px 20px;
}

.block-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: var(--space-3);
  margin-bottom: var(--space-3);
  flex-wrap: wrap;
}

.block-head h3 {
  margin: 0 0 4px;
  font-size: 14px;
  font-weight: 600;
  color: var(--color-text);
}

.block-hint {
  margin: 0 0 var(--space-2);
  font-size: var(--text-sm);
  color: var(--color-text-faint);
}

.protocol-chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-1);
  align-items: center;
}

.chips-label {
  font-size: var(--text-sm);
  color: var(--color-text-muted);
  margin-right: var(--space-1);
}

/* 协议 chip：灰阶描边（评审 P2：antd 硬编码蓝游离于全站墨蓝唯一主色之外） */
.proto-chip {
  font-size: 12px;
  color: var(--color-text-secondary);
  background: var(--color-bg-card);
  border-color: var(--color-border);
}

.no-protocol {
  font-size: var(--text-sm);
  color: var(--color-text-faint);
}

.table-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 8px 0 10px;
}

.search-input {
  width: 220px;
}

.protocol-filter {
  width: 150px;
}

.result-count {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.rows-table {
  margin-bottom: 0;
}

.default-tag {
  margin-left: 8px;
  color: var(--color-success);
  background: var(--color-success-subtle);
  border-color: transparent;
}

.mono-text {
  font-family: var(--font-mono, Menlo, Consolas, monospace);
  font-size: 12.5px;
}

.text-muted {
  color: var(--color-text-muted);
}

.empty-rows {
  color: var(--color-text-faint);
  font-size: var(--text-sm);
}

.by-type-view :deep(.danger-item) {
  color: var(--el-color-danger);
}
</style>
