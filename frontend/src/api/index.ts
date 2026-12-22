/**
 * HTTP 客户端与流式请求基础设施
 *
 * 集中提供：axios 实例（自动附 Authorization、401 静默刷新重放）、
 * `request` 类型化请求方法、SSE/WS 流式工具。所有 api 模块经此发请求，
 * 禁止裸用 axios。
 */
import axios, { type AxiosInstance, type AxiosRequestConfig, type InternalAxiosRequestConfig } from 'axios'
import { ElMessage } from 'element-plus'

// 创建 Axios 实例
const instance: AxiosInstance = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || '/api/v1',
  timeout: 30000,
  headers: {
    'Content-Type': 'application/json',
  },
  transformRequest: [
    (data, headers) => {
      if (data instanceof FormData) {
        if (headers && typeof headers.setContentType === 'function') {
          headers.setContentType(false)
        } else if (headers && 'Content-Type' in headers) {
          delete headers['Content-Type']
        }
        return data
      }
      if (typeof data === 'object' && data !== null) {
        return JSON.stringify(data)
      }
      return data
    },
  ],
})

// Token 管理
const TOKEN_KEY = 'access_token'
const REFRESH_TOKEN_KEY = 'refresh_token'

// token 被拦截器刷新/清除时派发，供 store 同步响应式镜像
export const TOKEN_SYNC_EVENT = 'novamind:token-sync'

/** 派发令牌同步事件（localStorage 无响应性，store 监听此事件镜像状态） */
function emitTokenSync() {
  window.dispatchEvent(new CustomEvent(TOKEN_SYNC_EVENT))
}

/**
 * 强制登出的统一内核：清令牌与本地用户资料后派发同步事件。
 * 镜像、用户资料、权限 store 的折叠清理由 user store 的事件监听完成——
 * 认证失效的所有路径（拦截器 401 兜底、守卫）都必须走这里，不得各自手搓清理。
 */
function forceClearAuth() {
  tokenManager.clearToken()
  localStorage.removeItem('user')
  emitTokenSync()
}

/** 访问/刷新令牌的 localStorage 存取（无响应性，响应式镜像见 stores/user） */
export const tokenManager = {
  getToken: (): string | null => localStorage.getItem(TOKEN_KEY),
  setToken: (token: string): void => localStorage.setItem(TOKEN_KEY, token),
  getRefreshToken: (): string | null => localStorage.getItem(REFRESH_TOKEN_KEY),
  setRefreshToken: (token: string): void => localStorage.setItem(REFRESH_TOKEN_KEY, token),
  clearToken: (): void => {
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem(REFRESH_TOKEN_KEY)
  },
}

// Token 刷新状态管理（防止并发刷新）
let isRefreshing = false
let pendingRequests: ((token: string) => void)[] = []
let pendingRejectors: ((error: unknown) => void)[] = []

function onTokenRefreshed(token: string) {
  pendingRequests.forEach((cb) => cb(token))
  pendingRequests = []
  pendingRejectors = []
}

function onTokenRefreshFailed() {
  pendingRejectors.forEach((reject) => reject(new Error('登录状态已失效，请重新登录')))
  pendingRequests = []
  pendingRejectors = []
}

async function refreshTokenRequest(): Promise<string> {
  const refreshToken = tokenManager.getRefreshToken()
  if (!refreshToken) {
    throw new Error('No refresh token')
  }

  const baseURL = import.meta.env.VITE_API_BASE_URL || '/api/v1'
  const { data } = await axios.post(`${baseURL}/user/users/refresh`, {
    refresh_token: refreshToken,
  })

  const { access_token, refresh_token } = data
  tokenManager.setToken(access_token)
  if (refresh_token) {
    tokenManager.setRefreshToken(refresh_token)
  }
  emitTokenSync()
  return access_token
}

// 请求拦截器
instance.interceptors.request.use(
  (config: InternalAxiosRequestConfig) => {
    const token = tokenManager.getToken()
    if (token && config.headers) {
      config.headers.Authorization = `Bearer ${token}`
    }
    return config
  },
  (error) => Promise.reject(error),
)

