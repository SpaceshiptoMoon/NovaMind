<template>
  <div class="manage-table">
    <el-table :data="instances" size="default" class="endpoints-table">
      <el-table-column type="expand">
        <template #default="{ row }: { row: ModelInstance }">
          <div class="expand-body">
            <InstanceModelsPanel
              :instance="row"
              :provider="providerMap[row.provider] ?? null"
              @add-model="emit('add-model', $event)"
              @test-model="emit('test-model', $event)"
              @edit-model="emit('edit-model', $event)"
              @delete-model="emit('delete-model', $event)"
              @set-default="emit('set-default', $event)"
            />
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="name" label="端点名称" min-width="160" show-overflow-tooltip>
        <template #default="{ row }: { row: ModelInstance }">
          <span class="inst-name">{{ row.name }}</span>
        </template>
      </el-table-column>
      <el-table-column label="协议" width="130">
        <template #default="{ row }: { row: ModelInstance }">
          <el-tag size="small" effect="plain">{{ row.protocol }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="Base URL" min-width="240" show-overflow-tooltip>
        <template #default="{ row }: { row: ModelInstance }">
          <span class="mono-text text-muted">{{ row.base_url || '-' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="模型" width="80" align="center">
        <template #default="{ row }: { row: ModelInstance }">
          <span class="model-count">{{ row.models.length }}</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="120" fixed="right">
        <template #default="{ row }: { row: ModelInstance }">
          <el-button link type="primary" size="small" @click="emit('edit', row)">编辑</el-button>
          <el-button link type="danger" size="small" @click="emit('delete', row)">删除</el-button>
        </template>
      </el-table-column>
      <template #empty>
        <div class="table-empty">
          <p>还没有接入端点——用「+ 添加模型」向导创建</p>
          <el-button type="primary" size="small" @click="emit('create')">+ 添加模型</el-button>
        </div>
      </template>
    </el-table>
  </div>
</template>

<script setup lang="ts">
/**
 * 实例管理表格：接入端点一行一条（紧凑），行展开显示其下模型面板
 * （InstanceModelsPanel：模型列表 + 内联绑定表单）。行为全部上抛父层。
 */
import type { ModelConfig, ModelInstance, ModelProviderInfo, ModelType } from '@/api/types'
import InstanceModelsPanel from './InstanceModelsPanel.vue'

const props = defineProps<{
  instances: ModelInstance[]
  /** 目录键 → 目录条目（类型白名单/placeholder 数据源；目录不进 UI 仅作数据源） */
  providerMap: Record<string, ModelProviderInfo>
}>()

const emit = defineEmits<{
  edit: [instance: ModelInstance]
  delete: [instance: ModelInstance]
  create: []
  'add-model': [payload: { instance: ModelInstance; model_type: ModelType; model: string; extra_config?: Record<string, unknown> }]
  'test-model': [config: ModelConfig]
  'edit-model': [config: ModelConfig]
  'delete-model': [config: ModelConfig]
  'set-default': [config: ModelConfig]
}>()
</script>

<style scoped>
.endpoints-table {
  width: 100%;
}

.expand-body {
  padding: var(--space-2) var(--space-6) var(--space-3) var(--space-12);
  background: var(--color-bg-card-elevated, transparent);
}

.inst-name {
  font-weight: var(--weight-semibold);
}

.mono-text {
  font-family: var(--font-mono, Menlo, Consolas, monospace);
  font-size: 12.5px;
}

.text-muted {
  color: var(--color-text-muted);
}

.model-count {
  font-variant-numeric: tabular-nums;
  color: var(--color-text-secondary);
}

.table-empty {
  padding: var(--space-4);
}

.table-empty p {
  margin: 0 0 var(--space-3);
  color: var(--color-text-muted);
}
</style>
