<template>
  <div>
    <div v-if="hasImage" class="sub-section">
      <h4 class="sub-title">图片解析</h4>
      <p class="sub-desc">
        选择 `VLM 描述` 使用视觉语言模型生成图片描述；选择 `DeepDoc OCR` 使用本地 OCR
        提取图片中的文字；选择 `外部 OCR` 调用配置中心的 OCR 服务（如 qwen3.5-ocr）。
      </p>

      <el-form :model="configForm" label-width="120px" class="config-form">
        <el-form-item label="解析策略">
          <el-radio-group v-model="configForm.imageStrategy">
            <el-radio value="vlm">VLM 描述</el-radio>
            <el-radio value="vlm_doc">VLM 文档转写</el-radio>
            <el-radio value="deepdoc_ocr">DeepDoc OCR</el-radio>
            <el-radio value="combined">OCR + VLM 合并</el-radio>
            <el-radio value="external_ocr">外部 OCR</el-radio>
          </el-radio-group>
          <div class="field-hint">
            {{
              configForm.imageStrategy === 'vlm_doc'
                ? '把图片当作文档页整页转写为 markdown（标题/表格/公式保留），适合截图型与照片型文档页；与「VLM 描述」语义不同'
                : configForm.imageStrategy === 'combined'
                ? '本地 OCR 提取文字 + VLM 结构化描述合并入库：文字逐字通道与语义通道互补，caption 与 OCR 交叉校验产出幻觉信号；VLM 失败自动降级纯 OCR'
                : configForm.imageStrategy === 'external_ocr'
                  ? '调用配置中心 ocr 段的外部 OCR 服务（如 qwen3.5-ocr），扫描件/公式页识别质量优于本地 OCR；需先配置 api_key'
                  : configForm.imageStrategy === 'vlm'
                    ? 'VLM 生成结构化描述（主体/图中文字/图表数据/实体），语义检索友好'
                    : '本地 OCR 提取图内文字，无 VLM 成本；仅覆盖文字型图片（图表/照片的视觉信息会丢失）'
            }}
          </div>
        </el-form-item>
        <el-form-item v-if="configForm.imageStrategy === 'external_ocr'" label="OCR 任务">
          <el-select
            v-model="configForm.imageOcrTask"
            clearable
            placeholder="留空：按文件形态自动（PDF 整本解析，图片单图识别）"
            style="width: 100%"
          >
            <el-option label="document_parsing（PDF 整本直传，带版面结构）" value="document_parsing" />
            <el-option label="multi_lan（逐页/单图纯文本）" value="multi_lan" />
          </el-select>
          <span class="field-hint">
            document_parsing 版面结构保留最佳；multi_lan 兼容图片与 PDF 逐页，渲染 DPI 由服务端配置
          </span>
        </el-form-item>
        <el-form-item v-if="configForm.imageStrategy !== 'deepdoc_ocr'" label="VLM 模型">
          <el-select
            v-model="configForm.imageVlmModel"
            clearable
            filterable
            placeholder="必选：留空解析时将报错要求显式选择"
            style="width: 100%"
          >
            <el-option
              v-for="model in vlmModels"
              :key="model.model"
              :label="model.model"
              :value="model.model"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="configForm.imageStrategy !== 'deepdoc_ocr'" label="备用 VLM">
          <el-select
            v-model="configForm.imageVlmFallbackModel"
            clearable
            filterable
            placeholder="留空：主模型配额/鉴权失败时不回退"
            style="width: 100%"
          >
            <el-option
              v-for="model in vlmModels"
              :key="model.model"
              :label="model.model"
              :value="model.model"
            />
          </el-select>
          <span class="field-hint">
            主模型因配额/鉴权失败时，用该备用模型重试一次（建议选不同厂商模型）
          </span>
        </el-form-item>
        <el-form-item v-if="configForm.imageStrategy !== 'deepdoc_ocr'" label="配额失败跳过">
          <el-switch v-model="configForm.imageVlmSkipOnQuotaError" />
          <span class="field-hint">
            主备模型均因配额/鉴权失败时写占位描述继续（文档不失败）；默认关闭=任务失败可修复配置后重试
          </span>
        </el-form-item>
      </el-form>
    </div>

    <div v-if="hasVideo" class="sub-section">
      <h4 class="sub-title">视频解析</h4>
      <p class="sub-desc">
        选择抽帧/去重/描述三阶段的组合预设。高级参数按策略条件展开，留空继承引擎默认值。
      </p>

      <el-form :model="configForm" label-width="120px" class="config-form">
        <el-form-item label="解析策略">
          <el-radio-group v-model="configForm.videoStrategy">
            <el-radio
              v-for="item in videoStrategyItems"
              :key="item.value"
              :value="item.value"
              :disabled="item.disabled"
              >{{ item.label }}</el-radio
            >
          </el-radio-group>
          <div class="strategy-desc">
            {{ videoStrategyItems.find((i) => i.value === configForm.videoStrategy)?.desc }}
          </div>
        </el-form-item>
        <el-form-item v-if="usesFixedInterval" label="抽帧间隔">
          <el-slider
            v-model="configForm.videoFrameInterval"
            :min="0.5"
            :max="60"
            :step="0.5"
            show-input
            :show-input-controls="false"
          />
          <span class="field-hint">相邻帧间隔秒数，默认 5（动作密集视频建议调小防关键动作被跳过）</span>
        </el-form-item>
        <el-form-item label="最大帧数">
          <el-input-number
            v-model="configForm.videoMaxFrames"
            :min="1"
            :max="1000"
            style="width: 100%"
          />
          <span v-if="usesSceneDetection" class="field-hint">
            场景关键帧数上限（也是视频直输的聚片边界数上限），默认 60
          </span>
          <span v-else class="field-hint">默认 60；长视频建议调大（5s 间隔下 60 帧 ≈ 5 分钟）</span>
        </el-form-item>
        <el-form-item
          v-if="usesSceneDetection"
          label="场景阈值"
        >
          <el-input-number
            v-model="configForm.videoSceneThreshold"
            :min="0"
            :max="1"
            :step="0.05"
            :precision="2"
            placeholder="0.3"
            style="width: 100%"
          />
          <span class="field-hint">切换点灵敏度，0~1，默认 0.3（越小越敏感、抽帧越密）</span>
        </el-form-item>
        <el-form-item v-if="configForm.videoStrategy === 'dedup'" label="去重阈值">
          <el-input-number
            v-model="configForm.videoDedupSimilarityThreshold"
            :min="0"
            :max="1"
            :step="0.01"
            :precision="2"
            placeholder="0.95"
            style="width: 100%"
          />
          <span class="field-hint">相似度阈值，0~1，默认 0.95（越大去重越严格）</span>
        </el-form-item>
        <el-form-item v-if="configForm.videoStrategy === 'grouped'" label="分组大小">
          <el-input-number
            v-model="configForm.videoGroupSize"
            :min="1"
            :max="20"
            placeholder="3"
            style="width: 100%"
          />
          <span class="field-hint">每组喂 VLM 多图的帧数，默认 3（多图不支持时自动降级逐帧）</span>
        </el-form-item>
        <el-form-item v-if="configForm.videoStrategy === 'frame_seq'" label="段帧数上限">
          <el-input-number
            v-model="configForm.videoFrameSeqChunkFrames"
            :min="8"
            :max="512"
            placeholder="512"
            style="width: 100%"
          />
          <span class="field-hint">
            每段喂 VLM 的最大帧数，8~512，默认 512（API 硬限）；长视频建议配合抽帧间隔调大间隔而非减段帧数
          </span>
        </el-form-item>
        <el-form-item v-if="configForm.videoStrategy === 'video_native'" label="单片时长">
          <el-input-number
            v-model="configForm.videoNativeChunkSec"
            :min="30"
            :max="540"
            :step="30"
            placeholder="540"
            style="width: 100%"
          />
          <span class="field-hint">
            单片时长上限（秒），30~540，默认 540（服务商 10 分钟硬限留裕量）；按场景切换点聚片
          </span>
        </el-form-item>
        <el-form-item v-if="configForm.videoStrategy === 'video_native'" label="尾片阈值">
          <el-input-number
            v-model="configForm.videoNativeMinTailSec"
            :min="0"
            :max="120"
            :step="5"
            placeholder="30"
            style="width: 100%"
          />
          <span class="field-hint">尾片短于该秒数并入前片，0~120，默认 30</span>
        </el-form-item>
        <el-form-item v-if="configForm.videoStrategy === 'video_native'" label="片间并发">
          <el-input-number
            v-model="configForm.videoNativeConcurrency"
            :min="1"
            :max="4"
            placeholder="2"
            style="width: 100%"
          />
          <span class="field-hint">切片直输的并发上限，1~4，默认 2（切片上传+直输均较重）</span>
        </el-form-item>
        <el-form-item
          v-if="configForm.videoStrategy === 'video_native'"
          label="拒绝降级"
        >
          <el-switch v-model="configForm.videoNativeFallbackToFrameSeq" />
          <span class="field-hint">
            服务商明确拒收视频输入时自动降级为帧序列策略；关闭则直接失败
          </span>
        </el-form-item>
        <el-form-item
          v-if="usesSceneDetection"
          label="最小帧间隔"
        >
          <el-input-number
            v-model="configForm.videoSceneMinInterval"
            :min="0.1"
            :max="10"
            :step="0.5"
            :precision="1"
            placeholder="2"
            style="width: 100%"
          />
          <span class="field-hint">
            相邻场景帧最小间隔秒数，默认 2（动作密集如下锅/倒料建议调小，防 2-3 秒动作被跳过）
          </span>
        </el-form-item>
        <el-form-item label="VLM 模型">
          <el-select
            v-model="configForm.videoVlmModel"
            clearable
            filterable
            placeholder="必选：需 VLM(视频) 类型模型，留空将报错要求显式选择"
            style="width: 100%"
          >
            <el-option
              v-for="model in vlmVideoModels"
              :key="model.model"
              :label="model.model"
              :value="model.model"
            />
          </el-select>
          <span class="field-hint">
            仅列出 VLM(视频) 类型模型（注册时类型选「VLM 视频」，协议 qwen_video）；图片模型不支持视频输入
          </span>
        </el-form-item>
        <el-form-item label="备用 VLM">
          <el-select
            v-model="configForm.videoVlmFallbackModel"
            clearable
            filterable
            placeholder="留空：主模型配额/鉴权失败时不回退"
            style="width: 100%"
          >
            <el-option
              v-for="model in vlmVideoModels"
              :key="model.model"
              :label="model.model"
              :value="model.model"
            />
          </el-select>
          <span class="field-hint">
            主模型因配额/鉴权失败时，用该备用模型对失败帧重试一次（建议选不同厂商模型）
          </span>
        </el-form-item>
        <el-form-item label="配额失败跳过">
          <el-switch v-model="configForm.videoVlmSkipOnQuotaError" />
          <span class="field-hint">
            全部帧都因配额/鉴权失败时写占位描述继续（文档不失败）；默认关闭=任务失败可重试
          </span>
        </el-form-item>
        <el-form-item label="音轨转写">
          <el-switch v-model="configForm.videoTranscribeAudio" />
          <span class="field-hint">
            提取音轨做 ASR 转写，旁白按时间归并进对应帧（做菜视频的用量/火候等关键信息多在旁白里，建议开启）
          </span>
        </el-form-item>
        <el-form-item v-if="configForm.videoTranscribeAudio" label="ASR 模型">
          <el-select
            v-model="configForm.videoAsrModel"
            clearable
            filterable
            placeholder="默认：部署配置的本地 Whisper 档位"
            style="width: 100%"
          >
            <el-option-group label="本地">
              <el-option
                v-for="item in localAsrModelOptions"
                :key="item.value"
                :label="item.label"
                :value="item.value"
              />
            </el-option-group>
            <el-option-group v-if="asrModels.length" label="云端模型">
              <el-option
                v-for="model in asrModels"
                :key="model.model"
                :label="model.model"
                :value="model.model"
              />
            </el-option-group>
          </el-select>
        </el-form-item>
        <el-form-item v-if="configForm.videoTranscribeAudio" label="旁白热词">
          <el-input
            v-model="configForm.videoHotwordsText"
            type="textarea"
            :rows="2"
            placeholder="旁白中的专有名词，用逗号/顿号分隔；仅本地 ASR 生效"
          />
        </el-form-item>
        <el-form-item v-if="configForm.videoTranscribeAudio" label="旁白语言">
          <el-select
            v-model="configForm.videoAsrLanguage"
            clearable
            placeholder="自动检测"
            style="width: 100%"
          >
            <el-option label="自动检测" value="" />
            <el-option label="中文" value="zh" />
            <el-option label="英文" value="en" />
            <el-option label="日文" value="ja" />
            <el-option label="韩文" value="ko" />
          </el-select>
        </el-form-item>
        <el-form-item label="步骤综合">
          <el-switch v-model="configForm.videoStepsEnabled" />
          <span class="field-hint">
            用 LLM 把逐帧描述与旁白综合为可执行的操作步骤（带帧层覆盖率校验，漏帧自动重试，仍缺则告警跳过不阻塞文档）
          </span>
        </el-form-item>
        <el-form-item v-if="configForm.videoStepsEnabled" label="综合 LLM">
          <el-select
            v-model="configForm.videoStepsLlmModel"
            clearable
            filterable
            placeholder="留空时继承空间默认 LLM"
            style="width: 100%"
          >
            <el-option
              v-for="model in llmModels"
              :key="model.model"
              :label="model.model"
              :value="model.model"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="configForm.videoStepsEnabled" label="步骤上限">
          <el-input-number
            v-model="configForm.videoStepsMaxSteps"
            :min="1"
            :max="200"
            style="width: 100%"
          />
          <span class="field-hint">超出的步骤截断，默认 30（长视频可调大）</span>
        </el-form-item>
        <el-form-item label="叙事合成">
          <el-switch v-model="configForm.videoNarrativeSynthesis" />
          <span class="field-hint">
            解析完成后用 LLM 把碎片描述合成为章节化叙事文档（与碎片块并存；问答命中视频内容时自动附带章节摘要，回答"这个视频讲了什么"类问题质量更好）。每个长视频约 9 次 LLM 调用，建议只对重要视频开启
          </span>
        </el-form-item>
        <el-form-item v-if="configForm.videoNarrativeSynthesis" label="叙事 LLM">
          <el-select
            v-model="configForm.videoNarrativeLlmModel"
            clearable
            filterable
            placeholder="留空时继承空间默认 LLM"
            style="width: 100%"
          >
            <el-option
              v-for="model in llmModels"
              :key="model.model"
              :label="model.model"
              :value="model.model"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="configForm.videoNarrativeSynthesis" label=" ">
          <el-alert
            v-if="configForm.videoStrategy === 'rewrite'"
            type="warning"
            :closable="false"
            show-icon
            title="当前策略已是 rewrite（描述后重写连贯），再开叙事合成会对同一段内容做两轮连贯化、双倍 LLM 成本，一般二选一即可。"
          />
        </el-form-item>
      </el-form>
    </div>

    <div v-if="hasAudio" class="sub-section">
      <h4 class="sub-title">音频解析</h4>
      <p class="sub-desc">
        ASR 模型可选本地 Whisper 各档位或已配置的云端模型；留空默认使用部署配置的本地档位（生产默认 large-v3）。
      </p>

      <el-form :model="configForm" label-width="120px" class="config-form">
        <el-form-item label="ASR 模型">
          <el-select
            v-model="configForm.audioAsrModel"
            clearable
            filterable
            placeholder="默认：部署配置的本地 Whisper 档位"
            style="width: 100%"
          >
            <el-option-group label="本地">
              <el-option
                v-for="item in localAsrModelOptions"
                :key="item.value"
                :label="item.label"
                :value="item.value"
              />
            </el-option-group>
            <el-option-group
              v-if="asrModels.length"
              label="云端模型"
            >
              <el-option
                v-for="model in asrModels"
                :key="model.model"
                :label="model.model"
                :value="model.model"
              />
            </el-option-group>
          </el-select>
          <div v-if="configForm.audioAsrModel" class="field-hint">
            {{ isLocalAsrModel(configForm.audioAsrModel)
              ? '使用本地 Whisper 转写，无需 API 配置'
              : '使用该云端模型的 API 凭证转写，请在模型管理中确认已配置' }}
          </div>
        </el-form-item>
        <el-form-item label="语言">
          <el-select
            v-model="configForm.audioAsrLanguage"
            clearable
            placeholder="自动检测"
            style="width: 100%"
          >
            <el-option label="自动检测" value="" />
            <el-option label="中文" value="zh" />
            <el-option label="英文" value="en" />
            <el-option label="日文" value="ja" />
            <el-option label="韩文" value="ko" />
          </el-select>
        </el-form-item>
        <el-form-item label="热词">
          <el-input
            v-model="configForm.audioHotwordsText"
            type="textarea"
            :rows="2"
            placeholder="产品名、人名、术语等，用逗号/顿号分隔，如：NovaMind，RAG，知识库"
          />
          <div class="field-hint">
            提升专有名词识别率；仅本地 ASR 生效（云端模型暂不支持，保存后仍会保留配置）。
          </div>
        </el-form-item>
        <el-form-item label="转写清洗">
          <el-switch v-model="configForm.audioCleanEnabled" />
          <span class="field-hint">
            用 LLM 逐批清洗口播稿（去口水词、口语书面化）：清洗稿入库检索，原始稿存档溯源；清洗失败自动降级用原始稿
          </span>
        </el-form-item>
        <el-form-item v-if="configForm.audioCleanEnabled" label="清洗模型">
          <el-select
            v-model="configForm.audioCleanLlmModel"
            clearable
            filterable
            placeholder="留空时使用用户默认 LLM"
            style="width: 100%"
          >
            <el-option
              v-for="model in llmModels"
              :key="model.model"
              :label="model.model"
              :value="model.model"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="切分方式">
          <el-select v-model="configForm.audioSplitMode" style="width: 100%">
            <el-option
              v-for="item in audioSplitModeItems"
              :key="item.value"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
          <div class="field-hint">
            {{ audioSplitModeItems.find((i) => i.value === configForm.audioSplitMode)?.desc }}
          </div>
        </el-form-item>
        <el-form-item
          v-if="configForm.audioSplitMode === 'pause_topic'"
          label="停顿阈值"
        >
          <el-input-number
            v-model="configForm.audioPauseGapSeconds"
            :min="0"
            :max="10"
            :step="0.1"
            :precision="1"
            placeholder="0.8"
            style="width: 100%"
          />
          <span class="field-hint">
            相邻语句停顿超过该秒数视为话题边界强制切开，0~10，默认 0.8（说话人换气/换话题的量级）
          </span>
        </el-form-item>
        <el-form-item label="说话人分离">
          <el-switch v-model="configForm.audioDiarizationEnabled" />
          <span class="field-hint">
            每段转写标注说话人（写入 chunk 元数据）；仅 DashScope 云端模型支持，本地 Whisper 配置后忽略
          </span>
        </el-form-item>
        <el-form-item
          v-if="configForm.audioDiarizationEnabled"
          label="说话人数量"
        >
          <el-input-number
            v-model="configForm.audioSpeakerCount"
            :min="2"
            :max="100"
            placeholder="自动"
            style="width: 100%"
          />
          <span class="field-hint">参考值 2~100，仅辅助分离算法不保证精确人数，留空自动判断</span>
        </el-form-item>
      </el-form>
    </div>
  </div>
