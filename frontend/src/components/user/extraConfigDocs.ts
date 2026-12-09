/**
 * 扩展配置（extra_config）文档数据：键清单/类型/默认值/说明。
 * 与后端消费点同源审计（model_config_service 构造点 + quirks._OVERRIDE_KEYS +
 * embedding dimension），后端不认识的键静默忽略——这里只列真实生效的键。
 */
import type { ModelType } from '@/api/types'

export interface ExtraConfigField {
  key: string
  type: 'boolean' | 'number' | 'string'
  /** 建议默认（插入模板时写入的值） */
  default?: boolean | number | string
  desc: string
  /** 适用范围标注（如仅某协议） */
  note?: string
  /** 字符串枚举可选取值（如 auth_type: api_key | bearer） */
  enum?: string[]
}

/** LLM/VLM 族共有键构造器 */
function llmFamilyFields(modelType: 'llm' | 'vlm_image' | 'vlm_video'): ExtraConfigField[] {
  const isOpenAiFamily = modelType !== 'vlm_video'
  return [
    { key: 'timeout', type: 'number', default: 120, desc: '请求超时（秒）' },
    { key: 'max_retries', type: 'number', default: 3, desc: '失败重试次数' },
    { key: 'max_concurrent', type: 'number', default: 5, desc: '并发上限' },
    { key: 'stream_only', type: 'boolean', default: false, desc: '模型仅支持流式调用，自动改走流式聚合' },
    { key: 'force_thinking', type: 'boolean', default: false, desc: '连接探针直接带 enable_thinking', note: '仅 openai / qwen_video 协议（Qwen 系）' },
    { key: 'supports_tools', type: 'boolean', default: false, desc: '显式声明工具调用能力（覆盖类默认）' },
    { key: 'supports_thinking', type: 'boolean', default: false, desc: '显式声明思考模式能力（覆盖类默认）' },
    { key: 'use_max_completion_tokens', type: 'boolean', default: false, desc: '输出上限改用 max_completion_tokens', note: '仅 OpenAI reasoning 系需要' },
    ...(isOpenAiFamily
      ? [{ key: 'prompt_cache_key', type: 'string' as const, desc: '提示缓存键（OpenAI 兼容）' }]
      : []),
    { key: 'auth_type', type: 'string', default: 'api_key', desc: '凭据头语义：x-api-key 或 Bearer', note: '仅 Anthropic 协议', enum: ['api_key', 'bearer'] },
  ]
}

/** 每个数据类型支持的扩展配置键（与后端消费点一一对应） */
export const EXTRA_CONFIG_DOCS: Record<ModelType, ExtraConfigField[]> = {
  llm: llmFamilyFields('llm'),
  vlm_image: llmFamilyFields('vlm_image'),
  vlm_video: llmFamilyFields('vlm_video'),
  embedding: [
    { key: 'timeout', type: 'number', default: 60, desc: '请求超时（秒）' },
    { key: 'max_retries', type: 'number', default: 3, desc: '失败重试次数' },
    { key: 'max_concurrent', type: 'number', default: 5, desc: '并发上限' },
    { key: 'dimension', type: 'number', desc: '期望向量维度（注册时自动探测写回，一般无需手填）' },
  ],
  rerank: [
    { key: 'timeout', type: 'number', default: 30, desc: '请求超时（秒）' },
    { key: 'max_retries', type: 'number', default: 3, desc: '失败重试次数' },
    { key: 'max_concurrent', type: 'number', default: 5, desc: '并发上限' },
  ],
  asr: [],
}

/** 该类型是否支持扩展配置 */
export function supportsExtraConfig(t: ModelType): boolean {
  return (EXTRA_CONFIG_DOCS[t]?.length ?? 0) > 0
}

/** 生成 JSON 模板（写入建议默认值，可直接改值后提交） */
export function extraConfigTemplate(t: ModelType): string {
  const skeleton: Record<string, boolean | number | string> = {}
  for (const f of EXTRA_CONFIG_DOCS[t] ?? []) {
    if (f.default !== undefined) skeleton[f.key] = f.default
    else if (f.type === 'number') skeleton[f.key] = 0
    else skeleton[f.key] = ''
  }
  return JSON.stringify(skeleton, null, 2)
}
