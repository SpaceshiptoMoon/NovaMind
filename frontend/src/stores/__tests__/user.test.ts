import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const userApi = {
  login: vi.fn(),
  register: vi.fn(),
  logout: vi.fn(),
  getUser: vi.fn(),
  updateUser: vi.fn(),
}

const tokenManager = {
  getToken: vi.fn(),
  setToken: vi.fn(),
  getRefreshToken: vi.fn(),
  setRefreshToken: vi.fn(),
  clearToken: vi.fn(),
}

const permissionMocks = vi.hoisted(() => ({
  fetchPermissions: vi.fn(),
  clear: vi.fn(),
}))

vi.mock('@/api', () => ({
  tokenManager,
  TOKEN_SYNC_EVENT: 'novamind:token-sync',
  // 与真实实现同形状的信封错误码提取（store 按它识别强制改密 403）
  extractApiErrorCode: (error: unknown): string | null => {
    const err = error as { response?: { data?: { error?: { code?: string } } } }
    return err?.response?.data?.error?.code ?? null
  },
}))

vi.mock('@/api/user', () => ({
  userApi,
}))

vi.mock('@/stores/permission', () => ({
  usePermissionStore: () => ({
    isAdmin: false,
    fetchPermissions: permissionMocks.fetchPermissions,
    clear: permissionMocks.clear,
  }),
}))

