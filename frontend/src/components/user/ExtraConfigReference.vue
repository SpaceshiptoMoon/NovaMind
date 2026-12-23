<script setup lang="ts">
/**
 * 扩展配置参数说明面板：按 模型类型×协议 列出全部合法键（键/类型/默认值/说明）。
 *
 * 数据源 extraConfigDocs.extraConfigFields 与后端客户端源码反向对齐——
 * 后端不认识的键静默忽略，因此这里展示的即真实生效的参数全集。
 * 折叠面板默认收起，不挤占对话框空间；「填入默认值」只填带默认值的键，
 * 选择性声明键（能力声明/透传口袋）以说明文案引导。
 */
import { computed } from 'vue'
import { extraConfigFields, supportsExtraConfig, type ExtraConfigField } from './extraConfigDocs'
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

const TYPE_LABELS: Record<ExtraConfigField['type'], string> = {
  boolean: '布尔',
  number: '数字',
  string: '字符串',
  object: '对象',
}
const typeName = (t: ExtraConfigField['type']) => TYPE_LABELS[t]
const defaultText = (d: ExtraConfigField['default']) =>
  typeof d === 'object' ? JSON.stringify(d) : String(d)
</script>

<template>
  <el-collapse v-if="supported" class="extra-config-reference">
    <el-collapse-item :title="`支持的参数（${fields.length} 项）`" name="reference">
      <el-table :data="fields" size="small">
        <el-table-column prop="key" label="参数" width="170">
          <template #default="{ row }">
            <code class="ref-key">{{ row.key }}</code>
          </template>
        </el-table-column>
        <el-table-column label="类型" width="64">
          <template #default="{ row }">{{ typeName(row.type) }}</template>
        </el-table-column>
        <el-table-column label="默认值" width="110">
          <template #default="{ row }">
            <span v-if="row.default !== undefined" class="ref-default">{{ defaultText(row.default) }}</span>
            <span v-else class="ref-optional">按需声明</span>
          </template>
        </el-table-column>
        <el-table-column label="说明">
          <template #default="{ row }">
            <div>{{ row.desc }}</div>
            <div v-if="row.note" class="ref-note">{{ row.note }}</div>
            <div v-if="row.enum" class="ref-note">取值：{{ row.enum.join(' / ') }}</div>
          </template>
        </el-table-column>
      </el-table>
    </el-collapse-item>
  </el-collapse>
</template>

<style scoped>
.extra-config-reference {
  margin-top: 6px;
}

.ref-key {
  font-family: monospace;
  font-size: 12px;
}

.ref-default {
  font-family: monospace;
  font-size: 12px;
}

.ref-optional {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.ref-note {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  line-height: 1.5;
}
</style>
