<script setup lang="ts">
import {
  AlertTriangle,
  MessageSquareText,
  RefreshCw,
  Send,
  Terminal,
  Zap
} from 'lucide-vue-next'
import { onMounted, onUnmounted, ref } from 'vue'
import { useBotState } from '@/composables/useBotState'
import { api, formatApiError, type DialogueTurnResult, type LogEntry } from '@/services/api'

const { showToast, refreshAll } = useBotState()

const query = ref('带我去前台')
const testing = ref(false)
const testError = ref('')
const result = ref<DialogueTurnResult | null>(null)
const logs = ref<LogEntry[]>([])
const logsError = ref('')
const loadingLogs = ref(false)
const level = ref('ALL')
const autoRefresh = ref(true)
let timer: number | undefined

const levels = ['ALL', 'INFO', 'WARNING', 'ERROR']
const presets = [
  '带我去前台',
  '带我去嘉咖啡西餐厅',
  '带我去云禾中餐厅',
  '带我去禾小馆',
  '带我去曜大堂吧',
  '带我去中餐包厢',
  '带我去云顶包厢',
  '带我去12号包厢',
  '一楼会议室在哪里',
  '12楼餐厅怎么走',
  '早餐几点',
  '不要带我去前台',
  '带我去南湖厅',
  '比心',
  '取消带路',
  'Take me to front desk',
  'フロントへ案内してください'
]

async function runTest(text?: string) {
  const target = (text ?? query.value).trim()
  if (!target) {
    showToast('请输入测试语句', 'warn')
    return
  }
  query.value = target
  testing.value = true
  testError.value = ''
  try {
    result.value = await api.testDialogue(target, 'web-debug')
    await Promise.all([loadLogs(), refreshAll(true)])
  } catch (err) {
    testError.value = formatApiError(err)
    showToast(`对话测试失败：${testError.value}`, 'error')
  } finally {
    testing.value = false
  }
}

let logTicket = 0

async function loadLogs() {
  const id = ++logTicket
  loadingLogs.value = true
  try {
    const res = await api.getLogs(120, level.value)
    if (id !== logTicket) return
    logs.value = res.logs.slice().reverse()
    logsError.value = ''
  } catch (err) {
    if (id !== logTicket) return
    logsError.value = formatApiError(err)
  } finally {
    if (id === logTicket) loadingLogs.value = false
  }
}

function selectLevel(nextLevel: string) {
  level.value = nextLevel
  void loadLogs()
}

onMounted(() => {
  void loadLogs()
  timer = window.setInterval(() => {
    if (autoRefresh.value) void loadLogs()
  }, 2500)
})

onUnmounted(() => {
  logTicket++
  window.clearInterval(timer)
})
</script>

