<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  Route,
  ChevronRight,
  Search,
  ExternalLink,
  CalendarDays,
  X,
  LoaderCircle,
  ArrowDown,
} from 'lucide-vue-next'
import {
  api,
  type SessionView,
  type Run,
  type Health,
  type Retrieval,
  type AgentEvent,
  niceError,
  steps,
  active,
  label,
  timeOf,
} from './api'
const props = defineProps<{ view?: SessionView; row?: Run; health?: Health; panel: string }>()
const emit = defineEmits<{ latest: []; notice: [string]; jump: [string] }>()
const trace = computed(
  () =>
    props.row?.events.filter((e) =>
      ['tool_start', 'model_end', 'retry', 'warning', 'compact', 'recall'].includes(e.kind),
    ) || [],
)
const closed = (e: AgentEvent) =>
  props.row?.events.find(
    (last) =>
      last.kind === 'tool_end' && last.body.call_id === e.body.call_id && last.body.step === e.body.step,
  )?.body
const last = computed(() => props.view?.runs.at(-1))
const info = computed(() => last.value?.context)
const budget = computed(() => info.value?.budget || props.health?.budget || 16000)
const contextKeys: Record<string, string> = {
  city: '最近城市',
  weather_day: '预报日期',
  document: '最近文档',
  last_todo_id: '最近待办 ID',
}
const state = computed(() => Object.entries(props.view?.session.state || {}).filter(([_, v]) => v))
const retrieval = computed(
  () =>
    last.value?.events
      .slice()
      .reverse()
      .find((e) => e.kind === 'recall')?.body as Retrieval | undefined,
)
const manual = ref<Retrieval>()
const source = computed(() => manual.value || retrieval.value)
const query = ref('')
const start = ref('')
const end = ref('')
const dateOpen = ref(false)
const loading = ref(false)
const full = ref('')
const showFile = ref<HTMLDialogElement>()
const retrievalNames: Record<string, string> = { hybrid: 'BM25 + BGE', bm25: 'BM25', date: '按日期' }
const statuses: Record<string, string> = {
  queued: '排队中',
  running: '执行中',
  completed: '已完成',
  failed: '未完成',
  cancelled: '已停止',
  interrupted: '重启中断',
}
const names: Record<string, string> = {
  tool_start: '调用工具',
  model_end: '模型决策',
  compact: '上下文压缩',
  retry: '重试',
  warning: '提示',
  recall: '记忆检索',
}
function format(data: unknown) {
  return JSON.stringify(data, null, 2)
}
function artifact(e: AgentEvent) {
  return closed(e)?.output?.artifact_id as string | undefined
}
function ms(n?: number) {
  return typeof n === 'number' ? (n >= 1000 ? (n / 1000).toFixed(1) + ' s' : n + ' ms') : ''
}
async function read(e: AgentEvent) {
  const sid = props.view?.session.id
  try {
    const result = await api<{ body: string }>('sessions/' + sid + '/artifacts/' + artifact(e))
    if (props.view?.session.id !== sid) return
    full.value = result.body
    showFile.value?.showModal()
  } catch (error) {
    emit('notice', niceError(error))
  }
}
async function recall() {
  const sid = props.view?.session.id
  if (!sid || loading.value || !(query.value.trim() || start.value || end.value)) return
  loading.value = true
  try {
    const result = await api<Retrieval>('sessions/' + sid + '/recall', 'POST', {
      query: query.value.trim(),
      start: start.value || null,
      end: end.value || null,
    })
    if (props.view?.session.id === sid) manual.value = { ...result, query: query.value.trim() }
  } catch (e) {
    emit('notice', niceError(e))
  } finally {
    loading.value = false
  }
}
function clear() {
  manual.value = undefined
  start.value = end.value = query.value = ''
  dateOpen.value = false
}
watch(() => props.view?.session.id, clear)
function toggleDates() {
  dateOpen.value = !dateOpen.value
  if (!dateOpen.value) start.value = end.value = ''
}
</script>
<template>
  <div class="panel-inner" v-if="panel === 'trace'">
    <div class="section-title">
      <h3>执行记录</h3>
      <button v-if="row && last?.id !== row.id" class="textbtn" @click="emit('latest')">
        <ArrowDown :size="13" />
        最新一轮
      </button>
    </div>
    <div v-if="!row" class="empty-panel">
      <Route :size="38" :stroke-width="1.4" />
      <h4>等待第一条消息</h4>
      <p>这里会显示每一步的调用、结果和耗时。</p>
    </div>
    <template v-else>
      <div class="trace-title">
        <p>{{ row.question }}</p>
        <div class="meta">
          <span>{{ statuses[row.status] }}</span>
          <span>{{ row.steps }} 步</span>
          <span>{{ steps(row).length }} 次工具调用</span>
        </div>
        <div class="meta" v-if="row.usage.total_tokens">
          <span>累计 {{ row.usage.total_tokens.toLocaleString() }} tokens</span>
          <span>命中缓存 {{ row.usage.prompt_cache_hit_tokens || 0 }}</span>
        </div>
      </div>
      <div class="timeline">
        <details class="timeline-item" v-for="e in trace" :key="e.seq">
          <summary>
            <span
              class="node"
              :class="{
                tool: e.kind === 'tool_start',
                danger: closed(e)?.ok === false || e.kind === 'warning',
              }"
            ></span>
            <div>
              <div class="event-row">
                <strong>{{ e.kind === 'tool_start' ? label(e.body.name) : names[e.kind] }}</strong>
                <span class="dim">{{ ms(e.body.duration_ms ?? closed(e)?.duration_ms) }}</span>
                <ChevronRight class="chev" :size="13" />
              </div>
              <small v-if="e.kind === 'tool_start'">
                {{ e.body.purpose }}
                <span v-if="closed(e)?.ok === false" class="danger">· 失败</span>
                <span v-else-if="!closed(e)">· {{ active(row) ? '运行中' : '已中断' }}</span>
              </small>
              <small v-else-if="e.kind === 'model_end'">
                第 {{ e.body.step }} 步 · {{ e.body.decision === 'tools' ? '选择工具' : '直接回答' }}
              </small>
              <small v-else-if="e.kind === 'recall'">
                {{ e.body.automatic ? '自动检索' : '主动回查' }} · {{ e.body.hits?.length || 0 }} 条候选
              </small>
              <small v-else-if="e.kind === 'compact'">
                压缩 {{ e.body.dropped }} 轮 · {{ e.body.before }} → {{ e.body.estimated }}
              </small>
              <small v-else>{{ e.body.reason || e.body.message }}</small>
            </div>
          </summary>
          <div class="trace-body">
            <div class="dim">{{ timeOf(e.at) }} · {{ e.body.name || names[e.kind] }}</div>
            <template v-if="e.kind === 'tool_start'">
              <h5>调用参数</h5>
              <pre>{{ format(e.body.params) }}</pre>
              <h5>返回结果</h5>
              <pre>{{ closed(e)?.error || format(closed(e)?.output) || '等待结果' }}</pre>
              <button v-if="artifact(e)" class="textbtn" @click="read(e)">
                查看完整结果
                <ExternalLink :size="13" />
              </button>
            </template>
            <pre v-else>{{ format(e.body.usage || e.body) }}</pre>
          </div>
        </details>
      </div>
      <p v-if="row.error" class="danger fine-print">{{ row.error }}</p>
    </template>
    <dialog ref="showFile" class="sheet full-file">
      <div class="section-title">
        <h3>完整工具结果</h3>
        <button class="icon-button" @click="showFile?.close()"><X :size="18" /></button>
      </div>
      <pre>{{ full }}</pre>
    </dialog>
  </div>
  <div class="panel-inner" v-else>
    <div class="section-title">
      <h3>上下文预算</h3>
      <span class="count">估算值</span>
    </div>
    <div class="budget">
      <strong>{{ (info?.estimated || 0).toLocaleString() }}</strong>
      / {{ budget.toLocaleString() }} tokens
    </div>
    <div class="meter">
      <div :style="{ width: Math.min(100, ((info?.estimated || 0) / budget) * 100) + '%' }"></div>
    </div>
    <div class="meta between">
      <span>已带入 {{ info?.turns || 0 }} 轮历史</span>
      <span>75% 触发压缩</span>
    </div>
    <details v-if="info?.layers" class="disclosure">
      <summary>
        本次输入构成
        <ChevronRight class="chev" :size="14" />
      </summary>
      <div v-for="(n, k) in info.layers" :key="k" class="meta between">
        <span>{{ k }}</span>
        <span>{{ n }}</span>
      </div>
      <p class="fine-print">另预留 180 tokens 用于消息格式。真实用量见执行记录。</p>
    </details>
    <details v-if="view?.session.summary" class="disclosure">
      <summary>
        滚动摘要
        <ChevronRight class="chev" :size="14" />
      </summary>
      <p class="summary-text">{{ view.session.summary }}</p>
    </details>
    <section class="subsection">
      <div class="section-title">
        <h3>状态与事实</h3>
        <span class="count">{{ view?.memory_count || 0 }} 条记忆</span>
      </div>
      <p class="muted" v-if="!state.length && !view?.facts.length">
        对话中的城市、待办和明确偏好会显示在这里。
      </p>
      <div class="meta between" v-for="[key, value] in state" :key="key">
        <span>{{ contextKeys[key] || key }}</span>
        <b>{{ value }}</b>
      </div>
      <div v-for="f in view?.facts" class="fact" :key="f.id">
        <b>{{ f.label }}</b>
        <p>{{ f.body }}</p>
      </div>
    </section>
    <section class="subsection">
      <div class="section-title">
        <h3>记忆召回</h3>
        <span class="tag">{{ retrievalNames[source?.mode || health?.retrieval || 'bm25'] }}</span>
      </div>
      <p class="fine-print" v-if="health?.retrieval === 'bm25'">
        {{ health.reason }}，已切换到关键词检索。
      </p>
      <form @submit.prevent="recall" class="memory-form">
        <div class="input-group">
          <input
            v-model="query"
            type="search"
            maxlength="350"
            aria-label="检索记忆"
            placeholder="搜索当前会话…"
            :disabled="!view"
          />
          <button
            type="button"
            title="按日期检索"
            class="icon-button small"
            :aria-pressed="dateOpen"
            @click="toggleDates"
          >
            <CalendarDays :size="16" />
          </button>
          <button
            type="submit"
            title="搜索记忆"
            class="icon-button small"
            :disabled="!view || loading || !(query.trim() || start || end)"
          >
            <LoaderCircle v-if="loading" class="spin" :size="16" />
            <Search v-else :size="16" />
          </button>
        </div>
        <div v-if="dateOpen" class="dates">
          <label>
            从
            <input v-model="start" type="date" />
          </label>
          <label>
            到
            <input v-model="end" type="date" />
          </label>
        </div>
      </form>
      <div v-if="source" class="meta between">
        <span>{{ manual ? '手动检索' : '最近一次检索' }} · {{ source.hits.length }} 条</span>
        <button v-if="manual" class="textbtn" @click="clear">恢复</button>
      </div>
      <p v-if="!source?.hits?.length" class="muted">
        {{ manual ? '没找到匹配的记忆。' : '可按关键词、相近含义或日期回查。' }}
      </p>
      <div v-for="h in source?.hits" :key="h.id" class="hit">
        <div class="meta between">
          <span>{{ h.kind === 'fact' ? '事实' : '历史问答' }} · {{ h.created.slice(0, 10) }}</span>
          <span v-if="h.historical" class="warn">含已更新的事实</span>
          <span v-else-if="!manual && info?.used_memory_ids?.includes(h.id)" class="tag">已召回</span>
          <span v-else-if="!manual && info?.pinned_ids?.includes(h.id)" class="tag">固定事实</span>
        </div>
        <p>{{ h.body }}</p>
        <div v-if="h.rrf" class="rank">
          <span v-if="h.bm25_rank">BM25 #{{ h.bm25_rank }}</span>
          <span v-if="h.vector_rank">向量 #{{ h.vector_rank }} · {{ h.similarity?.toFixed(3) }}</span>
          <span>RRF {{ h.rrf.toFixed(4) }}</span>
          <span>MMR {{ h.mmr?.toFixed(3) }}</span>
        </div>
        <button class="textbtn" @click="emit('jump', h.source)">
          定位原对话
          <ExternalLink :size="12" />
        </button>
      </div>
    </section>
  </div>
</template>
