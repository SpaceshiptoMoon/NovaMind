<template>
  <div class="kb-evaluation-view">
    <div class="kb-layout">

      <!-- 右侧内容 -->
      <div class="kb-content">
        <!-- 评估范围：空间 → 知识库联动（路由驱动，切换即重挂载重拉） -->
        <div class="eval-scope-bar">
          <span class="scope-label">评估范围</span>
          <el-select
            v-model="scopeSpaceId"
            filterable
            placeholder="选择知识空间"
            class="scope-select"
            @change="handleScopeSpaceChange"
          >
            <el-option
              v-for="sp in spaceStore.spaces"
              :key="sp.id"
              :label="sp.name"
              :value="sp.id"
            />
          </el-select>
          <el-select
            v-model="scopeKbId"
            filterable
            placeholder="选择知识库"
            class="scope-select kb"
            :loading="scopeKbLoading"
            @change="handleScopeKbChange"
          >
            <el-option
              v-for="kb in scopeKbs"
              :key="kb.id"
              :label="kb.name"
              :value="kb.id"
            />
          </el-select>
        </div>

        <!-- Tab 切换 -->
        <el-tabs v-model="activeTab" class="eval-tabs">
          <!-- ============ 测试集管理 ============ -->
          <el-tab-pane label="测试集" name="test-sets">
            <div class="tab-toolbar">
              <span v-if="testSets.length" class="toolbar-meta">
                共 {{ testSets.length }} 个测试集
              </span>
              <div class="toolbar-actions">
                <el-button @click="formatDialogVisible = true">
                  <el-icon><Document /></el-icon>
                  格式说明
                </el-button>
                <el-button type="primary" @click="showUploadDialog">
                  <el-icon><Upload /></el-icon>
                  上传测试集
                </el-button>
              </div>
            </div>

            <el-table :data="testSets" v-loading="tsLoading" stripe>
              <el-table-column prop="name" label="名称" min-width="160" />
              <el-table-column prop="filename" label="文件名" min-width="140" />
              <el-table-column prop="file_type" label="类型" width="80" align="center">
                <template #default="{ row }">
                  <el-tag size="small">{{ row.file_type.toUpperCase() }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="total_cases" label="用例数" width="90" align="center" />
              <el-table-column prop="created_at" label="创建时间" width="160">
                <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
              </el-table-column>
              <el-table-column label="操作" width="280" fixed="right">
                <template #default="{ row }">
                  <el-button type="primary" link size="small" @click="showCreateTaskDialog(row)">
                    开始测评
                  </el-button>
                  <el-button link size="small" @click="handlePreviewTestSet(row)"> 预览 </el-button>
                  <el-button link size="small" @click="handleRenameTestSet(row)">
                    重命名
                  </el-button>
                  <el-button type="danger" link size="small" @click="handleDeleteTestSet(row)">
                    删除
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>

          <!-- ============ 测评任务 ============ -->
          <el-tab-pane label="测评任务" name="tasks">
            <el-table :data="tasks" v-loading="taskLoading" stripe>
              <el-table-column prop="name" label="任务名称" min-width="160" />
              <el-table-column prop="test_set_id" label="测试集ID" width="100" align="center" />
              <el-table-column prop="status" label="状态" width="140" align="center">
                <template #default="{ row }">
                  <el-tag :type="taskStatusMap[row.status]?.type || 'info'" size="small">
                    {{ taskStatusMap[row.status]?.text || '未知' }}
                  </el-tag>
                  <template
                    v-if="
                      taskProgress[row.id] && (row.status === 'running' || row.status === 'pending')
                    "
                  >
                    <div class="progress-mini">
                      <el-progress :percentage="getProgressPercent(row.id)" :stroke-width="4" />
                    </div>
                  </template>
                </template>
              </el-table-column>
              <el-table-column prop="created_at" label="创建时间" width="160">
                <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
              </el-table-column>
              <el-table-column label="操作" width="240" fixed="right">
                <template #default="{ row }">
                  <el-button type="primary" link size="small" @click="viewReport(row)">
                    查看报告
                  </el-button>
                  <el-button
                    v-if="row.status === 'completed'"
                    link
                    size="small"
                    @click="handleExport(row, 'csv')"
                  >
                    导出CSV
                  </el-button>
                  <el-button
                    v-if="row.status === 'pending' || row.status === 'running'"
                    link
                    size="small"
                    @click="handleCancelTask(row)"
                  >
                    取消
                  </el-button>
                  <el-button
                    v-if="row.status !== 'pending' && row.status !== 'running'"
                    type="danger"
                    link
                    size="small"
                    @click="handleDeleteTask(row)"
                  >
                    删除
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>
        </el-tabs>

        <!-- ============ 上传测试集弹窗 ============ -->
        <el-dialog v-model="uploadDialogVisible" title="上传测试集" width="480px" destroy-on-close>
          <el-form ref="uploadFormRef" :model="uploadForm" :rules="uploadRules" label-width="80px">
            <el-form-item label="名称" prop="name">
              <el-input v-model="uploadForm.name" placeholder="请输入测试集名称" maxlength="100" />
            </el-form-item>
            <el-form-item label="文件" prop="file">
              <el-upload
                :auto-upload="false"
                :limit="1"
                :on-change="handleFileChange"
                :on-remove="handleFileRemove"
                accept=".json,.csv"
              >
                <el-button>选择文件</el-button>
                <template #tip>
                  <div class="el-upload__tip">支持 JSON / CSV 格式</div>
                </template>
              </el-upload>
            </el-form-item>
          </el-form>
          <template #footer>
            <el-button @click="uploadDialogVisible = false">取消</el-button>
            <el-button type="primary" :loading="uploadLoading" @click="handleUpload"
              >上传</el-button
            >
          </template>
        </el-dialog>

        <!-- ============ 测试集格式规范弹窗 ============ -->
        <el-dialog
          v-model="formatDialogVisible"
          title="测试集格式规范"
          width="720px"
          top="6vh"
          class="kb-eval-format-dialog"
          destroy-on-close
        >
          <div class="format-doc">
            <h4>基本要求</h4>
            <ul class="format-rules">
              <li>支持 <b>JSON</b> 或 <b>CSV</b> 文件，大小不超过 <b>10MB</b>；</li>
              <li>文件编码为 <b>UTF-8</b>（CSV 带 / 不带 BOM 均可）；</li>
              <li>每条用例包含「问题 + 期望答案」两要素，任一缺失会导致整体上传失败；</li>
              <li>测试集名称以上传表单填写为准。</li>
            </ul>

            <h4>字段说明</h4>
            <el-table :data="formatFields" size="small" border>
              <el-table-column prop="field" label="字段" width="170" />
              <el-table-column prop="required" label="必填" width="70" align="center" />
              <el-table-column prop="desc" label="说明" min-width="200" />
            </el-table>
            <el-alert
              class="format-tip"
              type="success"
              :closable="false"
              show-icon
              title="两种进阶用法（诊断闭环）"
              description="contexts（自带参考资料）：该用例跳过检索、直接评生成质量，用于把「检索不行」和「生成不行」拆开；expected_sources（期望命中来源，填文档 ID 或 chunk ID）：检索命中率改按硬基准计算，未命中的用例可直接定位到「该召回的没召回」。两者均可选，多段值在 CSV 中用 || 分隔。"
            />

            <div class="format-block-head">
              <h4>JSON 示例</h4>
              <div class="format-block-actions">
                <el-button size="small" text @click="copyExample('json')">
                  <el-icon><CopyDocument /></el-icon>
                  复制
                </el-button>
                <el-button size="small" text @click="downloadTemplate('json')">
                  <el-icon><Download /></el-icon>
                  下载模板
                </el-button>
              </div>
            </div>
            <pre class="format-pre"><code>{{ FORMAT_EXAMPLES.json }}</code></pre>

            <div class="format-block-head">
              <h4>CSV 示例</h4>
              <div class="format-block-actions">
                <el-button size="small" text @click="copyExample('csv')">
                  <el-icon><CopyDocument /></el-icon>
                  复制
                </el-button>
                <el-button size="small" text @click="downloadTemplate('csv')">
                  <el-icon><Download /></el-icon>
                  下载模板
                </el-button>
              </div>
            </div>
            <pre class="format-pre"><code>{{ FORMAT_EXAMPLES.csv }}</code></pre>

            <el-alert
              type="info"
              :closable="false"
              show-icon
              title="解析规则要点"
              description="JSON 根元素必须是对象且含非空数组 test_cases；CSV 首行表头必须包含 question 和 expected_answer 两列；两者中多余的字段 / 列会被忽略，可自行保留备注信息；答案为空或文件没有数据行时上传报错，错误信息会指出具体行号。"
            />
          </div>
        </el-dialog>

        <!-- ============ 测试集预览弹窗 ============ -->
        <el-dialog
          v-model="previewDialogVisible"
          title="测试集用例预览"
          width="700px"
          top="6vh"
          class="kb-eval-preview-dialog"
          destroy-on-close
        >
          <div v-if="previewLoading" style="text-align: center; padding: 40px">
            <el-icon class="is-loading" :size="24"><Loading /></el-icon>
          </div>
          <div v-else-if="previewCases.length">
            <p class="preview-meta">共 {{ previewCases.length }} 条用例</p>
            <el-collapse>
              <el-collapse-item v-for="(tc, idx) in previewCases" :key="idx" :name="idx">
                <template #title>
                  <span class="preview-case-title">{{ idx + 1 }}. {{ tc.question }}</span>
                </template>
                <div class="preview-case-body">
                  <div class="preview-case-field">
                    <span class="preview-case-label">期望答案</span>
                    <div class="preview-case-value">{{ tc.expected_answer }}</div>
                  </div>
                  <div v-if="tc.contexts?.length" class="preview-case-field">
                    <span class="preview-case-label"
                      >自带参考资料（{{ tc.contexts.length }} 段，评测时跳过检索）</span
                    >
                    <div class="preview-case-value">{{ tc.contexts.join('\n') }}</div>
                  </div>
                  <div v-if="tc.expected_sources?.length" class="preview-case-field">
                    <span class="preview-case-label">期望命中来源</span>
                    <div class="preview-case-value">{{ tc.expected_sources.join('、') }}</div>
                  </div>
                </div>
              </el-collapse-item>
            </el-collapse>
          </div>
          <EmptyState v-else description="暂无用例数据" />
        </el-dialog>

        <!-- ============ 创建测评任务弹窗 ============ -->
        <el-dialog
          v-model="createTaskDialogVisible"
          title="创建测评任务"
          width="680px"
          top="6vh"
          class="kb-eval-create-dialog"
          destroy-on-close
        >
          <el-form ref="taskFormRef" :model="taskForm" :rules="taskRules" label-width="90px">
            <el-form-item label="任务名称" prop="name">
              <el-input v-model="taskForm.name" placeholder="请输入任务名称" maxlength="200" />
            </el-form-item>
            <el-form-item label="测试集">
              <span>{{ selectedTestSet?.name }} ({{ selectedTestSet?.total_cases }} 条用例)</span>
            </el-form-item>

            <el-divider content-position="left">模型与检索</el-divider>
            <el-row :gutter="16">
              <el-col :span="12">
                <el-form-item label="LLM 模型">
                  <el-select
                    v-model="taskForm.llm_model"
                    placeholder="用户默认"
                    clearable
                    style="width: 100%"
                  >
                    <el-option v-for="m in availableLlmModels" :key="m" :label="m" :value="m" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="Embedding">
                  <el-select
                    v-model="taskForm.embedding_model"
                    placeholder="用户默认"
                    clearable
                    style="width: 100%"
                  >
                    <el-option
                      v-for="m in availableEmbeddingModels"
                      :key="m"
                      :label="m"
                      :value="m"
                    />
                  </el-select>
                </el-form-item>
              </el-col>
            </el-row>
            <el-row :gutter="16">
              <el-col :span="8">
                <el-form-item label="检索模式">
                  <el-input v-model="taskForm.search_mode" placeholder="content_hybrid" />
                </el-form-item>
              </el-col>
              <el-col :span="8">
                <el-form-item label="Top K">
                  <el-input-number
                    v-model="taskForm.top_k"
                    :min="1"
                    :max="50"
                    style="width: 100%"
                  />
                </el-form-item>
              </el-col>
              <el-col :span="8">
                <el-form-item label="分数阈值">
                  <el-input-number
                    v-model="taskForm.score_threshold"
                    :min="0"
                    :max="1"
                    :step="0.1"
                    :precision="1"
                    style="width: 100%"
                  />
                </el-form-item>
              </el-col>
            </el-row>

            <el-divider content-position="left">评估策略</el-divider>
            <el-row :gutter="16">
              <el-col :span="12">
                <el-form-item label="正确性">
                  <el-select v-model="taskForm.correctness_strategy" style="width: 100%">
                    <el-option label="LLM 打分" value="llm" />
                    <el-option label="Embedding 相似度" value="embedding" />
                    <el-option label="混合策略" value="hybrid" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="忠实度">
                  <el-select v-model="taskForm.faithfulness_strategy" style="width: 100%">
                    <el-option label="Claim 拆解法" value="decompose" />
                    <el-option label="LLM 打分" value="llm" />
                  </el-select>
                </el-form-item>
              </el-col>
            </el-row>
            <el-row :gutter="16">
              <el-col :span="12">
                <el-form-item label="相关性">
                  <el-select v-model="taskForm.relevance_strategy" style="width: 100%">
                    <el-option label="反向问题法" value="reverse_question" />
                    <el-option label="LLM 打分" value="llm" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="检索判断">
                  <el-select v-model="taskForm.retrieval_relevance_strategy" style="width: 100%">
                    <el-option label="LLM 判断" value="llm" />
                    <el-option label="Embedding 相似度" value="embedding" />
                  </el-select>
                </el-form-item>
              </el-col>
            </el-row>

            <el-divider content-position="left">启用的指标</el-divider>
            <div class="switch-group">
              <label class="switch-group-label">基础</label>
              <el-checkbox v-model="taskForm.enable_generation">生成评估</el-checkbox>
              <el-checkbox v-model="taskForm.enable_mrr">MRR</el-checkbox>
              <el-checkbox v-model="taskForm.enable_recall_at_k">Recall@K</el-checkbox>
            </div>
            <div class="switch-group">
              <label class="switch-group-label">端到端</label>
              <el-checkbox v-model="taskForm.enable_context_precision"
                >Context Precision</el-checkbox
              >
              <el-checkbox v-model="taskForm.enable_context_recall">Context Recall</el-checkbox>
              <el-checkbox v-model="taskForm.enable_answer_similarity"
                >Answer Similarity</el-checkbox
              >
            </div>
          </el-form>
          <template #footer>
            <el-button @click="createTaskDialogVisible = false">取消</el-button>
            <el-button type="primary" :loading="createTaskLoading" @click="handleCreateTask">
              创建并执行
            </el-button>
          </template>
        </el-dialog>

        <!-- ============ 失败用例沉淀对话框 ============ -->
        <el-dialog v-model="distillVisible" title="沉淀为测试集" width="620px" destroy-on-close>
          <el-form label-width="90px">
            <el-form-item label="测试集名称">
              <el-input v-model="distillName" maxlength="200" placeholder="默认带日期后缀" />
            </el-form-item>
          </el-form>
          <div class="distill-toolbar">
            <span class="distill-hint">
              默认勾选带失败归因或正确性低于 0.6 的用例；question/期望答案原样沉淀
            </span>
            <el-button size="small" text type="primary" @click="distillSelectAll">全选</el-button>
          </div>
          <el-checkbox-group v-model="distillSelected" class="distill-list">
            <el-checkbox
              v-for="o in distillOptions"
              :key="o.index"
              :value="o.index"
              class="distill-item"
            >
              <span class="distill-q">{{ o.index + 1 }}. {{ o.question }}</span>
              <el-tag v-if="o.failed" size="small" type="danger" effect="plain">失败</el-tag>
            </el-checkbox>
          </el-checkbox-group>
          <template #footer>
            <el-button @click="distillVisible = false">取消</el-button>
            <el-button
              type="primary"
              :loading="distillLoading"
              :disabled="!distillSelected.length || !distillName.trim()"
              @click="submitDistill"
            >
              创建测试集
            </el-button>
          </template>
        </el-dialog>

        <!-- ============ 测评报告弹窗 ============ -->
        <el-dialog
          v-model="reportDialogVisible"
          :title="`测评报告 - ${reportData?.name || ''}`"
          width="900px"
          top="5vh"
          class="kb-eval-report-dialog"
          destroy-on-close
        >
          <div v-if="reportLoading" style="text-align: center; padding: 40px">
            <el-icon class="is-loading" :size="24"><Loading /></el-icon>
            <p style="margin-top: 12px; color: var(--color-text-muted)">加载报告中...</p>
          </div>

          <div v-else-if="reportData">
            <!-- 任务未完成 -->
            <el-alert
              v-if="reportData.status === 'pending' || reportData.status === 'running'"
              type="warning"
              :closable="false"
              show-icon
              title="任务执行中，请稍后刷新查看"
            />

            <!-- 任务已取消 -->
            <el-alert
              v-else-if="reportData.status === 'cancelled'"
              type="info"
              :closable="false"
              show-icon
              title="任务已取消"
            />

            <!-- 任务失败 -->
            <el-alert
              v-else-if="reportData.status === 'failed'"
              type="error"
              :closable="false"
              show-icon
              title="任务执行失败"
            />

            <!-- 任务完成 -->
            <template v-else-if="reportData.status === 'completed'">
              <!-- 基线对比选择 -->
              <div v-if="comparisonCandidates.length" class="compare-bar">
                <span class="compare-label">回归对比：</span>
                <el-select
                  v-model="baselineTaskId"
                  placeholder="选择基线任务"
                  size="small"
                  style="width: 260px"
                  clearable
                >
                  <el-option
                    v-for="t in comparisonCandidates"
                    :key="t.id"
                    :label="`#${t.id} ${t.name || ''} (${(t.created_at || '').slice(0, 10)})`"
                    :value="t.id"
                  />
                </el-select>
                <el-button
                  size="small"
                  type="primary"
                  :disabled="!baselineTaskId"
                  :loading="comparisonLoading"
                  @click="loadComparison"
                >
                  对比
                </el-button>
              </div>
              <el-alert
                v-if="comparisonError"
                :title="comparisonError"
                type="warning"
                :closable="true"
                show-icon
                class="compare-error"
              />

              <!-- 归因分析（批次 E2）：五阶段根因分布 + 类别明细 + 重灾文档 -->
              <div v-if="attribution" class="attr-section">
                <div class="attr-header">
                  <span class="attr-title">归因分析</span>
                  <span class="attr-hint">
                    {{ attribution.attributed_cases }} 条失败用例已定位根因（五阶段：源数据 → 解析 → 检索 → 生成 → 问题侧）
                  </span>
                </div>
                <div class="attr-stage-bar">
                  <div
                    v-for="stage in ATTR_STAGES"
                    :key="stage.key"
                    class="attr-stage"
                    :class="{ zero: !attrStageCount(stage.key) }"
                  >
                    <b class="attr-stage-num">{{ attrStageCount(stage.key) }}</b>
                    <span class="attr-stage-label">{{ stage.label }}</span>
                  </div>
                </div>
                <div class="attr-categories">
                  <el-tag
                    v-for="(count, category) in attribution.by_category"
                    :key="category"
                    size="small"
                    :type="ATTR_STAGE_TAG[attrCategoryStage(String(category))]"
                    effect="plain"
                  >
                    {{ diagnosisLabel(String(category)) }} × {{ count }}
                  </el-tag>
                </div>
                <div v-if="attribution.hotspot_documents?.length" class="attr-hotspots">
                  <span class="hotspot-label">重灾文档</span>
                  <span
                    v-for="doc in attribution.hotspot_documents"
                    :key="doc.document_id"
                    class="hotspot-doc"
                  >
                    {{ doc.document_name || `文档 ${doc.document_id}` }}（{{ doc.failure_count }} 次）
                  </span>
                </div>
              </div>

              <!-- 诊断建议（批次 4 闭环行动腿） -->
              <div v-if="reportData.summary?.recommendations?.length" class="recommend-section">
                <div class="recommend-header">
                  <span class="recommend-title">诊断建议</span>
                  <span class="recommend-hint">修复后可重跑同测试集并与本报告对比</span>
                </div>
                <div
                  v-for="rec in reportData.summary.recommendations"
                  :key="rec.category"
                  class="recommend-item"
                >
                  <el-tag size="small" type="danger" effect="plain">
                    {{ diagnosisLabel(rec.category) }} × {{ rec.count }}
                  </el-tag>
                  <span class="recommend-text">
                    {{ rec.suggestion }}
                    <template v-if="rec.targets.length">
                      （涉及来源：{{ rec.targets.join('、') }}）
                    </template>
                  </span>
                </div>
              </div>

              <!-- 对比结果 -->
              <div v-if="comparisonData" class="compare-section">
                <div class="compare-summary">
                  <el-tag type="success" effect="plain"
                    >提升 {{ comparisonData.summary.improved }}</el-tag
                  >
                  <el-tag type="danger" effect="plain"
                    >退化 {{ comparisonData.summary.degraded }}</el-tag
                  >
                  <el-tag type="info" effect="plain"
                    >持平 {{ comparisonData.summary.unchanged }}</el-tag
                  >
                  <el-tag v-if="comparisonData.summary.baseline_only" type="warning" effect="plain">
                    仅基线 {{ comparisonData.summary.baseline_only }}
                  </el-tag>
                </div>

                <div class="compare-metrics">
                  <div v-for="m in comparisonData.metrics" :key="m.key" class="compare-metric">
                    <span class="metric-key">{{ metricLabel(m.key) }}</span>
                    <span class="metric-vals">
                      <span class="metric-baseline">{{ fmtMetric(m.baseline) }}</span>
                      <span :class="deltaClass(m.delta)" class="metric-current">
                        {{ fmtMetric(m.current) }}
                        <template v-if="m.delta !== null">
                          ({{ m.delta > 0 ? '+' : '' }}{{ m.delta.toFixed(4) }})</template
                        >
                      </span>
                    </span>
                  </div>
                </div>

                <el-table :data="comparisonData.cases" size="small" max-height="320">
                  <el-table-column
                    prop="question"
                    label="问题"
                    min-width="220"
                    show-overflow-tooltip
                  />
                  <el-table-column label="基线" width="90" align="right">
                    <template #default="{ row }">{{ fmtCase(row.baseline_score) }}</template>
                  </el-table-column>
                  <el-table-column label="当前" width="90" align="right">
                    <template #default="{ row }">{{ fmtCase(row.current_score) }}</template>
                  </el-table-column>
                  <el-table-column label="Δ" width="100" align="right">
                    <template #default="{ row }">
                      <span :class="deltaClass(row.delta)">{{ fmtDelta(row.delta) }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="状态" width="80" align="center">
                    <template #default="{ row }">
                      <el-tag v-if="row.status === 'error'" type="danger" size="small">出错</el-tag>
                      <el-tag v-else-if="row.status === 'removed'" type="warning" size="small"
                        >仅基线</el-tag
                      >
                    </template>
                  </el-table-column>
                </el-table>
              </div>

              <!-- 汇总卡片 -->
              <div class="report-summary">
                <div class="summary-header">
                  <span class="summary-title">汇总指标</span>
                  <span class="summary-meta">
                    {{ reportData.completed_cases }}/{{ reportData.total_cases }} 用例
                    <template v-if="reportData.summary?.elapsed_seconds">
                      · 耗时 {{ reportData.summary.elapsed_seconds.toFixed(1) }}s
                    </template>
                  </span>
                </div>

                <div class="score-grid">
                  <!-- 检索 -->
                  <div v-if="reportData.summary?.retrieval" class="score-section">
                    <h4>
                      检索阶段
                      <span
                        v-if="reportData.summary.retrieval.gold_cases"
                        class="score-section-note"
                      >
                        （{{ reportData.summary.retrieval.gold_cases }}
                        条自带参考资料用例未参与检索指标， 实际检索
                        {{ reportData.summary.retrieval.retrieved_cases }} 条）
                      </span>
                      <span
                        v-if="Object.keys(failureBreakdown).length"
                        class="score-section-note diagnosis-note"
                      >
                        检索失败
                        {{ Object.values(failureBreakdown).reduce((a, b) => a + b, 0) }}
                        条：<template v-for="(count, cat) in failureBreakdown" :key="cat">
                          {{ diagnosisLabel(String(cat)) }} {{ count }} ·
                        </template>
                      </span>
                      <span
                        v-if="reportData.summary.retrieval && reportData.summary.chunk_health"
                        class="score-section-note"
                      >
                        命中 {{ reportData.summary.chunk_health.total_chunks }} 个 chunk：碎片
                        {{ reportData.summary.chunk_health.short_chunks }} · 无句末标点收尾
                        {{ reportData.summary.chunk_health.unterminated_chunks }}
                        （<template v-if="reportData.summary.chunk_health.short_chunks > 0"
                          >碎片多提示切分过碎；</template
                        >
                        <template v-if="reportData.summary.chunk_health.unterminated_chunks > 0"
                          >边界收尾多提示句中切割</template
                        >
                        <template
                          v-if="
                            reportData.summary.chunk_health.short_chunks === 0 &&
                            reportData.summary.chunk_health.unterminated_chunks === 0
                          "
                          >切分形态健康</template
                        >）
                      </span>
                    </h4>
                    <div class="score-items">
                      <div
                        v-if="reportData.summary.retrieval.precision_at_k != null"
                        class="score-item"
                      >
                        <span class="score-label">Precision@K</span>
                        <span class="score-value"
                          >{{
                            (reportData.summary.retrieval.precision_at_k * 100).toFixed(1)
                          }}%</span
                        >
                      </div>
                      <div v-if="reportData.summary.retrieval.hit_rate != null" class="score-item">
                        <span class="score-label">Hit Rate</span>
                        <span class="score-value"
                          >{{ (reportData.summary.retrieval.hit_rate * 100).toFixed(1) }}%</span
                        >
                      </div>
                      <div v-if="reportData.summary.retrieval.mrr != null" class="score-item">
                        <span class="score-label">MRR</span>
                        <span class="score-value">{{
                          reportData.summary.retrieval.mrr.toFixed(3)
                        }}</span>
                      </div>
                      <div
                        v-if="reportData.summary.retrieval.recall_at_k != null"
                        class="score-item"
                      >
                        <span class="score-label">Recall@K</span>
                        <span class="score-value"
                          >{{ (reportData.summary.retrieval.recall_at_k * 100).toFixed(1) }}%</span
                        >
                      </div>
                    </div>
                  </div>

                  <!-- 生成 -->
                  <div v-if="reportData.summary?.generation" class="score-section">
                    <h4>生成阶段</h4>
                    <div class="score-items">
                      <div
                        v-if="reportData.summary.generation.correctness != null"
                        class="score-item"
                      >
                        <span class="score-label">正确性</span>
                        <span
                          class="score-value"
                          :class="getScoreClass(reportData.summary.generation.correctness)"
                        >
                          {{ reportData.summary.generation.correctness.toFixed(1) }}
                        </span>
                      </div>
                      <div
                        v-if="reportData.summary.generation.faithfulness != null"
                        class="score-item"
                      >
                        <span class="score-label">忠实度</span>
                        <span
                          class="score-value"
                          :class="getScoreClass(reportData.summary.generation.faithfulness)"
                        >
                          {{ reportData.summary.generation.faithfulness.toFixed(1) }}
                        </span>
                      </div>
                      <div
                        v-if="reportData.summary.generation.answer_relevance != null"
                        class="score-item"
                      >
                        <span class="score-label">相关性</span>
                        <span
                          class="score-value"
                          :class="getScoreClass(reportData.summary.generation.answer_relevance)"
                        >
                          {{ reportData.summary.generation.answer_relevance.toFixed(1) }}
                        </span>
                      </div>
                      <div v-if="reportData.summary.generation.quality != null" class="score-item">
                        <span class="score-label">质量</span>
                        <span
                          class="score-value"
                          :class="getScoreClass(reportData.summary.generation.quality)"
                        >
                          {{ reportData.summary.generation.quality.toFixed(1) }}
                        </span>
                      </div>
                      <div
                        v-if="reportData.summary.generation.overall != null"
                        class="score-item score-item-highlight"
                      >
                        <span class="score-label">综合</span>
                        <span
                          class="score-value"
                          :class="getScoreClass(reportData.summary.generation.overall)"
                        >
                          {{ reportData.summary.generation.overall.toFixed(1) }}
                        </span>
                      </div>
                    </div>
                  </div>

                  <!-- 端到端 -->
                  <div v-if="reportData.summary?.end_to_end" class="score-section">
                    <h4>端到端</h4>
                    <div class="score-items">
                      <div
                        v-if="reportData.summary.end_to_end.context_precision != null"
                        class="score-item"
                      >
                        <span class="score-label">Context Precision</span>
                        <span class="score-value"
                          >{{
                            (reportData.summary.end_to_end.context_precision * 100).toFixed(1)
                          }}%</span
                        >
                      </div>
                      <div
                        v-if="reportData.summary.end_to_end.context_recall != null"
                        class="score-item"
                      >
                        <span class="score-label">Context Recall</span>
                        <span class="score-value"
                          >{{
                            (reportData.summary.end_to_end.context_recall * 100).toFixed(1)
                          }}%</span
                        >
                      </div>
                      <div
                        v-if="reportData.summary.end_to_end.answer_similarity != null"
                        class="score-item"
                      >
                        <span class="score-label">Answer Similarity</span>
                        <span class="score-value"
                          >{{
                            (reportData.summary.end_to_end.answer_similarity * 100).toFixed(1)
                          }}%</span
                        >
                      </div>
                    </div>
                  </div>
                </div>
              </div>

              <!-- 逐条详情 -->
              <div class="report-details">
                <div class="details-header">
                  <span class="details-title">逐条详情</span>
                  <div class="details-actions">
                    <el-button
                      size="small"
                      :loading="rerunLoading"
                      @click="
                        handleRerun({
                          id: reportData.task_id,
                          test_set_id: taskTestSetId,
                          name: reportData.name,
                        } as EvaluationTask)
                      "
                    >
                      <el-icon><RefreshRight /></el-icon>
                      重跑测评
                    </el-button>
                    <el-button
                      size="small"
                      @click="handleExport({ id: reportData.task_id } as EvaluationTask, 'csv')"
                    >
                      <el-icon><Download /></el-icon>
                      导出CSV
                    </el-button>
                    <el-button size="small" type="primary" plain @click="openDistill">
                      <el-icon><Collection /></el-icon>
                      沉淀为测试集
                    </el-button>
                  </div>
                </div>

                <el-collapse>
                  <el-collapse-item
                    v-for="detail in reportData.details"
                    :key="detail.index"
                    :name="detail.index"
                  >
                    <template #title>
                      <div class="detail-title">
                        <span class="detail-index">{{ detail.index + 1 }}.</span>
                        <span class="detail-question">{{ detail.question }}</span>
                        <div class="detail-scores-inline">
                          <el-tag
                            v-if="detail.generation_scores?.correctness != null"
                            size="small"
                            :type="getScoreTagType(detail.generation_scores.correctness)"
                          >
                            正确: {{ detail.generation_scores.correctness }}
                          </el-tag>
                          <el-tag v-if="detail.human_score != null" size="small" type="success">
                            人工: {{ detail.human_score }}
                          </el-tag>
                        </div>
                      </div>
                    </template>

                    <div class="detail-body">
                      <!-- 检索失败归因（批次 2 多级重放） -->
                      <el-alert
                        v-if="detail.failure_diagnosis"
                        class="diagnosis-alert"
                        type="error"
                        :closable="false"
                        show-icon
                      >
                        <template #title>
                          检索失败归因：{{ diagnosisLabel(detail.failure_diagnosis.category) }}
                        </template>
                        {{ detail.failure_diagnosis.evidence }}。{{
                          detail.failure_diagnosis.suggestion
                        }}
                      </el-alert>

                      <!-- 召回结果 / 自带参考资料 -->
                      <div v-if="detail.retrieved_chunks?.length" class="recall-block">
                        <span v-if="detail.gold_mode" class="recall-label recall-label-gold">
                          自带参考资料 ({{ detail.retrieved_chunks.length }} 段，跳过检索直评生成)
                        </span>
                        <span v-else class="recall-label">
                          召回结果 ({{ detail.retrieved_chunks.length }} 条)
                        </span>
                        <div
                          v-for="(chunk, ci) in detail.retrieved_chunks"
                          :key="chunk.chunk_id || ci"
                          class="recall-chunk"
                        >
                          <div class="recall-chunk-header">
                            <span class="recall-chunk-id">{{ chunk.chunk_id }}</span>
                            <span
                              v-if="chunk.document_name"
                              class="recall-chunk-source"
                              :title="`来源文档 #${chunk.document_id ?? '?'}`"
                            >
                              {{ chunk.document_name }}
                            </span>
                            <el-tag v-if="chunk.score != null" size="small" type="info">
                              Score: {{ chunk.score.toFixed(4) }}
                            </el-tag>
                          </div>
                          <div class="recall-chunk-content">{{ chunk.content }}</div>
                        </div>
                      </div>

                      <el-row :gutter="16">
                        <el-col :span="12">
                          <div class="answer-block">
                            <span class="answer-label">期望答案</span>
                            <div class="answer-text expected">{{ detail.expected_answer }}</div>
                          </div>
                        </el-col>
                        <el-col :span="12">
                          <div class="answer-block">
                            <span class="answer-label">生成答案</span>
                            <div class="answer-text generated">
                              {{ detail.generated_answer || '未生成' }}
                            </div>
                          </div>
                        </el-col>
                      </el-row>

                      <!-- 分数详情 -->
                      <div
                        v-if="detail.generation_scores || detail.retrieval || detail.end_to_end"
                        class="detail-scores"
                      >
                        <el-descriptions :column="4" size="small" border>
                          <el-descriptions-item
                            v-if="detail.retrieval?.precision_at_k != null"
                            label="Precision@K"
                          >
                            {{ (detail.retrieval.precision_at_k * 100).toFixed(1) }}%
                          </el-descriptions-item>
                          <el-descriptions-item
                            v-if="detail.generation_scores?.faithfulness != null"
                            label="忠实度"
                          >
                            {{ detail.generation_scores.faithfulness }}
                          </el-descriptions-item>
                          <el-descriptions-item
                            v-if="detail.generation_scores?.answer_relevance != null"
                            label="相关性"
                          >
                            {{ detail.generation_scores.answer_relevance }}
                          </el-descriptions-item>
                          <el-descriptions-item
                            v-if="detail.generation_scores?.correctness != null"
                            label="正确性"
                          >
                            {{ detail.generation_scores.correctness }}
                          </el-descriptions-item>
                          <el-descriptions-item
                            v-if="detail.generation_scores?.quality != null"
                            label="质量"
                          >
                            {{ detail.generation_scores.quality }}
                          </el-descriptions-item>
                          <el-descriptions-item
                            v-if="detail.end_to_end?.context_precision != null"
                            label="Ctx Precision"
                          >
                            {{ (detail.end_to_end.context_precision * 100).toFixed(1) }}%
                          </el-descriptions-item>
                          <el-descriptions-item
                            v-if="detail.end_to_end?.context_recall != null"
                            label="Ctx Recall"
                          >
                            {{ (detail.end_to_end.context_recall * 100).toFixed(1) }}%
                          </el-descriptions-item>
                          <el-descriptions-item
                            v-if="detail.end_to_end?.answer_similarity != null"
                            label="Ans Similarity"
                          >
                            {{ (detail.end_to_end.answer_similarity * 100).toFixed(1) }}%
                          </el-descriptions-item>
                        </el-descriptions>
                      </div>

                      <!-- 人工评分 -->
                      <div class="human-score-row">
                        <span class="human-score-label">人工评分:</span>
                        <el-rate
                          v-model="humanScores[detail.index]!.score"
                          :max="10"
                          show-score
                          :score-template="'{value}'"
                        />
                        <el-input
                          v-model="humanScores[detail.index]!.comment"
                          placeholder="评语（可选）"
                          size="small"
                          style="width: 200px; margin-left: 12px"
                        />
                      </div>
                    </div>
                  </el-collapse-item>
                </el-collapse>

                <!-- 提交人工评分 -->
                <div class="submit-scores-bar">
                  <el-button type="primary" :loading="scoreLoading" @click="handleSubmitScores">
                    提交人工评分
                  </el-button>
                </div>
              </div>
            </template>
          </div>
        </el-dialog>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 知识库评测页：测试集管理与测评任务两个 tab，及报告/预览/建任务等弹窗。
 *
 * 对应路由 /home/spaces/:id/knowledge-bases/:kbId/evaluation（KbEvaluation），
 * 承载「上传测试集 → 配置指标创建测评任务 → 轮询进度 → 查看报告/回归对比
 * → 人工评分」全流程；运行中任务每 5s 轮询进度。
 */

import { ref, reactive, computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Upload,
  Download,
  Loading,
  Document,
  CopyDocument,
  RefreshRight,
  Collection,
} from '@element-plus/icons-vue'

import EmptyState from '@/components/common/EmptyState.vue'
import { useActivityPolling } from '@/composables/useActivityPolling'
import { evaluationApi } from '@/api/knowledge'
import { userApi } from '@/api/user'
import { useSpaceStore } from '@/stores/space'
import type {
  KnowledgeBase,
  TestSet,
  TestSetCasesResponse,
  EvaluationTask,
  EvaluationReport,
  EvaluationComparisonResponse,
  HumanScoreItem,
} from '@/api/types'
import type { FormInstance, FormRules, UploadFile } from 'element-plus'

const route = useRoute()
const router = useRouter()
const spaceStore = useSpaceStore()
const spaceId = computed(() => Number(route.params.id))

const kbId = computed(() => {
  if (route.params.kbId) return Number(route.params.kbId)
  if (route.query.kbId) return Number(route.query.kbId)
  return 0
})


const activeTab = ref('test-sets')

// ===== 评估范围：空间 → 知识库联动（路由为唯一事实源） =====
// 切换即 replace 路由；壳层 router-view :key 含 id/kbId，组件重挂载按新范围重拉。
// 单库空间/多库首库自动选中——与检索页、顶栏 goEval 的首库口径一致
const scopeSpaceId = ref<number | null>(Number(route.params.id) || null)
const scopeKbId = ref<number | null>(route.params.kbId ? Number(route.params.kbId) : null)
const scopeKbs = ref<KnowledgeBase[]>([])
const scopeKbLoading = ref(false)

/** 切空间：拉该空间活跃库登记册，自动选中第一个库进入其评估 */
async function handleScopeSpaceChange(sid: number) {
  if (!sid) return
  scopeKbId.value = null
  scopeKbLoading.value = true
  try {
    scopeKbs.value = [...((await spaceStore.fetchCurrentSpaceKbs(sid)) || [])]
  } finally {
    scopeKbLoading.value = false
  }
  if (scopeKbs.value.length) handleScopeKbChange(scopeKbs.value[0]!.id)
}

/** 选库：replace 路由，由壳层 :key 重挂载完成取数切换 */
function handleScopeKbChange(kbid: number) {
  if (!kbid || !scopeSpaceId.value) return
  void router.replace(`/home/spaces/${scopeSpaceId.value}/knowledge-bases/${kbid}/evaluation`)
}

// ===================== 状态映射 =====================

const taskStatusMap: Record<string, { text: string; type: string }> = {
  pending: { text: '待执行', type: 'warning' },
  running: { text: '执行中', type: '' },
  completed: { text: '已完成', type: 'success' },
  failed: { text: '失败', type: 'danger' },
  deleted: { text: '已删除', type: 'info' },
  cancelled: { text: '已取消', type: 'info' },
}

// ===================== 测试集 =====================

const tsLoading = ref(false)
const testSets = ref<TestSet[]>([])

async function fetchTestSets() {
  tsLoading.value = true
  try {
    const data = await evaluationApi.getTestSets(spaceId.value, kbId.value)
    testSets.value = data.items || []
  } catch {
    // handled by interceptor
  } finally {
    tsLoading.value = false
  }
}

// 格式规范弹窗：示例与字段说明须与后端 test_set_parser.py 的解析规则保持一致
const formatDialogVisible = ref(false)

const FORMAT_EXAMPLES = {
  json: `{
  "test_cases": [
    {
      "question": "什么是 RAG？",
      "expected_answer": "RAG（检索增强生成）是一种先从知识库检索相关内容、再交由大模型生成回答的技术。",
      "contexts": ["RAG（检索增强生成）：先从知识库检索相关内容，再由大模型基于检索结果生成回答的技术架构。"],
      "expected_sources": ["576"]
    },
    {
      "question": "文档切分的常见策略有哪些？",
      "expected_answer": "常见策略包括固定长度切分、递归切分和语义切分。"
    }
  ]
}`,
  csv: `question,expected_answer,contexts,expected_sources
什么是 RAG？,RAG（检索增强生成）是一种先从知识库检索相关内容、再交由大模型生成回答的技术。,RAG：先检索后生成的技术架构。,576
文档切分的常见策略有哪些？,常见策略包括固定长度切分、递归切分和语义切分。,,`,
} as const

const formatFields = [
  { field: 'question', required: '是', desc: '用户问题，评测时用它在知识库中检索并生成答案' },
  {
    field: 'expected_answer',
    required: '是',
    desc: '期望答案（标准答案），作为正确性 / 忠实度评分的参照',
  },
  {
    field: 'contexts',
    required: '否',
    desc: '自带参考资料（gold contexts）：非空时该用例跳过检索，直接评生成质量',
  },
  {
    field: 'expected_sources',
    required: '否',
    desc: '期望命中来源（文档 ID 或 chunk ID）：提供后检索命中率按硬基准计算',
  },
  { field: '其他字段 / 列', required: '否', desc: '解析时忽略，可自行保留备注信息' },
]

/** 复制格式示例到剪贴板 */
async function copyExample(fmt: 'json' | 'csv') {
  try {
    await navigator.clipboard.writeText(FORMAT_EXAMPLES[fmt])
    ElMessage.success('已复制到剪贴板')
  } catch {
    ElMessage.error('复制失败，请手动选择文本复制')
  }
}

/** 把格式示例下载为模板文件 */
function downloadTemplate(fmt: 'json' | 'csv') {
  const blob = new Blob([FORMAT_EXAMPLES[fmt]], {
    type: fmt === 'json' ? 'application/json;charset=utf-8' : 'text/csv;charset=utf-8',
  })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = fmt === 'json' ? 'testset-template.json' : 'testset-template.csv'
  a.click()
  URL.revokeObjectURL(url)
}

// 上传测试集
const uploadDialogVisible = ref(false)
const uploadLoading = ref(false)
const uploadFormRef = ref<FormInstance>()
const selectedFile = ref<File | null>(null)
const uploadForm = reactive({ name: '', file: '' as string })
const uploadRules: FormRules = {
  name: [{ required: true, message: '请输入名称', trigger: 'blur' }],
  file: [{ required: true, message: '请选择文件', trigger: 'change' }],
}

function showUploadDialog() {
  uploadForm.name = ''
  uploadForm.file = ''
  selectedFile.value = null
  uploadDialogVisible.value = true
}

function handleFileChange(file: UploadFile) {
  if (file.raw) {
    selectedFile.value = file.raw
    uploadForm.file = file.name
  }
}

function handleFileRemove() {
  selectedFile.value = null
  uploadForm.file = ''
}

async function handleUpload() {
  if (!uploadFormRef.value || !selectedFile.value) return

  await uploadFormRef.value.validate(async (valid) => {
    if (!valid) return

    uploadLoading.value = true
    try {
      await evaluationApi.uploadTestSet(
        spaceId.value,
        kbId.value,
        selectedFile.value!,
        uploadForm.name,
      )
      ElMessage.success('测试集上传成功')
      uploadDialogVisible.value = false
      fetchTestSets()
    } catch {
      // handled by interceptor
    } finally {
      uploadLoading.value = false
    }
  })
}

async function handleDeleteTestSet(ts: TestSet) {
  try {
    await ElMessageBox.confirm(`确定删除测试集 "${ts.name}" 吗？`, '提示', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning',
    })
    await evaluationApi.deleteTestSet(spaceId.value, kbId.value, ts.id)
    ElMessage.success('已删除')
    fetchTestSets()
  } catch {
    // cancelled
  }
}

// 预览测试集
const previewDialogVisible = ref(false)
const previewLoading = ref(false)
const previewCases = ref<TestSetCasesResponse['test_cases']>([])

async function handlePreviewTestSet(ts: TestSet) {
  previewDialogVisible.value = true
  previewLoading.value = true
  previewCases.value = []
  try {
    const data = await evaluationApi.getTestSetCases(spaceId.value, kbId.value, ts.id)
    previewCases.value = data.test_cases || []
  } catch {
    // handled by interceptor
  } finally {
    previewLoading.value = false
  }
}

// 重命名测试集
async function handleRenameTestSet(ts: TestSet) {
  try {
    const { value } = await ElMessageBox.prompt('请输入新名称', '重命名测试集', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      inputValue: ts.name,
      inputPattern: /^.{1,100}$/,
      inputErrorMessage: '名称长度为 1-100 字符',
    })
    await evaluationApi.updateTestSetName(spaceId.value, kbId.value, ts.id, { name: value })
    ElMessage.success('已重命名')
    fetchTestSets()
  } catch {
    // cancelled
  }
}

