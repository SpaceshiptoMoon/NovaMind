/**
 * getVideoStreamUrl 播放票据改造测试（H-03）
 *
 * 契约：先 request.post 头鉴权取播放票据，再拼 ?ticket= 的 stream URL；
 * 产出 URL 绝不携带 access token（?token= 旧路径由后端过渡兼容，前端不再生成）。
 * audio 片段继续走 blob + 头鉴权（getAudioClipBlobUrl），与票据机制无关。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { requestPost, instanceGet } = vi.hoisted(() => ({
  requestPost: vi.fn(),
  instanceGet: vi.fn(),
}))

vi.mock('../../index', () => ({
  request: {
    post: requestPost,
    get: vi.fn(),
  },
  instance: {
    get: instanceGet,
  },
}))

import { documentApi } from '../document'

beforeEach(() => {
  vi.clearAllMocks()
  window.URL.createObjectURL = vi.fn(() => 'blob:stub') as typeof window.URL.createObjectURL
})

describe('getVideoStreamUrl', () => {
  it('先取票据再拼 URL：产出含 ?ticket= 且不含 token=', async () => {
    requestPost.mockResolvedValue({ ticket: 'abcSECRET', expires_in: 120 })

    const url = await documentApi.getVideoStreamUrl(1, 2, 9)

    expect(requestPost).toHaveBeenCalledWith(
      '/spaces/1/knowledge-bases/2/documents/9/playback-ticket',
    )
    expect(url).toBe('/api/v1/spaces/1/knowledge-bases/2/documents/9/stream?ticket=abcSECRET')
    expect(url).toContain('ticket=abcSECRET')
    expect(url).not.toContain('token=')
  })

  it('票据值经 encodeURIComponent（urlsafe 字符集外字符不破坏查询串结构）', async () => {
    requestPost.mockResolvedValue({ ticket: 'a&b=c d', expires_in: 120 })

    const url = await documentApi.getVideoStreamUrl(1, 2, 9)

    expect(url).toContain('ticket=a%26b%3Dc%20d')
    expect(url).not.toContain('token=')
  })

  it('票据请求失败时向上抛错（调用方置播放失败提示）', async () => {
    requestPost.mockRejectedValue(new Error('503'))

    await expect(documentApi.getVideoStreamUrl(1, 2, 9)).rejects.toThrow('503')
  })
})

describe('getAudioClipBlobUrl（audio 分支不受票据改造影响）', () => {
  it('仍走 blob + 头鉴权：instance.get blob 后 createObjectURL，无票据参与', async () => {
    instanceGet.mockResolvedValue({ data: new Blob(['x']) })

    const url = await documentApi.getAudioClipBlobUrl(1, 2, 9, 0, 30)

    expect(instanceGet).toHaveBeenCalledWith(
      '/spaces/1/knowledge-bases/2/documents/9/audio/clip',
      { params: { start: 0, end: 30 }, responseType: 'blob' },
    )
    expect(url).toBe('blob:stub')
    expect(requestPost).not.toHaveBeenCalled()
  })
})
