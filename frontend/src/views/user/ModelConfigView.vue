<template>
  <div class="model-config-view">
    <div class="page-header">
      <div>
        <p class="eyebrow">Model Settings</p>
        <h2>模型管理</h2>
        <p class="desc">按厂商注册模型：先建实例（API Key/Base URL），再按类型添加模型——文本/图片/视频能力注册时显式声明</p>
      </div>
      <div class="header-actions">
        <el-button type="primary" @click="openWizardForType(null)">+ 添加模型</el-button>
        <ModelDefaultPanel
          :instances="instances"
          :legacy-configs="legacyConfigs"
          :loading="loading"
          @set-default="handleSetDefault"
        />
        <el-button @click="fetchAll" :loading="loading">刷新</el-button>
      </div>
    </div>

    <el-tabs v-model="activeTab" class="config-tabs">
      <el-tab-pane label="模型服务" name="models" />
      <el-tab-pane label="搜索引擎" name="search" />
    </el-tabs>

    <!-- 模型服务：按类型（主视图）/ 按厂商管理 -->
    <template v-if="activeTab === 'models'">
      <el-radio-group v-model="modelsSubView" size="small" class="sub-view-switch">
        <el-radio-button value="by-type">按类型</el-radio-button>
        <el-radio-button value="by-provider">按厂商管理</el-radio-button>
      </el-radio-group>

      <ModelByTypeView
        v-if="modelsSubView === 'by-type'"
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

      <div v-else class="provider-layout">
        <ModelProviderSidebar
          :providers="providers"
          :selected="selectedKey"
          :legacy-count="legacyConfigs.length"
          @select="handleSelect"
        />

        <section class="provider-detail" v-loading="loading">
          <!-- 经典配置兜底：回填跳过的内联凭据行（只增不减，新注册请走厂商） -->
          <template v-if="selectedKey === LEGACY_PROVIDER_KEY">
            <div class="detail-head">
              <div>
                <h3>经典配置</h3>
                <p class="detail-desc">
                  存量内联凭据行（迁移跳过的部分）；新模型请从左侧厂商进入注册。
                </p>
              </div>
            </div>
            <div class="section-card">
              <el-table :data="legacyConfigs" size="default">
                <el-table-column prop="model" label="模型名称" min-width="180" show-overflow-tooltip>
                  <template #default="{ row }: { row: ModelConfig }">
                    <span class="mono-text">{{ row.model }}</span>
                  </template>
                </el-table-column>
                <el-table-column prop="protocol" label="协议" width="120">
                  <template #default="{ row }: { row: ModelConfig }">
                    <el-tag size="small" effect="plain">{{ row.protocol }}</el-tag>
                  </template>
                </el-table-column>
                <el-table-column prop="base_url" label="Base URL" min-width="220" show-overflow-tooltip>
                  <template #default="{ row }: { row: ModelConfig }">
                    <span class="mono-text text-muted">{{ row.base_url || '-' }}</span>
                  </template>
                </el-table-column>
                <el-table-column label="操作" width="220" fixed="right">
                  <template #default="{ row }: { row: ModelConfig }">
                    <el-button link type="primary" size="small" @click="openLegacyEdit(row)"
                      >编辑</el-button
                    >
                    <el-button link type="danger" size="small" @click="handleDeleteModel(row)"
                      >删除</el-button
                    >
                  </template>
                </el-table-column>
                <template #empty>没有经典配置（存量已全部迁移为实例结构）</template>
              </el-table>
            </div>
          </template>

          <!-- 厂商详情：实例卡片栈 -->
          <template v-else-if="selectedProvider">
            <div class="detail-head">
              <div class="detail-title">
                <span class="provider-avatar large">{{ avatarLetter(selectedProvider.label) }}</span>
                <div>
                  <h3>{{ selectedProvider.label }}</h3>
                  <p class="detail-desc">
                    <span>{{ providerInstances.length }} 个实例</span>
                    <a
                      v-if="selectedProvider.doc_link"
                      :href="selectedProvider.doc_link"
                      target="_blank"
                      rel="noopener"
                      class="doc-link"
                      >文档 / 获取 API Key ↗</a
                    >
                  </p>
                  <div class="capability-chips">
                    <el-tag
                      v-for="t in selectedProvider.model_types"
                      :key="t"
                      size="small"
                      effect="plain"
                      class="cap-chip"
                      >{{ MODEL_TYPE_LABELS[t] }}</el-tag
                    >
                  </div>
                </div>
              </div>
              <el-button type="primary" @click="openCreateInstance">新建实例</el-button>
            </div>

            <template v-if="providerInstances.length > 0">
              <ModelInstanceCard
                v-for="inst in providerInstances"
                :key="inst.id"
                :instance="inst"
                :provider="selectedProvider"
                @edit="openEditInstance"
                @delete="handleDeleteInstance"
                @add-model="handleAddModel"
                @test-model="handleTestSavedModel"
                @edit-model="openModelEdit"
                @delete-model="handleDeleteModel"
                @set-default="handleSetDefaultRow"
              />
            </template>
            <div v-else class="empty-state">
              <p>该厂商还没有实例。一个实例 = 一份 API Key/Base URL，其下可挂多个模型。</p>
              <el-button type="primary" @click="openCreateInstance">创建第一个实例</el-button>
            </div>
          </template>

          <div v-else class="empty-state">
            <p>从左侧选择一个厂商查看/管理实例</p>
          </div>
        </section>
      </div>
    </template>

    <!-- 搜索引擎（原样抽出，行为不变） -->
    <SearchEngineSection v-else />

    <!-- 新建实例对话框：目录预设驱动（协议从目录固化，前端不选协议） -->
    <el-dialog v-model="instanceDialogVisible" :title="instanceDialogTitle" width="560px" destroy-on-close>
      <el-form ref="instanceFormRef" :model="instanceForm" :rules="instanceFormRules" label-width="100px">
        <el-form-item label="厂商">
          <el-input :value="instanceTargetProvider?.label || instanceForm.provider" disabled />
        </el-form-item>
        <el-form-item label="实例名称" prop="name">
          <el-input v-model="instanceForm.name" placeholder="如 主账号 / 备用 / 高并发" />
        </el-form-item>
        <el-form-item label="Base URL" prop="base_url">
          <el-input v-model="instanceForm.base_url" :placeholder="baseUrlPlaceholder" />
          <div class="form-tip" v-if="instanceTargetProvider?.base_url_required">
            自建/本地接入，Base URL 必填
          </div>
        </el-form-item>
        <el-form-item label="API Key" prop="api_key">
          <el-input
            v-model="instanceForm.api_key"
            type="password"
            show-password
            placeholder="sk-..."
          />
          <div class="form-tip" v-if="isEditingInstance">留空表示不修改原 Key</div>
          <div class="form-tip" v-else-if="!instanceTargetProvider?.api_key_required">
            该厂商无需 API Key
          </div>
        </el-form-item>
        <el-form-item label="扩展配置">
          <el-input
            v-model="instanceExtraStr"
            type="textarea"
            :rows="3"
            placeholder='实例级扩展配置（JSON），如 {"auth_type": "bearer"}；实例下模型可按键覆盖'
          />
        </el-form-item>

        <!-- 可选凭据验证：实例无模型可验，需提供一个模型名做真实请求 -->
        <el-divider content-position="left">可选：验证凭据</el-divider>
        <div class="verify-row">
          <el-select v-model="verifyForm.model_type" placeholder="类型" class="verify-type" size="default">
            <el-option-group
              v-for="group in verifyTypeGroups"
              :key="group.label"
              :label="group.label"
            >
              <el-option
                v-for="t in group.types"
                :key="t"
                :label="MODEL_TYPE_LABELS[t]"
                :value="t"
              />
            </el-option-group>
          </el-select>
          <el-input v-model="verifyForm.model" placeholder="模型名（如 gpt-4o-mini）" class="verify-model" />
          <el-button type="info" :loading="verifyLoading" @click="handleVerifyInstance"
            >测试</el-button
          >
        </div>
        <div v-if="verifyForm.model_type" class="form-tip">{{ MODEL_TYPE_HINTS[verifyForm.model_type] }}</div>
        <p class="form-tip verify-tip">
          用上方表单当前值向厂商发一次真实请求；留空未填的 Key 无法测试（可先保存后在模型行「测试」）。
        </p>
      </el-form>
      <template #footer>
        <el-button @click="instanceDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="instanceSubmitLoading" @click="handleSubmitInstance">
          {{ isEditingInstance ? '保存' : '创建' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 模型编辑对话框（实例绑定行只可改模型名与扩展配置；凭据在实例层改） -->
    <el-dialog v-model="modelDialogVisible" title="编辑模型" width="520px" destroy-on-close>
      <el-form ref="modelFormRef" :model="modelForm" :rules="modelFormRules" label-width="100px">
        <el-form-item label="模型名称" prop="model">
          <el-input v-model="modelForm.model" />
        </el-form-item>
        <el-form-item v-if="!editingModelIsBound" label="Base URL">
          <el-input v-model="modelForm.base_url" placeholder="https://..." />
        </el-form-item>
        <el-form-item v-if="!editingModelIsBound" label="API Key">
          <el-input
            v-model="modelForm.api_key"
            type="password"
            show-password
            placeholder="留空 = 不修改"
          />
        </el-form-item>
        <el-form-item label="扩展配置">
          <el-input v-model="modelExtraStr" type="textarea" :rows="3" placeholder='{"timeout": 60}' />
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

    <!-- 添加模型向导：类型 × 协议/厂商 → 实例 → 模型名 -->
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
 * 模型管理页（ragflow 式 Provider→实例→模型 三层注册）。
 *
 * 对应路由 /home/settings/models。左厂商侧栏（目录后端下发，绿点=已配置）+
 * 右实例卡片栈；顶部显式默认模型面板（选择即生效）；经典配置兜底分组承接
 * 回填跳过的内联凭据行。搜索引擎 Tab 由 SearchEngineSection 承载（原样抽出）。
 * 凭据永不在前端持有明文：模型行「测试」走按 ID 的服务端测试端点。
 */
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { FormInstance, FormRules } from 'element-plus'
import { userApi } from '@/api/user'
import {
  LEGACY_PROVIDER_KEY,
  MODEL_TYPE_HINTS,
  MODEL_TYPE_GROUPS,
  MODEL_TYPE_LABELS,
  parseExtraConfigJson,
} from '@/components/user'
import ModelDefaultPanel from '@/components/user/ModelDefaultPanel.vue'
import ModelProviderSidebar from '@/components/user/ModelProviderSidebar.vue'
import ModelInstanceCard from '@/components/user/ModelInstanceCard.vue'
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

/** 模型服务子视图：按类型（主，类型→协议→绑定配置）/ 按厂商（三层管理视图） */
const modelsSubView = ref<'by-type' | 'by-provider'>('by-type')

/** 添加模型向导（类型×协议驱动的主注册入口） */
const wizardVisible = ref(false)
const wizardInitialType = ref<ModelType | null>(null)

function openWizardForType(t: ModelType | null) {
  wizardInitialType.value = t
  wizardVisible.value = true
}

/** 实例 id → 展示名（厂商 / 实例名），供类型视图归属列 */
const instanceNames = computed<Record<number, string>>(() =>
  Object.fromEntries(instances.value.map((i) => [i.id, `${i.label} / ${i.name}`])),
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
    ensureSelection()
  } finally {
    loading.value = false
  }
}

// ===================== 侧栏选择 =====================

/** 当前选中：厂商键 / LEGACY_PROVIDER_KEY / null（未选） */
const selectedKey = ref<string | null>(null)

const selectedProvider = computed<ModelProviderInfo | null>(
  () => providers.value.find((p) => p.provider === selectedKey.value) ?? null,
)

const providerInstances = computed<ModelInstance[]>(() =>
  instances.value.filter((i) => i.provider === selectedKey.value),
)

function ensureSelection() {
  if (selectedKey.value === LEGACY_PROVIDER_KEY && legacyConfigs.value.length === 0) {
    selectedKey.value = null
  }
  if (selectedKey.value && (selectedProvider.value || selectedKey.value === LEGACY_PROVIDER_KEY)) {
    return
  }
  const firstConfigured = providers.value.find((p) => p.has_instance)
  selectedKey.value = firstConfigured?.provider ?? providers.value[0]?.provider ?? null
}

function handleSelect(key: string | null) {
  selectedKey.value = key
}

function avatarLetter(label: string): string {
  return (label.trim()[0] || '?').toUpperCase()
}

// ===================== 实例 创建/编辑 =====================

const instanceDialogVisible = ref(false)
const isEditingInstance = ref(false)
const editingInstanceId = ref<number | null>(null)
const instanceSubmitLoading = ref(false)
const instanceFormRef = ref<FormInstance>()
const instanceExtraStr = ref('')
const instanceForm = ref({ provider: '', name: '', base_url: '', api_key: '' })
const verifyForm = ref<{ model_type: ModelType | ''; model: string }>({ model_type: '', model: '' })
const verifyLoading = ref(false)

const instanceTargetProvider = computed<ModelProviderInfo | null>(
  () => providers.value.find((p) => p.provider === instanceForm.value.provider) ?? null,
)

/** 凭据验证行的类型下拉：只在厂商白名单内按业务场景分组 */
const verifyTypeGroups = computed(() => {
  const allowed = instanceTargetProvider.value?.model_types ?? []
  return MODEL_TYPE_GROUPS.map((g) => ({
    label: g.label,
    types: g.types.filter((t) => allowed.includes(t)),
  })).filter((g) => g.types.length > 0)
})

const instanceDialogTitle = computed(() =>
  isEditingInstance.value
    ? `编辑实例 · ${instanceTargetProvider.value?.label ?? ''}`
    : `新建实例 · ${instanceTargetProvider.value?.label ?? ''}`,
)

const baseUrlPlaceholder = computed(
  () => instanceTargetProvider.value?.base_url || 'http://localhost:11434',
)

const instanceFormRules = computed<FormRules>(() => ({
  name: [{ required: true, message: '请输入实例名称', trigger: 'blur' }],
  base_url: instanceTargetProvider.value?.base_url_required
    ? [{ required: true, message: '该厂商为自建/本地接入，Base URL 必填', trigger: 'blur' }]
    : [],
  api_key: instanceTargetProvider.value?.api_key_required && !isEditingInstance.value
    ? [{ required: true, message: '请输入 API Key', trigger: 'blur' }]
    : [],
}))

function openCreateInstance() {
  if (!selectedProvider.value) return
  isEditingInstance.value = false
  editingInstanceId.value = null
  instanceForm.value = {
    provider: selectedProvider.value.provider,
    name: '',
    base_url: selectedProvider.value.base_url || '',
    api_key: '',
  }
  instanceExtraStr.value = ''
  verifyForm.value = { model_type: '', model: '' }
  instanceDialogVisible.value = true
}

function openEditInstance(inst: ModelInstance) {
  isEditingInstance.value = true
  editingInstanceId.value = inst.id
  instanceForm.value = {
    provider: inst.provider,
    name: inst.name,
    base_url: inst.base_url || '',
    api_key: '', // 留空 = 沿用原值
  }
  instanceExtraStr.value = inst.extra_config ? JSON.stringify(inst.extra_config, null, 2) : ''
  verifyForm.value = { model_type: '', model: '' }
  instanceDialogVisible.value = true
}

function _parseInstanceExtra(): Record<string, unknown> | undefined {
  return parseExtraConfigJson(instanceExtraStr.value)
}

async function handleSubmitInstance() {
  await instanceFormRef.value?.validate()
  let extra: Record<string, unknown> | undefined
  try {
    extra = _parseInstanceExtra()
  } catch {
    return
  }
  instanceSubmitLoading.value = true
  try {
    if (isEditingInstance.value && editingInstanceId.value) {
      await userApi.updateModelInstance(editingInstanceId.value, {
        name: instanceForm.value.name,
        base_url: instanceForm.value.base_url || undefined,
        api_key: instanceForm.value.api_key || undefined, // 留空 = 沿用原值
        extra_config: extra,
      })
      ElMessage.success('实例已更新')
    } else {
      await userApi.createModelInstance({
        provider: instanceForm.value.provider,
        name: instanceForm.value.name,
        base_url: instanceForm.value.base_url || undefined,
        api_key: instanceForm.value.api_key || undefined,
        extra_config: extra,
      })
      ElMessage.success('实例已创建')
    }
    instanceDialogVisible.value = false
    fetchAll()
  } finally {
    instanceSubmitLoading.value = false
  }
}

/** 用表单当前凭据做一次真实请求（可选步骤；无凭据厂商/留空 Key 时跳过）。 */
async function handleVerifyInstance() {
  const provider = instanceTargetProvider.value
  if (!provider || !verifyForm.value.model_type || !verifyForm.value.model.trim()) {
    ElMessage.warning('请填写模型类型与模型名')
    return
  }
  if (provider.api_key_required && !instanceForm.value.api_key && !isEditingInstance.value) {
    ElMessage.warning('请先填写 API Key（或保存后用模型行「测试」验证已存凭据）')
    return
  }
  verifyLoading.value = true
  try {
    const result = await userApi.testModelConfig({
      model_type: verifyForm.value.model_type,
      // 协议由目录按类型解析；草稿测试用基础协议即可（vlm 差异仅影响视频输入能力）
      protocol: provider.protocol,
      model: verifyForm.value.model.trim(),
      base_url: instanceForm.value.base_url || provider.base_url || '',
      api_key: instanceForm.value.api_key || '',
      extra_config: _parseDraftExtraSafe(),
    })
    testResult.value = result
    testResultVisible.value = true
  } catch (e) {
    showTestFailure(e instanceof Error ? e.message : '测试失败')
  } finally {
    verifyLoading.value = false
  }
}

/** 草稿扩展配置的安全解析（测试路径失败仅忽略，不中断验证流程）。 */
function _parseDraftExtraSafe(): Record<string, unknown> | undefined {
  try {
    return _parseInstanceExtra()
  } catch {
    return undefined
  }
}

async function handleDeleteInstance(inst: ModelInstance) {
  try {
    await ElMessageBox.confirm(
      `确定删除实例 "${inst.name}"？其下 ${inst.models.length} 个模型将一并失去凭据来源。`,
      '删除确认',
      { type: 'warning' },
    )
    await userApi.deleteModelInstance(inst.id)
    ElMessage.success('实例已删除')
    fetchAll()
  } catch (e) {
    if (e !== 'cancel') {
      ElMessage.error((e as { message?: string })?.message || '删除失败')
    }
  }
}

// ===================== 模型行操作 =====================

async function handleAddModel(payload: {
  instance: ModelInstance
  model_type: ModelType
  model: string
  extra_config?: Record<string, unknown>
}) {
  try {
    await userApi.addModelToInstance(payload.instance.id, {
      model_type: payload.model_type,
      model: payload.model,
      extra_config: payload.extra_config,
    })
    ElMessage.success(`模型 ${payload.model} 已注册（保存前已通过连接验证）`)
    fetchAll()
  } catch (e) {
    ElMessage.error((e as { message?: string })?.message || '注册失败')
  }
}

const testResult = ref<ModelConfigTestResponse | null>(null)
const testResultVisible = ref(false)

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
const modelExtraStr = ref('')
const modelForm = ref({ model: '', base_url: '', api_key: '' })

const editingModelIsBound = computed(() => editingModel.value?.instance_id != null)

const modelFormRules = computed<FormRules>(() => ({
  model: [{ required: true, message: '请输入模型名称', trigger: 'blur' }],
}))

function openModelEdit(row: ModelConfig) {
  editingModel.value = row
  modelForm.value = {
    model: row.model,
    base_url: row.base_url || '',
    api_key: '', // 留空 = 不修改
  }
  modelExtraStr.value = row.extra_config ? JSON.stringify(row.extra_config, null, 2) : ''
  modelDialogVisible.value = true
}

/** 经典配置行编辑（内联凭据仍在此行，可改 base_url/api_key）。 */
function openLegacyEdit(row: ModelConfig) {
  openModelEdit(row)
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
.model-config-view {
  width: 100%;
  padding: var(--space-5) var(--space-6);
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: var(--space-4);
  flex-wrap: wrap;
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-xl);
  padding: var(--space-5) var(--space-6);
  margin-bottom: var(--space-5);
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
  margin: 0 0 var(--space-1);
  font-size: 22px;
  font-weight: var(--weight-bold);
}

.page-header .desc {
  color: var(--color-text-muted);
  font-size: var(--text-base);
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

.sub-view-switch {
  margin-bottom: var(--space-4);
}

/* ===== 厂商布局：左 260px 侧栏 + 右详情 ===== */
.provider-layout {
  display: flex;
  gap: var(--space-4);
  align-items: flex-start;
}

.provider-detail {
  flex: 1;
  min-width: 0;
}

.detail-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--space-3);
  flex-wrap: wrap;
  margin-bottom: var(--space-4);
}

