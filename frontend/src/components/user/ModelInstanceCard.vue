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
        <el-button link type="primary" size="small" @click="emit('edit', instance)"
          >编辑</el-button
        >
        <el-button link type="danger" size="small" @click="emit('delete', instance)"
          >删除</el-button
        >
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
      <el-table-column label="操作" width="230" fixed="right">
        <template #default="{ row }: { row: ModelConfig }">
          <el-button link type="primary" size="small" @click="emit('test-model', row)"
            >测试</el-button
          >
          <el-button link type="primary" size="small" @click="emit('edit-model', row)"
            >编辑</el-button
          >
          <el-button
            link
            type="primary"
            size="small"
            :disabled="row.is_default"
            @click="emit('set-default', row)"
            >设为默认</el-button
          >
          <el-button link type="danger" size="small" @click="emit('delete-model', row)"
            >删除</el-button
          >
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
          <el-option
            v-for="t in providerModelTypes"
            :key="t"
            :label="MODEL_TYPE_LABELS[t]"
            :value="t"
          />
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
      </div>
      <el-collapse-transition>
        <div v-show="adding" class="advanced">
          <el-input
            v-model="extraConfigStr"
            type="textarea"
            :rows="2"
            placeholder='高级扩展配置（JSON）：{"timeout": 60}；留空使用实例级配置'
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
 */
import { computed, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import type { ModelConfig, ModelInstance, ModelProviderInfo, ModelType } from '@/api/types'
import { MODEL_TYPE_LABELS, parseExtraConfigJson } from './modelDisplay'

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
const extraConfigStr = ref('')
const addForm = reactive<{ model_type: ModelType | '' ; model: string }>({
  model_type: '',
  model: '',
})

/** 厂商支持的模型类型（目录下发；无目录信息时兜底全部类型） */
const providerModelTypes = computed<ModelType[]>(
  () => props.provider?.model_types ?? ['llm', 'embedding', 'rerank', 'vlm', 'asr'],
)

function resetAdd() {
  adding.value = false
  addForm.model_type = ''
  addForm.model = ''
  extraConfigStr.value = ''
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

.advanced {
  margin-top: var(--space-2);
}

.form-tip {
  color: var(--color-text-faint);
  font-size: var(--text-sm);
  margin: var(--space-2) 0 0;
}
</style>
