/**
 * 密码强度策略单一出处测试（S-04）
 *
 * 与后端权威规则（validate_password_strength）对齐：8-30 字符、四类字符各一。
 * 正反两用例锁死策略语义，防止视图回潮自带第二套规则。
 */
import { describe, expect, it } from 'vitest'

import {
  PASSWORD_MAX_LENGTH,
  PASSWORD_MIN_LENGTH,
  PASSWORD_PATTERN,
  PASSWORD_RULE_MESSAGE,
  missingClassesMessage,
  missingPasswordClasses,
  newPasswordRule,
} from '../passwordPolicy'

describe('missingPasswordClasses', () => {
  it('四类齐备返回空列表', () => {
    expect(missingPasswordClasses('Abc!1234')).toEqual([])
    expect(missingPasswordClasses('Xy9$远远远远远远远远远')).toEqual([])
  })

  it('纯小写字母报三类缺失（大写/数字/特殊字符）', () => {
    expect(missingPasswordClasses('abcdefgh')).toEqual(['大写字母', '数字', '特殊字符'])
  })

  it('单类缺失逐一报出', () => {
    expect(missingPasswordClasses('Abcdefg1')).toEqual(['特殊字符'])
    expect(missingPasswordClasses('abcdefg!')).toEqual(['大写字母', '数字'])
  })

  it('空串报全部四类缺失', () => {
    expect(missingPasswordClasses('')).toEqual(['大写字母', '小写字母', '数字', '特殊字符'])
  })
})

describe('missingClassesMessage', () => {
  it('多类缺失按「密码还需包含：A、B」统一句式渲染（顿号连接，保持类别顺序）', () => {
    expect(missingClassesMessage(['大写字母', '数字'])).toBe('密码还需包含：大写字母、数字')
    expect(missingClassesMessage(['大写字母', '小写字母', '数字', '特殊字符'])).toBe(
      '密码还需包含：大写字母、小写字母、数字、特殊字符',
    )
  })

  it('单类缺失输出单类提示', () => {
    expect(missingClassesMessage(['特殊字符'])).toBe('密码还需包含：特殊字符')
  })

  it('空数组返回空串（四类齐备即通过，不得展示任何提示）', () => {
    expect(missingClassesMessage([])).toBe('')
    // 与 missingPasswordClasses 的通过语义闭环：齐备密码 → 空缺失 → 空提示
    const missing = missingPasswordClasses('Abc!1234')
    expect(missing).toEqual([])
    expect(missingClassesMessage(missing)).toBe('')
  })

  it('整体式权威文案与逐类句式互不为对方前缀，两套句式并存不混淆', () => {
    expect(PASSWORD_RULE_MESSAGE.startsWith('密码还需包含')).toBe(false)
    expect(missingClassesMessage(['数字']).startsWith(PASSWORD_RULE_MESSAGE)).toBe(false)
  })
})

describe('PASSWORD_PATTERN 长度边界', () => {
  it('合法密码通过整体正则（8 位下界）', () => {
    expect(PASSWORD_PATTERN.test('Abc!1234')).toBe(true)
  })

  it('7 位不通过长度项（四类齐但短一位）', () => {
    expect(PASSWORD_PATTERN.test('Abc!123')).toBe(false)
  })

  it('31 位不通过长度项（四类齐但超一位）', () => {
    expect(PASSWORD_PATTERN.test(`Abc!1234${'a'.repeat(23)}`)).toBe(false)
  })

  it('30 位上界与缺类密码不通过', () => {
    expect(PASSWORD_PATTERN.test(`Ab1!${'a'.repeat(26)}`)).toBe(true)
    expect(PASSWORD_PATTERN.test(`Abcdefg${'a'.repeat(22)}`)).toBe(false)
  })
})

describe('newPasswordRule', () => {
  it('返回 Element Plus 规则片段：权威正则 + 统一文案 + blur 触发', () => {
    const rule = newPasswordRule()
    expect(rule.pattern).toBe(PASSWORD_PATTERN)
    expect(rule.message).toBe(PASSWORD_RULE_MESSAGE)
    expect(rule.trigger).toBe('blur')
  })
})

describe('长度常量与后端权威规则对齐', () => {
  it('8-30 边界不漂移', () => {
    expect(PASSWORD_MIN_LENGTH).toBe(8)
    expect(PASSWORD_MAX_LENGTH).toBe(30)
  })
})