// 认证失败响应不该触发静默刷新的端点（密码错误 ≠ token 过期）
const AUTH_ENDPOINTS = ['/users/login', '/users/register', '/users/refresh']

// 响应拦截器 — 后端直接返回数据，不包裹在 { code, data } 中
instance.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config
    const { response } = error
    const isAuthEndpoint = AUTH_ENDPOINTS.some((ep) => (originalRequest?.url || '').includes(ep))

    // 401 且非认证端点且有 refresh_token → 尝试静默刷新
    if (response?.status === 401 && !originalRequest._retry && !isAuthEndpoint) {
      const refreshToken = tokenManager.getRefreshToken()
      if (!refreshToken) {
        forceClearAuth()
        redirectToLogin()
        return Promise.reject(error)
      }

      if (isRefreshing) {
        // 其他请求排队等待刷新完成
        return new Promise((resolve, reject) => {
          pendingRequests.push((token: string) => {
            originalRequest.headers.Authorization = `Bearer ${token}`
            resolve(instance(originalRequest))
          })
          // 刷新失败时释放排队请求，避免 Promise 永久挂起
          pendingRejectors.push(reject)
        })
      }

      originalRequest._retry = true
      isRefreshing = true

      try {
        const newToken = await refreshTokenRequest()
        onTokenRefreshed(newToken)
        originalRequest.headers.Authorization = `Bearer ${newToken}`
        return instance(originalRequest)
      } catch (refreshError) {
        forceClearAuth()
        // 释放排队请求（若不释放，这些 Promise 永远 pending）
        onTokenRefreshFailed()
        redirectToLogin()
        return Promise.reject(refreshError)
      } finally {
        isRefreshing = false
      }
    }

    // 统一错误提示与强制改密跳转共用的静默标记：_silent 旁路请求自管反馈与导航
    const isSilent = (originalRequest as (InternalAxiosRequestConfig & { _silent?: boolean }) | undefined)
      ?._silent

    // 强制改密：跳转改密页（后端 PASSWORD_CHANGE_REQUIRED，403）
    const errorCode = extractApiErrorCode(error)
    if (errorCode === 'PASSWORD_CHANGE_REQUIRED') {
      // _silent 请求由调用方自管导航（登录后初始化——LoginView 按
      // must_change_password 自己 SPA 跳转改密页），拦截器不得硬跳转抢导航权，
      // 否则整页刷新与 SPA push 竞态、且打断登录流程的既定落地页
      if (!isSilent && window.location.pathname !== '/home/change-password') {
        window.location.href = '/home/change-password?forced=1'
      }
      return Promise.reject(error)
    }

    // 统一错误提示（排除 401，上面已处理；_silent 旁路请求自管反馈，如埋点）
    if (isSilent) {
      return Promise.reject(error)
    }
    // 403 全局静默：权限域问题由页面门控/禁用态兜底表达（安全规则：无权限的
    // 操作入口本就不应出现在 UI 上）。放开弹窗会造成并发权限探测刷屏
    // （2026-12 运营收件箱：非成员直访一次弹 5 条相同 403）。
    // 需要用户感知失败的动作（处置/保存等）在各自 catch 里已自行提示。
    if (response && response.status !== 401 && response.status !== 403) {
      ElMessage.error(extractApiMessage(error) || getDefaultMessage(response.status))
    } else if (!response) {
      // 网络层失败（断网/超时/DNS/连接拒绝）：无 response 对象，此前静默吞掉，
      // 用户在 UI 上看到的是"点了保存没反应"（评审 P1：保存失败零反馈）
      ElMessage.error('网络异常，请检查连接后重试')
    }

    return Promise.reject(error)
  },
)

function redirectToLogin() {
  if (window.location.pathname !== '/login') {
    window.location.href = '/login'
  }
}

/**
 * 从 axios 错误提取后端业务消息（details 优先，兜底 message 字段）。
 * 拦截器统一弹错与视图层需要「按错误内容分支」时（如最后一名管理员级联确认）
 * 共用此提取，全站只此一处错误形状知识。
 */
