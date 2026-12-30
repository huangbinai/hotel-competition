<script setup lang="ts">
import { AlarmClock, CalendarDays, Check, Clock3, Pause, Play, Plus, Trash2, X } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useBotState } from '@/composables/useBotState'
import { api, formatApiError, type ProgramRecord, type ProgramSchedule, type SchedulerStatus } from '@/services/api'

const props = defineProps<{ programs: ProgramRecord[] }>()
const { programEvent, showToast, health } = useBotState()
const rows = ref<ProgramSchedule[]>([])
const scheduler = ref<SchedulerStatus | null>(null)
const busy = ref(false)
const loading = ref(true)
const failure = ref('')
const loadError = ref('')
const selected = ref('')
const revision = ref<number>()
const frequency = ref<'once' | 'daily' | 'weekly'>('once')
const weekdays = ref([6])
const fallbackStatic = ref(true)
const busyWaitSec = ref(120)
const bufferSec = ref(0)
const days = ['日', '一', '二', '三', '四', '五', '六']
const dayOrder = [1, 2, 3, 4, 5, 6, 0]
const expanded = ref(false)
const date = ref('')
const time = ref('')
const now = ref(Date.now())
let clockTimer: number
let pollTimer: number
let epoch = 0

const available = computed(() => props.programs.filter(p => !p.is_template && !p.invalid && p.review_state !== 'pending'))
const selectedProgram = computed(() => available.value.find(p => p.program_id === selected.value))
const reserved = computed(() => {
  const show = selectedProgram.value
  if (!show) return 0
  return Math.ceil((fallbackStatic.value && show.has_motion ? show.fallback_duration_sec ?? show.duration_sec :
    show.duration_sec) + bufferSec.value)
})
const outdated = computed(() => selectedProgram.value && selectedProgram.value.revision !== revision.value)
const upcoming = computed(() => rows.value.filter(s => s.enabled).sort((a, b) => String(a.next_run_at).localeCompare(String(b.next_run_at))))
const pausedRows = computed(() => rows.value.filter(s => !s.enabled && s.last_status !== 'missed' && !(s.run_at && s.last_fired_at)))
const missed = computed(() => rows.value.filter(s => s.last_status === 'missed'))
const nextSchedule = computed(() => upcoming.value.find(s => Date.parse(s.next_run_at || '') > now.value) || null)
const imminentSchedule = computed(() => {
  const row = nextSchedule.value
  if (!row || !row.next_run_at) return null
  const remainingMs = Date.parse(row.next_run_at) - now.value
  if (remainingMs > 0 && remainingMs <= 600_000) return { row, remainingMs }
  return null
})
const beijing = (ms: number) => new Date(ms + 8 * 3600_000).toISOString().slice(0, 16)
const format = (iso?: string | null) => iso && Number.isFinite(Date.parse(iso)) ? beijing(Date.parse(iso)).replace('T', ' ') : '待核对'
const formatCountdown = (ms: number) => {
  const sec = Math.max(0, Math.floor(ms / 1000))
  const h = Math.floor(sec / 3600)
  const m = Math.floor((sec % 3600) / 60)
  const s = sec % 60
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}
const canArm = (row: ProgramSchedule) => {
  const diff = Date.parse(row.next_run_at || '') - now.value
  return diff > 0 && diff <= 600_000
}
function recurrence(row: ProgramSchedule) {
  if (row.run_at) return '单次'
  const parts = (row.cron_expr || '').split(/\s+/)
  if (parts.length !== 5 || parts[2] !== '*' || parts[3] !== '*') return `自定义 ${row.cron_expr}`
  const day = parts[4]
  if (day === '*') return '每日'
  if (!/^[0-7](,[0-7])*$/.test(day)) return `自定义 ${row.cron_expr}`
  const selectedDays = day.split(',').map(n => Number(n) % 7)
  return '每周' + dayOrder.filter(n => selectedDays.includes(n)).map(n => days[n]).join('、')
}

async function load() {
  const request = ++epoch
  try {
    const data = await api.getSchedules()
    if (request === epoch) {
      rows.value = data.schedules || []
      scheduler.value = data.scheduler || null
      loadError.value = ''
    }
  } catch (err) {
    if (request === epoch) loadError.value = `无法更新排期 · ${formatApiError(err)}`
  } finally {
    if (request === epoch) loading.value = false
  }
}

