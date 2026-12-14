<template>
  <div class="kb-config-page">
    <PageHeader title="知识库配置" show-back :back-to="goListPath">
      <template #title-suffix>
        <span v-if="kbName" class="kb-name-tag">{{ kbName }}</span>
      </template>
    </PageHeader>

    <el-card v-loading="loading" shadow="never" class="config-shell">
      <section class="editor-section editor-section-first">
        <div class="section-heading">
          <h3 class="section-title">选择知识库要启用的数据类型</h3>
          <p class="section-desc">选择这个知识库需要处理的内容类型。</p>
        </div>

        <el-checkbox-group v-model="configForm.kbSpaceTypes" class="modality-grid">
          <el-checkbox value="text">
            <span class="modality-title">文本</span>
            <span class="modality-desc">PDF、DOCX、Excel、PPT、Markdown、HTML、TXT、JSON</span>
          </el-checkbox>
          <el-checkbox value="image">
            <span class="modality-title">图片</span>
            <span class="modality-desc">OCR 或 VLM 识图，支持图像语义检索。</span>
          </el-checkbox>
          <el-checkbox value="video">
            <span class="modality-title">视频</span>
            <span class="modality-desc">抽帧、视觉描述与视频文本切分。</span>
          </el-checkbox>
          <el-checkbox value="audio">
            <span class="modality-title">音频</span>
            <span class="modality-desc">ASR 转写、语言指定与音频专属切分。</span>
          </el-checkbox>
        </el-checkbox-group>
      </section>

      <nav class="section-nav" aria-label="配置分区">
        <button
          v-for="(step, index) in steps"
          :key="step.title"
          type="button"
          class="nav-pill"
          :class="{ 'is-active': currentStep === index }"
          :aria-current="currentStep === index ? 'step' : undefined"
          @click="goToStep(index)"
        >
          <span class="nav-index">{{ index + 1 }}</span>
          <span class="nav-copy">
            <strong>{{ step.title }}</strong>
            <small>{{ step.desc }}</small>
          </span>
        </button>
      </nav>

      <section v-show="currentStep === 1" class="editor-section">
        <div class="section-heading">
          <h3 class="section-title">切分策略</h3>
          <p class="section-desc">控制文档切分成块的方式，不同策略只显示会生效的参数。</p>
        </div>

        <KbSplittingSection :config-form="configForm" />
      </section>

      <section v-show="currentStep === 1" class="editor-section">
        <div class="section-heading">
          <h3 class="section-title">向量化</h3>
          <p class="section-desc">关闭后文档照常解析/切分/入库，但只做 BM25 关键词检索（不耗嵌入配额）；重新开启后已有分块会自动补算向量。</p>
        </div>

        <el-form label-width="120px">
          <el-form-item label="启用向量化">
            <el-switch v-model="configForm.vectorizationEnabled" />
            <span class="field-hint" style="margin-left: 12px">
              {{ configForm.vectorizationEnabled ? '语义检索 / hybrid 检索可用' : '仅 BM25 关键词检索可用，语义检索不可召回' }}
            </span>
          </el-form-item>
        </el-form>
      </section>

      <section v-show="currentStep === 0" class="editor-section">
        <div class="section-heading">
          <h3 class="section-title">解析策略</h3>
          <p class="section-desc">按文档类型和模态选择解析方式，无效字段已按后端约束自动隐藏。</p>
        </div>

        <KbTextParsingSection v-if="hasText" :config-form="configForm" :vlm-models="vlmModels" />
        <KbMultimodalParsingSection
          :config-form="configForm"
          :has-image="hasImage"
          :has-video="hasVideo"
          :has-audio="hasAudio"
          :vlm-models="vlmModels"
          :vlm-video-models="vlmVideoModels"
          :asr-models="asrModels"
          :llm-models="llmModels"
        />
      </section>

      <section v-show="currentStep === 2" class="editor-section">
        <div class="section-heading">
          <h3 class="section-title">问题生成</h3>
          <p class="section-desc">为每个分块自动生成辅助问题，增强检索召回。</p>
        </div>

        <KbQuestionGenerationSection :config-form="configForm" :llm-models="llmModels" />
      </section>

      <section v-show="currentStep === 3" class="editor-section">
        <div class="section-heading">
          <h3 class="section-title">Wiki 生成</h3>
          <p class="section-desc">文档解析完成后自动整理互链知识页面。</p>
        </div>

        <KbWikiSection :config-form="configForm" :llm-models="llmModels" />
      </section>

      <div class="config-footer">
        <div class="footer-actions">
          <el-button @click="goList">取消</el-button>
          <el-button v-if="canEdit" type="primary" :loading="saving" @click="onSave">保存配置</el-button>
        </div>
      </div>
    </el-card>
  </div>
