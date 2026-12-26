import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  api,
  active,
  niceError,
  type Run,
  type Conversation,
  type SessionView,
  type AgentEvent,
  type Health,
  type Todo,
} from './api'

export function useWorkspace() {
  const sessions = ref<Conversation[]>([])
  const current = ref('')
  const view = ref<SessionView>()
  const health = ref<Health>()
  const draft = ref('')
  const error = ref('')
  const loading = ref(false)
  const submitting = ref(false)
  const paging = ref(false)
  const waiting = ref(false)
  const scroll = ref<HTMLDivElement>()
  const stick = ref(true)
  const editor = ref<HTMLTextAreaElement>()
  const online = ref(true)
  const streams = new Map<string, EventSource>()
  const drafts = new Map<string, string>()
  const missed = new Map<string, { text: string; key: string }>()
  let channel: BroadcastChannel | undefined
  let timer: number | undefined
  let sequence = 0
  let listSequence = 0
  const runs = computed(() => view.value?.runs || [])
  const last = computed(() => runs.value.at(-1))
  const busy = computed(() => runs.value.some(active))
  const firstActive = computed(() => runs.value.find(active))
  const todos = computed(() => view.value?.todos || [])
  const title = computed(() => view.value?.session.title || '新对话')
  function notify(text: string) {
    error.value = text
    clearTimeout(timer)
    timer = window.setTimeout(() => (error.value = ''), 5200)
  }
  function fail(e: unknown) {
    notify(niceError(e))
  }
  function scrollDown() {
    const el = scroll.value
    if (el) el.scrollTop = el.scrollHeight
    stick.value = true
  }
  function onScroll() {
    const el = scroll.value
    if (el) stick.value = el.scrollHeight - el.scrollTop - el.clientHeight < 100
  }
  async function list() {
    const ticket = ++listSequence
    const rows = await api<Conversation[]>('sessions')
    if (ticket === listSequence) sessions.value = rows
  }
  function broadcast(id: string) {
    channel?.postMessage(id)
    void list().catch(fail)
  }
  function stopStreams() {
    streams.forEach((s) => s.close())
    streams.clear()
  }
  function track(row: Run) {
    const sid = current.value
    if (streams.has(row.id)) return
    const source = new EventSource('/api/runs/' + row.id + '/events')
    streams.set(row.id, source)
    // Replay from the first event restores partial text after a browser refresh.
    row.answer = ''
    row.events = []
    let failures = 0
    const close = () => {
      source.close()
      streams.delete(row.id)
    }
    source.onopen = () => {
      failures = 0
      online.value = true
    }
    source.onmessage = (msg) => {
      if (sid !== current.value) {
        close()
        return
      }
      const e: AgentEvent = JSON.parse(msg.data)
      const { body } = e
      if (e.kind === 'delta') {
        row.answer += body.text || ''
      } else {
        row.events.push(e)
        if (e.kind === 'running') row.status = 'running'
        if (e.kind === 'model_start') {
          row.steps = body.step || row.steps
          row.context.estimated = body.estimated
        }
        if (e.kind === 'model_end' && body.decision === 'tools') row.answer = ''
        if (e.kind === 'tool_end' && body.name === 'todo' && body.ok) void updateTodos(sid)
        if (e.kind === 'end') {
          row.answer = body.answer || ''
          row.status = body.status || 'failed'
          row.error = body.error
          close()
          broadcast(sid)
          void refresh(sid).catch(fail)
        }
      }
      if (stick.value) void nextTick(scrollDown)
    }
    source.onerror = () => {
      if (++failures > 3 || source.readyState === EventSource.CLOSED) {
        close()
        online.value = false
        notify('事件连接中断。已提交的任务仍会在后台运行，请刷新进度。')
      }
    }
  }
  async function updateTodos(sid: string) {
    try {
      const result = await api<{ items: Todo[] }>('sessions/' + sid + '/todos', 'POST', {
        action: 'list',
      })
      if (view.value && sid === current.value) view.value.todos = result.items
    } catch (e) {
      fail(e)
    }
  }
  async function refresh(sid = current.value, reset = false) {
    if (!sid || sid !== current.value) return
    const ticket = ++sequence
    const data = await api<SessionView>('sessions/' + sid)
    if (ticket !== sequence || sid !== current.value) return
    if (!reset && view.value && data.runs.length) {
      const existing = runs.value
      const first = data.runs[0].seq
      const prior = existing.filter((r) => r.seq < first)
      if (prior.length) {
        data.runs.unshift(...prior)
        data.more = view.value.more
      }
      data.runs = data.runs.map((fresh) => {
        const streaming = existing.find((r) => r.id === fresh.id && streams.has(r.id) && active(fresh))
        return streaming || fresh
      })
    }
    view.value = data
    online.value = true
    // One active stream leaves HTTP connections available for cancel and queued turns.
    // The server owns the FIFO. A terminal event triggers a refresh and follows the next turn.
    const activeRun = runs.value.find(active)
    for (const [id, connection] of streams) {
      if (id !== activeRun?.id) {
        connection.close()
        streams.delete(id)
      }
    }
    if (activeRun) track(activeRun)
    if (stick.value) await nextTick(scrollDown)
  }
  async function older() {
    const sid = current.value
    if (!view.value?.more || paging.value || !runs.value.length) return
    paging.value = true
    try {
      const data = await api<SessionView>('sessions/' + sid + '?before=' + runs.value[0].seq)
      if (!view.value || current.value !== sid) return
      const height = scroll.value?.scrollHeight || 0
      view.value.runs.unshift(...data.runs)
      view.value.more = data.more
      await nextTick()
      const el = scroll.value
      if (el) el.scrollTop = el.scrollHeight - height
    } catch (e) {
      fail(e)
    } finally {
      paging.value = false
    }
  }
  function path(sid: string) {
    history.replaceState(null, '', location.pathname + (sid ? '#' + sid : ''))
  }
  async function open(sid: string) {
    if (submitting.value || waiting.value) return
    if (sid === current.value && sid && view.value) return
    stopStreams()
    sequence++
    drafts.set(current.value, draft.value)
    current.value = sid
    view.value = undefined
    stick.value = true
    draft.value = drafts.get(sid) || ''
    path(sid)
    loading.value = !!sid
    try {
      if (sid) await refresh(sid, true)
      else await nextTick(() => editor.value?.focus())
    } catch (e) {
      if (sid === current.value) {
        fail(e)
        current.value = ''
        path('')
      }
    } finally {
      if (current.value === sid || !current.value) loading.value = false
    }
  }
  async function ensure() {
    if (current.value) return current.value
    const s = await api<Conversation>('sessions', 'POST', {})
    current.value = s.id
    drafts.delete('')
    view.value = {
      session: { ...s, state: {}, summary: '', compacted_until: 0 },
      todos: [],
      runs: [],
      more: false,
      facts: [],
      memory_count: 0,
    }
    path(s.id)
    return s.id
  }
  async function send() {
    const text = draft.value.trim()
    if (!text || submitting.value || waiting.value || loading.value || !health.value?.configured) return
    if (text.length > 4000) {
      notify('单条消息最多 4000 个字符')
      return
    }
    submitting.value = true
    try {
      const sid = await ensure()
      const lastAttempt = missed.get(sid)
      const key = lastAttempt?.text === text ? lastAttempt.key : crypto.randomUUID()
      missed.set(sid, { text, key })
      await api('sessions/' + sid + '/runs', 'POST', { question: text, request_id: key })
      missed.delete(sid)
      draft.value = ''
      stick.value = true
      broadcast(sid)
      await refresh(sid)
    } catch (e) {
      fail(e)
    } finally {
      submitting.value = false
      await nextTick()
      editor.value?.focus()
    }
  }
  async function cancel(row?: Run) {
    if (!row) return
    try {
      await api('runs/' + row.id + '/cancel', 'POST')
      if (!streams.has(row.id)) await refresh()
    } catch (e) {
      fail(e)
    }
  }
  async function todo(input: Record<string, unknown>) {
    if (submitting.value || waiting.value || loading.value || busy.value) {
      notify('请等当前操作结束')
      return false
    }
    waiting.value = true
    try {
      const sid = await ensure()
      await api('sessions/' + sid + '/todos', 'POST', input)
      broadcast(sid)
      await refresh(sid)
      return true
    } catch (e) {
      fail(e)
      return false
    } finally {
      waiting.value = false
    }
  }
  async function changeSession(sid: string, name?: string) {
    try {
      if (name) {
        await api('sessions/' + sid, 'PATCH', { title: name })
        if (current.value === sid && view.value) view.value.session.title = name
      } else {
        await api('sessions/' + sid, 'DELETE')
        if (sid === current.value) await open('')
        drafts.delete(sid)
        missed.delete(sid)
      }
      broadcast(sid)
      return true
    } catch (e) {
      fail(e)
      return false
    }
  }
  async function sync() {
    try {
      if (!online.value || !health.value) health.value = await api<Health>('health')
      await list()
      online.value = true
      if (current.value && !sessions.value.some((s) => s.id === current.value)) {
        if (!submitting.value && !waiting.value) await open('')
      } else await refresh()
    } catch (e) {
      fail(e)
    }
  }
  function onFocus() {
    if (!loading.value && !submitting.value && !waiting.value) void sync()
  }
  onMounted(async () => {
    try {
      health.value = await api<Health>('health')
      if (navigator.locks) await navigator.locks.request('mini-agent-init', list)
      else await list()
      const sid = location.hash.slice(1)
      if (sid && sessions.value.some((s) => s.id === sid)) await open(sid)
      if ('BroadcastChannel' in window) {
        channel = new BroadcastChannel('mini-agent-events')
        channel.onmessage = (e) => {
          if (e.data === current.value) void sync()
          else void list().catch(fail)
        }
      }
      window.addEventListener('focus', onFocus)
    } catch (e) {
      online.value = false
      fail(e)
    }
  })
  onBeforeUnmount(() => {
    stopStreams()
    clearTimeout(timer)
    channel?.close()
    window.removeEventListener('focus', onFocus)
  })
  return {
    sessions,
    current,
    view,
    health,
    draft,
    error,
    loading,
    submitting,
    paging,
    waiting,
    scroll,
    stick,
    editor,
    online,
    runs,
    last,
    busy,
    firstActive,
    todos,
    title,
    notify,
    scrollDown,
    onScroll,
    older,
    open,
    send,
    cancel,
    todo,
    changeSession,
    sync,
  }
}
