/**
 * 站内路径守卫（redirect 等外部输入落地为导航目标前的唯一校验出口）
 *
 * 只放行"以单个 / 开头的相对路径"：协议相对 URL（`//host`）会被 location.replace
 * 解析为外站跳转，`\` 在 WHATWG URL 解析中与 `/` 等价（`/\host` 同样外跳），
 * 绝对 URL（https://、javascript: 等）不以 / 开头天然被拒。
 */

/** 判定 target 是否为可安全用于站内导航/整页替换的相对路径 */
export function isSafeInternalPath(target: unknown): target is string {
  return typeof target === 'string' && /^\/(?!\/)/.test(target) && !target.includes('\\')
}