</template>

<script setup lang="ts">
/**
 * 知识库解析/切分/问题生成/Wiki 配置向导页。
 *
 * 对应路由 /home/spaces/:id/knowledge-bases/:kbId/config，四步分区编辑同一份 configForm，
 * 保存时按模态开关收口字段组装 payload 整体提交。
 * 关键交互：以「保存时实际提交的 payload」序列化做 dirty 基线比对（程序化回填不误报），
 * 离开时若有真实改动弹确认。
 */

import { computed, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import PageHeader from '@/components/common/PageHeader.vue'
import { useSpaceAccess } from '@/composables/useSpaceAccess'
import { knowledgeBaseApi } from '@/api/knowledge'
import {
  applyTextParsingConfig,
  applyWikiConfig,
  buildTextParsingConfigFromForm,
  buildWikiConfigFromForm,
  hasModality,
  KbMultimodalParsingSection,
  KbQuestionGenerationSection,
  KbSplittingSection,
  KbTextParsingSection,
  KbWikiSection,
  normalizeSpaceTypes,
} from '@/components/knowledge'
import type {
  ImageStrategy,
  OcrTask,
  PdfStrategy,
  PptStrategy,
  TextStrategy,
  VideoStrategy,
  WikiGranularity,
} from '@/components/knowledge'
import { getAudioSplitModeValue, getVideoStrategyValue } from '@/components/knowledge'
import { spaceApi } from '@/api/space'
import { userApi } from '@/api/user'
import type {
  AvailableModelItem,
  KnowledgeBaseConfigResponse,
  KnowledgeBaseConfigUpdateRequest,
  ParsingConfig,
  SplittingConfig,
  TextParsingConfig,
  VideoParsingConfig,
} from '@/api/types'

const route = useRoute()
const router = useRouter()
// 空间访问上下文：保存配置=EDITOR（UI=API 同源）
const { canEdit } = useSpaceAccess()

const spaceId = computed(() => Number(route.params.id))
const kbId = computed(() => Number(route.params.kbId))
const goListPath = computed(() => `/home/spaces/${spaceId.value}/knowledge-bases`)

const steps = [
  { title: '解析策略', desc: '各类型文档的解析方式' },
  { title: '切分策略', desc: '分块大小与切分算法' },
  { title: '问题生成', desc: '辅助问题增强检索召回' },
  { title: 'Wiki 生成', desc: '自动整理互链知识页' },
]

const currentStep = ref(0)
const loading = ref(false)
const saving = ref(false)
const dirty = ref(false)
const kbName = ref('')
// 基线快照：加载完成后记录 buildPayload() 的序列化结果；dirty = 当前 payload 与基线的真实差异
let baselinePayload = ''

const llmModels = ref<AvailableModelItem[]>([])
const vlmModels = ref<AvailableModelItem[]>([])
/** VLM 视频池：视频解析下拉严格使用（vlm_video 类型行） */
const vlmVideoModels = ref<AvailableModelItem[]>([])
const asrModels = ref<AvailableModelItem[]>([])

const configForm = reactive({
  kbSpaceTypes: ['text'] as string[],

  pdfStrategy: 'deepdoc' as PdfStrategy,
  pdfOcrTask: null as OcrTask | null,
  pdfVlmModel: '',
  docxStrategy: 'default' as TextStrategy,
  excelStrategy: 'deepdoc' as TextStrategy,
  pptStrategy: 'deepdoc' as PptStrategy,
  pptVlmModel: '',
  epubStrategy: 'deepdoc' as TextStrategy,
  markdownStrategy: 'default' as TextStrategy,
  htmlStrategy: 'default' as TextStrategy,
  txtStrategy: 'default' as TextStrategy,
  jsonStrategy: 'default' as TextStrategy,

  imageStrategy: 'vlm' as ImageStrategy,
  imageOcrTask: null as 'document_parsing' | 'multi_lan' | null,
  imageVlmModel: '',
  imageVlmFallbackModel: '',
  imageVlmSkipOnQuotaError: false,

  videoStrategy: 'simple' as VideoStrategy,
  videoFrameInterval: 5,
  videoMaxFrames: 60,
  videoVlmModel: '',
  videoSceneThreshold: null as number | null,
  videoDedupSimilarityThreshold: null as number | null,
  videoGroupSize: null as number | null,
  videoFrameSeqChunkFrames: null as number | null,
  videoNativeChunkSec: null as number | null,
  videoNativeMinTailSec: null as number | null,
  videoNativeConcurrency: null as number | null,
  videoNativeFallbackToFrameSeq: true,
  videoSceneMinInterval: null as number | null,
  videoTranscribeAudio: false,
  videoAsrModel: '',
  videoAsrLanguage: '',
  videoHotwordsText: '',
  videoVlmFallbackModel: '',
  videoVlmSkipOnQuotaError: false,
  videoStepsEnabled: false,
  videoStepsLlmModel: '',
  videoStepsMaxSteps: 30,
  videoNarrativeSynthesis: false,
  videoNarrativeLlmModel: '',

  audioAsrModel: '',
  audioAsrLanguage: '',
  // 热词文本域原始输入（逗号/顿号/换行分隔），提交时切分为 list
  audioHotwordsText: '',
  audioCleanEnabled: false,
  audioCleanLlmModel: '',
  audioSplitMode: '',
  audioPauseGapSeconds: null as number | null,
  audioDiarizationEnabled: false,
  audioSpeakerCount: null as number | null,

  vectorizationEnabled: true,
  splittingStrategy: 'recursive',
  splittingChunkSize: 1000,
  splittingChunkOverlap: 100,
  splittingMinChunkSize: 500,
  splittingMaxChunkSize: 2000,
  splittingSimilarityThreshold: 0.7,
  splittingBatchSize: 20,
  // 分隔符切分（strategy=delimiter）的分隔符列表，存真实分隔符串（与后端同形）
  splittingSeparators: [] as string[],
  // 句子窗口（strategy=sentence_window）：每侧扩窗句数
  splittingWindowSize: 2,
  // 父子分块（strategy=parent_child）：父块大小（回带上下文单位）
  splittingParentChunkSize: 2000,

  qgEnabled: false,
  qgLlmModel: '',
  qgLlmTemperature: 0.3,
  qgLlmTopP: 0.9,
  qgLlmMaxTokens: 2048,
  qgMaxQuestions: 5,
  qgPromptTemplate: '',

  wikiEnabled: false,
  wikiLlmModel: '',
  wikiGranularity: 'standard' as WikiGranularity,
  wikiMaxPages: 50,
  wikiContentInstructions: '',
  wikiExtractionInstructions: '',
})

const hasText = computed(
  () => configForm.kbSpaceTypes.length === 0 || hasModality(configForm.kbSpaceTypes, 'text'),
)
const hasImage = computed(() => hasModality(configForm.kbSpaceTypes, 'image'))
const hasVideo = computed(() => hasModality(configForm.kbSpaceTypes, 'video'))
const hasAudio = computed(() => hasModality(configForm.kbSpaceTypes, 'audio'))

watch(
  configForm,
  () => {
    // 以「保存时实际提交的 payload」比对基线：加载时的程序化赋值、模态开关
    // 联动归一不会误报 dirty；用户改回原值也会自动恢复非 dirty
    if (!baselinePayload) return
    dirty.value = JSON.stringify(buildPayload()) !== baselinePayload
  },
  { deep: true },
)

watch(hasImage, (value) => {
  if (!value) {
    configForm.imageStrategy = 'vlm'
    configForm.imageVlmModel = ''
    configForm.imageVlmFallbackModel = ''
    configForm.imageVlmSkipOnQuotaError = false
  }
})

watch(hasVideo, (value) => {
  if (!value) {
    configForm.videoStrategy = 'simple'
    configForm.videoVlmModel = ''
    configForm.videoSceneThreshold = null
    configForm.videoDedupSimilarityThreshold = null
    configForm.videoGroupSize = null
    configForm.videoFrameSeqChunkFrames = null
    configForm.videoNativeChunkSec = null
    configForm.videoNativeMinTailSec = null
    configForm.videoNativeConcurrency = null
    configForm.videoNativeFallbackToFrameSeq = true
    configForm.videoSceneMinInterval = null
    configForm.videoTranscribeAudio = false
    configForm.videoAsrModel = ''
    configForm.videoAsrLanguage = ''
    configForm.videoHotwordsText = ''
    configForm.videoVlmFallbackModel = ''
    configForm.videoVlmSkipOnQuotaError = false
    configForm.videoStepsEnabled = false
    configForm.videoStepsLlmModel = ''
    configForm.videoStepsMaxSteps = 30
    configForm.videoNarrativeSynthesis = false
    configForm.videoNarrativeLlmModel = ''
  }
})

watch(hasAudio, (value) => {
  if (!value) {
    configForm.audioAsrModel = ''
    configForm.audioAsrLanguage = ''
    configForm.audioHotwordsText = ''
    configForm.audioCleanEnabled = false
    configForm.audioCleanLlmModel = ''
    configForm.audioSplitMode = ''
    configForm.audioPauseGapSeconds = null
    configForm.audioDiarizationEnabled = false
    configForm.audioSpeakerCount = null
  }
})

watch(
  () => configForm.pdfStrategy,
  (value) => {
    // ocr_task/vlm_model 均为各自策略专属消费，切走即清防脏值
    if (value !== 'external_ocr') {
      configForm.pdfOcrTask = null
    }
    if (value !== 'vlm') {
      configForm.pdfVlmModel = ''
    }
  },
)

watch(
  () => configForm.pptStrategy,
  (value) => {
    if (value !== 'vlm') {
      configForm.pptVlmModel = ''
    }
  },
)

watch(
  () => configForm.imageStrategy,
  (value) => {
    if (value === 'deepdoc_ocr' || value === 'external_ocr') {
      // 纯 OCR（本地/外部）不消费 VLM 相关参数，清空防脏值提交（combined 与 vlm 一样消费）
      configForm.imageVlmModel = ''
      configForm.imageVlmFallbackModel = ''
      configForm.imageVlmSkipOnQuotaError = false
    }
    if (value !== 'external_ocr') {
      // ocr_task 仅 external_ocr 消费，切走即清防脏值
      configForm.imageOcrTask = null
    }
  },
)

function goToStep(index: number) {
  currentStep.value = index
}

function goList() {
  router.push(goListPath.value)
}

async function fetchAvailableModels() {
  try {
    const data = await userApi.getAvailableModelDetails()
    llmModels.value = data.llm || []
    // VLM 合并池：图片解析下拉用（服务端有视频池回落，老部署可见性不破）
    vlmModels.value = [...(data.vlm_image || []), ...(data.vlm_video || [])]
    // 视频池严格单列
    vlmVideoModels.value = data.vlm_video || []
    asrModels.value = data.asr || []
  } catch {
    // keep page usable even if model discovery fails
  }
}

function loadTextParsingConfig(textConfig?: TextParsingConfig) {
  applyTextParsingConfig(configForm, textConfig)
}

function applyKbResponse(response: KnowledgeBaseConfigResponse) {
  kbName.value = response.name

  const kbConfig = response.config
  const splitting = kbConfig?.splitting
  const parsing = kbConfig?.parsing as ParsingConfig | undefined
  const qg = kbConfig?.question_generation

  const vec = kbConfig?.vectorization
  configForm.vectorizationEnabled = vec?.enabled ?? true
  configForm.splittingStrategy = splitting?.strategy || 'recursive'
  configForm.splittingChunkSize = splitting?.chunk_size ?? 1000
  configForm.splittingChunkOverlap = splitting?.chunk_overlap ?? 100
  configForm.splittingMinChunkSize = splitting?.min_chunk_size ?? 500
  configForm.splittingMaxChunkSize = splitting?.max_chunk_size ?? 2000
  configForm.splittingSimilarityThreshold = splitting?.similarity_threshold ?? 0.7
  configForm.splittingBatchSize = splitting?.batch_size ?? 20
  configForm.splittingSeparators = splitting?.separators ? [...splitting.separators] : []
  configForm.splittingWindowSize = splitting?.window_size ?? 2
  configForm.splittingParentChunkSize = splitting?.parent_chunk_size ?? 2000

  loadTextParsingConfig(parsing?.text)
  configForm.imageStrategy = parsing?.image?.strategy || 'vlm'
  configForm.imageOcrTask = parsing?.image?.ocr_task ?? null
  configForm.imageVlmModel = parsing?.image?.vlm_model || ''
  configForm.imageVlmFallbackModel = parsing?.image?.vlm_fallback_model || ''
  configForm.imageVlmSkipOnQuotaError = parsing?.image?.vlm_skip_on_quota_error ?? false
  configForm.videoStrategy = getVideoStrategyValue(parsing?.video?.strategy)
  configForm.videoFrameInterval = parsing?.video?.frame_interval ?? 5
  configForm.videoMaxFrames = parsing?.video?.max_frames ?? 60
  configForm.videoVlmModel = parsing?.video?.vlm_model || ''
  configForm.videoSceneThreshold =
    parsing?.video?.scene_threshold === undefined ? null : parsing.video.scene_threshold
  configForm.videoDedupSimilarityThreshold =
    parsing?.video?.dedup_similarity_threshold === undefined
      ? null
      : parsing.video.dedup_similarity_threshold
  configForm.videoGroupSize =
    parsing?.video?.group_size === undefined ? null : parsing.video.group_size
  configForm.videoFrameSeqChunkFrames =
    parsing?.video?.frame_seq_chunk_frames === undefined
      ? null
      : parsing.video.frame_seq_chunk_frames
  configForm.videoNativeChunkSec =
    parsing?.video?.video_native_chunk_sec === undefined
      ? null
      : parsing.video.video_native_chunk_sec
  configForm.videoNativeMinTailSec =
    parsing?.video?.video_native_min_tail_sec === undefined
      ? null
      : parsing.video.video_native_min_tail_sec
  configForm.videoNativeConcurrency =
    parsing?.video?.video_native_concurrency === undefined
      ? null
      : parsing.video.video_native_concurrency
  configForm.videoNativeFallbackToFrameSeq =
    parsing?.video?.video_native_fallback_to_frame_seq ?? true
  configForm.videoSceneMinInterval =
    parsing?.video?.scene_min_interval === undefined ? null : parsing.video.scene_min_interval
  configForm.videoTranscribeAudio = parsing?.video?.transcribe_audio ?? false
  configForm.videoAsrModel = parsing?.video?.asr_model || ''
  configForm.videoAsrLanguage = parsing?.video?.language || ''
  configForm.videoHotwordsText = (parsing?.video?.hotwords || []).join('、')
  configForm.videoVlmFallbackModel = parsing?.video?.vlm_fallback_model || ''
  configForm.videoVlmSkipOnQuotaError = parsing?.video?.vlm_skip_on_quota_error ?? false
  configForm.videoStepsEnabled = parsing?.video?.steps_enabled ?? false
  configForm.videoStepsLlmModel = parsing?.video?.steps_llm_model || ''
  configForm.videoStepsMaxSteps = parsing?.video?.steps_max_steps ?? 30
  configForm.videoNarrativeSynthesis = parsing?.video?.narrative_synthesis ?? false
  configForm.videoNarrativeLlmModel = parsing?.video?.narrative_llm_model || ''
  configForm.audioAsrModel = parsing?.audio?.asr_model || ''
  configForm.audioAsrLanguage = parsing?.audio?.language || ''
  configForm.audioHotwordsText = (parsing?.audio?.hotwords || []).join('、')
  configForm.audioCleanEnabled = parsing?.audio?.clean_enabled ?? false
  configForm.audioCleanLlmModel = parsing?.audio?.clean_llm_model || ''
  configForm.audioSplitMode = getAudioSplitModeValue(parsing?.audio?.split_mode)
  configForm.audioPauseGapSeconds =
    parsing?.audio?.pause_gap_seconds === undefined ? null : parsing.audio.pause_gap_seconds
  configForm.audioDiarizationEnabled = parsing?.audio?.diarization_enabled ?? false
  configForm.audioSpeakerCount =
    parsing?.audio?.speaker_count === undefined ? null : parsing.audio.speaker_count

  configForm.qgEnabled = qg?.enabled ?? false
  configForm.qgLlmModel = qg?.llm?.model || ''
  configForm.qgLlmTemperature = qg?.llm?.temperature ?? 0.3
  configForm.qgLlmTopP = qg?.llm?.top_p ?? 0.9
  configForm.qgLlmMaxTokens = qg?.llm?.max_tokens ?? 2048
  configForm.qgMaxQuestions = qg?.max_questions_per_chunk ?? 5
  configForm.qgPromptTemplate = qg?.prompt_template || ''

  applyWikiConfig(configForm, kbConfig?.wiki)
}

/** 拉取 KB 配置与空间配置并回填表单，回填完成后记录 dirty 基线快照。 */
async function onLoad() {
  loading.value = true
  try {
    const [kbConfigResponse, space] = await Promise.all([
      knowledgeBaseApi.getConfig(spaceId.value, kbId.value),
      spaceApi.getSpace(spaceId.value).catch(() => null),
      fetchAvailableModels(),
    ])

    applyKbResponse(kbConfigResponse)

    if (kbConfigResponse.config?.space_type && kbConfigResponse.config.space_type.length > 0) {
      configForm.kbSpaceTypes = [...kbConfigResponse.config.space_type]
    } else if (space) {
      configForm.kbSpaceTypes = normalizeSpaceTypes(space.config)
    } else {
      configForm.kbSpaceTypes = ['text']
    }

    dirty.value = false
    // 表单回填完成，记录基线快照（此后 watch 才开始比对）
    baselinePayload = JSON.stringify(buildPayload())
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
    router.replace(goListPath.value)
  } finally {
    loading.value = false
  }
}

function buildTextParsingConfig(): TextParsingConfig {
  return buildTextParsingConfigFromForm(configForm)
}

function buildSplittingConfig(): SplittingConfig {
  const splitting: SplittingConfig = {
    strategy: configForm.splittingStrategy as SplittingConfig['strategy'],
  }

  if (configForm.splittingStrategy === 'recursive') {
    splitting.chunk_size = configForm.splittingChunkSize
    splitting.chunk_overlap = configForm.splittingChunkOverlap
    splitting.min_chunk_size = configForm.splittingMinChunkSize
  } else if (configForm.splittingStrategy === 'fixed_size') {
    splitting.chunk_size = configForm.splittingChunkSize
    splitting.chunk_overlap = configForm.splittingChunkOverlap
  } else if (configForm.splittingStrategy === 'markdown') {
    splitting.max_chunk_size = configForm.splittingMaxChunkSize
    splitting.min_chunk_size = configForm.splittingMinChunkSize
  } else if (configForm.splittingStrategy === 'semantic') {
    splitting.max_chunk_size = configForm.splittingMaxChunkSize
    splitting.similarity_threshold = configForm.splittingSimilarityThreshold
    splitting.batch_size = configForm.splittingBatchSize
  } else if (configForm.splittingStrategy === 'delimiter') {
    splitting.chunk_size = configForm.splittingChunkSize
    splitting.chunk_overlap = configForm.splittingChunkOverlap
    splitting.min_chunk_size = configForm.splittingMinChunkSize
    // 未选择任何分隔符时不提交该键（后端 None → 引擎默认按空行切）
    if (configForm.splittingSeparators.length > 0) {
      splitting.separators = configForm.splittingSeparators
    }
  } else if (configForm.splittingStrategy === 'sentence_window') {
    // 每句一检索单元；chunk_size 作单句硬切上限随带（引擎复用同键）
    splitting.chunk_size = configForm.splittingChunkSize
    splitting.window_size = configForm.splittingWindowSize
  } else if (configForm.splittingStrategy === 'parent_child') {
    // 子块=检索单元（chunk_size/chunk_overlap），父块=回带容器（parent_chunk_size）
    splitting.chunk_size = configForm.splittingChunkSize
    splitting.chunk_overlap = configForm.splittingChunkOverlap
    splitting.parent_chunk_size = configForm.splittingParentChunkSize
  } else if (configForm.splittingStrategy === 'hierarchical') {
    // 章节→特殊对象→正文三级；正文块受 chunk_size 约束，特殊对象整块保留
    splitting.chunk_size = configForm.splittingChunkSize
    splitting.chunk_overlap = configForm.splittingChunkOverlap
    splitting.min_chunk_size = configForm.splittingMinChunkSize
  }

  return splitting
}

/** 热词文本域 → 词表：逗号/顿号/换行分隔，去空项与首尾空白。 */
function splitHotwords(text: string): string[] | undefined {
  const words = text
    .split(/[,，、\n]/)
    .map((w) => w.trim())
    .filter((w) => w.length > 0)
  return words.length > 0 ? words : undefined
}

function buildParsingConfig(): ParsingConfig {
  const parsing: ParsingConfig = {}

  if (hasText.value) {
    parsing.text = buildTextParsingConfig()
  }

  if (hasImage.value) {
    const usesVlm = configForm.imageStrategy !== 'deepdoc_ocr'
    parsing.image = {
      strategy: configForm.imageStrategy,
      ocr_task: configForm.imageStrategy === 'external_ocr' ? configForm.imageOcrTask : undefined,
      vlm_model: usesVlm ? configForm.imageVlmModel || undefined : undefined,
      vlm_fallback_model: usesVlm ? configForm.imageVlmFallbackModel || undefined : undefined,
      vlm_skip_on_quota_error: usesVlm ? configForm.imageVlmSkipOnQuotaError : false,
    }
  }

  if (hasVideo.value) {
    const video: VideoParsingConfig = {
      strategy: configForm.videoStrategy,
      frame_interval: configForm.videoFrameInterval,
      max_frames: configForm.videoMaxFrames,
      vlm_model: configForm.videoVlmModel || undefined,
      vlm_fallback_model: configForm.videoVlmFallbackModel || undefined,
      vlm_skip_on_quota_error: configForm.videoVlmSkipOnQuotaError,
    }
    if (configForm.videoSceneThreshold !== null) {
      video.scene_threshold = configForm.videoSceneThreshold
    }
    if (configForm.videoDedupSimilarityThreshold !== null) {
      video.dedup_similarity_threshold = configForm.videoDedupSimilarityThreshold
    }
    if (configForm.videoGroupSize !== null) {
      video.group_size = configForm.videoGroupSize
    }
    if (configForm.videoFrameSeqChunkFrames !== null) {
      video.frame_seq_chunk_frames = configForm.videoFrameSeqChunkFrames
    }
    if (configForm.videoNativeChunkSec !== null) {
      video.video_native_chunk_sec = configForm.videoNativeChunkSec
    }
    if (configForm.videoNativeMinTailSec !== null) {
      video.video_native_min_tail_sec = configForm.videoNativeMinTailSec
    }
    if (configForm.videoNativeConcurrency !== null) {
      video.video_native_concurrency = configForm.videoNativeConcurrency
    }
    video.video_native_fallback_to_frame_seq = configForm.videoNativeFallbackToFrameSeq
    if (configForm.videoSceneMinInterval !== null) {
      video.scene_min_interval = configForm.videoSceneMinInterval
    }
    video.transcribe_audio = configForm.videoTranscribeAudio
    video.asr_model = configForm.videoTranscribeAudio
      ? configForm.videoAsrModel || undefined
      : undefined
    video.language = configForm.videoTranscribeAudio
      ? configForm.videoAsrLanguage || undefined
      : undefined
    video.hotwords = configForm.videoTranscribeAudio
      ? splitHotwords(configForm.videoHotwordsText)
      : undefined
    video.steps_enabled = configForm.videoStepsEnabled
    video.steps_llm_model = configForm.videoStepsEnabled
      ? configForm.videoStepsLlmModel || undefined
      : undefined
    video.steps_max_steps = configForm.videoStepsMaxSteps
    video.narrative_synthesis = configForm.videoNarrativeSynthesis
    video.narrative_llm_model = configForm.videoNarrativeSynthesis
      ? configForm.videoNarrativeLlmModel || undefined
      : undefined
    parsing.video = video
  }

  if (hasAudio.value) {
    parsing.audio = {
      asr_model: configForm.audioAsrModel || undefined,
      language: configForm.audioAsrLanguage || undefined,
      hotwords: splitHotwords(configForm.audioHotwordsText),
      clean_enabled: configForm.audioCleanEnabled,
      clean_llm_model: configForm.audioCleanEnabled
        ? configForm.audioCleanLlmModel || undefined
        : undefined,
      split_mode: configForm.audioSplitMode === 'pause_topic' ? 'pause_topic' : undefined,
      pause_gap_seconds:
        configForm.audioSplitMode === 'pause_topic'
          ? (configForm.audioPauseGapSeconds ?? undefined)
          : undefined,
      diarization_enabled: configForm.audioDiarizationEnabled,
      speaker_count: configForm.audioDiarizationEnabled
        ? (configForm.audioSpeakerCount ?? undefined)
        : undefined,
    }
  }

  return parsing
}

/** 组装提交 payload：切分参数按策略只带生效字段，解析配置按模态开关收口。 */
function buildPayload(): KnowledgeBaseConfigUpdateRequest {
  return {
    space_type: configForm.kbSpaceTypes.length > 0 ? configForm.kbSpaceTypes : ['text'],
    splitting: buildSplittingConfig(),
    vectorization: { enabled: configForm.vectorizationEnabled },
    parsing: buildParsingConfig(),
    question_generation: {
      enabled: configForm.qgEnabled,
      llm: {
        model: configForm.qgLlmModel || undefined,
        temperature: configForm.qgLlmTemperature,
        top_p: configForm.qgLlmTopP,
        max_tokens: configForm.qgLlmMaxTokens,
      },
      max_questions_per_chunk: configForm.qgEnabled ? configForm.qgMaxQuestions : undefined,
      prompt_template: configForm.qgEnabled ? configForm.qgPromptTemplate || undefined : undefined,
    },
    wiki: buildWikiConfigFromForm(configForm),
  }
}

/** 保存配置：校验至少选一种数据类型，成功后同步基线并返回知识库列表。 */
async function onSave() {
  if (configForm.kbSpaceTypes.length === 0) {
    ElMessage.warning('请至少选择一种知识库数据类型')
    currentStep.value = 0
    return
  }

  saving.value = true
  try {
    const payload = buildPayload()
    await knowledgeBaseApi.updateConfig(spaceId.value, kbId.value, payload)
    // 基线同步为刚保存的 payload：保存后离开不再触发确认弹窗
    baselinePayload = JSON.stringify(payload)
    dirty.value = false
    ElMessage.success('知识库配置已保存')
    router.push(goListPath.value)
  } catch {
    // 请求失败已由拦截器统一提示（唯一 toast 点）
  } finally {
    saving.value = false
  }
}

onBeforeRouteLeave(async () => {
  // 与基线一致（未修改或已改回原值）直接放行；有真实改动才确认
  if (!dirty.value) {
    return true
  }

  try {
    await ElMessageBox.confirm('当前配置还没有保存，确认离开吗？', '提示', {
      type: 'warning',
      confirmButtonText: '离开',
      cancelButtonText: '继续编辑',
    })
    return true
  } catch {
    return false
  }
})

onMounted(() => {
  if (!spaceId.value || !kbId.value) {
    ElMessage.error('缺少必要参数')
    router.replace(spaceId.value ? goListPath.value : '/home')
    return
  }
  onLoad()
})
</script>

<style scoped>
.kb-config-page {
  padding-top: var(--space-2);
}

.config-shell {
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-3xl);
  background: var(--color-bg-card);
  box-shadow: var(--shadow-lg);
}

