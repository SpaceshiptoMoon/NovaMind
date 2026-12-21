/**
 * DocumentCompareView blob URL 清理契约测试（M-24）
 *
 * leftSource 是组件经 documentApi 拿到的 blob URL，契约「调用方负责 revokeObjectURL」；
 * pageImages 为后端预签名 URL 无需 revoke。卸载必须 revoke；卸载后才返回的
 * 异步赋值借 disposed 标记就地释放（竞态不泄漏）。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const documentApiMocks = vi.hoisted(() => ({
  getDocumentImage: vi.fn(),
  getDocumentPages: vi.fn(),
  getDocumentPreviewBlobUrl: vi.fn(),
  getDocumentParsedText: vi.fn(),
}))

vi.mock('@/api/knowledge', () => ({
  documentApi: documentApiMocks,
}))

// pdf 渲染链与 worker 均与本测试无关，桩掉避免 jsdom 下拉起 pdfjs
vi.mock('vue-pdf-embed', () => ({
  default: { name: 'VuePdfEmbed', render: () => null },
}))
vi.mock('pdfjs-dist', () => ({
  GlobalWorkerOptions: { workerSrc: '' },
}))
vi.mock('pdfjs-dist/build/pdf.worker.min.mjs?url', () => ({
  default: 'pdf-worker.mjs',
}))

import DocumentCompareView from '../DocumentCompareView.vue'

interface CompareProps {
  spaceId: number
  kbId: number
  docId: number
  filename: string
}

const baseProps: CompareProps = {
  spaceId: 1,
  kbId: 1,
  docId: 9,
  filename: 'photo.png',
}

let revokeSpy: ReturnType<typeof vi.fn>

beforeEach(() => {
  vi.clearAllMocks()
  // jsdom 不实现 Blob URL 方法，且本测试只关心 revoke 的调用形态
  window.URL.createObjectURL = vi.fn(() => 'blob:stub') as typeof window.URL.createObjectURL
  revokeSpy = vi.fn()
  window.URL.revokeObjectURL = revokeSpy as typeof window.URL.revokeObjectURL
  documentApiMocks.getDocumentParsedText.mockResolvedValue('# 解析结果')
})

async function mountAndFlush(props: CompareProps = baseProps) {
  const wrapper = mount(DocumentCompareView, { props: props })
  await flushPromises()
  return wrapper
}

describe('DocumentCompareView blob URL 清理', () => {
  it('unmount 时以哨兵值 revoke leftSource 恰一次', async () => {
    documentApiMocks.getDocumentImage.mockResolvedValue('blob:sentinel-image')
    const wrapper = await mountAndFlush()
    expect(documentApiMocks.getDocumentImage).toHaveBeenCalledTimes(1)

    wrapper.unmount()
    expect(revokeSpy).toHaveBeenCalledTimes(1)
    expect(revokeSpy).toHaveBeenCalledWith('blob:sentinel-image')
  })

  it('leftMode=pages（仅后端预签名 URL）时不调用 revoke', async () => {
    documentApiMocks.getDocumentPages.mockResolvedValue({
      pages: [{ page: 1, url: 'https://storage.example/presigned?page=1' }],
    })
    const wrapper = await mountAndFlush({ ...baseProps, filename: 'deck.pdf' })
    wrapper.unmount()

    expect(revokeSpy).not.toHaveBeenCalled()
    expect(documentApiMocks.getDocumentPages).toHaveBeenCalledTimes(1)
    expect(documentApiMocks.getDocumentImage).not.toHaveBeenCalled()
    expect(documentApiMocks.getDocumentPreviewBlobUrl).not.toHaveBeenCalled()
  })

  it('卸载后才返回的 blob URL 由 disposed 兜底就地 revoke（竞态不泄漏）', async () => {
    let resolveImage: ((url: string) => void) | undefined
    documentApiMocks.getDocumentImage.mockImplementation(
      () =>
        new Promise<string>((resolve) => {
          resolveImage = resolve
        }),
    )
    const wrapper = mount(DocumentCompareView, { props: baseProps })
    await flushPromises()
    wrapper.unmount()
    // 卸载时 blob 尚未返回，卸载钩子无从 revoke
    expect(revokeSpy).not.toHaveBeenCalled()

    resolveImage?.('blob:late-arrived')
    await flushPromises()

    expect(revokeSpy).toHaveBeenCalledTimes(1)
    expect(revokeSpy).toHaveBeenCalledWith('blob:late-arrived')
  })
})
