/** 知识库配置辅助：文本/图片/视频解析策略与 Wiki 生成配置的表单 ↔ 后端 config 双向转换 */
import type { TextParsingConfig, WikiGenerationConfig } from '@/api/types'

/** 文本解析策略：default（内置 reader）或 deepdoc */
export type TextStrategy = 'default' | 'deepdoc'
/** PDF 文本解析策略：default（Python 库纯文字层，快，仅电子版）/
 * deepdoc（文字层+OCR 融合，默认，扫描件适用）/ external_ocr（扫描件整本交外部 OCR）/
 * vlm（逐页图 → VLM 转写 markdown，版面还原度最高，成本随页数线性） */
export type PdfStrategy = 'default' | 'deepdoc' | 'external_ocr' | 'vlm'
/** PPT 解析策略：deepdoc（python-pptx 文本抽取）或 vlm（soffice 转图后逐页转写，需环境有 soffice） */
export type PptStrategy = 'deepdoc' | 'vlm'
/** 外部 OCR 任务：document_parsing（整本 PDF 直传带版面）/ multi_lan（逐页纯文本） */
export type OcrTask = 'document_parsing' | 'multi_lan'
/** 图片解析策略：VLM 描述 / VLM 文档转写 / DeepDoc OCR / 合并 / 外部 OCR */
export type ImageStrategy = 'vlm' | 'vlm_doc' | 'deepdoc_ocr' | 'combined' | 'external_ocr'
/** 视频解析策略：7 种抽帧/去重/描述组合预设 */
export type VideoStrategy =
  | 'simple'
  | 'scene'
  | 'dedup'
  | 'grouped'
  | 'rewrite'
  | 'frame_seq'
  | 'video_native'
  | 'adaptive'

/** 视频解析策略选项（7 预设映射到抽帧/去重/描述三阶段组合）。 */
export const videoStrategyItems: Array<{
  value: VideoStrategy
  label: string
  desc: string
  disabled?: boolean
}> = [
  { value: 'simple', label: '逐帧描述', desc: '固定间隔抽帧 + 逐帧单图描述（默认）' },
  { value: 'scene', label: '场景抽帧', desc: '按镜头切换点抽帧 + 逐帧描述' },
  { value: 'dedup', label: '相似去重', desc: '固定间隔 + 相似帧去重 + 逐帧描述' },
  { value: 'grouped', label: '分组描述', desc: '多帧一组喂 VLM 多图生成连贯描述' },
  { value: 'rewrite', label: '重写连贯', desc: '逐帧描述后 LLM 重写润色（保留时间锚点）' },
  {
    value: 'frame_seq',
    label: '帧序列',
    desc: '整段帧序列以伪视频喂 VLM，模型感知时序（需注册 VLM(视频) 类型模型）',
  },
  {
    value: 'video_native',
    label: '视频直输',
    desc: '按场景切换切片直输 VLM，慢切换场景（会议/讲座）最优（需 VLM(视频) 类型 + minio 公网端点；录屏不推荐）',
  },
  {
    value: 'adaptive',
    label: '自适应代表帧',
    desc: '粗采候选 + 全局代表帧选择（最远点采样）：静态内容自动塌缩、动态内容保证覆盖，用最少帧代表全片；预算即帧数上限，零调参',
  },
]

/** 本地 faster-whisper 档位选项（与后端 split_local_whisper_model_name 支持档位一致；
 * 留空 = 部署默认档，由 YAML knowledge_base.parsing.local_whisper_model 决定）。 */
export const localAsrModelOptions: Array<{ value: string; label: string }> = [
  { value: 'faster-whisper-tiny', label: '本地 Whisper tiny（最快，~75MB）' },
  { value: 'faster-whisper-base', label: '本地 Whisper base（~140MB）' },
  { value: 'faster-whisper-small', label: '本地 Whisper small（~460MB，CPU 可跑）' },
  { value: 'faster-whisper-medium', label: '本地 Whisper medium（~1.5GB）' },
  { value: 'faster-whisper-large-v2', label: '本地 Whisper large-v2（~3GB）' },
  { value: 'faster-whisper-large-v3', label: '本地 Whisper large-v3（~3GB，中文最准，生产默认）' },
]

/** 音频切分模式选项（与后端 AudioParsingConfig.split_mode 语义一致）。 */
export const audioSplitModeItems: Array<{ value: string; label: string; desc: string }> = [
  { value: '', label: '通用切分', desc: '复用知识库顶层切分配置（递归按行累积）' },
  {
    value: 'pause_topic',
    label: '停顿边界优先',
    desc: 'ASR segment 停顿间隙强制切边界（硬墙），组内按分块大小封块',
  },
]

/** 校验视频策略枚举，非法值回退默认 simple */
export function getVideoStrategyValue(value: unknown): VideoStrategy {
  const allowed: VideoStrategy[] = [
    'simple',
    'scene',
    'dedup',
    'grouped',
    'rewrite',
    'frame_seq',
    'video_native',
    'adaptive',
  ]
  return (allowed as string[]).includes(value as string) ? (value as VideoStrategy) : 'simple'
}

