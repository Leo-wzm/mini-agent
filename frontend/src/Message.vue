<script setup lang="ts">
import { computed, ref } from 'vue'
import MarkdownIt from 'markdown-it'
import {
  LoaderCircle,
  ChevronRight,
  Check,
  Copy,
  TriangleAlert,
  ArrowUpRight,
  CheckCheck,
} from 'lucide-vue-next'
import { steps, active, label, timeOf, type Run } from './api'
const props = defineProps<{ row: Run }>()
const emit = defineEmits<{ trace: []; cancel: []; edit: []; notice: [string] }>()
const md = new MarkdownIt({ html: false, linkify: true, breaks: true })
md.disable('image')
md.renderer.rules.link_open = (tokens, i, options, _env, self) => {
  tokens[i].attrSet('target', '_blank')
  tokens[i].attrSet('rel', 'noopener noreferrer')
  return self.renderToken(tokens, i, options)
}
const answer = computed(() => md.render(props.row.answer))
const calls = computed(() => steps(props.row))
const live = computed(() => active(props.row))
const copied = ref(false)
const hint = computed(() => {
  if (props.row.status === 'queued') return '等待上一条消息完成'
  const lastCall = calls.value.at(-1)
  if (lastCall && !lastCall.end) return lastCall.start.body.purpose || label(lastCall.start.body.name)
  return props.row.steps > 1 ? '正在整理结果' : '正在处理'
})
async function copy() {
  try {
    await navigator.clipboard.writeText(props.row.answer)
    copied.value = true
    setTimeout(() => (copied.value = false), 1700)
  } catch {
    emit('notice', '浏览器未允许复制，请选择文本手动复制')
  }
}
</script>
<template>
  <article class="turn" :data-run="row.id">
    <div class="question">{{ row.question }}</div>
    <div class="reply">
      <img class="avatar" src="/mark.svg" alt="Mini Agent" />
      <div class="response">
        <div class="response-heading">
          <strong>Mini Agent</strong>
          <span>{{ timeOf(row.created) }}</span>
        </div>
        <button v-if="calls.length" class="tool-row" @click="emit('trace')" title="查看本次工具调用">
          <span v-for="t in calls" :key="t.start.seq" class="tool-tag">
            <TriangleAlert v-if="t.end?.body.ok === false" class="warn" :size="13" />
            <LoaderCircle v-else-if="!t.end && live" class="spin" :size="13" />
            <Check v-else-if="t.end?.body.ok" :size="13" />
            {{ label(t.start.body.name) }}
          </span>
          <ChevronRight :size="14" />
        </button>
        <div v-if="row.answer" class="markdown" v-html="answer"></div>
        <div v-if="live && !row.answer" class="thinking">
          <span class="dot-pulse"></span>
          {{ hint }}
          <button v-if="row.status === 'queued'" class="textbtn" @click="emit('cancel')">取消排队</button>
        </div>
        <div v-if="row.error" class="problem">
          <TriangleAlert :size="15" />
          <span>{{ row.error }}</span>
          <button class="textbtn" @click="emit('edit')">重新编辑</button>
        </div>
        <div class="reply-actions" v-if="!live">
          <button
            v-if="row.answer"
            class="icon-button small"
            @click="copy"
            :title="copied ? '已复制' : '复制回答'"
            aria-label="复制回答"
          >
            <CheckCheck v-if="copied" :size="15" />
            <Copy v-else :size="15" />
          </button>
          <button class="textbtn trace-link" @click="emit('trace')">
            执行记录
            <ArrowUpRight :size="13" />
          </button>
        </div>
      </div>
    </div>
  </article>
</template>
