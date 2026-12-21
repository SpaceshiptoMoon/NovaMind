/**
 * DocumentDetailView mount-smoke 特征化测试（S-03 阶段 1 安全网）
 *
 * 阶段 2（样式外置）重构的行为锁：挂载不抛错 + 信息头骨架与状态徽标
 * 在位 + 两个关键分支（kbId 反查失败落明确空态；文档就绪时徽标与
 * 文件类型渲染）。documentApi/userApi/memberApi 全量 mock，PDF 预览
 * 与对比视图等重型子组件桩掉。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createPinia } from 'pinia'

const routeState = vi.hoisted(() => ({
  params: { id: '1', docId: '9' } as Record<string, string>,
  query: { kbId: '2' } as Record<string, unknown>,
}))

const documentApiMocks = vi.hoisted(() => ({
  generateNarrative: vi.fn(),
  getChunkPosition: vi.fn(),
  getDocument: vi.fn(),
  getDocumentChunks: vi.fn(),
  getDocumentKbId: vi.fn(),
  getDocumentTasks: vi.fn(),
  getNarrative: vi.fn(),
  getWikiReferences: vi.fn(),
  setDocumentTags: vi.fn(),
  updateDocumentReview: vi.fn(),
}))

const userApiMocks = vi.hoisted(() => ({
  getAvailableModels: vi.fn(),
}))

const memberApiMocks = vi.hoisted(() => ({
  getMyMemberInfo: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
}))

vi.mock('@/api/knowledge', () => ({
  documentApi: documentApiMocks,
}))

vi.mock('@/api/user', () => ({
  userApi: userApiMocks,
}))

vi.mock('@/api/member', () => ({
  memberApi: memberApiMocks,
}))

// PDF 预览与对比视图是重型子组件（pdfjs 链路），桩掉
vi.mock('@/components/knowledge/DocumentOriginalPreview.vue', () => ({
  default: { name: 'DocumentOriginalPreview', template: '<div class="preview-stub" />' },
}))
vi.mock('@/components/knowledge/DocumentCompareView.vue', () => ({
  default: { name: 'DocumentCompareView', template: '<div class="compare-stub" />' },
}))

import DocumentDetailView from '../DocumentDetailView.vue'

const MOCK_DOCUMENT = {
  id: 9,
  filename: 'notes.md',
  file_type: 'md',
  status: 2,
  chunk_count: 0,
  file_size: 1024,
  created_at: '2026-01-01T00:00:00',
  uploader_id: null,
  tags: [],
}

beforeEach(() => {
  vi.clearAllMocks()
  routeState.params = { id: '1', docId: '9' }
  routeState.query = { kbId: '2' }
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    },
  )
  documentApiMocks.getDocument.mockResolvedValue({ ...MOCK_DOCUMENT })
  documentApiMocks.getDocumentTasks.mockResolvedValue({ items: [] })
  documentApiMocks.getWikiReferences.mockResolvedValue({ items: [] })
  documentApiMocks.getDocumentChunks.mockResolvedValue({ items: [], total: 0 })
  memberApiMocks.getMyMemberInfo.mockResolvedValue(null)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function mountDetail() {
  const wrapper = mount(DocumentDetailView, {
    global: {
      plugins: [ElementPlus, createPinia()],
      stubs: { RouterLink: true, RouterView: true, TaskNodeLogTable: true },
    },
  })
  await flushPromises()
  return wrapper as VueWrapper
}

describe('DocumentDetailView mount-smoke', () => {
  it('scoped 样式语义在位：根元素携带 data-v 编译属性', async () => {
    const wrapper = await mountDetail()

    const rootAttrs = wrapper.find('.document-detail-view').attributes()
    expect(Object.keys(rootAttrs).some((k) => k.startsWith('data-v-'))).toBe(true)

    wrapper.unmount()
  })

  it('挂载不抛错，信息头骨架与状态徽标在位', async () => {
    const wrapper = await mountDetail()

    expect(wrapper.find('.document-detail-view').exists()).toBe(true)
    expect(wrapper.find('.info-section').exists()).toBe(true)
    // 文件类型徽标与文件名渲染
    expect(wrapper.find('.file-type-badge').text()).toBe('MD')
    expect(wrapper.find('.doc-filename').text()).toBe('notes.md')
    // 状态随标题行：status=2 → taskStatusMap 徽标
    expect(wrapper.find('.doc-status-tag').text()).toBe('已完成')

    wrapper.unmount()
  })

  it('kbId 反查失败时落明确空态文案，不打出文档详情请求', async () => {
    routeState.query = {}
    documentApiMocks.getDocumentKbId.mockRejectedValue(new Error('not found'))

    const wrapper = await mountDetail()

    expect(wrapper.find('.doc-filename').text()).toBe('文档不存在或已删除')
    expect(documentApiMocks.getDocument).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('任务列表拉取按路由 scope 发出', async () => {
    const wrapper = await mountDetail()

    expect(documentApiMocks.getDocument).toHaveBeenCalledWith(1, 2, 9)
    expect(documentApiMocks.getDocumentTasks).toHaveBeenCalledWith(1, 2, 9)

    wrapper.unmount()
  })
})
