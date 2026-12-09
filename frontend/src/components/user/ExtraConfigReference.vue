<template>
  <div class="extra-ref">
    <div class="ref-head">
      <span class="ref-title">可用配置键（{{ MODEL_TYPE_LABELS[modelType] }}）</span>
      <el-button
        v-if="supportsExtraConfig(modelType)"
        link
        type="primary"
        size="small"
        @click="emit('insert-template', extraConfigTemplate(modelType))"
        >插入 JSON 模板</el-button
      >
    </div>
    <template v-if="supportsExtraConfig(modelType)">
      <div v-for="f in EXTRA_CONFIG_DOCS[modelType]" :key="f.key" class="ref-row">
        <code class="ref-key">{{ f.key }}</code>
        <span class="ref-type">{{ f.type }}</span>
        <span v-if="f.default !== undefined" class="ref-default">默认 {{ f.default }}</span>
        <span class="ref-desc">
          {{ f.desc }}<template v-if="f.note">（{{ f.note }}）</template>
        </span>
      </div>
    </template>
    <p v-else class="ref-none">该类型不支持扩展配置（相关参数在知识库解析配置中设置）</p>
  </div>
</template>

<script setup lang="ts">
/**
 * 扩展配置键参考：按数据类型列出可用键/类型/默认/说明，并提供一键插入
 * JSON 模板（写入建议默认值）。数据源 extraConfigDocs 与后端消费点同源审计。
 */
import type { ModelType } from '@/api/types'
import { MODEL_TYPE_LABELS } from './modelDisplay'
import {
  EXTRA_CONFIG_DOCS,
  extraConfigTemplate,
  supportsExtraConfig,
} from './extraConfigDocs'

defineProps<{ modelType: ModelType }>()

const emit = defineEmits<{ 'insert-template': [template: string] }>()
</script>

<style scoped>
.extra-ref {
  margin-top: var(--space-2);
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--color-border-light, var(--color-border));
  border-radius: var(--radius-lg);
  background: var(--color-bg-card-elevated, transparent);
}

.ref-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: var(--space-1);
}

.ref-title {
  font-size: 12px;
  font-weight: var(--weight-semibold);
  color: var(--color-text-secondary);
}

.ref-row {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  font-size: 12px;
  line-height: 1.6;
}

.ref-key {
  font-family: var(--font-mono, Menlo, Consolas, monospace);
  color: var(--color-primary);
  flex-shrink: 0;
}

.ref-type {
  color: var(--color-text-faint);
  flex-shrink: 0;
}

.ref-default {
  color: var(--color-text-faint);
  flex-shrink: 0;
}

.ref-desc {
  color: var(--color-text-muted);
}

.ref-none {
  margin: 0;
  font-size: var(--text-sm);
  color: var(--color-text-faint);
}
</style>
