/**
 * GlobalSearchView 检索失败反馈测试（D-3）
 *
 * 检索失败（非 200，如 EMBEDDING_ERROR 400）时内联透出信封业务文案，
 * 与「无结果」空态区分；「未找到相关结果」空态仅允许出现在 200 空列表。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ElementPlus from 'element-plus'

const routeState = vi.hoisted(() => ({
  query: {} as Record<string, unknown>,
  name: 'GlobalSearch',
}))

const searchApiMocks = vi.hoisted(() => ({
  globalSearch: vi.fn(),
}))

const documentApiMocks = vi.hoisted(() => ({
  getAudioClipBlobUrl: vi.fn(),
  getVideoStreamUrl: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
}))

vi.mock('@/api/knowledge', () => ({
  searchApi: searchApiMocks,
  documentApi: documentApiMocks,
}))

vi.mock('@/api/knowledge/spaceStats', () => ({
  trackCitationClick: vi.fn(),
}))

// 结果卡片/答案面板为重型子组件，桩掉（本视图仅从桶文件引这两个）
vi.mock('@/components/knowledge', () => ({
  SearchAnswerPanel: { name: 'SearchAnswerPanel', template: '<div class="answer-stub" />' },
  SearchResultCard: { name: 'SearchResultCard', template: '<div class="result-stub" />' },
}))

import GlobalSearchView from '../GlobalSearchView.vue'

beforeEach(() => {
  vi.clearAllMocks()
  routeState.query = {}
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    },
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function mountAndSearch() {
  const wrapper = mount(GlobalSearchView, {
    global: { plugins: [ElementPlus] },
  })
  await flushPromises()
  const inputs = wrapper.findAll('input')
  await inputs[0]!.setValue('测试查询')
  await wrapper.find('.gs-search-btn').trigger('click')
  await flushPromises()
  await flushPromises()
  return wrapper as VueWrapper
}

describe('GlobalSearchView 检索失败反馈', () => {
  it('检索 400（EMBEDDING_ERROR 信封）内联展示业务文案，而非「无结果」空态', async () => {
    searchApiMocks.globalSearch.mockRejectedValue({
      response: {
        status: 400,
        data: {
          error: { code: 'EMBEDDING_ERROR', message: '向量模型未配置，无法执行语义检索' },
        },
      },
    })

    const wrapper = await mountAndSearch()

    expect(searchApiMocks.globalSearch).toHaveBeenCalled()
    const errorAlert = wrapper.find('.gs-search-error')
    expect(errorAlert.exists()).toBe(true)
    expect(errorAlert.text()).toContain('向量模型未配置，无法执行语义检索')
    // 错误态优先于空态：不得把失败吞成「换个说法」
    expect(wrapper.find('.empty-state').exists()).toBe(false)

    wrapper.unmount()
  })

  it('无信封 message 的失败回落通用错误文案（不误伤）', async () => {
    searchApiMocks.globalSearch.mockRejectedValue({
      response: { status: 500, data: {} },
    })

    const wrapper = await mountAndSearch()

    expect(wrapper.find('.gs-search-error').text()).toContain('检索失败，请稍后重试')
    expect(wrapper.find('.empty-state').exists()).toBe(false)

    wrapper.unmount()
  })

  it('200 空列表仍显示「未找到相关结果」空态而非错误态', async () => {
    searchApiMocks.globalSearch.mockResolvedValue({
      results: [],
      total: 0,
      elapsed_ms: 3,
      searched_kbs: 1,
      skipped_kbs: [],
    })

    const wrapper = await mountAndSearch()

    expect(wrapper.find('.empty-state').exists()).toBe(true)
    expect(wrapper.find('.gs-search-error').exists()).toBe(false)

    wrapper.unmount()
  })
})
