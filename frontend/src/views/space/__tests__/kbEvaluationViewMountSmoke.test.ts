/**
 * KbEvaluationView mount-smoke 特征化测试（S-03 阶段 1 安全网）
 *
 * 阶段 2（样式外置）重构的行为锁：挂载不抛错 + 评估范围条与
 * 评估页签骨架在位 + 首屏双拉取（测试集/任务）按路由 scope 发出 +
 * 空测试集时表格空态。evaluationApi/userApi/spaceApi 全量 mock。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createPinia, setActivePinia } from 'pinia'

const routeState = vi.hoisted(() => ({
  params: { id: '1', kbId: '2' } as Record<string, string>,
  query: {} as Record<string, unknown>,
}))

const evaluationApiMocks = vi.hoisted(() => ({
  cancelTask: vi.fn(),
  createTask: vi.fn(),
  createTestSetFromCases: vi.fn(),
  deleteTask: vi.fn(),
  deleteTestSet: vi.fn(),
  exportReport: vi.fn(),
  getReport: vi.fn(),
  getReportComparison: vi.fn(),
  getTask: vi.fn(),
  getTaskProgress: vi.fn(),
  getTasks: vi.fn(),
  getTestSetCases: vi.fn(),
  getTestSets: vi.fn(),
  submitHumanScores: vi.fn(),
  updateTestSetName: vi.fn(),
  uploadTestSet: vi.fn(),
}))

const userApiMocks = vi.hoisted(() => ({
  getAvailableModels: vi.fn(),
}))

const spaceApiMocks = vi.hoisted(() => ({
  getSpaces: vi.fn(),
  getSpace: vi.fn(),
}))

const knowledgeBaseApiMocks = vi.hoisted(() => ({
  getKnowledgeBases: vi.fn(),
  getKnowledgeBasesQuiet: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
}))

vi.mock('@/api/knowledge', () => ({
  evaluationApi: evaluationApiMocks,
  knowledgeBaseApi: knowledgeBaseApiMocks,
}))

vi.mock('@/api/user', () => ({
  userApi: userApiMocks,
}))

vi.mock('@/api/space', () => ({
  spaceApi: spaceApiMocks,
}))

import KbEvaluationView from '../KbEvaluationView.vue'

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  routeState.params = { id: '1', kbId: '2' }
  routeState.query = {}
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    },
  )
  evaluationApiMocks.getTestSets.mockResolvedValue({ items: [] })
  evaluationApiMocks.getTasks.mockResolvedValue({ items: [] })
  spaceApiMocks.getSpaces.mockResolvedValue({ items: [] })
  knowledgeBaseApiMocks.getKnowledgeBasesQuiet.mockResolvedValue({ items: [] })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function mountEvaluation() {
  const wrapper = mount(KbEvaluationView, {
    global: { plugins: [ElementPlus, createPinia()] },
  })
  await flushPromises()
  return wrapper as VueWrapper
}

describe('KbEvaluationView mount-smoke', () => {
  it('scoped 样式语义在位：根元素携带 data-v 编译属性', async () => {
    const wrapper = await mountEvaluation()

    const rootAttrs = wrapper.find('.kb-evaluation-view').attributes()
    expect(Object.keys(rootAttrs).some((k) => k.startsWith('data-v-'))).toBe(true)

    wrapper.unmount()
  })

  it('挂载不抛错，评估范围条与双页签骨架在位', async () => {
    const wrapper = await mountEvaluation()

    expect(wrapper.find('.kb-evaluation-view').exists()).toBe(true)
    expect(wrapper.find('.eval-scope-bar').exists()).toBe(true)
    expect(wrapper.find('.eval-scope-bar .scope-label').text()).toBe('评估范围')
    expect(wrapper.find('.eval-tabs').exists()).toBe(true)
    expect(wrapper.text()).toContain('测试集')
    expect(wrapper.text()).toContain('测评任务')

    wrapper.unmount()
  })

  it('按路由 scope 发出测试集与任务双拉取，空数据不显示计数徽标', async () => {
    const wrapper = await mountEvaluation()

    expect(evaluationApiMocks.getTestSets).toHaveBeenCalledWith(1, 2)
    expect(evaluationApiMocks.getTasks).toHaveBeenCalledWith(1, 2)
    // 空测试集：工具条计数徽标不渲染（有数据时才出现「共 N 个测试集」）
    expect(wrapper.find('.tab-toolbar .toolbar-meta').exists()).toBe(false)

    wrapper.unmount()
  })

  it('有测试集数据时工具条显示计数徽标', async () => {
    evaluationApiMocks.getTestSets.mockResolvedValue({
      items: [{ id: 7, name: '冒烟集', filename: 'smoke.json', file_type: 'json', total_cases: 3, created_at: '2026-01-01T00:00:00' }],
    })
    const wrapper = await mountEvaluation()

    expect(wrapper.find('.tab-toolbar .toolbar-meta').text()).toContain('共 1 个测试集')

    wrapper.unmount()
  })

  it('空间登记册为空时经 store 拉取空间列表与当前空间 KB', async () => {
    const wrapper = await mountEvaluation()

    expect(spaceApiMocks.getSpaces).toHaveBeenCalled()
    expect(knowledgeBaseApiMocks.getKnowledgeBasesQuiet).toHaveBeenCalledWith(1, { status: 1 })

    wrapper.unmount()
  })
})