// ===================== 测评任务 =====================

const taskLoading = ref(false)
const tasks = ref<EvaluationTask[]>([])

async function fetchTasks() {
  taskLoading.value = true
  try {
    const data = await evaluationApi.getTasks(spaceId.value, kbId.value)
    tasks.value = data.items || []
    void openTaskFromQuery()
    // Start progress polling if there are active tasks
    const hasActive = tasks.value.some((t) => t.status === 'pending' || t.status === 'running')
    if (hasActive) startProgressPolling()
  } catch {
    // handled by interceptor
  } finally {
    taskLoading.value = false
  }
}

// 创建任务
const createTaskDialogVisible = ref(false)
const createTaskLoading = ref(false)
const taskFormRef = ref<FormInstance>()
const selectedTestSet = ref<TestSet | null>(null)
const taskForm = reactive({
  name: '',
  llm_model: '' as string,
  embedding_model: '' as string,
  search_mode: '',
  top_k: 5,
  score_threshold: 0,
  enable_generation: true,
  enable_mrr: true,
  enable_recall_at_k: false,
  enable_context_precision: true,
  enable_context_recall: true,
  enable_answer_similarity: true,
  correctness_strategy: 'llm',
  faithfulness_strategy: 'decompose',
  relevance_strategy: 'reverse_question',
  retrieval_relevance_strategy: 'llm',
})

