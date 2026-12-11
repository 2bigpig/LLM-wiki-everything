/** 产品接口类型与统一请求处理；服务端模型密钥始终留在后端。 */
export interface MediaPreview {
  origin?: 'platform_cover' | 'page_image' | 'page_screenshot' | 'video_frame' | 'uploaded_image'
  status?: string; error_code?: string | null; error_message?: string | null
  id?: string; kind: 'image' | 'video'; label: string; thumbnail_url: string | null
  attachment_id?: string | null; media_url?: string | null; source_url?: string | null; duration_seconds?: number | null
}
export interface RecordItem {
  preview?: MediaPreview | null
  preview_status?: 'pending' | 'ready' | 'partial' | 'unavailable' | 'not_applicable'
  id: string; kind: string; title: string; content: string; url: string | null
  notes: string; private_notes: string; purpose: string; version: number; content_version: number
  original_version?: number; knowledge_original_version?: number; knowledge_reuse?: boolean
  status: string; archived: boolean; knowledge_update_required: boolean; knowledge_changes: string[]
  coverage: { status?: string; details?: string[]; source_count?: number; wiki_note?: string; relation_note?: string }
  created_at: string; updated_at: string; summary: string; topics: string[]
}
export interface Source {
  id: string; record_id: string; version: number; text: string; method: string
  original_version?: number
  record_title: string; stale: boolean; archived: boolean
  locator: { kind?: string; filename?: string; attachment_id?: string; page?: number
    paragraph?: number; table?: number; block?: number; positions?: number[]; image?: number
    start?: number; end?: number; url?: string; frame?: string; part_key?: string; part_id?: string }
}
export interface Attachment { id: string; filename: string; media_type: string; size: number }
export interface Analysis {
  id: string; version: number; kind: string; summary: string; topics: string[]
  original_version?: number
  points: { text: string; source_ids: string[] }[]; observations: string; model: string; created_at: string
}
export interface Run {
  id: string; record_id: string; record_title?: string; version: number; status: string
  archived?: boolean; superseded?: boolean; current_version?: number; original_version?: number
  stage: string; attempts: number; error: string | null; error_code?: string | null; created_at: string; updated_at: string; scheduled_for?: string | null
}
export const requiresReanalysis = (run?: Run) =>
  run?.error_code === 'model_request_uncertain' ||
  run?.error_code === 'model_output_truncated' ||
  run?.error?.startsWith('上次模型请求结果未确认。') === true

export interface Relation {
  id: string; kind: string; explanation: string; feedback: string
  target_id: string; target_title: string; archived: boolean; stale: boolean
  evidence: { source_id: string; quote: string }[]
}
export interface WikiPage {
  id: string; title: string; version: number; updated_at: string
}
export type WikiSummary = {
  id: string; title: string; updated_at: string; excerpt: string | null
  evidence_count: number; body_status: 'structured' | 'legacy' | 'empty'
  match?: { section_id: string | null; heading: string | null; snippet: string; highlights?: [number, number][] } | null
}
export type WikiList = { items: WikiSummary[]; total: number; next_cursor: string | null }
export type WikiTopic = { id: string; name: string; aliases: string[]; page_count: number;
  unclassified: boolean; intro: string | null; excerpt: string | null }
export type WikiTopics = { items: WikiTopic[]; unclassified: WikiTopic; readable_page_count: number }
export type TopicCuration = { intro: string | null; landing_page_id: string | null;
  questions: { question: string; page_ids: string[] }[] }
export type WikiTopicDetail = WikiTopic & TopicCuration & { curation: TopicCuration | null; entry_titles: Record<string, string> }
export type WikiBody = { kind: 'empty' } | { kind: 'legacy'; markdown: string; citation_ids: string[] } |
  { kind: 'structured'; sections: { id: string; heading: string; paragraphs: {
    id: string; markdown: string; citation_ids: string[]
  }[] }[] }
