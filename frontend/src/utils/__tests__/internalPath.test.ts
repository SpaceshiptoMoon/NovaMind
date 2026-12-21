import { describe, expect, it } from 'vitest'

import { isSafeInternalPath } from '../internalPath'

describe('isSafeInternalPath', () => {
  it('accepts normal internal paths with query and hash', () => {
    expect(isSafeInternalPath('/home/spaces')).toBe(true)
    expect(isSafeInternalPath('/home/spaces?x=1')).toBe(true)
    expect(isSafeInternalPath('/home/spaces?redirect=/home/kb#a1')).toBe(true)
    expect(isSafeInternalPath('/')).toBe(true)
  })

  it('rejects protocol-relative URLs that would escape the site', () => {
    expect(isSafeInternalPath('//evil.example')).toBe(false)
    expect(isSafeInternalPath('//evil.example/path?x=1')).toBe(false)
  })

  it('rejects backslash form (WHATWG parses it like a slash)', () => {
    expect(isSafeInternalPath('/\\evil.example')).toBe(false)
    expect(isSafeInternalPath('\\evil.example')).toBe(false)
  })

  it('rejects absolute URLs and dangerous schemes', () => {
    expect(isSafeInternalPath('https://example.com/a')).toBe(false)
    expect(isSafeInternalPath('http://example.com')).toBe(false)
    expect(isSafeInternalPath('javascript:alert(1)')).toBe(false)
    expect(isSafeInternalPath('data:text/html,<script>alert(1)</script>')).toBe(false)
  })

  it('rejects non-string values', () => {
    expect(isSafeInternalPath(undefined)).toBe(false)
    expect(isSafeInternalPath(null)).toBe(false)
    expect(isSafeInternalPath(123)).toBe(false)
    expect(isSafeInternalPath({ path: '/home' })).toBe(false)
    expect(isSafeInternalPath(['/home'])).toBe(false)
  })

  it('acts as a type guard narrowing unknown to string', () => {
    const target: unknown = '/home/spaces'
    // 守卫失败直接抛错退出；expect 留在顶层避免 no-conditional-expect（oxlint 门禁）
    if (!isSafeInternalPath(target)) {
      throw new Error('safe path must guard as string')
    }
    // len 显式标注 number：仅在 unknown 收窄为 string 时通过编译，即编译期断言
    const len: number = target.length
    expect(len).toBeGreaterThan(0)
  })
})
