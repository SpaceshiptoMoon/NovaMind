/**
 * useSpaceAccess 门控决策单测：按钮渲染唯一依据的决策本体。
 *
 * 覆盖（对应权限重构验收 L5 GUI 层的逻辑等价验证）：
 * - EDITOR/ADMIN/VIEWER 的 canEdit/canManage 边界
 * - 非成员访客（access.is_member=false, role=null）不可写
 * - access 缺省（旧响应）时「读放行、写不放行」的不可知降级
 * - 平台管理员在前端短路为 ADMIN（与后端虚拟成员语义一致）
 */
import { describe, expect, it, beforeEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useSpaceStore } from '@/stores/space'
import { usePermissionStore } from '@/stores/permission'
import { useSpaceAccess } from '../useSpaceAccess'
import type { Space } from '@/api/types'

function spaceWithAccess(access: Space['access']): Space {
  return {
    id: 1,
    name: 'S',
    owner_id: 9,
    visibility: 2,
    config: null,
    status: 1,
    created_at: '2026-01-01T00:00:00',
    updated_at: null,
    access,
  }
}

describe('useSpaceAccess', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  function mountWith(space: Space | null, platformAdmin = false) {
    const spaceStore = useSpaceStore()
    spaceStore.currentSpace = space
    const permStore = usePermissionStore()
    if (platformAdmin) permStore.roleCode = 'admin'
    return useSpaceAccess()
  }

  it('EDITOR(1)：可编辑、不可管理', () => {
    const a = mountWith(spaceWithAccess({ can_read: true, is_member: true, effective_role: 1 }))
    expect(a.canRead.value).toBe(true)
    expect(a.isMember.value).toBe(true)
    expect(a.canEdit.value).toBe(true)
    expect(a.canManage.value).toBe(false)
  })

  it('ADMIN(2)：可编辑且可管理', () => {
    const a = mountWith(spaceWithAccess({ can_read: true, is_member: true, effective_role: 2 }))
    expect(a.canEdit.value).toBe(true)
    expect(a.canManage.value).toBe(true)
  })

  it('VIEWER(0)：只读（访客侧写按钮全隐藏的逻辑等价）', () => {
    const a = mountWith(spaceWithAccess({ can_read: true, is_member: true, effective_role: 0 }))
    expect(a.canRead.value).toBe(true)
    expect(a.canEdit.value).toBe(false)
    expect(a.canManage.value).toBe(false)
  })

  it('非成员访客（公开空间）：可读、不可写', () => {
    const a = mountWith(spaceWithAccess({ can_read: true, is_member: false, effective_role: null }))
    expect(a.canRead.value).toBe(true)
    expect(a.isMember.value).toBe(false)
    expect(a.canEdit.value).toBe(false)
    expect(a.canManage.value).toBe(false)
  })

  it('access 缺省（旧响应）：读放行、写不放行（不可知降级）', () => {
    const a = mountWith(spaceWithAccess(null))
    expect(a.canRead.value).toBe(true)
    expect(a.canEdit.value).toBe(false)
    expect(a.canManage.value).toBe(false)
  })

  it('平台管理员：前端短路为 ADMIN（与后端虚拟成员一致）', () => {
    const a = mountWith(spaceWithAccess({ can_read: true, is_member: false, effective_role: null }), true)
    expect(a.isMember.value).toBe(true)
    expect(a.effectiveRole.value).toBe(2)
    expect(a.canEdit.value).toBe(true)
    expect(a.canManage.value).toBe(true)
  })
})