const availableLlmModels = ref<string[]>([])
const availableEmbeddingModels = ref<string[]>([])

async function fetchAvailableModels() {
  try {
    const data = await userApi.getAvailableModels()
    availableLlmModels.value = data.llm || []
    availableEmbeddingModels.value = data.embedding || []
  } catch {
    // ignore
  }
}
const taskRules: FormRules = {
  name: [{ required: true, message: '请输入任务名称', trigger: 'blur' }],
}

function showCreateTaskDialog(ts: TestSet) {
  selectedTestSet.value = ts
  taskForm.name = `${ts.name} - 测评`
  taskForm.llm_model = ''
  taskForm.embedding_model = ''
  taskForm.search_mode = ''
  createTaskDialogVisible.value = true
  fetchAvailableModels()
}

/** 校验后组装完整 config（检索参数 + 各指标策略/开关）创建测评任务并跳到任务 tab。 */
async function handleCreateTask() {
  if (!taskFormRef.value || !selectedTestSet.value) return

  await taskFormRef.value.validate(async (valid) => {
    if (!valid) return

    createTaskLoading.value = true
    try {
      await evaluationApi.createTask(spaceId.value, kbId.value, {
        test_set_id: selectedTestSet.value!.id,
        name: taskForm.name,
        config: {
          search_mode: taskForm.search_mode || undefined,
          top_k: taskForm.top_k,
          score_threshold: taskForm.score_threshold,
          enable_generation: taskForm.enable_generation,
          llm_model: taskForm.llm_model || null,
          embedding_model: taskForm.embedding_model || null,
          retrieval_relevance_strategy: taskForm.retrieval_relevance_strategy,
          enable_mrr: taskForm.enable_mrr,
          enable_recall_at_k: taskForm.enable_recall_at_k,
          correctness_strategy: taskForm.correctness_strategy,
          faithfulness_strategy: taskForm.faithfulness_strategy,
          relevance_strategy: taskForm.relevance_strategy,
          enable_context_precision: taskForm.enable_context_precision,
          enable_context_recall: taskForm.enable_context_recall,
          enable_answer_similarity: taskForm.enable_answer_similarity,
        },
      })
      ElMessage.success('测评任务已创建')
      createTaskDialogVisible.value = false
      activeTab.value = 'tasks'
      fetchTasks()
    } catch {
      // handled by interceptor
    } finally {
      createTaskLoading.value = false
    }
  })
}

