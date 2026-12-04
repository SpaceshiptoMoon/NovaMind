/**
 * 全局路由守卫
 *
 * 登录校验（无 token 重定向 /login）、页面标题、权限数据惰性预取。
 */
import type { Router } from 'vue-router'
import { ElMessage } from 'element-plus'
import { tokenManager } from '@/api'
import { usePermissionStore } from '@/stores/permission'
import { useUserStore } from '@/stores/user'

export function setupRouterGuards(router: Router) {
  router.beforeEach(async (to, _from) => {
    const title = to.meta.title
    document.title = title ? `${title} - NovaMind` : 'NovaMind'

    const token = tokenManager.getToken()
    const permStore = usePermissionStore()

    // 只要持有 token 就在路由进入前预加载权限，确保组件挂载前权限/角色状态就绪
    if (token && !permStore.loaded) {
      try {
        await permStore.fetchPermissions()
      } catch (error) {
        // 401（令牌确实失效，静默刷新已被拦截器重放过仍失败）才清认证态踢登录；
        // 网络抖动/5xx 保留登录态放行——权限未加载时组件级判据 fail-closed
        //（管理入口隐藏），页面数据仍可用，不能把可用性故障当认证失效
        const status = (error as { response?: { status?: number } }).response?.status
        if (status === 401) {
          useUserStore().clearAuth()
          return { path: '/login', query: { redirect: to.fullPath } }
        }
        ElMessage.warning('权限信息加载失败，部分管理功能可能暂时不可用')
      }
    }

    const requiresAuth = to.meta.requiresAuth !== false
    const requiresAdmin = to.meta.requiresAdmin === true

    if (!requiresAuth) {
      if (to.path === '/login' && token) {
        return { path: '/home' }
      }
      return true
    }

    if (!token) {
      return { path: '/login', query: { redirect: to.fullPath } }
    }

    if (requiresAdmin && !permStore.isAdmin) {
      return { path: '/403' }
    }

    const requiresPermission = to.meta.requiresPermission as string | string[] | undefined
    if (requiresPermission && !permStore.hasPermission(requiresPermission)) {
      return { path: '/403' }
    }

    return true
  })

  router.afterEach(() => {
    window.scrollTo(0, 0)
  })
}
