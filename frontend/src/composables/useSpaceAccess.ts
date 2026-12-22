/**
 * 当前用户对当前空间的访问上下文（UI=API 同源的唯一渲染依据）。
 *
 * 数据源：GET /spaces/{id} 响应中的 access 字段（后端 resolve_space_access
 * 判定结果：成员 ∨ 平台管理员 ∨ TEAM/PUBLIC 可见性）。平台管理员在前端
 * 短路为可管理（与后端虚拟 ADMIN 成员语义一致）；currentSpace 未加载或
 * access 缺省（旧响应）时按「不可知 → 不放行写操作」降级，读操作放行
 * （能进入页面即意味着后端读闸门已放行）。
 */
import { computed } from 'vue'
import { useSpaceStore } from '@/stores/space'
import { usePermissionStore } from '@/stores/permission'

export function useSpaceAccess() {
  const spaceStore = useSpaceStore()
  const permStore = usePermissionStore()

  const access = computed(() => spaceStore.currentSpace?.access ?? null)

  /** 是否可读空间内容（页面可达即真；字段缺省时按真处理避免误锁读面） */
  const canRead = computed(() => access.value?.can_read ?? true)

  /** 是否空间 ACTIVE 成员（平台管理员视同成员） */
  const isMember = computed(() => {
    if (permStore.isAdmin) return true
    return access.value?.is_member ?? false
  })

  /** 生效空间角色：0-查看者 1-编辑者 2-管理员；非成员为 null */
  const effectiveRole = computed<number | null>(() => {
    if (permStore.isAdmin) return 2
    return access.value?.effective_role ?? null
  })

  /** 编辑者及以上：上传/建库/改配置/Wiki 写等一切写操作门槛 */
  const canEdit = computed(() => (effectiveRole.value ?? -1) >= 1)

  /** 空间管理员：空间设置/成员管理/autofix 等管理门槛 */
  const canManage = computed(() => (effectiveRole.value ?? -1) >= 2)

  return { access, canRead, isMember, effectiveRole, canEdit, canManage }
}
