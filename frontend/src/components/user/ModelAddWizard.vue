<template>
  <el-dialog
    :model-value="modelValue"
    title="添加模型"
    width="680px"
    destroy-on-close
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <!-- 分步指示 -->
    <el-steps :active="step - 1" align-center finish-status="success" class="wiz-steps">
      <el-step title="数据类型" />
      <el-step title="协议" />
      <el-step title="端点与模型" />
    </el-steps>

    <!-- ① 数据类型 -->
    <div v-show="step === 1" class="wiz-section">
      <p class="wiz-step-title">选择数据类型——要解决什么问题</p>
      <div class="type-grid">
        <button
          v-for="t in MODEL_TYPE_ORDER"
          :key="t"
          type="button"
          class="type-card"
          :class="{ 'is-active': form.model_type === t }"
          @click="selectType(t)"
        >
          <span class="type-label">{{ MODEL_TYPE_LABELS[t] }}</span>
          <span class="type-hint">{{ MODEL_TYPE_HINTS[t] }}</span>
        </button>
      </div>
    </div>

    <!-- ② 协议 -->
    <div v-show="step === 2" class="wiz-section">
      <p class="wiz-step-title">选择协议——用哪种接入方式</p>
      <div class="provider-list">
        <button
          v-for="p in protocolOptions"
          :key="p.key"
          type="button"
          class="provider-card"
          :class="{ 'is-active': form.protocol === p.key }"
          @click="selectProtocol(p.key)"
        >
          <span class="provider-label">{{ p.label }}</span>
          <el-tag size="small" effect="plain">{{ p.key }}</el-tag>
          <span class="provider-meta">{{ p.desc }}</span>
        </button>
      </div>
    </div>

    <!-- ③ 端点凭据与模型：URL / API Key 永远显式填写（所见即所得） -->
    <div v-show="step === 3" class="wiz-section">

      <el-form label-width="92px" class="wiz-form">
        <el-form-item v-if="showBaseUrl" label="Base URL" :required="baseUrlRequired">
          <el-input v-model="newInstanceForm.base_url" :placeholder="baseUrlPlaceholder" />
          <div v-if="urlExample" class="wiz-tip">{{ urlExample }}</div>
          <div v-if="baseUrlRequired" class="wiz-tip">该接入方式必须填写 Base URL</div>
          <div v-else-if="!newInstanceForm.base_url" class="wiz-tip">留空使用协议默认地址</div>
        </el-form-item>
        <el-form-item label="API Key" :required="apiKeyRequired">
          <el-input v-model="newInstanceForm.api_key" type="password" show-password placeholder="sk-..." />
          <div v-if="!apiKeyRequired" class="wiz-tip">该协议无需 API Key，可留空</div>
        </el-form-item>

        <el-form-item label="模型名称" required>
          <el-input v-model="form.model" :placeholder="targetProvider?.model_placeholder || '模型名称'" />
        </el-form-item>

        <el-form-item label="高级配置">
          <el-input
            v-model="extraConfigStr"
            type="textarea"
            class="advanced-textarea"
            :class="{ 'is-invalid': !!extraJsonError }"
            :autosize="{ minRows: 6, maxRows: 12 }"
            :placeholder="advancedPlaceholder"
          />
          <div v-if="extraJsonError" class="advanced-error">JSON 语法有误：{{ extraJsonError }}</div>
          <div class="advanced-actions">
            <span v-if="!supportsExtraConfig(form.model_type as ModelType)" class="wiz-tip">该类型不支持扩展配置</span>
            <span v-else class="wiz-tip">选填；不填则全部使用服务端默认值</span>
            <template v-if="supportsExtraConfig(form.model_type as ModelType)">
              <el-button
                class="advanced-action-btn"
                size="small"
                @click="extraConfigStr = extraConfigTemplate(form.model_type as ModelType, form.protocol || undefined)"
                >填入默认值</el-button
              >
              <el-button
                v-if="extraConfigStr.trim()"
                size="small"
                @click="formatExtraJson"
                >格式化 JSON</el-button
              >
            </template>
            <ExtraConfigReference
              :model-type="form.model_type as ModelType"
              :protocol="form.protocol || undefined"
            />
          </div>
        </el-form-item>
      </el-form>
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button v-if="step > 1" @click="step -= 1">上一步</el-button>
      <el-button
        v-if="step < 3"
        type="primary"
        :disabled="!stepValid"
        @click="step += 1"
        >下一步</el-button
      >
      <el-button v-else type="primary" :loading="submitting" :disabled="!canSubmit" @click="submit">
        注册
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
/**
 * 添加模型向导（协议优先）：数据类型 → 协议 → Base URL/API Key → 模型名。
 *
 * 厂商目录不进 UI——用户只认后端支持的几种协议；每次绑定按用户填写的
 * URL/API Key 创建独立端点（所见即所得；自动命名走协议中文名+序号，
 * 静默映射后端目录键 PROTOCOL_OPTIONS.providerKey）。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { userApi } from '@/api/user'
import type { ModelProviderInfo, ModelType } from '@/api/types'
import {
  MODEL_TYPE_HINTS,
  MODEL_TYPE_LABELS,
  MODEL_TYPE_ORDER,
  PROTOCOLS_BY_TYPE,
  PROTOCOL_OPTIONS,
  parseExtraConfigJson,
  type ProtocolOption,
} from './modelDisplay'
import { extraConfigTemplate, supportsExtraConfig } from './extraConfigDocs'
import ExtraConfigReference from './ExtraConfigReference.vue'

const props = defineProps<{
  modelValue: boolean
  providers: ModelProviderInfo[]
  /** 打开时预选的数据类型（类型区块「绑定」入口直达②） */
  initialType?: ModelType | null
}>()

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  /** 注册成功（已刷新由父层负责） */
  registered: []
}>()