.editor-section-first {
  padding-top: var(--space-8);
  padding-bottom: var(--space-6);
  border-bottom: 1px solid var(--color-border-light);
}

.section-nav {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--space-2);
  padding: var(--space-5) var(--space-6) 0;
}

/* 步骤导航 pill：选中用墨水蓝淡底+实线边框（与模态 checkbox 卡的形态区分开） */
.nav-pill {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-lg);
  background: var(--color-bg-card);
  text-align: left;
  cursor: pointer;
  min-width: 0;
  transition:
    box-shadow var(--transition-fast),
    border-color var(--transition-fast),
    background-color var(--transition-fast);
}

.nav-pill:hover {
  border-color: var(--color-border);
  box-shadow: var(--shadow-sm);
}

.nav-pill.is-active {
  border-color: var(--color-primary);
  background: var(--color-primary-muted);
}

.nav-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: var(--radius-full);
  background: var(--color-bg-hover);
  color: var(--color-text-muted);
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  flex-shrink: 0;
}

.nav-pill.is-active .nav-index {
  background: var(--color-primary);
  color: #fff;
}

.nav-copy {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.nav-copy strong {
  color: var(--color-text);
  font-size: var(--text-sm);
  font-weight: var(--weight-medium);
}

.nav-pill.is-active .nav-copy strong {
  color: var(--color-primary);
}

.nav-copy small {
  color: var(--color-text-muted);
  font-size: var(--text-xs);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.editor-section {
  padding: var(--space-8) var(--space-6);
}

/* 标题+副标题纵排（desc 紧贴标题，不再右漂半屏） */
.section-heading {
  margin-bottom: var(--space-5);
  padding-bottom: var(--space-4);
  border-bottom: 1px solid var(--color-border-light);
}

.section-title {
  margin: 0 0 var(--space-1);
  font-size: var(--text-lg);
  font-weight: var(--weight-semibold);
}

.section-desc {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--text-sm);
  line-height: var(--leading-normal);
}

.modality-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(220px, 100%), 1fr));
  gap: var(--space-3);
}