function open(id = '') {
  expanded.value = true
  failure.value = ''
  selected.value = id || available.value[0]?.program_id || ''
  revision.value = selectedProgram.value?.revision
  fallbackStatic.value = true
  busyWaitSec.value = 120
  bufferSec.value = selectedProgram.value?.has_wait ? 60 : 0
  const [d, t] = beijing(Date.now() + 15 * 60000).split('T')
  date.value = d
  time.value = t
  frequency.value = 'once'
}

async function submit() {
  if (busy.value) return
  failure.value = ''
  if (!selectedProgram.value || !time.value || (frequency.value === 'once' && !date.value)) {
    failure.value = '请选择节目和开场时间'
    return
  }
  if (outdated.value) return
  if (frequency.value === 'weekly' && !weekdays.value.length) {
    failure.value = '请至少选择一个星期几'
    return
  }
  const [hour, minute] = time.value.split(':').map(Number)
  const repeat = frequency.value === 'daily' ? '*' : [...weekdays.value].sort().join(',')
  busy.value = true
  try {
    await api.scheduleProgram({
      program_id: selected.value,
      revision: revision.value,
      fallback_static: fallbackStatic.value,
      busy_wait_sec: busyWaitSec.value,
      ...(bufferSec.value ? { buffer_sec: bufferSec.value } : {}),
      ...(frequency.value === 'once'
        ? { run_at: `${date.value}T${time.value}:00+08:00` }
        : { cron_expr: `${minute} ${hour} * * ${repeat}` })
    })
    expanded.value = false
    showToast('已保存演出排期')
    await load()
  } catch (err) {
    failure.value = formatApiError(err)
  } finally {
    busy.value = false
  }
}

async function toggleEnabled(row: ProgramSchedule) {
  busy.value = true
  failure.value = ''
  try {
    const res = await api.updateSchedule(row.schedule_id, { enabled: !row.enabled })
    if (!res.ok) throw new Error(res.schedule ? '操作未完成' : '更新失败')
    showToast(row.enabled ? '排期已暂停' : '排期已恢复启用')
    await load()
  } catch (err) {
    failure.value = formatApiError(err)
  } finally {
    busy.value = false
  }
}

async function change(row: ProgramSchedule, action: 'cancel' | 'arm') {
  const question = action === 'cancel'
    ? `确定移除《${row.program_name}》的${recurrence(row)}排期？已开始的演出不受影响。`
    : `确认将在现场全程监护《${row.program_name}》，并可随时使用硬件急停？此确认仅对 ${format(row.next_run_at)} 这一场有效。`
  if (!window.confirm(question)) return
  busy.value = true
  failure.value = ''
  try {
    const res = action === 'cancel' ? await api.deleteSchedule(row.schedule_id) : await api.superviseSchedule(row)
    if (!res.ok) throw new Error(res.detail || res.error)
    showToast(action === 'cancel' ? '排期已移除' : '已确认本场现场监护')
    await load()
  } catch (err) {
    failure.value = formatApiError(err)
  } finally {
    busy.value = false
  }
}

watch(programEvent, e => { if (e?.name.startsWith('schedule_')) void load() })
onMounted(() => {
  void load()
  clockTimer = window.setInterval(() => { now.value = Date.now() }, 1000)
  pollTimer = window.setInterval(() => { void load() }, 15000)
})
onBeforeUnmount(() => { epoch++; window.clearInterval(clockTimer); window.clearInterval(pollTimer) })
defineExpose({
  open,
  load,
  armSchedule: (row: ProgramSchedule) => change(row, 'arm'),
  imminentSchedule,
  count: computed(() => upcoming.value.length),
  missed: computed(() => missed.value.length)
})
</script>