async function handleDeleteTask(task: EvaluationTask) {
  try {
    await ElMessageBox.confirm(`确定删除任务 "${task.name}" 吗？`, '提示', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning',
    })
    await evaluationApi.deleteTask(spaceId.value, kbId.value, task.id)
    ElMessage.success('已删除')
    fetchTasks()
  } catch {
    // cancelled
  }
}

// 取消任务
async function handleCancelTask(task: EvaluationTask) {
  try {
    await ElMessageBox.confirm(`确定取消任务 "${task.name}" 吗？`, '提示', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning',
    })
    await evaluationApi.cancelTask(spaceId.value, kbId.value, task.id)
    ElMessage.success('任务已取消')
    fetchTasks()
  } catch {
    // cancelled
  }
}

// 任务进度追踪
const taskProgress = reactive<Record<number, { current: number; total: number }>>({})

/** 单次进度轮询：pending/running 任务逐个拉进度，发现终态则清进度并重拉列表。
 *  返回是否仍有活跃任务（驱动轮询启停）。 */
async function pollProgress(): Promise<boolean> {
  const activeTasks = tasks.value.filter((t) => t.status === 'pending' || t.status === 'running')
  if (activeTasks.length === 0) return false
  for (const task of activeTasks) {
    try {
      const p = await evaluationApi.getTaskProgress(spaceId.value, kbId.value, task.id)
      taskProgress[task.id] = { current: p.current, total: p.total }
      if (p.status === 'completed' || p.status === 'failed' || p.status === 'cancelled') {
        delete taskProgress[task.id]
        fetchTasks()
      }
    } catch {
      // ignore
    }
  }
  return true
}

