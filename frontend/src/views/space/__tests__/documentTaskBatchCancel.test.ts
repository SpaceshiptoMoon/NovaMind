/**
 * 批次取消按钮契约：仅待处理(0)/处理中(1)批次显示「取消批次」，
 * 点击走确认弹窗 → cancelTaskBatch → 刷新列表；终态批次不渲染按钮（不误伤）。
 *
 * 回归背景：批次任务页原先没有任何变更操作——终止空磨批次只能裸改 DB。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessageBox } from 'element-plus'

const pushMock = vi.hoisted(() => vi.fn())
const replaceMock = vi.hoisted(() => vi.fn())

const routeState = vi.hoisted(() => ({
  params: { id: '1', kbId: '2' } as Record<string, string>,
  query: {} as Record<string, unknown>,
}))

const documentApiMocks = vi.hoisted(() => ({
  getDocumentTasksOverview: vi.fn(),
  cancelTaskBatch: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: pushMock, replace: replaceMock, back: vi.fn() }),
}))

vi.mock('@/api/knowledge', () => ({
  documentApi: documentApiMocks,
}))

vi.mock('@/composables/useActivityPolling', () => ({
  useActivityPolling: () => ({ start: vi.fn(), stop: vi.fn() }),
}))

import DocumentTaskBatchView from '../DocumentTaskBatchView.vue'

const SPACE_ID = 1
const KB_ID = 2

function makeTask(id: number, status: number) {
  return {
    id,
    action: 0,
    status,
    total_count: 2,
    processed_count: 0,
    task_summary: { pending: 1, processing: 1, completed: 0, failed: 0, cancelled: 0 },
    note: null,
    error_message: null,
    created_at: '2026-12-25T00:00:00',
    completed_at: null,
    items: [],
  }
}

async function mountView(tasks: Array<ReturnType<typeof makeTask>>) {
  documentApiMocks.getDocumentTasksOverview.mockResolvedValue({
    items: tasks,
    total: tasks.length,
    status_counts: { all: tasks.length, active: 0, completed: 0, failed: 0 },
  })
  const wrapper = mount(DocumentTaskBatchView, {
    global: {
      plugins: [ElementPlus],
    },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  routeState.params = { id: String(SPACE_ID), kbId: String(KB_ID) }
  routeState.query = {}
})

describe('DocumentTaskBatchView 批次取消', () => {
  it('处理中批次渲染「取消批次」按钮，确认后调用 cancelTaskBatch 并刷新列表', async () => {
    const wrapper = await mountView([makeTask(634, 1)])
    const cancelBtn = wrapper.find('.task-cancel')
    expect(cancelBtn.exists()).toBe(true)

    // ElMessageBox.confirm 确认路径（组件与测试共享同一模块实例，spy 直接生效）
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as never)
    documentApiMocks.cancelTaskBatch.mockResolvedValue({
      task_id: 634,
      cancelled: 2,
      status: 5,
      message: '取消信号已发送',
    })

    await cancelBtn.trigger('click')
    await flushPromises()

    expect(confirmSpy).toHaveBeenCalledTimes(1)
    expect(documentApiMocks.cancelTaskBatch).toHaveBeenCalledWith(SPACE_ID, KB_ID, 634)
    // 取消后刷新列表（轮询是否恢复由 fetchTasks 内部 syncTaskPolling 决定）
    expect(documentApiMocks.getDocumentTasksOverview.mock.calls.length).toBeGreaterThanOrEqual(2)
    confirmSpy.mockRestore()
  })

  it('终态批次（已完成/失败/部分失败/已取消）不渲染取消按钮（不误伤）', async () => {
    const wrapper = await mountView([
      makeTask(700, 2),
      makeTask(701, 3),
      makeTask(702, 4),
      makeTask(703, 5),
    ])
    expect(wrapper.findAll('.task-cancel').length).toBe(0)
  })

  it('待处理批次同样显示取消按钮', async () => {
    const wrapper = await mountView([makeTask(710, 0)])
    expect(wrapper.find('.task-cancel').exists()).toBe(true)
  })
})
