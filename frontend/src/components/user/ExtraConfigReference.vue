<script setup lang="ts">
/**
 * 扩展配置参数说明面板：按用途分节展示全部合法键（键/类型/默认值/说明）。
 *
 * 数据源 extraConfigDocs.extraConfigFields 与后端客户端源码反向对齐——
 * 后端不认识的键静默忽略，因此这里展示的即真实生效的参数全集。
 * 分组顺序 = EXTRA_CONFIG_GROUPS 声明序；未标 group 的键归入「其他」。
 * 折叠面板默认收起，不挤占对话框空间；「填入默认值」只填带默认值的键，
 * 选择性声明键（能力声明/透传口袋）以说明文案引导。
 */
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  EXTRA_CONFIG_GROUPS,
  extraConfigFields,
  supportsExtraConfig,
  type ExtraConfigField,
} from './extraConfigDocs'
import type { ModelType } from '@/api/types'

const props = defineProps<{
  modelType: ModelType | ''
  protocol?: string
}>()

const supported = computed(
  () => !!props.modelType && supportsExtraConfig(props.modelType as ModelType),
)
const fields = computed<ExtraConfigField[]>(() =>
  supported.value
    ? extraConfigFields(props.modelType as ModelType, props.protocol || undefined)
    : [],
)

/** 分组分节：组序按 EXTRA_CONFIG_GROUPS，未标 group 的键落「其他」并置尾 */
const groups = computed<{ key: string; label: string; fields: ExtraConfigField[] }[]>(() => {
  const buckets = new Map<string, ExtraConfigField[]>()
  for (const f of fields.value) {
    const key = f.group ?? 'other'
    if (!buckets.has(key)) buckets.set(key, [])
    buckets.get(key)!.push(f)
  }
  const ordered: { key: string; label: string; fields: ExtraConfigField[] }[] = []
  for (const g of EXTRA_CONFIG_GROUPS) {
    const fs = buckets.get(g.key)
    if (fs?.length) ordered.push({ key: g.key, label: g.label, fields: fs })
    buckets.delete(g.key)
  }
  for (const [key, fs] of buckets) {
    ordered.push({ key, label: '其他', fields: fs })
  }
  return ordered
})

const TYPE_LABELS: Record<ExtraConfigField['type'], string> = {
  boolean: '布尔',
  number: '数字',
  string: '字符串',
  object: '对象',
}
const typeName = (t: ExtraConfigField['type']) => TYPE_LABELS[t]
const defaultText = (d: ExtraConfigField['default']) =>
  d === null ? 'null' : typeof d === 'object' ? JSON.stringify(d) : String(d)

/** 复制键名到剪贴板（用户手动往 JSON 里补键时的高频动作） */
const copiedKey = ref('')
async function copyKey(key: string) {
  try {
    await navigator.clipboard.writeText(key)
    copiedKey.value = key
    setTimeout(() => (copiedKey.value = ''), 1200)
  } catch {
    ElMessage.warning('复制失败，请手动选择键名复制')
  }
}
</script>

<template>
  <el-collapse v-if="supported" class="extra-config-reference">
    <el-collapse-item :title="`参数说明（${fields.length} 项 · 点键名可复制）`" name="reference">
      <template v-for="group in groups" :key="group.key">
        <div class="ref-group-title">{{ group.label }}</div>
        <div v-for="f in group.fields" :key="f.key" class="ref-row">
          <div class="ref-row-head">
            <button
              type="button"
              class="ref-key"
              :aria-label="`复制参数名 ${f.key}`"
              :title="`点击复制：${f.key}`"
              @click="copyKey(f.key)"
            >
              {{ f.key }}
              <span v-if="copiedKey === f.key" class="ref-copied">已复制</span>
            </button>
            <span class="ref-type">{{ typeName(f.type) }}</span>
            <span v-if="f.default !== undefined" class="ref-default">
              默认 <code>{{ defaultText(f.default) }}</code>
            </span>
            <span v-else class="ref-optional">按需声明</span>
          </div>
          <div class="ref-desc">{{ f.desc }}</div>
          <div v-if="f.note" class="ref-note">{{ f.note }}</div>
          <div v-if="f.enum" class="ref-note">取值：{{ f.enum.join(' / ') }}</div>
        </div>
      </template>
    </el-collapse-item>
  </el-collapse>
</template>

<style scoped>
.extra-config-reference {
  margin-top: 6px;
}

.ref-group-title {
  margin: 10px 0 4px;
  font-size: 12px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.ref-group-title:first-of-type {
  margin-top: 0;
}

.ref-row {
  padding: 7px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
}

.ref-row:last-of-type {
  border-bottom: none;
}

.ref-row-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ref-key {
  font-family: monospace;
  font-size: 12px;
  color: var(--el-color-primary);
  background: none;
  border: none;
  padding: 0;
  cursor: copy;
}

.ref-key:hover {
  text-decoration: underline;
}

.ref-copied {
  color: var(--el-color-success);
  font-size: 11px;
  margin-left: 4px;
}

.ref-type {
  font-size: 11px;
  color: var(--el-text-color-secondary);
  border: 1px solid var(--el-border-color);
  border-radius: 3px;
  padding: 0 4px;
}

.ref-default {
  font-size: 12px;
  color: var(--el-text-color-regular);
}

.ref-default code {
  font-family: monospace;
}

.ref-optional {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.ref-desc {
  font-size: 12px;
  color: var(--el-text-color-regular);
  line-height: 1.5;
  margin-top: 2px;
}

.ref-note {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  line-height: 1.5;
}
</style>