<template>
  <section class="nanhu-card space-y-4 p-4 sm:p-5">
    <header class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <div class="flex flex-wrap items-center gap-2">
          <h2 class="panel-heading flex items-center gap-2"><CalendarDays class="h-5 w-5 text-nanhu-jade" />演出日程</h2>
          <span
            v-if="scheduler"
            data-testid="scheduler-status-badge"
            class="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
            :class="scheduler.running ? 'bg-emerald-50 text-emerald-800 border border-emerald-200' : 'bg-rose-50 text-rose-800 border border-rose-200'"
          >
            <i class="h-1.5 w-1.5 rounded-full bg-current" />
            {{ scheduler.running ? '调度器运行中' : '调度器未启动' }}
          </span>
          <span v-if="nextSchedule?.next_run_at" class="rounded-full bg-nanhu-gold-wash px-2.5 py-0.5 text-[11px] font-semibold tabular-nums text-nanhu-gold-dark">
            下一场倒计时 {{ formatCountdown(Date.parse(nextSchedule.next_run_at) - now) }}
          </span>
        </div>
        <p class="mt-1 text-xs text-nanhu-ink-muted">按北京时间每秒巡检 · 错过开场不补播 · 可选未监护自动降级静态与忙碌顺延</p>
      </div>
      <button v-if="!expanded" class="p2-btn primary" :disabled="!available.length" @click="open()"><Plus />新增排期</button>
    </header>
    <form v-if="expanded" class="space-y-4 rounded-xl border border-nanhu-celadon bg-nanhu-mist/60 p-4" @submit.prevent="submit">
      <div class="flex items-center justify-between">
        <strong class="text-sm text-nanhu-jade">安排一场演出</strong>
        <button class="p2-icon" type="button" aria-label="关闭排期表单" @click="expanded = false; failure = ''"><X /></button>
      </div>
      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-[2fr_1fr_1.4fr_1fr]">
        <label class="p2-field">选择节目
          <select v-model="selected" required @change="revision = selectedProgram?.revision; bufferSec = selectedProgram?.has_wait ? 60 : 0">
            <option v-for="p in available" :key="p.program_id" :value="p.program_id">{{ p.name }}</option>
          </select>
        </label>
        <label class="p2-field">重复方式
          <select v-model="frequency">
            <option value="once">单次</option><option value="daily">每日</option><option value="weekly">每周</option>
          </select>
        </label>
        <label v-if="frequency === 'once'" class="p2-field">演出日期
          <input v-model="date" type="date" :min="beijing(now).slice(0,10)" required />
        </label>
        <label class="p2-field">开场时间<input v-model="time" type="time" required /></label>
      </div>
      <fieldset v-if="frequency === 'weekly'" class="flex flex-wrap gap-2">
        <legend class="sr-only">选择演出日</legend>
        <label v-for="i in dayOrder" :key="i" class="cursor-pointer rounded-lg border bg-white px-3 py-2 text-xs"
          :class="weekdays.includes(i) ? 'border-nanhu-jade text-nanhu-jade' : 'border-nanhu-border'">
          <input v-model="weekdays" class="mr-1 accent-nanhu-jade" type="checkbox" :value="i" />周{{ days[i] }}
        </label>
      </fieldset>
      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label class="flex cursor-pointer items-start gap-2 rounded-lg border border-nanhu-border bg-white px-3 py-2 text-xs text-nanhu-ink">
          <input v-model="fallbackStatic" type="checkbox" class="mt-0.5 accent-nanhu-jade" />
          <span>未确认监护或净空受阻时，自动降级为静态演出（仅语音 + 头屏，零动作）</span>
        </label>
        <label class="p2-field">机器人忙碌时
          <select v-model.number="busyWaitSec">
            <option :value="120">顺延等待 2 分钟（推荐）</option>
            <option :value="60">顺延等待 1 分钟</option>
            <option :value="0">忙碌即跳过</option>
          </select>
        </label>
      </div>
      <div class="flex flex-wrap items-end gap-3">
        <label class="p2-field">现场等待与转场预留
          <select v-model.number="bufferSec">
            <option v-for="n in [0,30,60,120,300,600,900,1800]" :key="n" :value="n">{{ n ? `${n} 秒` : '不预留' }}</option>
          </select>
        </label>
        <p class="max-w-lg text-xs leading-5 text-nanhu-ink-muted">冲突检查按约 {{ reserved }} 秒计算。预留只影响排期占位，不会自动确认、延长演出或强行结束。</p>
      </div>
      <p v-if="selectedProgram?.has_motion && !health?.mock" class="text-xs leading-5 text-amber-900">
        本节目含动作。每次开场前 10 分钟内须现场确认监护，重启服务后需再次确认。{{ fallbackStatic ? '若未确认将自动降级为静态演出。' : '未确认将跳过该场。' }}
      </p>
      <div v-if="outdated" role="alert" class="flex flex-wrap items-center gap-2 text-sm text-amber-900">
        节目已被修改，请核对新版内容和时长。
        <button type="button" class="p2-btn" @click="revision = selectedProgram?.revision; failure = ''">已核对，使用新版</button>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs text-nanhu-ink-muted">预计 {{ Math.ceil(selectedProgram?.duration_sec || 0) }} 秒{{ selectedProgram?.has_wait ? '，另加现场等待时间' : '' }}</span>
        <button class="p2-btn primary" :disabled="busy || !!outdated || !selectedProgram"><Check />保存排期</button>
      </div>
    </form>
    <p v-if="failure" role="alert" class="rounded-lg bg-nanhu-cinnabar-wash px-3 py-2 text-sm text-nanhu-cinnabar">{{ failure }}</p>
    <p v-if="loadError" role="alert" class="flex flex-wrap items-center gap-3 text-sm text-nanhu-cinnabar">{{ loadError }}<button class="p2-btn" @click="load">刷新日程</button></p>
    <div v-if="missed.length" class="rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-950">
      <p class="mb-1 flex items-center gap-2 font-semibold"><AlarmClock class="h-4 w-4" />错过 {{ missed.length }} 场 · 请核对后重新安排</p>
      <div v-for="row in missed" :key="row.schedule_id" class="flex flex-wrap items-center justify-between gap-2 py-1">
        <span>{{ format(row.last_fired_at) }}　{{ row.program_name }} · {{ row.last_detail }}</span>
        <button v-if="!row.enabled" class="p2-btn" :disabled="busy" @click="change(row,'cancel')">移除记录</button>
      </div>
    </div>
    <p v-if="!upcoming.length" class="rounded-xl border border-dashed border-nanhu-border py-10 text-center text-sm text-nanhu-ink-muted">
      {{ loading ? '正在读取日程…' : '暂无待演节目' }}
    </p>
    <ul v-else class="divide-y divide-nanhu-border">
      <li v-for="row in upcoming" :key="row.schedule_id" class="flex flex-wrap items-center justify-between gap-3 py-3">
        <div class="flex min-w-0 items-center gap-3">
          <Clock3 class="h-5 w-5 shrink-0 text-nanhu-gold-dark" />
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-1.5">
              <h3 class="break-words text-sm font-semibold">{{ row.program_name }}</h3>
              <span v-if="row.fallback_static" class="rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-800">静态降级</span>
              <span v-if="row.busy_wait_sec" class="rounded-full bg-nanhu-mist px-2 py-0.5 text-[10px] font-medium text-nanhu-jade">顺延 {{ Math.round((row.busy_wait_sec || 0) / 60) || row.busy_wait_sec }} {{ (row.busy_wait_sec || 0) >= 60 ? '分' : '秒' }}</span>
              <span v-if="row.waiting_for_idle" class="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-semibold text-amber-900">等待空闲中…</span>
            </div>
            <p class="mt-1 text-xs text-nanhu-ink-muted">{{ recurrence(row) }} · 下次 {{ format(row.next_run_at) }}{{ row.has_wait ? ' · 需要现场确认' : '' }}{{ row.buffer_sec ? ` · 预留 ${row.buffer_sec} 秒` : '' }}</p>
          </div>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <button v-if="row.needs_supervision" class="p2-btn" :disabled="busy || row.supervised || !canArm(row)" @click="change(row, 'arm')">
            {{ row.supervised ? '本场已确认监护' : canArm(row) ? '确认本场监护' : '开场前 10 分钟内确认监护' }}
          </button>
          <button class="p2-btn" :disabled="busy" @click="toggleEnabled(row)"><Pause />暂停</button>
          <button class="p2-btn danger" :disabled="busy" @click="change(row, 'cancel')"><Trash2 />取消排期</button>
        </div>
      </li>
    </ul>
    <div v-if="pausedRows.length" class="space-y-2 border-t border-nanhu-border pt-3">
      <p class="text-xs font-semibold text-nanhu-ink-muted">已暂停排期（{{ pausedRows.length }}）</p>
      <ul class="divide-y divide-nanhu-border/70">
        <li v-for="row in pausedRows" :key="row.schedule_id" class="flex flex-wrap items-center justify-between gap-3 py-2 text-xs">
          <span class="text-nanhu-ink-muted"><b class="text-nanhu-ink">{{ row.program_name }}</b> · {{ recurrence(row) }} · 已暂停</span>
          <div class="flex items-center gap-2">
            <button class="p2-btn !min-h-8 !py-1" :disabled="busy" @click="toggleEnabled(row)"><Play />恢复启用</button>
            <button class="p2-btn danger !min-h-8 !py-1" :disabled="busy" @click="change(row, 'cancel')"><Trash2 />移除</button>
          </div>
        </li>
      </ul>
    </div>
  </section>
</template>