const progressPolling = useActivityPolling({ task: pollProgress })

function startProgressPolling() {
  progressPolling.start()
}

// ===================== 测评报告 =====================

const reportDialogVisible = ref(false)
const reportLoading = ref(false)
const reportData = ref<EvaluationReport | null>(null)
const humanScores = reactive<HumanScoreItem[]>([])
const scoreLoading = ref(false)
/** 当前报告对应任务的测试集 id（报告响应不含，重跑要用） */
const taskTestSetId = ref<number>(0)

// ===== 回归对比（批次 3b） =====

const baselineTaskId = ref<number | undefined>(undefined)
const comparisonLoading = ref(false)
const comparisonData = ref<EvaluationComparisonResponse | null>(null)
const comparisonError = ref('')
// 同测试集的已完成任务均可作基线（排除当前任务本身）
const comparisonCandidates = ref<EvaluationTask[]>([])

function metricLabel(key: string): string {
  const labels: Record<string, string> = {
    'retrieval.precision_at_k': 'Precision@K',
    'retrieval.hit_rate': 'Hit Rate',
    'retrieval.mrr': 'MRR',
    'generation.faithfulness': '忠实度',
    'generation.answer_relevance': '相关性',
    'generation.correctness': '正确性',
    'generation.quality': '质量',
    'generation.overall': '综合',
    'end_to_end.context_precision': 'Ctx Precision',
    'end_to_end.answer_similarity': 'Ans Similarity',
    elapsed_seconds: '耗时(s)',
    total_cases: '用例数',
    processed_cases: '完成数',
    successful_cases: '成功数',
  }
  return labels[key] ?? key
}

