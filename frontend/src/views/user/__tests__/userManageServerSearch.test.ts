/**
 * UserManageView 服务端检索回归测试。
 *
 * 背景：搜索原为纯客户端过滤（循环拉全量后本地 include 匹配），D-12 后端
 * GET /users 支持 keyword（匹配用户名/邮箱、排除已删除用户）后，前端改为
 * 300ms 防抖触发服务端检索。验证：
 * 1. 输入关键词防抖 300ms 后请求携带 keyword，且分页重置回第 1 页；
 * 2. 服务端返回的用户名不含关键词时仍渲染（本地过滤已移除，不误伤服务端结果）；
 * 3. 清空关键词重新全量拉取（keyword 不下发）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createPinia } from 'pinia'
import type { User } from '@/api/types'

const userApiMocks = vi.hoisted(() => ({
  getUsers: vi.fn(),
  getUser: vi.fn(),
  createUser: vi.fn(),
  updateUser: vi.fn(),
  deleteUser: vi.fn(),
  toggleUserStatus: vi.fn(),
  logoutAll: vi.fn(),
  adminResetPassword: vi.fn(),
  getRoles: vi.fn(),
  assignUserRole: vi.fn(),
}))

vi.mock('@/api/user', () => ({ userApi: userApiMocks }))

import UserManageView from '../UserManageView.vue'

function makeUser(id: number, username: string): User {
  return {
    id,
    username,
    email: `${username}@example.com`,
    phone: null,
    is_admin: false,
    is_super_admin: false,
    status: 1,
    last_login_at: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: null,
  }
}

/** 无 keyword 全量集：15 人（pageSize 10 → 有第 2 页） */
const BULK_USERS = Array.from({ length: 15 }, (_, i) => makeUser(i + 1, `bulk-${String(i).padStart(2, '0')}`))
/** keyword 命中集：25 人（第 1 页应为前 10 个） */
const FIND_USERS = Array.from({ length: 25 }, (_, i) => makeUser(100 + i, `find-${String(i).padStart(2, '0')}`))

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  userApiMocks.getUsers.mockImplementation(async (params?: { keyword?: string }) =>
    params?.keyword ? FIND_USERS : BULK_USERS,
  )
})

afterEach(() => {
  vi.useRealTimers()
})

vi.stubGlobal(
  'ResizeObserver',
  class {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  },
)

/** 假定时器下的冲刷：两次异步推进让 fetch 微任务链完整落地 */
async function settle() {
  await vi.advanceTimersByTimeAsync(0)
  await vi.advanceTimersByTimeAsync(0)
}

async function mountView(): Promise<VueWrapper> {
  const wrapper = mount(UserManageView, {
    global: { plugins: [ElementPlus, createPinia()] },
  })
  await settle()
  return wrapper
}

async function typeKeyword(wrapper: VueWrapper, text: string) {
  await wrapper.find('.toolbar-search input').setValue(text)
}

function getUsersCall(n: number): { skip?: number; limit?: number; keyword?: string } {
  const call = userApiMocks.getUsers.mock.calls[n]
  if (!call) throw new Error(`第 ${n + 1} 次 getUsers 请求应发生`)
  return call[0] as { skip?: number; limit?: number; keyword?: string }
}

function visibleUsernames(wrapper: VueWrapper): string[] {
  return wrapper
    .findAll('.el-table__body-wrapper .user-name')
    .map((n) => n.text().replace('我', '').trim())
}

/** script setup 内部分页状态（VTU 经 setupState 透出，公开实例类型未声明，显式收窄） */
function currentPageOf(wrapper: VueWrapper): number {
  return (wrapper.vm as unknown as { currentPage: number }).currentPage
}

describe('UserManageView 服务端检索', () => {
  it('初始加载不带 keyword；输入防抖满 300ms 才携带 keyword 重查并重置回第 1 页', async () => {
    const wrapper = await mountView()

    expect(getUsersCall(0)).toEqual({ skip: 0, limit: 100, keyword: undefined })
    expect(userApiMocks.getUsers).toHaveBeenCalledTimes(1)

    // 先翻到第 2 页，为「检索后重置回第 1 页」制造前提
    const pageTwo = wrapper.findAll('.el-pagination .el-pager .number').find((n) => n.text() === '2')
    expect(pageTwo).toBeTruthy()
    await pageTwo!.trigger('click')
    await settle()
    expect(visibleUsernames(wrapper)).toEqual(['bulk-10', 'bulk-11', 'bulk-12', 'bulk-13', 'bulk-14'])

    // 防抖未满 300ms 不触发请求
    await typeKeyword(wrapper, 'ali')
    await vi.advanceTimersByTimeAsync(299)
    await settle()
    expect(userApiMocks.getUsers).toHaveBeenCalledTimes(1)

    // 满 300ms：携带 keyword 服务端检索，分页重置回第 1 页（只显示命中集前 10 个）
    await vi.advanceTimersByTimeAsync(1)
    await settle()
    expect(userApiMocks.getUsers).toHaveBeenCalledTimes(2)
    expect(getUsersCall(1)).toEqual({ skip: 0, limit: 100, keyword: 'ali' })
    expect(currentPageOf(wrapper)).toBe(1)
    expect(visibleUsernames(wrapper)).toEqual(FIND_USERS.slice(0, 10).map((u) => u.username))

    wrapper.unmount()
  })

  it('服务端结果不满足本地关键词时照常渲染（本地过滤已移除）；清空关键词重新全量拉取', async () => {
    // 服务端说 keyword='zzz' 命中一个名字里没有 zzz 的用户——旧本地过滤会把它吞掉
    userApiMocks.getUsers.mockImplementation(async (params?: { keyword?: string }) =>
      params?.keyword ? [makeUser(9, 'server-decided')] : BULK_USERS,
    )
    const wrapper = await mountView()

    await typeKeyword(wrapper, 'zzz')
    await vi.advanceTimersByTimeAsync(300)
    await settle()

    expect(getUsersCall(1).keyword).toBe('zzz')
    expect(visibleUsernames(wrapper)).toEqual(['server-decided'])

    // 清空（clearable 置 ''）：重新全量拉取且不下发 keyword
    await typeKeyword(wrapper, '')
    await vi.advanceTimersByTimeAsync(300)
    await settle()
    expect(getUsersCall(2).keyword).toBeUndefined()
    expect(visibleUsernames(wrapper)).toHaveLength(10)
    expect(currentPageOf(wrapper)).toBe(1)

    wrapper.unmount()
  })
})