export function extractApiMessage(error: unknown): string | null {
  const err = error as {
    response?: {
      data?: {
        error?: { message?: string; details?: unknown }
        message?: string
      }
    }
  }
  const data = err.response?.data
  const rawDetails = data?.error?.details
  const detailsMessage = Array.isArray(rawDetails)
    ? (rawDetails as { message?: string }[])
        .map((d) => d?.message)
        .filter(Boolean)
        .join('；')
    : ''
  return detailsMessage || data?.error?.message || data?.message || null
}

/**
 * 从 axios 错误提取后端业务错误码（信封 error.code），无则返回 null。
 * 与 extractApiMessage 同源的错误形状知识：拦截器强制改密分支与
 * 视图/store 按 code 分支（如强制改密 403 的非致命处理）共用。
 */
export function extractApiErrorCode(error: unknown): string | null {
  const err = error as { response?: { data?: { error?: { code?: string } } } }
  return err.response?.data?.error?.code ?? null
}

function getDefaultMessage(status: number): string {
  const map: Record<number, string> = {
    400: '请求参数错误',
    403: '没有权限执行此操作',
    404: '请求的资源不存在',
    409: '资源冲突',
    422: '参数验证失败',
    500: '服务器内部错误',
  }
  return map[status] || '请求失败'
}

/**
 * 流式计算文件 sha256（hex）：File.slice 逐块读，内存峰值与文件大小解耦。
 *
 * Web Crypto 无增量摘要 API——单块 4MB 收集后一次 digest；大文件把全部块的
 * ArrayBuffer 拼进一个 Uint8Array 再喂（File.slice 是引用，物化发生在
 * arrayBuffer() 调用时，浏览器内部按块搬运）。分片上传的完整性凭证，
 * complete 时与后端重组文件的 sha256 比对。
 */
async function sha256File(file: File | Blob): Promise<string> {
  const BLOCK = 4 * 1024 * 1024
  const parts: Blob[] = []
  for (let offset = 0; offset < file.size; offset += BLOCK) {
    parts.push(file.slice(offset, offset + BLOCK))
  }
  let input: ArrayBuffer
  if (parts.length === 1 && parts[0]) {
    input = await parts[0].arrayBuffer()
  } else {
    const total = new Uint8Array(file.size)
    let pos = 0
    for (const p of parts) {
      total.set(new Uint8Array(await p.arrayBuffer()), pos)
      pos += p.size
    }
    input = total.buffer
  }
  const digest = await crypto.subtle.digest('SHA-256', input)
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('')
}

// 导出请求方法 — 响应直接返回 data，不需要 .data.data
/**
 * 类型化请求方法集：泛型直接落到响应体，错误统一 toast + reject
 *
 * 401 时自动用 refresh token 静默续期并重放原请求（并发请求共享一次刷新）；
 * `upload` 走 XHR 以支持上传进度回调。
 */