/** 各文本类型解析策略在表单里的字段名（pdf/ppt 除外——pdf 有专属面板，
 * ppt 有 vlm 模型联动，均在模板单独渲染） */
export type TextStrategyField =
  | 'docxStrategy'
  | 'excelStrategy'
  | 'epubStrategy'
  | 'markdownStrategy'
  | 'htmlStrategy'
  | 'txtStrategy'
  | 'jsonStrategy'

/** 文本类型策略选项；deepdocOnly 标记的类型（Excel/EPUB）后端 default 模式
 * 无 reader，仅支持 DeepDoc，前端不显示「默认」选项。PPT 有 vlm 模型联动，
 * 在模板单独渲染，不进本清单。 */
export const textStrategyItems: Array<{
  key: TextStrategyField
  label: string
  deepdocOnly?: boolean
}> = [
  { key: 'docxStrategy', label: 'DOCX' },
  { key: 'excelStrategy', label: 'Excel', deepdocOnly: true },
  { key: 'epubStrategy', label: 'EPUB', deepdocOnly: true },
  { key: 'markdownStrategy', label: 'Markdown' },
  { key: 'htmlStrategy', label: 'HTML' },
  { key: 'txtStrategy', label: 'TXT' },
  { key: 'jsonStrategy', label: 'JSON' },
]

/** 校验文本策略枚举，仅接受 deepdoc，其余回退 default */
export function getTextStrategyValue(value: unknown): TextStrategy {
  return value === 'deepdoc' ? 'deepdoc' : 'default'
}

/** 校验 PDF 文本策略枚举（default/deepdoc/external_ocr/vlm），非法值回退 deepdoc（后端同款默认） */
export function getPdfStrategyValue(value: unknown): PdfStrategy {
  if (value === 'default' || value === 'deepdoc' || value === 'external_ocr' || value === 'vlm') return value
  return 'deepdoc'
}

/** 校验 PPT 策略枚举（deepdoc/vlm），非法值回退 deepdoc */
export function getPptStrategyValue(value: unknown): PptStrategy {
  return value === 'vlm' ? 'vlm' : 'deepdoc'
}

/** 校验音频切分模式枚举，仅接受 pause_topic，其余回退空（通用切分）。 */
export function getAudioSplitModeValue(value: unknown): string {
  return value === 'pause_topic' ? 'pause_topic' : ''
}

/** deepdocOnly 类型（Excel/PPT/EPUB）唯一合法策略——后端 schema 为 Literal["deepdoc"]，
 * 配置缺失或残留非法值时恒回填 deepdoc（与后端运行时兜底语义一致）。 */
export const DEEPDOC_ONLY_STRATEGY: TextStrategy = 'deepdoc'

/**
 * 问题生成的系统默认提示词模板（用于占位提示）。
 *
 * 后端实际默认模板见 `backend/src/features/knowledge_space/prompts/templates.py`
 * 的 `kb_default_question`（英文，使用 {content}/{count} 单花括号占位符，经
 * PromptManager.format_prompt 渲染）。这里给出其中文对照版本，并改用自定义
 * 模板约定的 {{content}}/{{count}} 双花括号占位符（见
 * `question_generation_service.py` _build_prompt 的自定义分支），用户可直接
 * 复制改写。若两端模板有调整需同步。
 */
export const DEFAULT_QUESTION_PROMPT_TEMPLATE = `留空则使用系统默认模板。自定义时支持占位符 {{content}}（分块内容）与 {{count}}（问题数）。

请严格根据以下文档内容，生成 {{count}} 个用户可能会问的问题。
要求：
1. 仅基于下方文档内容中实际存在的信息，不得引入文档未提及的实体（人名/地名/机构等）
2. 覆盖文档核心信息点
3. 是真实用户会提出的问题
4. 问题清晰简洁
5. 仅输出 JSON 数组，不含其他文本或说明

输出格式：
[{"question": "问题内容", "category": "factual"}]
类别可选：factual / conceptual / procedural

文档内容：
{{content}}`

/** 后端 config.text_parsing → 表单字段（逐类型回填策略） */
export function applyTextParsingConfig(
  target: {
    pdfStrategy: PdfStrategy
    pdfOcrTask: OcrTask | null
    pdfVlmModel: string
    docxStrategy: TextStrategy
    excelStrategy: TextStrategy
    pptStrategy: PptStrategy
    pptVlmModel: string
    epubStrategy: TextStrategy
    markdownStrategy: TextStrategy
    htmlStrategy: TextStrategy
    txtStrategy: TextStrategy
    jsonStrategy: TextStrategy
  },
  textConfig?: TextParsingConfig,
) {
  target.pdfStrategy = getPdfStrategyValue(textConfig?.pdf?.strategy)
  target.pdfOcrTask = textConfig?.pdf?.ocr_task ?? null
  target.pdfVlmModel = textConfig?.pdf?.vlm_model ?? ''
  target.docxStrategy = getTextStrategyValue(textConfig?.docx?.strategy)
  target.excelStrategy = DEEPDOC_ONLY_STRATEGY
  target.pptStrategy = getPptStrategyValue(textConfig?.ppt?.strategy)
  target.pptVlmModel = textConfig?.ppt?.vlm_model ?? ''
  target.epubStrategy = DEEPDOC_ONLY_STRATEGY
  target.markdownStrategy = getTextStrategyValue(textConfig?.markdown?.strategy)
  target.htmlStrategy = getTextStrategyValue(textConfig?.html?.strategy)
  target.txtStrategy = getTextStrategyValue(textConfig?.txt?.strategy)
  target.jsonStrategy = getTextStrategyValue(textConfig?.json?.strategy)
}

