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

    <!-- ② 协议/厂商 -->
    <div v-if="form.model_type" class="wiz-section">
      <p class="wiz-step">
        <span class="wiz-no">②</span> 协议/厂商——谁能承接这个类型
        <span class="wiz-resolved">该类型协议将解析为
          <code>{{ resolvedProtocolOf(targetProvider) || '?' }}</code>
        </span>
      </p>
      <div class="provider-list">
        <button
          v-for="p in providersForType"
          :key="p.provider"
          type="button"
          class="provider-card"
          :class="{ 'is-active': form.provider === p.provider }"
          @click="selectProvider(p.provider)"
        >
          <span class="provider-label">{{ p.label }}</span>
          <el-tag size="small" effect="plain">{{ resolvedProtocolOf(p) }}</el-tag>
          <span v-if="p.has_instance" class="green-dot" title="已有实例" />
          <span class="provider-meta">{{ p.instance_count }} 实例</span>
        </button>
        <div v-if="providersForType.length === 0" class="wiz-empty">
          暂无厂商支持该类型（目录按真实能力声明）
        </div>
      </div>
    </div>

    <!-- ③ 实例与模型 -->
    <div v-if="form.provider" class="wiz-section">
      <p class="wiz-step"><span class="wiz-no">③</span> 实例与模型</p>

      <el-form label-width="92px" class="wiz-form">
        <el-form-item label="实例">
          <el-radio-group v-model="instanceMode">
            <el-radio-button
              v-for="inst in instancesForProvider"
              :key="inst.id"
              :value="String(inst.id)"
              >{{ inst.name }}</el-radio-button
            >
            <el-radio-button value="__new__">+ 新建实例</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <template v-if="isNewInstance">
          <el-form-item label="实例名称" required>
            <el-input v-model="newInstanceForm.name" placeholder="如 主账号 / 备用 / 高并发" />
          </el-form-item>
          <el-form-item v-if="targetProvider?.base_url_required" label="Base URL" required>
            <el-input v-model="newInstanceForm.base_url" :placeholder="targetProvider?.base_url || 'http://localhost:11434'" />
            <div class="wiz-tip">自建/本地接入，Base URL 必填</div>
          </el-form-item>
          <el-form-item v-else-if="!targetProvider?.api_key_required" label="Base URL">
            <el-input v-model="newInstanceForm.base_url" placeholder="http://localhost:11434" />
          </el-form-item>
          <el-form-item v-if="targetProvider?.api_key_required" label="API Key" required>
            <el-input v-model="newInstanceForm.api_key" type="password" show-password placeholder="sk-..." />
          </el-form-item>
          <el-form-item v-else label="API Key">
            <el-input v-model="newInstanceForm.api_key" type="password" show-password placeholder="该厂商无需 API Key，可留空" />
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
                placeholder='JSON：{"timeout": 60}；留空继承实例级配置'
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
 * 添加模型向导：按 数据类型 × 协议/厂商 驱动的注册主入口。
 *
 * ① 类型卡片（6 类，选中显能力提示）→ ② 由目录白名单过滤出承接该类型的
 * 协议/厂商（显示该类型实际协议，type_protocols 下发）→ ③ 选已有实例或
 * 内联新建（按厂商要求显隐 Base URL/API Key）+ 模型名 → 注册。
 * 实例卡片内的 [+ 添加模型] 保留为快捷路径（预选实例跳过①②）。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { userApi } from '@/api/user'
import type { ModelInstance, ModelProviderInfo, ModelType } from '@/api/types'
import {
  MODEL_TYPE_HINTS,
  MODEL_TYPE_LABELS,
  MODEL_TYPE_ORDER,
  parseExtraConfigJson,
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

const form = ref<{ model_type: ModelType | ''; provider: string; model: string }>({
  model_type: '',
  provider: '',
  model: '',
})
const instanceMode = ref<string>('__new__')
const newInstanceForm = ref({ name: '', base_url: '', api_key: '' })
const showAdvanced = ref(false)
const extraConfigStr = ref('')
const submitting = ref(false)

const targetProvider = computed<ModelProviderInfo | null>(
  () => props.providers.find((p) => p.provider === form.value.provider) ?? null,
)

const isNewInstance = computed(() => instanceMode.value === '__new__')

/** 承接所选类型的厂商（目录白名单过滤，保持声明顺序） */
const providersForType = computed(() =>
  form.value.model_type
    ? props.providers.filter((p) => p.model_types.includes(form.value.model_type as ModelType))
    : [],
)

const instancesForProvider = computed(() =>
  props.instances.filter((i) => i.provider === form.value.provider),
)

const canSubmit = computed(() => {
  if (!form.value.model_type || !form.value.provider || !form.value.model.trim()) return false
  if (isNewInstance.value) {
    if (!newInstanceForm.value.name.trim()) return false
    if (targetProvider.value?.base_url_required && !newInstanceForm.value.base_url.trim()) return false
    if (targetProvider.value?.api_key_required && !newInstanceForm.value.api_key.trim()) return false
  } else if (!instancesForProvider.value.some((i) => String(i.id) === instanceMode.value)) {
    return false
  }
  return true
})

/** 该类型实际使用的协议（type_protocols 覆盖，未列出走主协议） */
function resolvedProtocolOf(p: ModelProviderInfo | null): string {
  if (!p || !form.value.model_type) return p?.protocol ?? ''
  return p.type_protocols?.[form.value.model_type as ModelType] ?? p.protocol
}

function selectType(t: ModelType) {
  form.value.model_type = t
  // 类型切换可能使当前厂商失配，重置②③
  if (form.value.provider && !providersForType.value.some((p) => p.provider === form.value.provider)) {
    form.value.provider = ''
    instanceMode.value = '__new__'
  }
}

function selectProvider(key: string) {
  form.value.provider = key
  const existing = props.instances.filter((i) => i.provider === key)
  instanceMode.value = existing[0] ? String(existing[0].id) : '__new__'
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      form.value = { model_type: '', provider: '', model: '' }
      instanceMode.value = '__new__'
      newInstanceForm.value = { name: '', base_url: '', api_key: '' }
      showAdvanced.value = false
      extraConfigStr.value = ''
      // 类型区块「绑定」入口：预选类型直达②协议/厂商
      if (props.initialType) selectType(props.initialType)
    }
  },
)

async function submit() {
  if (!form.value.model_type || !form.value.provider) return
  let extra: Record<string, unknown> | undefined
  try {
    extra = parseExtraConfigJson(extraConfigStr.value)
  } catch {
    return
  }
  submitting.value = true
  try {
    let instanceId: number
    if (isNewInstance.value) {
      const inst = await userApi.createModelInstance({
        provider: form.value.provider,
        name: newInstanceForm.value.name.trim(),
        base_url: newInstanceForm.value.base_url.trim() || undefined,
        api_key: newInstanceForm.value.api_key.trim() || undefined,
      })
      instanceId = inst.id
    } else {
      instanceId = Number(instanceMode.value)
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

.wiz-resolved {
  margin-left: auto;
  font-weight: var(--weight-normal);
  font-size: var(--text-sm);
  color: var(--color-text-muted);
}

.wiz-resolved code {
  color: var(--color-primary);
  font-family: var(--font-mono, Menlo, Consolas, monospace);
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
  flex-wrap: wrap;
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
}

.green-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--color-success, #67c23a);
}

.provider-meta {
  font-size: 12px;
  color: var(--color-text-faint);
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

.wiz-empty {
  padding: var(--space-3);
  color: var(--color-text-faint);
  font-size: var(--text-sm);
}
</style>