export type WikiCitation = Omit<Source, 'text'> & { source_id: string; href: string; processing_version: number }
export type WikiRevisionSummary = { id: string; version: number; actor: string; created_at: string }
export type WikiDetail = WikiPage & {
  personal: string; body: WikiBody
  knowledge_status: 'current' | 'pending_update' | 'no_evidence'
  repair: { status: string; error: string | null; scheduled_for: string | null } | null
  evidence: { state: 'supported' | 'partial' | 'unavailable'; available_citation_count: number; citations: WikiCitation[] }
}
export interface RecordDetail extends RecordItem {
  previews: MediaPreview[]; preview_status: 'pending' | 'ready' | 'partial' | 'unavailable' | 'not_applicable'
  sources: Source[]; analyses: Analysis[]; runs: Run[]; relations: Relation[]
  attachments: Attachment[]; pages: (Pick<WikiPage, 'id' | 'title' | 'version' | 'updated_at'> & { affected?: boolean })[]
  knowledge_diff?: Record<string, { before: string; after: string }>
  inputs: CaptureInput[]; history_matches: CaptureHistory[]
  context_suggestions: ContextSuggestion[]; insights: CaptureInsight[]
}

export interface CaptureInput {
  parts?: CapturePart[]
  id: string; resource_id: string; version: number; kind: string; label: string
  origin: string
  url: string | null; attachment_id: string | null; included: boolean; status: string
  error: string | null; details: string[]; fetched_at: string | null
}
export interface CapturePart {
  id: string; part_key: string; kind: string; label: string; status: string
  error: string | null; error_code: string | null; details: string[]; fetched_at: string | null
  metadata: { title?: string; author?: string; published_at?: string }
}
export interface CaptureHistory {
  resource_id: string; record_id: string; title: string; created_at: string; archived: boolean
}
export interface ContextSuggestion {
  record_id: string; title: string; relation_id: string; explanation: string
  evidence: { source_id: string; quote: string }[]; feedback: string
}
export interface CaptureInsight {
  id: string; version: number; status: string; explanation: string; feedback: string
  evidence: { source_id: string; quote: string }[]; error: string | null; stale: boolean
}
export interface Recognition {
  links: { url: string; kind: string }[]; body: string; share_title?: string; warnings: string[]
  max_links: number; max_attachments: number; max_upload_mb: number
}
export interface GraphNode {
  id: string; kind: string; label: string; href: string
  full_label?: string; aliases?: string[]
}
export interface GraphEdge {
  id: string; source: string; target: string; kind: string; label: string; explanation: string
  reference_id: string | null; reference_ids?: string[]
  evidence: { source_id: string; quote?: string; version: number; record_id: string }[]; feedback: string
}
export interface GraphData {
  nodes: GraphNode[]; edges: GraphEdge[]; truncated: boolean; focus?: string
  limits: { nodes: number; edges: number; max_hops: number; hops: number }
}
export interface GraphDetail {
  node: GraphNode; timeline: RecordItem[]; truncated: boolean
  record?: RecordItem; content?: string; url?: string
  summary: string | null; summary_label: string | null
  preview: MediaPreview | null; previews: MediaPreview[]
  preview_status: RecordDetail['preview_status']; media_record_id: string | null
  capture_count: number | null
}
export interface ReviewCard {
  id: string; resource_id: string; record_id: string; title: string; kind: string
  reason: string; feedback: string; shown_at: string | null
  evidence: { sources?: { source_id: string; quote?: string }[]; captures?: number }
}
export interface Reviews {
  items: ReviewCard[]; preferences: { enabled: boolean; paused_until: string | null }
  timezone: string; daily_time: string; daily_limit: number; configured_enabled: boolean
  pause_days: number
}
export interface Capabilities {
  llm: boolean; llm_model: string; ocr: boolean; asr: boolean; embeddings: boolean
  embedding_model: string; access_token_required: boolean; max_upload_mb: number
  max_media_minutes: number; daily_token_limit: number; platforms: string[]; support_note: string
}
export interface BudgetStatus {
  day: string; timezone: string; used_tokens: number; actual_tokens: number; estimated_tokens: number
  base_limit: number; approved_tokens: number; limit: number; remaining_tokens: number
  required_tokens: number; blocked: boolean; resets_at: string
}
export interface Usage {
  used_tokens: number; limit: number; has_estimates: boolean
  calls: {
    id: string; stage: string; model: string; status: string; charged_tokens: number; created_at: string
    connection_id: string | null; operation: string; duration_seconds: number | null
    run_id?: string | null; input_tokens?: number | null; output_tokens?: number | null
    receipt?: { provider_id?: string; reason?: string } | null
  }[]
  daily: BudgetStatus
  stages?: Record<'day' | 'week' | 'month', Record<string, TokenActivityValue>>
  periods: Record<string, { used_tokens: number; actual_tokens: number; estimated_tokens: number }>
  approvals: { id: string; day: string; timezone: string; additional_tokens: number; reason: string; created_at: string }[]
}
export interface TokenActivityValue {
  used_tokens: number; actual_tokens: number; estimated_tokens: number; call_count: number
}
export interface TokenActivityData {
  start: string; end: string; today: string; timezone: string
  days: (TokenActivityValue & { date: string })[]
  prior: TokenActivityValue
}
export interface SearchHit {
  id: string; record_id: string; record_title: string; record_kind: string
  text: string; locator: Source['locator']; score: number
  graph_hops?: 1 | 2
}

