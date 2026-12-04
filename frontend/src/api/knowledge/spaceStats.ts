import { request } from '../index'
import type {
  KnowledgeGapStatsResponse,
  KbOpsOverview,
  KbOpsGapConvertResult,
  KbOpsGapReport,
  KbOpsSuggestionList,
  KbOpsSuggestionResolve,
  KbOpsDuplicates,
  KbOpsCitationStats,
  KbOpsContradictionScan,
  KbOpsEventList,
  KbOpsBadgeCounts,
  KbOpsHealthReport,
  KbOpsTrends,
  TodoIgnorePayload,
  TodoUnignorePayload,
  OpsTodoList,
  OpsOnboarding,
} from '../types'

/**
 * 空间统计 API
 *
 * 空间级运营看板：知识缺口统计 + kb-ops gap 报告。
 */
export const spaceStatsApi = {
  /** 知识缺口看板（KPI/趋势/零命中/低分明细/KB 聚合） */
  getKnowledgeGap(params?: {
    spaceId: number
    start?: string
    end?: string
    kb_id?: number
    low_score_threshold?: number
  }) {
    const { spaceId, ...query } = params || { spaceId: 0 }
    return request.get<KnowledgeGapStatsResponse>(`/spaces/${spaceId}/stats/knowledge-gap`, query)
  },

  /** kb-ops 知识缺口报告（归因分布 + 内容缺口清单，A2） */
  getGapReport(spaceId: number, params?: { start?: string; end?: string; gap_limit?: number }) {
    return request.get<KbOpsGapReport>(`/kb-ops/spaces/${spaceId}/gap-report`, params)
  },

  /** kb-ops 空间运营概览（生命周期计数+解析失败+待复审，工作台数据面） */
  getOpsOverview(spaceId: number) {
    return request.get<KbOpsOverview>(`/kb-ops/spaces/${spaceId}/overview`)
  },

  /** kb-ops gap 清单整体转测试用例（flywheel；testSetId 缺省则创建新集） */
  convertGapToTestSet(spaceId: number, kbId: number, testSetId?: number) {
    const query = testSetId ? `?kb_id=${kbId}&test_set_id=${testSetId}` : `?kb_id=${kbId}`
    return request.post<KbOpsGapConvertResult>(
      `/kb-ops/spaces/${spaceId}/gap-report/test-set${query}`,
    )
  },

  /** kb-ops 复审建议列表（open 状态，得分降序，B2/D） */
  getReviewSuggestions(spaceId: number, params?: { suggestion_type?: string }) {
    return request.get<KbOpsSuggestionList>(`/kb-ops/spaces/${spaceId}/review-suggestions`, params)
  },

  /** kb-ops 处置建议（accept: new_version 触发 supersede / contradiction 通知 owner；dismiss 忽略） */
  resolveSuggestion(spaceId: number, suggestionId: number, action: 'accepted' | 'dismissed') {
    return request.post<KbOpsSuggestionResolve>(
      `/kb-ops/spaces/${spaceId}/review-suggestions/${suggestionId}/resolve`,
      { action },
    )
  },

  /** kb-ops 重复文档分组（精确 hash + 同归一化名，D1） */
  getDuplicates(spaceId: number, params?: { kb_id?: number; limit?: number }) {
    return request.get<KbOpsDuplicates>(`/kb-ops/spaces/${spaceId}/duplicates`, params)
  },

  /** kb-ops 文档贡献统计（点击核验 + 支撑回答，D3） */
  getCitationStats(spaceId: number, params?: { limit?: number }) {
    return request.get<KbOpsCitationStats>(`/kb-ops/spaces/${spaceId}/citation-stats`, params)
  },

  /** kb-ops 触发矛盾检测（空间 admin，D2；LLM 成本操作） */
  runContradictionScan(spaceId: number, kbId: number) {
    return request.post<KbOpsContradictionScan>(
      `/kb-ops/spaces/${spaceId}/contradiction-scan?kb_id=${kbId}`,
    )
  },

  /** kb-ops 运营事件账本（只追加：检索/改写/引用点击/归因，created_at 倒序分页） */
  getEvents(
    spaceId: number,
    params?: { event_type?: string; start?: string; end?: string; limit?: number; offset?: number },
  ) {
    return request.get<KbOpsEventList>(`/kb-ops/spaces/${spaceId}/events`, params)
  },  /** 知识库健康报告：四维健康分+环比+本周战果（体检报告结论行） */
  getHealthReport(spaceId: number, params?: { days?: number }) {
    return request.get<KbOpsHealthReport>(`/kb-ops/spaces/${spaceId}/health-report`, params)
  },

  /** 运营趋势按日序列（检索量/零命中/引用点击） */
  getTrends(spaceId: number, params?: { days?: number }) {
    return request.get<KbOpsTrends>(`/kb-ops/spaces/${spaceId}/trends`, params)
  },

  /** 徽标轻量计数（待办四数单请求） */
  getBadgeCounts(spaceId: number) {
    return request.get<KbOpsBadgeCounts>(`/kb-ops/spaces/${spaceId}/badge-counts`)
  },

  /** 待办忽略留痕（状态表持久 + 账本双写，带原因） */
  recordTodoIgnored(spaceId: number, data: TodoIgnorePayload) {
    return request.post<{ recorded: boolean }>(`/kb-ops/spaces/${spaceId}/events/todo-ignored`, data)
  },

  /** 撤销待办忽略（删状态行，待办恢复可见） */
  unignoreTodo(spaceId: number, data: TodoUnignorePayload) {
    return request.post<{ restored: boolean }>(`/kb-ops/spaces/${spaceId}/todos/unignore`, data)
  },

  /** 统一待办列表（三源聚合+忽略过滤+影响度排序，收件箱一次取全） */
  getOpsTodos(spaceId: number) {
    return request.get<OpsTodoList>(`/kb-ops/spaces/${spaceId}/todos`)
  },

  /** 运营冷启动引导（检查清单 + 阶段判定） */
  getOnboarding(spaceId: number) {
    return request.get<OpsOnboarding>(`/kb-ops/spaces/${spaceId}/onboarding`)
  },

  /** 结果引用点击埋点（价值榜/点击榜燃料；随溯源跳转接入）。静默通道：旁路记账失败不弹错 */
  recordCitationClick(
    spaceId: number,
    data: { kb_id?: number | null; document_id?: number | null; chunk_id?: string | null; query?: string },
  ) {
    return request.postQuiet<{ recorded: boolean }>(
      `/kb-ops/spaces/${spaceId}/events/citation-click`,
      data,
    )
  },
}

/** 引用点击埋点入参（检索结果命中项的溯源字段子集） */
export type CitationClickSource = {
  kb_id: number
  document_id: number
  chunk_id?: string | null
}

/**
 * 引用点击静默上报：检索命中被点击（打开 wiki / 播放片段）时 fire-and-forget。
 * 失败吞掉不弹错（旁路记账语义），绝不阻塞用户的跳转/播放动作。
 */
export function trackCitationClick(
  spaceId: number,
  source: CitationClickSource,
  query: string,
): void {
  spaceStatsApi
    .recordCitationClick(spaceId, {
      kb_id: source.kb_id,
      document_id: source.document_id,
      chunk_id: source.chunk_id ?? null,
      query,
    })
    .catch(() => undefined)
}