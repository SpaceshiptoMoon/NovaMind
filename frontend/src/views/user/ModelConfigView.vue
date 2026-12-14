<template>
  <div class="model-config-view">
    <div class="page-header">
      <div>
        <p class="eyebrow">Model Settings</p>
        <h2>模型管理</h2>
        <p class="desc">按数据类型注册模型：选协议（OpenAI 兼容/Anthropic/Ollama/Qwen 视频等）→ 填端点凭据 → 绑定模型</p>
      </div>
      <div class="header-actions">
        <el-button type="primary" @click="openWizardForType(null)">+ 添加模型</el-button>
        <el-button @click="instancesVisible = true">实例管理</el-button>
        <el-button @click="fetchAll" :loading="loading">刷新</el-button>
      </div>
    </div>

    <el-tabs v-model="activeTab" class="config-tabs">
      <el-tab-pane label="模型服务" name="models" />
      <el-tab-pane label="搜索引擎" name="search" />
    </el-tabs>

    <!-- 模型服务：按数据类型（类型 → 支持协议 → 绑定的模型配置） -->
    <template v-if="activeTab === 'models'">
      <ModelByTypeView
        :providers="providers"
        :instances="instances"
        :legacy-configs="legacyConfigs"
        :instance-names="instanceNames"
        @bind="openWizardForType"
        @test="handleTestSavedModel"
        @edit="openModelEdit"
        @delete="handleDeleteModel"
        @set-default="handleSetDefaultRow"
      />
    </template>

    <!-- 搜索引擎（原样抽出，行为不变） -->
    <SearchEngineSection v-else />

    <!-- 实例管理：列出模型服务实例（端点），支持删除（其下模型由后端先删/迁移） -->
    <el-dialog v-model="instancesVisible" title="实例管理" width="600px">
      <el-empty v-if="!instances.length" description="暂无模型服务实例" :image-size="72" />
      <div v-for="inst in instances" :key="inst.id" class="inst-row">
        <div class="inst-info">
          <span class="inst-name">{{ inst.label || inst.name }}</span>
          <span class="inst-meta">{{ inst.protocol }} · {{ inst.base_url || '—' }}</span>
        </div>
        <el-button size="small" type="danger" plain @click="handleDeleteInstance(inst)">
          删除
        </el-button>
      </div>
      <p class="inst-tip">删除实例时，其下绑定的模型配置会被一并删除或迁移（后端处理）</p>
    </el-dialog>

    <!-- 模型编辑对话框：模型名 + 端点凭据（Base URL/API Key，留空 = 不修改）+ 扩展配置 -->
    <el-dialog v-model="modelDialogVisible" title="编辑模型" width="520px" destroy-on-close>
      <el-form ref="modelFormRef" :model="modelForm" :rules="modelFormRules" label-width="100px">
        <el-form-item label="模型名称" prop="model">
          <el-input v-model="modelForm.model" />
        </el-form-item>
        <el-form-item label="Base URL">
          <el-input v-model="modelForm.base_url" placeholder="https://..." />
        </el-form-item>
        <el-form-item label="API Key">
          <el-input
            v-model="modelForm.api_key"
            type="password"
            show-password
            placeholder="留空 = 不修改"
          />
        </el-form-item>
        <el-form-item label="扩展配置">
          <el-input
            v-model="modelExtraStr"
            type="textarea"
            :rows="6"
            :placeholder="advancedPlaceholder"
          />
          <div class="advanced-actions">
            <el-button
              v-if="editingModel && supportsExtraConfig(editingModel.model_type)"
              link
              type="info"
              size="small"
              @click="modelExtraStr = extraConfigTemplate(editingModel.model_type)"
              >填入默认值</el-button
            >
            <span v-if="editingModel && !supportsExtraConfig(editingModel.model_type)" class="form-tip">
              该类型不支持扩展配置
            </span>
            <span class="form-tip">可选项；JSON 键为该类型的合法扩展配置（背景占位为默认值参考）</span>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="modelDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="modelSubmitLoading" @click="handleSubmitModelEdit"
          >保存</el-button
        >
      </template>
    </el-dialog>

    <!-- 连接测试结果 -->
    <el-dialog v-model="testResultVisible" title="连接测试结果" width="420px">
      <el-result v-if="testResult" :icon="testResult.success ? 'success' : 'error'" :title="testResult.message">
        <template #sub-title>
          <p v-if="testResult.latency_ms != null">延迟: {{ testResult.latency_ms.toFixed(1) }} ms</p>
          <p v-if="testResult.detected_dimension != null">
            检测到向量维度: {{ testResult.detected_dimension }}
          </p>
        </template>
      </el-result>
    </el-dialog>

    <!-- 添加模型向导：数据类型 × 协议 → 端点 → 模型名 -->
    <ModelAddWizard
      v-model="wizardVisible"
      :providers="providers"
      :instances="instances"
      :initial-type="wizardInitialType"
      @registered="fetchAll"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * 模型管理页：按数据类型注册（类型 → 支持协议 → 绑定的模型配置）。
 *
 * 对应路由 /home/settings/models。主视图 ModelByTypeView 顶部类型分类胶囊
 * 切换单类型页面；「+ 绑定模型配置」打开 ModelAddWizard 向导（类型预选，
 * 协议卡片驱动，端点按主协议归组复用或内联新建）。经典配置（内联凭据行）
 * 并入对应类型页面展示。搜索引擎 Tab 由 SearchEngineSection 承载。
 * 凭据永不在前端持有明文：模型行「测试」走按 ID 的服务端测试端点。
 */
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { FormInstance, FormRules } from 'element-plus'
import { userApi } from '@/api/user'
import { MODEL_TYPE_LABELS, parseExtraConfigJson } from '@/components/user'
import { extraConfigTemplate, supportsExtraConfig } from '@/components/user/extraConfigDocs'
import ModelAddWizard from '@/components/user/ModelAddWizard.vue'
import ModelByTypeView from '@/components/user/ModelByTypeView.vue'

