import { request, instance } from '../index'
import type {
  DocumentListResponse,
  UploadDocumentResponse,
  BatchUploadResponse,
  DocumentDetail,
  ChunkListResponse,
  ProcessDocumentResponse,
  BatchProcessResponse,
  DocumentTaskListResponse,
  DocumentTaskItemListResponse,
  DocumentTaskBatchCancelResponse,
  DocumentPagesResponse,
  PlaybackTicketResponse,
  VideoNarrativeResponse,
  VideoNarrativeTriggerResponse,
  DocumentReviewInfo,
  DocumentReviewResponse,
  ChunkPositionResponse,
  DocumentFramesResponse,
} from '../types'

/**
 * 文档 API
 *
 * 知识库内文档全生命周期：上传、解析任务（触发/取消/重试）、
 * 分块查询、原文/解析产物（Markdown/图片）下载与预览。
 */
export const documentApi = {
  /** 文档列表（分页；可按解析状态、文件名关键词、上传/完成时间范围与文件格式过滤） */
  getDocuments(
    spaceId: number,
    kbId: number,
    params?: {
      status?: number
      keyword?: string
      /** 上传时间范围（ISO8601，含边界） */
      uploaded_from?: string
      uploaded_to?: string
      /** 处理完成时间范围（ISO8601，含边界；从未完成的文档被排除） */
      completed_from?: string
      completed_to?: string
      /** 文件格式（小写扩展名，如 pdf/docx） */
      file_type?: string
      skip?: number
      limit?: number
    },
  ) {
    return request.get<DocumentListResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents`,
      params,
    )
  },

  /** 上传文档（传单文件返回单文档结果，传数组走批量上传合并结果）；onProgress 回调上传进度百分比 */
  uploadDocument(
    spaceId: number,
    kbId: number,
    file: File | File[],
    onProgress?: (percent: number) => void,
  ) {
    return request.upload<UploadDocumentResponse | BatchUploadResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents`,
      file,
      onProgress,
    )
  },

  /**
   * 分片上传大文件（>100MB 单文件建议走此路径）。
   *
   * init → 逐片 PUT（乱序/重试安全，单片 timeout 120s + 退避重试 2 次）→
   * complete（整文件 sha256 比对）。onProgress 为聚合进度百分比。
   */
  uploadDocumentChunked(
    spaceId: number,
    kbId: number,
    file: File,
    onProgress?: (percent: number) => void,
  ) {
    const base = `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/chunk-upload`
    return request.uploadChunked<UploadDocumentResponse>(
      {
        init: `${base}/init`,
        chunk: (uploadId, index) => `${base}/${uploadId}/chunks/${index}`,
        complete: (uploadId) => `${base}/${uploadId}/complete`,
        abort: (uploadId) => `${base}/${uploadId}/abort`,
      },
      file,
      { onProgress },
    )
  },

  /** 文档详情（元信息与解析状态） */
  getDocument(spaceId: number, kbId: number, docId: number) {
    return request.get<DocumentDetail>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}`,
    )
  },

  /** 触发视频叙事合成（异步入队；重复调用覆盖旧文档）。llmModel 必填（严格模式，
   *  取知识库视频解析配置的 narrative_llm_model；缺失时后端路由 422 拒收） */
  generateNarrative(spaceId: number, kbId: number, docId: number, llmModel: string) {
    return request.post<VideoNarrativeTriggerResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/narrative`,
      { llm_model: llmModel },
    )
  },

  /** 读取视频叙事文档（章节化连贯文档；未生成时 exists=false） */
  getNarrative(spaceId: number, kbId: number, docId: number) {
    return request.get<VideoNarrativeResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/narrative`,
    )
  },

  /** 按 space + docId 反查归属知识库（文档详情页裸链接无 kbId query 时用） */
  getDocumentKbId(spaceId: number, docId: number) {
    return request.get<{ kb_id: number; document_id: number }>(
      `/spaces/${spaceId}/documents/${docId}/kb-id`,
    )
  },

  /** 分块列表（分页；含 chunk_type 媒体分块标记） */
  getDocumentChunks(
    spaceId: number,
    kbId: number,
    docId: number,
    params?: { skip?: number; limit?: number },
  ) {
    return request.get<ChunkListResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/chunks`,
      params as Record<string, unknown>,
    )
  },

  /** 下载文档原始文件并触发浏览器保存 */
  async downloadDocument(spaceId: number, kbId: number, docId: number, filename: string) {
    const blob = await request.download(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/download`,
    )
    const url = window.URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    window.URL.revokeObjectURL(url)
  },

  /** 删除文档（连同其分块/向量/媒体产物）；warnings 携带非阻断性清理失败（如 ES 停机残留） */
  deleteDocument(spaceId: number, kbId: number, docId: number) {
    return request.delete<{ success: boolean; message: string; warnings?: string[] }>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}`,
    )
  },

  /** 批量触发解析；不传 document_ids 时对全部文档生效，返回逐文档成败明细 */
  batchProcessDocuments(spaceId: number, kbId: number, data?: { document_ids?: number[] }) {
    return request.post<BatchProcessResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/process`,
      data,
    )
  },

  /** 取消进行中的解析任务 */
  cancelDocument(spaceId: number, kbId: number, docId: number) {
    return request.post<{ document_id: number; status: string; message: string }>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/cancel`,
    )
  },

  /** 重试解析（失败/取消的文档重新排队） */
  retryDocument(spaceId: number, kbId: number, docId: number) {
    return request.post<ProcessDocumentResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/retry`,
    )
  },

  /** 取消整个处理批次：待处理项直接取消，处理中项经协作式检查点终止，已完成/失败项保留原状 */
  cancelTaskBatch(spaceId: number, kbId: number, taskId: number) {
    return request.post<DocumentTaskBatchCancelResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/document-tasks/${taskId}/cancel`,
    )
  },

  /** 设置文档标签（整体替换；后端规范化并即时同步该文档全部 ES chunk） */
  setDocumentTags(spaceId: number, kbId: number, docId: number, tags: string[]) {
    return request.put<{ document_id: number; kb_id: number; tags: string[] }>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/tags`,
      { tags },
    )
  },

  /** 查询文档被哪些 Wiki 页引用（文档详情「已纳入 Wiki」反向条数据源） */
  getWikiReferences(spaceId: number, kbId: number, docId: number) {
    return request.get<{
      document_id: number
      total: number
      items: { slug: string; title: string; page_type: string }[]
    }>(`/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/wiki-references`)
  },

  /** 聚合知识库标签（KB 级作用域，标签云/检索筛选器数据源） */
  getKbTags(spaceId: number, kbId: number) {
    return request.get<{ kb_id: number; total: number; items: { tag: string; count: number }[] }>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/tags`,
    )
  },

  /** 获取文档封面图 Blob URL（图片类文档预览用，调用方负责 revokeObjectURL） */
  async getDocumentImage(spaceId: number, kbId: number, docId: number): Promise<string> {
    const blob = await request.download(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/image`,
    )
    return window.URL.createObjectURL(blob)
  },

  /** 单文档的解析任务明细（每步解析子任务的状态） */
  getDocumentTasks(spaceId: number, kbId: number, docId: number) {
    return request.get<DocumentTaskItemListResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/tasks`,
    )
  },

  /** 知识库维度解析任务总览（跨文档的任务列表，分页） */
  getDocumentTasksOverview(
    spaceId: number,
    kbId: number,
    params?: { skip?: number; limit?: number; status?: 'failed' | 'active' | 'completed' },
  ) {
    return request.get<DocumentTaskListResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/document-tasks`,
      params as Record<string, unknown>,
    )
  },

  /** 下载文档解析后的 Markdown 全文（attachment，文件名由后端 Content-Disposition 提供） */
  async downloadDocumentParsedText(spaceId: number, kbId: number, docId: number, filename: string) {
    const blob = await request.download(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/parsed-text/download`,
    )
    const url = window.URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    window.URL.revokeObjectURL(url)
  },

  /** 获取文档解析后的 Markdown 全文 */
  async getDocumentParsedText(spaceId: number, kbId: number, docId: number): Promise<string> {
    // 使用 axios 统一拦截器（自动带 token、自动刷新），获取 text/markdown 响应
    const response = await instance.get(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/parsed-text`,
      {
        responseType: 'text',
        headers: { Accept: 'text/markdown' },
        params: { t: Date.now() },
      },
    )
    return typeof response.data === 'string' ? response.data : String(response.data)
  },

  /** 获取 VLM 转写页图预签名 URL 清单（无页图返回空列表） */
  getDocumentPages(spaceId: number, kbId: number, docId: number) {
    return request.get<DocumentPagesResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/pages`,
    )
  },

  /** 获取文档原始文件预览 Blob URL（带认证；时间戳防浏览器缓存旧错误响应） */
  async getDocumentPreviewBlobUrl(spaceId: number, kbId: number, docId: number): Promise<string> {
    const blob = await request.download(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/preview?t=${Date.now()}`,
    )
    return window.URL.createObjectURL(blob)
  },

  /**
   * 获取视频流式播放 URL（H-03：先以头鉴权换短期播放票据，再拼 ?ticket=）。
   *
   * `<video>` 标签发起的子请求无法携带 Authorization 头，改用 playback-ticket
   * 端点签发的短期票据（默认 TTL 120 秒、绑定单文档、仅限 stream 端点）替代
   * 30 分钟全效 access token，避免凭证进访问日志/浏览器历史。票据 TTL 内可
   * 复用（拖动进度条会发多次 Range 子请求）；票据请求失败抛错，调用方按
   * 播放失败提示。整文件 blob 对 GB 级视频不可行，流式端点支持 206 分段。
   */
  async getVideoStreamUrl(spaceId: number, kbId: number, docId: number): Promise<string> {
    const baseURL = import.meta.env.VITE_API_BASE_URL || '/api/v1'
    const { ticket } = await request.post<PlaybackTicketResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/playback-ticket`,
    )
    const qs = `ticket=${encodeURIComponent(ticket)}`
    return `${baseURL}/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/stream?${qs}`
  },

  /** 获取音频/视频片段 Blob URL（批次④ chunk 区间回跳播放，带认证） */
  async getAudioClipBlobUrl(
    spaceId: number,
    kbId: number,
    docId: number,
    start: number,
    end: number,
  ): Promise<string> {
    const response = await instance.get(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/audio/clip`,
      { params: { start, end }, responseType: 'blob' },
    )
    return window.URL.createObjectURL(response.data as Blob)
  },  // ===== 运营飞轮：复审与生命周期（消费方为运营收件箱） =====

  /** 确认复审：顺延下次复审时间（复审提醒 cron 的闭环出口） */
  confirmDocumentReview(spaceId: number, kbId: number, documentId: number) {
    return request.post<DocumentReviewInfo>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${documentId}/review/confirm`,
    )
  },

  /** 文档复审状态（周期/下次复审时间/空间回退周期；空间成员可读） */
  getDocumentReview(spaceId: number, kbId: number, docId: number): Promise<DocumentReviewResponse> {
    return request.get<DocumentReviewResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/review`,
    )
  },

  /** 文档视频帧预签名 URL 列表（仅视频文档有数据，其余返回空列表） */
  getDocumentFrames(spaceId: number, kbId: number, docId: number): Promise<DocumentFramesResponse> {
    return request.get<DocumentFramesResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/frames`,
    )
  },

  /** chunk 在 PDF 原文中的位置（页码+bbox，坐标与 pdf.js scale=1 对齐）；引用溯源定位 */
  getChunkPosition(
    spaceId: number,
    kbId: number,
    docId: number,
    chunkId: string,
  ): Promise<ChunkPositionResponse> {
    return request.get<ChunkPositionResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/chunk-position`,
      { chunk_id: chunkId },
    )
  },

  /** 设置复审周期（null=回退空间默认；只改周期不顺延到期日——顺延走确认复审）。owner/管理员 */
  updateDocumentReview(
    spaceId: number,
    kbId: number,
    docId: number,
    reviewCycleDays: number | null,
  ): Promise<DocumentReviewResponse> {
    return request.put<DocumentReviewResponse>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${docId}/review`,
      { review_cycle_days: reviewCycleDays },
    )
  },

  /** 生命周期手动动作：archive 归档下线 / reactivate 恢复召回 */
  transitionDocumentLifecycle(
    spaceId: number,
    kbId: number,
    documentId: number,
    action: 'archive' | 'reactivate',
  ) {
    return request.post<{ document_id: number; lifecycle_status: string }>(
      `/spaces/${spaceId}/knowledge-bases/${kbId}/documents/${documentId}/lifecycle`,
      { action },
    )
  },
}