function createJwt(payload: Record<string, unknown>) {
  const encoded = btoa(JSON.stringify(payload)).replace(/\+/g, '-').replace(/\//g, '_')
  return `header.${encoded}.signature`
}

async function loadStore() {
  vi.resetModules()
  return import('../user')
}

describe('useUserStore', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
  })

  it('sets tokens, fetches profile, and returns must_change_password flag', async () => {
    const token = createJwt({
      user_id: 7,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })
    const profile = {
      id: 7,
      username: 'nova',
      email: 'nova@example.com',
      phone: null,
      is_admin: true,
      status: 1,
      last_login_at: null,
      created_at: '2026-07-16T00:00:00Z',
      updated_at: null,
    }

    userApi.login.mockResolvedValue({
      access_token: token,
      refresh_token: 'refresh-token',
      token_type: 'bearer',
      expires_in: 3600,
      must_change_password: true,
    })
    userApi.getUser.mockResolvedValue(profile)
    tokenManager.getToken.mockReturnValue(token)

    const { useUserStore } = await loadStore()
    const store = useUserStore()
    const result = await store.login('nova', 'secret')

    expect(userApi.login).toHaveBeenCalledWith({
      username: 'nova',
      password: 'secret',
    })
    expect(tokenManager.setToken).toHaveBeenCalledWith(token)
    expect(tokenManager.setRefreshToken).toHaveBeenCalledWith('refresh-token')
    // 登录后初始化走静默通道（D-11：强制改密 403 不触发拦截器 toast/硬跳转）
    expect(userApi.getUser).toHaveBeenCalledWith(7, { quiet: true })
    expect(store.user).toEqual(profile)
    expect(localStorage.getItem('user')).toBe(JSON.stringify(profile))
    expect(result.must_change_password).toBe(true)
    expect(store.loading).toBe(false)
  })

  it('clears auth when fetching profile fails', async () => {
    const token = createJwt({
      user_id: 9,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })
    const error = new Error('profile failed')

    tokenManager.getToken.mockReturnValue(token)
    userApi.getUser.mockRejectedValue(error)

    const { useUserStore } = await loadStore()
    const store = useUserStore()

    await expect(store.fetchProfile()).rejects.toThrow('profile failed')
    expect(tokenManager.clearToken).toHaveBeenCalledTimes(1)
    expect(store.user).toBeNull()
    expect(localStorage.getItem('user')).toBeNull()
  })

  it('updates profile state and local cache', async () => {
    const token = createJwt({
      user_id: 11,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })
    const updated = {
      id: 11,
      username: 'updated',
      email: 'updated@example.com',
      phone: '18800000000',
      is_admin: false,
      status: 1,
      last_login_at: null,
      created_at: '2026-07-16T00:00:00Z',
      updated_at: '2026-07-16T01:00:00Z',
    }

    tokenManager.getToken.mockReturnValue(token)
    userApi.updateUser.mockResolvedValue(updated)

    const { useUserStore } = await loadStore()
    const store = useUserStore()
    const result = await store.updateProfile({ username: 'updated' })

    expect(userApi.updateUser).toHaveBeenCalledWith(11, { username: 'updated' })
    expect(result).toEqual(updated)
    expect(store.user).toEqual(updated)
    expect(localStorage.getItem('user')).toBe(JSON.stringify(updated))
  })

  it('clears expired token during init', async () => {
    const expiredToken = createJwt({
      user_id: 5,
      exp: Math.floor(Date.now() / 1000) - 60,
    })

    tokenManager.getToken.mockReturnValue(expiredToken)
    localStorage.setItem('user', JSON.stringify({ id: 5, username: 'stale' }))

    const { useUserStore } = await loadStore()
    const store = useUserStore()

    expect(tokenManager.clearToken).toHaveBeenCalledTimes(1)
    expect(store.user).toBeNull()
    expect(store.isLoggedIn).toBe(false)
    expect(localStorage.getItem('user')).toBeNull()
  })

  it('restores cached user for valid token and removes malformed cache', async () => {
    const token = createJwt({
      user_id: 3,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })
    const cachedUser = {
      id: 3,
      username: 'cached',
      email: 'cached@example.com',
      phone: null,
      is_admin: false,
      status: 1,
      last_login_at: null,
      created_at: '2026-07-16T00:00:00Z',
      updated_at: null,
    }

    tokenManager.getToken.mockReturnValue(token)
    localStorage.setItem('user', JSON.stringify(cachedUser))

    let userModule = await loadStore()
    let store = userModule.useUserStore()

    expect(store.user).toEqual(cachedUser)
    expect(store.isLoggedIn).toBe(true)

    vi.clearAllMocks()
    setActivePinia(createPinia())
    tokenManager.getToken.mockReturnValue(token)
    localStorage.setItem('user', '{broken')

    userModule = await loadStore()
    store = userModule.useUserStore()

    expect(store.user).toBeNull()
    expect(localStorage.getItem('user')).toBeNull()
  })

  it('clears auth on logout even when backend logout fails', async () => {
    const token = createJwt({
      user_id: 1,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })

    userApi.logout.mockRejectedValue(new Error('logout failed'))
    tokenManager.getToken.mockReturnValue(token)
    tokenManager.getRefreshToken.mockReturnValue('refresh-token')
    localStorage.setItem(
      'user',
      JSON.stringify({
        id: 1,
        username: 'nova',
        email: 'nova@example.com',
        phone: null,
        is_admin: false,
        status: 1,
        last_login_at: null,
        created_at: '2026-07-16T00:00:00Z',
        updated_at: null,
      }),
    )

    const { useUserStore } = await loadStore()
    const store = useUserStore()

    await expect(store.logout()).resolves.toBeUndefined()
    expect(userApi.logout).toHaveBeenCalledWith('refresh-token')
    expect(tokenManager.clearToken).toHaveBeenCalledTimes(1)
    expect(localStorage.getItem('user')).toBeNull()
    expect(store.user).toBeNull()
  })

  it('resets loading and does not persist auth when login fails', async () => {
    userApi.login.mockRejectedValue(new Error('login failed'))

    const { useUserStore } = await loadStore()
    const store = useUserStore()

    await expect(store.login('nova', 'wrong')).rejects.toThrow('login failed')
    expect(store.loading).toBe(false)
    expect(tokenManager.setToken).not.toHaveBeenCalled()
    expect(tokenManager.setRefreshToken).not.toHaveBeenCalled()
    expect(store.user).toBeNull()
    expect(localStorage.getItem('user')).toBeNull()
  })

  it('强制改密 403：登录仍成功且令牌不被清（D-11 弹回竞态根因）', async () => {
    const token = createJwt({
      user_id: 21,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })

    tokenManager.getToken.mockReturnValue(token)
    userApi.login.mockResolvedValue({
      access_token: token,
      refresh_token: 'refresh-token',
      token_type: 'bearer',
      expires_in: 3600,
      must_change_password: true,
    })
    // 资料端点（/users/{id} 非豁免）对强制改密用户一律 403 PASSWORD_CHANGE_REQUIRED
    userApi.getUser.mockRejectedValue({
      response: {
        status: 403,
        data: {
          error: {
            code: 'PASSWORD_CHANGE_REQUIRED',
            message: '密码已被重置，请先修改密码后再继续操作',
          },
        },
      },
    })
    permissionMocks.fetchPermissions.mockResolvedValue({
      permissions: [],
      role_code: 'user',
      disabled_apps: [],
    })

    const { useUserStore } = await loadStore()
    const store = useUserStore()
    const result = await store.login('nova', 'temp-password')

    // 会话建立：令牌持久化、登录成功返回 must_change_password 标记
    expect(tokenManager.setToken).toHaveBeenCalledWith(token)
    expect(tokenManager.setRefreshToken).toHaveBeenCalledWith('refresh-token')
    expect(result.must_change_password).toBe(true)
    // 关键不变量：强制改密 403 不触发清认证态——否则改密页守卫读不到 token 弹回 /login
    expect(tokenManager.clearToken).not.toHaveBeenCalled()
    expect(store.isLoggedIn).toBe(true)
    expect(localStorage.getItem('user')).toBeNull()
    // 资料改密前不可得（不缓存），权限端点豁免、照常拉取
    expect(store.user).toBeNull()
    expect(permissionMocks.fetchPermissions).toHaveBeenCalled()
    expect(store.loading).toBe(false)
  })

  it('强制改密用户的资料拉取走静默通道且不带认证态清除副作用', async () => {
    const token = createJwt({
      user_id: 23,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })
    tokenManager.getToken.mockReturnValue(token)
    userApi.getUser.mockRejectedValue({
      response: { status: 403, data: { error: { code: 'PASSWORD_CHANGE_REQUIRED' } } },
    })

    const { useUserStore } = await loadStore()
    const store = useUserStore()

    await expect(store.fetchProfile({ silent: true })).rejects.toBeTruthy()
    // 静默通道 + 强制改密 403：不清认证态（普通失败路径仍清，见上一用例）
    expect(userApi.getUser).toHaveBeenCalledWith(23, { quiet: true })
    expect(tokenManager.clearToken).not.toHaveBeenCalled()
    expect(store.user).toBeNull()
  })

  it('登录后非强制改密的资料失败仍清认证态并上抛（不误伤）', async () => {
    const token = createJwt({
      user_id: 22,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })

    tokenManager.getToken.mockReturnValue(token)
    userApi.login.mockResolvedValue({
      access_token: token,
      refresh_token: 'refresh-token',
      token_type: 'bearer',
      expires_in: 3600,
      must_change_password: false,
    })
    userApi.getUser.mockRejectedValue({
      response: {
        status: 500,
        data: { error: { code: 'INTERNAL_ERROR', message: '服务器内部错误' } },
      },
    })

    const { useUserStore } = await loadStore()
    const store = useUserStore()

    await expect(store.login('nova', 'secret')).rejects.toBeTruthy()
    expect(tokenManager.clearToken).toHaveBeenCalledTimes(1)
  })
})
