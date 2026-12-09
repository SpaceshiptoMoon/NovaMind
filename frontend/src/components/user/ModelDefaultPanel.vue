<template>
  <el-popover placement="bottom-end" :width="460" trigger="click">
    <template #reference>
      <el-badge :value="setCount" :hidden="setCount === 0" type="primary" class="default-badge">
        <el-button>默认模型</el-button>
      </el-badge>
    </template>
    <div class="popover-body">
      <p class="popover-title">默认模型</p>
      <p class="popover-hint">业务页未显式指定模型时按此兜底（VLM/ASR 仅作表单预填建议）</p>
      <div class="pop-grid">
        <div v-for="t in MODEL_TYPE_ORDER" :key="t" class="pop-field">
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
  </el-popover>
</template>

<script setup lang="ts">
/**
 * 默认模型入口（页头 Popover）：五类模型各一个下拉（Provider→实例→模型 分组选项）。
 *
 * 低频配置收纳进页头气泡，不占正文版面；显式默认标记优先于"该类型最新一行"的
 * 历史兜底，VLM/ASR 运行时无兜底（没选不兜底原则），选择仅影响表单预填建议。
 */
import { computed } from 'vue'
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

/** 已显式设置默认的模型类型数（badge 展示，0 时隐藏）。 */
const setCount = computed(() => {
  const all: ModelConfig[] = [
    ...props.instances.flatMap((i) => i.models),
    ...props.legacyConfigs,
  ]
  return new Set(all.filter((m) => m.is_default).map((m) => m.model_type)).size
})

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
.default-badge :deep(.el-badge__content) {
  z-index: 1;
}

.popover-body {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

/* 6 类型两列排布（3 行），压气泡高度 */
.pop-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--space-3);
}

.popover-title {
  margin: 0;
  font-size: var(--text-md);
  font-weight: var(--weight-semibold);
}

.popover-hint {
  margin: -6px 0 0;
  font-size: var(--text-sm);
  color: var(--color-text-faint);
  line-height: 1.4;
}

.pop-field {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
}

.pop-field label {
  font-size: 12px;
  color: var(--color-text-muted);
}
</style>
