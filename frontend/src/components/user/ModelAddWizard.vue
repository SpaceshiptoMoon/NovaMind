<template>
  <el-dialog
    :model-value="modelValue"
    title="添加模型"
    width="680px"
    destroy-on-close
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <!-- ① 数据类型 -->
    <div class="wiz-section">
      <p class="wiz-step"><span class="wiz-no">①</span> 数据类型——要解决什么问题</p>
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
    <div v-if="form.model_type" class="wiz-section">
      <p class="wiz-step"><span class="wiz-no">②</span> 协议——用哪种接入方式</p>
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

    <!-- ③ 模型（端点自动管理：无则静默新建并自动命名，多个才显示选择） -->
    <div v-if="form.protocol" class="wiz-section">
      <p class="wiz-step"><span class="wiz-no">③</span> 模型</p>

      <el-form label-width="92px" class="wiz-form">
        <el-form-item v-if="endpointChoices.length > 1" label="端点">
          <el-select v-model="selectedEndpointId" style="width: 100%">
            <el-option
              v-for="inst in endpointChoices"
              :key="inst.id"
              :label="`${inst.name}（${inst.base_url || '无 Base URL'}）`"
              :value="String(inst.id)"
            />
          </el-select>
        </el-form-item>
        <template v-if="creating">
          <el-form-item v-if="baseUrlRequired" label="Base URL" required>
            <el-input v-model="newInstanceForm.base_url" :placeholder="targetProvider?.base_url || 'https://...'" />
            <div class="wiz-tip">该接入方式必须填写 Base URL</div>
          </el-form-item>
          <el-form-item v-if="apiKeyRequired" label="API Key" required>
            <el-input v-model="newInstanceForm.api_key" type="password" show-password placeholder="sk-..." />
          </el-form-item>
          <el-form-item v-else label="API Key">
            <el-input v-model="newInstanceForm.api_key" type="password" show-password placeholder="该协议无需 API Key，可留空" />
          </el-form-item>
        </template>

        <el-form-item label="模型名称" required>
          <el-input v-model="form.model" :placeholder="targetProvider?.model_placeholder || '模型名称'" />
        </el-form-item>

        <el-form-item label="高级配置">
          <el-collapse-transition>
            <div v-show="showAdvanced">
              <el-input
                v-model="extraConfigStr"
                type="textarea"
                :rows="2"
                placeholder='JSON：{"timeout": 60}；留空继承端点级配置'
              />
            </div>
          </el-collapse-transition>
          <el-button link type="info" size="small" @click="showAdvanced = !showAdvanced">
            {{ showAdvanced ? '收起' : '展开' }}
          </el-button>
        </el-form-item>
      </el-form>
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="submitting" :disabled="!canSubmit" @click="submit">
        注册
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
/**
 * 添加模型向导（协议优先）：数据类型 → 协议 → 模型。端点自动管理。
 *
 * 厂商目录不进 UI——用户只认后端支持的几种协议；需要新建端点时静默映射到
 * 后端目录键（PROTOCOL_OPTIONS.providerKey）并自动命名（协议中文名+序号），
 * 已有端点按 instanceProtocol 匹配：无 → 静默新建，1 个 → 静默复用，
 * 多个 → ③出现小下拉消歧。实例卡片内的 [+ 绑定模型] 保留为快捷路径。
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
const selectedEndpointId = ref<string | null>(null)
const newInstanceForm = ref({ base_url: '', api_key: '' })
const showAdvanced = ref(false)
const extraConfigStr = ref('')
const submitting = ref(false)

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

/** 主协议匹配的已有端点（跨旧目录键自然归组） */
const instancesForProtocol = computed(() =>
  protocolDef.value
    ? props.instances.filter((i) => i.protocol === protocolDef.value!.instanceProtocol)
    : [],
)

/** ③ 端点消歧下拉的数据源（1 个时静默复用，不出现 UI） */
const endpointChoices = instancesForProtocol

