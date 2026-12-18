<script setup lang="ts">
import {
  AlertOctagon,
  CalendarClock,
  Check,
  ChevronDown,
  Copy,
  MonitorPlay,
  Play,
  Plus,
  Save,
  Settings2,
  ShieldCheck,
  Sparkles,
  Trash2
} from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import ClearanceBlockedModal from '@/components/ClearanceBlockedModal.vue'
import EstopModal from '@/components/EstopModal.vue'
import ProgramStepInspector from '@/components/ProgramStepInspector.vue'
import ProgramTimelineEditor from '@/components/ProgramTimelineEditor.vue'
import { useHotelWorkspace } from '@/composables/useHotelWorkspace'
import { cloneProgram, useProgramDraft } from '@/composables/useProgramDraft'
import { PRESET_PROGRAMS, THEME_OPTIONS } from '@/data/programTemplates'
import { api } from '@/services/api'
import type { HubEventItem, ProgramItem, ProgramRecord, ProgramRunRecord } from '@/types/api'

const programs = ref<ProgramRecord[]>([])
const runs = ref<ProgramRunRecord[]>([])
const { draft, dirty, cached, restored, canReplace, replaceDraft } = useProgramDraft(PRESET_PROGRAMS[0])
const mobilePanels = [{ id: 'library', label: '节目库' }, { id: 'timeline', label: '时间轴' }, { id: 'inspector', label: '编辑与定时' }] as const
const mobilePanel = ref<'library' | 'timeline' | 'inspector'>('timeline')
const libraryReady = ref(false)
const runningId = ref('')
const selectedStepIndex = ref<number>(0)
const inspectorTab = ref<'step' | 'schedule' | 'runs'>('step')
const showAdvancedSettings = ref(false)
const activeItemIndex = ref<number | null>(null)
const liveStatusText = ref<string>('')
const lastClearanceInfo = ref<{ ok: boolean; distance: number | null } | null>(null)
const timeScale = ref<number>(1.0)

