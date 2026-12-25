/**
 * D-18 回归：「批量处理」入口缺 canEdit 的显隐对齐。
 *
 * 回归背景：旧版工具栏曾有两个同文案「批量处理」入口（搜索框两侧各一），其中
 * 一个只判 selectedIds 不判 canEdit——VIEWER 勾选文档后可见可点，提交 403 且
 * handleProcess 无 catch，拦截器对 403 全局静默，退化为无感知的 console 报错。
 * 修复：补 canEdit 显隐 + handleProcess 对 403 补 toast（非 403 拦截器已统一
 * 弹错，不重复）。2026-12 台账卡改版后两入口收敛为情境选择条内唯一入口
 * （选中即出现），守卫语义不变：入口必须 canEdit 门控且 403 有用户感知。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessage } from 'element-plus'

const startMock = vi.hoisted(() => vi.fn())
const stopMock = vi.hoisted(() => vi.fn())

// 可变角色状态（reactive 才能驱动 computed 重算）：逐用例切换 VIEWER/EDITOR
const accessState = await vi.hoisted(async () => {
  const { reactive } = await import('vue')
  return reactive({ canEdit: true, canManage: false })
})

const routeState = vi.hoisted(() => ({
  params: { id: '1', kbId: '2' } as Record<string, string>,
  query: {} as Record<string, unknown>,
}))

const documentApiMocks = vi.hoisted(() => ({
  batchProcessDocuments: vi.fn(),
  cancelDocument: vi.fn(),
  deleteDocument: vi.fn(),
  getDocuments: vi.fn(),
  retryDocument: vi.fn(),
  uploadDocument: vi.fn(),
  uploadDocumentChunked: vi.fn(),
}))

const knowledgeBaseApiMocks = vi.hoisted(() => ({
  getConfig: vi.fn(),
}))

const spaceApiMocks = vi.hoisted(() => ({
  getSpace: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
}))

vi.mock('@/api/knowledge', () => ({
  documentApi: documentApiMocks,
  knowledgeBaseApi: knowledgeBaseApiMocks,
}))

vi.mock('@/api/space', () => ({
  spaceApi: spaceApiMocks,
}))

vi.mock('@/composables/useActivityPolling', () => ({
  useActivityPolling: () => ({ start: startMock, stop: stopMock }),
}))

// mock 必须返回真 computed：模板经 setup 代理解包 ref 成布尔；普通对象恒 truthy
vi.mock('@/composables/useSpaceAccess', async () => {
  const { computed } = await import('vue')
  return {
    useSpaceAccess: () => ({
      access: { value: null },
      canRead: { value: true },
      isMember: { value: true },
      effectiveRole: computed(() =>
        accessState.canManage ? 2 : accessState.canEdit ? 1 : 0,
      ),
      canEdit: computed(() => accessState.canEdit),
      canManage: computed(() => accessState.canManage),
    }),
  }
})

vi.mock('@/components/knowledge', () => ({
  fileTypeStyles: {},
  getFileMaxSize: () => 100,
  getFileTypeStyle: () => ({}),
  getUploadAccept: () => '',
  hasModality: () => false,
  normalizeSpaceTypes: (v: unknown) => (Array.isArray(v) ? v : []),
  taskStatusMap: {},
}))

import DocumentView from '../DocumentView.vue'

const DOC = {
  id: 9,
  filename: 'notes.md',
  file_type: 'md',
  status: 0,
  file_size: 10,
  created_at: '2026-01-01T00:00:00',
  uploader_id: 1,
  tags: [],
}

function mountView() {
  return mount(DocumentView, {
    global: {
      plugins: [ElementPlus],
    },
  })
}

function batchButtons(wrapper: ReturnType<typeof mountView>) {
  return wrapper.findAll('button').filter((b) => b.text().includes('批量处理'))
}

beforeEach(() => {
  vi.restoreAllMocks()
  accessState.canEdit = true
  accessState.canManage = false
  documentApiMocks.getDocuments.mockResolvedValue({ items: [DOC], total: 1 })
  documentApiMocks.batchProcessDocuments.mockReset()
  knowledgeBaseApiMocks.getConfig.mockResolvedValue({
    name: 'KB',
    stats: {},
    config: { space_type: ['text'] },
  })
  spaceApiMocks.getSpace.mockResolvedValue({ config: {} })
  startMock.mockReset()
})

describe('DocumentView 批量处理按钮角色显隐（D-18）', () => {
  it('VIEWER（canEdit=false）：勾选文档后批量处理入口不渲染（显隐对齐）', async () => {
    accessState.canEdit = false
    const wrapper = mountView()
    await flushPromises()

    // 前置核实：勾选动作本身已生效（selectedIds 非空），排除「没勾上所以没按钮」的假通过
    const vm = wrapper.vm as unknown as {
      toggleSelectAllPage(checked: boolean): void
      selectedIds: number[]
    }
    vm.toggleSelectAllPage(true)
    await flushPromises()
    expect(vm.selectedIds).toEqual([DOC.id])

    expect(batchButtons(wrapper).length).toBe(0)
    wrapper.unmount()
  })

  it('EDITOR（canEdit=true）：批量处理入口渲染且点击可走通提交流程（不误伤）', async () => {
    documentApiMocks.batchProcessDocuments.mockResolvedValue({
      task_id: 55,
      total: 1,
      success: 1,
      failed: 0,
      skipped: 0,
      results: [{ document_id: 9, status: 'processing', message: '已触发处理', task_item_id: 1 }],
    })
    const successSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => ({}) as never)
    const wrapper = mountView()
    await flushPromises()

    const vm = wrapper.vm as unknown as {
      toggleSelectAllPage(checked: boolean): void
      selectedIds: number[]
    }
    vm.toggleSelectAllPage(true)
    await flushPromises()

    // 两个存量入口同源同权限（搜索框两侧各一），均可作为入口触发弹窗
    const buttons = batchButtons(wrapper)
    expect(buttons.length).toBeGreaterThanOrEqual(1)
    await buttons[0]!.trigger('click')

    const confirm = wrapper
      .findAll('button')
      .find((b) => b.text().includes('开始处理'))
    expect(confirm).toBeDefined()
    await confirm!.trigger('click')
    await flushPromises()

    expect(documentApiMocks.batchProcessDocuments).toHaveBeenCalledWith(1, 2, {
      document_ids: [DOC.id],
    })
    expect(successSpy).toHaveBeenCalledWith(expect.stringContaining('已提交 1 个文档'))
    wrapper.unmount()
  })

  it('提交被 403 拒绝：弹权限 toast 且不抛未捕获异常（用户有感知）', async () => {
    documentApiMocks.batchProcessDocuments.mockRejectedValue({
      response: { status: 403, data: {} },
    })
    const errorSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => ({}) as never)
    const wrapper = mountView()
    await flushPromises()

    const vm = wrapper.vm as unknown as {
      showProcessDialog(ids: number[]): void
      handleProcess(): Promise<void>
    }
    vm.showProcessDialog([DOC.id])
    await expect(vm.handleProcess()).resolves.not.toThrow()
    await flushPromises()

    expect(errorSpy).toHaveBeenCalledWith(expect.stringContaining('没有权限'))
    wrapper.unmount()
  })

  it('提交被 500 拒绝：不重复弹错（拦截器职责，反向用例防双重提示）', async () => {
    documentApiMocks.batchProcessDocuments.mockRejectedValue({
      response: { status: 500, data: {} },
    })
    const errorSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => ({}) as never)
    const wrapper = mountView()
    await flushPromises()

    const vm = wrapper.vm as unknown as {
      showProcessDialog(ids: number[]): void
      handleProcess(): Promise<void>
    }
    vm.showProcessDialog([DOC.id])
    await expect(vm.handleProcess()).resolves.not.toThrow()
    await flushPromises()

    expect(errorSpy).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
