<script setup lang="ts">
/**
 * 扩展配置参数说明：动作行入口按钮 + 独立弹窗（append-to-body 嵌套于注册/编辑对话框之上）。
 *
 * 数据源 extraConfigDocs.extraConfigFields 与后端客户端源码反向对齐——
 * 后端不认识的键静默忽略，因此这里展示的即真实生效的参数全集。
 * 分组顺序 = EXTRA_CONFIG_GROUPS 声明序；未标 group 的键归入「其他」。
 * 弹窗内两栏排版：左栏键名/类型/默认值，右栏说明/备注；键名点击复制。
 */
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Check, Document, DocumentCopy } from '@element-plus/icons-vue'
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

const visible = ref(false)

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
  <template v-if="supported">
    <el-button class="ref-trigger" size="small" @click="visible = true">
      <el-icon class="ref-trigger-icon"><Document /></el-icon>
      <span>参数说明</span>
    </el-button>
    <el-dialog
      v-model="visible"
      append-to-body
      :title="`参数说明（${fields.length} 项 · 点键名可复制）`"
      width="720px"
      destroy-on-close
    >
      <div class="ref-dialog-body">
        <template v-for="group in groups" :key="group.key">
          <div class="ref-group-title">
            {{ group.label }}<span class="ref-group-count">{{ group.fields.length }}</span>
          </div>
          <table class="ref-table">
            <thead>
              <tr>
                <th class="col-key">键名</th>
                <th class="col-type">类型</th>
                <th class="col-default">默认值</th>
                <th class="col-desc">说明</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="f in group.fields" :key="f.key">
                <td class="col-key">
                  <button
                    type="button"
                    class="ref-key"
                    :class="{ 'is-copied': copiedKey === f.key }"
                    :aria-label="`复制参数名 ${f.key}`"
                    :title="`点击复制：${f.key}`"
                    @click="copyKey(f.key)"
                  >
                    <el-icon class="ref-key-icon"><Check v-if="copiedKey === f.key" /><DocumentCopy v-else /></el-icon>
                    <span class="ref-key-name">{{ f.key }}</span>
                    <Transition name="ref-copied">
                      <span v-if="copiedKey === f.key" class="ref-copied">已复制</span>
                    </Transition>
                  </button>
                </td>
                <td class="col-type">{{ typeName(f.type) }}</td>
                <td class="col-default">
                  <code v-if="f.default !== undefined">{{ defaultText(f.default) }}</code>
                  <span v-else class="ref-optional">按需声明</span>
                </td>
                <td class="col-desc">
                  <div class="ref-desc">{{ f.desc }}</div>
                  <div v-if="f.note" class="ref-note">{{ f.note }}</div>
                  <div v-if="f.enum" class="ref-enum">
                    <span class="ref-enum-label">取值</span>
                    <code v-for="v in f.enum" :key="v">{{ v }}</code>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </template>
      </div>
    </el-dialog>
  </template>
</template>

<style scoped>
/* 动作行入口：与「填入默认值 / 格式化 JSON」同排的带框小按钮 */
.ref-trigger-icon {
  font-size: 13px;
}

/* 弹窗内容：限高滚动，长清单不撑破弹窗 */
.ref-dialog-body {
  max-height: 62vh;
  overflow-y: auto;
  margin-right: -6px;
  padding-right: 6px;
}

/* 分组标题：accent 刻度 + 条目计数，起扫读锚点作用 */
.ref-group-title {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 18px 0 6px;
  font-size: 12.5px;
  font-weight: var(--weight-semibold);
  color: var(--el-text-color-primary);
}

.ref-group-title:first-of-type {
  margin-top: 4px;
}

.ref-group-title::before {
  content: '';
  width: 3px;
  height: 11px;
  border-radius: 2px;
  background: var(--el-color-primary);
  opacity: 0.55;
}

.ref-group-count {
  font-size: 11px;
  font-weight: var(--weight-normal);
  color: var(--el-text-color-secondary);
}

/* 参数表：真表格列对齐——键名 168 / 类型 56 / 默认值 128 / 说明自适应 */
.ref-table {
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
  table-layout: fixed;
}

.ref-table th {
  padding: 7px 12px;
  background: var(--el-fill-color-light);
  font-size: 11px;
  font-weight: var(--weight-medium);
  text-align: left;
  color: var(--el-text-color-secondary);
  border-bottom: 1px solid var(--el-border-color);
}

.ref-table th:first-child {
  border-top-left-radius: var(--radius-sm);
}

.ref-table th:last-child {
  border-top-right-radius: var(--radius-sm);
}

.ref-table th.col-key {
  width: 200px;
}

.ref-table th.col-type {
  width: 56px;
}

.ref-table th.col-default {
  width: 128px;
}

.ref-table td {
  padding: 10px 12px;
  vertical-align: top;
  border-bottom: 1px solid var(--el-border-color-extra-light);
}

.ref-table tbody tr:last-child td {
  border-bottom: none;
}

.ref-table tbody tr {
  transition: background 0.15s;
}

.ref-table tbody tr:hover {
  background: var(--el-fill-color-lighter);
}

/* 类型列：纯文字弱化，不与键名 chip 抢视觉 */
.ref-table td.col-type {
  font-size: 11.5px;
  color: var(--el-text-color-secondary);
}

/* 默认值列：mono 代码 chip，与中文说明的字体区分 */
.ref-table td.col-default code {
  display: inline-block;
  max-width: 100%;
  font-family: var(--font-mono);
  font-size: 11px;
  line-height: 16px;
  padding: 1px 5px;
  border-radius: 3px;
  background: var(--el-fill-color);
  word-break: break-all;
  white-space: normal;
}

.ref-optional {
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

/* 键名 chip：hover 浮现复制图标，复制成功整 chip 转绿 + 已复制 */
.ref-key {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
  padding: 1px 7px;
  border: none;
  border-radius: var(--radius-sm);
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 18px;
  cursor: copy;
  transition: background 0.15s, color 0.15s;
}

.ref-key:hover {
  background: var(--el-color-primary-light-8);
}

.ref-key:focus-visible {
  outline: 1px solid var(--el-color-primary);
  outline-offset: 1px;
}

.ref-key-icon {
  font-size: 12px;
  opacity: 0;
  transition: opacity 0.15s;
}

.ref-key:hover .ref-key-icon,
.ref-key:focus-visible .ref-key-icon,
.ref-key.is-copied .ref-key-icon {
  opacity: 1;
}

.ref-key.is-copied {
  background: var(--el-color-success-light-9);
  color: var(--el-color-success);
}

.ref-key-name {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.ref-copied {
  font-size: 11px;
}

.ref-copied-enter-active {
  transition: opacity 0.15s ease, transform 0.15s ease;
}

.ref-copied-enter-from {
  opacity: 0;
  transform: translateX(-4px);
}

.ref-copied-leave-active {
  display: none;
}

.ref-desc {
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--el-text-color-regular);
}

/* 补充说明：弱化小字，与主说明分层 */
.ref-note {
  margin-top: 4px;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--el-text-color-secondary);
}

/* 枚举取值行：mono chip 并排 */
.ref-enum {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 6px;
}

.ref-enum-label {
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.ref-enum code {
  font-family: var(--font-mono);
  font-size: 11px;
  line-height: 16px;
  padding: 0 5px;
  border-radius: 3px;
  background: var(--el-fill-color);
}
</style>
