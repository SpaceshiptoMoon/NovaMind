/**
 * 状态筛选哨兵值回归测试。
 *
 * 回归背景：statusOptions 曾用 'all' 作 key 而 StatusFilter 联合类型只有 ''，
 * 点击「全部任务」把 status=all 发给后端（pattern ^failed|active|completed$）必 422。
 * 修复后 'all' 入类型、发请求与 route query 同步时统一归一为「不带 status」。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const { routeMock, replaceMock, getOverviewMock } = vi.hoisted(() => ({
  routeMock: { params: { id: '1', kbId: '2' }, query: {} as Record<string, unknown> },
  replaceMock: vi.fn(),
  getOverviewMock: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => routeMock,
  useRouter: () => ({ push: vi.fn(), replace: replaceMock }),
}))
vi.mock('element-plus', () => ({
  ElMessage: { success: vi.fn(), warning: vi.fn(), error: vi.fn() },
}))
vi.mock('@/api/knowledge', () => ({
  documentApi: { getDocumentTasksOverview: getOverviewMock },
}))
vi.mock('@/components/knowledge', () => ({
  TaskNodeLogTable: { template: '<div/>' },
  taskStatusMap: {},
}))

import DocumentTaskBatchView from '../DocumentTaskBatchView.vue'

function findStatButton(wrapper: ReturnType<typeof mount>, label: string) {
  const btn = wrapper.findAll('button.dashboard-stat').find((b) => b.text().includes(label))
  if (!btn) throw new Error(`统计卡「${label}」应存在`)
  return btn
}

/** 取第 n 次（0 起）getDocumentTasksOverview 调用的 params，索引越界时抛错 */
function callParams(n: number): { status?: string } {
  const call = getOverviewMock.mock.calls[n]
  if (!call) throw new Error(`第 ${n + 1} 次请求应发生`)
  return call[2] as { status?: string }
}

beforeEach(() => {
  routeMock.query = {}
  getOverviewMock.mockReset()
  getOverviewMock.mockResolvedValue({
    items: [],
    total: 0,
    status_counts: { all: 3, active: 1, completed: 1, failed: 1 },
  })
  replaceMock.mockClear()
})

describe('DocumentTaskBatchView 状态筛选', () => {
  it('默认选中「全部任务」，初始请求不带 status 参数', async () => {
    const wrapper = mount(DocumentTaskBatchView)
    await flushPromises()

    expect(findStatButton(wrapper, '全部任务').classes()).toContain('is-active')
    expect(callParams(0).status).toBeUndefined()
  })

  it('点击「失败」发 status=failed；再点「全部任务」归一为不带 status（不触发后端 422）', async () => {
    const wrapper = mount(DocumentTaskBatchView)
    await flushPromises()

    await findStatButton(wrapper, '失败').trigger('click')
    await flushPromises()
    expect(callParams(1).status).toBe('failed')
    expect(replaceMock).toHaveBeenCalledWith(
      expect.objectContaining({ query: expect.objectContaining({ status: 'failed' }) }),
    )

    await findStatButton(wrapper, '全部任务').trigger('click')
    await flushPromises()
    expect(callParams(2).status).toBeUndefined()
    expect(replaceMock).toHaveBeenLastCalledWith(
      expect.objectContaining({ query: expect.objectContaining({ status: undefined }) }),
    )
  })

  it('深链 ?status=failed 预筛选生效', async () => {
    routeMock.query = { status: 'failed' }
    const wrapper = mount(DocumentTaskBatchView)
    await flushPromises()

    expect(callParams(0).status).toBe('failed')
    expect(findStatButton(wrapper, '失败').classes()).toContain('is-active')
  })
})
