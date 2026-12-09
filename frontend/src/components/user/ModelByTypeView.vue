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
        <span v-if="boundCount(t) > 0" class="pill-count">{{ boundCount(t) }}</span>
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

      <el-table :data="rowsForType(selectedType)" size="small" class="rows-table">
        <el-table-column prop="model" label="模型" min-width="200" show-overflow-tooltip>
          <template #default="{ row }: { row: ModelConfig }">
            <span class="mono-text">{{ row.model }}</span>
            <el-tag v-if="row.is_default" type="success" size="small" class="default-tag">默认</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="protocol" label="协议" width="130">
          <template #default="{ row }: { row: ModelConfig }">
            <el-tag size="small" effect="plain">{{ row.protocol }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="归属" min-width="180" show-overflow-tooltip>
          <template #default="{ row }: { row: ModelConfig }">
            <span v-if="row.instance_id != null">{{ ownerLabel(row) }}</span>
            <el-tag v-else size="small" type="info" effect="plain">经典配置</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="信息" min-width="90">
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
import { ref } from 'vue'
import { MoreFilled } from '@element-plus/icons-vue'
import type { ModelConfig, ModelInstance, ModelType } from '@/api/types'
import { MODEL_TYPE_HINTS, MODEL_TYPE_LABELS, MODEL_TYPE_ORDER } from './modelDisplay'

const props = defineProps<{
  providers: { model_types: ModelType[]; type_protocols: Partial<Record<ModelType, string>>; protocol: string }[]
  instances: ModelInstance[]
  /** 经典配置（内联凭据行），按类型并入页面 */
  legacyConfigs: ModelConfig[]
  /** 实例 id → 展示名（label / name） */
  instanceNames: Record<number, string>
}>()

const emit = defineEmits<{
  bind: [type: ModelType]
  test: [config: ModelConfig]
  edit: [config: ModelConfig]
  delete: [config: ModelConfig]
  'set-default': [config: ModelConfig]
}>()

const selectedType = ref<ModelType>('llm')

function rowsForType(t: ModelType): ModelConfig[] {
  const rows = [
    ...props.instances.flatMap((i) => i.models),
    ...props.legacyConfigs,
  ]
  return rows.filter((m) => m.model_type === t)
}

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

function ownerLabel(row: ModelConfig): string {
  return (row.instance_id != null && props.instanceNames[row.instance_id]) || '-'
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
  gap: var(--space-1);
  padding: var(--space-2) var(--space-4);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-full);
  background: var(--color-bg-card);
  cursor: pointer;
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
  transition: border-color var(--transition-fast), background var(--transition-fast),
    color var(--transition-fast);
}

.type-pill:hover {
  border-color: var(--color-primary);
  color: var(--color-text);
}

.type-pill.is-active {
  border-color: var(--color-primary);
  background: var(--color-primary-subtle, var(--color-bg-card));
  color: var(--color-primary);
  font-weight: var(--weight-semibold);
}

.pill-count {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  opacity: 0.75;
}

/* ===== 类型页面 ===== */
.type-block {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-xl);
  padding: var(--space-4) var(--space-5);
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
  margin: 0 0 var(--space-1);
  font-size: var(--text-md);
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

.proto-chip {
  font-size: 11px;
}

.no-protocol {
  font-size: var(--text-sm);
  color: var(--color-text-faint);
}

.rows-table {
  margin-bottom: 0;
}

.default-tag {
  margin-left: var(--space-2);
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