import SearchEngineSection from '@/components/user/SearchEngineSection.vue'
import type {
  ModelConfig,
  ModelConfigTestResponse,
  ModelInstance,
  ModelProviderInfo,
  ModelType,
} from '@/api/types'

type TabName = 'models' | 'search'
const activeTab = ref<TabName>('models')

/** 添加模型向导（类型×协议驱动的主注册入口） */
const wizardVisible = ref(false)
const wizardInitialType = ref<ModelType | null>(null)

function openWizardForType(t: ModelType | null) {
  wizardInitialType.value = t
  wizardVisible.value = true
}

/** 实例 id → 展示名（端点名），供类型视图归属列 */
const instanceNames = computed<Record<number, string>>(() =>
  Object.fromEntries(instances.value.map((i) => [i.id, i.name])),
)

// ===================== 数据加载 =====================

const loading = ref(false)
const providers = ref<ModelProviderInfo[]>([])
const instances = ref<ModelInstance[]>([])
/** 经典配置（instance_id 为空的内联凭据行，正常经回填应趋零） */
const legacyConfigs = ref<ModelConfig[]>([])

async function fetchAll() {
  loading.value = true
  try {
    const [providerResp, instanceResp, configResp] = await Promise.all([
      userApi.getModelProviders(),
      userApi.getModelInstances(),
      userApi.getModelConfigs(),
    ])
    providers.value = providerResp.items
    instances.value = instanceResp.items
    legacyConfigs.value = configResp.items.filter((c) => c.instance_id == null)
  } finally {
    loading.value = false
  }
}

// ===================== 模型行操作 =====================

const testResult = ref<ModelConfigTestResponse | null>(null)
const testResultVisible = ref(false)

// ===== 实例管理 =====
const instancesVisible = ref(false)
const instanceDeleting = ref<number | null>(null)