const form = ref<{ model_type: ModelType | ''; protocol: string; model: string }>({
  model_type: '',
  protocol: '',
  model: '',
})
/** 当前分步（1 类型 / 2 协议 / 3 端点与模型） */
const step = ref(1)
const newInstanceForm = ref({ base_url: '', api_key: '' })
const showAdvanced = ref(false)
const extraConfigStr = ref('')
const submitting = ref(false)

/** 高级配置背景占位：该类型×协议合法键 + 默认值的 JSON 模板（ASR 无扩展配置时给提示） */
const advancedPlaceholder = computed(() =>
  form.value.model_type && supportsExtraConfig(form.value.model_type as ModelType)
    ? extraConfigTemplate(form.value.model_type as ModelType, form.value.protocol || undefined)
    : '该类型不支持扩展配置（相关参数在知识库解析配置中设置）',
)

/** 输入即校验：非空且解析失败时返回错误摘要（不打断输入；提交仍走 parseExtraConfigJson 门禁） */
const extraJsonError = computed(() => {
  const text = extraConfigStr.value.trim()
  if (!text) return ''
  try {
    JSON.parse(text)
    return ''
  } catch (e) {
    return (e as Error).message.replace(/^JSON\.parse: /, '')
  }
})

const protocolDef = computed<ProtocolOption | null>(
  () => (form.value.protocol ? PROTOCOL_OPTIONS[form.value.protocol] ?? null : null),
)

/** 格式化扩展配置 JSON（解析失败 ElMessage 提示，不改写内容） */
function formatExtraJson() {
  try {
    const parsed = JSON.parse(extraConfigStr.value || '{}')
    extraConfigStr.value = JSON.stringify(parsed, null, 2)
  } catch {
    ElMessage.warning('扩展配置不是合法 JSON，请先修正后再格式化')
  }
}

/** 协议 → 后端目录键（新建实例静默映射；目录不进 UI） */
const providerKey = computed(() => protocolDef.value?.providerKey ?? '')

const targetProvider = computed<ModelProviderInfo | null>(
  () => props.providers.find((p) => p.provider === providerKey.value) ?? null,
)

/** 所选类型支持的协议选项 */
const protocolOptions = computed(() =>
  form.value.model_type ? PROTOCOLS_BY_TYPE[form.value.model_type as ModelType] ?? [] : [],
)

/** Base URL 占位与必填：必填按协议要求（自建/本地必填，云厂商可留空走默认地址） */
const baseUrlPlaceholder = computed(
  () => targetProvider.value?.base_url || 'https://...',
)

/** 当前协议的 URL 填写示例（协议卡片定义） */
const urlExample = computed(() => protocolDef.value?.urlExample ?? '')

const baseUrlRequired = computed(() => targetProvider.value?.base_url_required ?? false)
const apiKeyRequired = computed(() => targetProvider.value?.api_key_required ?? true)

/** 字段显隐：Base URL 在「必填或协议有默认地址」时显示（如 dashscope ASR 无 URL 概念则隐藏） */
const showBaseUrl = computed(() => baseUrlRequired.value || !!targetProvider.value?.base_url)

/** 分步前进门槛：当前步已完成必要选择 */
const stepValid = computed(() => {
  if (step.value === 1) return form.value.model_type !== ''
  if (step.value === 2) return form.value.protocol !== ''
  return true
})

const canSubmit = computed(() => {
  if (!form.value.model_type || !form.value.protocol || !form.value.model.trim()) return false
  if (baseUrlRequired.value && !newInstanceForm.value.base_url.trim()) return false
  if (apiKeyRequired.value && !newInstanceForm.value.api_key.trim()) return false
  return true
})

function selectType(t: ModelType) {
  form.value.model_type = t
  // 类型切换可能使当前协议失配，重置②③
  if (form.value.protocol && !protocolOptions.value.some((p) => p.key === form.value.protocol)) {
    form.value.protocol = ''
    newInstanceForm.value.base_url = ''
  }
  step.value = 2
}

