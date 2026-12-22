/**
 * 注册页密码提示文案一致性测试（D-5）
 *
 * 触发弱密码（长度不足 / 类别缺失）两条校验路径，断言表单渲染的提示
 * 逐字等于 passwordPolicy 单一出处的权威文案，防止视图回潮手拼第二套句子。
 */
import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { nextTick } from 'vue'
import ElementPlus from 'element-plus'

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
}))

vi.mock('@/stores/user', () => ({
  useUserStore: () => ({ register: vi.fn() }),
}))

import RegisterView from '../RegisterView.vue'
import {
  PASSWORD_RULE_MESSAGE,
  missingClassesMessage,
  missingPasswordClasses,
} from '@/utils/passwordPolicy'

async function mountRegister() {
  const wrapper = mount(RegisterView, {
    global: { plugins: [ElementPlus] },
  })
  await flushPromises()
  return wrapper
}

/**
 * 向密码框写入指定值并触发 blur 校验，返回密码项渲染出的提示文本。
 *
 * el-form-item 的错误展示挂在 100ms refDebounced 校验态上，
 * 必须等真实宏任务后再采样。
 */
async function blurPassword(wrapper: VueWrapper, value: string): Promise<string> {
  const passwordInput = wrapper.find('input[type="password"]')
  expect(passwordInput.exists()).toBe(true)
  await passwordInput.setValue(value)
  await passwordInput.trigger('blur')
  await flushPromises()
  await new Promise((resolve) => setTimeout(resolve, 200))
  await nextTick()
  const error = wrapper.find('.el-form-item__error')
  return error.exists() ? error.text() : ''
}

describe('RegisterView 密码提示文案一致性（D-5）', () => {
  it('长度不足（四类齐备仅 4 位）：提示逐字等于权威 PASSWORD_RULE_MESSAGE', async () => {
    const wrapper = await mountRegister()

    const message = await blurPassword(wrapper, 'Ab1!')
    expect(message).toBe(PASSWORD_RULE_MESSAGE)
    wrapper.unmount()
  })

  it('类别缺失（9 位缺大写与特殊字符）：提示等于 missingClassesMessage 统一句式', async () => {
    const wrapper = await mountRegister()
    const weak = 'abcdefgh1'

    const message = await blurPassword(wrapper, weak)
    // 与单一出处动态对账：句子必须由 missingClassesMessage(missingPasswordClasses(...)) 生成
    expect(message).toBe(missingClassesMessage(missingPasswordClasses(weak)))
    expect(message).toBe('密码还需包含：大写字母、特殊字符')
    wrapper.unmount()
  })

  it('弱密码后改输入合法密码：错误提示清除（不误伤正常路径）', async () => {
    const wrapper = await mountRegister()
    await blurPassword(wrapper, 'Ab1!')

    const message = await blurPassword(wrapper, 'Abc!1234')
    expect(message).toBe('')
    wrapper.unmount()
  })
})
