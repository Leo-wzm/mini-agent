<script setup lang="ts">
import { computed, ref } from 'vue'
import { Check, Plus, CalendarDays, Trash2, Pencil, ArrowUp, CalendarPlus, X } from 'lucide-vue-next'
import { type Todo } from './api'
const props = defineProps<{
  items: Todo[]
  disabled: boolean
  apply: (input: Record<string, unknown>) => Promise<boolean>
}>()
const entry = ref('')
const due = ref('')
const edit = ref('')
const edited = ref('')
const newDate = ref('')
const dateVisible = ref(false)
const deleting = ref('')
const open = computed(() => props.items.filter((t) => !t.done))
const done = computed(() => props.items.filter((t) => t.done))
function begin(item: Todo) {
  deleting.value = ''
  edit.value = item.id
  edited.value = item.title
  newDate.value = item.due?.length === 10 ? item.due + 'T00:00' : item.due || ''
}
async function add() {
  if (!entry.value.trim()) return
  if (await props.apply({ action: 'create', title: entry.value.trim(), due: due.value || null })) {
    entry.value = ''
    due.value = ''
    dateVisible.value = false
  }
}
async function save(item: Todo) {
  if (!edited.value.trim()) return
  const date = newDate.value === item.due + 'T00:00' ? item.due : newDate.value || null
  if (await props.apply({ action: 'update', id: item.id, title: edited.value.trim(), due: date }))
    edit.value = ''
}
async function remove(item: Todo) {
  if (await props.apply({ action: 'delete', id: item.id })) deleting.value = ''
}
function dateText(date: string) {
  return date.replace('T', ' ')
}
function toggleDate() {
  dateVisible.value = !dateVisible.value
  if (!dateVisible.value) due.value = ''
}
</script>
<template>
  <section class="todo-pane panel-inner">
    <div class="section-title">
      <h3>会话待办</h3>
      <span v-if="items.length" class="count">{{ done.length }} / {{ items.length }} 已完成</span>
    </div>
    <div class="meter todo-progress" v-if="items.length">
      <div :style="{ width: (done.length / items.length) * 100 + '%' }"></div>
    </div>
    <form class="todo-create" @submit.prevent="add">
      <div class="input-group">
        <Plus :size="17" />
        <input
          v-model="entry"
          aria-label="添加待办"
          placeholder="添加待办…"
          maxlength="160"
          :disabled="disabled"
        />
        <button
          type="button"
          class="icon-button small"
          :aria-pressed="dateVisible"
          title="设置日期"
          @click="toggleDate"
        >
          <CalendarPlus :size="16" />
        </button>
        <button
          v-if="entry.trim()"
          type="submit"
          title="保存待办"
          class="icon-button mini-save"
          :disabled="disabled"
        >
          <ArrowUp :size="14" />
        </button>
      </div>
      <input
        v-if="dateVisible"
        v-model="due"
        class="date-input"
        aria-label="待办时间"
        type="datetime-local"
      />
    </form>
    <div class="empty-panel" v-if="!items.length">
      <svg width="112" height="94" viewBox="0 0 112 94" aria-hidden="true">
        <ellipse cx="56" cy="83" rx="36" ry="5" fill="#F0F1F7" />
        <g transform="rotate(10 56 46)">
          <rect
            x="40"
            y="15"
            width="46"
            height="59"
            rx="7"
            fill="#EEEFFD"
            stroke="#D8D9EE"
            stroke-width="1.4"
          />
        </g>
        <rect
          x="26"
          y="18"
          width="51"
          height="60"
          rx="7"
          fill="white"
          stroke="#CBCFE2"
          stroke-width="1.5"
        />
        <rect
          x="40"
          y="13"
          width="22"
          height="10"
          rx="4"
          fill="#E3E3FD"
          stroke="#C9C9F6"
          stroke-width="1.5"
        />
        <path d="M48 12a4 4 0 0 1 8 0" fill="none" stroke="#C6C5E6" stroke-width="2" />
        <g fill="none" stroke-linecap="round" stroke-width="2">
          <path d="M36 37l2 2 4-5m-6 15 2 2 4-5" stroke="#897FED" />
          <path d="M49 37h17M49 49h13M49 61h16" stroke="#D7DBE8" />
          <rect x="36" y="58" width="6" height="6" rx="1.5" stroke="#D7DBE8" stroke-width="1.5" />
        </g>
        <circle cx="76" cy="68" r="12" fill="#8980F0" stroke="white" stroke-width="3" />
        <path
          d="m71.5 68 3 3 6-6"
          fill="none"
          stroke="white"
          stroke-width="2.2"
          stroke-linejoin="round"
          stroke-linecap="round"
        />
        <path
          d="M16 28h6m-3-3v6M88 12h7m-3.5-3.5v7"
          stroke="#C7C5F8"
          stroke-width="1.7"
          stroke-linecap="round"
        />
      </svg>
      <h4>还没有待办</h4>
      <p>在这里添加，或直接在对话中告诉我。</p>
    </div>
    <template v-for="(group, i) in [open, done]" :key="i">
      <h4 v-if="i && group.length" class="subheading">已完成 · {{ group.length }}</h4>
      <div v-for="task in group" class="todo-item" :key="task.id" :class="{ done: task.done }">
        <form v-if="edit === task.id" class="edit-todo" @submit.prevent="save(task)">
          <input v-model="edited" aria-label="修改标题" maxlength="160" required />
          <input v-model="newDate" aria-label="修改日期" type="datetime-local" />
          <div class="buttons">
            <button type="button" class="btn" @click="edit = ''">取消</button>
            <button class="btn primary" :disabled="disabled || !edited.trim()">保存</button>
          </div>
        </form>
        <template v-else>
          <button
            class="checkbox"
            :aria-checked="task.done"
            role="checkbox"
            :aria-label="task.title"
            :disabled="disabled"
            @click="apply({ action: 'update', id: task.id, done: !task.done })"
          >
            <Check v-if="task.done" :size="12" :stroke-width="3" />
          </button>
          <div class="task-text">
            <span>{{ task.title }}</span>
            <small v-if="task.due">
              <CalendarDays :size="12" />
              {{ dateText(task.due) }}
            </small>
          </div>
          <div v-if="deleting === task.id" class="inline-delete">
            <button class="textbtn danger" :disabled="disabled" @click="remove(task)">确认删除</button>
            <button class="icon-button small" title="取消" @click="deleting = ''">
              <X :size="14" />
            </button>
          </div>
          <div v-else class="item-actions">
            <button class="icon-button small" title="编辑待办" @click="begin(task)" :disabled="disabled">
              <Pencil :size="14" />
            </button>
            <button
              class="icon-button small danger"
              title="删除待办"
              @click="deleting = task.id"
              :disabled="disabled"
            >
              <Trash2 :size="14" />
            </button>
          </div>
        </template>
      </div>
    </template>
    <p v-if="items.length" class="fine-print">仅当前会话可见 · 日期用于记录，不会推送提醒</p>
  </section>
</template>