const saving = ref(false)
const starting = ref(false)
const stopping = ref(false)
let startAttempt = 0
let programEvent = 0
const {
  activeSummary: summary, wsConnected, requestRefresh, refreshBase, unackedCount,
  alerts, alertNotice, alertDrawerOpen, ackingId, handleAcknowledge,
  estopModalOpen, estopLoading, estopNotice, handleEstopConfirm, toastMsg: toast, showToast
} = useHotelWorkspace({
  eventLimit: 0,
  onEvent: handleHubEvent,
  onProgramStopped: () => {
    clearRunningProgram()
    liveStatusText.value = '演出已中止'
    void loadRuns()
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
  runningId.value = ''
  activeItemIndex.value = null
}

function handleHubEvent(evt: HubEventItem) {
  if (evt.event_type === 'program_execution_event') {
    programEvent++
    const p = evt.payload
    const pid = String(p.program_id || '')
    const phase = String(p.phase || '')
    if (phase === 'STARTED' || phase === 'ITEM_STARTED') runningId.value = pid
    if (phase === 'STARTED') {
      activeItemIndex.value = 0
      liveStatusText.value = `正在执行《${String(p.program_name || pid)}》...`
      lastClearanceInfo.value = null
    } else if (phase === 'ITEM_STARTED') {
      const idx = typeof p.item_index === 'number' ? p.item_index : null
      activeItemIndex.value = idx
      liveStatusText.value = `执行步骤 #${idx !== null ? idx + 1 : '-'}`
    } else if (phase === 'CLEARANCE_CHECKED') {
      const dist = typeof p.min_obstacle_m === 'number' ? p.min_obstacle_m : null
      lastClearanceInfo.value = { ok: true, distance: dist }
      liveStatusText.value = `2 米净空校验通过${dist !== null ? `（最近障碍物 ${dist.toFixed(2)} m）` : ''}`
    } else if (phase === 'CLEARANCE_BLOCKED') {
      const dist = typeof p.min_obstacle_m === 'number' ? p.min_obstacle_m : null
      clearRunningProgram()
      lastClearanceInfo.value = { ok: false, distance: dist }
      liveStatusText.value = '2 米净空不足，已阻止起舞'
      clearanceModal.value = {
        open: true,
        programId: pid || draft.value.program_id,
        programName: String(p.program_name || draft.value.name),
        minObstacleM: dist,
        reason: dist === null ? '机器人未在线或未收到 2 米净空检测响应' : `最近障碍物 ${dist.toFixed(2)} m < 2.00 m`
      }
      void loadRuns()
    } else if (phase === 'COMPLETED' || phase === 'STOPPED' || phase === 'FAILED') {
      clearRunningProgram()
      liveStatusText.value =
        phase === 'COMPLETED' ? '节目演出已圆满完成' : phase === 'STOPPED' ? '节目已被紧急中止' : '节目执行失败'
      void loadRuns()
    }
  }
}

const isProgramRunning = computed(() => Boolean(runningId.value) || summary.value?.mutex.current?.task_kind === 'program_performing')
const editingDisabled = computed(() => !libraryReady.value || saving.value || starting.value || stopping.value || isProgramRunning.value)
const startBlocked = computed(() => estopLoading.value || estopModalOpen.value || summary.value?.robot.estop
  || summary.value?.mutex.current?.task_kind === 'manual_estop')

const selectedStep = computed(() => {
  if (draft.value.items.length === 0) return null
  const idx = Math.max(0, Math.min(selectedStepIndex.value, draft.value.items.length - 1))
  return draft.value.items[idx]
})

function handleSelectStep(idx: number, openInspector = true) {
  selectedStepIndex.value = idx
  inspectorTab.value = 'step'
  if (openInspector) mobilePanel.value = 'inspector'
}

function updateStepField(idx: number, patch: Partial<ProgramItem>) {
  const list = draft.value.items.map((it) => ({ ...it, params: { ...(it.params || {}) } }))
  if (!list[idx]) return
  list[idx] = { ...list[idx], ...patch }
  draft.value.items = list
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

let libraryRequest = 0
async function loadPrograms() {
  const request = ++libraryRequest
  try {
    const res = await api.getPrograms()
    if (request !== libraryRequest) return
    programs.value = res.items
    if (!libraryReady.value && !dirty.value && res.items.length) openProgram(res.items[0])
    libraryReady.value = true
  } catch {
    showToast(false, '节目库加载失败，请刷新后重试。')
  }
}

let runRequest = 0
async function loadRuns() {
  const request = ++runRequest
  const event = programEvent
  try {
    const res = await api.getProgramRuns(undefined, 15)
    if (request !== runRequest) return
    runs.value = res.items
    if (event !== programEvent) return
    const latest = res.items[0]
    if (latest?.status === 'RUNNING') runningId.value = latest.program_id
    else if (runningId.value) {
      clearRunningProgram()
      liveStatusText.value = latest ? runStatusLabel(latest.status) : ''
    }
  } catch {
    showToast(false, '执行记录刷新失败，请核实演出状态。')
  }
}

function refreshAll() {
  void refreshBase()
  void loadPrograms()
  void loadRuns()
}

function openProgram(prog: ProgramRecord) {
  replaceDraft(prog)
  selectedStepIndex.value = 0
  mobilePanel.value = 'timeline'
}

function selectProgram(prog: ProgramRecord) {
  if (saving.value || !canReplace()) return
  openProgram(prog)
}

function createBlankProgram() {
  if (saving.value || !canReplace()) return
  const suffix = Date.now().toString(36)
  replaceDraft({
    program_id: `prog_custom_${suffix}`,
    name: '新建大堂活动节目单',
    theme: 'lobby_activity',
    description: '自定义大堂主持与互动时间轴',
    mutex_policy: { lock_robot: true, pause_proactive_dialogue: true, pause_pms_claim: true },
    schedule: { mode: 'manual', cron: null, run_at: null, enabled: true },
    items: [
      {
        item_id: `it_${suffix}_1`,
        order: 0,
        offset_sec: 0,
        duration_sec: 2.0,
        type: 'speech',
        label: '欢迎词播报',
        params: { text: '欢迎来到嘉兴南湖雷迪森酒店！', lang: 'zh', speed: 1.0, screen_subtitle: '欢迎莅临嘉兴南湖雷迪森酒店' }
      }
    ]
  }, false)
  selectedStepIndex.value = 0
  mobilePanel.value = 'timeline'
}

async function createCopy(prog: ProgramRecord, template = false) {
  if (saving.value || !canReplace()) return
  const copy = cloneProgram(prog)
  // POST is an upsert. Never reuse an existing ID when importing a template.
  copy.program_id = `prog_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`
  if (!template) copy.name = `${prog.name.slice(0, 75)} (副本)`
  copy.schedule = { ...copy.schedule, mode: 'manual', enabled: false }
  saving.value = true
  try {
    const res = await api.createProgram(copy)
    openProgram(res.program)
    showToast(true, `已${template ? '导入' : '复制'}「${res.program.name}」，默认手动启动`)
    await loadPrograms()
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    saving.value = false
  }
}

async function handleDelete(prog: ProgramRecord) {
  if (saving.value || isProgramRunning.value) return
  const current = draft.value.program_id === prog.program_id
  const warning = current && dirty.value ? '未保存的修改也会丢失。' : ''
  if (!window.confirm(`确定删除节目单「${prog.name}」吗？${warning}删除后无法恢复。`)) return
  saving.value = true
  try {
    const result = await api.deleteProgram(prog.program_id)
    if (!result.ok) throw new Error('删除失败，请刷新后重试。')
    programs.value = programs.value.filter(item => item.program_id !== prog.program_id)
    if (current) openProgram(programs.value[0] ?? PRESET_PROGRAMS[0])
    showToast(true, `已删除「${prog.name}」`)
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    saving.value = false
  }
}

async function handleSave(): Promise<ProgramRecord | null> {
  if (saving.value || !libraryReady.value || isProgramRunning.value) return null
  saving.value = true
  try {
    const payload = cloneProgram(draft.value)
    const exists = programs.value.some((p) => p.program_id === payload.program_id)
    const res = exists
      ? await api.updateProgram(payload.program_id, payload)
      : await api.createProgram(payload)
    replaceDraft(res.program)
    showToast(true, `节目单「${res.program.name}」保存成功`)
    await loadPrograms()
    return res.program
  } catch (err) {
    showToast(false, (err as Error).message)
    return null
  } finally {
    saving.value = false
  }
}

async function handleStart(programIdOverride?: string) {
  if (editingDisabled.value || startBlocked.value) return
  const attempt = ++startAttempt
  const event = programEvent
  starting.value = true
  try {
    let targetId = programIdOverride
    if (!targetId) {
      const saved = await handleSave()
      if (!saved) return
      targetId = saved.program_id
    }
    // Saving can outlive this page or an operator's decision to stop.
    if (attempt !== startAttempt || startBlocked.value || isProgramRunning.value || event !== programEvent) return
    const res = await api.startProgram(targetId, timeScale.value, 'manual')
    if (!res.ok) throw new Error('演出启动失败。')
    if (attempt !== startAttempt) return
    if (event === programEvent) {
      runningId.value = targetId
      liveStatusText.value = '已下发启动大堂演出'
    }
    if (event === programEvent || runningId.value) clearanceModal.value.open = false
    await loadRuns()
    requestRefresh()
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    starting.value = false
  }
}

async function handleStopProgram() {
  if (stopping.value || !isProgramRunning.value) return
  startAttempt++
  stopping.value = true
  try {
    const result = await api.stopActiveProgram('manager_program_stop')
    if (!result.stopped) {
      const idle = result.reason === 'no_active_program'
      if (idle) clearRunningProgram()
      liveStatusText.value = idle ? '当前没有正在执行的演出' : '未能确认演出已停止，请核实现场状态'
      showToast(false, liveStatusText.value)
    } else {
      clearRunningProgram()
      liveStatusText.value = result.run?.status === 'STOPPED' ? '演出已中止' : '已提交停止请求，请核实执行记录'
      showToast(result.run?.status === 'STOPPED', liveStatusText.value)
    }
  } catch {
    showToast(false, '停止请求失败，请立即核实现场状态。')
  } finally {
    stopping.value = false
    void refreshBase()
    void loadRuns()
  }
}

function runStatusLabel(status: string) {
  switch (status) {
    case 'COMPLETED':
      return '已完成'
    case 'CLEARANCE_BLOCKED':
      return '2m 净空拦截'
    case 'STOPPED':
      return '已中止'
    case 'RUNNING':
      return '演出中'
    case 'FAILED':
      return '执行异常'
    default:
      return status
  }
}

function themeSceneTag(theme: string) {
  switch (theme) {
    case 'wedding':
      return '四季宴会厅 · 婚宴'
    case 'banquet':
      return '宴会厅礼宾主持'
    case 'lobby_activity':
      return '1F 大堂 · 互动演出'
    case 'vip_ceremony':
      return 'VIP 贵宾迎宾礼'
    default:
      return '自定义编排'
  }
}

onMounted(() => {
  void loadPrograms()
  void loadRuns()
})
onBeforeUnmount(() => { startAttempt++ })
watch(startBlocked, blocked => {
  if (blocked) startAttempt++
}, { flush: 'sync' })
watch(wsConnected, connected => {
  if (connected) void loadRuns()
})
</script>

<template>
  <AppShell
    full-height
    :estop-notice="estopNotice"
    :ws-connected="wsConnected"
    :robot-online="Boolean(summary?.robot.online)"
    :unacked-count="unackedCount"
    :last-updated-at="summary?.generated_at ?? ''"
    @open-alerts="alertDrawerOpen = true"
    @open-estop="estopModalOpen = true"
    @refresh="refreshAll"
  >
    <div class="flex min-h-0 flex-1 flex-col gap-3">
      <div
        v-if="toast" role="status"
        class="shrink-0 rounded-xl border px-4 py-2 text-xs font-medium shadow-sm"
        :class="
          toast.ok
            ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
            : 'border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
        "
      >
        {{ toast.text }}
      </div>

      <div v-if="dirty" role="status" class="flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-xl bg-amber-50 px-3 py-2 text-xs text-amber-900">
        <span>{{ restored ? '已恢复未保存的草稿' : '有未保存的修改' }} · {{ cached ? '仅保留在此标签页' : '浏览器暂时无法暂存' }}</span>
        <button type="button" class="rounded-lg bg-nanhu-jade px-3 py-2 text-white disabled:opacity-50 lg:hidden" :disabled="editingDisabled" @click="handleSave">保存节目单</button>
      </div>
      <nav aria-label="节目编排面板" class="grid grid-cols-3 gap-1 rounded-xl border border-nanhu-border bg-white p-1 text-sm lg:hidden">
        <button v-for="panel in mobilePanels" :key="panel.id" type="button" class="rounded-lg py-2.5 font-medium"
          :aria-pressed="mobilePanel === panel.id" :class="mobilePanel === panel.id ? 'bg-nanhu-jade text-white' : 'text-nanhu-ink-muted'"
          @click="mobilePanel = panel.id">{{ panel.label }}</button>
      </nav>
      <button v-if="isProgramRunning && mobilePanel !== 'timeline'" type="button"
        class="flex items-center justify-center gap-2 rounded-xl bg-nanhu-cinnabar px-3 py-2.5 text-sm font-semibold text-white disabled:opacity-50 lg:hidden"
        :disabled="stopping" @click="handleStopProgram">
        <AlertOctagon class="h-4 w-4" />停止演出
      </button>
      <div class="grid min-h-0 flex-1 grid-cols-1 gap-3.5 lg:grid-cols-[21%_minmax(0,1fr)_28%]">
        <!-- Left Column: Saved Programs & Templates -->
        <aside :class="{ 'max-lg:hidden': mobilePanel !== 'library' }" class="nanhu-card flex min-h-0 flex-col p-3.5">
          <div class="flex shrink-0 items-center justify-between gap-2">
            <div class="flex items-center gap-1.5">
              <CalendarClock class="h-4 w-4 text-nanhu-gold-dark" />
              <h2 class="panel-heading">节目库 ({{ programs.length }})</h2>
            </div>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded-lg bg-nanhu-jade px-2 py-1 text-xs font-semibold text-nanhu-gold-light hover:bg-nanhu-jade-mid"
              :disabled="saving || !libraryReady" @click="createBlankProgram"
            >
              <Plus class="h-3 w-3" />
              新建
            </button>
          </div>

          <div class="mt-3 min-h-0 space-y-1.5 overflow-y-auto pr-1 max-lg:max-h-48">
            <div
              v-if="programs.length === 0"
              class="rounded-xl border border-dashed border-nanhu-border bg-white/60 px-3 py-6 text-center text-xs text-nanhu-ink-subtle"
            >
              暂无已保存的节目单
            </div>

            <div
              v-for="prog in programs"
              :key="prog.program_id"
              class="group relative cursor-pointer rounded-xl border px-3 py-2.5 transition"
              tabindex="0" @keydown.enter.self="selectProgram(prog)"
              :class="
                draft.program_id === prog.program_id
                  ? 'border-nanhu-gold bg-nanhu-gold-wash/60 ring-1 ring-nanhu-gold/30'
                  : 'border-nanhu-border bg-white hover:border-nanhu-gold/50'
              "
              @click="selectProgram(prog)"
            >
              <span
                v-if="draft.program_id === prog.program_id"
                class="absolute left-0 top-2 bottom-2 w-1 rounded-r-full bg-nanhu-gold-dark"
              />
              <div class="flex items-start justify-between gap-1.5 pl-1">
                <div class="min-w-0">
                  <p class="truncate text-xs font-bold text-nanhu-jade">{{ prog.name }}</p>
                  <p class="mt-0.5 truncate text-xs text-nanhu-ink-muted">
                    {{ themeSceneTag(prog.theme) }} · {{ prog.items.length }} 步
                  </p>
                </div>
                <div class="flex shrink-0 items-center gap-0.5 opacity-80 group-hover:opacity-100" @click.stop>
                  <button
                    type="button"
                    class="rounded p-1 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade"
                    title="复制" :disabled="saving || !libraryReady"
                    @click="createCopy(prog)"
                  >
                    <Copy class="h-3 w-3" />
                  </button>
                  <button
                    type="button"
                    class="rounded p-1 text-nanhu-ink-subtle hover:bg-nanhu-cinnabar-wash hover:text-nanhu-cinnabar"
                    title="删除" :disabled="editingDisabled"
                    @click="handleDelete(prog)"
                  >
                    <Trash2 class="h-3 w-3" />
                  </button>
                </div>
              </div>
            </div>
          </div>

          <div class="mt-3 shrink-0 border-t border-nanhu-border pt-3">
            <div class="mb-2 flex items-center gap-1.5 text-xs font-semibold text-nanhu-gold-dark">
              <Sparkles class="h-3.5 w-3.5" />
              <span>节目模板</span>
            </div>
            <div class="grid gap-2 sm:grid-cols-2 lg:grid-cols-1">
              <button
                v-for="tpl in PRESET_PROGRAMS"
                :key="tpl.program_id"
                type="button"
                class="flex w-full items-center justify-between rounded-xl border border-nanhu-gold/30 bg-nanhu-gold-wash/55 px-2.5 py-2 text-left transition hover:border-nanhu-gold hover:bg-nanhu-gold-wash"
                :disabled="saving || !libraryReady" @click="createCopy(tpl, true)"
              >
                <div class="min-w-0">
                  <p class="truncate text-xs font-bold text-nanhu-jade">{{ tpl.name }}</p>
                  <p class="truncate text-xs text-nanhu-ink-muted">{{ themeSceneTag(tpl.theme) }}</p>
                </div>
                <span class="ml-1.5 shrink-0 rounded bg-nanhu-jade px-2 py-0.5 text-xs font-semibold text-nanhu-gold-light">
                  导入
                </span>
              </button>
            </div>
          </div>
        </aside>

        <!-- Center Column: Stage Controls + Timeline + Compact Step List -->
        <section class="nanhu-card flex min-h-0 flex-col p-3 sm:p-4" :class="{ 'max-lg:hidden': mobilePanel !== 'timeline' }">
          <div class="flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-b border-nanhu-border pb-3">
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <h2 class="panel-heading truncate">
                  {{ draft.name || '未命名节目单' }}
                </h2>
                <span class="shrink-0 rounded-full border border-nanhu-gold/35 bg-nanhu-gold-wash px-2 py-0.5 text-xs font-semibold text-nanhu-gold-dark">
                  {{ themeSceneTag(draft.theme) }}
                </span>
              </div>
              <p class="mt-1 line-clamp-2 text-xs text-nanhu-ink-muted">
                {{ draft.description || '演出期间自动锁定迎宾协调，保障大堂盛典秩序' }}
              </p>
            </div>

            <div class="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-xl border border-nanhu-border bg-white px-3 py-1.5 text-xs font-semibold text-nanhu-jade hover:bg-nanhu-mist disabled:opacity-50"
                :disabled="editingDisabled"
                @click="handleSave"
              >
                <Save class="h-3.5 w-3.5 text-nanhu-gold-dark" />
                {{ saving ? '保存中...' : '保存' }}
              </button>

              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-xl bg-nanhu-jade px-3.5 py-1.5 text-xs font-semibold text-nanhu-gold-light shadow-sm hover:bg-nanhu-jade-mid disabled:opacity-50"
                :disabled="editingDisabled || startBlocked"
                @click="handleStart()"
              >
                <Play class="h-3.5 w-3.5" />
                {{ starting ? '启动中...' : '一键启动' }}
              </button>

              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-xl bg-nanhu-cinnabar px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-700 disabled:opacity-50"
                :disabled="stopping || !isProgramRunning"
                @click="handleStopProgram"
              >
                <AlertOctagon class="h-3.5 w-3.5" />
                停止演出
              </button>

              <RouterLink
                to="/screen"
                class="inline-flex items-center gap-1 rounded-xl border border-nanhu-gold/40 bg-nanhu-gold-wash px-2.5 py-1.5 text-xs font-semibold text-nanhu-gold-dark hover:bg-nanhu-gold/20"
                target="_blank" rel="noopener" aria-label="预览大堂公屏" title="打开大堂公屏预览"
              >
                <MonitorPlay class="h-3.5 w-3.5" />
                <span class="hidden sm:inline">公屏</span>
              </RouterLink>

              <button
                type="button"
                class="inline-flex items-center justify-center rounded-xl border border-nanhu-border bg-white p-1.5 text-nanhu-ink-muted hover:border-nanhu-gold hover:text-nanhu-jade"
                title="演示速度与定时高级设置"
                @click="inspectorTab = 'schedule'; mobilePanel = 'inspector'; showAdvancedSettings = true"
              >
                <Settings2 class="h-3.5 w-3.5" />
              </button>
            </div>
          </div>

          <!-- Live Status & Clearance Strip -->
          <div
            v-if="liveStatusText || lastClearanceInfo"
            class="mt-2.5 flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-xl border px-3 py-1.5 text-xs"
            :class="
              lastClearanceInfo && !lastClearanceInfo.ok
                ? 'border-nanhu-cinnabar/35 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
                : 'border-nanhu-border bg-nanhu-mist text-nanhu-jade'
            "
          >
            <span class="font-medium">{{ liveStatusText }}</span>
            <span v-if="lastClearanceInfo" class="inline-flex items-center gap-1 font-semibold">
              <ShieldCheck class="h-3.5 w-3.5" />
              {{
                lastClearanceInfo.ok
                  ? `2m 净空通过 (${lastClearanceInfo.distance?.toFixed(2) ?? '≥2.00'} m)`
                  : `2m 净空拦截 (${lastClearanceInfo.distance?.toFixed(2) ?? '异常'} m)`
              }}
            </span>
          </div>

          <div class="mt-3 flex min-h-0 flex-1 flex-col">
            <ProgramTimelineEditor
              v-model:items="draft.items"
              :selected-index="selectedStepIndex"
              :active-item-index="runningId === draft.program_id ? activeItemIndex : null"
              :disabled="editingDisabled"
              @select="handleSelectStep"
            />
          </div>
        </section>

        <!-- Right Column: Step Inspector / Schedule & Demo Settings / Run Logs -->
        <aside :class="{ 'max-lg:hidden': mobilePanel !== 'inspector' }" class="nanhu-card flex min-h-0 flex-col p-3.5">
          <div class="grid shrink-0 grid-cols-3 gap-1 rounded-xl border border-nanhu-border bg-white p-1 text-xs">
            <button
              type="button"
              class="rounded-lg py-1.5 font-semibold transition"
              :class="inspectorTab === 'step' ? 'bg-nanhu-jade text-nanhu-gold-light' : 'text-nanhu-ink-muted hover:text-nanhu-jade'"
              @click="inspectorTab = 'step'"
            >
              步骤参数
            </button>
            <button
              type="button"
              class="rounded-lg py-1.5 font-semibold transition"
              :class="inspectorTab === 'schedule' ? 'bg-nanhu-jade text-nanhu-gold-light' : 'text-nanhu-ink-muted hover:text-nanhu-jade'"
              @click="inspectorTab = 'schedule'"
            >
              节目与定时
            </button>
            <button
              type="button"
              class="rounded-lg py-1.5 font-semibold transition"
              :class="inspectorTab === 'runs' ? 'bg-nanhu-jade text-nanhu-gold-light' : 'text-nanhu-ink-muted hover:text-nanhu-jade'"
              @click="inspectorTab = 'runs'"
            >
              执行记录
            </button>
          </div>

          <div class="mt-3 min-h-0 flex-1 overflow-y-auto pr-1">
            <!-- Tab 1: Selected Step Inspector -->
            <ProgramStepInspector
              v-if="inspectorTab === 'step'"
              :item="selectedStep"
              :index="selectedStepIndex"
              :disabled="editingDisabled"
              @update-field="updateStepField"
              @update-param="updateStepParam"
            />

            <!-- Tab 2: Program Metadata, Schedule & Quiet Demo Settings -->
            <fieldset v-else-if="inspectorTab === 'schedule'" :disabled="editingDisabled" class="min-w-0 space-y-3 text-xs">
              <div class="rounded-xl border border-nanhu-border bg-white p-3 space-y-3">
                <div>
                  <label class="block text-xs font-semibold text-nanhu-jade">节目名称</label>
                  <input
                    v-model="draft.name" maxlength="80" aria-label="节目名称"
                    type="text"
                    class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                  />
                </div>
                <div>
                  <label class="block text-xs font-semibold text-nanhu-jade">活动主题</label>
                  <select
                    v-model="draft.theme"
                    class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                  >
                    <option v-for="opt in THEME_OPTIONS" :key="opt.value" :value="opt.value">
                      {{ opt.label }}
                    </option>
                  </select>
                </div>
                <div>
                  <label class="block text-xs font-semibold text-nanhu-jade">节目描述</label>
                  <textarea
                    v-model="draft.description"
                    rows="2"
                    class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                  />
                </div>
              </div>

              <div class="rounded-xl border border-nanhu-border bg-white p-3 space-y-2.5">
                <div class="flex items-center justify-between">
                  <span class="text-xs font-semibold text-nanhu-jade">调度方式</span>
                  <label class="inline-flex items-center gap-1.5 text-xs font-medium text-nanhu-ink-muted">
                    <input v-model="draft.schedule.enabled" type="checkbox" class="rounded text-nanhu-jade" />
                    启用定时
                  </label>
                </div>
                <select
                  v-model="draft.schedule.mode"
                  class="w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                >
                  <option value="manual">手动启动</option>
                  <option value="scheduled">定时自动演出</option>
                </select>
                <div>
                  <label class="block text-xs font-medium text-nanhu-ink-muted">定时触发规则 (Cron)</label>
                  <input
                    v-model="draft.schedule.cron"
                    type="text"
                    :disabled="draft.schedule.mode !== 'scheduled'"
                    placeholder="0 18 * * *"
                    class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 font-mono text-xs disabled:bg-nanhu-mist focus:border-nanhu-gold focus:outline-none"
                  />
                </div>
              </div>

              <!-- Collapsible Demo / Debug Settings -->
              <div class="rounded-xl border border-nanhu-border bg-white/80">
                <button
                  type="button"
                  class="flex w-full items-center justify-between px-3 py-2 text-xs font-semibold text-nanhu-ink-muted hover:text-nanhu-jade"
                  @click="showAdvancedSettings = !showAdvancedSettings"
                >
                  <span>演示与高级设置</span>
                  <ChevronDown
                    class="h-3.5 w-3.5 transition-transform"
                    :class="showAdvancedSettings ? 'rotate-180' : ''"
                  />
                </button>
                <div v-if="showAdvancedSettings" class="space-y-2.5 border-t border-nanhu-border p-3">
                  <div>
                    <label class="block text-xs font-medium text-nanhu-ink-muted">现场演示倍速</label>
                    <select
                      v-model.number="timeScale"
                      class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                    >
                      <option :value="1.0">1.0x 标准原速</option>
                      <option :value="0.4">0.4x 快速演示</option>
                    </select>
                  </div>
                  <div>
                    <label class="block text-xs font-medium text-nanhu-ink-muted">内部节目编号</label>
                    <p class="mt-1 break-all rounded-lg bg-nanhu-mist px-2.5 py-1.5 font-mono text-xs text-nanhu-ink-muted">
                      {{ draft.program_id }}
                    </p>
                  </div>
                </div>
              </div>
            </fieldset>

            <!-- Tab 3: Recent Execution Runs -->
            <div v-else class="space-y-2">
              <div
                v-if="runs.length === 0"
                class="rounded-xl border border-dashed border-nanhu-border bg-white/60 py-10 text-center text-xs text-nanhu-ink-subtle"
              >
                暂无演出执行记录
              </div>

              <div
                v-for="run in runs.slice(0, 10)"
                :key="run.run_id"
                class="rounded-xl border border-nanhu-border bg-white p-2.5 text-xs"
              >
                <div class="flex items-center justify-between gap-2">
                  <span
                    class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-semibold"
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
                  <span class="tabular-nums text-xs text-nanhu-ink-subtle">
                    {{ run.started_at.replace('T', ' ').slice(0, 19) }}
                  </span>
                </div>
                <p class="mt-1.5 truncate font-semibold text-nanhu-jade">{{ run.program_id }}</p>
                <div class="mt-1 flex items-center gap-2 text-xs text-nanhu-ink-muted tabular-nums">
                  <span v-if="run.min_obstacle_m !== null">净空 {{ run.min_obstacle_m.toFixed(2) }} m</span>
                  <span v-if="run.duration_ms !== null">耗时 {{ run.duration_ms }} ms</span>
                </div>
              </div>
            </div>
          </div>
        </aside>
      </div>
    </div>

    <ClearanceBlockedModal
      :open="clearanceModal.open"
      :program-name="clearanceModal.programName"
      :min-obstacle-m="clearanceModal.minObstacleM"
      :reason="clearanceModal.reason"
      :retrying="starting"
      @close="clearanceModal.open = false"
      @retry="handleStart(clearanceModal.programId)"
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
