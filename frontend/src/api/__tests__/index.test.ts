/* eslint-disable @typescript-eslint/no-explicit-any -- 测试 mock 拦截器回调类型简化用 any */
import { beforeEach, describe, expect, it, vi } from 'vitest'

const requestUse = vi.fn()
const responseUse = vi.fn()
const axiosCreate = vi.fn()
const axiosPost = vi.fn()
const instanceGet = vi.fn()
const instancePost = vi.fn()
const instancePut = vi.fn()
const instancePatch = vi.fn()
const instanceDelete = vi.fn()
const instanceCall = vi.fn()
const elMessageError = vi.fn()

let requestSuccessHandler: ((config: any) => any) | undefined
let responseErrorHandler: ((error: any) => Promise<unknown>) | undefined
let locationState: { pathname: string; href: string }

const mockInstance = Object.assign(instanceCall, {
  interceptors: {
    request: {
      use: (success: (config: any) => any) => {
        requestSuccessHandler = success
        requestUse(success)
      },
    },
    response: {
      use: (_success: unknown, error: (error: any) => Promise<unknown>) => {
        responseErrorHandler = error
        responseUse(error)
      },
    },
  },
  get: instanceGet,
  post: instancePost,
  put: instancePut,
  patch: instancePatch,
  delete: instanceDelete,
})

vi.mock('axios', () => {
  const axios = {
    create: axiosCreate,
    post: axiosPost,
  }
  return {
    default: axios,
    __esModule: true,
  }
})

vi.mock('element-plus', () => ({
  ElMessage: {
    error: elMessageError,
  },
}))

async function loadApiModule() {
  vi.resetModules()
  return import('../index')
}

