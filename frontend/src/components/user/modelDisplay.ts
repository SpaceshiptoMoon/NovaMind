/**
 * 模型管理页的展示辅助：模型类型标签与扩展配置 JSON 解析。
 * 类型清单与后端 ModelType 白名单同源（llm/embedding/rerank/vlm_image/vlm_video/asr，
 * vlm 按输入模态拆分：图片流 / 视频流）。
 */
import { ElMessage } from 'element-plus'
import type { ModelType } from '@/api/types'

/** 模型类型的中文展示标签（默认模型面板/表格/表单共用） */
export const MODEL_TYPE_LABELS: Record<ModelType, string> = {
  llm: 'LLM 文本',
  embedding: 'Embedding',
  rerank: 'Rerank',
  vlm_image: 'VLM 图片',
  vlm_video: 'VLM 视频',
  asr: 'ASR 语音',
}

/** 默认模型面板的固定展示顺序 */
export const MODEL_TYPE_ORDER: ModelType[] = [
  'llm',
  'embedding',
  'rerank',
  'vlm_image',
  'vlm_video',
  'asr',
]

/** 注册表单的类型分组（按业务场景聚类，6 类型平铺难以辨识） */
export const MODEL_TYPE_GROUPS: { label: string; types: ModelType[] }[] = [
  { label: '文本生成', types: ['llm'] },
  { label: '视觉理解', types: ['vlm_image', 'vlm_video'] },
  { label: '检索增强', types: ['embedding', 'rerank'] },
  { label: '语音识别', types: ['asr'] },
]

/** 每个类型的能力提示（注册表单选中即显，降低"图片/视频 VLM"混淆） */
export const MODEL_TYPE_HINTS: Record<ModelType, string> = {
  llm: '文本生成/对话/摘要，走通用 chat 线',
  vlm_image: '图片理解（描述/转写），走通用 chat 线',
  vlm_video: '视频理解，仅 Qwen 兼容端点（百炼/vLLM 自托管）支持，协议 qwen_video',
  embedding: '文本向量化，用于语义检索（自动探测维度）',
  rerank: '检索结果重排序，走 /rerank 事实标准接口',
  asr: '音频转写（本地 Whisper 或云端 API）',
}

/** 经典配置伪厂商键（回填后仍内联持凭据的存量行分组；目录键均为小写下划线风格，不会冲突） */
export const LEGACY_PROVIDER_KEY = '__legacy__'

/**
 * 解析扩展配置 textarea 的 JSON 文本。
 *
 * @param text 用户输入的 JSON 字符串（空串视为未填写）
 * @returns 解析后的对象；未填写返回 undefined
 * @throws 解析失败时 toast 提示并抛出 Error('invalid json')，由调用方中断提交
 */
export function parseExtraConfigJson(text: string): Record<string, unknown> | undefined {
  if (!text.trim()) return undefined
  try {
    return JSON.parse(text)
  } catch {
    ElMessage.error('扩展配置 JSON 格式错误')
    throw new Error('invalid json')
  }
}
