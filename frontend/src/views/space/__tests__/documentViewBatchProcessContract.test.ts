/**
 * D-15 回归：批量处理前后端契约漂移的前端防御。
 *
 * 回归背景：后端 202 响应曾不下发 results，而前端类型声明 results[]——
 * handleProcess 的 res.results.filter 与 handleProcessSingle 的
 * res.results.find 直接 TypeError：成功 toast 不弹、fetchDocuments/轮询
 * 不启动，列表卡「待处理」。修复：类型同步 + 两处理器 res.results ?? []
 * 防御（缺失时跳过逐条提示，成功 toast + 刷新 + 轮询照常走）。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessage } from 'element-plus'

const startMock = vi.hoisted(() => vi.fn())
const stopMock = vi.hoisted(() => vi.fn())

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

vi.mock('@/composables/useSpaceAccess', () => ({
  useSpaceAccess: () => ({
    access: { value: null },
    canRead: { value: true },
    isMember: { value: true },
    effectiveRole: { value: 1 },
    canEdit: { value: true },
    canManage: { value: false },
  }),
}))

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

beforeEach(() => {
  documentApiMocks.getDocuments.mockResolvedValue({ items: [DOC], total: 1 })
  knowledgeBaseApiMocks.getConfig.mockResolvedValue({
    name: 'KB-契约',
    stats: {},
    config: { space_type: ['text'] },
  })
  spaceApiMocks.getSpace.mockResolvedValue({ config: {} })
  startMock.mockReset()
})

describe('DocumentView 批量处理 results 契约防御（D-15）', () => {
  it('响应含 results：批量处理弹成功 toast 并启动轮询（正用例）', async () => {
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
      showProcessDialog(ids: number[]): void
      handleProcess(): Promise<void>
    }
    vm.showProcessDialog([9])
    await vm.handleProcess()
    await flushPromises()

    expect(documentApiMocks.batchProcessDocuments).toHaveBeenCalledWith(1, 2, {
      document_ids: [9],
    })
    expect(successSpy).toHaveBeenCalledWith(expect.stringContaining('已提交 1 个文档'))
    expect(startMock).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('响应缺 results（旧后端契约漂移）：不抛 TypeError，仍弹 toast + 刷新 + 轮询（防御生效）', async () => {
    documentApiMocks.batchProcessDocuments.mockResolvedValue({
      task_id: 55,
      total: 1,
      success: 1,
      failed: 0,
      skipped: 0,
      // 故意不带 results——修复前这里 filter 抛 TypeError，toast 与轮询全部中断
    })
    const errorSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => ({}) as never)
    const successSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => ({}) as never)
    const wrapper = mountView()
    await flushPromises()

    const vm = wrapper.vm as unknown as {
      showProcessDialog(ids: number[]): void
      handleProcess(): Promise<void>
    }
    vm.showProcessDialog([9])
    await expect(vm.handleProcess()).resolves.not.toThrow()
    await flushPromises()

    expect(successSpy).toHaveBeenCalledWith(expect.stringContaining('已提交 1 个文档'))
    expect(documentApiMocks.getDocuments.mock.calls.length).toBeGreaterThanOrEqual(2)
    expect(startMock).toHaveBeenCalled()
    expect(errorSpy).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('单文档处理：results 缺失时回退成功提示且轮询启动（handleProcessSingle 防御）', async () => {
    documentApiMocks.batchProcessDocuments.mockResolvedValue({
      task_id: 66,
      total: 1,
      success: 1,
      failed: 0,
      skipped: 0,
    })
    const successSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => ({}) as never)
    const warningSpy = vi.spyOn(ElMessage, 'warning').mockImplementation(() => ({}) as never)
    const wrapper = mountView()
    await flushPromises()

    await (wrapper.vm as unknown as {
      handleProcessSingle(doc: unknown): Promise<void>
    }).handleProcessSingle(DOC)
    await flushPromises()

    expect(successSpy).toHaveBeenCalledWith(expect.stringContaining('已提交处理'))
    expect(warningSpy).not.toHaveBeenCalled()
    expect(startMock).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('单文档处理：results 齐备时按 item 状态提示 processing（契约对齐不回归）', async () => {
    documentApiMocks.batchProcessDocuments.mockResolvedValue({
      task_id: 66,
      total: 1,
      success: 1,
      failed: 0,
      skipped: 0,
      results: [{ document_id: 9, status: 'processing', message: '已触发处理', task_item_id: 7 }],
    })
    const successSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => ({}) as never)
    const wrapper = mountView()
    await flushPromises()

    await (wrapper.vm as unknown as {
      handleProcessSingle(doc: unknown): Promise<void>
    }).handleProcessSingle(DOC)
    await flushPromises()

    expect(successSpy).toHaveBeenCalledWith(expect.stringContaining('#7'))
    wrapper.unmount()
  })
})