</template>

<script setup lang="ts">
/** 知识库配置弹窗的多模态解析分区：图片/视频/音频三块的解析策略与参数表单 */
import { computed } from 'vue'
import type { AvailableModelItem } from '@/api/types'
import {
  type ImageStrategy,
  type VideoStrategy,
  audioSplitModeItems,
  localAsrModelOptions,
  videoStrategyItems,
} from './kbConfig'

type MultimodalParsingFormModel = {
  imageStrategy: ImageStrategy
  imageOcrTask: 'document_parsing' | 'multi_lan' | null
  imageVlmModel: string
  imageVlmFallbackModel: string
  imageVlmSkipOnQuotaError: boolean
  videoStrategy: VideoStrategy
  videoFrameInterval: number
  videoMaxFrames: number
  videoVlmModel: string
  videoSceneThreshold: number | null
  videoDedupSimilarityThreshold: number | null
  videoGroupSize: number | null
  videoFrameSeqChunkFrames: number | null
  videoNativeChunkSec: number | null
  videoNativeMinTailSec: number | null
  videoNativeConcurrency: number | null
  videoNativeFallbackToFrameSeq: boolean
  videoSceneMinInterval: number | null
  videoTranscribeAudio: boolean
  videoAsrModel: string
  videoAsrLanguage: string
  videoHotwordsText: string
  videoVlmFallbackModel: string
  videoVlmSkipOnQuotaError: boolean
  videoStepsEnabled: boolean
  videoStepsLlmModel: string
  videoStepsMaxSteps: number
  videoNarrativeSynthesis: boolean
  videoNarrativeLlmModel: string
  audioAsrModel: string
  audioAsrLanguage: string
  audioHotwordsText: string
  audioCleanEnabled: boolean
  audioCleanLlmModel: string
  audioSplitMode: string
  audioPauseGapSeconds: number | null
  audioDiarizationEnabled: boolean
  audioSpeakerCount: number | null
}