/** 表单字段 → 后端 TextParsingConfig（deepdoc 策略时 PDF 固定 parser=full） */
export function buildTextParsingConfigFromForm(source: {
  pdfStrategy: PdfStrategy
  pdfOcrTask: OcrTask | null
  pdfVlmModel: string
  docxStrategy: TextStrategy
  excelStrategy: TextStrategy
  pptStrategy: PptStrategy
  pptVlmModel: string
  epubStrategy: TextStrategy
  markdownStrategy: TextStrategy
  htmlStrategy: TextStrategy
  txtStrategy: TextStrategy
  jsonStrategy: TextStrategy
}): TextParsingConfig {
  return {
    pdf: {
      strategy: source.pdfStrategy,
      // deepdoc 固定走 full（推荐模式）。ocr_task 仅 external_ocr 消费，
      // vlm_model 仅 vlm 消费——其余策略置 undefined 防脏值。
      parser: source.pdfStrategy === 'deepdoc' ? 'full' : undefined,
      ocr_task: source.pdfStrategy === 'external_ocr' ? source.pdfOcrTask : undefined,
      vlm_model: source.pdfStrategy === 'vlm' ? source.pdfVlmModel || undefined : undefined,
    },
    docx: { strategy: source.docxStrategy },
    excel: { strategy: DEEPDOC_ONLY_STRATEGY },
    ppt: {
      strategy: source.pptStrategy,
      vlm_model: source.pptStrategy === 'vlm' ? source.pptVlmModel || undefined : undefined,
    },
    epub: { strategy: DEEPDOC_ONLY_STRATEGY },
    markdown: { strategy: source.markdownStrategy },
    html: { strategy: source.htmlStrategy },
    txt: { strategy: source.txtStrategy },
    json: { strategy: source.jsonStrategy },
  }
}

// ==================== Wiki 生成配置（表单 ↔ 后端 config 双向转换） ====================

/** Wiki 生成粒度：聚焦/标准/穷举三档 */
export type WikiGranularity = 'focused' | 'standard' | 'exhaustive'

/** Wiki 粒度选项（下拉 label + 描述） */
export const wikiGranularityItems: Array<{ value: WikiGranularity; label: string; desc: string }> =
  [
    { value: 'focused', label: '聚焦', desc: '仅提取文档主要主题（3-7 项）' },
    { value: 'standard', label: '标准', desc: '主要主题 + 实质性讨论的实体与概念（默认）' },
    { value: 'exhaustive', label: '穷举', desc: '穷举所有命名实体与概念，适合做术语库' },
  ]

/** 后端 config.wiki → 表单字段 */
export function applyWikiConfig(
  target: {
    wikiEnabled: boolean
    wikiLlmModel: string
    wikiVectorIndexEnabled: boolean
    wikiGranularity: WikiGranularity
    wikiMaxPages: number
    wikiContentInstructions: string
    wikiExtractionInstructions: string
  },
  wikiConfig?: WikiGenerationConfig,
) {
  target.wikiEnabled = wikiConfig?.enabled ?? false
  target.wikiLlmModel = wikiConfig?.llm?.model ?? ''
  target.wikiVectorIndexEnabled = wikiConfig?.vector_index_enabled ?? true
  const granularity = wikiConfig?.granularity ?? 'standard'
  target.wikiGranularity =
    granularity === 'focused' || granularity === 'exhaustive' ? granularity : 'standard'
  target.wikiMaxPages = wikiConfig?.max_pages_per_ingest ?? 50
  target.wikiContentInstructions = wikiConfig?.content_instructions ?? ''
  target.wikiExtractionInstructions = wikiConfig?.extraction_instructions ?? ''
}

/** 表单字段 → 后端 config.wiki；关闭时仅保留开关状态 */
export function buildWikiConfigFromForm(source: {
  wikiEnabled: boolean
  wikiLlmModel: string
  wikiVectorIndexEnabled: boolean
  wikiGranularity: WikiGranularity
  wikiMaxPages: number
  wikiContentInstructions: string
  wikiExtractionInstructions: string
}): WikiGenerationConfig {
  if (!source.wikiEnabled) {
    return { enabled: false }
  }
  return {
    enabled: true,
    llm: source.wikiLlmModel ? { model: source.wikiLlmModel } : undefined,
    vector_index_enabled: source.wikiVectorIndexEnabled,
    granularity: source.wikiGranularity,
    max_pages_per_ingest: source.wikiMaxPages,
    content_instructions: source.wikiContentInstructions || null,
    extraction_instructions: source.wikiExtractionInstructions || null,
  }
}
