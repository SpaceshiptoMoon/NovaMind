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
        <div v-if="!showBaseUrl && !showApiKey" class="wiz-tip local-free-tip">
          本地模型无需任何配置：没有 Base URL、没有 API Key，直接绑定即可
          （模型名填档位：tiny / base / small / medium / large-v3）
        </div>
        <el-form-item v-if="showBaseUrl" label="Base URL" :required="baseUrlRequired">
          <el-input v-model="newInstanceForm.base_url" :placeholder="baseUrlPlaceholder" />
          <div v-if="urlExample" class="wiz-tip">{{ urlExample }}</div>
          <div v-if="baseUrlRequired" class="wiz-tip">该接入方式必须填写 Base URL</div>
          <div v-else-if="!newInstanceForm.base_url" class="wiz-tip">留空使用协议默认地址</div>
        </el-form-item>
        <el-form-item v-if="showApiKey" label="API Key" :required="apiKeyRequired">
          <el-input v-model="newInstanceForm.api_key" type="password" show-password placeholder="sk-..." />
          <div v-if="!apiKeyRequired" class="wiz-tip">该协议无需 API Key，可留空</div>
        </el-form-item>

        <el-form-item label="模型名称" required>
          <el-select
            v-if="isLocalWhisper"
            v-model="form.model"
            :teleported="false"
            placeholder="选择转写档位"
            style="width: 100%"
          >
            <el-option v-for="t in LOCAL_WHISPER_TIERS" :key="t" :label="t" :value="t" />
          </el-select>
          <el-input v-else v-model="form.model" :placeholder="targetProvider?.model_placeholder || '模型名称'" />
        </el-form-item>

        <el-form-item label="高级配置">
          <el-input
            v-model="extraConfigStr"
            type="textarea"
            :rows="6"
            :placeholder="advancedPlaceholder"
          />
          <div class="advanced-actions">
            <el-button
              v-if="supportsExtraConfig(form.model_type as ModelType)"
              link
              type="info"
              size="small"
              @click="extraConfigStr = extraConfigTemplate(form.model_type as ModelType)"
              >填入默认值</el-button
            >
            <span v-else class="wiz-tip">该类型不支持扩展配置</span>
            <span class="wiz-tip">可选项；JSON 键为该类型的合法扩展配置（背景占位为默认值参考）</span>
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
import type { ModelInstance, ModelProviderInfo, ModelType } from '@/api/types'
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
import { LOCAL_WHISPER_TIERS } from './modelDisplay'

const props = defineProps<{
  modelValue: boolean
  providers: ModelProviderInfo[]
  instances: ModelInstance[]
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

/** 高级配置背景占位：该类型合法键 + 默认值的 JSON 模板（ASR 无扩展配置时给提示） */
const advancedPlaceholder = computed(() =>
  form.value.model_type && supportsExtraConfig(form.value.model_type as ModelType)
    ? extraConfigTemplate(form.value.model_type as ModelType)
    : '该类型不支持扩展配置（相关参数在知识库解析配置中设置）',
)

const protocolDef = computed<ProtocolOption | null>(
  () => (form.value.protocol ? PROTOCOL_OPTIONS[form.value.protocol] ?? null : null),
)

/** 协议 → 后端目录键（新建实例静默映射；目录不进 UI） */
const providerKey = computed(() => protocolDef.value?.providerKey ?? '')

const targetProvider = computed<ModelProviderInfo | null>(
  () => props.providers.find((p) => p.provider === providerKey.value) ?? null,
)

/** 所选类型支持的协议选项 */
const protocolOptions = computed(() =>
  form.value.model_type ? PROTOCOLS_BY_TYPE[form.value.model_type as ModelType] ?? [] : [],
)

/** 新端点自动命名：协议中文名，与既有端点重名时加序号（名称唯一约束） */
const autoEndpointName = computed(() => {
  const base = protocolDef.value?.label ?? '端点'
  const names = new Set(props.instances.map((i) => i.name))
  if (!names.has(base)) return base
  let n = 2
  while (names.has(`${base}-${n}`)) n += 1
  return `${base}-${n}`
})

/** Base URL 占位与必填：必填按协议要求（自建/本地必填，云厂商可留空走默认地址） */
const baseUrlPlaceholder = computed(
  () => targetProvider.value?.base_url || 'https://...',
)

/** 当前协议的 URL 填写示例（协议卡片定义） */
const urlExample = computed(() => protocolDef.value?.urlExample ?? '')

const baseUrlRequired = computed(() => targetProvider.value?.base_url_required ?? false)
const apiKeyRequired = computed(() => targetProvider.value?.api_key_required ?? true)

/** 字段显隐：本地协议（asr-local）零配置——URL/Key 都无语义，直接隐藏；
 *  Base URL 仅在「必填或协议有默认地址」时显示（如 dashscope ASR 无 URL 概念，隐藏） */
const showBaseUrl = computed(() => baseUrlRequired.value || !!targetProvider.value?.base_url)
const showApiKey = computed(() => protocolDef.value?.key !== 'asr-local')

/** 本地 Whisper：模型名 = 转写档位下拉 */
const isLocalWhisper = computed(() => protocolDef.value?.key === 'asr-local')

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
    // 每次绑定创建独立端点：用户填什么就是什么（所见即所得）
    const inst = await userApi.createModelInstance({
      provider: providerKey.value,
      name: autoEndpointName.value,
      base_url: newInstanceForm.value.base_url.trim() || undefined,
      api_key: newInstanceForm.value.api_key.trim() || undefined,
    })
    await userApi.addModelToInstance(inst.id, {
      model_type: form.value.model_type as ModelType,
      model: form.value.model.trim(),
      extra_config: extra,
    })
    ElMessage.success(`模型 ${form.value.model.trim()} 已注册（保存前已通过连接验证）`)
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
