/**
 * CommandPalette 键盘流回归测试。
 *
 * 回归背景：Enter 分支曾写死 openResult(results[0])，↑↓ 移动选中项后按 ↵
 * 仍打开第一条，与「↑↓ 选择 / ↵ 打开文档」提示矛盾。修复后 ↵ 打开 sel 指向项。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type DOMWrapper } from '@vue/test-utils'

const { pushMock, globalSearchMock } = vi.hoisted(() => ({
  pushMock: vi.fn(),
  globalSearchMock: vi.fn(),
}))

vi.mock('vue-router', () => ({ useRouter: () => ({ push: pushMock }) }))
vi.mock('@/api/knowledge', () => ({
  searchApi: { globalSearch: globalSearchMock },
}))

import CommandPalette from '../CommandPalette.vue'

const fakeResults = [
  { space_id: 1, kb_id: 11, document_id: 101, chunk_id: 'c1', content: 'alpha content', kb_name: 'KB-A', space_name: 'S1' },
  { space_id: 2, kb_id: 22, document_id: 202, chunk_id: 'c2', content: 'beta content', kb_name: 'KB-B', space_name: 'S2' },
]

async function searchReady(wrapper: ReturnType<typeof mount>, input: DOMWrapper<HTMLInputElement>) {
  vi.useFakeTimers()
  await input.setValue('al')
  vi.advanceTimersByTime(320)
  await flushPromises()
  expect(globalSearchMock).toHaveBeenCalled()
  expect(wrapper.findAll('.ri').length).toBe(2)
}

beforeEach(() => {
  pushMock.mockClear()
  globalSearchMock.mockReset()
  globalSearchMock.mockResolvedValue({ results: fakeResults })
})

describe('CommandPalette 键盘流', () => {
  it('↑↓ 选中第 2 项后按 ↵，打开的是第 2 项', async () => {
    const wrapper = mount(CommandPalette, {
      props: { open: true },
      global: { stubs: { Teleport: true } },
    })
    const input = wrapper.find('input')
    await searchReady(wrapper, input)

    await input.trigger('keydown', { key: 'ArrowDown' })
    const rows = wrapper.findAll('.ri')
    expect(rows[1]!.classes()).toContain('on')

    await input.trigger('keydown', { key: 'Enter' })
    expect(pushMock).toHaveBeenCalledWith('/home/spaces/2/documents/202?kbId=22')
    vi.useRealTimers()
  })

  it('无候选时 ↵ 转检索页深度搜索（兜底路径不回归）', async () => {
    globalSearchMock.mockResolvedValue({ results: [] })
    const wrapper = mount(CommandPalette, {
      props: { open: true },
      global: { stubs: { Teleport: true } },
    })
    const input = wrapper.find('input')
    vi.useFakeTimers()
    await input.setValue('al')
    vi.advanceTimersByTime(320)
    await flushPromises()
    expect(wrapper.findAll('.ri').length).toBe(0)

    await input.trigger('keydown', { key: 'Enter' })
    expect(pushMock).toHaveBeenCalledWith('/home/search?q=al')
    vi.useRealTimers()
  })
})