function fmtMetric(v: number | null): string {
  if (v === null || v === undefined) return '—'
  return Number.isInteger(v) ? String(v) : v.toFixed(4)
}

function fmtCase(v: number | null): string {
  return v === null || v === undefined ? '—' : v.toFixed(1)
}

function fmtDelta(v: number | null): string {
  if (v === null || v === undefined) return '—'
  return (v > 0 ? '+' : '') + v.toFixed(2)
}

function deltaClass(delta: number | null): string {
  if (delta === null || delta === undefined || delta === 0) return 'delta-flat'
  return delta > 0 ? 'delta-up' : 'delta-down'
}

async function loadComparison() {
  if (!reportData.value || !baselineTaskId.value) return
  comparisonLoading.value = true
  comparisonError.value = ''
  comparisonData.value = null
  try {
    const data = await evaluationApi.getReportComparison(
      spaceId.value,
      kbId.value,
      reportData.value.task_id,
      baselineTaskId.value,
    )
    comparisonData.value = data
  } catch (e: unknown) {
    const message = (e as { response?: { data?: { message?: string } } })?.response?.data?.message
    comparisonError.value = message || '对比失败（要求同测试集且均已完成）'
  } finally {
    comparisonLoading.value = false
  }
}

/** 拉取同测试集且已完成的任务作为回归对比基线候选（排除当前任务自身）。 */
async function loadComparisonCandidates(testSetId: number, currentTaskId: number) {
  try {
    const data = await evaluationApi.getTasks(spaceId.value, kbId.value, { limit: 100 })
    comparisonCandidates.value = (data.items || []).filter(
      (t) => t.id !== currentTaskId && t.test_set_id === testSetId && t.status === 'completed',
    )
  } catch {
    comparisonCandidates.value = []
  }
}

/** 打开报告弹窗并拉取数据；完成态同时异步准备基线候选、初始化人工评分表单。 */
/** 深链定位：?taskId=x（知识运营待办「查看报告」）→ 切任务页签并直接打开该任务报告。 */
async function openTaskFromQuery() {
  const raw = route.query.taskId
  const taskId = Number(Array.isArray(raw) ? raw[0] : raw)
  if (!taskId) return
  const target = tasks.value.find((t) => t.id === taskId)
  if (target) {
    activeTab.value = 'tasks'
    void viewReport(target)
  } else {
    ElMessage.info('未找到该评测任务，可能已被删除')
  }
  // 用完即清，避免刷新后重复弹报告
  void router.replace({ query: { ...route.query, taskId: undefined } })
}

async function viewReport(task: EvaluationTask) {
  reportDialogVisible.value = true
  reportLoading.value = true
  reportData.value = null
  taskTestSetId.value = task.test_set_id
  // 重置对比状态
  baselineTaskId.value = undefined
  comparisonData.value = null
  comparisonError.value = ''

  try {
    const data = await evaluationApi.getReport(spaceId.value, kbId.value, task.id)
    reportData.value = data
    if (data.status === 'completed' && task.test_set_id) {
      void loadComparisonCandidates(task.test_set_id, task.id)
      // 重跑产生的任务：候选就绪后自动预选源任务为基线并触发对比（批次 4 闭环）
      const autoBaseline = rerunBaseline[task.id]
      if (autoBaseline) {
        delete rerunBaseline[task.id]
        void (async () => {
          for (let i = 0; i < 10; i++) {
            if (comparisonCandidates.value.some((t) => t.id === autoBaseline)) {
              baselineTaskId.value = autoBaseline
              void loadComparison()
              return
            }
            await new Promise((resolve) => setTimeout(resolve, 300))
          }
        })()
      }
    }

    // 初始化人工评分
    humanScores.length = 0
    for (const d of data.details) {
      humanScores.push({
        index: d.index,
        score: d.human_score || 0,
        comment: d.human_comment || '',
      })
    }
  } catch {
    // handled by interceptor
  } finally {
    reportLoading.value = false
  }
}

// ===================== 一键重跑（批次 4 闭环） =====================

/** 重跑来源映射：新任务 id → 作为对比基线的源任务 id */
const rerunBaseline = reactive<Record<number, number>>({})
const rerunLoading = ref(false)

/** 用同测试集创建新任务，完成后查看报告时自动与源任务对比。 */
async function handleRerun(task: EvaluationTask) {
  rerunLoading.value = true
  try {
    // 列表项不带 config，拉详情取源任务的完整配置保证重跑同配置可比
    const detail = await evaluationApi.getTask(spaceId.value, kbId.value, task.id)
    const res = await evaluationApi.createTask(spaceId.value, kbId.value, {
      test_set_id: task.test_set_id,
      name: `${task.name || `任务 ${task.id}`} - 重跑`,
      config: (detail.config ?? undefined) as Record<string, unknown> | undefined,
    })
    rerunBaseline[res.task_id] = task.id
    ElMessage.success('重跑任务已创建，完成后查看报告将自动对比本任务')
    reportDialogVisible.value = false
    activeTab.value = 'tasks'
    fetchTasks()
  } catch {
    // handled by interceptor
  } finally {
    rerunLoading.value = false
  }
}

async function handleSubmitScores() {
  if (!reportData.value) return

  const validScores = humanScores.filter((s) => s.score > 0)
  if (validScores.length === 0) {
    ElMessage.warning('请至少为一条用例打分')
    return
  }

  scoreLoading.value = true
  try {
    await evaluationApi.submitHumanScores(spaceId.value, kbId.value, reportData.value.task_id, {
      scores: validScores,
    })
    ElMessage.success('评分提交成功')
    // 刷新报告
    const data = await evaluationApi.getReport(spaceId.value, kbId.value, reportData.value.task_id)
    reportData.value = data
    humanScores.length = 0
    for (const d of data.details) {
      humanScores.push({
        index: d.index,
        score: d.human_score || 0,
        comment: d.human_comment || '',
      })
    }
  } catch {
    // handled by interceptor
  } finally {
    scoreLoading.value = false
  }
}

