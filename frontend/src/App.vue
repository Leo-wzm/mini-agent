<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  Plus,
  PanelLeft,
  PanelRight,
  MessageSquare,
  Ellipsis,
  Pencil,
  Trash2,
  Search,
  ArrowUp,
  ArrowDown,
  ArrowUpRight,
  SquareCheckBig,
  Activity,
  Layers3,
  FileText,
  CloudSun,
  Calculator,
  X,
  LoaderCircle,
  RefreshCw,
  HardDrive,
  Square,
  MessageSquareText,
  CircleAlert,
} from 'lucide-vue-next'
import { useWorkspace } from './workspace'
import { shortDay, type Conversation, type Run } from './api'
import Message from './Message.vue'
import Inspector from './Inspector.vue'
import TodoPanel from './TodoPanel.vue'

const {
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
} = useWorkspace()
const width = ref(window.innerWidth)
const sidebar = ref(width.value >= 900)
const work = ref(width.value >= 1180)
const mobile = computed(() => width.value < 900)
const overlay = computed(() => width.value < 1180)
const panel = ref('todos')
const traceId = ref('')
const focusRow = computed(() => runs.value.find((r) => r.id === traceId.value) || last.value)
const panels = [
  { key: 'todos', title: '待办', icon: SquareCheckBig },
  { key: 'trace', title: '执行', icon: Activity },
  { key: 'memory', title: '记忆', icon: Layers3 },
]
const suggestions = [
  {
    icon: CloudSun,
    type: 'sky',
    title: '查天气，记待办',
    note: '安排明天的出行',
    prompt: '帮我查一下杭州明天的天气，再添加一条明早 9 点的待办“检查出行装备”。',
  },
  {
    icon: FileText,
    type: 'iris',
    title: '整理项目周报',
    note: '读取文档，提炼进展',
    prompt: '请阅读本地的《项目备忘.txt》，按完成事项、风险、下周计划写一份简短的周报。',
  },
  {
    icon: Calculator,
    type: 'mint',
    title: '核算活动预算',
    note: '计算开销与剩余金额',
    prompt: '阅读《项目备忘.txt》，用计算器核算扣除场地和餐费后的余额，看看是否符合应急预算要求。',
  },
]
const filter = ref('')
const groups = computed(() => {
  const rows = sessions.value.filter((s) =>
    s.title.toLocaleLowerCase().includes(filter.value.toLocaleLowerCase().trim()),
  )
  const map = new Map<string, Conversation[]>()
  for (const s of rows) {
    const day = shortDay(s.updated)
    if (!map.has(day)) map.set(day, [])
    map.get(day)!.push(s)
  }
  return [...map.entries()]
})
const menu = ref('')
const modal = ref<HTMLDialogElement>()
const operation = ref<'rename' | 'remove'>('rename')
const target = ref<Conversation>()
const newTitle = ref('')
const nameInput = ref<HTMLInputElement>()
const confirming = ref(false)
function request(s: Conversation, op: 'rename' | 'remove') {
  target.value = s
  newTitle.value = s.title
  operation.value = op
  dismiss()
  modal.value?.showModal()
  if (op === 'rename') void nextTick(() => nameInput.value?.select())
}
async function confirmAction() {
  if (!target.value || confirming.value) return
  const title = operation.value === 'remove' ? undefined : newTitle.value.trim()
  if (title === '') return
  confirming.value = true
  if (await changeSession(target.value.id, title)) modal.value?.close()
  confirming.value = false
}
function dismiss() {
  menu.value = ''
}
function closeDrawers() {
  if (mobile.value) sidebar.value = false
  if (overlay.value) work.value = false
  dismiss()
}
function toggleSidebar() {
  if (mobile.value) work.value = false
  sidebar.value = !sidebar.value
}
function toggleWork() {
  if (mobile.value) sidebar.value = false
  work.value = !work.value
}
async function choose(sid: string) {
  if (submitting.value || waiting.value) return
  closeDrawers()
  traceId.value = ''
  if (!sid) filter.value = ''
  if (!current.value && !sid) draft.value = ''
  await open(sid)
}
function setDraft(text: string) {
  draft.value = text
  dismiss()
  void nextTick(() => {
    editor.value?.focus()
    resizeEditor()
  })
}
function displayTrace(row: Run) {
  traceId.value = row.id
  panel.value = 'trace'
  work.value = true
  if (mobile.value) sidebar.value = false
}
async function jump(id: string) {
  const sid = current.value
  while (
    sid === current.value &&
    !runs.value.some((r) => r.id === id) &&
    view.value?.more &&
    !paging.value
  ) {
    const n = runs.value.length
    await older()
    if (n === runs.value.length) break
  }
  if (sid !== current.value) return
  closeDrawers()
  await nextTick()
  const el = document.querySelector('[data-run="' + id + '"]')
  if (!el) {
    notify('未找到对应的原始对话')
    return
  }
  el.scrollIntoView({ block: 'center', behavior: 'smooth' })
  el.classList.add('located')
  window.setTimeout(() => el.classList.remove('located'), 2000)
}
function resizeEditor() {
  if (editor.value) {
    editor.value.style.height = 'auto'
    editor.value.style.height = Math.min(158, editor.value.scrollHeight) + 'px'
  }
}
async function submit() {
  traceId.value = ''
  dismiss()
  await send()
  resizeEditor()
}
function keydown(e: KeyboardEvent) {
  if (e.isComposing) return
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    if (draft.value.trim()) void submit()
  }
}
function shortcuts(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    closeDrawers()
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && !modal.value?.open) {
    e.preventDefault()
    void choose('')
  }
}
function resized() {
  const w = window.innerWidth
  if (w >= 900 !== width.value >= 900) sidebar.value = w >= 900
  if (w >= 1180 !== width.value >= 1180) work.value = w >= 1180
  width.value = w
  resizeEditor()
}
watch(draft, () => void nextTick(resizeEditor))
onMounted(() => {
  window.addEventListener('resize', resized)
  window.addEventListener('keydown', shortcuts)
})
onBeforeUnmount(() => {
  window.removeEventListener('resize', resized)
  window.removeEventListener('keydown', shortcuts)
})
function toggleMenu(id: string) {
  menu.value = menu.value === id ? '' : id
}
function selectPanel(id: string) {
  panel.value = id
  traceId.value = ''
}
</script>

