<script setup lang="ts">
import {
  AlertOctagon,
  ArrowDown,
  ArrowUp,
  CalendarClock,
  Camera,
  Check,
  ChevronDown,
  Clock,
  Copy,
  Hand,
  History,
  MessageSquareText,
  MonitorPlay,
  Music2,
  Pencil,
  Play,
  Plus,
  Save,
  ShieldCheck,
  Smile,
  Sparkles,
  Trash2,
  X
} from 'lucide-vue-next'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import ClearanceBlockedModal from '@/components/ClearanceBlockedModal.vue'
import EstopModal from '@/components/EstopModal.vue'
import { useHotelWorkspace } from '@/composables/useHotelWorkspace'
import { cloneProgram, useProgramDraft } from '@/composables/useProgramDraft'
import {
  DANCE_OPTIONS,
  EXPRESSION_OPTIONS,
  GESTURE_OPTIONS,
  PRESET_PROGRAMS,
  THEME_OPTIONS
} from '@/data/programTemplates'
import { api } from '@/services/api'
import type { HubEventItem, ProgramItem, ProgramRecord, ProgramRunRecord } from '@/types/api'

const programs = ref<ProgramRecord[]>([])
const runs = ref<ProgramRunRecord[]>([])
const { draft, dirty, cached, restored, canReplace, replaceDraft } = useProgramDraft(PRESET_PROGRAMS[0])
const libraryReady = ref(false)
const editorOpen = ref(restored.value)
const runsDrawerOpen = ref(false)
const isNewDraft = computed(() => !programs.value.some(p => p.program_id === draft.value.program_id))
const dragSource = ref<number | null>(null)
const expandedStepIdx = ref<number | null>(0)
const showRehearsalOptions = ref(false)
const timeScale = ref<number>(1.0)

const activeProgramId = ref<string | null>(null)
const liveStatusText = ref<string>('')
const lastClearanceInfo = ref<{ ok: boolean; distance: number | null } | null>(null)

const saving = ref(false)
const startingId = ref<string | null>(null)
const stopping = ref(false)
let startAttempt = 0
let programEvent = 0
const {
  activeSummary: summary, wsConnected, lastUpdatedAt, requestRefresh, refreshBase, unackedCount,
  alerts, alertNotice, alertDrawerOpen, ackingId, handleAcknowledge,
  estopModalOpen, estopLoading, estopNotice, estopPending, handleEstopConfirm, toastMsg: toast, showToast
} = useHotelWorkspace({
  eventLimit: 0,
  onEvent: handleHubEvent,
  onRefresh: async () => { await Promise.all([loadPrograms(), loadRuns()]) },
  onProgramStopped: () => {
    clearRunningProgram()
    liveStatusText.value = '节目已中止，请现场确认机器人停稳'
  }
})

const clearanceModal = ref<{
  open: boolean
  programId: string
  programName: string
  minObstacleM: number | null
  reason: string
}>({
  open: false,
  programId: '',
  programName: '',
  minObstacleM: null,
  reason: ''
})

function clearRunningProgram() {
  activeProgramId.value = null
}

function reflowItems(items: ProgramItem[]): ProgramItem[] {
  let cursor = 0
  return items.map((it, idx) => {
    const dur = Math.max(0.5, Number(it.duration_sec) || 1.5)
    const next: ProgramItem = {
      ...it,
      order: idx,
      offset_sec: Number(cursor.toFixed(1)),
      duration_sec: dur,
      params: { ...(it.params || {}) }
    }
    cursor += dur
    return next
  })
}

function handleHubEvent(evt: HubEventItem) {
  if (evt.event_type === 'program_execution_event') {
    const p = evt.payload
    // A's per-action receipts must never end a show or override the runner.
    if (evt.source_module === 'module_a' || p.phase === 'ACTION_PROGRESS' || p.phase === 'CLEARANCE_RESULT') return
    programEvent++
    const pid = String(p.program_id || '')
    const phase = String(p.phase || '')
    if (phase === 'STARTED') {
      activeProgramId.value = pid || null
      liveStatusText.value = `正在演出《${String(p.program_name || pid)}》`
      lastClearanceInfo.value = null
    } else if (phase === 'ITEM_STARTED') {
      activeProgramId.value = pid || activeProgramId.value
      const idx = typeof p.item_index === 'number' ? p.item_index : null
      liveStatusText.value = `正在进行第 ${idx !== null ? idx + 1 : '-'} 个环节`
    } else if (phase === 'CLEARANCE_CHECKED') {
      const dist = typeof p.min_obstacle_m === 'number' ? p.min_obstacle_m : null
      lastClearanceInfo.value = { ok: true, distance: dist }
      liveStatusText.value = `2 米安全净空通过${dist !== null ? `（周围障碍物 ${dist.toFixed(2)} m）` : ''}`
    } else if (phase === 'CLEARANCE_BLOCKED') {
      const dist = typeof p.min_obstacle_m === 'number' ? p.min_obstacle_m : null
      clearRunningProgram()
      lastClearanceInfo.value = { ok: false, distance: dist }
      liveStatusText.value = '未能确认 2 米安全净空，已阻止起舞'
      clearanceModal.value = {
        open: true,
        programId: pid || draft.value.program_id,
        programName: String(p.program_name || '大堂迎宾活动'),
        minObstacleM: dist,
        reason: dist === null ? '机器人离线或未收到 2 米净空检测响应' : `最近障碍物 ${dist.toFixed(2)} m < 2.00 m`
      }
      // Clearance can be reported before the runner finishes restoring dialogue.
      void loadRuns(false)
    } else if (phase === 'COMPLETED' || phase === 'STOPPED' || phase === 'FAILED') {
      clearRunningProgram()
      liveStatusText.value =
        phase === 'COMPLETED' ? '本场大堂演出已圆满完成' : phase === 'STOPPED' ? '节目已中止，请现场确认机器人停稳' : '演出未能顺利完成'
      void loadRuns()
      requestRefresh()
    }
  }
}

const isProgramRunning = computed(() => Boolean(activeProgramId.value) || summary.value?.mutex.current?.task_kind === 'program_performing')
const editingDisabled = computed(() => !libraryReady.value || saving.value || !!startingId.value || stopping.value || isProgramRunning.value)
const startBlocked = computed(() => estopLoading.value || estopModalOpen.value || estopPending.value || summary.value?.robot.estop
  || summary.value?.robot.alerts?.some(item => item.code === 'OBSERVE_ONLY')
  || summary.value?.mutex.current?.task_kind === 'manual_estop')

onBeforeUnmount(() => { startAttempt++ })
watch(startBlocked, blocked => {
  if (blocked) startAttempt++
}, { flush: 'sync' })

