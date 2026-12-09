<template>
  <div class="ec-form">
    <!-- 模式切换：结构化表单 / JSON 编辑（高级用户） -->
    <div class="ec-head">
      <el-radio-group v-model="editMode" size="small">
        <el-radio-button value="form">表单</el-radio-button>
        <el-radio-button value="json">JSON</el-radio-button>
      </el-radio-group>
      <el-button
        v-if="editMode === 'form' && fields.length > 0"
        link
        type="info"
        size="small"
        @click="resetToDefaults"
        >填入默认值</el-button
      >
    </div>

    <!-- 结构化表单 -->
    <template v-if="editMode === 'form'">
      <div v-if="fields.length === 0" class="ec-none">
        该类型不支持扩展配置（相关参数在知识库解析配置中设置）
      </div>
      <div v-for="f in fields" :key="f.key" class="ec-row">
        <div class="ec-key-line">
          <code class="ec-key">{{ f.key }}</code>
          <span v-if="f.note" class="ec-note">{{ f.note }}</span>
        </div>
        <el-switch
          v-if="f.type === 'boolean'"
          :model-value="boolVal(f.key)"
          @update:model-value="(v: boolean) => setKey(f.key, v)"
        />
        <el-input-number
          v-else-if="f.type === 'number'"
          :model-value="numVal(f.key)"
          :placeholder="f.default !== undefined ? String(f.default) : '未设置'"
          controls-position="right"
          style="width: 160px"
          @update:model-value="(v: number | null) => setKey(f.key, v)"
        />
        <el-select
          v-else-if="f.enum"
          :model-value="strVal(f.key)"
          clearable
          placeholder="未设置"
          style="width: 200px"
          @update:model-value="(v: string | null) => setKey(f.key, v)"
        >
          <el-option v-for="opt in f.enum" :key="opt" :label="opt" :value="opt" />
        </el-select>
        <el-input
          v-else
          :model-value="strVal(f.key)"
          :placeholder="f.default !== undefined ? String(f.default) : '未设置'"
          clearable
          @update:model-value="(v: string) => setKey(f.key, v)"
        />
        <span class="ec-desc">{{ f.desc }}</span>
      </div>
    </template>

    <!-- JSON 编辑 -->
    <template v-else>
      <el-input
        v-model="jsonStr"
        type="textarea"
        :rows="6"
        placeholder='JSON：{"timeout": 90}'
      />
      <p v-if="jsonError" class="ec-error">{{ jsonError }}</p>
    </template>
  </div>
</template>

<script setup lang="ts">
/**
 * 扩展配置结构化管理表单：按数据类型渲染字段（布尔→开关/数字→数字框/
 * 枚举→下拉/字符串→输入框），回填已有值；未知键透传不丢失。
 * JSON 模式与表单双向同步（非法 JSON 阻断切换）。
 */
import { computed, ref, watch } from 'vue'
import { EXTRA_CONFIG_DOCS, supportsExtraConfig } from './extraConfigDocs'
import type { ModelType } from '@/api/types'

const props = defineProps<{
  modelType: ModelType
  /** 当前扩展配置（编辑时回填；注册时通常为空） */
  modelValue?: Record<string, unknown> | null
}>()

const emit = defineEmits<{ 'update:modelValue': [v: Record<string, unknown> | null] }>()

const editMode = ref<'form' | 'json'>('form')
const jsonStr = ref('')
const jsonError = ref('')

/** 已知键的值（undefined = 未设置，不落盘）；未知键透传保真 */
const knownValues = ref<Record<string, unknown>>({})
const unknownKeys = ref<Record<string, unknown>>({})

const fields = computed(() => EXTRA_CONFIG_DOCS[props.modelType] ?? [])
const supported = computed(() => supportsExtraConfig(props.modelType))

function rebuildFromModelValue() {
  const src = props.modelValue ?? {}
  const known: Record<string, unknown> = {}
  const unknown: Record<string, unknown> = {}
  const fieldKeys = new Set(fields.value.map((f) => f.key))
  for (const [k, v] of Object.entries(src)) {
    if (fieldKeys.has(k)) known[k] = v
    else unknown[k] = v
  }
  knownValues.value = known
  unknownKeys.value = unknown
  jsonStr.value = Object.keys(src).length > 0 ? JSON.stringify(src, null, 2) : ''
  jsonError.value = ''
}

function buildAndEmit() {
  const merged: Record<string, unknown> = { ...unknownKeys.value }
  for (const [k, v] of Object.entries(knownValues.value)) {
    if (v !== undefined) merged[k] = v
  }
  emit('update:modelValue', Object.keys(merged).length > 0 ? merged : null)
}

function setKey(key: string, v: unknown) {
  knownValues.value = { ...knownValues.value, [key]: v }
  buildAndEmit()
}

function boolVal(key: string): boolean {
  return knownValues.value[key] === true
}
function numVal(key: string): number | null {
  const v = knownValues.value[key]
  return typeof v === 'number' ? v : null
}
function strVal(key: string): string | undefined {
  const v = knownValues.value[key]
  return typeof v === 'string' ? v : undefined
}

function resetToDefaults() {
  const next = { ...knownValues.value }
  for (const f of fields.value) {
    if (f.default !== undefined) next[f.key] = f.default
  }
  knownValues.value = next
  buildAndEmit()
}

// 切模式：表单 → JSON 序列化当前合并结果；JSON → 反解析（非法则阻断并提示）
watch(editMode, (mode) => {
  if (mode === 'json') {
    const merged: Record<string, unknown> = { ...unknownKeys.value }
    for (const [k, v] of Object.entries(knownValues.value)) {
      if (v !== undefined) merged[k] = v
    }
    jsonStr.value = Object.keys(merged).length > 0 ? JSON.stringify(merged, null, 2) : ''
    jsonError.value = ''
  } else {
    try {
      const parsed = jsonStr.value.trim() ? JSON.parse(jsonStr.value) : {}
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
        throw new Error('顶层必须是对象')
      }
      applyParsed(parsed as Record<string, unknown>)
      jsonError.value = ''
    } catch (e) {
      jsonError.value = `JSON 无效，停留在 JSON 模式：${(e as Error).message}`
      editMode.value = 'json'
    }
  }
})

function applyParsed(parsed: Record<string, unknown>) {
  const fieldKeys = new Set(fields.value.map((f) => f.key))
  const known: Record<string, unknown> = {}
  const unknown: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(parsed)) {
    if (fieldKeys.has(k)) known[k] = v
    else unknown[k] = v
  }
  knownValues.value = known
  unknownKeys.value = unknown
  buildAndEmit()
}

// 外部值变化（编辑对话框打开回填）→ 重建
watch(
  () => [props.modelType, props.modelValue] as const,
  () => rebuildFromModelValue(),
  { immediate: true },
)

void supported
</script>

<style scoped>
.ec-form {
  width: 100%;
}

.ec-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}

.ec-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-1) 0;
}

.ec-key-line {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  width: 240px;
  flex-shrink: 0;
}

.ec-key {
  font-family: var(--font-mono, Menlo, Consolas, monospace);
  font-size: 12.5px;
  color: var(--color-primary);
}

.ec-note {
  font-size: 11px;
  color: var(--color-text-faint);
}

.ec-desc {
  font-size: 12px;
  color: var(--color-text-muted);
  flex: 1;
  min-width: 160px;
}

.ec-none {
  font-size: var(--text-sm);
  color: var(--color-text-faint);
  padding: var(--space-2) 0;
}

.ec-error {
  margin: var(--space-1) 0 0;
  font-size: var(--text-sm);
  color: var(--el-color-danger);
}
</style>
