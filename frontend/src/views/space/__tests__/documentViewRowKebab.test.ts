/**
 * D-16 回归：文档行 kebab 菜单全角色不可达。
 *
 * 回归背景：行尾「文档操作」kebab（el-dropdown）触发按钮无 @click.stop，
 * 点击冒泡到 el-table 的 @row-click（onRowClick）直接跳详情页——菜单永远
 * 打不开，删除/重试/处理在 GUI 层无任何可达路径。修复：触发按钮加
 * @click.stop；行点击跳详情对其他列保持不变（不误伤）。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'

const pushMock = vi.hoisted(() => vi.fn())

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
  useRouter: () => ({ push: pushMock, replace: vi.fn(), back: vi.fn() }),
}))

vi.mock('@/api/knowledge', () => ({
  documentApi: documentApiMocks,
  knowledgeBaseApi: knowledgeBaseApiMocks,
}))

vi.mock('@/api/space', () => ({
  spaceApi: spaceApiMocks,
}))

vi.mock('@/composables/useActivityPolling', () => ({
  useActivityPolling: () => ({ start: vi.fn(), stop: vi.fn() }),
}))

vi.mock('@/composables/useSpaceAccess', () => ({
  useSpaceAccess: () => ({
    access: { value: null },
    canRead: { value: true },
    isMember: { value: true },
    effectiveRole: { value: 2 },
    canEdit: { value: true },
    canManage: { value: true },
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
  status: 2,
  file_size: 10,
  created_at: '2026-01-01T00:00:00',
  uploader_id: 1,
  tags: [],
}

function mountView() {
  return mount(DocumentView, { global: { plugins: [ElementPlus] } })
}

beforeEach(() => {
  pushMock.mockReset()
  documentApiMocks.getDocuments.mockResolvedValue({ items: [DOC], total: 1 })
  knowledgeBaseApiMocks.getConfig.mockResolvedValue({
    name: 'KB',
    stats: {},
    config: { space_type: ['text'] },
  })
  spaceApiMocks.getSpace.mockResolvedValue({ config: {} })
})

describe('DocumentView 行 kebab 与行点击边界（D-16）', () => {
  it('点击 kebab 触发按钮：不冒泡到 row-click，router.push 不被调用', async () => {
    const wrapper = mountView()
    await flushPromises()

    const kebab = wrapper.find('button[aria-label="文档操作"]')
    expect(kebab.exists()).toBe(true)
    await kebab.trigger('click')
    await flushPromises()

    expect(pushMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('点击行内普通单元格（状态列）：仍走 row-click 跳详情（不误伤）', async () => {
    const wrapper = mountView()
    await flushPromises()

    const statusCell = wrapper.find('.el-table__row .doc-status')
    expect(statusCell.exists()).toBe(true)
    await statusCell.trigger('click')
    await flushPromises()

    expect(pushMock).toHaveBeenCalledWith(
      '/home/spaces/1/documents/9?kbId=2&fromPage=1',
    )
    wrapper.unmount()
  })
})
