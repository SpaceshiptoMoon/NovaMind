/**
 * WikiBrowserView mount-smoke 特征化测试（S-03 阶段 1 安全网）
 *
 * 阶段 2（样式外置）重构的行为锁：挂载不抛错 + 骨架节点在位 +
 * 关键分支（非法 kbId 空态、正常挂载的模式条、空索引占位）。
 * wikiApi/knowledgeBaseApi 全量 mock，WikiGraphPanel 重型子组件桩掉。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ElementPlus from 'element-plus'

const routeState = vi.hoisted(() => ({
  params: { id: '1', kbId: '2' } as Record<string, string>,
  query: {} as Record<string, unknown>,
}))

const wikiApiMocks = vi.hoisted(() => ({
  getIndex: vi.fn(),
  getIngestStatus: vi.fn(),
  listIssues: vi.fn(),
  getStats: vi.fn(),
  search: vi.fn(),
  getPage: vi.fn(),
  getRevision: vi.fn(),
  autoFix: vi.fn(),
  createIssue: vi.fn(),
  createPage: vi.fn(),
  deletePage: vi.fn(),
  lint: vi.fn(),
  semanticLint: vi.fn(),
  revert: vi.fn(),
  updateIssueStatus: vi.fn(),
  updatePage: vi.fn(),
}))

const knowledgeBaseApiMocks = vi.hoisted(() => ({
  getConfig: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
}))

vi.mock('@/api/knowledge', () => ({
  knowledgeBaseApi: knowledgeBaseApiMocks,
  wikiApi: wikiApiMocks,
}))

// 图谱面板是重型自绘 canvas 子组件，与本 smoke 无关，桩掉
vi.mock('@/components/knowledge/WikiGraphPanel.vue', () => ({
  default: { name: 'WikiGraphPanel', template: '<div class="wiki-graph-panel-stub" />' },
}))

import WikiBrowserView from '../WikiBrowserView.vue'

beforeEach(() => {
  vi.clearAllMocks()
  // useSpaceAccess（权限重构引入）经 Pinia store 读访问上下文；空 store 按设计
  // 降级为「读放行/写收起」，smoke 断言只覆盖读面骨架
  setActivePinia(createPinia())
  routeState.params = { id: '1', kbId: '2' }
  routeState.query = {}
  // jsdom 未实现的浏览器 API
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    },
  )
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    },
  )
  Element.prototype.scrollIntoView = vi.fn()
  window.URL.createObjectURL = vi.fn(() => 'blob:stub') as typeof window.URL.createObjectURL
  window.URL.revokeObjectURL = vi.fn() as unknown as typeof window.URL.revokeObjectURL
  // 默认装配：合法 kb + 空索引 + 无待审问题 + ingest 静止
  knowledgeBaseApiMocks.getConfig.mockResolvedValue({ config: { wiki: { enabled: true } } })
  wikiApiMocks.getIndex.mockResolvedValue({ groups: [] })
  wikiApiMocks.listIssues.mockResolvedValue([])
  wikiApiMocks.getIngestStatus.mockResolvedValue({ status: 'idle' })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function mountBrowser() {
  const wrapper = mount(WikiBrowserView, {
    global: {
      plugins: [ElementPlus, createPinia()],
      stubs: { RouterLink: true, RouterView: true },
    },
  })
  await flushPromises()
  return wrapper as VueWrapper
}

describe('WikiBrowserView mount-smoke', () => {
  it('scoped 样式语义在位：根元素携带 data-v 编译属性', async () => {
    const wrapper = await mountBrowser()

    const rootAttrs = wrapper.find('.wiki-browser').attributes()
    expect(Object.keys(rootAttrs).some((k) => k.startsWith('data-v-'))).toBe(true)

    wrapper.unmount()
  })

  it('挂载不抛错，模式条与图谱/知识骨架在位', async () => {
    const wrapper = await mountBrowser()

    expect(wrapper.find('.wiki-browser').exists()).toBe(true)
    expect(wrapper.find('.mode-bar').exists()).toBe(true)
    expect(wrapper.find('.wiki-graph-panel-stub').exists()).toBe(true)
    expect(wikiApiMocks.getIndex).toHaveBeenCalledTimes(1)

    wrapper.unmount()
  })

  it('非法 kbId（0）落到知识库不存在空态，不渲染模式条', async () => {
    routeState.params = { id: '1', kbId: '0' }
    const wrapper = await mountBrowser()

    expect(wrapper.text()).toContain('知识库不存在或链接无效')
    expect(wrapper.find('.mode-bar').exists()).toBe(false)
    // 空态守卫：不打出索引请求
    expect(wikiApiMocks.getIndex).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('空索引时挂载完成且知识模式占位在位（hasAnyPage=false 不自动选页）', async () => {
    const wrapper = await mountBrowser()

    // 空索引不自动选页：getPage 不应被调用
    expect(wikiApiMocks.getPage).not.toHaveBeenCalled()
    // 阅读流区骨架存在（空态占位由 el-empty 渲染）
    expect(wrapper.find('.kb-content').exists()).toBe(true)

    wrapper.unmount()
  })

  it('索引有页面时自动选中首项并拉取正文', async () => {
    wikiApiMocks.getIndex.mockResolvedValue({
      groups: [
        { key: 'A', label: 'A', total: 1, items: [{ slug: 'alpha', title: '页面甲', page_type: 'entity' }] },
      ],
    })
    wikiApiMocks.getPage.mockResolvedValue({
      slug: 'alpha',
      title: '页面甲',
      content: '# 正文',
      page_type: 'entity',
      out_links: [],
      in_links: [],
    })

    const wrapper = await mountBrowser()

    expect(wikiApiMocks.getPage).toHaveBeenCalledWith(1, 2, 'alpha')

    wrapper.unmount()
  })
})
