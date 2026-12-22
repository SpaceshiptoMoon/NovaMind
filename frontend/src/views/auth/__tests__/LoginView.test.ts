/**
 * LoginView 登录错误反馈测试（D-6）
 *
 * 后端业务消息在信封 error.message（节流/凭证错误等 401），登录端点
 * 不走拦截器统一 toast——视图 catch 经 extractApiMessage 提取信封文案，
 * 无信封消息时回落「登录失败」，不得再读顶层 data.message（恒 undefined）。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessage } from 'element-plus'

const routeState = vi.hoisted(() => ({
  query: {} as Record<string, unknown>,
}))

const routerMocks = vi.hoisted(() => ({
  push: vi.fn(),
}))

const userStoreMocks = vi.hoisted(() => ({
  login: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRouter: () => routerMocks,
  useRoute: () => routeState,
}))

vi.mock('@/stores/user', () => ({
  useUserStore: () => userStoreMocks,
}))

import LoginView from '../LoginView.vue'

async function submitLogin() {
  const wrapper = mount(LoginView, {
    global: { plugins: [ElementPlus] },
  })
  const inputs = wrapper.findAll('input')
  await inputs[0]!.setValue('nova')
  await inputs[1]!.setValue('secret')
  await wrapper.find('.login-btn').trigger('click')
  // 表单校验回调是异步链路，两轮 flush 保证登录 promise 与 toast 落定
  await flushPromises()
  await flushPromises()
  return wrapper
}

describe('LoginView 登录错误反馈', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    routeState.query = {}
    vi.spyOn(ElMessage, 'error').mockImplementation(
      () => ({ close: () => undefined }) as never,
    )
    vi.spyOn(ElMessage, 'success').mockImplementation(
      () => ({ close: () => undefined }) as never,
    )
  })

  it('401 信封 error.message（节流文案）透出而非兜底文案', async () => {
    userStoreMocks.login.mockRejectedValue({
      response: {
        status: 401,
        data: { error: { code: 'AUTHENTICATION_FAILED', message: '登录失败次数过多，请稍后再试' } },
      },
    })

    const wrapper = await submitLogin()

    expect(userStoreMocks.login).toHaveBeenCalledWith('nova', 'secret')
    expect(ElMessage.error).toHaveBeenCalledWith('登录失败次数过多，请稍后再试')

    wrapper.unmount()
  })

  it('无信封 message 时回落「登录失败」（不误伤）', async () => {
    userStoreMocks.login.mockRejectedValue({
      response: { status: 500, data: {} },
    })

    const wrapper = await submitLogin()

    expect(ElMessage.error).toHaveBeenCalledWith('登录失败')

    wrapper.unmount()
  })

  it('非 axios 错误（纯 Error）同样回落「登录失败」', async () => {
    userStoreMocks.login.mockRejectedValue(new Error('network down'))

    const wrapper = await submitLogin()

    expect(ElMessage.error).toHaveBeenCalledWith('登录失败')

    wrapper.unmount()
  })
})