function selectProtocol(key: string) {
  form.value.protocol = key
  newInstanceForm.value.base_url = ''
  newInstanceForm.value.api_key = ''
  step.value = 3
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      step.value = 1
      form.value = { model_type: '', protocol: '', model: '' }
      newInstanceForm.value = { base_url: '', api_key: '' }
      showAdvanced.value = false
      extraConfigStr.value = ''
      // 类型区块「绑定」入口：预选类型直达②协议
      if (props.initialType) selectType(props.initialType)
    }
  },
)

async function submit() {
  if (!form.value.model_type || !form.value.protocol) return
  let extra: Record<string, unknown> | undefined
  try {
    extra = parseExtraConfigJson(extraConfigStr.value)
  } catch {
    return
  }
  submitting.value = true
  try {
    // 单表内联：一步直建模型配置行（base_url/api_key 加密落本行；embedding 保存自动探测维度）
    await userApi.createModelConfig({
      model_type: form.value.model_type as ModelType,
      protocol: form.value.protocol,
      model: form.value.model.trim(),
      base_url: newInstanceForm.value.base_url.trim() || undefined,
      api_key: newInstanceForm.value.api_key.trim() || undefined,
      extra_config: extra,
    })
    ElMessage.success(`模型 ${form.value.model.trim()} 已注册`)
    emit('update:modelValue', false)
    emit('registered')
  } catch (e) {
    ElMessage.error((e as { message?: string })?.message || '注册失败')
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.wiz-section {
  margin-bottom: var(--space-4);
}

.wiz-steps {
  margin-bottom: 24px;
  --el-color-primary: #1677ff;
}

.wiz-step-title {
  margin: 0 0 var(--space-3);
  font-weight: var(--weight-semibold);
  font-size: var(--text-md);
}

.wiz-step {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin: 0 0 var(--space-2);
  font-weight: var(--weight-semibold);
  font-size: var(--text-md);
}
.type-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--space-2);
}

.type-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px 14px;
  border: 1px solid #d9d9d9;
  border-radius: 8px;
  background: #fff;
  cursor: pointer;
  text-align: left;
  transition: border-color 0.2s, background 0.2s;
}

.type-card:hover {
  border-color: #1677ff;
}

.type-card.is-active {
  border-color: #1677ff;
  background: #e6f4ff;
}

.type-label {
  font-weight: 500;
  font-size: 14px;
  color: rgba(0, 0, 0, 0.88);
}

.type-hint {
  font-size: 12px;
  color: rgba(0, 0, 0, 0.45);
  line-height: 1.4;
}

.provider-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}

.provider-card {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  border: 1px solid #d9d9d9;
  border-radius: 8px;
  background: #fff;
  cursor: pointer;
  text-align: left;
  transition: border-color 0.2s, background 0.2s;
}

.provider-card:hover {
  border-color: #1677ff;
}

.provider-card.is-active {
  border-color: #1677ff;
  background: #e6f4ff;
}

.provider-label {
  font-weight: 500;
  font-size: 14px;
  color: rgba(0, 0, 0, 0.88);
  flex-shrink: 0;
}

.provider-meta {
  font-size: 12px;
  color: var(--color-text-faint);
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wiz-form {
  margin-top: var(--space-2);
}

/* JSON 输入的代码面：等宽字体 + 淡底；focus 转白提示输入态；非法 JSON 红框 */
.advanced-textarea :deep(.el-textarea__inner) {
  font-family: var(--font-mono);
  font-size: 12.5px;
  line-height: 1.6;
  background: var(--el-fill-color-lighter);
  transition: background 0.15s;
}

.advanced-textarea :deep(.el-textarea__inner:focus) {
  background: var(--el-bg-color);
}

.advanced-textarea.is-invalid :deep(.el-textarea__inner) {
  border-color: var(--el-color-danger);
}

.advanced-textarea.is-invalid :deep(.el-textarea__inner:focus) {
  box-shadow: 0 0 0 1px var(--el-color-danger) inset;
}

.advanced-error {
  flex-basis: 100%;
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.4;
  color: var(--el-color-danger);
}

/* 动作行：说明居左，按钮居右 */
.advanced-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 8px;
  flex-basis: 100%;
  margin-top: 4px;
}

/* 提示独占一行作 caption，按钮行右对齐，窄容器也不产生尴尬折行 */
.advanced-actions .wiz-tip {
  flex-basis: 100%;
  margin-top: 0;
}

.advanced-action-btn:first-of-type {
  margin-left: auto;
}

/* 覆盖 EP 相邻按钮默认 12px 外边距，间距统一交给 gap */
.advanced-actions .el-button + .el-button {
  margin-left: 0;
}

.wiz-tip {
  color: var(--color-text-faint);
  font-size: var(--text-sm);
  line-height: 1.4;
  margin-top: var(--space-1);
}

.local-free-tip {
  margin-bottom: var(--space-3);
  padding: 10px 12px;
  border: 1px solid #b7eb8f;
  border-radius: 8px;
  background: #f6ffed;
  color: rgba(0, 0, 0, 0.65);
  font-size: var(--text-sm);
  line-height: 1.5;
}
</style>
