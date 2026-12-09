<template>
  <div class="instance-card">
    <div class="card-head">
      <div class="head-info">
        <span class="inst-name">{{ instance.name }}</span>
        <el-tag size="small" effect="plain">{{ instance.protocol }}</el-tag>
        <span v-if="instance.base_url" class="mono-text text-muted inst-url">{{
          instance.base_url
        }}</span>
      </div>
      <div class="head-actions">
        <el-dropdown trigger="click" @command="handleHeadCommand">
          <el-button link type="primary" size="small" :icon="MoreFilled" :aria-label="`实例操作：${instance.name}`" />
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="edit">编辑实例</el-dropdown-item>
              <el-dropdown-item command="delete" class="danger-item">删除实例</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </div>

    <el-table :data="instance.models" size="small" class="models-table">
      <el-table-column prop="model" label="模型" min-width="180" show-overflow-tooltip>
        <template #default="{ row }: { row: ModelConfig }">
          <span class="mono-text">{{ row.model }}</span>
          <el-tag v-if="row.is_default" type="success" size="small" class="default-tag"
            >默认</el-tag
          >
        </template>
      </el-table-column>
      <el-table-column label="类型" width="110">
        <template #default="{ row }: { row: ModelConfig }">
          <el-tag size="small" effect="plain">{{ MODEL_TYPE_LABELS[row.model_type] }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="信息" min-width="120" show-overflow-tooltip>
        <template #default="{ row }: { row: ModelConfig }">
          <span v-if="row.extra_config?.dimension != null" class="mono-text text-muted">
            dim={{ row.extra_config?.dimension }}
          </span>
          <span v-else class="text-muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="64" fixed="right" align="center">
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
      <template #empty>尚未注册模型</template>
    </el-table>

    <!-- 添加模型：内联折叠表单（凭据从实例取，只需类型 + 模型名） -->
    <div class="add-model-area">
      <el-button v-if="!adding" link type="primary" size="small" @click="adding = true">
        + 添加模型
      </el-button>
      <div v-else class="add-model-form">
        <el-select
          v-model="addForm.model_type"
          placeholder="模型类型"
          size="default"
          class="add-type"
        >
          <el-option-group
            v-for="group in typeGroups"
            :key="group.label"
            :label="group.label"
          >
            <el-option
              v-for="t in group.types"
              :key="t"
              :label="MODEL_TYPE_LABELS[t]"
              :value="t"
            />
          </el-option-group>
        </el-select>
        <el-input
          v-model="addForm.model"
          :placeholder="provider?.model_placeholder || '模型名称'"
          size="default"
          class="add-model-input"
        />
        <el-button
          type="primary"
          size="default"
          :loading="submitting"
          @click="submitAdd"
          >注册</el-button
        >
        <el-button size="default" @click="resetAdd">取消</el-button>
        <el-button link type="info" size="small" class="advanced-toggle" @click="showAdvanced = !showAdvanced">
          {{ showAdvanced ? '收起高级配置' : '高级配置' }}
        </el-button>
        <div v-if="addForm.model_type" class="type-hint">{{ MODEL_TYPE_HINTS[addForm.model_type] }}</div>
      </div>
      <el-collapse-transition>
        <div v-show="adding && showAdvanced" class="advanced">
          <el-input
            v-model="extraConfigStr"
            type="textarea"
            :rows="2"
            placeholder='扩展配置（JSON）：{"timeout": 60}；留空使用实例级配置'
          />
        </div>
      </el-collapse-transition>
    </div>

    <p v-if="provider?.api_key_required === false" class="form-tip">
      该厂商无需 API Key；注册时将用实例凭据做连接验证（无凭据厂商跳过验证）。
    </p>
  </div>
</template>

<script setup lang="ts">
/**
 * 模型实例卡片：实例凭据概览 + 其下模型行表格 + 内联添加模型表单。
 *
 * 行为全部上抛父层（编辑/删除/注册/测试/设为默认），本组件只持有
 * 添加模型的草稿状态；凭据永不出现在卡片上（仅掩码状态展示）。
 * 行内/实例级操作均收进 ⋯ 下拉菜单，扩展配置 JSON 藏在「高级配置」折叠里。
 */
import { computed, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { MoreFilled } from '@element-plus/icons-vue'
import type { ModelConfig, ModelInstance, ModelProviderInfo, ModelType } from '@/api/types'
import { MODEL_TYPE_HINTS, MODEL_TYPE_LABELS, MODEL_TYPE_GROUPS, parseExtraConfigJson } from './modelDisplay'

const props = defineProps<{
  instance: ModelInstance
  /** 所属厂商目录条目（驱动类型下拉与模型名 placeholder；可为 null） */
  provider: ModelProviderInfo | null
}>()

const emit = defineEmits<{
  edit: [instance: ModelInstance]
  delete: [instance: ModelInstance]
  'add-model': [payload: { instance: ModelInstance; model_type: ModelType; model: string; extra_config?: Record<string, unknown> }]
  'test-model': [config: ModelConfig]
  'edit-model': [config: ModelConfig]
  'delete-model': [config: ModelConfig]
  'set-default': [config: ModelConfig]
}>()

const adding = ref(false)
const submitting = ref(false)
const showAdvanced = ref(false)
const extraConfigStr = ref('')
const addForm = reactive<{ model_type: ModelType | '' ; model: string }>({
  model_type: '',
  model: '',
})

/** 厂商支持的模型类型（目录下发；无目录信息时兜底全部类型） */
const providerModelTypes = computed<ModelType[]>(
  () => props.provider?.model_types ?? ['llm', 'embedding', 'rerank', 'vlm_image', 'vlm_video', 'asr'],
)

/** 类型下拉分组：只在厂商白名单内按业务场景聚类 */
const typeGroups = computed(() =>
  MODEL_TYPE_GROUPS.map((g) => ({
    label: g.label,
    types: g.types.filter((t) => providerModelTypes.value.includes(t)),
  })).filter((g) => g.types.length > 0),
)

function resetAdd() {
  adding.value = false
  showAdvanced.value = false
  addForm.model_type = ''
  addForm.model = ''
  extraConfigStr.value = ''
}

/** 实例头部 ⋯ 菜单分发。 */
function handleHeadCommand(cmd: string) {
  if (cmd === 'edit') emit('edit', props.instance)
  else if (cmd === 'delete') emit('delete', props.instance)
}

/** 模型行 ⋯ 菜单分发。 */
function handleRowCommand(cmd: string, row: ModelConfig) {
  if (cmd === 'test') emit('test-model', row)
  else if (cmd === 'edit') emit('edit-model', row)
  else if (cmd === 'default') emit('set-default', row)
  else if (cmd === 'delete') emit('delete-model', row)
}

async function submitAdd() {
  if (!addForm.model_type) {
    ElMessage.warning('请选择模型类型')
    return
  }
  if (!addForm.model.trim()) {
    ElMessage.warning('请输入模型名称')
    return
  }
  let extra: Record<string, unknown> | undefined
  try {
    extra = parseExtraConfigJson(extraConfigStr.value)
  } catch {
    return // JSON 非法已 toast，中断提交
  }
  submitting.value = true
  try {
    emit('add-model', {
      instance: props.instance,
      model_type: addForm.model_type,
      model: addForm.model.trim(),
      extra_config: extra,
    })
    resetAdd()
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.instance-card {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-xl);
  padding: var(--space-4) var(--space-5);
  margin-bottom: var(--space-4);
}

.card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--space-3);
  flex-wrap: wrap;
  margin-bottom: var(--space-3);
}

.head-info {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
}

.inst-name {
  font-weight: var(--weight-semibold);
  font-size: var(--text-md);
}

.inst-url {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mono-text {
  font-family: var(--font-mono, Menlo, Consolas, monospace);
  font-size: 12.5px;
}

.text-muted {
  color: var(--color-text-muted);
}

.models-table {
  margin-bottom: var(--space-2);
}

.default-tag {
  margin-left: var(--space-2);
}

/* ⋯ 菜单里的危险项标红 */
.instance-card :deep(.danger-item) {
  color: var(--el-color-danger);
}

.add-model-area {
  padding-top: var(--space-2);
}

.add-model-form {
  display: flex;
  gap: var(--space-2);
  align-items: center;
  flex-wrap: wrap;
}

.add-type {
  width: 150px;
}

.add-model-input {
  flex: 1;
  min-width: 200px;
}

.advanced-toggle {
  margin-left: auto;
}

.type-hint {
  flex-basis: 100%;
  color: var(--color-text-faint);
  font-size: var(--text-sm);
  line-height: 1.4;
}

.advanced {
  margin-top: var(--space-2);
}

.form-tip {
  color: var(--color-text-faint);
  font-size: var(--text-sm);
  margin: var(--space-2) 0 0;
}
</style>
