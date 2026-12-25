/**
 * Knowledge-base document helpers shared by document-related views.
 */
import { ref } from 'vue'
import type { SpaceConfig } from '@/api/types'
import { MODALITY_ACCEPT_MAP, MODALITY_MAX_SIZE_MB } from '@/api/types'
import { knowledgeBaseApi } from '@/api/knowledge/knowledgeBase'

/** 解析能力描述符缓存（formats 键 → accept 扩展名串）。在空间文档视图挂载时
 * 调 loadParsingDescriptors 填充；未拉取/拉取失败时回落 MODALITY_ACCEPT_MAP 静态表。 */
const descriptorAcceptMap = ref<Record<string, string> | null>(null)

let _descriptorsLoading = false

/** 拉取后端解析能力描述符并更新 accept 缓存（幂等；失败静默回落静态表）。
 * 后端新增文件格式后，视图只需在挂载时调用本函数，前端静态表无需同步。 */
export async function loadParsingDescriptors(spaceId: number): Promise<void> {
  if (_descriptorsLoading) return
  _descriptorsLoading = true
  try {
    const descriptors = await knowledgeBaseApi.getParsingDescriptors(spaceId)
    const map: Record<string, string> = {}
    for (const [modality, exts] of Object.entries(descriptors.formats)) {
      map[modality] = exts.join(',')
    }
    descriptorAcceptMap.value = map
  } catch {
    descriptorAcceptMap.value = null
  } finally {
    _descriptorsLoading = false
  }
}

function _acceptMap(): Record<string, string> {
  return descriptorAcceptMap.value ?? MODALITY_ACCEPT_MAP
}

/** 任务状态码 → 展示文案与 el-tag 类型（数字键为后端原始枚举） */
export const taskStatusMap: Record<
  number,
  { text: string; type: 'success' | 'warning' | 'danger' | 'info' | 'primary' }
> = {
  0: { text: '待处理', type: 'info' },
  1: { text: '处理中', type: 'warning' },
  2: { text: '已完成', type: 'info' },
  3: { text: '失败', type: 'danger' },
  4: { text: '已取消', type: 'info' },
}

/** 文档状态字符串 → 展示文案与 el-tag 类型（兼容历史数字字符串键） */
export const docStatusMap: Record<
  string,
  { text: string; type: 'success' | 'warning' | 'danger' | 'info' | 'primary' }
> = {
  pending: { text: '待处理', type: 'info' },
  processing: { text: '处理中', type: 'warning' },
  completed: { text: '已完成', type: 'info' },
  failed: { text: '失败', type: 'danger' },
  cancelled: { text: '已取消', type: 'info' },
  '0': { text: '待处理', type: 'info' },
  '1': { text: '处理中', type: 'warning' },
  '2': { text: '已完成', type: 'info' },
  '3': { text: '失败', type: 'danger' },
  '4': { text: '已取消', type: 'info' },
}

/** 文件扩展名 → 类型章配色 CSS 变量映射。
 * bg/color = --color-doctype-* 淡底+彩字对（详情页等浅章场景）；
 * solid = --color-doctype-solid-* 实色底（文档列表 32px 白字章，主题不变）。
 * chat 气泡等次要场景继续用中性 --color-file-*，三族并存。 */
export const fileTypeStyles: Record<
  string,
  { bg: string; color: string; solid: string }