<template>
  <div class="space-y-5">
    <div class="rounded-2xl border border-nanhu-border bg-white px-4 py-3 text-xs text-nanhu-ink-muted">
      当前处于工程诊断视图（已从面向宾客与评审的主导航隐藏）。
    </div>

    <!-- Dual-Channel Dialogue Test Panel -->
    <section class="nanhu-card p-5 sm:p-6">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
            <MessageSquareText class="h-4 w-4" />
          </span>
          <h2 class="panel-heading">双通道语音对话调试台（快通道 &lt;50ms / 慢通道前缀缓存）</h2>
        </div>
        <span class="inline-flex items-center gap-1 rounded-full bg-nanhu-mist px-2.5 py-0.5 text-[11px] font-medium text-nanhu-jade">
          <Zap class="h-3 w-3" />
          中 / 英 / 日 / 韩四语验证
        </span>
      </div>

      <div class="mt-3.5 flex flex-wrap gap-1.5">
        <button
          v-for="p in presets"
          :key="p"
          type="button"
          :disabled="testing"
          class="rounded-lg border border-nanhu-celadon bg-nanhu-mist/60 px-2.5 py-1 text-xs font-medium text-nanhu-jade transition hover:border-nanhu-gold hover:bg-nanhu-gold-wash/60 hover:text-nanhu-gold-dark disabled:opacity-50"
          @click="runTest(p)"
        >
          {{ p }}
        </button>
      </div>

      <form class="mt-3.5 flex flex-wrap gap-2 sm:flex-nowrap" @submit.prevent="runTest()">
        <input
          v-model="query"
          class="min-w-0 flex-1 rounded-xl border border-nanhu-border bg-[#fbfcfc] px-3.5 py-2 text-sm text-nanhu-ink focus:border-nanhu-gold focus:bg-white focus:outline-none"
          placeholder="输入四语测试句，例如：带我去前台 / breakfast hours / 不要带我去前台"
        />
        <button
          type="submit"
          :disabled="testing"
          class="inline-flex shrink-0 items-center gap-1.5 rounded-xl bg-nanhu-jade px-4 py-2 text-sm font-semibold text-white shadow-sm transition hover:bg-nanhu-jade-mid disabled:opacity-50"
        >
          <Send class="h-4 w-4" />
          {{ testing ? '测试中…' : '发送测试' }}
        </button>
      </form>

      <div
        v-if="testError"
        class="mt-3 flex items-center gap-2 rounded-xl border border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash px-3.5 py-2.5 text-xs font-medium text-nanhu-cinnabar"
      >
        <AlertTriangle class="h-4 w-4 shrink-0" />
        <span>{{ testError }}</span>
      </div>

      <div
        v-if="result"
        class="mt-4 overflow-auto rounded-2xl border border-nanhu-jade/30 bg-[#0c2927] p-4 font-mono text-xs text-[#e9f5f0] shadow-inner"
      >
        <div class="flex flex-wrap items-center gap-2 border-b border-white/10 pb-2.5">
          <span
            class="rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
            :class="result.channel === 'fast' ? 'bg-nanhu-gold-light/20 text-nanhu-gold-light' : 'bg-emerald-400/20 text-emerald-200'"
          >
            channel: {{ result.channel }}
          </span>
          <span class="rounded-full bg-white/10 px-2.5 py-0.5 text-[11px]">intent: {{ result.intent }}</span>
          <span v-if="result.faq_id" class="rounded-full bg-white/10 px-2.5 py-0.5 text-[11px]">
            {{ result.faq_id === 'breakfast_hours' ? 'FAQ 055' : result.faq_id.replace(/^faq_/, 'FAQ ') }}
          </span>
          <span class="rounded-full bg-white/10 px-2.5 py-0.5 text-[11px] uppercase">lang: {{ result.lang }}</span>
          <span class="rounded-full bg-white/10 px-2.5 py-0.5 text-[11px] tabular-nums">
            elapsed: {{ result.elapsed_ms }}ms
          </span>
          <span
            v-if="result.cached_tokens != null"
            class="rounded-full bg-emerald-400/15 px-2.5 py-0.5 text-[11px] tabular-nums text-emerald-200"
          >
            cached_tokens: {{ result.cached_tokens }}
          </span>
        </div>

        <div class="mt-3 space-y-1.5 leading-relaxed">
          <div class="text-white/75">
            <span class="text-nanhu-gold-light">normalized:</span> {{ result.normalized_text }}
          </div>
          <div class="text-emerald-200">
            <span class="font-semibold text-nanhu-gold-light">reply:</span> {{ result.reply || '(空回复)' }}
          </div>
          <div v-if="result.tool_calls?.length" class="text-sky-200">
            <span class="text-nanhu-gold-light">tool_calls:</span> {{ JSON.stringify(result.tool_calls) }}
          </div>
          <div v-if="result.tool_results?.length" class="text-amber-200">
            <span class="text-nanhu-gold-light">tool_results:</span> {{ JSON.stringify(result.tool_results) }}
          </div>
        </div>
      </div>
    </section>

    <!-- Live Redacted Logs Panel -->
    <section class="nanhu-card p-5 sm:p-6">
      <div class="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div class="flex items-center gap-2">
          <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
            <Terminal class="h-4 w-4" />
          </span>
          <div>
            <h2 class="panel-heading">实时脱敏日志（保留完整 traceback，仅隐藏密钥）</h2>
          </div>
        </div>

        <div class="flex flex-wrap items-center gap-2 text-xs">
          <div class="inline-flex rounded-lg border border-nanhu-border bg-nanhu-paper p-0.5">
            <button
              v-for="lv in levels"
              :key="lv"
              type="button"
              class="rounded-md px-2.5 py-1 text-[11px] font-semibold transition"
              :class="level === lv ? 'bg-nanhu-jade text-white shadow-xs' : 'text-nanhu-ink-muted hover:text-nanhu-jade'"
              @click="selectLevel(lv)"
            >
              {{ lv }}
            </button>
          </div>

          <label class="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-nanhu-border bg-white px-2.5 py-1 font-medium text-nanhu-ink-muted">
            <input v-model="autoRefresh" type="checkbox" class="rounded text-nanhu-jade" />
            自动刷新
          </label>

          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-lg border border-nanhu-border bg-white px-2.5 py-1 font-semibold text-nanhu-jade transition hover:bg-nanhu-mist"
            @click="loadLogs"
          >
            <RefreshCw class="h-3.5 w-3.5" :class="loadingLogs ? 'animate-spin' : ''" />
            刷新
          </button>
        </div>
      </div>

      <div
        v-if="logsError"
        class="mb-3 flex items-center gap-2 rounded-xl border border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash px-3.5 py-2 text-xs text-nanhu-cinnabar"
      >
        <AlertTriangle class="h-4 w-4 shrink-0" />
        <span>日志拉取失败：{{ logsError }}</span>
      </div>

      <div class="max-h-[26rem] space-y-1 overflow-auto rounded-2xl border border-nanhu-jade/25 bg-[#0a211f] p-4 font-mono text-xs text-[#dcebe6]">
        <div v-if="!logs.length" class="py-6 text-center text-[#7ea199]">暂无匹配级别的日志记录</div>
        <div v-for="(entry, idx) in logs" :key="`${entry.ts}-${idx}`" class="leading-relaxed">
          <span class="tabular-nums text-[#7ea199]">{{ entry.ts }}</span>
          <span
            class="mx-1.5 font-semibold"
            :class="
              entry.level === 'ERROR' || entry.level === 'CRITICAL'
                ? 'text-red-400'
                : entry.level === 'WARNING'
                  ? 'text-nanhu-gold-light'
                  : 'text-emerald-300'
            "
          >{{ entry.level }}</span>
          <span class="text-teal-300">[{{ entry.logger }}]</span>
          <span class="ml-1 text-[#eef7f4]">{{ entry.message }}</span>
          <pre v-if="entry.traceback" class="mt-1 whitespace-pre-wrap pl-4 text-red-300">{{ entry.traceback }}</pre>
        </div>
      </div>
    </section>
  </div>
</template>