/** 端点自动管理：无 → 静默新建；1 个 → 静默复用；多个 → ③出现小下拉 */
const creating = computed(() => instancesForProtocol.value.length === 0)

const resolvedInstanceId = computed<number | null>(() => {
  if (creating.value) return null
  const hit = instancesForProtocol.value.find((i) => String(i.id) === selectedEndpointId.value)
  return hit ? hit.id : instancesForProtocol.value[0]?.id ?? null
})

/** 新端点自动命名：协议中文名，与既有端点重名时加序号（名称唯一约束） */
const autoEndpointName = computed(() => {
  const base = protocolDef.value?.label ?? '端点'
  const names = new Set(props.instances.map((i) => i.name))
  if (!names.has(base)) return base
  let n = 2
  while (names.has(`${base}-${n}`)) n += 1
  return `${base}-${n}`
})

/** Base URL / API Key 输入位显隐：必填恒显；非必填仅新建端点时给可选项 */
const baseUrlRequired = computed(() => targetProvider.value?.base_url_required ?? false)
const apiKeyRequired = computed(() => targetProvider.value?.api_key_required ?? true)

const canSubmit = computed(() => {
  if (!form.value.model_type || !form.value.protocol || !form.value.model.trim()) return false
  if (creating.value) {
    if (baseUrlRequired.value && !newInstanceForm.value.base_url.trim()) return false
    if (apiKeyRequired.value && !newInstanceForm.value.api_key.trim()) return false
  } else if (resolvedInstanceId.value == null) {
    return false
  }
  return true
})

function selectType(t: ModelType) {
  form.value.model_type = t
  // 类型切换可能使当前协议失配，重置②③
  if (form.value.protocol && !protocolOptions.value.some((p) => p.key === form.value.protocol)) {
    form.value.protocol = ''
    selectedEndpointId.value = null
  }
}

function selectProtocol(key: string) {
  form.value.protocol = key
  const def = PROTOCOL_OPTIONS[key]
  const existing = def
    ? props.instances.filter((i) => i.protocol === def.instanceProtocol)
    : []
  selectedEndpointId.value = existing[0] ? String(existing[0].id) : null
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      form.value = { model_type: '', protocol: '', model: '' }
      selectedEndpointId.value = null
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
    let instanceId: number
    if (creating.value) {
      const inst = await userApi.createModelInstance({
        provider: providerKey.value,
        name: autoEndpointName.value,
        base_url: newInstanceForm.value.base_url.trim() || undefined,
        api_key: newInstanceForm.value.api_key.trim() || undefined,
      })
      instanceId = inst.id
    } else {
      instanceId = resolvedInstanceId.value as number
    }
    await userApi.addModelToInstance(instanceId, {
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

.wiz-step {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin: 0 0 var(--space-2);
  font-weight: var(--weight-semibold);
  font-size: var(--text-md);
}

.wiz-no {
  color: var(--color-primary);
}

.type-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--space-2);
}

.type-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
  padding: var(--space-3);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  background: var(--color-bg-card);
  cursor: pointer;
  text-align: left;
  transition: border-color var(--transition-fast), background var(--transition-fast);
}

.type-card:hover {
  border-color: var(--color-primary);
}

.type-card.is-active {
  border-color: var(--color-primary);
  background: var(--color-primary-subtle, var(--color-bg-card));
}

.type-label {
  font-weight: var(--weight-semibold);
  font-size: var(--text-sm);
}

.type-hint {
  font-size: 12px;
  color: var(--color-text-faint);
  line-height: 1.35;
}

.provider-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}

.provider-card {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  background: var(--color-bg-card);
  cursor: pointer;
  text-align: left;
  transition: border-color var(--transition-fast), background var(--transition-fast);
}

.provider-card:hover {
  border-color: var(--color-primary);
}

.provider-card.is-active {
  border-color: var(--color-primary);
  background: var(--color-primary-subtle, var(--color-bg-card));
}

.provider-label {
  font-weight: var(--weight-semibold);
  font-size: var(--text-sm);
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
</style>