> = {
  pdf: { bg: 'var(--color-doctype-pdf-bg)', color: 'var(--color-doctype-pdf)', solid: 'var(--color-doctype-solid-pdf)' },
  docx: { bg: 'var(--color-doctype-word-bg)', color: 'var(--color-doctype-word)', solid: 'var(--color-doctype-solid-word)' },
  doc: { bg: 'var(--color-doctype-word-bg)', color: 'var(--color-doctype-word)', solid: 'var(--color-doctype-solid-word)' },
  txt: { bg: 'var(--color-doctype-text-bg)', color: 'var(--color-doctype-text)', solid: 'var(--color-doctype-solid-text)' },
  md: { bg: 'var(--color-doctype-text-bg)', color: 'var(--color-doctype-text)', solid: 'var(--color-doctype-solid-text)' },
  xlsx: { bg: 'var(--color-doctype-excel-bg)', color: 'var(--color-doctype-excel)', solid: 'var(--color-doctype-solid-excel)' },
  xls: { bg: 'var(--color-doctype-excel-bg)', color: 'var(--color-doctype-excel)', solid: 'var(--color-doctype-solid-excel)' },
  csv: { bg: 'var(--color-doctype-excel-bg)', color: 'var(--color-doctype-excel)', solid: 'var(--color-doctype-solid-excel)' },
  pptx: { bg: 'var(--color-doctype-ppt-bg)', color: 'var(--color-doctype-ppt)', solid: 'var(--color-doctype-solid-ppt)' },
  ppt: { bg: 'var(--color-doctype-ppt-bg)', color: 'var(--color-doctype-ppt)', solid: 'var(--color-doctype-solid-ppt)' },
  html: { bg: 'var(--color-doctype-text-bg)', color: 'var(--color-doctype-text)', solid: 'var(--color-doctype-solid-text)' },
  json: { bg: 'var(--color-doctype-text-bg)', color: 'var(--color-doctype-text)', solid: 'var(--color-doctype-solid-text)' },
  jpg: { bg: 'var(--color-doctype-image-bg)', color: 'var(--color-doctype-image)', solid: 'var(--color-doctype-solid-image)' },
  jpeg: { bg: 'var(--color-doctype-image-bg)', color: 'var(--color-doctype-image)', solid: 'var(--color-doctype-solid-image)' },
  png: { bg: 'var(--color-doctype-image-bg)', color: 'var(--color-doctype-image)', solid: 'var(--color-doctype-solid-image)' },
  gif: { bg: 'var(--color-doctype-image-bg)', color: 'var(--color-doctype-image)', solid: 'var(--color-doctype-solid-image)' },
  webp: { bg: 'var(--color-doctype-image-bg)', color: 'var(--color-doctype-image)', solid: 'var(--color-doctype-solid-image)' },
  mp4: { bg: 'var(--color-doctype-video-bg)', color: 'var(--color-doctype-video)', solid: 'var(--color-doctype-solid-video)' },
  mov: { bg: 'var(--color-doctype-video-bg)', color: 'var(--color-doctype-video)', solid: 'var(--color-doctype-solid-video)' },
  avi: { bg: 'var(--color-doctype-video-bg)', color: 'var(--color-doctype-video)', solid: 'var(--color-doctype-solid-video)' },
  mkv: { bg: 'var(--color-doctype-video-bg)', color: 'var(--color-doctype-video)', solid: 'var(--color-doctype-solid-video)' },
  webm: { bg: 'var(--color-doctype-video-bg)', color: 'var(--color-doctype-video)', solid: 'var(--color-doctype-solid-video)' },
  mp3: { bg: 'var(--color-doctype-audio-bg)', color: 'var(--color-doctype-audio)', solid: 'var(--color-doctype-solid-audio)' },
  wav: { bg: 'var(--color-doctype-audio-bg)', color: 'var(--color-doctype-audio)', solid: 'var(--color-doctype-solid-audio)' },
  flac: { bg: 'var(--color-doctype-audio-bg)', color: 'var(--color-doctype-audio)', solid: 'var(--color-doctype-solid-audio)' },
  aac: { bg: 'var(--color-doctype-audio-bg)', color: 'var(--color-doctype-audio)', solid: 'var(--color-doctype-solid-audio)' },
  ogg: { bg: 'var(--color-doctype-audio-bg)', color: 'var(--color-doctype-audio)', solid: 'var(--color-doctype-solid-audio)' },
  m4a: { bg: 'var(--color-doctype-audio-bg)', color: 'var(--color-doctype-audio)', solid: 'var(--color-doctype-solid-audio)' },
}

/** 分块类型标识 → 中文展示标签 */
export const chunkTypeLabels: Record<string, string> = {
  text: '文本',
  image: '图片',
  video: '视频',
  audio: '音频',
  // wiki 页 ES 同步（chunk_type="wiki_page"，wiki_es_sync.py）出现在检索结果中
  wiki_page: 'Wiki',
}

/** 按文件名取扩展名并查样式，未知类型回退到 txt 样式 */
export function getFileTypeStyle(filename: string): { bg: string; color: string; solid: string } {
  const ext = filename?.split('.').pop()?.toLowerCase() || ''
  return (
    fileTypeStyles[ext] || {
      bg: 'var(--color-doctype-text-bg)',
      color: 'var(--color-doctype-text)',
      solid: 'var(--color-doctype-solid-text)',
    }
  )
}

/** 按空间启用的模态聚合出上传 accept 扩展名串（逗号分隔、去重）。
 * 优先取描述符缓存（loadParsingDescriptors 已拉取时），否则静态表。 */
export function getUploadAccept(spaceTypes: string[]): string {
  const acceptMap = _acceptMap()
  const exts = new Set<string>()
  for (const t of spaceTypes) {
    const accept = acceptMap[t]
    if (accept) accept.split(',').forEach((e) => exts.add(e))
  }
  return [...exts].join(',')
}

/** 按扩展名反查所属模态的上传大小上限（MB），未命中回退 100MB */
export function getFileMaxSize(ext: string): number {
  for (const [modality, accept] of Object.entries(_acceptMap())) {
    const exts = accept.split(',').map((e) => e.replace('.', '').trim())
    if (exts.includes(ext.toLowerCase())) return MODALITY_MAX_SIZE_MB[modality] || 100
  }
  return 100
}

/** 判断空间是否启用了某模态（容忍 undefined/null 入参） */
export function hasModality(spaceTypes: string[] | undefined | null, modality: string): boolean {
  return Array.isArray(spaceTypes) && spaceTypes.includes(modality)
}

/** 归一化后端 space_type 到模态数组；空/旧格式一律收敛为 ['text'] */
export function normalizeSpaceTypes(config: SpaceConfig | null | undefined): string[] {
  const raw = config?.space_type
  if (!raw) return ['text']
  if (Array.isArray(raw)) return raw
  if (raw === 'text') return ['text']
  return ['text']
}

/** 根据文件扩展名返回文件类型分类 */
export function getFileTypeCategory(fileType: string): 'text' | 'image' | 'video' | 'audio' {
  const imageTypes = ['jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp']
  const videoTypes = ['mp4', 'mov', 'avi', 'mkv', 'webm']
  const audioTypes = ['mp3', 'wav', 'flac', 'aac', 'ogg', 'm4a']
  const ext = fileType?.toLowerCase() || ''
  if (imageTypes.includes(ext)) return 'image'
  if (videoTypes.includes(ext)) return 'video'
  if (audioTypes.includes(ext)) return 'audio'
  return 'text'
}