// Parse/format daily HH:MM <-> Cron "m h * * *"
const dailyTimeValue = computed({
  get() {
    const cron = (draft.value.schedule.cron || '').trim()
    const parts = cron.split(/\s+/)
    if (parts.length >= 2) {
      const m = Number.parseInt(parts[0], 10)
      const h = Number.parseInt(parts[1], 10)
      if (!Number.isNaN(m) && !Number.isNaN(h) && h >= 0 && h <= 23 && m >= 0 && m <= 59) {
        return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`
      }
    }
    return '18:00'
  },
  set(val: string) {
    const [hRaw, mRaw] = val.split(':')
    const h = Number.parseInt(hRaw || '18', 10)
    const m = Number.parseInt(mRaw || '0', 10)
    if (!Number.isNaN(h) && !Number.isNaN(m)) {
      draft.value.schedule.cron = `${m} ${h} * * *`
    }
  }
})

function formatScheduleText(prog: ProgramRecord): string {
  if (prog.schedule.mode !== 'scheduled' || !prog.schedule.enabled) {
    return '人工现场启动'
  }
  const parts = (prog.schedule.cron || '').trim().split(/\s+/)
  if (parts.length >= 2) {
    const m = Number.parseInt(parts[0], 10)
    const h = Number.parseInt(parts[1], 10)
    if (!Number.isNaN(m) && !Number.isNaN(h)) {
      return `每日 ${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')} 自动演出`
    }
  }
  return '已开启定时演出'
}

function calcTotalSec(items: ProgramItem[]): number {
  return items.reduce((acc, it) => Math.max(acc, Number(it.offset_sec) + Number(it.duration_sec)), 0)
}

function stepMeta(type: ProgramItem['type']) {
  switch (type) {
    case 'speech':
      return { name: '语音播报', badge: 'bg-sky-50 text-sky-800 border-sky-200', icon: MessageSquareText }
    case 'expression':
      return { name: '面部表情', badge: 'bg-purple-50 text-purple-800 border-purple-200', icon: Smile }
    case 'gesture':
      return { name: '礼仪动作', badge: 'bg-nanhu-mist text-nanhu-jade border-nanhu-celadon', icon: Hand }
    case 'dance':
      return { name: '迎宾舞蹈', badge: 'bg-nanhu-gold-wash text-nanhu-gold-dark border-nanhu-gold/40', icon: Music2 }
    case 'countdown_photo':
      return { name: '倒计时合影', badge: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border-nanhu-cinnabar/30', icon: Camera }
  }
}

function summarizeStep(item: ProgramItem): string {
  if (item.type === 'speech') {
    const txt = String(item.params?.text || '').trim()
    return txt ? `“${txt.slice(0, 26)}${txt.length > 26 ? '…' : ''}”` : '主持人欢迎词'
  }
  if (item.type === 'expression') {
    return EXPRESSION_OPTIONS.find((o) => o.value === item.params?.expression_id)?.label || '热情迎宾'
  }
  if (item.type === 'gesture') {
    return GESTURE_OPTIONS.find((o) => o.value === item.params?.action_id)?.label || '礼仪手势'
  }
  if (item.type === 'dance') {
    const label = DANCE_OPTIONS.find((o) => o.value === item.params?.dance_id)?.label || '主题迎宾舞'
    return `${label}（含 2m 净空保护）`
  }
  const sec = Number(item.params?.countdown_sec ?? 3)
  return `${sec}-2-1 嘉宾合影留念`
}

function themeSceneTag(theme: string) {
  switch (theme) {
    case 'wedding':
      return '四季宴会厅 · 婚宴'
    case 'banquet':
      return '宴会厅活动'
    case 'lobby_activity':
      return '1F 大堂 · 迎宾秀'
    case 'vip_ceremony':
      return 'VIP 贵宾礼遇'
    default:
      return '自定义活动'
  }
}

function runStatusLabel(status: string) {
  switch (status) {
    case 'COMPLETED':
      return '已圆满完成'
    case 'CLEARANCE_BLOCKED':
      return '2m 净空拦截'
    case 'STOPPED':
      return '已紧急中止'
    case 'RUNNING':
      return '演出进行中'
    case 'FAILED':
      return '执行异常'
    default:
      return status
  }
}

let libraryRequest = 0
async function loadPrograms() {
  const request = ++libraryRequest
  try {
    const res = await api.getPrograms()
    if (request !== libraryRequest) return
    programs.value = res.items
    libraryReady.value = true
  } catch {
    showToast(false, '节目库加载失败，请刷新后重试。')
  }
}

let runRequest = 0
async function loadRuns(reconcile = true) {
  const request = ++runRequest
  const event = programEvent
  try {
    const res = await api.getProgramRuns(undefined, 15)
    if (request !== runRequest || event !== programEvent) return
    runs.value = res.items
    if (!reconcile) return
    const latest = res.items[0]
    if (latest?.status === 'RUNNING') activeProgramId.value = latest.program_id
    else if (activeProgramId.value && latest?.program_id === activeProgramId.value) {
      clearRunningProgram()
      liveStatusText.value = runStatusLabel(latest.status)
    }
  } catch {
    showToast(false, '执行记录刷新失败，请核实演出状态。')
  }
}

function openEditDrawer(prog: ProgramRecord, asNew = false) {
  if (editingDisabled.value || !canReplace()) return
  replaceDraft({
    ...prog,
    mutex_policy: prog.mutex_policy || {
      lock_robot: true,
      pause_proactive_dialogue: true,
      pause_pms_claim: true
    },
    schedule: {
      mode: prog.schedule?.mode || 'manual',
      cron: prog.schedule?.cron ?? null,
      run_at: prog.schedule?.run_at || null,
      enabled: prog.schedule?.enabled ?? true
    }
  }, !asNew)
  expandedStepIdx.value = 0
  editorOpen.value = true
}

function openNewBlankActivity() {
  const suffix = Date.now().toString(36)
  openEditDrawer(
    {
      program_id: `prog_custom_${suffix}`,
      name: '大堂贵宾迎宾活动',
      theme: 'lobby_activity',
      description: '适合酒店大堂节日接待、会议迎宾或晚间互动仪式',
      mutex_policy: { lock_robot: true, pause_proactive_dialogue: true, pause_pms_claim: true },
      schedule: { mode: 'manual', cron: '0 18 * * *', run_at: null, enabled: false },
      items: [
        {
          item_id: `it_${suffix}_1`,
          order: 0,
          offset_sec: 0,
          duration_sec: 2.0,
          type: 'speech',
          label: '开场迎宾欢迎词',
          params: {
            text: '欢迎各位贵宾莅临嘉兴南湖雷迪森酒店！',
            lang: 'zh',
            speed: 1.0,
            screen_subtitle: '欢迎莅临嘉兴南湖雷迪森酒店'
          }
        },
        {
          item_id: `it_${suffix}_2`,
          order: 1,
          offset_sec: 2.0,
          duration_sec: 1.5,
          type: 'gesture',
          label: '挥手礼仪致意',
          params: { action_id: 'wave_hands' }
        }
      ]
    },
    true
  )
}

async function createCopy(prog: ProgramRecord, template = false, autoStart = false) {
  if (editingDisabled.value || (autoStart && startBlocked.value)) return
  const copy = cloneProgram(prog)
  // POST can overwrite an existing ID. Each import must be independently scheduled.
  copy.program_id = `prog_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`
  if (!template) copy.name = `${prog.name.slice(0, 75)} (副本)`
  copy.schedule = { mode: 'manual', enabled: false, cron: null, run_at: null }
  const attempt = ++startAttempt
  const event = programEvent
  saving.value = true
  try {
    const res = await api.createProgram(copy)
    if (!res.ok) throw new Error('活动复制失败，请刷新后重试。')
    showToast(true, `已${template ? '导入' : '复制'}「${res.program.name}」，默认手动启动`)
    await loadPrograms()
    if (autoStart && attempt === startAttempt && event === programEvent) {
      await handleStartProgram(res.program.program_id)
    }
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    saving.value = false
  }
}

async function handleDelete(prog: ProgramRecord) {
  if (editingDisabled.value) return
  const current = draft.value.program_id === prog.program_id
  const warning = current && dirty.value ? '未保存的修改也会丢失。' : ''
  if (!window.confirm(`确定删除活动「${prog.name}」吗？${warning}删除后无法恢复。`)) return
  saving.value = true
  try {
    const result = await api.deleteProgram(prog.program_id)
    if (!result.ok) throw new Error('删除失败，请刷新后重试。')
    programs.value = programs.value.filter(item => item.program_id !== prog.program_id)
    if (current) replaceDraft(PRESET_PROGRAMS[0])
    showToast(true, `已移除「${prog.name}」`)
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    saving.value = false
  }
}

function closeEditor() {
  if (saving.value || !canReplace()) return
  replaceDraft(PRESET_PROGRAMS[0])
  editorOpen.value = false
}

function setDailySchedule(enabled: boolean) {
  draft.value.schedule = enabled
    ? { mode: 'scheduled', enabled: true, cron: draft.value.schedule.cron || '0 18 * * *', run_at: null }
    : { mode: 'manual', enabled: false, cron: null, run_at: null }
}

function addStepToDraft(type: ProgramItem['type']) {
  const suffix = Date.now().toString(36)
  const defaults: Record<ProgramItem['type'], { label: string; duration: number; params: Record<string, unknown> }> = {
    speech: {
      label: '播报欢迎词',
      duration: 2.0,
      params: { text: '欢迎光临嘉兴南湖雷迪森酒店！', lang: 'zh', speed: 1.0, screen_subtitle: '欢迎莅临嘉兴南湖雷迪森酒店！' }
    },
    expression: {
      label: '切换微笑表情',
      duration: 1.0,
      params: { expression_id: 'welcome' }
    },
    gesture: {
      label: '迎宾礼仪动作',
      duration: 1.5,
      params: { action_id: 'bow_welcome' }
    },
    dance: {
      label: '主题迎宾舞蹈',
      duration: 3.0,
      params: { dance_id: 'wedding_celebration_01', require_clearance_2m: true }
    },
    countdown_photo: {
      label: '3-2-1 合影留念',
      duration: 3.0,
      params: { countdown_sec: 3, prompt_text: '请各位来宾面向镜头微笑，3-2-1 合影！', pose_action_id: 'photo_pose' }
    }
  }
  const preset = defaults[type]
  const nextList = [
    ...draft.value.items,
    {
      item_id: `step_${suffix}`,
      order: draft.value.items.length,
      offset_sec: 0,
      duration_sec: preset.duration,
      type,
      label: preset.label,
      params: { ...preset.params }
    }
  ]
  draft.value.items = reflowItems(nextList)
  expandedStepIdx.value = draft.value.items.length - 1
}

function moveStep(from: number, to: number) {
  if (editingDisabled.value || from < 0 || from >= draft.value.items.length || to < 0 || to >= draft.value.items.length || from === to) return
  const list = [...draft.value.items]
  const [moved] = list.splice(from, 1)
  list.splice(to, 0, moved)
  draft.value.items = reflowItems(list)
  expandedStepIdx.value = to
}

function removeStep(idx: number) {
  if (draft.value.items.length <= 1) return
  const list = [...draft.value.items]
  list.splice(idx, 1)
  draft.value.items = reflowItems(list)
  const selected = expandedStepIdx.value
  if (selected !== null) expandedStepIdx.value = Math.min(idx < selected ? selected - 1 : selected, list.length - 1)
}

function updateStepField(idx: number, patch: Partial<ProgramItem>) {
  const list = draft.value.items.map((it) => ({ ...it, params: { ...(it.params || {}) } }))
  if (!list[idx]) return
  list[idx] = { ...list[idx], ...patch }
  draft.value.items = reflowItems(list)
}

function updateStepParam(idx: number, key: string, value: unknown) {
  const list = draft.value.items.map((it) => ({ ...it, params: { ...(it.params || {}) } }))
  if (!list[idx]) return
  list[idx] = {
    ...list[idx],
    params: {
      ...(list[idx].params || {}),
      [key]: value
    }
  }
  draft.value.items = list
}

async function saveDraft(startAfter = false) {
  if (editingDisabled.value || (startAfter && startBlocked.value)) return
  const attempt = ++startAttempt
  const event = programEvent
  saving.value = true
  try {
    const payload = cloneProgram(draft.value)
    payload.items = reflowItems(payload.items)
    const res = isNewDraft.value
      ? await api.createProgram(payload)
      : await api.updateProgram(payload.program_id, payload)
    if (!res.ok) throw new Error('活动保存失败，请刷新后重试。')
    replaceDraft(res.program)
    editorOpen.value = false
    showToast(true, `活动「${res.program.name}」已保存`)
    await loadPrograms()
    if (startAfter && attempt === startAttempt && event === programEvent) {
      await handleStartProgram(res.program.program_id)
    }
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    saving.value = false
  }
}

async function handleStartProgram(programId: string) {
  if (startBlocked.value || isProgramRunning.value || startingId.value || stopping.value) return
  const attempt = ++startAttempt
  const event = programEvent
  startingId.value = programId
  try {
    const { ok, run } = await api.startProgram(programId, timeScale.value, 'manual')
    if (attempt !== startAttempt) return
    if (!ok) throw new Error('节目启动请求未获确认，请检查运行记录')
    if (event === programEvent) {
      if (run.status === 'RUNNING' || run.status === 'COMPLETED') {
        clearanceModal.value.open = false
        lastClearanceInfo.value = null
        activeProgramId.value = run.status === 'RUNNING' ? programId : null
        liveStatusText.value = run.status === 'RUNNING' ? '节目已启动，等待动作回执' : '演出已完成'
      } else {
        liveStatusText.value = run.status === 'CLEARANCE_BLOCKED' ? '净空检查未通过' : '节目未正常启动，请检查运行记录'
        showToast(false, liveStatusText.value)
      }
    } else if (activeProgramId.value === programId) {
      clearanceModal.value.open = false
    }
    await loadRuns()
    requestRefresh()
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    startingId.value = null
  }
}

function runWarnings(run?: ProgramRunRecord | null) {
  const warnings = []
  if (run?.error?.includes('estop_unconfirmed')) warnings.push('机器人未确认急停，请立即现场核实')
  if (run?.error?.includes('dialogue_restore_unconfirmed')) warnings.push('主动问候恢复未确认')
  return warnings.join('。')
}

async function handleStopProgram() {
  if (stopping.value || !isProgramRunning.value) return
  startAttempt++
  stopping.value = true
  try {
    const { stopped, run, reason } = await api.stopActiveProgram('manager_program_stop')
    const idle = !stopped && reason === 'no_active_program'
    const ended = stopped && run?.status === 'STOPPED'
    if (idle || ended) clearRunningProgram()
    const warnings = runWarnings(run)
    liveStatusText.value = idle ? '当前没有正在执行的演出'
      : !ended ? '未确认节目中止，请检查运行记录'
      : warnings ? `节目已中止，${warnings}` : '节目已中止，请现场确认机器人停稳'
    showToast(ended && !warnings, liveStatusText.value)
  } catch {
    showToast(false, '停止请求失败，请立即核实现场状态。')
  } finally {
    stopping.value = false
    void refreshBase()
  }
}
</script>

<template>
  <AppShell
    :estop-notice="estopNotice"
    :ws-connected="wsConnected"
    :robot-online="Boolean(summary?.robot.online)"
    :unacked-count="unackedCount"
    :last-updated-at="summary?.generated_at || lastUpdatedAt"
    @open-alerts="alertDrawerOpen = true"
    @open-estop="estopModalOpen = true"
    @refresh="refreshBase"
  >
    <div
      v-if="toast"
      class="mb-4 rounded-xl border px-4 py-2.5 text-xs font-medium shadow-sm"
      :class="
        toast.ok
          ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
          : 'border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
      "
    >
      {{ toast.text }}
    </div>

    <!-- Top Stage Action Header -->
    <section class="nanhu-card mb-5 flex flex-wrap items-center justify-between gap-3 px-5 py-4">
      <div>
        <h2 class="panel-heading">大堂与宴会厅场控台</h2>
        <p class="mt-0.5 text-xs text-nanhu-ink-muted">
          一键启动迎宾致辞、庆典舞蹈与嘉宾合影，支持每日定时自动执行，起舞前自动检测周围 2 米安全距离。
        </p>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-xl border border-nanhu-border bg-white px-3 py-2 text-xs font-semibold text-nanhu-jade hover:bg-nanhu-mist"
          @click="runsDrawerOpen = true"
        >
          <History class="h-3.5 w-3.5 text-nanhu-gold-dark" />
          <span>演出记录 ({{ runs.length }})</span>
        </button>

        <RouterLink
          to="/screen"
          target="_blank"
          rel="noopener"
          class="inline-flex items-center gap-1.5 rounded-xl border border-nanhu-gold/40 bg-nanhu-gold-wash px-3 py-2 text-xs font-semibold text-nanhu-gold-dark hover:bg-nanhu-gold/25"
        >
          <MonitorPlay class="h-3.5 w-3.5" />
          <span>大堂公屏联动预览</span>
        </RouterLink>

        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-jade px-3.5 py-2 text-xs font-semibold text-white shadow-sm hover:bg-nanhu-jade-mid"
          :disabled="editingDisabled"
          @click="openNewBlankActivity"
        >
          <Plus class="h-3.5 w-3.5" />
          <span>新建活动</span>
        </button>
      </div>
    </section>

    <!-- Live Performing Status Bar -->
    <section
      class="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-2xl border px-4 py-3 text-xs shadow-sm"
      :class="
        (lastClearanceInfo && !lastClearanceInfo.ok) || toast?.ok === false
          ? 'border-nanhu-cinnabar/40 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
          : isProgramRunning ? 'border-emerald-200 bg-emerald-50/90 text-emerald-900' : 'border-nanhu-border bg-white text-nanhu-ink'
      "
    >
      <div class="flex flex-wrap items-center gap-2.5">
        <span
          class="h-2.5 w-2.5 rounded-full"
          :class="isProgramRunning ? 'bg-emerald-600 animate-ping' : 'bg-nanhu-gold-dark'"
        />
        <span class="font-semibold">{{ liveStatusText || (isProgramRunning ? '演出正在进行' : '暂无演出进行中') }}</span>
        <span
          v-if="lastClearanceInfo"
          class="inline-flex items-center gap-1 rounded-full border bg-white/80 px-2.5 py-0.5 font-semibold"
        >
          <ShieldCheck class="h-3.5 w-3.5" />
          {{
            lastClearanceInfo.ok
              ? `2m 净空通过 (${lastClearanceInfo.distance?.toFixed(2) ?? '≥2.00'} m)`
              : `2m 净空拦截 (${lastClearanceInfo.distance?.toFixed(2) ?? '异常'} m)`
          }}
        </span>
      </div>

      <button
        type="button"
        class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-cinnabar px-3.5 py-1.5 text-xs font-bold text-white hover:bg-red-700"
        :disabled="stopping || !isProgramRunning"
        @click="handleStopProgram"
      >
        <AlertOctagon class="h-3.5 w-3.5" />
        <span>停止演出</span>
      </button>
    </section>

    <!-- Saved Activity Cards Wall -->
    <section v-if="programs.length > 0" class="grid grid-cols-1 gap-5 md:grid-cols-2 xl:grid-cols-3">
      <article
        v-for="prog in programs"
        :key="prog.program_id"
        class="nanhu-card flex flex-col justify-between p-5 transition hover:border-nanhu-gold/70"
        :class="activeProgramId === prog.program_id ? 'ring-2 ring-emerald-500/50' : ''"
      >
        <div>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <span class="rounded-full border border-nanhu-gold/35 bg-nanhu-gold-wash px-2.5 py-0.5 text-[11px] font-semibold text-nanhu-gold-dark">
              {{ themeSceneTag(prog.theme) }}
            </span>
            <span
              class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium"
              :class="
                prog.schedule.mode === 'scheduled' && prog.schedule.enabled
                  ? 'bg-emerald-50 text-emerald-700'
                  : 'bg-nanhu-mist text-nanhu-ink-muted'
              "
            >
              <Clock class="h-3 w-3" />
              {{ formatScheduleText(prog) }}
            </span>
          </div>

          <h3 class="mt-3 font-serif text-lg font-bold text-nanhu-jade">{{ prog.name }}</h3>
          <p class="mt-1 text-xs leading-relaxed text-nanhu-ink-muted">
            {{ prog.description || '大堂智能迎宾与仪式互动流程' }}
          </p>

          <!-- Natural Language Step Flow Preview -->
          <div class="mt-4 rounded-xl border border-nanhu-border bg-nanhu-paper/55 p-3">
            <div class="mb-2 flex items-center justify-between text-[11px] font-semibold text-nanhu-ink-muted">
              <span>演出流程（共 {{ prog.items.length }} 个环节）</span>
              <span class="tabular-nums">约 {{ calcTotalSec(prog.items).toFixed(0) }} 秒</span>
            </div>
            <ol class="space-y-1.5 text-xs">
              <li
                v-for="(step, sIdx) in prog.items.slice(0, 4)"
                :key="step.item_id"
                class="flex items-center gap-2 text-nanhu-ink"
              >
                <span class="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-nanhu-jade text-[10px] font-bold text-white">
                  {{ sIdx + 1 }}
                </span>
                <span class="truncate font-medium">{{ step.label || stepMeta(step.type).name }}</span>
                <span class="ml-auto shrink-0 text-[11px] text-nanhu-ink-subtle tabular-nums">
                  {{ step.duration_sec }}s
                </span>
              </li>
              <li v-if="prog.items.length > 4" class="pl-6 text-[11px] text-nanhu-ink-subtle">
                其余 {{ prog.items.length - 4 }} 个环节可在「编辑流程」查看
              </li>
            </ol>
          </div>
        </div>

        <div class="mt-5 flex flex-wrap items-center justify-between gap-2 border-t border-nanhu-border pt-3.5">
          <div class="flex items-center gap-2">
            <button
              type="button"
              class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-jade px-3.5 py-2 text-xs font-semibold text-white shadow-sm hover:bg-nanhu-jade-mid disabled:opacity-50"
              :disabled="editingDisabled || startBlocked"
              @click="handleStartProgram(prog.program_id)"
            >
              <Play class="h-3.5 w-3.5" />
              <span>{{ startingId === prog.program_id ? '启动中...' : '开始演出' }}</span>
            </button>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded-xl border border-nanhu-border bg-white px-3 py-2 text-xs font-semibold text-nanhu-jade hover:bg-nanhu-mist"
              :disabled="editingDisabled"
              @click="openEditDrawer(prog, false)"
            >
              <Pencil class="h-3.5 w-3.5 text-nanhu-gold-dark" />
              <span>编辑流程</span>
            </button>
          </div>

          <div class="flex items-center gap-1">
            <button
              type="button"
              class="rounded-lg p-1.5 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade"
              title="复制此活动"
              :disabled="editingDisabled"
              @click="createCopy(prog)"
            >
              <Copy class="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              class="rounded-lg p-1.5 text-nanhu-ink-subtle hover:bg-nanhu-cinnabar-wash hover:text-nanhu-cinnabar"
              title="删除此活动"
              :disabled="editingDisabled"
              @click="handleDelete(prog)"
            >
              <Trash2 class="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </article>
    </section>

    <!-- Recommended Hotel Preset Templates Strip (Full Wall when empty, compact bar otherwise) -->
    <section :class="programs.length > 0 ? 'mt-6' : ''">
      <div class="mb-3 flex items-center gap-2">
        <Sparkles class="h-4 w-4 text-nanhu-gold-dark" />
        <h3 class="font-serif text-sm font-bold text-nanhu-jade">
          {{ programs.length === 0 ? '南湖雷迪森标准盛典模板（可直接启用或编辑）' : '快速启用标准酒店盛典模板' }}
        </h3>
      </div>

      <div class="grid grid-cols-1 gap-4 md:grid-cols-2">
        <article
          v-for="tpl in PRESET_PROGRAMS"
          :key="tpl.program_id"
          class="nanhu-card flex flex-wrap items-center justify-between gap-4 border-nanhu-gold/30 bg-nanhu-gold-wash/25 p-4 sm:p-5"
        >
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-2">
              <span class="rounded-full bg-nanhu-jade px-2 py-0.5 text-[10px] font-semibold text-white">
                推荐模板
              </span>
              <span class="text-xs font-medium text-nanhu-gold-dark">{{ themeSceneTag(tpl.theme) }}</span>
            </div>
            <h4 class="mt-2 font-serif text-base font-bold text-nanhu-jade">{{ tpl.name }}</h4>
            <p class="mt-1 text-xs text-nanhu-ink-muted">{{ tpl.description }}</p>
          </div>

          <div class="flex shrink-0 items-center gap-2">
            <button
              type="button"
              class="rounded-xl border border-nanhu-border bg-white px-3 py-2 text-xs font-semibold text-nanhu-jade hover:bg-nanhu-mist"
              :disabled="editingDisabled"
              @click="createCopy(tpl, true)"
            >
              导入场控台
            </button>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded-xl bg-nanhu-jade px-3.5 py-2 text-xs font-semibold text-white hover:bg-nanhu-jade-mid"
              :disabled="editingDisabled || startBlocked"
              @click="createCopy(tpl, true, true)"
            >
              <Play class="h-3.5 w-3.5" />
              <span>立即启用并演出</span>
            </button>
          </div>
        </article>
      </div>
    </section>

    <!-- Slide-Over Human-Friendly Editor Drawer -->
    <Teleport to="body">
      <div
        v-if="editorOpen"
        class="fixed inset-0 z-50 flex justify-end bg-nanhu-jade-deep/55 backdrop-blur-[2px]"
        @click.self="closeEditor"
      >
        <aside class="flex h-full w-full max-w-xl flex-col border-l border-nanhu-border bg-nanhu-paper shadow-2xl">
          <header class="flex items-center justify-between border-b border-nanhu-border bg-white px-5 py-4">
            <div>
              <h2 class="font-serif text-base font-bold text-nanhu-jade">
                {{ isNewDraft ? '新建大堂活动流程' : `编辑活动：${draft.name}` }}
              </h2>
              <p class="text-xs text-nanhu-ink-muted">按顺序调整演出环节与台词，时间衔接由系统自动计算</p>
              <p v-if="dirty" class="mt-1 text-xs text-amber-800">
                {{ restored ? '已恢复未保存的草稿' : '有未保存的修改' }} · {{ cached ? '仅保留在当前标签页' : '本地暂存不可用' }}
              </p>
            </div>
            <button
              type="button"
              class="rounded-lg p-1.5 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade"
              @click="closeEditor"
            >
              <X class="h-5 w-5" />
            </button>
          </header>

          <p v-if="estopNotice || toast?.ok === false" class="bg-red-50 px-4 py-2 text-sm text-red-900">{{ estopNotice || toast?.text }}</p>
          <fieldset :disabled="editingDisabled" class="min-h-0 min-w-0 flex-1 space-y-5 overflow-y-auto p-5 text-xs">
            <!-- Activity Basic Info & Daily Time Picker -->
            <section class="rounded-2xl border border-nanhu-border bg-white p-4 space-y-3">
              <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label class="block text-[11px] font-semibold text-nanhu-jade">活动名称</label>
                  <input
                    v-model="draft.name" aria-label="节目名称" maxlength="80"
                    type="text"
                    class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-paper/50 px-3 py-2 text-xs focus:border-nanhu-gold focus:outline-none"
                  />
                </div>
                <div>
                  <label class="block text-[11px] font-semibold text-nanhu-jade">适用场景</label>
                  <select
                    v-model="draft.theme"
                    class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-paper/50 px-3 py-2 text-xs focus:border-nanhu-gold focus:outline-none"
                  >
                    <option v-for="opt in THEME_OPTIONS" :key="opt.value" :value="opt.value">
                      {{ opt.label }}
                    </option>
                  </select>
                </div>
              </div>

              <div>
                <label class="block text-[11px] font-semibold text-nanhu-jade">活动说明</label>
                <input
                  v-model="draft.description"
                  type="text"
                  class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-paper/50 px-3 py-2 text-xs focus:border-nanhu-gold focus:outline-none"
                  placeholder="简要说明活动用途或大堂位置"
                />
              </div>

              <div class="flex flex-wrap items-center justify-between gap-3 border-t border-nanhu-border pt-3">
                <label class="inline-flex items-center gap-2 font-semibold text-nanhu-jade">
                  <input
                    type="checkbox"
                    :checked="draft.schedule.mode === 'scheduled' && draft.schedule.enabled"
                    class="rounded text-nanhu-jade"
                    @change="setDailySchedule(($event.target as HTMLInputElement).checked)"
                  />
                  <span>每日定时自动演出</span>
                </label>

                <div v-if="draft.schedule.mode === 'scheduled'" class="flex items-center gap-2">
                  <span class="text-nanhu-ink-muted">每天开始时间</span>
                  <input
                    v-model="dailyTimeValue"
                    type="time"
                    class="rounded-lg border border-nanhu-border bg-nanhu-paper/50 px-2.5 py-1.5 text-xs font-semibold text-nanhu-jade tabular-nums focus:border-nanhu-gold focus:outline-none"
                  />
                </div>
                <span v-else class="text-[11px] text-nanhu-ink-subtle">仅由店长或前台手动点击开始</span>
              </div>
            </section>

            <!-- Natural Step Sequence Builder -->
            <section class="space-y-3">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <h3 class="font-serif text-sm font-bold text-nanhu-jade">
                  演出环节编排（共 {{ draft.items.length }} 步 · 约 {{ calcTotalSec(draft.items).toFixed(0) }} 秒）
                </h3>
              </div>

              <div class="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  class="rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-1.5 text-[11px] font-medium text-sky-800 hover:bg-sky-100"
                  @click="addStepToDraft('speech')"
                >
                  + 播报欢迎词
                </button>
                <button
                  type="button"
                  class="rounded-lg border border-purple-200 bg-purple-50 px-2.5 py-1.5 text-[11px] font-medium text-purple-800 hover:bg-purple-100"
                  @click="addStepToDraft('expression')"
                >
                  + 切换表情
                </button>
                <button
                  type="button"
                  class="rounded-lg border border-nanhu-celadon bg-nanhu-mist px-2.5 py-1.5 text-[11px] font-medium text-nanhu-jade hover:bg-nanhu-celadon/60"
                  @click="addStepToDraft('gesture')"
                >
                  + 礼仪动作
                </button>
                <button
                  type="button"
                  class="rounded-lg border border-nanhu-gold/50 bg-nanhu-gold-wash px-2.5 py-1.5 text-[11px] font-semibold text-nanhu-gold-dark hover:bg-nanhu-gold/25"
                  @click="addStepToDraft('dance')"
                >
                  + 迎宾舞蹈
                </button>
                <button
                  type="button"
                  class="rounded-lg border border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash px-2.5 py-1.5 text-[11px] font-medium text-nanhu-cinnabar hover:bg-red-100/80"
                  @click="addStepToDraft('countdown_photo')"
                >
                  + 3-2-1合影
                </button>
              </div>

              <div class="space-y-2.5">
                <div
                  v-for="(step, idx) in draft.items"
                  :key="step.item_id"
                  @dragover.prevent
                  @drop.prevent="dragSource !== null && moveStep(dragSource, idx)"
                  class="rounded-2xl border bg-white transition"
                  :class="expandedStepIdx === idx ? 'border-nanhu-gold shadow-sm' : 'border-nanhu-border'"
                >
                  <!-- Summary Row -->
                  <div
                    :draggable="!editingDisabled"
                    @dragstart="dragSource = idx"
                    @dragend="dragSource = null"
                    class="flex cursor-pointer items-center justify-between gap-2 px-3.5 py-3"
                    @click="expandedStepIdx = expandedStepIdx === idx ? null : idx"
                  >
                    <div class="flex min-w-0 items-center gap-2.5">
                      <span
                        class="inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold"
                        :class="stepMeta(step.type).badge"
                      >
                        <component :is="stepMeta(step.type).icon" class="h-3 w-3" />
                        {{ idx + 1 }}. {{ stepMeta(step.type).name }}
                      </span>
                      <div class="min-w-0">
                        <p class="truncate font-semibold text-nanhu-jade">{{ step.label || stepMeta(step.type).name }}</p>
                        <p class="truncate text-[11px] text-nanhu-ink-muted">{{ summarizeStep(step) }}</p>
                      </div>
                    </div>

                    <div class="flex shrink-0 items-center gap-1" @click.stop>
                      <button
                        type="button"
                        class="rounded p-1 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade disabled:opacity-35"
                        :disabled="idx === 0"
                        title="上移"
                        @click="moveStep(idx, idx - 1)"
                      >
                        <ArrowUp class="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        class="rounded p-1 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade disabled:opacity-35"
                        :disabled="idx === draft.items.length - 1"
                        title="下移"
                        @click="moveStep(idx, idx + 1)"
                      >
                        <ArrowDown class="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        class="rounded p-1 text-nanhu-ink-subtle hover:bg-nanhu-cinnabar-wash hover:text-nanhu-cinnabar disabled:opacity-35"
                        :disabled="draft.items.length <= 1"
                        title="删除此环节"
                        @click="removeStep(idx)"
                      >
                        <Trash2 class="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>

                  <!-- Inline Natural Form when expanded -->
                  <div v-if="expandedStepIdx === idx" class="space-y-3 border-t border-nanhu-border bg-nanhu-paper/35 p-3.5">
                    <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
                      <div class="sm:col-span-2">
                        <label class="block text-[11px] font-semibold text-nanhu-jade">环节名称</label>
                        <input
                          :value="step.label || ''"
                          type="text"
                          class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                          @input="updateStepField(idx, { label: ($event.target as HTMLInputElement).value })"
                        />
                      </div>
                      <div>
                        <label class="block text-[11px] font-semibold text-nanhu-jade">环节时长 (秒)</label>
                        <input
                          :value="step.duration_sec"
                          type="number"
                          min="0.5"
                          step="0.5"
                          class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs tabular-nums focus:border-nanhu-gold focus:outline-none"
                          @input="updateStepField(idx, { duration_sec: Math.max(0.5, Number(($event.target as HTMLInputElement).value) || 0.5) })"
                        />
                      </div>
                    </div>

                    <template v-if="step.type === 'speech'">
                      <div>
                        <label class="block text-[11px] font-semibold text-nanhu-jade">机器人主持台词</label>
                        <textarea
                          :value="(step.params.text as string) || ''"
                          rows="2"
                          class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs leading-relaxed focus:border-nanhu-gold focus:outline-none"
                          @input="updateStepParam(idx, 'text', ($event.target as HTMLTextAreaElement).value)"
                        />
                      </div>
                      <div class="grid grid-cols-2 gap-3">
                        <div>
                          <label class="block text-[11px] font-semibold text-nanhu-jade">播报语种</label>
                          <select
                            :value="(step.params.lang as string) || 'zh'"
                            class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                            @change="updateStepParam(idx, 'lang', ($event.target as HTMLSelectElement).value)"
                          >
                            <option value="zh">中文</option>
                            <option value="en">英文</option>
                            <option value="ja">日文</option>
                            <option value="ko">韩文</option>
                          </select>
                        </div>
                        <div>
                          <label class="block text-[11px] font-semibold text-nanhu-jade">大屏同步字幕</label>
                          <input
                            :value="(step.params.screen_subtitle as string) || ''"
                            type="text"
                            placeholder="留空则默认同步台词"
                            class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                            @input="updateStepParam(idx, 'screen_subtitle', ($event.target as HTMLInputElement).value)"
                          />
                        </div>
                      </div>
                    </template>

                    <div v-else-if="step.type === 'expression'">
                      <label class="block text-[11px] font-semibold text-nanhu-jade">面部表情</label>
                      <select
                        :value="(step.params.expression_id as string) || 'welcome'"
                        class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                        @change="updateStepParam(idx, 'expression_id', ($event.target as HTMLSelectElement).value)"
                      >
                        <option v-for="opt in EXPRESSION_OPTIONS" :key="opt.value" :value="opt.value">
                          {{ opt.label }}
                        </option>
                      </select>
                    </div>

                    <div v-else-if="step.type === 'gesture'">
                      <label class="block text-[11px] font-semibold text-nanhu-jade">礼仪动作</label>
                      <select
                        :value="(step.params.action_id as string) || 'wave_hands'"
                        class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                        @change="updateStepParam(idx, 'action_id', ($event.target as HTMLSelectElement).value)"
                      >
                        <option v-for="opt in GESTURE_OPTIONS" :key="opt.value" :value="opt.value">
                          {{ opt.label }}
                        </option>
                      </select>
                    </div>

                    <div v-else-if="step.type === 'dance'" class="space-y-2">
                      <div>
                        <label class="block text-[11px] font-semibold text-nanhu-jade">舞蹈曲目</label>
                        <select
                          :value="(step.params.dance_id as string) || 'wedding_celebration_01'"
                          class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                          @change="updateStepParam(idx, 'dance_id', ($event.target as HTMLSelectElement).value)"
                        >
                          <option v-for="opt in DANCE_OPTIONS" :key="opt.value" :value="opt.value">
                            {{ opt.label }}
                          </option>
                        </select>
                      </div>
                      <p class="inline-flex items-center gap-1.5 rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-1.5 text-[11px] font-medium text-emerald-900">
                        <ShieldCheck class="h-3.5 w-3.5 text-emerald-600" />
                        起舞前自动检测周围 2 米安全净空（酒店安全策略锁定开启）
                      </p>
                    </div>

                    <template v-else-if="step.type === 'countdown_photo'">
                      <div class="grid grid-cols-2 gap-3">
                        <div>
                          <label class="block text-[11px] font-semibold text-nanhu-jade">合影倒计时 (秒)</label>
                          <input
                            :value="(step.params.countdown_sec as number) ?? 3"
                            type="number"
                            min="1"
                            max="10"
                            class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs tabular-nums focus:border-nanhu-gold focus:outline-none"
                            @input="updateStepParam(idx, 'countdown_sec', Math.max(1, Number(($event.target as HTMLInputElement).value) || 3))"
                          />
                        </div>
                        <div>
                          <label class="block text-[11px] font-semibold text-nanhu-jade">合影姿势</label>
                          <select
                            :value="(step.params.pose_action_id as string) || 'photo_pose'"
                            class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                            @change="updateStepParam(idx, 'pose_action_id', ($event.target as HTMLSelectElement).value)"
                          >
                            <option v-for="opt in GESTURE_OPTIONS" :key="opt.value" :value="opt.value">
                              {{ opt.label }}
                            </option>
                          </select>
                        </div>
                      </div>
                      <div>
                        <label class="block text-[11px] font-semibold text-nanhu-jade">大屏合影引导语</label>
                        <input
                          :value="(step.params.prompt_text as string) || ''"
                          type="text"
                          class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                          @input="updateStepParam(idx, 'prompt_text', ($event.target as HTMLInputElement).value)"
                        />
                      </div>
                    </template>
                  </div>
                </div>
              </div>
            </section>

            <!-- Quiet Collapsible Rehearsal Speed -->
            <section class="rounded-xl border border-nanhu-border bg-white/80">
              <button
                type="button"
                class="flex w-full items-center justify-between px-3.5 py-2.5 text-[11px] font-semibold text-nanhu-ink-muted hover:text-nanhu-jade"
                @click="showRehearsalOptions = !showRehearsalOptions"
              >
                <span>彩排倍速设置</span>
                <ChevronDown class="h-3.5 w-3.5 transition-transform" :class="showRehearsalOptions ? 'rotate-180' : ''" />
              </button>
              <div v-if="showRehearsalOptions" class="border-t border-nanhu-border px-3.5 py-3">
                <label class="block text-[11px] text-nanhu-ink-muted">现场演练播放倍速</label>
                <select
                  v-model.number="timeScale"
                  class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                >
                  <option :value="1.0">1.0x 正常礼宾节奏</option>
                  <option :value="0.4">0.4x 快速彩排演示</option>
                </select>
              </div>
            </section>
          </fieldset>

          <footer class="flex flex-wrap items-center justify-end gap-2.5 border-t border-nanhu-border bg-white px-5 py-3.5">
            <button v-if="isProgramRunning" type="button" class="rounded-xl bg-nanhu-cinnabar px-3 py-2 text-xs font-semibold text-white"
              :disabled="stopping" @click="handleStopProgram">停止演出</button>
            <button type="button" class="mr-auto rounded-xl border border-nanhu-cinnabar px-3 py-2 text-xs font-semibold text-nanhu-cinnabar"
              @click="estopModalOpen = true">软急停</button>
            <button
              type="button"
              class="rounded-xl border border-nanhu-border bg-white px-4 py-2 text-xs font-semibold text-nanhu-ink-muted hover:bg-nanhu-mist"
              @click="closeEditor"
            >
              取消编辑
            </button>
            <button
              type="button"
              class="inline-flex items-center gap-1.5 rounded-xl border border-nanhu-border bg-white px-4 py-2 text-xs font-semibold text-nanhu-jade hover:bg-nanhu-mist disabled:opacity-50"
              :disabled="editingDisabled"
              @click="saveDraft(false)"
            >
              <Save class="h-3.5 w-3.5 text-nanhu-gold-dark" />
              <span>{{ saving ? '保存中...' : '保存活动' }}</span>
            </button>
            <button
              type="button"
              class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-jade px-4 py-2 text-xs font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
              :disabled="editingDisabled || startBlocked"
              @click="saveDraft(true)"
            >
              <Play class="h-3.5 w-3.5" />
              <span>保存并开始演出</span>
            </button>
          </footer>
        </aside>
      </div>
    </Teleport>

    <!-- Slide-Over Execution Runs Drawer -->
    <Teleport to="body">
      <div
        v-if="runsDrawerOpen"
        class="fixed inset-0 z-50 flex justify-end bg-nanhu-jade-deep/55 backdrop-blur-[2px]"
        @click.self="runsDrawerOpen = false"
      >
        <aside class="flex h-full w-full max-w-md flex-col border-l border-nanhu-border bg-nanhu-ivory shadow-2xl">
          <header class="flex items-center justify-between border-b border-nanhu-border bg-white px-5 py-4">
            <div class="flex items-center gap-2">
              <CalendarClock class="h-5 w-5 text-nanhu-gold-dark" />
              <div>
                <h2 class="font-serif text-base font-bold text-nanhu-jade">近期演出执行记录</h2>
                <p class="text-xs text-nanhu-ink-muted">包含 2 米安全净空实测结果与演出耗时</p>
              </div>
            </div>
            <button
              type="button"
              class="rounded-lg p-1.5 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade"
              @click="runsDrawerOpen = false"
            >
              <X class="h-5 w-5" />
            </button>
          </header>

          <div class="flex-1 space-y-2.5 overflow-y-auto p-4">
            <div
              v-if="runs.length === 0"
              class="rounded-2xl border border-dashed border-nanhu-border bg-white/70 py-14 text-center text-xs text-nanhu-ink-subtle"
            >
              暂无大堂演出执行记录
            </div>

            <div
              v-for="run in runs"
              :key="run.run_id"
              class="rounded-xl border border-nanhu-border bg-white p-3.5 text-xs"
            >
              <div class="flex items-center justify-between gap-2">
                <span
                  class="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
                  :class="
                    run.status === 'COMPLETED'
                      ? 'bg-emerald-100 text-emerald-800'
                      : run.status === 'CLEARANCE_BLOCKED' || run.status === 'STOPPED' || run.status === 'FAILED'
                        ? 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
                        : 'bg-nanhu-gold-wash text-nanhu-gold-dark'
                  "
                >
                  <Check v-if="run.status === 'COMPLETED'" class="h-3 w-3" />
                  {{ runStatusLabel(run.status) }}
                </span>
                <span class="tabular-nums text-[11px] text-nanhu-ink-subtle">
                  {{ run.started_at.replace('T', ' ').slice(0, 19) }}
                </span>
              </div>
              <p class="mt-2 font-semibold text-nanhu-jade">{{ run.program_id }}</p>
              <p v-if="runWarnings(run)" class="mt-1 text-xs text-nanhu-cinnabar">{{ runWarnings(run) }}</p>
              <div class="mt-1 flex items-center gap-3 text-[11px] text-nanhu-ink-muted tabular-nums">
                <span v-if="run.min_obstacle_m !== null">2m 净空实测: {{ run.min_obstacle_m.toFixed(2) }} m</span>
                <span v-if="run.duration_ms !== null">耗时: {{ run.duration_ms }} ms</span>
              </div>
            </div>
          </div>
        </aside>
      </div>
    </Teleport>

    <ClearanceBlockedModal
      :open="clearanceModal.open"
      :program-name="clearanceModal.programName"
      :min-obstacle-m="clearanceModal.minObstacleM"
      :reason="clearanceModal.reason"
      :retrying="startingId === clearanceModal.programId"
      @close="clearanceModal.open = false"
      @retry="handleStartProgram(clearanceModal.programId)"
    />

    <AlertBellDrawer
      :notice="alertNotice"
      :unacked-count="unackedCount"
      :open="alertDrawerOpen"
      :alerts="alerts"
      :acking-id="ackingId"
      @close="alertDrawerOpen = false"
      @acknowledge="handleAcknowledge"
    />

    <EstopModal
      :open="estopModalOpen"
      :loading="estopLoading"
      @close="estopModalOpen = false"
      @confirm="handleEstopConfirm"
    />
  </AppShell>
</template>