.detail-title {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}

.detail-head h3 {
  margin: 0 0 var(--space-1);
  font-size: var(--text-lg, 18px);
}

.detail-desc {
  margin: 0;
  font-size: var(--text-sm);
  color: var(--color-text-muted);
  display: flex;
  gap: var(--space-3);
  align-items: center;
}

/* 厂商支持类型能力徽标（目录白名单可视化） */
.capability-chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-1);
  margin-top: var(--space-1);
}

.cap-chip {
  font-size: 11px;
}

.doc-link {
  color: var(--color-primary);
  text-decoration: none;
  font-size: var(--text-sm);
}

.doc-link:hover {
  text-decoration: underline;
}

.provider-avatar {
  width: 28px;
  height: 28px;
  border-radius: var(--radius-md);
  background: var(--color-bg-card, #f4f5f7);
  border: 1px solid var(--color-border);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  font-weight: var(--weight-semibold);
  color: var(--color-text-secondary);
  flex-shrink: 0;
}

.provider-avatar.large {
  width: 40px;
  height: 40px;
  font-size: 17px;
}

.section-card {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-xl);
  padding: var(--space-5) var(--space-6);
}

.empty-state {
  background: var(--color-bg-card);
  border: 1px dashed var(--color-border);
  border-radius: var(--radius-xl);
  padding: var(--space-8) var(--space-5);
  text-align: center;
  color: var(--color-text-muted);
}

.empty-state p {
  margin: 0 0 var(--space-3);
}

.text-muted {
  color: var(--color-text-muted);
}

.mono-text {
  font-family: var(--font-mono, Menlo, Consolas, monospace);
  font-size: 12.5px;
}

.form-tip {
  color: var(--color-text-faint);
  font-size: var(--text-sm);
  line-height: 1.4;
  margin-top: var(--space-1);
}

.verify-row {
  display: flex;
  gap: var(--space-2);
  align-items: center;
  margin-bottom: var(--space-1);
}

.verify-type {
  width: 150px;
}

.verify-model {
  flex: 1;
}

.verify-tip {
  margin-top: var(--space-2);
}

@media (max-width: 760px) {
  .provider-layout {
    flex-direction: column;
  }

  .provider-layout :deep(.provider-sidebar) {
    width: 100%;
  }
}
</style>
