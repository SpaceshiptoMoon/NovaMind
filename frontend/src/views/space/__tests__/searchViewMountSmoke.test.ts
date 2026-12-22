/**
 * SearchView mount-smoke 特征化测试（S-03 阶段 1 安全网）
 *
 * 阶段 2（样式外置）重构的行为锁：挂载不抛错 + 未检索时的 hero
 * 空态主区在位 + 范围联动分支（空间/KB 登记册按路由 scope 拉取、
 * 零活跃 KB 的 hero 提示、?q= 深链自动检索）。检索 API 全量 mock，
 * 结果卡片/答案面板等子组件桩掉。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createPinia } from 'pinia'

const routeState = vi.hoisted(() => ({
  params: { id: '1' } as Record<string, string>,
  query: {} as Record<string, unknown>,
}))

const searchApiMocks = vi.hoisted(() => ({
  search: vi.fn(),
  getSearchModes: vi.fn(),
  getModelConfig: vi.fn(),
}))

const knowledgeBaseApiMocks = vi.hoisted(() => ({
  getKnowledgeBases: vi.fn(),
}))

const documentApiMocks = vi.hoisted(() => ({
  getAudioClipBlobUrl: vi.fn(),
  getKbTags: vi.fn(),
  getVideoStreamUrl: vi.fn(),
}))

const spaceApiMocks = vi.hoisted(() => ({
  getSpaces: vi.fn(),
  getSpace: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
}))

vi.mock('@/api/knowledge', () => ({
  knowledgeBaseApi: knowledgeBaseApiMocks,
  searchApi: searchApiMocks,
  documentApi: documentApiMocks,
}))

vi.mock('@/api/knowledge/spaceStats', () => ({
  trackCitationClick: vi.fn(),
}))

vi.mock('@/api/space', () => ({
  spaceApi: spaceApiMocks,
}))

// 结果卡片/答案面板为重型子组件，桩掉（本视图仅从桶文件引这两个）
vi.mock('@/components/knowledge', () => ({
  SearchAnswerPanel: { name: 'SearchAnswerPanel', template: '<div class="answer-stub" />' },
  SearchResultCard: { name: 'SearchResultCard', template: '<div class="result-stub" />' },
}))

import SearchView from '../SearchView.vue'

beforeEach(() => {
  vi.clearAllMocks()
  routeState.params = { id: '1' }
  routeState.query = {}
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    },
  )
  Element.prototype.scrollIntoView = vi.fn()
  window.URL.createObjectURL = vi.fn(() => 'blob:stub') as typeof window.URL.createObjectURL
  window.URL.revokeObjectURL = vi.fn() as unknown as typeof window.URL.revokeObjectURL
  spaceApiMocks.getSpaces.mockResolvedValue({ items: [] })
  knowledgeBaseApiMocks.getKnowledgeBases.mockResolvedValue({ items: [] })
  searchApiMocks.getSearchModes.mockResolvedValue({ modes: [] })
  searchApiMocks.getModelConfig.mockResolvedValue({})
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function mountSearch() {
  const wrapper = mount(SearchView, {
    global: { plugins: [ElementPlus, createPinia()] },
  })
  await flushPromises()
  return wrapper as VueWrapper
}

describe('SearchView mount-smoke', () => {
  it('scoped 样式语义在位：根元素携带 data-v 编译属性', async () => {
    const wrapper = await mountSearch()

    const rootAttrs = wrapper.find('.search-view').attributes()
    expect(Object.keys(rootAttrs).some((k) => k.startsWith('data-v-'))).toBe(true)

    wrapper.unmount()
  })

  it('挂载不抛错，未检索时 hero 空态主区在位', async () => {
    const wrapper = await mountSearch()

    expect(wrapper.find('.search-view').exists()).toBe(true)
    expect(wrapper.find('.search-hero').exists()).toBe(true)
    expect(wrapper.find('.hero-kicker').text()).toBe('知识检索')
    expect(wrapper.find('.hero-title').text()).toBe('向知识库提问')
    // 未检索：顶部命令条不渲染，主区大输入接管
    expect(wrapper.find('.query-bar').exists()).toBe(false)

    wrapper.unmount()
  })

  it('空间有库但零活跃知识库时 hero 显示 is-warn 范围提示分支', async () => {
    // noSpaces=false（空间非空）且 currentKb=null 才落 is-warn 提示
    spaceApiMocks.getSpaces.mockResolvedValue({ items: [{ id: 1, name: '空间甲' }] })
    const wrapper = await mountSearch()

    expect(wrapper.find('.hero-scope.is-warn').exists()).toBe(true)
    expect(wrapper.find('.hero-scope.is-warn').text()).toContain('暂无活跃知识库')

    wrapper.unmount()
  })

  it('按路由 scope 拉取空间列表与当前空间 KB 登记册', async () => {
    const wrapper = await mountSearch()

    expect(spaceApiMocks.getSpaces).toHaveBeenCalled()
    expect(knowledgeBaseApiMocks.getKnowledgeBases).toHaveBeenCalledWith(1)
    // 未发生检索
    expect(searchApiMocks.search).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('?q= 深链命中登记册知识库时自动执行检索', async () => {
    // 检索守卫要求已选定 kb_id：登记册提供 id=5 的活跃库并经 query 深链指定
    routeState.query = { q: '冒烟查询', kbId: '5' }
    spaceApiMocks.getSpaces.mockResolvedValue({ items: [{ id: 1, name: '空间甲' }] })
    knowledgeBaseApiMocks.getKnowledgeBases.mockResolvedValue({
      items: [{ id: 5, name: '库乙', status: 1 }],
    })
    searchApiMocks.search.mockResolvedValue({ results: [], total: 0 })

    const wrapper = await mountSearch()

    expect(searchApiMocks.search).toHaveBeenCalled()
    // 检索后：命令条出现，hero 主区让位
    expect(wrapper.find('.query-bar').exists()).toBe(true)
    // 200 空列表 → 「无结果」空态，而非错误态（D-3 不误伤）
    expect(wrapper.find('.empty-state').exists()).toBe(true)
    expect(wrapper.find('.search-error-alert').exists()).toBe(false)

    wrapper.unmount()
  })

  it('检索 400（业务错误信封）时内联错误文案替代「无结果」空态（D-3）', async () => {
    routeState.query = { q: '冒烟查询', kbId: '5' }
    spaceApiMocks.getSpaces.mockResolvedValue({ items: [{ id: 1, name: '空间甲' }] })
    knowledgeBaseApiMocks.getKnowledgeBases.mockResolvedValue({
      items: [{ id: 5, name: '库乙', status: 1 }],
    })
    searchApiMocks.search.mockRejectedValue({
      response: {
        status: 400,
        data: {
          error: { code: 'EMBEDDING_ERROR', message: '向量模型未配置，无法执行语义检索' },
        },
      },
    })

    const wrapper = await mountSearch()

    const errorAlert = wrapper.find('.search-error-alert')
    expect(errorAlert.exists()).toBe(true)
    expect(errorAlert.text()).toContain('向量模型未配置，无法执行语义检索')
    // 错误态优先于空态：不得把失败吞成「换个说法」
    expect(wrapper.find('.empty-state').exists()).toBe(false)

    wrapper.unmount()
  })
})
