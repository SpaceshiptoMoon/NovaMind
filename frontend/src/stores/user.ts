/**
 * 用户认证与资料 store
 *
 * 管理登录/注册/登出、JWT 令牌生命周期（本地存储 + 响应式镜像 + 拦截器静默刷新
 * 同步）、用户资料缓存。isAdmin 委托 permission store（RBAC 单一事实源）。
 * 消费方：AppHeader、Login/RegisterView、路由守卫及几乎所有需要登录态的页面。
 */
import { ref, computed } from 'vue'
import { defineStore } from 'pinia'
import { extractApiErrorCode, tokenManager, TOKEN_SYNC_EVENT } from '@/api'
import { userApi } from '@/api/user'
import type { User, RegisterRequest } from '@/api/types'
import { usePermissionStore } from '@/stores/permission'
import { clearMySpaceRoleCache } from '@/composables/useMySpaceRole'

interface JwtPayload {
  user_id: number
  username: string
  email: string
  is_admin: boolean
  status: number
  exp: number
}

/** 解码 JWT payload（Base64URL，不验签——仅前端读声明用），失败返回 null */
function decodeJwt(token: string): JwtPayload | null {
  try {
    const parts = token.split('.')
    if (parts.length < 2 || !parts[1]) return null
    const payload = atob(parts[1].replace(/-/g, '+').replace(/_/g, '/'))
    return JSON.parse(payload)
  } catch {
    return null
  }
}

/** 令牌是否已过期（缺 exp 视为过期） */
function isTokenExpired(token: string): boolean {
  const payload = decodeJwt(token)
  if (!payload?.exp) return true
  return payload.exp * 1000 < Date.now()
}

/** 从当前 access token 解出 user_id（无有效令牌返回 null） */
function getUserIdFromToken(): number | null {
  const token = tokenManager.getToken()
  if (!token) return null
  const payload = decodeJwt(token)
  return payload?.user_id ?? null
}