describe('api/index', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    requestSuccessHandler = undefined
    responseErrorHandler = undefined
    locationState = { pathname: '/home', href: '/home' }

    axiosCreate.mockReturnValue(mockInstance)
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: locationState,
    })
  })

  it('manages tokens in localStorage', async () => {
    const { tokenManager } = await loadApiModule()

    tokenManager.setToken('access')
    tokenManager.setRefreshToken('refresh')

    expect(tokenManager.getToken()).toBe('access')
    expect(tokenManager.getRefreshToken()).toBe('refresh')

    tokenManager.clearToken()

    expect(tokenManager.getToken()).toBeNull()
    expect(tokenManager.getRefreshToken()).toBeNull()
  })

  it('adds Authorization header to outgoing requests when token exists', async () => {
    localStorage.setItem('access_token', 'token-123')
    await loadApiModule()

    const config = requestSuccessHandler?.({ headers: {} })

    expect(config.headers.Authorization).toBe('Bearer token-123')
  })

  it('clears auth and redirects to login on 401 without refresh token', async () => {
    const { tokenManager } = await loadApiModule()
    tokenManager.setToken('access-only')

    const error = {
      config: { headers: {} },
      response: { status: 401 },
    }

    await expect(responseErrorHandler?.(error)).rejects.toBe(error)
    expect(tokenManager.getToken()).toBeNull()
    expect(tokenManager.getRefreshToken()).toBeNull()
    expect(window.location.href).toBe('/login')
  })

  it('refreshes token and retries the original request on 401', async () => {
    vi.stubEnv('VITE_API_BASE_URL', '/api/v1')
    const { tokenManager } = await loadApiModule()
    tokenManager.setToken('expired-access')
    tokenManager.setRefreshToken('refresh-123')

    axiosPost.mockResolvedValue({
      data: {
        access_token: 'new-access',
        refresh_token: 'new-refresh',
      },
    })
    instanceCall.mockResolvedValue({ data: { ok: true } })

    const originalRequest = {
      headers: {} as Record<string, unknown>,
      _retry: false,
      url: '/secure',
    }
    const error = {
      config: originalRequest,
      response: { status: 401 },
    }

    const result = await responseErrorHandler?.(error)

    expect(axiosPost).toHaveBeenCalledWith('/api/v1/user/users/refresh', {
      refresh_token: 'refresh-123',
    })
    expect(tokenManager.getToken()).toBe('new-access')
    expect(tokenManager.getRefreshToken()).toBe('new-refresh')
    expect(originalRequest.headers.Authorization).toBe('Bearer new-access')
    expect(instanceCall).toHaveBeenCalledWith(originalRequest)
    expect(result).toEqual({ data: { ok: true } })
  })

  it('queues concurrent 401 requests behind a single refresh request', async () => {
    const { tokenManager } = await loadApiModule()
    tokenManager.setToken('expired-access')
    tokenManager.setRefreshToken('refresh-123')

    let resolveRefresh: ((value: unknown) => void) | undefined
    axiosPost.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveRefresh = resolve
        }),
    )
    instanceCall.mockResolvedValue({ data: { ok: true } })

    const firstRequest = { headers: {} as Record<string, unknown>, _retry: false, url: '/secure/1' }
    const secondRequest = {
      headers: {} as Record<string, unknown>,
      _retry: false,
      url: '/secure/2',
    }

    const firstPromise = responseErrorHandler?.({
      config: firstRequest,
      response: { status: 401 },
    })
    const secondPromise = responseErrorHandler?.({
      config: secondRequest,
      response: { status: 401 },
    })

    expect(axiosPost).toHaveBeenCalledTimes(1)

    resolveRefresh?.({
      data: {
        access_token: 'shared-access',
        refresh_token: 'shared-refresh',
      },
    })

    const [firstResult, secondResult] = await Promise.all([firstPromise, secondPromise])

    expect(tokenManager.getToken()).toBe('shared-access')
    expect(tokenManager.getRefreshToken()).toBe('shared-refresh')
    expect(firstRequest.headers.Authorization).toBe('Bearer shared-access')
    expect(secondRequest.headers.Authorization).toBe('Bearer shared-access')
    expect(instanceCall).toHaveBeenCalledTimes(2)
    expect(firstResult).toEqual({ data: { ok: true } })
    expect(secondResult).toEqual({ data: { ok: true } })
  })

  it('clears auth and redirects when token refresh fails', async () => {
    const { tokenManager } = await loadApiModule()
    tokenManager.setToken('expired-access')
    tokenManager.setRefreshToken('refresh-123')
    axiosPost.mockRejectedValue(new Error('refresh failed'))

    const error = {
      config: { headers: {}, _retry: false },
      response: { status: 401 },
    }

    // 953872a：刷新失败后 reject 的是 refreshError（真实失败原因），
    // 而非原请求 error——调用方能感知刷新失败的根因
    await expect(responseErrorHandler?.(error)).rejects.toThrow('refresh failed')
    expect(tokenManager.getToken()).toBeNull()
    expect(tokenManager.getRefreshToken()).toBeNull()
    expect(window.location.href).toBe('/login')
  })

  it('shows backend error messages for non-401 non-403 failures', async () => {
    await loadApiModule()

    const error = {
      config: { headers: {} },
      response: {
        status: 400,
        data: {
          error: { message: 'bad request detail' },
        },
      },
    }

    await expect(responseErrorHandler?.(error)).rejects.toBe(error)
    expect(elMessageError).toHaveBeenCalledWith('bad request detail')
  })

  it('mutes 403 globally (权限域问题由页面门控兜底，并发权限探测不刷屏)', async () => {
    await loadApiModule()

    const error = {
      config: { headers: {} },
      response: {
        status: 403,
        data: {
          error: { message: 'forbidden' },
        },
      },
    }

    await expect(responseErrorHandler?.(error)).rejects.toBe(error)
    expect(elMessageError).not.toHaveBeenCalled()
  })

  it('强制改密 403 硬跳转改密页（普通请求，导航权归拦截器）', async () => {
    await loadApiModule()

    const error = {
      config: { headers: {} },
      response: {
        status: 403,
        data: { error: { code: 'PASSWORD_CHANGE_REQUIRED', message: '密码已被重置' } },
      },
    }

    await expect(responseErrorHandler?.(error)).rejects.toBe(error)
    expect(window.location.href).toBe('/home/change-password?forced=1')
    expect(elMessageError).not.toHaveBeenCalled()
  })

  it('强制改密 403 对 _silent 请求不硬跳转（D-11：导航权留给调用方 SPA 跳转）', async () => {
    await loadApiModule()

    const error = {
      config: { headers: {}, _silent: true },
      response: {
        status: 403,
        data: { error: { code: 'PASSWORD_CHANGE_REQUIRED', message: '密码已被重置' } },
      },
    }

    await expect(responseErrorHandler?.(error)).rejects.toBe(error)
    expect(window.location.href).toBe('/home')
  })

  describe('request.upload JSON.parse fallback (FakeXhr)', () => {
    /** 记录 send() 时预置的响应形态，onload 由 send 同步触发 */
    class FakeXhr {
      static response: {
        status: number
        responseText: string
        headers?: Record<string, string>
      } | null = null
      status = 0
      responseText = ''
      responseType = ''
      timeout = 0
      upload: Record<string, unknown> = {}
      responseHeaders: Record<string, string> = {}
      onload: (() => void) | null = null
      onerror: (() => void) | null = null
      ontimeout: (() => void) | null = null
      open(): void {}
      setRequestHeader(): void {}
      getResponseHeader(name: string): string | null {
        return this.responseHeaders[name.toLowerCase()] ?? null
      }
      send(): void {
        this.status = FakeXhr.response?.status ?? 0
        this.responseText = FakeXhr.response?.responseText ?? ''
        this.responseHeaders = { ...FakeXhr.response?.headers }
        this.onload?.()
      }
    }

    it('rejects with default message (settles, never hangs) when 500 body is non-JSON despite JSON header', async () => {
      FakeXhr.response = {
        status: 500,
        responseText: '<html>Bad Gateway</html>',
        headers: { 'content-type': 'application/json' },
      }
      vi.stubGlobal('XMLHttpRequest', FakeXhr)
      const { request } = await loadApiModule()
      const file = new File(['hello'], 'a.txt', { type: 'text/plain' })

      // JSON.parse 裸调会抛错使 Promise 永不 settle；修复后必须以默认文案 reject
      await expect(request.upload('/documents/upload', file)).rejects.toThrow('服务器内部错误')
      expect(elMessageError).toHaveBeenCalledWith('服务器内部错误')
      vi.unstubAllGlobals()
    })

    it('resolves raw text when 200 body is illegal JSON despite JSON header', async () => {
      FakeXhr.response = {
        status: 200,
        responseText: '{"broken',
        headers: { 'content-type': 'application/json' },
      }
      vi.stubGlobal('XMLHttpRequest', FakeXhr)
      const { request } = await loadApiModule()
      const file = new File(['hello'], 'a.txt', { type: 'text/plain' })

      // 2xx + 非法 JSON：按原文 resolve（不是 null、不悬挂）
      const result = await request.upload<string>('/documents/upload', file)
      expect(result).toBe('{"broken')
      vi.unstubAllGlobals()
    })
  })

})