<template>
  <div class="shell" @click="dismiss">
    <div v-if="(sidebar && mobile) || (work && overlay)" class="scrim" @click="closeDrawers"></div>
    <aside class="sidebar" v-if="sidebar" aria-label="对话列表">
      <div class="brand">
        <img src="/mark.svg" width="32" height="32" alt="" />
        <span>Mini Agent</span>
        <button class="icon-button" title="收起对话列表" aria-label="收起对话列表" @click="toggleSidebar">
          <PanelLeft :size="18" />
        </button>
      </div>
      <button
        class="create-chat"
        aria-label="新建对话"
        aria-keyshortcuts="Control+k"
        @click="choose('')"
        :disabled="submitting || waiting"
      >
        <Plus :size="18" :stroke-width="2.2" />
        新建对话
        <kbd>Ctrl K</kbd>
      </button>
      <label class="filter">
        <Search :size="16" />
        <input type="search" aria-label="搜索对话" placeholder="搜索对话" v-model="filter" />
      </label>
      <nav class="sessions">
        <template v-for="[day, items] in groups" :key="day">
          <h4>{{ day }}</h4>
          <div
            v-for="s in items"
            :key="s.id"
            class="session-row"
            :class="{ selected: s.id === current, choosing: menu === s.id }"
          >
            <button class="session-open" :title="s.title" @click="choose(s.id)">
              <LoaderCircle class="spin" v-if="s.busy" :size="15" />
              <MessageSquare v-else :size="15" />
              <span>{{ s.title }}</span>
            </button>
            <button
              class="icon-button small more"
              title="对话选项"
              :aria-label="'对话选项 ' + s.title"
              @click.stop="toggleMenu(s.id)"
            >
              <Ellipsis :size="17" />
            </button>
            <div v-if="menu === s.id" class="popover session-menu">
              <button @click="request(s, 'rename')">
                <Pencil :size="14" />
                重命名
              </button>
              <button class="danger" @click="request(s, 'remove')" :disabled="!!s.busy">
                <Trash2 :size="14" />
                删除对话
              </button>
            </div>
          </div>
        </template>
        <template v-if="!groups.length">
          <h4>历史对话</h4>
          <div class="empty-sessions">
            <MessageSquareText :size="19" />
            <span>{{ filter ? '没有匹配的对话' : '还没有历史对话' }}</span>
          </div>
        </template>
      </nav>
      <div class="workspace">
        <span class="drive"><HardDrive :size="19" /></span>
        <div>
          <strong>本地工作区</strong>
          <small>会话独立保存</small>
        </div>
        <span
          class="status-dot"
          :class="{ off: !online || !health?.ok }"
          :title="online ? '服务已连接' : '连接中断'"
        ></span>
      </div>
    </aside>
    <main class="main">
      <header class="top">
        <button
          v-if="!sidebar"
          class="icon-button"
          title="对话列表"
          aria-label="对话列表"
          @click="toggleSidebar"
        >
          <PanelLeft :size="19" />
        </button>
        <h1 :title="title">{{ title }}</h1>
        <div class="toolbar">
          <button v-if="!online" class="textbtn danger" @click="sync">
            <RefreshCw :size="14" />
            刷新进度
          </button>
          <span v-else class="model" :class="{ inactive: !health?.configured }">
            <i class="status-dot" :class="{ off: !health?.configured }"></i>
            {{ health?.configured ? health.model : '模型未连接' }}
          </span>
          <span class="rule"></span>
          <button
            class="work-toggle"
            :aria-pressed="work"
            title="切换工作台"
            aria-label="切换工作台"
            @click="toggleWork"
          >
            <PanelRight :size="17" />
            <span>工作台</span>
          </button>
        </div>
      </header>
      <div ref="scroll" class="conversation" :class="{ empty: !runs.length }" @scroll.passive="onScroll">
        <div v-if="loading" class="loading">
          <LoaderCircle class="spin" :size="22" />
          正在打开对话
        </div>
        <div v-else-if="!runs.length" class="welcome">
          <svg class="mascot" viewBox="0 0 152 112" role="img" aria-label="Mini Agent 助手">
            <defs>
              <linearGradient id="shell" x2=".75" y2="1">
                <stop stop-color="#fff" />
                <stop offset=".6" stop-color="#f4f4ff" />
                <stop offset="1" stop-color="#c6c5fc" />
              </linearGradient>
              <linearGradient id="face" x2=".75" y2="1">
                <stop stop-color="#9086ff" />
                <stop offset="1" stop-color="#5846df" />
              </linearGradient>
              <linearGradient id="side" x2="0" y2="1">
                <stop stop-color="#bdb9ff" />
                <stop offset="1" stop-color="#7160f6" />
              </linearGradient>
              <radialGradient id="shade">
                <stop stop-color="#d8d4ff" stop-opacity=".7" />
                <stop offset="1" stop-color="#efeaff" stop-opacity="0" />
              </radialGradient>
            </defs>
            <ellipse cx="76" cy="101" rx="42" ry="7" fill="url(#shade)" />
            <g transform="rotate(-6 76 57)">
              <path d="M76 32V21" stroke="#9387fb" stroke-width="3.5" stroke-linecap="round" />
              <circle cx="76" cy="17" r="5.5" fill="url(#side)" />
              <circle cx="74.8" cy="15.7" r="1.7" fill="#fff" opacity=".55" />
              <rect x="29" y="45" width="13" height="24" rx="6.5" fill="url(#side)" />
              <rect x="110" y="45" width="13" height="24" rx="6.5" fill="url(#side)" />
              <rect
                x="36"
                y="27"
                width="80"
                height="61"
                rx="26"
                fill="url(#shell)"
                stroke="#DAD7FE"
                stroke-width="1.4"
              />
              <rect x="45" y="37" width="62" height="40" rx="18" fill="url(#face)" />
              <path
                d="M52 47Q57 40 68 41"
                stroke="#b8b1ff"
                stroke-width="2"
                fill="none"
                stroke-linecap="round"
                opacity=".63"
              />
              <g fill="#fff">
                <rect x="60" y="49" width="5.6" height="13" rx="3" />
                <rect x="86" y="49" width="5.6" height="13" rx="3" />
              </g>
              <path
                d="M71 62q5 6 10 0"
                fill="none"
                stroke="#fff"
                stroke-width="2.4"
                stroke-linecap="round"
              />
            </g>
            <path d="M123 11Q124 22 134 23Q124 24 123 35Q122 24 112 23Q122 22 123 11" fill="#9b91fb" />
            <path d="M22 23Q23 31 30 32Q23 33 22 40Q21 33 14 32Q21 31 22 23" fill="#fcc870" />
            <circle cx="134" cy="67" r="2.7" fill="#d2cbff" />
            <circle cx="29" cy="81" r="2.1" fill="#c9c2fc" />
          </svg>
          <h2>今天想做点什么？</h2>
          <p>查信息、读文档、管待办，从一个问题开始。</p>
          <div class="suggestions">
            <button v-for="s in suggestions" :key="s.type" type="button" @click="setDraft(s.prompt)">
              <div class="card-head">
                <span :class="['tile', s.type]"><component :is="s.icon" :size="19" /></span>
                <ArrowUpRight :size="15" />
              </div>
              <strong>{{ s.title }}</strong>
              <small>{{ s.note }}</small>
            </button>
          </div>
        </div>
        <div v-else class="thread">
          <button v-if="view?.more" class="older" :disabled="paging" @click="older">
            {{ paging ? '正在读取…' : '加载更早的消息' }}
          </button>
          <Message
            v-for="row in runs"
            :key="row.id"
            :row="row"
            @trace="displayTrace(row)"
            @cancel="cancel(row)"
            @edit="setDraft(row.question)"
            @notice="notify"
          />
        </div>
      </div>
      <div class="composer-wrap">
        <button v-if="!stick && runs.length" title="跳到最新" class="to-bottom" @click="scrollDown">
          <ArrowDown :size="16" />
        </button>
        <div v-if="health && !health.configured" class="alert">
          <CircleAlert :size="16" />
          请配置 DeepSeek 密钥并重启服务。仍可手动管理待办。
        </div>
        <form class="composer" @submit.prevent="submit">
          <textarea
            ref="editor"
            v-model="draft"
            aria-label="消息"
            maxlength="4000"
            rows="1"
            @keydown="keydown"
            :disabled="submitting || loading"
            :placeholder="busy ? '继续输入，发送后将在当前任务后处理…' : '给 Mini Agent 发消息…'"
          ></textarea>
          <div class="composer-actions">
            <small v-if="draft.length > 3500">{{ draft.length }} / 4000</small>
            <button
              v-if="busy"
              type="button"
              title="停止任务"
              aria-label="停止任务"
              class="stop"
              @click="cancel(firstActive)"
            >
              <Square fill="currentColor" :size="13" />
            </button>
            <button
              v-if="!busy || draft.trim()"
              type="submit"
              class="send"
              :disabled="!draft.trim() || !health?.configured || submitting || loading || waiting"
              :title="busy ? '加入队列' : '发送'"
              aria-label="发送"
            >
              <LoaderCircle v-if="submitting" class="spin" :size="18" />
              <ArrowUp v-else :size="20" :stroke-width="2.4" />
            </button>
          </div>
        </form>
        <p class="composer-hint">
          <span>Enter 发送</span>
          <i></i>
          <span>Shift + Enter 换行</span>
        </p>
      </div>
    </main>
    <aside class="workbench" v-if="work" aria-label="会话工作台">
      <div class="tabs">
        <button
          v-for="tab in panels"
          :key="tab.key"
          :class="{ chosen: panel === tab.key }"
          :aria-pressed="panel === tab.key"
          @click="selectPanel(tab.key)"
        >
          <component :is="tab.icon" :size="16" />
          {{ tab.title }}
        </button>
        <button v-if="overlay" class="icon-button small" aria-label="关闭工作台" @click="work = false">
          <X :size="17" />
        </button>
      </div>
      <div class="work-scroll" :key="panel + current">
        <TodoPanel
          v-if="panel === 'todos'"
          :items="todos"
          :disabled="busy || loading || submitting || waiting"
          :apply="todo"
        />
        <Inspector
          v-else
          :panel="panel"
          :row="focusRow"
          :view="view"
          :health="health"
          @latest="traceId = ''"
          @notice="notify"
          @jump="jump"
        />
      </div>
    </aside>
    <dialog ref="modal" class="sheet">
      <form @submit.prevent="confirmAction">
        <div class="section-title">
          <h3>{{ operation === 'remove' ? '删除对话' : '重命名对话' }}</h3>
          <button type="button" class="icon-button small" @click="modal?.close()">
            <X :size="17" />
          </button>
        </div>
        <input
          v-if="operation === 'rename'"
          ref="nameInput"
          v-model="newTitle"
          maxlength="80"
          aria-label="对话标题"
          required
        />
        <p v-else>
          确定删除“{{ target?.title }}”？本会话的消息、待办、记忆和执行记录都会删除，无法撤销。
        </p>
        <div class="buttons">
          <button type="button" class="btn" @click="modal?.close()">取消</button>
          <button
            type="submit"
            class="btn"
            :class="operation === 'remove' ? 'destructive' : 'primary'"
            :disabled="confirming || (operation === 'rename' && !newTitle.trim())"
          >
            {{ operation === 'rename' ? '保存' : '确认删除' }}
          </button>
        </div>
      </form>
    </dialog>
    <div class="toast" v-if="error" role="alert">
      {{ error }}
      <button @click="error = ''" aria-label="关闭消息"><X :size="14" /></button>
    </div>
  </div>
</template>