// ===================== 导出 =====================

async function handleExport(task: EvaluationTask, format: 'json' | 'csv') {
  try {
    // exportReport 走统一 axios 封装（401 静默刷新重放 + 错误统一 toast），reject 时此处无需重复提示
    await evaluationApi.exportReport(spaceId.value, kbId.value, task.id, format)
    ElMessage.success('导出成功')
  } catch {
    // handled by interceptor
  }
}

// ===================== 工具函数 =====================

function getProgressPercent(taskId: number): number {
  const p = taskProgress[taskId]
  if (!p || p.total === 0) return 0
  return Math.round((p.current / p.total) * 100)
}

function formatDate(date: string): string {
  try {
    return (
      new Date(date).toLocaleDateString('zh-CN') +
      ' ' +
      new Date(date).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
    )
  } catch {
    return '-'
  }
}

function getScoreClass(score: number): string {
  if (score >= 8) return 'score-good'
  if (score >= 5) return 'score-ok'
  return 'score-bad'
}

function getScoreTagType(score: number): string {
  if (score >= 8) return 'success'
  if (score >= 5) return 'warning'
  return 'danger'
}

// ===================== 检索失败归因（批次 2） =====================

const DIAGNOSIS_LABELS: Record<string, string> = {
  permission_boundary: '权限边界',
  ranking_issue: '排序问题',
  mode_mismatch: '检索模式问题',
  embedding_gap: '语义缺口',
  index_missing: '索引缺失',
  // 批次 E1 五阶段 15 类
  source_missing: '源数据缺失',
  source_defect: '源数据缺陷',
  parse_failed: '解析失败',
  parse_defect: '解析质量缺陷',
  chunk_fragmentation: '切分问题',
  index_sync_missing: '索引同步缺失',
  context_underuse: '上下文利用不足',
  hallucination: '幻觉',
  case_label_error: '用例标注错误',
  case_out_of_scope: '用例超范围',
  query_quality: '表述问题',
  fragmentation: '切分碎片',
  boundary_cut: '切分边界',
  low_generation: '生成质量',
}

// 五阶段中文与 tag 色（归因分析区用）
const ATTR_STAGES: Array<{ key: string; label: string; tag: 'primary' | 'warning' | 'danger' | 'success' | 'info' }> = [
  { key: 'S', label: '源数据', tag: 'danger' },
  { key: 'P', label: '解析入库', tag: 'warning' },
  { key: 'R', label: '检索', tag: 'primary' },
  { key: 'G', label: '生成', tag: 'success' },
  { key: 'Q', label: '问题侧', tag: 'info' },
]

const ATTR_STAGE_TAG: Record<string, 'primary' | 'warning' | 'danger' | 'success' | 'info'> = {
  S: 'danger',
  P: 'warning',
  R: 'primary',
  G: 'success',
  Q: 'info',
}

/** 报告归因段（批次 E2）：summary.attribution */
const attribution = computed(() => reportData.value?.summary?.attribution ?? null)

function attrStageCount(stage: string): number {
  return attribution.value?.by_stage?.[stage] ?? 0
}

function attrCategoryStage(category: string): string {
  // 类别→阶段的轻映射（展示 tag 色用）：S/P 前缀语义见后端 ATTR_STAGE_BY_CATEGORY
  const map: Record<string, string> = {
    source_missing: 'S', source_defect: 'S',
    parse_failed: 'P', parse_defect: 'P', chunk_fragmentation: 'P', index_sync_missing: 'P',
    ranking_issue: 'R', mode_mismatch: 'R', embedding_gap: 'R', permission_boundary: 'R',
    context_underuse: 'G', hallucination: 'G',
    case_label_error: 'Q', case_out_of_scope: 'Q', query_quality: 'Q',
  }
  return map[category] ?? 'R'
}

function diagnosisLabel(category: string): string {
  return DIAGNOSIS_LABELS[category] ?? category
}

/** 逐条失败归因小计：{ ranking_issue: 2, index_missing: 1 } */
const failureBreakdown = computed<Record<string, number>>(() => {
  const breakdown: Record<string, number> = {}
  for (const d of reportData.value?.details ?? []) {
    const cat = d.failure_diagnosis?.category
    if (cat) breakdown[cat] = (breakdown[cat] ?? 0) + 1
  }
  return breakdown
})

// ===================== 失败用例沉淀（from-cases 飞轮） =====================

const distillVisible = ref(false)
const distillLoading = ref(false)
const distillName = ref('')
const distillSelected = ref<number[]>([])

/** 候选用例：失败 = 带归因结论或生成正确性低于 0.6（可手动增删勾选） */
const distillOptions = computed(() =>
  (reportData.value?.details ?? []).map((d) => ({
    index: d.index,
    question: d.question,
    expected: d.expected_answer,
    failed:
      d.failure_diagnosis != null ||
      (d.generation_scores?.correctness != null && d.generation_scores.correctness < 0.6),
  })),
)

function openDistill() {
  distillName.value = `${reportData.value?.name || '报告'}沉淀-${new Date().toISOString().slice(0, 10)}`
  distillSelected.value = distillOptions.value.filter((o) => o.failed).map((o) => o.index)
  distillVisible.value = true
}

function distillSelectAll() {
  distillSelected.value = distillOptions.value.map((o) => o.index)
}

async function submitDistill() {
  const chosen = distillOptions.value.filter((o) => distillSelected.value.includes(o.index))
  if (!chosen.length || !distillName.value.trim()) {
    ElMessage.warning('请选择用例并填写测试集名称')
    return
  }
  distillLoading.value = true
  try {
    const res = await evaluationApi.createTestSetFromCases(spaceId.value, kbId.value, {
      name: distillName.value.trim(),
      cases: chosen.map((c) => ({ question: c.question, expected_answer: c.expected })),
    })
    ElMessage.success(`已创建测试集「${res.name}」，共 ${res.total_cases} 条用例`)
    distillVisible.value = false
    if (activeTab.value === 'test-sets') fetchTestSets()
  } catch {
    // 失败提示由拦截器统一给出
  } finally {
    distillLoading.value = false
  }
}

// ===================== 初始化 =====================

watch(activeTab, (tab) => {
  if (tab === 'test-sets') fetchTestSets()
  if (tab === 'tasks') fetchTasks()
})

onMounted(() => {
  fetchTestSets()
  fetchTasks()
  // 范围下拉数据源：当前空间库登记册 + 全空间列表（失败仅显示占位）
  if (!spaceStore.spaces.length) void spaceStore.fetchSpaces().catch(() => {})
  void spaceStore
    .fetchCurrentSpaceKbs(scopeSpaceId.value ?? 0)
    .then((kbs) => {
      scopeKbs.value = [...(kbs || [])]
    })
    .catch(() => {})
})
</script>

<style scoped>
.kb-evaluation-view {
  height: 100%;
}

/* ===== KB Layout: Sidebar + Content ===== */
.kb-layout {
  display: flex;
  height: 100%;
}

/* ===== Right Content ===== */
.kb-content {
  flex: 1;
  min-width: 0;
  /* 左 padding 归 0：内容左缘统一到壳层 content-body 32px（与二级条首项对齐） */
  padding: var(--space-4) var(--space-5) var(--space-4) 0;
  overflow-y: auto;
}

.eval-tabs {
  margin-bottom: var(--space-4);
}

/* 评估范围条：tabs 上方一行，空间/库两级联动选择（与检索页范围选择器同口径） */
.eval-scope-bar {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: var(--space-3);
}

.scope-label {
  flex: none;
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  color: var(--color-text-muted);
  margin-right: var(--space-1);
}

.scope-select {
  width: 180px;
}

.scope-select.kb {
  width: 220px;
}

.tab-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-bottom: var(--space-4);
}

.toolbar-meta {
  font-size: 13px;
  color: var(--color-text-muted);
  white-space: nowrap;
}

.toolbar-actions {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex-shrink: 0;
}

/* ===== 长内容弹窗：固定视口高度，标题/footer 常驻、body 内嵌滚动 =====
   dialog 经 teleport 渲染，scoped 属性选择器命不中根元素，须用 :global；
   类名带 kb-eval- 前缀避免全局污染 */
:global(.kb-eval-preview-dialog),
:global(.kb-eval-format-dialog),
:global(.kb-eval-create-dialog),
:global(.kb-eval-report-dialog) {
  display: flex;
  flex-direction: column;
  max-width: 94vw;
  margin-bottom: 6vh;
}

:global(.kb-eval-preview-dialog) {
  height: 76vh;
}

:global(.kb-eval-format-dialog) {
  height: 80vh;
}

:global(.kb-eval-create-dialog),
:global(.kb-eval-report-dialog) {
  height: 86vh;
}

:global(.kb-eval-preview-dialog .el-dialog__body),
:global(.kb-eval-format-dialog .el-dialog__body),
:global(.kb-eval-create-dialog .el-dialog__body),
:global(.kb-eval-report-dialog .el-dialog__body) {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

.format-doc h4 {
  margin: var(--space-4) 0 var(--space-2);
  font-size: var(--text-md);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
}

.format-doc h4:first-child {
  margin-top: 0;
}

.format-rules {
  margin: 0;
  padding-left: 20px;
  font-size: 13px;
  line-height: 1.9;
  color: var(--color-text-secondary);
}

.format-tip {
  margin-top: var(--space-3);
}

.format-block-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.format-pre {
  margin: 0 0 var(--space-2);
  padding: var(--space-3) var(--space-4);
  background: var(--color-bg-hover);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  overflow-x: auto;
  font-size: 12px;
  line-height: 1.7;
  font-family: var(--font-mono, Menlo, Consolas, monospace);
  color: var(--color-text);
  white-space: pre;
}

/* ===== 回归对比（批次 3b） ===== */
.compare-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--color-border);
  border-radius: 10px;
  margin-bottom: var(--space-4);
  background: var(--color-bg-card-elevated);
}

