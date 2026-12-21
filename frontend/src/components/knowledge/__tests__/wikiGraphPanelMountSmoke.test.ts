/**
 * WikiGraphPanel mount-smoke 特征化测试（S-03 阶段 1 安全网）
 *
 * 阶段 2（样式外置）重构的行为锁：挂载不抛错 + 骨架节点在位 +
 * 图数据加载后的关键分支（图例按类型计数、搜索框出现、空图态）。
 * wikiApi 全量 mock；物理仿真保持真实现（纯函数，画布循环在
 * jsdom 下因 clientWidth=0 天然不绘制）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ElementPlus from 'element-plus'

const wikiApiMocks = vi.hoisted(() => ({
  getGraph: vi.fn(),
  getPage: vi.fn(),
  listPages: vi.fn(),
}))

vi.mock('@/api/knowledge', () => ({
  wikiApi: wikiApiMocks,
}))

import WikiGraphPanel from '../WikiGraphPanel.vue'

const GRAPH_NODES = [
  { slug: 'alpha', title: '节点甲', page_type: 'entity', link_count: 2 },
  { slug: 'beta', title: '节点乙', page_type: 'concept', link_count: 0 },
]

beforeEach(() => {
  vi.clearAllMocks()
  // jsdom 未实现的浏览器 API：ResizeObserver（EP/popper 与组件自适应）、
  // rAF（渲染循环——只登记回调不执行，保证行为确定性）
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    },
  )
  vi.stubGlobal('requestAnimationFrame', vi.fn(() => 1))
  vi.stubGlobal('cancelAnimationFrame', vi.fn())
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function mountPanel(props = { spaceId: 1, kbId: 2 }) {
  const wrapper = mount(WikiGraphPanel, {
    props,
    global: {
      plugins: [ElementPlus],
      // 抽屉来源溯源用 RouterLink；smoke 不开抽屉，仍注册兜底解析
      stubs: { RouterLink: true },
    },
  })
  await flushPromises()
  return wrapper as VueWrapper
}

describe('WikiGraphPanel mount-smoke', () => {
  it('scoped 样式语义在位：根元素携带 data-v 编译属性', async () => {
    wikiApiMocks.getGraph.mockResolvedValue({ nodes: [], edges: [] })
    wikiApiMocks.listPages.mockResolvedValue({ pages: [] })

    const wrapper = await mountPanel()

    const rootAttrs = wrapper.find('.wiki-graph-panel').attributes()
    expect(Object.keys(rootAttrs).some((k) => k.startsWith('data-v-'))).toBe(true)

    wrapper.unmount()
  })

  it('挂载不抛错，画布骨架在位，图数据加载后图例与搜索框出现', async () => {
    wikiApiMocks.getGraph.mockResolvedValue({ nodes: GRAPH_NODES, edges: [] })
    wikiApiMocks.listPages.mockResolvedValue({ pages: [] })

    const wrapper = await mountPanel()

    expect(wrapper.find('.wiki-graph-panel').exists()).toBe(true)
    expect(wrapper.find('canvas.graph-canvas').exists()).toBe(true)
    expect(wikiApiMocks.getGraph).toHaveBeenCalledTimes(1)

    // 图数据就绪后的关键分支：图例（含每类型计数）与搜索框由 v-if="graph" 放开
    const legendChips = wrapper.findAll('.graph-legend .lg-chip')
    expect(legendChips.length).toBeGreaterThan(0)
    expect(wrapper.find('.graph-legend .lg-count').text()).toBe('1')
    expect(wrapper.find('.search-box').exists()).toBe(true)

    wrapper.unmount()
  })

  it('图数据拉取失败落空态：容器 is-empty 覆盖，不渲染图例与搜索框', async () => {
    // graph 为 null（失败/未加载）才驱动 is-empty 空态覆盖——组件契约
    wikiApiMocks.getGraph.mockRejectedValue(new Error('graph unavailable'))
    wikiApiMocks.listPages.mockResolvedValue({ pages: [] })

    const wrapper = await mountPanel()

    expect(wrapper.find('.graph-canvas-holder').classes()).toContain('is-empty')
    expect(wrapper.find('.search-box').exists()).toBe(false)
    expect(wrapper.find('.graph-legend').exists()).toBe(false)
    expect(wrapper.find('.graph-overlay.graph-empty').exists()).toBe(true)

    wrapper.unmount()
  })
})