const props = defineProps<{
  configForm: MultimodalParsingFormModel
  hasImage: boolean
  hasVideo: boolean
  hasAudio: boolean
  /** VLM 合并池（图片池+视频池）：图片解析下拉用（服务端有视频池回落） */
  vlmModels: AvailableModelItem[]
  /** VLM 视频池：视频解析下拉严格使用（视频能力必须显式声明） */
  vlmVideoModels: AvailableModelItem[]
  asrModels: AvailableModelItem[]
  llmModels: AvailableModelItem[]
}>()

// ===== 视频策略 → 参数可见性（与后端 process_video_document 消费矩阵一致） =====
// scene/video_native 抽帧走场景检测（消费场景阈值/最小帧间隔；native 的切换点即聚片边界）；
// 其余 5 策略走固定间隔抽帧（frame_interval；frame_seq 另以其计算 fps）。
// max_frames 全部策略都消费，恒显示。
const usesSceneDetection = computed(
  () =>
    props.configForm.videoStrategy === 'scene' ||
    props.configForm.videoStrategy === 'video_native',
)
const usesFixedInterval = computed(
  () =>
    props.configForm.videoStrategy !== 'scene' &&
    props.configForm.videoStrategy !== 'video_native',
)

function isLocalAsrModel(model: string): boolean {
  return model.startsWith('faster-whisper-')
}
</script>

<style scoped>
.sub-section {
  margin-bottom: 20px;
  padding: 22px;
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-2xl);
  background: var(--color-bg-card-elevated);
  box-shadow: var(--shadow-sm);
}

.sub-title {
  margin: 0 0 6px;
  font-size: var(--text-lg);
}

.sub-desc {
  margin: 0 0 18px;
  color: var(--color-text-muted);
  font-size: var(--text-sm);
  line-height: var(--leading-relaxed);
}

:deep(.el-radio-group) {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

:deep(.el-radio) {
  margin-right: 0;
  padding: 10px 14px;
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-full);
  background: var(--color-bg-card);
}

:deep(.el-radio.is-checked) {
  border-color: var(--color-border-focus);
  background: var(--color-primary-subtle);
}

.strategy-desc {
  margin-top: 6px;
  color: var(--color-text-muted);
  font-size: var(--text-sm);
}

.field-hint {
  display: block;
  margin-top: 4px;
  color: var(--color-text-muted);
  font-size: var(--text-sm);
  line-height: var(--leading-relaxed);
}
</style>
