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
  return extraConfigFields(t, protocol).map((f) => f.key)
}

describe('extraConfigFields 协议感知', () => {
  it('ollama 协议暴露 think 与 num_ctx；openai 协议不暴露 think', () => {
    const ollamaKeys = keys('llm', 'ollama')
    expect(ollamaKeys).toContain('think')
    expect(ollamaKeys).toContain('num_ctx')
    expect(ollamaKeys).not.toContain('prompt_cache_key')

    const openaiKeys = keys('llm', 'openai')
    expect(openaiKeys).not.toContain('think')
    expect(openaiKeys).toContain('prompt_cache_key')
    expect(openaiKeys).toContain('stream_only')
    expect(openaiKeys).toContain('use_max_completion_tokens')
  })

  it('qwen_video 与 openai 同族：继承 prompt_cache_key（VideoLLM 子类事实）', () => {
    expect(keys('vlm_video', 'qwen_video')).toContain('prompt_cache_key')
  })

  it('anthropic 协议暴露 auth_type，openai/ollama 协议不暴露', () => {
    expect(keys('llm', 'anthropic')).toContain('auth_type')
    expect(keys('llm', 'openai')).not.toContain('auth_type')
    expect(keys('llm', 'ollama')).not.toContain('auth_type')
  })

  it('协议未选时返回协议中立子集（构造参数 + 能力声明，无协议专属键）', () => {
    const neutral = keys('llm')
    expect(neutral).toContain('timeout')
    expect(neutral).toContain('supports_tools')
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

describe('extraConfigTemplate 模板生成', () => {
  it('ollama 模板含 think=false（非思考模型无害，思考模型默认关），num_ctx 为选择键不进模板', () => {
    const skeleton = JSON.parse(extraConfigTemplate('llm', 'ollama'))
    expect(skeleton).toEqual({
      timeout: 120,
      max_retries: 3,
      max_concurrent: 5,
      think: false,
    })
    expect(skeleton.num_ctx).toBeUndefined()
  })

  it('能力声明键不进模板：显式 false 会覆盖客户端类默认（如关闭工具能力）', () => {
    const skeleton = JSON.parse(extraConfigTemplate('llm', 'openai'))
    expect(skeleton.supports_tools).toBeUndefined()
    expect(skeleton.supports_thinking).toBeUndefined()
    expect(skeleton.prompt_cache_key).toBeUndefined()
  })

  it('anthropic 模板只含构造参数与 auth_type 默认值', () => {
    const skeleton = JSON.parse(extraConfigTemplate('llm', 'anthropic'))
    expect(skeleton).toEqual({
      timeout: 120,
      max_retries: 3,
      max_concurrent: 5,
      auth_type: 'api_key',
    })
  })

  it('embedding 模板不含 dimension（自动探测写回，无需手填）', () => {
    const skeleton = JSON.parse(extraConfigTemplate('embedding'))
    expect(skeleton).toEqual({ timeout: 60, max_retries: 3, max_concurrent: 5 })
  })
})
