import type { FormItemRule } from 'element-plus'

/**
 * 密码强度策略单一出处
 *
 * 与后端权威规则对齐（backend/src/features/user/schemas/validators.py
 * validate_password_strength）：8-30 字符，大写字母/小写字母/数字/特殊字符
 * 四类各至少一个。全站密码表单共用本模块，视图不得自带第二套正则或逐类判定。
 */

/** 权威整体正则：长度 8-30 且四类字符各至少一个 */
export const PASSWORD_PATTERN = /^(?=.*[a-z])(?=.*[A-Z])(?=.*\d)(?=.*[!@#$%^&*(),.?":{}|<>]).{8,30}$/

export const PASSWORD_MIN_LENGTH = 8
export const PASSWORD_MAX_LENGTH = 30

export const PASSWORD_RULE_MESSAGE = '密码需8-30字符，含大小写字母、数字和特殊字符'

/** 字符四类与其判定正则（数组顺序即逐类提示顺序，与后端报错顺序一致） */
const PASSWORD_CLASSES: ReadonlyArray<{ label: string; re: RegExp }> = [
  { label: '大写字母', re: /[A-Z]/ },
  { label: '小写字母', re: /[a-z]/ },
  { label: '数字', re: /\d/ },
  { label: '特殊字符', re: /[!@#$%^&*(),.?":{}|<>]/ },
]

/**
 * 返回密码缺失的字符类别中文名列表；空列表表示四类齐备。
 * 长度合规不在本函数范围（由规则层 min/max 或整体正则把关）。
 */
export function missingPasswordClasses(password: string): string[] {
  return PASSWORD_CLASSES.filter(({ re }) => !re.test(password)).map(({ label }) => label)
}

/**
 * 把缺失类别列表渲染为逐类提示的统一句式（三入口文案一致性的单一出处）。
 *
 * 注册页保留逐类提示体验，但句子模板必须取自本函数，视图不得自行手拼；
 * 与整体式权威文案（PASSWORD_RULE_MESSAGE）配套，构成全站仅有的两种
 * 密码强度提示句式。
 *
 * Args:
 *     missingClasses: missingPasswordClasses 的返回值（缺失类别中文名列表）。
 *
 * Returns:
 *     「密码还需包含：A、B」式提示；空数组返回空串（四类齐备即通过，
 *     调用方不得展示任何提示）。
 */
export function missingClassesMessage(missingClasses: string[]): string {
  if (missingClasses.length === 0) return ''
  return `密码还需包含：${missingClasses.join('、')}`
}

/**
 * Element Plus 密码强度规则片段（整体正则型，长度与四类一次把关）。
 * 适用于管理端创建/重置密码、个人资料改密等单条规则即可的表单。
 */
export function newPasswordRule(): FormItemRule {
  return {
    pattern: PASSWORD_PATTERN,
    message: PASSWORD_RULE_MESSAGE,
    trigger: 'blur',
  }
}