export class ApiError extends Error {
  constructor(message: string, public status: number, public code = '', public response?: Record<string, unknown>) { super(message) }
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  let response: Response
  try { response = await fetch('/api' + path, { ...options, headers }) }
  catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    if (error instanceof DOMException && error.name === 'TimeoutError')
      throw new ApiError('请求超时，请稍后重试。', 0, 'timeout')
    // 浏览器的联网状态仅用于提示，无法用它判断应用服务是否正常。
    if (navigator.onLine === false)
      throw new ApiError('当前处于离线状态，网络恢复后可重试。', 0, 'offline')
    throw new ApiError('暂时无法连接服务，请稍后重试。', 0, 'connection_failed')
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    const message = typeof data.detail === 'string' ? data.detail
      : Array.isArray(data.detail) ? data.detail.map((d: { msg?: string }) => d.msg).join('；')
        : response.status === 408 || response.status === 504
          ? '请求超时，请稍后重试。'
          : response.status >= 500
            ? `服务暂时无法完成请求（${response.status}），请稍后重试。`
            : `请求失败（${response.status}）`
    throw new ApiError(message, response.status, data.code, data)
  }
  return response.json() as Promise<T>
}

export const post = <T>(path: string, body?: unknown, options?: RequestInit) => api<T>(path, {
  ...options, method: 'POST', body: body === undefined ? undefined : JSON.stringify(body),
})

export const knowledgeChangeLabels: Record<string, string> = {
  body: '正文', links: '链接', attachments: '附件', notes: '整理说明', purpose: '整理用途',
}
export const statusLabels: Record<string, string> = {
  pending_update: '知识待更新',
  waiting_schedule: '等待执行时段',
  queued: '等待整理', running: '正在整理', completed: '整理完成', failed: '处理失败',
  waiting_configuration: '等待配置', budget_exceeded: '额度不足', cancelled: '已停止',
  stopping: '正在停止后续步骤',
}
export const stageLabels: Record<string, string> = {
  queued: '排队', extract: '读取内容', analyze: '分析总结', relate: '发现联系', wiki: '维护 Wiki', completed: '完成',
}
export const relationLabels: Record<string, string> = {
  same_topic: '同一主题', complements: '相互补充', extends: '知识延伸', contradicts: '不同观点',
  experience: '经验对应', duplicate: '内容重复',
}
export const kindLabels: Record<string, string> = { text: '随手记', link: '链接', file: '附件', mixed: '混合内容' }
export const date = (value: string) => new Intl.DateTimeFormat('zh-CN', {
  month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
}).format(new Date(value))
export function locationLabel(locator: Source['locator']): string {
  if (locator.start !== undefined) return `${Math.floor(locator.start / 60)}:${String(Math.floor(locator.start % 60)).padStart(2, '0')}`
  if (locator.page) return `第 ${locator.page} 页`
  if (locator.paragraph) return `第 ${locator.paragraph} 段`
  if (locator.table) return `第 ${locator.table} 个表格`
  if (locator.positions?.length) return `${locator.filename || '文档图片'} · 内容块 ${locator.positions.slice(0, 3).join('、')}${locator.positions.length > 3 ? ' 等 ' + locator.positions.length + ' 处' : ''}`
  return locator.filename || (locator.kind === 'personal_note' ? '个人备注' : '原始内容')
}
