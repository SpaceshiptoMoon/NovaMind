/**
 * evaluationApi.exportReport 导出链路测试（M-25）
 *
 * 导出必须走统一 axios 封装（instance.get<Blob> + responseType:'blob'——
 * 401 静默刷新重放 + 错误统一 toast），文件名从 Content-Disposition 解析、
 * 缺省回退 evaluation_report.<format>；reject 向上抛交拦截器，不就地吞错。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const apiMocks = vi.hoisted(() => ({
  request: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
  instanceGet: vi.fn(),
}))

vi.mock('@/api', () => ({
  request: apiMocks.request,
  default: { get: apiMocks.instanceGet },
}))

import { evaluationApi } from '../evaluation'

let createdAnchor: HTMLAnchorElement | null = null
let revokeSpy: ReturnType<typeof vi.fn>

// 手动 save/restore 而非 vi.spyOn：重复 spyOn 会复用旧 spy 并引发 mock 自调用递归
const origCreateElement = document.createElement.bind(document)

beforeEach(() => {
  vi.clearAllMocks()
  createdAnchor = null
  // jsdom 不实现 Blob URL 方法；记录 revoke 入参以断言「createObjectURL 后必 revoke」
  window.URL.createObjectURL = vi.fn(() => 'blob:export-stub') as typeof window.URL.createObjectURL
  revokeSpy = vi.fn()
  window.URL.revokeObjectURL = revokeSpy as typeof window.URL.revokeObjectURL
  document.createElement = ((tag: string, options?: ElementCreationOptions) => {
    const el = origCreateElement(tag, options)
    if (tag === 'a') createdAnchor = el as HTMLAnchorElement
    return el
  }) as typeof document.createElement
})

afterEach(() => {
  document.createElement = origCreateElement as typeof document.createElement
})

describe('evaluationApi.exportReport', () => {
  it('走 instance.get<Blob>：responseType=blob、params 携带 format、download 取自 disposition', async () => {
    apiMocks.instanceGet.mockResolvedValue({
      data: new Blob(['report'], { type: 'text/csv' }),
      headers: { 'content-disposition': 'attachment; filename="report-final.csv"' },
    })

    await evaluationApi.exportReport(1, 2, 7, 'csv')

    expect(apiMocks.instanceGet).toHaveBeenCalledWith(
      '/spaces/1/knowledge-bases/2/evaluation/tasks/7/export',
      { params: { format: 'csv' }, responseType: 'blob' },
    )
    expect(createdAnchor).not.toBeNull()
    expect(createdAnchor!.download).toBe('report-final.csv')
    expect(revokeSpy).toHaveBeenCalledWith('blob:export-stub')
  })

  it('reject 时向上抛（交统一拦截器 toast），不吞错也不触发下载', async () => {
    apiMocks.instanceGet.mockRejectedValue(new Error('session expired'))

    await expect(evaluationApi.exportReport(1, 2, 7, 'json')).rejects.toThrow('session expired')
    expect(createdAnchor).toBeNull()
    expect(revokeSpy).not.toHaveBeenCalled()
  })

  it('无 disposition 时回退默认文件名 evaluation_report.<format>', async () => {
    apiMocks.instanceGet.mockResolvedValue({
      data: new Blob(['{}']),
      headers: {},
    })

    await evaluationApi.exportReport(1, 2, 7, 'json')

    expect(createdAnchor!.download).toBe('evaluation_report.json')
    expect(revokeSpy).toHaveBeenCalled()
  })
})