/** 删除实例：confirm 后调后端（其下模型先删/迁移），成功后整页刷新 */
async function handleDeleteInstance(inst: ModelInstance) {
  try {
    await ElMessageBox.confirm(
      `确定删除实例「${inst.label || inst.name}」？其下绑定的模型配置将被一并删除或迁移。`,
      '删除实例',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  instanceDeleting.value = inst.id
  try {
    await userApi.deleteModelInstance(inst.id)
    ElMessage.success('实例已删除')
    instancesVisible.value = false
    await fetchAll()
  } catch {
    // 失败提示由拦截器统一给出
  } finally {
    instanceDeleting.value = null
  }
}

/** 行级测试：服务端用已存凭据发起真实请求（前端不持有明文 Key）。 */
async function handleTestSavedModel(row: ModelConfig) {
  try {
    const result = await userApi.testSavedModelConfig(row.id)
    testResult.value = result
    testResultVisible.value = true
  } catch (e) {
    showTestFailure(e instanceof Error ? e.message : '测试失败')
  }
}

function showTestFailure(message: string) {
  testResult.value = { success: false, message, latency_ms: null, detected_dimension: null }
  testResultVisible.value = true
}

// ---- 模型编辑（实例绑定行：只改模型名/扩展配置；经典行：另可改内联凭据） ----

const modelDialogVisible = ref(false)
const modelSubmitLoading = ref(false)
const editingModel = ref<ModelConfig | null>(null)
const modelFormRef = ref<FormInstance>()
const modelForm = ref({ model: '', base_url: '', api_key: '' })
const modelExtraStr = ref('')

/** 扩展配置背景占位：该类型合法键 + 默认值的 JSON 模板 */
const advancedPlaceholder = computed(() =>
  editingModel.value && supportsExtraConfig(editingModel.value.model_type)
    ? extraConfigTemplate(editingModel.value.model_type)
    : '该类型不支持扩展配置（相关参数在知识库解析配置中设置）',
)
/** 扩展配置 JSON 文本（空 = 未设置） */

const editingModelIsBound = computed(() => editingModel.value?.instance_id != null)

const modelFormRules = computed<FormRules>(() => ({
  model: [{ required: true, message: '请输入模型名称', trigger: 'blur' }],
}))

function openModelEdit(row: ModelConfig) {
  editingModel.value = row
  // 端点凭据预填：绑定行取所属端点的 Base URL（协议优先下每条绑定自带端点）
  const inst = row.instance_id != null
    ? instances.value.find((i) => i.id === row.instance_id)
    : null
  modelForm.value = {
    model: row.model,
    base_url: inst?.base_url || row.base_url || '',
    api_key: '', // 留空 = 不修改
  }
  modelExtraStr.value = row.extra_config ? JSON.stringify(row.extra_config, null, 2) : ''
  modelDialogVisible.value = true
}

async function handleSubmitModelEdit() {
  await modelFormRef.value?.validate()
  if (!editingModel.value) return
  let extra: Record<string, unknown> | undefined
  try {
    extra = parseExtraConfigJson(modelExtraStr.value)
  } catch {
    return
  }
  modelSubmitLoading.value = true
  try {
    if (editingModelIsBound.value) {
      // 绑定行：先更新所属端点的 Base URL/API Key（留空 = 沿用），再改模型行本身
      const instId = editingModel.value.instance_id
      if (instId != null) {
        await userApi.updateModelInstance(instId, {
          base_url: modelForm.value.base_url.trim() || undefined,
          api_key: modelForm.value.api_key.trim() || undefined, // 留空 = 沿用原值
        })
      }
      await userApi.updateModelConfig(editingModel.value.id, {
        model: modelForm.value.model,
        extra_config: extra,
      })
    } else {
      await userApi.updateModelConfig(editingModel.value.id, {
        model: modelForm.value.model,
        base_url: modelForm.value.base_url || undefined,
        api_key: modelForm.value.api_key || undefined, // 留空 = 不修改
        extra_config: extra,
      })
    }
    ElMessage.success('模型已更新')
    modelDialogVisible.value = false
    fetchAll()
  } finally {
    modelSubmitLoading.value = false
  }
}

async function handleDeleteModel(row: ModelConfig) {
  try {
    await ElMessageBox.confirm(`确定删除模型 "${row.model}"？`, '删除确认', { type: 'warning' })
    await userApi.deleteModelConfig(row.id)
    ElMessage.success('模型已删除')
    fetchAll()
  } catch (e) {
    if (e !== 'cancel') {
      ElMessage.error((e as { message?: string })?.message || '删除失败')
    }
  }
}

// ===================== 默认模型 =====================

async function handleSetDefault(configId: number, modelType: ModelType) {
  try {
    await userApi.setDefaultModel(configId, { model_type: modelType })
    ElMessage.success(`已设为 ${MODEL_TYPE_LABELS[modelType]} 默认模型`)
    fetchAll()
  } catch (e) {
    ElMessage.error((e as { message?: string })?.message || '设置失败')
    fetchAll() // 回滚面板显示
  }
}

function handleSetDefaultRow(row: ModelConfig) {
  handleSetDefault(row.id, row.model_type)
}

onMounted(() => {
  fetchAll()
})
</script>

<style scoped>
.inst-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--space-3) var(--space-2);
  border-bottom: 1px solid var(--color-border-light);
}

