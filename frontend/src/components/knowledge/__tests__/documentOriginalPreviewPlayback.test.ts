/**
 * DocumentOriginalPreview 视频播放票据装载测试（H-03）
 *
 * 视频预览 URL 改异步装载（先票据后 ?ticket=）：票据成功 → <video> src 带
 * ticket；票据失败 → videoLoadFailed 错误提示渲染（section 保留）；audio 分支
 * 继续走 getDocumentPreviewBlobUrl blob，票据接口不被触碰。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const documentApiMocks = vi.hoisted(() => ({
  getVideoStreamUrl: vi.fn(),
  getDocumentPreviewBlobUrl: vi.fn(),
}))

vi.mock('@/api/knowledge', () => ({
  documentApi: documentApiMocks,
}))

import DocumentOriginalPreview from '../DocumentOriginalPreview.vue'
import type { Document as DocType } from '@/api/types'

function makeDoc(fileType: string): DocType {
  return {
    id: 9,
    kb_id: 1,
    filename: `演示.${fileType}`,
    file_type: fileType,
    file_size: 1024,
    status: 2,
  } as DocType
}

const baseProps = { spaceId: 1, kbId: 1 }

beforeEach(() => {
  vi.clearAllMocks()
  window.URL.createObjectURL = vi.fn(() => 'blob:stub') as typeof window.URL.createObjectURL
  window.URL.revokeObjectURL = vi.fn() as typeof window.URL.revokeObjectURL
})

type PreviewProps = {
  spaceId: number
  kbId: number
  document: DocType | null
}

async function mountAndFlush(props: PreviewProps) {
  const wrapper = mount(DocumentOriginalPreview, { props })
  await flushPromises()
  return wrapper
}

describe('视频分支（播放票据）', () => {
  it('票据成功：<video> src 为票据 URL，含 ?ticket= 不含 token=', async () => {
    documentApiMocks.getVideoStreamUrl.mockResolvedValue(
      '/api/v1/spaces/1/knowledge-bases/1/documents/9/stream?ticket=tkt123',
    )
    const wrapper = await mountAndFlush({ ...baseProps, document: makeDoc('mp4') })

    const video = wrapper.find('video')
    expect(video.exists()).toBe(true)
    expect(video.attributes('src')).toContain('?ticket=tkt123')
    expect(video.attributes('src')).not.toContain('token=')
    expect(wrapper.find('.video-error').exists()).toBe(false)
  })

  it('票据失败：videoLoadFailed 提示渲染，<video> 不渲染', async () => {
    documentApiMocks.getVideoStreamUrl.mockRejectedValue(new Error('503'))
    const wrapper = await mountAndFlush({ ...baseProps, document: makeDoc('mp4') })

    expect(wrapper.find('video').exists()).toBe(false)
    const errorEl = wrapper.find('.video-error')
    expect(errorEl.exists()).toBe(true)
    expect(errorEl.text()).toContain('视频加载失败')
  })
})

describe('audio 分支（不受票据改造影响）', () => {
  it('音频走 blob URL 装载，不触碰票据接口', async () => {
    documentApiMocks.getDocumentPreviewBlobUrl.mockResolvedValue('blob:audio-stub')
    const wrapper = await mountAndFlush({ ...baseProps, document: makeDoc('mp3') })

    expect(documentApiMocks.getDocumentPreviewBlobUrl).toHaveBeenCalledWith(1, 1, 9)
    expect(documentApiMocks.getVideoStreamUrl).not.toHaveBeenCalled()
    expect(wrapper.find('audio').attributes('src')).toBe('blob:audio-stub')
  })
})
