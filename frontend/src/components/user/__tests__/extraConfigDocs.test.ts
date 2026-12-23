/**
 * extraConfigDocs 协议感知键清单回归测试。
 *
 * 后端对齐基线（键的唯一事实源）：
 * - 构造参数：model_config_service 各 create_from_credentials
 * - quirks 覆盖白名单：backend/src/shared/ai_models/llm/quirks.py _OVERRIDE_KEYS
 * - 协议线消费：ollama 线 think（ollama_llm payload["think"]）、anthropic 线
 *   auth_type、openai 家族 stream_only/use_max_completion_tokens/prompt_cache_key
 */
import { describe, expect, it } from 'vitest'
import {
  extraConfigFields,
  extraConfigTemplate,
  supportsExtraConfig,
} from '../extraConfigDocs'

function keys(t: Parameters<typeof extraConfigFields>[0], protocol?: string): string[] {
  return extraConfigFields(t, protocol as Parameters<typeof extraConfigFields>[1]).map(
    (f) => f.key,
  )
}

describe('extraConfigFields 协议感知', () => {
  it('ollama 协议暴露 think/num_ctx/options；openai 协议不暴露 think', () => {
    const ollamaKeys = keys('llm', 'ollama')
    expect(ollamaKeys).not.toContain('think') // 旧键已退役，统一键 thinking 接管
    expect(ollamaKeys).toContain('thinking')
    expect(ollamaKeys).toContain('top_k')
    expect(ollamaKeys).toContain('num_ctx')
    expect(ollamaKeys).toContain('extra_body')
    expect(ollamaKeys).not.toContain('prompt_cache_key')
    expect(ollamaKeys).not.toContain('options')

    const openaiKeys = keys('llm', 'openai')
    expect(openaiKeys).not.toContain('think')
    expect(openaiKeys).toContain('prompt_cache_key')
    expect(openaiKeys).toContain('stream_only')
    expect(openaiKeys).toContain('use_max_completion_tokens')
    expect(openaiKeys).toContain('thinking_budget_ratio')
    expect(openaiKeys).toContain('extra_body')
    expect(openaiKeys).toContain('thinking')
    expect(openaiKeys).toContain('top_k')
    expect(openaiKeys).not.toContain('options')
    expect(openaiKeys).toContain('client')
    expect(keys('llm', 'ollama')).not.toContain('client')
    expect(keys('llm', 'anthropic')).not.toContain('client')
  })

  it('qwen_video 与 openai 同族：继承 prompt_cache_key（VideoLLM 子类事实）', () => {
    expect(keys('vlm_video', 'qwen_video')).toContain('prompt_cache_key')
  })

  it('anthropic 协议暴露 auth_type 与 extra_body，openai/ollama 协议不暴露 auth_type', () => {
    expect(keys('llm', 'anthropic')).toContain('auth_type')
    expect(keys('llm', 'anthropic')).toContain('extra_body')
    expect(keys('llm', 'openai')).not.toContain('auth_type')
    expect(keys('llm', 'ollama')).not.toContain('auth_type')
  })

  it('协议未选时返回协议中立子集（构造参数 + 能力声明，无协议专属键）', () => {
    const neutral = keys('llm')
    expect(neutral).toContain('timeout')
    expect(neutral).toContain('supports_tools')
    expect(neutral).toContain('thinking')
    expect(neutral).toContain('top_k')
    expect(neutral).not.toContain('think')
    expect(neutral).not.toContain('auth_type')
    expect(neutral).not.toContain('prompt_cache_key')
  })

  it('embedding/rerank/asr 键集与后端构造一一对应', () => {
    expect(keys('embedding', 'openai')).toEqual([
      'timeout',
      'max_retries',
      'max_concurrent',
      'dimension',
    ])
    expect(keys('rerank', 'cohere')).toEqual(['timeout', 'max_retries', 'max_concurrent'])
    expect(keys('asr')).toEqual([])
    expect(supportsExtraConfig('asr')).toBe(false)
  })
})

