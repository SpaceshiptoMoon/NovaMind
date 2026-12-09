/**
 * modelDisplay 工具单测：扩展配置 JSON 解析与类型清单契约。
 */
import { describe, expect, it, vi } from 'vitest'
import { MODEL_TYPE_LABELS, MODEL_TYPE_ORDER, parseExtraConfigJson } from '../modelDisplay'

describe('parseExtraConfigJson', () => {
  it('空串/空白返回 undefined（未填写是合法状态）', () => {
    expect(parseExtraConfigJson('')).toBeUndefined()
    expect(parseExtraConfigJson('   \n')).toBeUndefined()
  })

  it('合法 JSON 返回解析对象', () => {
    expect(parseExtraConfigJson('{"dimension": 1024}')).toEqual({ dimension: 1024 })
  })

  it('非法 JSON toast 提示并抛错（调用方据此中断提交）', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {})
    expect(() => parseExtraConfigJson('{not json')).toThrow('invalid json')
    spy.mockRestore()
  })
})

describe('类型展示契约', () => {
  it('五种模型类型标签齐备（与后端白名单同源）', () => {
    expect(Object.keys(MODEL_TYPE_LABELS).sort()).toEqual(
      ['asr', 'embedding', 'llm', 'rerank', 'vlm_image', 'vlm_video'].sort(),
    )
  })

  it('面板展示顺序固定且无遗漏', () => {
    expect(MODEL_TYPE_ORDER).toEqual([
      'llm',
      'embedding',
      'rerank',
      'vlm_image',
      'vlm_video',
      'asr',
    ])
  })
})
