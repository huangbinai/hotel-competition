<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { api, type DialogueTurnResult, type LogEntry } from '@/services/api'

const query = ref('带我去前台')
const testing = ref(false)
const result = ref<DialogueTurnResult | null>(null)
const logs = ref<LogEntry[]>([])
const level = ref('ALL')
const autoRefresh = ref(true)
let timer: number | undefined

const presets = ['带我去前台', '带我去全日餐厅', '早餐几点', '不要带我去前台', '带我去南湖厅', '比心', '取消带路']

async function runTest(text?: string) {
  const target = (text ?? query.value).trim()
  if (!target) return
  query.value = target
  testing.value = true
  try {
    result.value = await api.testDialogue(target, 'web-debug')
    await loadLogs()
  } finally {
    testing.value = false
  }
}

async function loadLogs() {
  const res = await api.getLogs(120, level.value)
  logs.value = res.logs.slice().reverse()
}

onMounted(() => {
  void loadLogs()
  timer = window.setInterval(() => {
    if (autoRefresh.value) void loadLogs()
  }, 2000)
})

onUnmounted(() => {
  window.clearInterval(timer)
})
</script>

<template>
  <div class="space-y-5">
    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <h2 class="font-semibold mb-3">双通道语音对话调试台（快通道 &lt;50ms / 慢通道前缀缓存）</h2>
      <div class="flex flex-wrap gap-1.5 mb-3">
        <button
          v-for="p in presets"
          :key="p"
          @click="runTest(p)"
          class="px-2.5 py-1 rounded bg-slate-100 hover:bg-amber-100 text-xs text-slate-700"
        >
          {{ p }}
        </button>
      </div>
      <div class="flex gap-2">
        <input
          v-model="query"
          @keyup.enter="runTest()"
          class="flex-1 px-3 py-2 border rounded-lg text-sm"
          placeholder="输入四语测试句，例如：带我去前台 / breakfast hours / 不要带我去前台"
        />
        <button
          :disabled="testing"
          @click="runTest()"
          class="px-4 py-2 rounded-lg bg-amber-600 text-white text-sm font-medium hover:bg-amber-700 disabled:opacity-50"
        >
          {{ testing ? '测试中…' : '发送测试' }}
        </button>
      </div>
      <div v-if="result" class="mt-3 p-3 rounded-lg bg-slate-900 text-slate-100 text-xs font-mono space-y-1 overflow-auto">
        <div>
          channel=<b class="text-amber-400">{{ result.channel }}</b> ·
          intent=<b>{{ result.intent }}</b> ·
          lang=<b>{{ result.lang }}</b> ·
          elapsed=<b>{{ result.elapsed_ms }}ms</b>
        </div>
        <div>normalized: {{ result.normalized_text }}</div>
        <div class="text-emerald-300">reply: {{ result.reply }}</div>
        <div v-if="result.tool_results?.length">tools: {{ JSON.stringify(result.tool_results) }}</div>
      </div>
    </section>

    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
        <h2 class="font-semibold">实时脱敏日志（保留完整 traceback，仅隐藏密钥）</h2>
        <div class="flex items-center gap-2 text-xs">
          <select v-model="level" @change="loadLogs" class="px-2 py-1 border rounded">
            <option value="ALL">ALL</option>
            <option value="INFO">INFO</option>
            <option value="WARNING">WARNING</option>
            <option value="ERROR">ERROR</option>
          </select>
          <label class="inline-flex items-center gap-1">
            <input type="checkbox" v-model="autoRefresh" /> 自动刷新
          </label>
          <button @click="loadLogs" class="px-2.5 py-1 rounded bg-slate-100 hover:bg-slate-200">刷新</button>
        </div>
      </div>
      <div class="bg-slate-950 text-slate-200 rounded-lg p-3 font-mono text-xs max-h-96 overflow-auto space-y-1">
        <div v-if="!logs.length" class="text-slate-500">暂无日志</div>
        <div v-for="(entry, idx) in logs" :key="idx">
          <span class="text-slate-500">{{ entry.ts }}</span>
          <span
            class="mx-1.5 font-semibold"
            :class="
              entry.level === 'ERROR' || entry.level === 'CRITICAL'
                ? 'text-red-400'
                : entry.level === 'WARNING'
                  ? 'text-amber-400'
                  : 'text-emerald-400'
            "
          >{{ entry.level }}</span>
          <span class="text-sky-300">[{{ entry.logger }}]</span>
          {{ entry.message }}
          <pre v-if="entry.traceback" class="text-red-300 pl-4 whitespace-pre-wrap">{{ entry.traceback }}</pre>
        </div>
      </div>
    </section>
  </div>
</template>