.modality-grid :deep(.el-checkbox) {
  align-items: flex-start;
  min-height: 120px;
  margin-right: 0;
  padding: var(--space-4);
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-lg);
  background: var(--color-bg-card);
  transition:
    transform var(--transition-fast),
    box-shadow var(--transition-fast),
    border-color var(--transition-fast);
}

.modality-grid :deep(.el-checkbox:hover) {
  transform: translateY(-2px);
  border-color: var(--color-border);
  box-shadow: var(--shadow-sm);
}

.modality-grid :deep(.el-checkbox.is-checked) {
  border-color: var(--color-primary);
  background: var(--color-primary-muted);
}

.modality-grid :deep(.el-checkbox__label) {
  display: flex;
  flex-direction: column;
  line-height: 1.6;
  min-width: 0;
  width: 100%;
}

.modality-title {
  color: var(--color-text);
  font-size: var(--text-md);
  font-weight: var(--weight-bold);
}

.modality-desc {
  margin-top: 8px;
  color: var(--color-text-muted);
  font-size: var(--text-sm);
  white-space: normal;
  word-break: break-word;
  overflow-wrap: anywhere;
}

.config-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-4);
  padding: var(--space-6);
  border-top: 1px solid var(--color-border-light);
  background: var(--color-bg-card-elevated);
  border-radius: 0 0 var(--radius-3xl) var(--radius-3xl);
}

.footer-actions {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}

.kb-name-tag {
  color: var(--color-text-muted);
  font-size: var(--text-md);
  font-weight: var(--weight-normal);
}

:deep(.config-footer .el-button) {
  min-width: 120px;
  font-weight: var(--weight-semibold);
}

@media (max-width: 1024px) {
  .section-nav {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .config-footer {
    flex-direction: column;
    align-items: stretch;
  }
}

@media (max-width: 768px) {
  .config-shell {
    border-radius: var(--radius-2xl);
  }

  .editor-section,
  .config-footer {
    padding-left: var(--space-4);
    padding-right: var(--space-4);
  }

  .section-nav {
    grid-template-columns: 1fr;
    padding-left: var(--space-4);
    padding-right: var(--space-4);
  }

  .footer-actions {
    justify-content: flex-end;
  }
}
</style>
