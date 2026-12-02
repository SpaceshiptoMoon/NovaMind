/**
 * 全局类型出口
 *
 * API 契约类型统一经此 re-export（单一来源 src/api/types.ts）。
 */
/**
 * 全局类型定义
 */

// 重新导出 API 类型
export * from '../api/types'

// 路由元信息
declare module 'vue-router' {
  interface RouteMeta {
    requiresAuth?: boolean
    requiresAdmin?: boolean
    requiresPermission?: string | string[]
    layout?: 'auth' | 'main'
    title?: string
  }
}

// 通用 ID 类型
export type ID = number | string