.compare-label {
  font-size: 13px;
  color: var(--color-text-secondary);
}

.compare-error {
  margin-bottom: var(--space-4);
}

/* ===== 诊断建议（批次 4） ===== */
/* 归因分析区（批次 E2） */
.attr-section {
  border: 1px solid var(--color-border);
  border-radius: 12px;
  padding: var(--space-4);
  margin-bottom: var(--space-4);
  background: var(--color-bg-card-elevated);
}

.attr-header {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: var(--space-3);
}

.attr-title {
  font-size: var(--text-md);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
}

.attr-hint {
  font-size: var(--text-xs);
  color: var(--color-text-faint);
}

.attr-stage-bar {
  display: flex;
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-md);
  overflow: hidden;
  margin-bottom: var(--space-3);
}

.attr-stage {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
  padding: var(--space-2) 0;
  border-left: 1px solid var(--color-border-light);
}

.attr-stage:first-child {
  border-left: none;
}

.attr-stage.zero {
  opacity: 0.45;
}

.attr-stage-num {
  font-size: var(--text-lg);
  font-weight: var(--weight-bold);
  font-variant-numeric: tabular-nums;
  line-height: 1.1;
}

.attr-stage-label {
  font-size: var(--text-xs);
  color: var(--color-text-muted);
}

.attr-categories {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
}

.attr-hotspots {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--space-2) var(--space-3);
  margin-top: var(--space-3);
}

.hotspot-label {
  font-size: var(--text-xs);
  color: var(--color-text-faint);
}

.hotspot-doc {
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
  font-variant-numeric: tabular-nums;
}

.distill-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--space-2);
}

.distill-hint {
  font-size: 11px;
  color: var(--color-text-muted);
}

.distill-list {
  display: flex;
  flex-direction: column;
  max-height: 300px;
  overflow-y: auto;
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-md);
  padding: var(--space-2) var(--space-3);
}

.distill-item {
  display: flex;
  align-items: flex-start;
  margin-right: 0;
}

.distill-q {
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
  margin-right: var(--space-2);
}

.recommend-section {
  border: 1px solid var(--color-border);
  border-radius: 12px;
  padding: var(--space-4);
  margin-bottom: var(--space-4);
  background: var(--color-bg-card-elevated);
}

.recommend-header {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: var(--space-3);
}

.recommend-title {
  font-size: var(--text-md);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
}

.recommend-hint {
  font-size: 12px;
  color: var(--color-text-muted);
}

.recommend-item {
  display: flex;
  align-items: flex-start;
  gap: var(--space-2);
  padding: var(--space-2) 0;
}

.recommend-item + .recommend-item {
  border-top: 1px dashed var(--color-border);
}

.recommend-text {
  font-size: 13px;
  line-height: 1.6;
  color: var(--color-text-secondary);
  word-break: break-word;
}

.details-actions {
  display: flex;
  gap: var(--space-2);
}

.compare-section {
  margin-bottom: var(--space-5);
  border: 1px solid var(--color-border);
  border-radius: 12px;
  padding: var(--space-4);
}

.compare-summary {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
}

.compare-metrics {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 8px 16px;
  margin-bottom: 12px;
}

.compare-metric {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
  padding: 4px 8px;
  border-radius: 6px;
  background: var(--color-bg-card-elevated);
}

.metric-key {
  color: var(--color-text-secondary);
}

.metric-vals {
  display: flex;
  gap: 8px;
  align-items: baseline;
  font-variant-numeric: tabular-nums;
}

.metric-baseline {
  color: var(--color-text-muted);
}

.delta-up {
  color: var(--color-success);
  font-weight: 600;
}

.delta-down {
  color: var(--color-danger);
  font-weight: 600;
}

.delta-flat {
  color: var(--color-text-muted);
}

/* 汇总指标 */
.report-summary {
  background: var(--color-bg-card);
  border-radius: var(--radius-xl);
  padding: var(--space-5);
  margin-bottom: var(--space-5);
  border: 1px solid var(--color-border);
}

.summary-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--space-4);
}

.summary-title {
  font-size: var(--text-lg);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
}

.summary-meta {
  font-size: 13px;
  color: var(--color-text-muted);
}

.score-grid {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}

.score-section h4 {
  margin: 0 0 10px;
  font-size: 13px;
  font-weight: var(--weight-semibold);
  color: var(--color-text-secondary);
}

.score-section-note {
  font-size: 12px;
  font-weight: var(--weight-normal);
  color: var(--color-text-muted);
}

.diagnosis-note {
  display: inline-block;
  margin-left: 10px;
  color: var(--color-danger);
}

.diagnosis-alert {
  margin-bottom: var(--space-3);
}

/* 每个 section 的指标卡一行均分（单卡超宽时 cap 220px 居中），窄屏降 2 列。
   注意 auto-repeat 次数按 min 值计算，上限须写在卡片自身而非轨道 max 上 */
.score-items {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
  gap: var(--space-3);
}

@media (max-width: 640px) {
  .score-items {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.score-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: var(--space-3) var(--space-4);
  background: var(--color-bg-card-elevated);
  border-radius: var(--radius-lg);
  border: 1px solid var(--color-border);
  min-width: 90px;
  max-width: 220px;
  width: 100%;
  justify-self: center;
  transition: all var(--transition-fast);
}

.score-item:hover {
  border-color: var(--color-border);
  box-shadow: var(--shadow-xs);
}

.score-item-highlight {
  border-color: var(--color-primary);
  background: var(--color-primary-subtle);
}

.score-label {
  font-size: 11px;
  color: var(--color-text-muted);
  margin-bottom: var(--space-1);
}

.score-value {
  font-size: var(--text-xl);
  font-weight: var(--weight-bold);
  color: var(--color-text);
}

.score-good {
  color: var(--color-success);
}
.score-ok {
  color: var(--color-warning);
}
.score-bad {
  color: var(--color-danger);
}

/* 逐条详情 */
.report-details {
  margin-top: var(--space-2);
}

.details-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--space-3);
}

.details-title {
  font-size: var(--text-md);
  font-weight: var(--weight-semibold);
  color: var(--color-text);
}

.detail-title {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
}

.detail-index {
  font-weight: var(--weight-semibold);
  color: var(--color-primary);
  font-size: 13px;
  flex-shrink: 0;
}

.detail-question {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  color: var(--color-text);
}

.detail-scores-inline {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}

.detail-body {
  padding-top: var(--space-1);
}

.recall-block {
  margin-bottom: 14px;
}

.recall-label {
  font-size: var(--text-sm);
  color: var(--color-text-muted);
  font-weight: var(--weight-medium);
  display: block;
  margin-bottom: var(--space-2);
}

.recall-label-gold {
  color: var(--color-success);
}

.recall-chunk {
  background: var(--color-bg-hover);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: 10px var(--space-3);
  margin-bottom: 6px;
}

.recall-chunk-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}

.recall-chunk-id {
  font-size: 11px;
  color: var(--color-text-muted);
  font-family: monospace;
}

.recall-chunk-source {
  font-size: 11px;
  color: var(--color-text-secondary);
  background: var(--color-bg-hover);
  border-radius: var(--radius-sm);
  padding: 1px 6px;
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.recall-chunk-content {
  font-size: 13px;
  line-height: 1.5;
  color: var(--color-text);
  max-height: 100px;
  overflow-y: auto;
  white-space: pre-wrap;
  word-break: break-word;
}

.answer-block {
  margin-bottom: var(--space-3);
}

.answer-label {
  font-size: var(--text-sm);
  color: var(--color-text-muted);
  font-weight: var(--weight-medium);
  display: block;
  margin-bottom: var(--space-1);
}

.answer-text {
  font-size: 13px;
  line-height: 1.6;
  padding: 10px var(--space-3);
  border-radius: var(--radius-md);
  background: var(--color-bg-hover);
  border: 1px solid var(--color-border);
  max-height: 120px;
  overflow-y: auto;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--color-text);
}

.detail-scores {
  margin: var(--space-3) 0;
}

.human-score-row {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-top: var(--space-3);
  padding-top: var(--space-3);
  border-top: 1px solid var(--color-border);
}

.human-score-label {
  font-size: 13px;
  color: var(--color-text-secondary);
  white-space: nowrap;
}

.switch-group {
  display: flex;
  align-items: center;
  gap: var(--space-4);
  margin-bottom: 10px;
  padding: 6px 0;
}

.switch-group-label {
  font-size: 13px;
  color: var(--color-text-muted);
  width: 56px;
  flex-shrink: 0;
}

.submit-scores-bar {
  display: flex;
  justify-content: flex-end;
  margin-top: var(--space-4);
  padding-top: var(--space-4);
  border-top: 1px solid var(--color-border);
}

/* 进度条：撑满状态列，与状态标签同宽对齐 */
.progress-mini {
  margin-top: var(--space-1);
}

/* 预览弹窗 */
.preview-meta {
  font-size: 13px;
  color: var(--color-text-muted);
  margin: 0 0 var(--space-3);
}

.preview-case-title {
  font-size: 13px;
  color: var(--color-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-case-label {
  font-size: var(--text-sm);
  color: var(--color-text-muted);
  font-weight: var(--weight-medium);
  display: block;
  margin-bottom: var(--space-1);
}

.preview-case-value {
  font-size: 13px;
  line-height: 1.6;
  color: var(--color-text);
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