export const request = {
  get<T>(url: string, params?: Record<string, unknown>): Promise<T> {
    return instance.get<T>(url, { params }).then((r) => r.data)
  },

  /** 静默 GET：失败不走拦截器统一 toast（预期失败的业务探测，调用方 catch 兜底） */
  getQuiet<T>(url: string, params?: Record<string, unknown>): Promise<T> {
    return instance
      .get<T>(url, { params, _silent: true } as AxiosRequestConfig)
      .then((r) => r.data)
  },

  post<T>(url: string, data?: unknown, timeout?: number): Promise<T> {
    return instance.post<T>(url, data, timeout ? { timeout } : undefined).then((r) => r.data)
  },

  /** 静默 POST：失败不走拦截器统一 toast（埋点等旁路记账调用，调用方自行 .catch 吞掉） */
  postQuiet<T>(url: string, data?: unknown): Promise<T> {
    return instance
      .post<T>(url, data, { _silent: true } as AxiosRequestConfig)
      .then((r) => r.data)
  },

  put<T>(url: string, data?: unknown): Promise<T> {
    return instance.put<T>(url, data).then((r) => r.data)
  },

  patch<T>(url: string, data?: unknown): Promise<T> {
    return instance.patch<T>(url, data).then((r) => r.data)
  },

  delete<T>(url: string, params?: Record<string, unknown>): Promise<T> {
    return instance.delete<T>(url, { params }).then((r) => r.data)
  },

  // 文件上传（支持单文件和多文件）
  upload<T>(url: string, file: File | File[], onProgress?: (percent: number) => void): Promise<T> {
    const formData = new FormData()
    if (Array.isArray(file)) {
      file.forEach((f) => formData.append('files', f))
    } else {
      formData.append('files', file)
    }
    const baseURL = import.meta.env.VITE_API_BASE_URL || '/api/v1'
    const token = tokenManager.getToken()

    return new Promise<T>((resolve, reject) => {
      const xhr = new XMLHttpRequest()
      xhr.open('POST', `${baseURL}${url}`, true)

      if (token) {
        xhr.setRequestHeader('Authorization', `Bearer ${token}`)
      }

      xhr.responseType = 'text'
      // 大视频（2GB 级）上传远超 axios 默认 30s；无超时会让网络中断的请求
      // 永久挂起在 UI「上传中」。按 2GB/1MBps 的保守带宽给 2h 硬顶。
      xhr.timeout = 2 * 60 * 60 * 1000
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable && onProgress) {
          onProgress(Math.round((e.loaded * 100) / e.total))
        }
      }

      xhr.onload = () => {
        const responseText = xhr.responseText || ''
        const contentType = xhr.getResponseHeader('content-type') || ''
        const isJson = contentType.includes('application/json')
        // JSON 头但响应体非法 JSON 时兜底为原文——JSON.parse 裸调抛错会让
        // Promise 永不 settle，上传按钮永久转圈（对齐 uploadChunked 的兜底语义）
        let payload: unknown
        try {
          payload = isJson && responseText ? JSON.parse(responseText) : responseText
        } catch {
          // 置 responseText 而非 null——置 null 会让 2xx+非法 JSON resolve null；
          // 字符串在非 2xx 分支取 .error 得 undefined → 落默认文案，2xx 按原文 resolve，两头语义都对
          payload = responseText
        }

        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(payload as T)
          return
        }

        // payload 已收窄为 unknown：错误体文案只认这三种形态，其余（含字符串原文）落默认文案
        const errPayload = payload as {
          error?: { message?: string }
          message?: string
          detail?: string
        }
        const message =
          errPayload?.error?.message ||
          errPayload?.message ||
          errPayload?.detail ||
          getDefaultMessage(xhr.status)
        ElMessage.error(message)
        reject(new Error(message))
      }

      xhr.onerror = () => {
        const message = '上传请求失败'
        ElMessage.error(message)
        reject(new Error(message))
      }

      xhr.ontimeout = () => {
        const message = '上传超时，请检查网络后重试'
        ElMessage.error(message)
        reject(new Error(message))
      }

      xhr.send(formData)
    })
  },

  /**
   * 分片上传（大文件）：init → 逐片 PUT（固定 offset，乱序/重试安全）→ complete。
   *
   * 单片 XHR timeout 120s + 失败重试 2 次（指数退避 1s/2s）；进度按已确认字节
   * 聚合计算（重试片不虚增进度）。整文件 sha256 由本函数流式计算（File.slice
   * 逐块读，内存峰值与文件大小解耦），与 complete 申报值比对不符后端拒入。
   *
   * @param urls 四端点路径构造器（调用方注入，本函数不耦合具体路由前缀）
   * @param file 待上传文件
   * @param options chunkSize 分片大小（默认 16MB）；onProgress 聚合进度回调
   */
  async uploadChunked<T>(
    urls: {
      init: string
      chunk: (uploadId: string, index: number) => string
      complete: (uploadId: string) => string
      abort: (uploadId: string) => string
    },
    file: File,
    options?: { chunkSize?: number; onProgress?: (percent: number) => void },
  ): Promise<T> {
    const chunkSize = options?.chunkSize ?? 16 * 1024 * 1024
    const onProgress = options?.onProgress
    const baseURL = import.meta.env.VITE_API_BASE_URL || '/api/v1'
    const token = tokenManager.getToken()

    const fileSha256 = await sha256File(file)
    const totalChunks = Math.max(1, Math.ceil(file.size / chunkSize))

    const initRes = await instance.post<{
      upload_id: string
      chunk_size_hint: number
    }>(urls.init, {
      filename: file.name,
      total_size: file.size,
      total_chunks: totalChunks,
      file_sha256: fileSha256,
    })
    const uploadId = initRes.data.upload_id
    const serverHint = initRes.data.chunk_size_hint
    // 服务端步长与本端不一致时以服务端固定 offset 布局为准（同一布局才能拼回）
    const effectiveChunkSize = serverHint > 0 ? serverHint : chunkSize
    const effectiveTotalChunks = Math.max(1, Math.ceil(file.size / effectiveChunkSize))

    let confirmedBytes = 0
    const reportProgress = () => {
      if (onProgress) {
        onProgress(Math.round((confirmedBytes / file.size) * 100))
      }
    }

    const putOneChunk = async (index: number): Promise<void> => {
      const start = index * effectiveChunkSize
      const blob = file.slice(start, Math.min(start + effectiveChunkSize, file.size))
      const bytes = blob.size

      let lastError: Error | null = null
      for (let attempt = 0; attempt <= 2; attempt++) {
        if (attempt > 0) {
          await new Promise((r) => setTimeout(r, 1000 * attempt))
        }
        try {
          await new Promise<void>((resolve, reject) => {
            const xhr = new XMLHttpRequest()
            xhr.open('PUT', `${baseURL}${urls.chunk(uploadId, index)}`, true)
            if (token) {
              xhr.setRequestHeader('Authorization', `Bearer ${token}`)
            }
            xhr.responseType = 'text'
            xhr.timeout = 120 * 1000
            xhr.onload = () => {
              if (xhr.status >= 200 && xhr.status < 300) {
                confirmedBytes += bytes
                reportProgress()
                resolve()
                return
              }
              const contentType = xhr.getResponseHeader('content-type') || ''
              let message = getDefaultMessage(xhr.status)
              try {
                const payload = contentType.includes('application/json') && xhr.responseText
                  ? JSON.parse(xhr.responseText)
                  : null
                message = payload?.error?.message || payload?.message || payload?.detail || message
              } catch {
                /* 保留默认消息 */
              }
              reject(new Error(message))
            }
            xhr.onerror = () => reject(new Error('分片上传请求失败'))
            xhr.ontimeout = () => reject(new Error('分片上传超时'))
            xhr.send(blob)
          })
          return
        } catch (err) {
          lastError = err instanceof Error ? err : new Error(String(err))
        }
      }
      throw lastError ?? new Error('分片上传失败')
    }

    try {
      for (let i = 0; i < effectiveTotalChunks; i++) {
        await putOneChunk(i)
      }
      const completeRes = await instance.post<T>(urls.complete(uploadId), {
        file_sha256: fileSha256,
      })
      onProgress?.(100)
      return completeRes.data
    } catch (err) {
      // 失败即取消会话（best-effort；后端 TTL/cron 也会兜底清理）
      instance.post(urls.abort(uploadId), {}).catch(() => undefined)
      const message = err instanceof Error ? err.message : '分片上传失败'
      ElMessage.error(message)
      throw err
    }
  },

  // 文件下载（返回 blob）
  download(url: string): Promise<Blob> {
    return instance.get(url, { responseType: 'blob' }).then((r) => r.data)
  },
}

// WS URL 拼接：http(s):// → ws(s)://；相对路径（如 /api/v1）用当前页协议+host
// 拼绝对 WS URL：http(s)→ws(s)，相对路径用当前页协议+host。通知常驻订阅共用。
export function createWsUrl(url: string): string {
  const apiBase = import.meta.env.VITE_API_BASE_URL || '/api/v1'
  const wsBase = apiBase.replace(/^http:/, 'ws:').replace(/^https:/, 'wss:')
  if (/^wss?:\/\//.test(wsBase)) {
    return wsBase + url
  }
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}${wsBase}${url}`
}

export { instance }
export default instance
