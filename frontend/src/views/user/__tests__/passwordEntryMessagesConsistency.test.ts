/**
 * 改密/管理员重置两入口密码提示文案一致性测试（D-5）
 *
 * UserProfileView 改密弹窗与 UserManageView 重置密码弹窗都应经
 * newPasswordRule() 落权威文案：触发长度不足弱密码后，表单渲染的提示
 * 必须逐字等于 passwordPolicy 单一出处，不得存在逐字分歧的第二套文案。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DOMWrapper, flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { nextTick } from 'vue'
import ElementPlus, { ElDropdown } from 'element-plus'

const userApiMocks = vi.hoisted(() => ({
  getUser: vi.fn(),
  getUsers: vi.fn(),
  getRoles: vi.fn(),
  changePassword: vi.fn(),
  updateProfile: vi.fn(),
  updateUser: vi.fn(),
  adminResetPassword: vi.fn(),
  logoutAll: vi.fn(),
  toggleUserStatus: vi.fn(),
  deleteUser: vi.fn(),
  assignUserRole: vi.fn(),
  createUser: vi.fn(),
}))

const userStoreMock = vi.hoisted(() => ({
  user: null,
  isAdmin: false,
  fetchProfile: vi.fn(() => Promise.resolve(null)),
  updateProfile: vi.fn(() => Promise.resolve(null)),
  logout: vi.fn(),
}))

const permStoreMock = vi.hoisted(() => ({
  hasPermission: vi.fn(() => true),
  isAdmin: true,
}))

vi.mock('@/api/user', () => ({ userApi: userApiMocks }))
vi.mock('@/stores/user', () => ({ useUserStore: () => userStoreMock }))
vi.mock('@/stores/permission', () => ({ usePermissionStore: () => permStoreMock }))

import UserProfileView from '../UserProfileView.vue'
import UserManageView from '../UserManageView.vue'
import { PASSWORD_RULE_MESSAGE } from '@/utils/passwordPolicy'

const tableUser = {
  id: 7,
  username: 'bob',
  email: 'bob@example.com',
  phone: null,
  status: 1,
  is_admin: false,
  is_super_admin: false,
  created_at: '2026-12-01T08:00:00Z',
  last_login_at: null,
  updated_at: '2026-12-01T08:00:00Z',
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    },
  )
  userApiMocks.getUsers.mockResolvedValue([tableUser])
  userApiMocks.getRoles.mockResolvedValue([])
})

afterEach(() => {
  vi.unstubAllGlobals()
  document.body.innerHTML = ''
})

/** 向指定原生密码输入写入弱密码并触发 blur 校验，返回其弹窗内首个错误提示文本 */
async function blurWeakPassword(input: DOMWrapper<Element>): Promise<string> {
  await input.setValue('Ab1!')
  await input.trigger('blur')
  await flushPromises()
  // el-form-item 错误展示挂在 100ms refDebounced 校验态上，必须等真实宏任务
  await new Promise((resolve) => setTimeout(resolve, 200))
  await nextTick()
  // 就近从所在弹窗子树取错误节点：内联弹窗（UserProfile）不在 document 上，
  // teleport 弹窗（UserManage）在 document.body，closest 对两者都成立
  const dialog = input.element.closest('.el-dialog')
  const error = dialog?.querySelector('.el-form-item__error')
  return error?.textContent?.trim() ?? ''
}

describe('UserProfileView 改密弹窗文案一致性（D-5）', () => {
  it('新密码长度不足：提示逐字等于权威 PASSWORD_RULE_MESSAGE', async () => {
    const wrapper: VueWrapper = mount(UserProfileView, {
      global: { plugins: [ElementPlus] },
    })
    await flushPromises()

    const changePwdBtn = wrapper.findAll('button').find((b) => b.text().includes('修改密码'))
    expect(changePwdBtn).toBeDefined()
    await changePwdBtn!.trigger('click')
    await flushPromises()
    await nextTick()

    const newPasswordInput = wrapper.findAll('input[type="password"]')[1]
    expect(newPasswordInput).toBeDefined()

    const message = await blurWeakPassword(newPasswordInput!)
    expect(message).toBe(PASSWORD_RULE_MESSAGE)
    wrapper.unmount()
  })
})

describe('UserManageView 重置密码弹窗文案一致性（D-5）', () => {
  it('重置密码长度不足：提示逐字等于权威 PASSWORD_RULE_MESSAGE', async () => {
    const wrapper: VueWrapper = mount(UserManageView, {
      global: { plugins: [ElementPlus] },
    })
    await flushPromises()
    expect(userApiMocks.getUsers).toHaveBeenCalled()

    // 行操作经 el-dropdown command 触发（绕开 jsdom 下拉浮层交互，直达入口处理器）
    const dropdown = wrapper.findComponent(ElDropdown)
    expect(dropdown.exists()).toBe(true)
    dropdown.vm.$emit('command', 'resetPassword')
    await flushPromises()
    await nextTick()

    // append-to-body 弹窗传送至 body；按标题锚定，避免命中页面上隐藏的新建弹窗
    const dialog = document.body.querySelector('[aria-label="重置密码"]')
    expect(dialog).not.toBeNull()
    const inputs = dialog!.querySelectorAll('input[type="password"]')
    expect(inputs.length).toBeGreaterThan(0)

    const message = await blurWeakPassword(new DOMWrapper(inputs[0]))
    expect(message).toBe(PASSWORD_RULE_MESSAGE)
    wrapper.unmount()
  })
})
