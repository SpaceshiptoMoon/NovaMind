<template>
  <div class="default-panel">
    <div class="panel-header" @click="expanded = !expanded">
      <h3>默认模型</h3>
      <span class="panel-hint">业务页未显式指定模型时按此兜底（VLM/ASR 仅作表单预填建议）</span>
      <el-icon class="chevron" :class="{ 'is-expanded': expanded }"><ArrowDown /></el-icon>
    </div>
    <div v-show="expanded" class="panel-grid">
      <div v-for="t in MODEL_TYPE_ORDER" :key="t" class="panel-field">
        <label :for="`default-${t}`">{{ MODEL_TYPE_LABELS[t] }}</label>
        <el-select
          :id="`default-${t}`"
          :model-value="currentDefaultId(t)"
          placeholder="未设置"
          clearable
          size="default"
          :loading="loading"
          @change="(id: number | null) => handleChange(t, id)"
        >
          <el-option-group
            v-for="group in optionGroups(t)"
            :key="group.label"
            :label="group.label"
          >
            <el-option
              v-for="m in group.models"
              :key="m.id"
              :label="`${m.model}（${m.protocol}）`"
              :value="m.id"
            />
          </el-option-group>
        </el-select>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 默认模型面板：五类模型各一个下拉（Provider→实例→模型 分组选项）。
 *
 * 显式默认标记优先于"该类型最新一行"的历史兜底；VLM/ASR 运行时无兜底
 * （没选不兜底原则），此处选择仅影响表单预填建议。
 */
import { ref } from 'vue'
import { ArrowDown } from '@element-plus/icons-vue'
import type { ModelConfig, ModelInstance, ModelType } from '@/api/types'
import { MODEL_TYPE_LABELS, MODEL_TYPE_ORDER } from './modelDisplay'

const props = defineProps<{
  instances: ModelInstance[]
  /** 经典配置（内联凭据行）——默认候选也包含它们 */
  legacyConfigs: ModelConfig[]
  loading?: boolean
}>()

const emit = defineEmits<{
  'set-default': [configId: number, modelType: ModelType]
  /** clearable 清空时上抛（后端无清除端点，父层可提示忽略） */
}>()

const expanded = ref(true)

/** 某类型下当前的显式默认行（跨实例 + 经典配置）。 */
function currentDefaultId(t: ModelType): number | undefined {
  const all: ModelConfig[] = [
    ...props.instances.flatMap((i) => i.models),
    ...props.legacyConfigs,
  ]
  const hit = all.find((m) => m.model_type === t && m.is_default)
  return hit?.id
}

interface ModelOptionGroup {
  label: string
  models: ModelConfig[]
}

/** 按实例分组构建某类型的下拉选项组（经典配置单独成组）。 */
function optionGroups(t: ModelType): ModelOptionGroup[] {
  const groups: ModelOptionGroup[] = props.instances
    .map((inst) => ({
      label: `${inst.label} / ${inst.name}`,
      models: inst.models.filter((m) => m.model_type === t),
    }))
    .filter((g) => g.models.length > 0)

  const legacyModels = props.legacyConfigs.filter((m) => m.model_type === t)
  if (legacyModels.length > 0) {
    groups.push({ label: '经典配置', models: legacyModels })
  }
  return groups
}

/** 选择即生效：上抛给父层调 PUT /model-configs/{id}/default。 */
function handleChange(t: ModelType, id: number | null) {
  if (id != null) {
    emit('set-default', id, t)
  }
}
</script>

<style scoped>
.default-panel {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-xl);
  padding: var(--space-4) var(--space-5);
  margin-bottom: var(--space-4);
}

.panel-header {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  cursor: pointer;
  user-select: none;
}

.panel-header h3 {
  font-size: var(--text-md);
  margin: 0;
  color: var(--color-text-secondary);
}

.panel-hint {
  flex: 1;
  font-size: var(--text-sm);
  color: var(--color-text-faint);
}

.chevron {
  transition: transform var(--transition-fast);
  color: var(--color-text-faint);
}

.chevron.is-expanded {
  transform: rotate(180deg);
}

.panel-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: var(--space-3);
  margin-top: var(--space-4);
}

.panel-field {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
}

.panel-field label {
  font-size: 12px;
  color: var(--color-text-muted);
}

@media (max-width: 960px) {
  .panel-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
