const toolLabels: Record<string, string> = {
  calculator: '计算器',
  weather: '天气查询',
  todo: '待办管理',
  search: '网页搜索',
  read_docs: '文档阅读',
  memory_search: '检索记忆',
  remember: '更新记忆',
  read_result: '读取完整结果',
}
export interface Health {
  ok: boolean
  model: string
  configured: boolean
  retrieval: string
  reason: string
  budget: number
  keep_turns: number
  max_steps: number
}
export interface Conversation {
  id: string
  title: string
  created: string
  updated: string
  busy?: number
}
export interface Snapshot extends Conversation {
  state: Record<string, string | null>
  summary: string
  compacted_until: number
}
export interface Todo {
  id: string
  title: string
  due: string | null
  done: boolean
  updated: string
}
export interface Fact {
  id: number
  label: string
  body: string
  created: string
}
export interface Hit extends Fact {
  kind: 'episode' | 'fact'
  source: string
  historical?: boolean
  bm25_rank?: number
  vector_rank?: number
  similarity?: number
  rrf?: number
  mmr?: number
  relevance?: number
}
export interface Retrieval {
  mode: string
  hits: Hit[]
  query?: string
  total?: number
  automatic?: boolean
}
export interface Context {
  estimated: number
  before: number
  budget: number
  turns: number
  dropped: number
  checkpoint: number
  layers: Record<string, number>
  omitted: number
  shortened: number
  used_memory_ids: number[]
  pinned_ids: number[]
}
export type EventKind =
  | 'queued'
  | 'running'
  | 'delta'
  | 'recall'
  | 'model_start'
  | 'model_end'
  | 'tool_start'
  | 'tool_end'
  | 'compact'
  | 'retry'
  | 'warning'
  | 'end'
export interface AgentEvent {
  seq: number
  run: string
  kind: EventKind
  at: string
  body: Partial<Retrieval> & {
    text?: string
    step?: number
    message?: string
    estimated?: number
    purpose?: string
    duration_ms?: number
    status?: string
    answer?: string
    error?: string
    decision?: string
    name?: string
    reason?: string
    before?: number
    dropped?: number
    attempt?: number
    usage?: Record<string, number>
    params?: Record<string, unknown>
    call_id?: string
    ok?: boolean
    output?: Record<string, unknown>
  }
}
export interface Run {
  id: string
  seq: number
  sid: string
  question: string
  answer: string
  error?: string
  events: AgentEvent[]
  created: string
  finished?: string
  steps: number
  usage: Record<string, number>
  context: Partial<Context>
  status: string
}
export interface SessionView {
  session: Snapshot
  runs: Run[]
  todos: Todo[]
  facts: Fact[]
  more: boolean
  memory_count: number
}
export interface ToolStep {
  start: AgentEvent
  end?: AgentEvent
}
export function steps(row: Run): ToolStep[] {
  return row.events
    .filter((e) => e.kind === 'tool_start')
    .map((start) => ({
      start,
      end: row.events.find(
        (e) =>
          e.kind === 'tool_end' &&
          e.body.call_id === start.body.call_id &&
          e.body.step === start.body.step,
      ),
    }))
}
export function active(row: Run) {
  return row.status === 'running' || row.status === 'queued'
}
export const label = (name?: string) => (name ? toolLabels[name] || name : '工具')
export const timeOf = (d?: string) => d?.slice(11, 16) || ''
export function shortDay(d: string) {
  const t = new Date(d)
  const fmt = (t: Date) => t.toLocaleDateString('sv-SE')
  const today = new Date()
  if (fmt(t) === fmt(today)) return '今天'
  today.setDate(today.getDate() - 1)
  if (fmt(t) === fmt(today)) return '昨天'
  return t.getMonth() + 1 + ' 月 ' + t.getDate() + ' 日'
}
export function niceError(err: unknown) {
  if (err instanceof TypeError) return '连接失败，请确认本地服务已启动'
  return err instanceof Error ? err.message : '操作失败，请重试'
}

export async function api<T>(url: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch('/api/' + url, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(20000),
  })
  if (!response.ok) {
    const info = await response.json().catch(() => ({}))
    const hint =
      typeof info.detail === 'string'
        ? info.detail
        : response.status === 422
          ? '输入有误，请检查内容与日期'
          : '请求失败，请稍后重试'
    throw new Error(hint)
  }
  return response.json()
}
