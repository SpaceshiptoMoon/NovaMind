/**
 * 当前用户在指定空间的成员角色获取（带会话级缓存）。
 *
 * 数据源 GET /spaces/{id}/members/me（role：0=查看者 1=编辑者 2=管理员）；
 * 非成员（如公开空间访客）与请求失败均为 null。运营区可见性等空间级
 * 角色门控消费 isSpaceAdmin；平台 admin 短路请叠加 permission store 的
 * isAdmin（本 composable 不感知平台角色）。
 */
import { computed, ref, watch, type Ref } from 'vue'
import { memberApi } from '@/api/member'
import { useUserStore } from '@/stores/user'

/**
 * 会话级缓存：同一用户同一空间多组件消费只请求一次（角色变更后刷新页面生效）。
 * 键带 userId——模块级缓存存活整个页面生命周期，登出换账号登录时若仍按
 * spaceId 取值，会把上一个用户的角色供给新用户（管理入口串号）。
 */
const roleCache = new Map<string, number | null>()

function cacheKey(userId: number | null, spaceId: number): string {
  return `${userId ?? 'anon'}:${spaceId}`
}

/** 清空指定用户（或全部）的角色缓存；登出/切换账号时调用 */
export function clearMySpaceRoleCache(userId?: number) {
  if (userId == null) {
    roleCache.clear()
    return
  }
  const prefix = `${userId}:`
  for (const key of roleCache.keys()) {
    if (key.startsWith(prefix)) roleCache.delete(key)
  }
}

export function useMySpaceRole(spaceId: Ref<number>) {
  const role = ref<number | null>(null)
  const loaded = ref(false)

  async function load(id: number) {
    if (!id) return
    const userStore = useUserStore()
    const key = cacheKey(userStore.user?.id ?? null, id)
    if (roleCache.has(key)) {
      role.value = roleCache.get(key) ?? null
      loaded.value = true
      return
    }
    try {
      const info = await memberApi.getMyMemberInfo(id)
      role.value = typeof info.role === 'number' ? info.role : null
    } catch {
      // 非成员 / 网络失败：null（不可见方向）
      role.value = null
    }
    roleCache.set(key, role.value)
    loaded.value = true
  }

  watch(spaceId, (id) => void load(id), { immediate: true })

  /** 是否空间管理员（role=2） */
  const isSpaceAdmin = computed(() => role.value !== null && role.value >= 2)

  return { role, isSpaceAdmin, loaded }
}
