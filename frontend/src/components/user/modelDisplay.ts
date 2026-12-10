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

/** 每个类型的能力提示（注册表单选中即显，降低"图片/视频 VLM"混淆） */
export const MODEL_TYPE_HINTS: Record<ModelType, string> = {
  llm: '文本生成/对话/摘要，走通用 chat 线',
  vlm_image: '图片理解（描述/转写），走通用 chat 线',
  vlm_video: '视频理解，仅 Qwen 兼容端点（百炼/vLLM 自托管）支持，协议 qwen_video',
  embedding: '文本向量化，用于语义检索（自动探测维度）',
  rerank: '检索结果重排序，走 /rerank 事实标准接口',
  asr: '音频转写（本地 Whisper 或云端 API）',
}

// ===== 协议优先注册（厂商目录不进 UI，用户只认协议） =====

/** 协议选项：label/desc 给用户看；providerKey 是后端目录键（新建实例静默映射用）；
 *  instanceProtocol 匹配已有实例的 protocol 值（实例主协议） */
export interface ProtocolOption {
  key: string
  label: string
  desc: string
  providerKey: string
  instanceProtocol: string
  /** Base URL 填写示例（向导③在输入框下方展示） */
  urlExample?: string
}

export const PROTOCOL_OPTIONS: Record<string, ProtocolOption> = {
  openai: {
    key: 'openai',
    label: 'OpenAI 兼容',
    desc: '任意 OpenAI 兼容端点（官方/云厂商/中转/vLLM），填 Base URL + Key',
    providerKey: 'openai_compatible',
    instanceProtocol: 'openai',
    urlExample: '示例：https://dashscope.aliyuncs.com/compatible-mode/v1（阿里百炼）｜ https://api.deepseek.com/v1（DeepSeek）｜ https://open.bigmodel.cn/api/paas/v4（智谱）',
  },
  anthropic: {
    key: 'anthropic',
    label: 'Anthropic',
    desc: 'Anthropic 官方或兼容网关',
    providerKey: 'anthropic',
    instanceProtocol: 'anthropic',
    urlExample: '留空 = https://api.anthropic.com（官方默认）',
  },
  ollama: {
    key: 'ollama',
    label: 'Ollama',
    desc: '本地 Ollama（默认 http://localhost:11434，无需 Key）',
    providerKey: 'ollama',
    instanceProtocol: 'ollama',
    urlExample: 'http://localhost:11434（本机默认）',
  },
  qwen_video: {
    key: 'qwen_video',
    label: 'Qwen 视频扩展',
    desc: '视频帧/URL 输入，仅 Qwen 兼容端点（百炼/vLLM）支持',
    providerKey: 'openai_compatible',
    instanceProtocol: 'openai',
    urlExample: '示例：https://dashscope.aliyuncs.com/compatible-mode/v1（阿里百炼）',
  },
  cohere: {
    key: 'cohere',
    label: 'Rerank 标准接口',
    desc: '/rerank 事实标准（Cohere schema），Cohere/硅基/智谱/Jina/vLLM 通用',
    providerKey: 'openai_compatible',
    instanceProtocol: 'openai',
    urlExample: '示例：https://api.siliconflow.cn/v1（硅基）｜ https://api.cohere.com（Cohere 官方）',
  },
  'asr-local': {
    key: 'asr-local',
    label: '本地 Whisper（免费）',
    desc: '在本机 GPU 上转写，音频不出服务器：无需 URL/Key/联网，开箱即用（模型已随部署装好）',
    providerKey: 'asr_local_whisper',
    instanceProtocol: 'local',
  },
  'asr-openai': {
    key: 'asr-openai',
    label: 'Whisper API（按量付费）',
    desc: '上传音频到云端转写：需填 OpenAI 兼容端点的 URL + API Key',
    providerKey: 'asr_openai_whisper',
    instanceProtocol: 'openai',
    urlExample: '留空 = https://api.openai.com/v1（官方）；Groq/硅基填对应兼容端点',
  },
  'asr-dashscope': {
    key: 'asr-dashscope',
    label: '阿里 Paraformer（按量付费）',
    desc: '上传音频到阿里云转写：需填 DashScope 的 API Key',
    providerKey: 'asr_dashscope_paraformer',
    instanceProtocol: 'dashscope',
  },
}

/** 本地 faster-whisper 支持的转写档位（与后端 LOCAL_WHISPER_SUPPORTED_MODELS 对齐，不含 large-v2） */
export const LOCAL_WHISPER_TIERS = ['tiny', 'base', 'small', 'medium', 'large-v3'] as const

/** 每个数据类型支持的协议选项（与后端工厂注册表/目录白名单对齐） */
export const PROTOCOLS_BY_TYPE: Record<ModelType, ProtocolOption[]> = {
  llm: [PROTOCOL_OPTIONS.openai!, PROTOCOL_OPTIONS.anthropic!, PROTOCOL_OPTIONS.ollama!,],
  vlm_image: [PROTOCOL_OPTIONS.openai!, PROTOCOL_OPTIONS.anthropic!, PROTOCOL_OPTIONS.ollama!,],
  vlm_video: [PROTOCOL_OPTIONS.qwen_video!,],
  embedding: [PROTOCOL_OPTIONS.openai!, PROTOCOL_OPTIONS.ollama!,],
  rerank: [PROTOCOL_OPTIONS.cohere!,],
  asr: [
    PROTOCOL_OPTIONS['asr-local']!,
    PROTOCOL_OPTIONS['asr-openai']!,
    PROTOCOL_OPTIONS['asr-dashscope']!,
  ],
}

/** 经典配置伪厂商键（回填后仍内联持凭据的存量行分组；目录键均为小写下划线风格，不会冲突） */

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