export const useUserStore = defineStore('user', () => {
  const user = ref<User | null>(null)
  const loading = ref(false)
  // 响应式 token 镜像：setToken/clearToken 时同步更新，使 isLoggedIn 等派生
  // 状态在 token 变化时重新计算（此前 computed 直读 localStorage 无响应式依赖）
  const accessToken = ref<string | null>(tokenManager.getToken())

  /** 是否已登录 = 有令牌且未过期（令牌镜像驱动响应式） */
  const isLoggedIn = computed(() => {
    const token = accessToken.value
    return !!token && !isTokenExpired(token)
  })
  const isAdmin = computed(() => usePermissionStore().isAdmin)
  const username = computed(() => user.value?.username ?? '')

  /** 保存新令牌：写入响应式镜像 + 本地存储（refresh 可选） */
  function setToken(t: string, refresh?: string) {
    accessToken.value = t
    tokenManager.setToken(t)
    if (refresh) {
      tokenManager.setRefreshToken(refresh)
    }
  }

  /** 清除全部本地认证态（令牌、用户缓存、权限 store、空间角色缓存），登出/令牌失效时调用 */
  function clearAuth() {
    user.value = null
    accessToken.value = null
    tokenManager.clearToken()
    localStorage.removeItem('user')
    usePermissionStore().clear()
    // 空间角色缓存全量失效：模块级缓存存活整个页面生命周期，换账号登录
    // 复用会把上一个用户的空间角色供给新用户（管理入口串号）
    clearMySpaceRoleCache()
    // 通知 WS 订阅以 TOKEN_SYNC_EVENT 为拆卸信号：主动登出也必须派发，
    // 否则订阅只靠 AppHeader 的 isLoggedIn watch 拆（布局卸载时序即漏洞）
    window.dispatchEvent(new CustomEvent(TOKEN_SYNC_EVENT))
  }

  /** 登录：拿双令牌 → 拉用户资料 → 拉权限（RBAC 初始化） */
  async function login(uname: string, password: string) {
    loading.value = true
    try {
      const data = await userApi.login({ username: uname, password })
      // 令牌先同步持久化（响应式镜像 + localStorage），资料/权限初始化完成后
      // 本函数才 resolve——调用方随后 router.push 进守卫时令牌必已在位，
      // 不得在持久化完成前跳转（D-11：守卫读不到 token 即弹回 /login）
      setToken(data.access_token, data.refresh_token)
      await initPostLoginAuth()
      return data
    } finally {
      loading.value = false
    }
  }

  /** 注册即登录：与 login 相同的后续初始化链路 */
  async function register(payload: RegisterRequest) {
    loading.value = true
    try {
      const data = await userApi.register(payload)
      setToken(data.access_token, data.refresh_token)
      await initPostLoginAuth()
      return data
    } finally {
      loading.value = false
    }
  }

  /**
   * 登录/注册后初始化：拉取用户资料与权限快照。
   *
   * 强制改密用户（管理员重置过密码）在改密前访问非豁免端点一律 403
   * PASSWORD_CHANGE_REQUIRED（后端豁免仅 /users/me*、改密、登出），登录后的
   * 资料拉取必然失败——会话本身有效，按非致命处理：不清认证态、不上抛，
   * 仅跳过资料缓存。否则令牌在登录成功路径上被误清，调用方跳转改密页时
   * 守卫读不到 token 即弹回 /login（D-11 竞态根因）。静默通道同时规避
   * 拦截器对该 403 的整页硬跳转，把导航权留给调用方按 must_change_password 处理。
   */
  async function initPostLoginAuth() {
    const permStore = usePermissionStore()
    try {
      await fetchProfile({ silent: true })
    } catch (error) {
      if (extractApiErrorCode(error) !== 'PASSWORD_CHANGE_REQUIRED') throw error
    }
    // 权限端点（/users/me/permissions）在强制改密豁免清单内，照常拉取
    await permStore.fetchPermissions()
  }

  /**
   * 拉取当前用户资料并缓存到 localStorage。
   *
   * silent=true 走静默通道（不走拦截器 toast/硬跳转）；失败时清除认证态并上抛，
   * 唯独强制改密 403 例外——会话仍有效，不清认证态直接上抛，由调用方定夺。
   */
  async function fetchProfile(options?: { silent?: boolean }) {
    const userId = getUserIdFromToken()
    if (!userId) throw new Error('No valid token')

    try {
      const data = options?.silent
        ? await userApi.getUser(userId, { quiet: true })
        : await userApi.getUser(userId)
      user.value = data
      localStorage.setItem('user', JSON.stringify(data))
      return data
    } catch (error) {
      // 强制改密门禁 403：令牌有效，清认证态会让改密页守卫弹回登录（D-11）
      if (extractApiErrorCode(error) === 'PASSWORD_CHANGE_REQUIRED') throw error
      clearAuth()
      throw error
    }
  }

  async function updateProfile(data: Partial<User>) {
    const userId = getUserIdFromToken()
    if (!userId) throw new Error('No valid token')

    const result = await userApi.updateUser(userId, data)
    user.value = result
    localStorage.setItem('user', JSON.stringify(result))
    return result
  }

  /** 登出：调后端吊销刷新令牌（失败不阻断），最后总是清除本地认证态 */
  async function logout() {
    try {
      await userApi.logout(tokenManager.getRefreshToken() ?? undefined)
    } catch {
      // 即使接口失败也清除本地状态
    } finally {
      clearAuth()
    }
  }

  /** 应用启动时的状态恢复：过期令牌直接清认证态，否则从 localStorage 恢复用户资料 */
  function init() {
    const token = tokenManager.getToken()
    if (token && isTokenExpired(token)) {
      clearAuth()
      return
    }
    accessToken.value = token

    const userStr = localStorage.getItem('user')
    if (userStr) {
      try {
        user.value = JSON.parse(userStr)
      } catch {
        localStorage.removeItem('user')
      }
    }
  }

  // 拦截器静默刷新/清除 token 后，同步响应式镜像（每个 store 实例注册一次）。
  // 令牌被外部路径（拦截器 401 兜底/路由守卫）清除时，这里折叠补齐镜像外的
  // 清理（用户资料/权限 store），使「clearToken + 派发事件」即完整登出——
  // 任何单一实现都不再遗漏某一块会话态（历史三处清理口径不一的收敛点）
  if (typeof window !== 'undefined') {
    window.addEventListener(TOKEN_SYNC_EVENT, () => {
      accessToken.value = tokenManager.getToken()
      if (!accessToken.value) {
        user.value = null
        localStorage.removeItem('user')
        usePermissionStore().clear()
      }
    })
  }

  init()

  return {
    user,
    loading,
    isLoggedIn,
    isAdmin,
    username,
    login,
    register,
    fetchProfile,
    updateProfile,
    logout,
    clearAuth,
    init,
    getUserIdFromToken,
  }
})
