<template>
  <div class="by-type-view">
    <!-- 按数据类型聚合的主视图：类型 → 支持协议 → 绑定的模型配置 -->
    <section v-for="t in MODEL_TYPE_ORDER" :key="t" class="type-block">
      <div class="block-head">
        <div class="head-left">
          <h3>{{ MODEL_TYPE_LABELS[t] }}</h3>
          <div class="protocol-chips">
            <el-tag
              v-for="proto in supportedProtocols(t)"
              :key="proto"
              size="small"
              effect="plain"
              class="proto-chip"
              >{{ proto }}</el-tag
            >
            <span v-if="supportedProtocols(t).length === 0" class="no-protocol">
              目录中暂无厂商支持该类型
            </span>
          </div>
        </div>
        <el-button
          type="primary"
          size="small"
          :disabled="supportedProtocols(t).length === 0"
          @click="emit('bind', t)"
          >+ 绑定模型配置</el-button
        >
      </div>

      <el-table :data="rowsForType(t)" size="small" class="rows-table">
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
          <span class="empty-rows">尚未绑定模型配置</span>
        </template>
      </el-table>
    </section>
  </div>
</template>

<script setup lang="ts">
/**
 * 按数据类型聚合的主视图：数据类型 → 支持协议 → 绑定的模型配置。
 *
 * 每类型一个区块：头部聚合目录中能承接该类型的协议（type_protocols 解析后
 * 去重），主体跨实例聚合该类型全部模型行（含经典内联行），行为全部上抛
 * 父层（测试/编辑/设默认/删除/绑定）。「+ 绑定模型配置」打开向导并预选类型。
 */
import { MoreFilled } from '@element-plus/icons-vue'
import type { ModelConfig, ModelInstance, ModelType } from '@/api/types'
import { MODEL_TYPE_LABELS, MODEL_TYPE_ORDER } from './modelDisplay'

const props = defineProps<{
  providers: { model_types: ModelType[]; type_protocols: Partial<Record<ModelType, string>>; protocol: string }[]
  instances: ModelInstance[]
  /** 经典配置（内联凭据行），按类型并入区块 */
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

/** 该类型支持的协议集合（承接厂商按 type_protocols 解析后去重，保持目录顺序） */
function supportedProtocols(t: ModelType): string[] {
  const seen = new Set<string>()
  for (const p of props.providers) {
    if (!p.model_types.includes(t)) continue
    seen.add(p.type_protocols?.[t] ?? p.protocol)
  }
  return [...seen]
}

/** 该类型下绑定的全部模型行（实例行 + 经典内联行） */
function rowsForType(t: ModelType): ModelConfig[] {
  const rows = [
    ...props.instances.flatMap((i) => i.models),
    ...props.legacyConfigs,
  ]
  return rows.filter((m) => m.model_type === t)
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
.by-type-view {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}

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

.protocol-chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-1);
  align-items: center;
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