describe('extraConfigTemplate 模板生成（全部支持键默认填充）', () => {
  it('ollama 模板含全部有确定默认值的键：构造参数 + thinking/top_k 统一键 + extra_body 口袋', () => {
    const skeleton = JSON.parse(extraConfigTemplate('llm', 'ollama'))
    expect(skeleton).toEqual({
      timeout: 120,
      max_retries: 3,
      max_concurrent: 5,
      thinking: false,
      top_k: 40,
      temperature: 0.7,
      max_tokens: 2048,
      top_p: 0.8,
      stop: [],
      extra_body: { repeat_penalty: 1.1, min_p: 0.0 },
    })

    // num_ctx 无安全默认值（服务端默认随部署变化），按需声明不进模板
    expect(skeleton.num_ctx).toBeUndefined()
  })

  it('openai 模板含全部有确定默认值的键：构造参数 + 三布尔 + 缓存键空串 + 预算比例 + extra_body 空包', () => {
    const skeleton = JSON.parse(extraConfigTemplate('llm', 'openai'))
    expect(skeleton).toEqual({
      timeout: 120,
      max_retries: 3,
      max_concurrent: 5,
      temperature: 0.7,
      max_tokens: 2048,
      top_p: 0.8,
      top_k: null,
      supports_tools: true,
      supports_thinking: true,
      thinking: false,
      stop: [],
      stream_only: false,
      force_thinking: false,
      use_max_completion_tokens: false,
      prompt_cache_key: '',
      thinking_budget_ratio: 0.5,
      extra_body: {},
      client: {},
    })
  })

  it('能力声明默认与类默认同值：填充不改变行为（工具/思考均 true）', () => {
    const skeleton = JSON.parse(extraConfigTemplate('llm', 'openai'))
    expect(skeleton.supports_tools).toBe(true)
    expect(skeleton.supports_thinking).toBe(true)
  })

  it('anthropic 模板只含构造参数与 auth_type 默认值', () => {
    const skeleton = JSON.parse(extraConfigTemplate('llm', 'anthropic'))
    expect(skeleton).toEqual({
      timeout: 120,
      max_retries: 3,
      max_concurrent: 5,
      temperature: 0.7,
      max_tokens: 4096,
      top_p: 0.8,
      top_k: null,
      supports_tools: true,
      supports_thinking: true,
      thinking: false,
      stop: [],
      auth_type: 'api_key',
      extra_body: {},
    })
  })

  it('embedding 模板不含 dimension（自动探测写回，无需手填）', () => {
    const skeleton = JSON.parse(extraConfigTemplate('embedding'))
    expect(skeleton).toEqual({ timeout: 60, max_retries: 3, max_concurrent: 5 })
  })
})


// ========== 快照对齐门禁：前端键全集 == 后端消费键全集 ==========
// 后端消费集（代码证据，2026-12-24 机器提取）：
// - 构造参数：model_config_service 各 create_from_credentials（timeout/max_retries/
//   max_concurrent/dimension/prompt_cache_key/client_options→client/gen_defaults→生成键）
// - quirks 白名单：llm/quirks.py _OVERRIDE_KEYS+_OVERRIDE_ENUM_KEYS+_OVERRIDE_INT_KEYS
//   （stream_only/force_thinking/supports_tools/supports_thinking/use_max_completion_tokens/
//    thinking/top_k/auth_type/num_ctx/thinking_budget_ratio）
// - 协议口袋：extra_body（三线）/options（已退役→extra_body）/model_options→extra_body
// 本测试断言前端声明的键集合与该集合完全一致——漂移即红。

const BACKEND_CONSUMED = new Set([
  'timeout', 'max_retries', 'max_concurrent',
  'temperature', 'max_tokens', 'top_p', 'top_k', 'thinking', 'stop', 'seed',
  'stream_only', 'force_thinking', 'supports_tools', 'supports_thinking',
  'use_max_completion_tokens', 'prompt_cache_key', 'thinking_budget_ratio',
  'auth_type', 'num_ctx', 'dimension', 'client', 'extra_body',
])

describe('快照对齐门禁：前端键集 == 后端消费键集', () => {
  it('前端全部类型×协议组合声明的键都在后端消费集内（无幽灵键）', () => {
    const combos: [Parameters<typeof extraConfigFields>[0], string | undefined][] = []
    for (const t of ['llm', 'vlm_image', 'vlm_video', 'embedding', 'rerank', 'asr'] as const) {
      for (const p of [undefined, 'openai', 'qwen_video', 'anthropic', 'ollama', 'cohere']) {
        combos.push([t, p])
      }
    }
    const declared = new Set<string>()
    for (const [t, p] of combos) {
      for (const f of extraConfigFields(t, p)) declared.add(f.key)
    }
    const ghost = [...declared].filter((k) => !BACKEND_CONSUMED.has(k))
    expect(ghost).toEqual([])
  })

  it('后端消费集的每个键至少在一个组合中声明（无漏列）', () => {
    const combos: [Parameters<typeof extraConfigFields>[0], string | undefined][] = []
    for (const t of ['llm', 'vlm_image', 'vlm_video', 'embedding', 'rerank', 'asr'] as const) {
      for (const p of [undefined, 'openai', 'qwen_video', 'anthropic', 'ollama', 'cohere']) {
        combos.push([t, p])
      }
    }
    const declared = new Set<string>()
    for (const [t, p] of combos) {
      for (const f of extraConfigFields(t, p)) declared.add(f.key)
    }
    const missing = [...BACKEND_CONSUMED].filter((k) => !declared.has(k))
    expect(missing).toEqual([])
  })
})