.inst-row:last-of-type {
  border-bottom: none;
}

.inst-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.inst-name {
  font-size: var(--text-sm);
  font-weight: var(--weight-medium);
  color: var(--color-text);
}

.inst-meta {
  font-size: var(--text-xs);
  color: var(--color-text-muted);
}

.inst-tip {
  margin: var(--space-3) 0 0;
  font-size: 11px;
  color: var(--color-text-muted);
}
/* Ant Design 视觉语言（页面作用域；append-to-body=false 的弹层同样继承） */
.model-config-view {
  width: 100%;
  padding: 16px 24px;
  --el-color-primary: #1677ff;
  --el-color-primary-dark-2: #0958d9;
  --el-color-primary-light-3: #4da3ff;
  --el-color-primary-light-5: #7cb6ff;
  --el-color-primary-light-7: #aed1ff;
  --el-color-primary-light-8: #cbe2ff;
  --el-color-primary-light-9: #e6f4ff;
  --el-border-radius-base: 6px;
  --el-border-radius-small: 4px;
  --el-table-header-bg-color: #fafafa;
  --el-table-header-text-color: rgba(0, 0, 0, 0.65);
  --el-table-row-hover-bg-color: #fafafa;
  --el-table-border-color: #f0f0f0;
  --el-text-color-primary: rgba(0, 0, 0, 0.88);
  --el-text-color-regular: rgba(0, 0, 0, 0.65);
  --el-fill-color-light: #fafafa;
}

/* 暗色对账（评审 M1）：页面作用域换肤只定义了亮色，暗色下白页头/黑字对比 1.05:1 不可读。
   EP 变量引用全局 dark token 随主题自动对账；亮色观感不变。 */
html[data-theme='dark'] .model-config-view {
  --el-color-primary: var(--color-primary);
  --el-color-primary-dark-2: var(--color-primary-hover);
  --el-color-primary-light-3: var(--color-bg-hover);
  --el-color-primary-light-5: var(--color-bg-hover);
  --el-color-primary-light-7: var(--color-bg-stripe);
  --el-color-primary-light-8: var(--color-bg-stripe);
  --el-color-primary-light-9: var(--color-bg-card);
  --el-bg-color: var(--color-bg-card);
  --el-bg-color-overlay: var(--color-bg-card-elevated);
  --el-border-color: var(--color-border);
  --el-fill-color: var(--color-bg-stripe);
  --el-fill-color-light: var(--color-bg-stripe);
  --el-fill-color-blank: var(--color-bg-card);
  --el-table-header-bg-color: var(--color-bg-stripe);
  --el-table-header-text-color: var(--color-text-secondary);
  --el-table-row-hover-bg-color: var(--color-bg-hover);
  --el-table-border-color: var(--color-border);
  --el-text-color-primary: var(--color-text);
  --el-text-color-regular: var(--color-text-secondary);
}

html[data-theme='dark'] .page-header {
  background: var(--color-bg-card);
  border-color: var(--color-border);
}

html[data-theme='dark'] .page-header h2 {
  color: var(--color-text);
}

html[data-theme='dark'] .page-header .desc {
  color: var(--color-text-secondary);
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 16px;
  flex-wrap: wrap;
  background: #fff;
  border: 1px solid #f0f0f0;
  border-radius: 8px;
  padding: 16px 24px;
  margin-bottom: 16px;
}

.eyebrow {
  margin: 0 0 var(--space-1);
  font-size: 12px;
  font-weight: var(--weight-semibold);
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: var(--color-text-faint);
}

.page-header h2 {
  margin: 0 0 4px;
  font-size: 17px;
  font-weight: 600;
  color: rgba(0, 0, 0, 0.88);
}

.page-header .desc {
  color: rgba(0, 0, 0, 0.45);
  font-size: 14px;
  margin: 0;
}

.header-actions {
  display: flex;
  gap: var(--space-2);
  flex-shrink: 0;
}

.config-tabs {
  margin-bottom: var(--space-4);
}
</style>
