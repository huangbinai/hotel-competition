<script setup lang="ts">
import {
  AlertOctagon,
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  CalendarClock,
  Camera,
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
  ShieldAlert,
  ShieldCheck,
  Smile,
  Sparkles,
  Trash2,
  X
} from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import ClearanceBlockedModal from '@/components/ClearanceBlockedModal.vue'
import { useBotState } from '@/composables/useBotState'
import {
  DANCE_OPTIONS,
  EXPRESSION_OPTIONS,
  formatGestureName,
  formatHeadScreenName,
  formatThemeLabel,
  GESTURE_OPTIONS,
  HEAD_SCREEN_OPTIONS,
  THEME_OPTIONS
} from '@/data/hotelCatalog'
import {
  api,
  formatApiError,
  type CatalogItem,
  type ProgramItem,
  type ProgramItemType,
  type ProgramRecord,
  type ProgramRun
} from '@/services/api'

const { activeTask, motionPaused, estopActive, showToast, refreshAll } = useBotState()

const activeTab = ref<'programs' | 'actions'>('programs')

const programs = ref<ProgramRecord[]>([])
const runs = ref<ProgramRun[]>([])
const dances = ref<CatalogItem[]>([])
const gestures = ref<CatalogItem[]>([])
const loading = ref(true)
const loadError = ref('')

const startingId = ref<string | null>(null)
const stopping = ref(false)
const saving = ref(false)
const triggeringActionId = ref<string | null>(null)
const runsDrawerOpen = ref(false)

// Visual Timeline Program Editor Drawer state
const editorOpen = ref(false)
const editingProgramId = ref<string | null>(null)
const draft = ref<{ name: string; theme: string; description: string; items: ProgramItem[] }>({
  name: '',
  theme: 'lobby_activity',
  description: '',
  items: []
})
const expandedStepIdx = ref<number | null>(0)
const dragSource = ref<number | null>(null)

// Clearance blocked modal state
const clearanceModal = ref<{
  open: boolean
  programId: string | null
  actionId: string | null
  programName: string
  minObstacleM: number | null
  reason: string
}>({
  open: false,
  programId: null,
  actionId: null,
  programName: '',
  minObstacleM: null,
  reason: ''
})

let followUpTimer: number | undefined

const isProgramRunning = computed(() => activeTask.value?.kind === 'program')
const runningProgramId = computed(() => (isProgramRunning.value ? String(activeTask.value?.program_id || '') : ''))
const runningProgressPct = computed(() => {
  if (!isProgramRunning.value) return 0
  const raw = Number(activeTask.value?.progress_pct ?? 0)
  return Number.isFinite(raw) ? Math.min(100, Math.max(0, raw)) : 0
})
const runningProgramLabel = computed(() => {
  if (!isProgramRunning.value) return ''
  const name = String(activeTask.value?.name || '大堂迎宾演出')
  const stepNum = Number(activeTask.value?.step_number ?? 0)
  const total = Number(activeTask.value?.total_steps ?? 0)
  const stepLabel = String(activeTask.value?.step_label || '')
  if (total > 0 && stepNum > 0) {
    return `正在演出《${name}》· 第 ${stepNum}/${total} 步${stepLabel ? `（${stepLabel}）` : ''}`
  }
  return `正在演出《${name}》（主动问候已自动静音）`
})

const editingDisabled = computed(() => saving.value || Boolean(startingId.value) || stopping.value)
const startBlocked = computed(() => estopActive.value || motionPaused.value || isProgramRunning.value)

const editorThemeOptions = THEME_OPTIONS.filter((opt) => opt.value !== 'vip_ceremony')

watch(isProgramRunning, (running, wasRunning) => {
  if (wasRunning && !running) {
    void loadRunsOnly()
  }
})

function stepMeta(type: unknown) {
  switch (String(type || '')) {
    case 'speech':
      return { name: '语音播报', short: '播报', badge: 'bg-sky-50 text-sky-800 border-sky-200', icon: MessageSquareText }
    case 'head_screen':
      return { name: '曲面头屏', short: '头屏', badge: 'bg-indigo-50 text-indigo-800 border-indigo-200', icon: MonitorPlay }
    case 'expression':
      return { name: '面部表情', short: '表情', badge: 'bg-purple-50 text-purple-800 border-purple-200', icon: Smile }
    case 'gesture':
      return { name: '礼仪动作', short: '礼仪', badge: 'bg-nanhu-mist text-nanhu-jade border-nanhu-celadon', icon: Hand }
    case 'dance':
      return { name: '迎宾舞蹈', short: '迎宾舞', badge: 'bg-nanhu-gold-wash text-nanhu-gold-dark border-nanhu-gold/40', icon: Music2 }
    case 'countdown_photo':
      return { name: '倒计时合影', short: '合影', badge: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border-nanhu-cinnabar/30', icon: Camera }
    default:
      return { name: '互动环节', short: '互动', badge: 'bg-nanhu-paper text-nanhu-ink-muted border-nanhu-border', icon: Sparkles }
  }
}

function stepChipLabel(step: ProgramItem): string {
  const raw = (step.label || '').trim()
  if (raw && raw.length <= 7) return raw
  if (step.type === 'dance') return '迎宾舞'
  if (step.type === 'gesture') return formatGestureName(step.gesture_id)
  return stepMeta(step.type).short
}

function summarizeStep(step: ProgramItem): string {
  if (step.type === 'speech') {
    const txt = String(step.text || '').trim()
    return txt ? `“${txt.slice(0, 24)}${txt.length > 24 ? '…' : ''}”` : '主持人欢迎辞'
  }
  if (step.type === 'head_screen') {
    return formatHeadScreenName(step.asset_id)
  }
  if (step.type === 'expression') {
    const found = EXPRESSION_OPTIONS.find((e) => e.value === step.expression_id || e.asset_id === step.asset_id)
    return found ? found.label : formatHeadScreenName(step.asset_id)
  }
  if (step.type === 'gesture') {
    return formatGestureName(step.gesture_id)
  }
  if (step.type === 'dance') {
    return `${formatGestureName(step.gesture_id)}（2m 净空保护）`
  }
  if (step.type === 'countdown_photo') {
    return `${Number(step.countdown_sec ?? 3)}-2-1 嘉宾合影留念`
  }
  return step.label || '演出环节'
}

function totalDuration(items: ProgramItem[]): number {
  return items.reduce((sum, it) => sum + Math.max(0.5, Number(it.duration_sec) || 1), 0)
}

function runStatusBadge(status: string): { label: string; cls: string } {
  const key = status.toLowerCase()
  if (key === 'completed' || key === 'succeeded') {
    return { label: '圆满完成', cls: 'bg-emerald-50 text-emerald-800 border-emerald-200' }
  }
  if (key === 'blocked') {
    return { label: '净空拦截', cls: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border-nanhu-cinnabar/30' }
  }
  if (key === 'stopped') {
    return { label: '已中止', cls: 'bg-nanhu-gold-wash text-nanhu-gold-dark border-nanhu-gold/40' }
  }
  if (key === 'failed') {
    return { label: '执行异常', cls: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border-nanhu-cinnabar/30' }
  }
  return { label: '进行中', cls: 'bg-nanhu-mist text-nanhu-jade border-nanhu-celadon' }
}

function cloneItems(items: ProgramItem[]): ProgramItem[] {
  return items.map((it) => ({
    ...it,
    ...(it.type === 'speech' && !it.lang ? { lang: 'zh' } : {})
  }))
}

async function loadRunsOnly() {
  try {
    runs.value = (await api.getProgramRuns()).runs
  } catch {
    // Non-blocking.
  }
}

async function loadAll() {
  loading.value = true
  loadError.value = ''
  try {
    const [p, r, cat] = await Promise.all([api.getPrograms(), api.getProgramRuns(), api.getCatalog()])
    programs.value = p.programs
    runs.value = r.runs
    dances.value = cat.dances
    gestures.value = cat.gestures
  } catch (err) {
    loadError.value = formatApiError(err)
    showToast(`加载节目单失败：${loadError.value}`, 'error')
  } finally {
    loading.value = false
  }
}

function openCreateEditor() {
  editingProgramId.value = null
  draft.value = {
    name: '南湖大堂迎宾盛典',
    theme: 'lobby_activity',
    description: '适用于大堂宾客接待、会议迎宾或晚间互动仪式',
    items: [
      { type: 'head_screen', label: '热情迎宾主题屏', asset_id: 'hotel_banner_welcome', duration_sec: 1.0 },
      {
        type: 'speech',
        label: '开场迎宾欢迎辞',
        text: '欢迎各位宾客莅临嘉兴南湖雷迪森酒店，祝您度过美好时光！',
        lang: 'zh',
        duration_sec: 2.0
      },
      { type: 'gesture', label: '挥手致意礼仪', gesture_id: 'wave_hands', duration_sec: 1.5 }
    ]
  }
  expandedStepIdx.value = 0
  editorOpen.value = true
}

function openEditEditor(prog: ProgramRecord) {
  editingProgramId.value = prog.program_id
  draft.value = {
    name: prog.name,
    theme: prog.theme === 'vip_ceremony' ? 'lobby_activity' : prog.theme || 'custom',
    description: prog.description || '',
    items: cloneItems(prog.items)
  }
  expandedStepIdx.value = 0
  editorOpen.value = true
}

function closeEditor() {
  if (saving.value) return
  editorOpen.value = false
}

function addStep(type: ProgramItemType) {
  const presets: Record<ProgramItemType, ProgramItem> = {
    speech: {
      type: 'speech',
      label: '主持欢迎辞',
      text: '欢迎光临嘉兴南湖雷迪森酒店！',
      lang: 'zh',
      duration_sec: 2.0
    },
    head_screen: {
      type: 'head_screen',
      label: '切换主题头屏',
      asset_id: 'hotel_banner_welcome',
      duration_sec: 1.0
    },
    expression: {
      type: 'expression',
      label: '礼貌微笑表情',
      expression_id: 'smile',
      asset_id: 'hotel_expr_smile',
      duration_sec: 1.0
    },
    gesture: {
      type: 'gesture',
      label: '礼仪致意动作',
      gesture_id: 'bow_welcome',
      duration_sec: 1.5
    },
    dance: {
      type: 'dance',
      label: '主题迎宾舞',
      gesture_id: 'wedding_celebration_01',
      duration_sec: 3.0
    },
    countdown_photo: {
      type: 'countdown_photo',
      label: '3-2-1 嘉宾合影',
      countdown_sec: 3,
      prompt_text: '请各位来宾面向镜头微笑，3-2-1 合影留念！',
      gesture_id: 'hand_heart',
      duration_sec: 3.0
    }
  }
  draft.value.items.push(presets[type])
  expandedStepIdx.value = draft.value.items.length - 1
}

function moveStep(from: number, to: number) {
  if (from < 0 || to < 0 || from >= draft.value.items.length || to >= draft.value.items.length || from === to) return
  const list = [...draft.value.items]
  const [moved] = list.splice(from, 1)
  list.splice(to, 0, moved)
  draft.value.items = list
  expandedStepIdx.value = to
}

function removeStep(idx: number) {
  if (draft.value.items.length <= 1) return
  draft.value.items.splice(idx, 1)
  if (expandedStepIdx.value !== null) {
    expandedStepIdx.value = Math.min(expandedStepIdx.value, draft.value.items.length - 1)
  }
}

function updateExpression(step: ProgramItem, exprValue: string) {
  step.expression_id = exprValue
  const found = EXPRESSION_OPTIONS.find((e) => e.value === exprValue)
  if (found) step.asset_id = found.asset_id
}

async function saveDraft(startAfter = false) {
  const cleanName = draft.value.name.trim()
  if (!cleanName) {
    showToast('请输入节目名称', 'warn')
    return
  }
  if (!draft.value.items.length) {
    showToast('请至少添加一个演出环节', 'warn')
    return
  }
  saving.value = true
  try {
    const payload = {
      name: cleanName,
      theme: draft.value.theme || 'custom',
      description: draft.value.description.trim(),
      items: cloneItems(draft.value.items)
    }
    const res = editingProgramId.value
      ? await api.updateProgram(editingProgramId.value, payload)
      : await api.createProgram(payload)
    if (!res.ok) throw new Error('保存节目失败')
    editorOpen.value = false
    showToast(`节目《${res.program.name}》已保存`, 'info')
    await loadAll()
    if (startAfter) {
      await startProgram(res.program)
    }
  } catch (err) {
    showToast(`保存失败：${formatApiError(err)}`, 'error')
  } finally {
    saving.value = false
  }
}

async function cloneProgram(prog: ProgramRecord) {
  if (editingDisabled.value) return
  saving.value = true
  try {
    const res = await api.createProgram({
      name: `${prog.name.slice(0, 60)}（副本）`,
      theme: prog.theme === 'vip_ceremony' ? 'lobby_activity' : prog.theme || 'custom',
      description: prog.description || '',
      items: cloneItems(prog.items)
    })
    if (res.ok) {
      showToast(`已复制节目《${res.program.name}》`, 'info')
      await loadAll()
    }
  } catch (err) {
    showToast(`复制节目失败：${formatApiError(err)}`, 'error')
  } finally {
    saving.value = false
  }
}

async function deleteProgram(prog: ProgramRecord) {
  if (editingDisabled.value) return
  if (typeof window.confirm === 'function' && !window.confirm(`确定删除节目《${prog.name}》吗？删除后无法恢复。`)) return
  saving.value = true
  try {
    const res = await api.deleteProgram(prog.program_id)
    if (res.ok) {
      showToast(`已移除节目《${prog.name}》`, 'info')
      await loadAll()
    } else {
      showToast(`删除失败：${res.detail || res.error || ''}`, 'warn')
    }
  } catch (err) {
    showToast(`删除失败：${formatApiError(err)}`, 'error')
  } finally {
    saving.value = false
  }
}

async function startProgram(prog: ProgramRecord) {
  if (startingId.value) return
  startingId.value = prog.program_id
  try {
    const res = await api.startProgram(prog.program_id)
    if (res.ok) {
      clearanceModal.value.open = false
      showToast(`已开始演出《${prog.name}》（主动问候已自动静音）`, 'info')
    } else if (res.error === 'CLEARANCE_BLOCKED') {
      clearanceModal.value = {
        open: true,
        programId: prog.program_id,
        actionId: null,
        programName: prog.name,
        minObstacleM: typeof res.min_obstacle_m === 'number' ? res.min_obstacle_m : null,
        reason: res.detail || '周围 2 米安全净空未通过检测'
      }
    } else {
      showToast(`演出未启动：${res.detail || res.error || '当前不满足安全条件'}`, 'warn')
    }
    await refreshAll(true)
    window.clearTimeout(followUpTimer)
    followUpTimer = window.setTimeout(() => {
      void loadRunsOnly()
      void refreshAll(true)
    }, 1500)
  } catch (err) {
    showToast(`启动节目失败：${formatApiError(err)}`, 'error')
  } finally {
    startingId.value = null
  }
}

async function stopProgram() {
  if (stopping.value) return
  stopping.value = true
  try {
    const res = await api.stopProgram()
    showToast(res.ok ? '已请求中止当前演出，请现场确认停稳' : `停止失败：${res.detail || res.error || ''}`, res.ok ? 'warn' : 'error')
    await refreshAll(true)
    await loadRunsOnly()
  } catch (err) {
    showToast(`停止演出失败：${formatApiError(err)}`, 'error')
  } finally {
    stopping.value = false
  }
}

async function triggerItem(item: CatalogItem) {
  if (triggeringActionId.value) return
  triggeringActionId.value = item.id
  try {
    const res = await api.performAction(item.id)
    if (res.ok) {
      clearanceModal.value.open = false
      showToast(`已执行：${item.label}`, 'info')
    } else if (res.error === 'CLEARANCE_BLOCKED') {
      clearanceModal.value = {
        open: true,
        programId: null,
        actionId: item.id,
        programName: item.label,
        minObstacleM: typeof res.min_obstacle_m === 'number' ? res.min_obstacle_m : null,
        reason: res.detail || `净空不足（要求 ≥ ${item.clearance_m.toFixed(1)} m）`
      }
    } else {
      showToast(`安全拦截：${res.detail || res.error || '当前不满足安全条件'}`, 'warn')
    }
    await refreshAll(true)
  } catch (err) {
    showToast(`动作执行失败：${formatApiError(err)}`, 'error')
  } finally {
    triggeringActionId.value = null
  }
}

async function retryClearance() {
  if (clearanceModal.value.programId) {
    const prog = programs.value.find((p) => p.program_id === clearanceModal.value.programId)
    if (prog) await startProgram(prog)
  } else if (clearanceModal.value.actionId) {
    const item = [...dances.value, ...gestures.value].find((x) => x.id === clearanceModal.value.actionId)
    if (item) await triggerItem(item)
  }
}

onMounted(() => void loadAll())
onBeforeUnmount(() => window.clearTimeout(followUpTimer))
</script>

<template>
  <div class="space-y-3.5">
    <div
      v-if="loadError"
      class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash px-4 py-2.5 text-xs text-nanhu-cinnabar"
    >
      <span class="inline-flex items-center gap-1.5 font-medium">
        <AlertTriangle class="h-4 w-4 shrink-0" />
        节目库载入失败：{{ loadError }}
      </span>
      <button
        type="button"
        class="rounded-lg bg-nanhu-jade px-3 py-1 font-semibold text-white hover:bg-nanhu-jade-mid"
        @click="loadAll"
      >
        重新载入
      </button>
    </div>

    <!-- Compact Stage Action Header with 2 In-Page Sub-Tabs -->
    <section class="nanhu-card flex flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-5">
      <div class="flex flex-wrap items-center gap-3">
        <div role="tablist" aria-label="节目演出视图" class="inline-flex rounded-xl bg-[#e7efec] p-1 text-xs">
          <button
            type="button"
            role="tab"
            data-testid="programs-tab-list"
            :aria-selected="activeTab === 'programs'"
            class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-semibold transition"
            :class="activeTab === 'programs' ? 'bg-white text-nanhu-jade shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
            @click="activeTab = 'programs'"
          >
            <CalendarClock class="h-3.5 w-3.5" />
            酒店节目单 ({{ programs.length }})
          </button>
          <button
            type="button"
            role="tab"
            data-testid="programs-tab-actions"
            :aria-selected="activeTab === 'actions'"
            class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-semibold transition"
            :class="activeTab === 'actions' ? 'bg-white text-nanhu-jade shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
            @click="activeTab = 'actions'"
          >
            <Music2 class="h-3.5 w-3.5" />
            单舞与快捷动作
          </button>
        </div>
        <p class="hidden text-xs text-nanhu-ink-muted xl:block">
          起舞前自动完成 2 米安全净空核验，演出期间自动静音主动对话
        </p>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-xl border border-nanhu-border bg-white px-3 py-1.5 text-xs font-semibold text-nanhu-jade transition hover:bg-nanhu-mist"
          @click="runsDrawerOpen = true"
        >
          <History class="h-3.5 w-3.5 text-nanhu-gold-dark" />
          <span>演出记录 ({{ runs.length }})</span>
        </button>

        <button
          type="button"
          data-testid="create-program-btn"
          :disabled="editingDisabled"
          class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-jade px-3.5 py-1.5 text-xs font-semibold text-white shadow-xs transition hover:bg-nanhu-jade-mid disabled:opacity-50"
          @click="openCreateEditor"
        >
          <Plus class="h-3.5 w-3.5" />
          <span>新建节目</span>
        </button>
      </div>
    </section>

    <!-- Live Performing Status Bar -->
    <section
      class="rounded-2xl border px-4 py-2.5 text-xs transition"
      :class="
        estopActive || motionPaused
          ? 'border-nanhu-cinnabar/35 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
          : isProgramRunning
            ? 'border-emerald-200 bg-emerald-50/90 text-emerald-900 shadow-xs'
            : 'border-nanhu-border bg-white/95 text-nanhu-ink-muted'
      "
    >
      <div class="flex flex-wrap items-center justify-between gap-2.5">
        <div class="flex flex-wrap items-center gap-2">
          <span
            class="h-2 w-2 rounded-full"
            :class="
              estopActive || motionPaused
                ? 'bg-nanhu-cinnabar'
                : isProgramRunning
                  ? 'animate-ping bg-emerald-600'
                  : 'bg-[#8ea19f]'
            "
          />
          <span class="font-semibold" :class="isProgramRunning || estopActive || motionPaused ? '' : 'text-nanhu-ink'">
            {{
              estopActive
                ? '急停已激活，演出与动作均已安全锁定'
                : motionPaused
                  ? '移动已暂停，恢复移动后可启动大堂演出'
                  : isProgramRunning
                    ? runningProgramLabel
                    : '暂无演出进行中，可随时点击下方节目卡片一键演出'
            }}
          </span>
        </div>

        <button
          type="button"
          :disabled="stopping || !isProgramRunning"
          class="inline-flex items-center gap-1.5 rounded-lg bg-nanhu-cinnabar px-3 py-1 text-xs font-semibold text-white transition hover:bg-red-700 disabled:opacity-45"
          @click="stopProgram"
        >
          <AlertOctagon class="h-3.5 w-3.5" />
          <span>{{ stopping ? '停止中…' : '停止演出' }}</span>
        </button>
      </div>

      <div v-if="isProgramRunning" class="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-emerald-200/70">
        <div
          class="h-full rounded-full bg-nanhu-jade transition-all duration-300"
          :style="{ width: `${Math.max(8, runningProgressPct)}%` }"
        />
      </div>
    </section>

    <!-- Tab 1: Compact 2x2 Hotel Preset Programs Wall -->
    <section v-show="activeTab === 'programs'">
      <div v-if="loading && !programs.length" class="nanhu-card py-10 text-center text-xs text-nanhu-ink-muted">
        正在载入酒店节目库…
      </div>

      <div v-else class="grid grid-cols-1 gap-4 md:grid-cols-2">
        <article
          v-for="p in programs"
          :key="p.program_id"
          class="nanhu-card flex flex-col justify-between p-4 transition duration-150 hover:border-nanhu-jade/35 sm:p-5"
          :class="runningProgramId === p.program_id ? 'ring-2 ring-emerald-500/50' : ''"
        >
          <div>
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span class="rounded-full border border-nanhu-gold/35 bg-nanhu-gold-wash px-2.5 py-0.5 text-[11px] font-semibold text-nanhu-gold-dark">
                {{ formatThemeLabel(p.theme) }}
              </span>
              <span class="rounded-full bg-nanhu-mist px-2.5 py-0.5 text-[11px] font-medium tabular-nums text-nanhu-jade">
                {{ p.items.length }} 步 · 约 {{ totalDuration(p.items).toFixed(0) }} 秒
              </span>
            </div>

            <h4 class="mt-2.5 font-serif text-[17px] font-bold text-nanhu-jade">{{ p.name }}</h4>
            <p class="mt-1 line-clamp-2 text-xs leading-relaxed text-nanhu-ink-muted">
              {{ p.description || '大堂智能迎宾与仪式互动流程' }}
            </p>

            <!-- Sleek Single-Line Horizontal Flow Summary Strip -->
            <div class="mt-3 flex flex-wrap items-center gap-1 rounded-xl border border-nanhu-border bg-nanhu-paper/65 px-2.5 py-2 text-[11px]">
              <template v-for="(step, idx) in p.items" :key="idx">
                <span
                  class="inline-flex items-center rounded-md border px-1.5 py-0.5 font-medium"
                  :class="stepMeta(step.type).badge"
                >
                  {{ stepChipLabel(step) }}
                </span>
                <span v-if="idx < p.items.length - 1" class="text-nanhu-ink-subtle" aria-hidden="true">→</span>
              </template>
            </div>
          </div>

          <div class="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-nanhu-border pt-3">
            <div class="flex items-center gap-2">
              <button
                type="button"
                :disabled="startingId !== null || startBlocked"
                class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-jade px-3.5 py-1.5 text-xs font-semibold text-white shadow-xs transition hover:bg-nanhu-jade-mid disabled:opacity-50"
                @click="startProgram(p)"
              >
                <Play class="h-3.5 w-3.5" />
                <span>{{ startingId === p.program_id ? '启动中…' : '开始演出' }}</span>
              </button>
              <button
                type="button"
                data-testid="edit-program-btn"
                :disabled="editingDisabled"
                class="inline-flex items-center gap-1 rounded-xl border border-nanhu-border bg-white px-3 py-1.5 text-xs font-semibold text-nanhu-jade transition hover:bg-nanhu-mist disabled:opacity-50"
                @click="openEditEditor(p)"
              >
                <Pencil class="h-3.5 w-3.5 text-nanhu-gold-dark" />
                <span>编辑流程</span>
              </button>
            </div>

            <div class="flex items-center gap-1">
              <button
                type="button"
                title="复制此节目"
                aria-label="复制此节目"
                :disabled="editingDisabled"
                class="rounded-lg p-1.5 text-nanhu-ink-subtle transition hover:bg-nanhu-mist hover:text-nanhu-jade disabled:opacity-40"
                @click="cloneProgram(p)"
              >
                <Copy class="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                title="删除此节目"
                aria-label="删除此节目"
                :disabled="editingDisabled || runningProgramId === p.program_id"
                class="rounded-lg p-1.5 text-nanhu-ink-subtle transition hover:bg-nanhu-cinnabar-wash hover:text-nanhu-cinnabar disabled:opacity-40"
                @click="deleteProgram(p)"
              >
                <Trash2 class="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        </article>
      </div>
    </section>

    <!-- Tab 2: Quick 5 Dances + 11 Gestures -->
    <div v-show="activeTab === 'actions'" class="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <section class="nanhu-card p-4 sm:p-5 lg:col-span-6">
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
              <Music2 class="h-4 w-4" />
            </span>
            <h2 class="panel-heading">快捷迎宾舞蹈（强制 ≥ 2.0m 净空）</h2>
          </div>
          <span class="rounded-full bg-nanhu-gold-wash px-2.5 py-0.5 text-[11px] font-semibold text-nanhu-gold-dark">
            {{ dances.length }} 支
          </span>
        </div>

        <p class="mt-2.5 inline-flex items-start gap-2 rounded-xl border border-amber-200/90 bg-amber-50/85 px-3 py-2 text-xs text-amber-900">
          <ShieldAlert class="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" />
          <span>现场起舞需有值班人员监护，并确保周围 2 米范围无宾客或障碍物。</span>
        </p>

        <div class="mt-3.5 grid grid-cols-1 gap-2 sm:grid-cols-2">
          <button
            v-for="d in dances"
            :key="d.id"
            type="button"
            :disabled="triggeringActionId !== null"
            class="flex items-center justify-between gap-2 rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3 text-left transition hover:border-nanhu-gold hover:bg-nanhu-gold-wash/35 disabled:opacity-50"
            @click="triggerItem(d)"
          >
            <div class="min-w-0">
              <div class="truncate text-sm font-semibold text-nanhu-jade">{{ d.label }}</div>
              <div class="mt-0.5 text-[11px] tabular-nums text-nanhu-ink-muted">
                约 {{ d.duration_sec }} 秒 · 净空 ≥ {{ d.clearance_m.toFixed(1) }}m
              </div>
            </div>
            <span class="shrink-0 rounded-lg bg-nanhu-jade px-2.5 py-1 text-[11px] font-semibold text-white">
              {{ triggeringActionId === d.id ? '触发中' : '起舞' }}
            </span>
          </button>
        </div>
      </section>

      <section class="nanhu-card p-4 sm:p-5 lg:col-span-6">
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
              <Hand class="h-4 w-4" />
            </span>
            <h2 class="panel-heading">快捷礼仪与指引手势</h2>
          </div>
          <span class="rounded-full bg-nanhu-mist px-2.5 py-0.5 text-[11px] font-semibold text-nanhu-jade">
            {{ gestures.length }} 项
          </span>
        </div>
        <p class="mt-2 text-xs text-nanhu-ink-muted">
          迎宾礼仪动作执行 2.0 米净空保护；到点方向指引手势执行 0.5 米分级净空保护。
        </p>

        <div class="mt-3.5 flex flex-wrap gap-2">
          <button
            v-for="g in gestures"
            :key="g.id"
            type="button"
            :disabled="triggeringActionId !== null"
            class="inline-flex items-center gap-1.5 rounded-xl border border-nanhu-border bg-white px-3 py-2 text-xs font-medium text-nanhu-ink transition hover:border-nanhu-jade/50 hover:bg-nanhu-mist/60 hover:text-nanhu-jade disabled:opacity-50"
            @click="triggerItem(g)"
          >
            <span>{{ triggeringActionId === g.id ? '执行中…' : g.label }}</span>
            <span
              class="rounded px-1.5 py-0.5 text-[10px] font-semibold tabular-nums"
              :class="g.clearance_m <= 0.5 ? 'bg-nanhu-mist text-nanhu-jade' : 'bg-nanhu-gold-wash text-nanhu-gold-dark'"
            >
              ≥{{ g.clearance_m }}m
            </span>
          </button>
        </div>
      </section>
    </div>

    <!-- Slide-Over Visual Timeline Editor Drawer -->
    <Teleport to="body">
      <div
        v-if="editorOpen"
        data-testid="program-editor-drawer"
        class="fixed inset-0 z-50 flex justify-end bg-nanhu-jade-deep/55 backdrop-blur-[2px]"
        @click.self="closeEditor"
      >
        <aside class="flex h-full w-full max-w-xl flex-col border-l border-nanhu-border bg-nanhu-paper shadow-2xl">
          <header class="flex items-center justify-between border-b border-nanhu-border bg-white px-5 py-4">
            <div>
              <h2 class="font-serif text-base font-bold text-nanhu-jade">
                {{ editingProgramId ? `编辑节目：${draft.name}` : '新建大堂迎宾节目' }}
              </h2>
              <p class="text-xs text-nanhu-ink-muted">按顺序增删、拖拽或微调演出环节，自动完成时间衔接</p>
            </div>
            <button
              type="button"
              aria-label="关闭节目编排抽屉"
              class="rounded-lg p-1.5 text-nanhu-ink-subtle transition hover:bg-nanhu-mist hover:text-nanhu-jade"
              @click="closeEditor"
            >
              <X class="h-5 w-5" />
            </button>
          </header>

          <fieldset :disabled="saving" class="min-h-0 flex-1 space-y-5 overflow-y-auto p-5 text-xs">
            <section class="space-y-3 rounded-2xl border border-nanhu-border bg-white p-4">
              <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label class="block text-[11px] font-semibold text-nanhu-jade">节目名称</label>
                  <input
                    v-model="draft.name"
                    type="text"
                    maxlength="80"
                    class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-paper/50 px-3 py-2 text-xs focus:border-nanhu-gold focus:bg-white focus:outline-none"
                  />
                </div>
                <div>
                  <label class="block text-[11px] font-semibold text-nanhu-jade">适用场景</label>
                  <select
                    v-model="draft.theme"
                    class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-paper/50 px-3 py-2 text-xs focus:border-nanhu-gold focus:bg-white focus:outline-none"
                  >
                    <option v-for="opt in editorThemeOptions" :key="opt.value" :value="opt.value">
                      {{ opt.label }}
                    </option>
                  </select>
                </div>
              </div>

              <div>
                <label class="block text-[11px] font-semibold text-nanhu-jade">节目简介</label>
                <input
                  v-model="draft.description"
                  type="text"
                  placeholder="简要说明演出场景与互动亮点"
                  class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-paper/50 px-3 py-2 text-xs focus:border-nanhu-gold focus:bg-white focus:outline-none"
                />
              </div>
            </section>

            <section class="space-y-3">
              <div class="flex items-center justify-between">
                <h3 class="font-serif text-sm font-bold text-nanhu-jade">
                  演出时间轴（共 {{ draft.items.length }} 步 · 约 {{ totalDuration(draft.items).toFixed(1) }} 秒）
                </h3>
              </div>

              <div class="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  class="rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-1.5 text-[11px] font-medium text-sky-800 hover:bg-sky-100"
                  @click="addStep('speech')"
                >
                  + 播报欢迎词
                </button>
                <button
                  type="button"
                  class="rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1.5 text-[11px] font-medium text-indigo-800 hover:bg-indigo-100"
                  @click="addStep('head_screen')"
                >
                  + 曲面头屏
                </button>
                <button
                  type="button"
                  class="rounded-lg border border-purple-200 bg-purple-50 px-2.5 py-1.5 text-[11px] font-medium text-purple-800 hover:bg-purple-100"
                  @click="addStep('expression')"
                >
                  + 面部表情
                </button>
                <button
                  type="button"
                  class="rounded-lg border border-nanhu-celadon bg-nanhu-mist px-2.5 py-1.5 text-[11px] font-medium text-nanhu-jade hover:bg-nanhu-celadon/60"
                  @click="addStep('gesture')"
                >
                  + 礼仪动作
                </button>
                <button
                  type="button"
                  class="rounded-lg border border-nanhu-gold/50 bg-nanhu-gold-wash px-2.5 py-1.5 text-[11px] font-semibold text-nanhu-gold-dark hover:bg-nanhu-gold/25"
                  @click="addStep('dance')"
                >
                  + 迎宾舞蹈
                </button>
                <button
                  type="button"
                  class="rounded-lg border border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash px-2.5 py-1.5 text-[11px] font-medium text-nanhu-cinnabar hover:bg-red-100/80"
                  @click="addStep('countdown_photo')"
                >
                  + 3-2-1合影
                </button>
              </div>

              <div class="space-y-2.5">
                <div
                  v-for="(step, idx) in draft.items"
                  :key="idx"
                  class="rounded-2xl border bg-white transition"
                  :class="expandedStepIdx === idx ? 'border-nanhu-gold shadow-sm' : 'border-nanhu-border'"
                  @dragover.prevent
                  @drop.prevent="dragSource !== null && moveStep(dragSource, idx)"
                >
                  <div
                    draggable="true"
                    class="flex cursor-pointer items-center justify-between gap-2 px-3.5 py-3"
                    @dragstart="dragSource = idx"
                    @dragend="dragSource = null"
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
                        title="删除"
                        @click="removeStep(idx)"
                      >
                        <Trash2 class="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>

                  <div v-if="expandedStepIdx === idx" class="space-y-3 border-t border-nanhu-border bg-nanhu-paper/35 p-3.5">
                    <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
                      <div class="sm:col-span-2">
                        <label class="block text-[11px] font-semibold text-nanhu-jade">环节名称</label>
                        <input
                          v-model="step.label"
                          type="text"
                          class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                        />
                      </div>
                      <div>
                        <label class="block text-[11px] font-semibold text-nanhu-jade">时长（秒）</label>
                        <input
                          v-model.number="step.duration_sec"
                          type="number"
                          min="0.5"
                          step="0.5"
                          class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs tabular-nums focus:border-nanhu-gold focus:outline-none"
                        />
                      </div>
                    </div>

                    <template v-if="step.type === 'speech'">
                      <div>
                        <label class="block text-[11px] font-semibold text-nanhu-jade">主持人播报台词</label>
                        <textarea
                          v-model="step.text"
                          rows="2"
                          class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs leading-relaxed focus:border-nanhu-gold focus:outline-none"
                        />
                      </div>
                      <div>
                        <label class="block text-[11px] font-semibold text-nanhu-jade">播报语种</label>
                        <select
                          v-model="step.lang"
                          class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                        >
                          <option value="zh">中文</option>
                          <option value="en">英语</option>
                          <option value="ja">日语</option>
                          <option value="ko">韩语</option>
                        </select>
                      </div>
                    </template>

                    <div v-else-if="step.type === 'head_screen'">
                      <label class="block text-[11px] font-semibold text-nanhu-jade">曲面头屏画面</label>
                      <select
                        v-model="step.asset_id"
                        class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                      >
                        <option v-for="opt in HEAD_SCREEN_OPTIONS" :key="opt.value" :value="opt.value">
                          {{ opt.label }}
                        </option>
                      </select>
                    </div>

                    <div v-else-if="step.type === 'expression'">
                      <label class="block text-[11px] font-semibold text-nanhu-jade">面部动态表情</label>
                      <select
                        :value="step.expression_id || 'welcome'"
                        class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                        @change="updateExpression(step, ($event.target as HTMLSelectElement).value)"
                      >
                        <option v-for="opt in EXPRESSION_OPTIONS" :key="opt.value" :value="opt.value">
                          {{ opt.label }}
                        </option>
                      </select>
                    </div>

                    <div v-else-if="step.type === 'gesture'">
                      <label class="block text-[11px] font-semibold text-nanhu-jade">礼仪手势</label>
                      <select
                        v-model="step.gesture_id"
                        class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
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
                          v-model="step.gesture_id"
                          class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                        >
                          <option v-for="opt in DANCE_OPTIONS" :key="opt.value" :value="opt.value">
                            {{ opt.label }}
                          </option>
                        </select>
                      </div>
                      <p class="inline-flex items-center gap-1.5 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] font-medium text-amber-900">
                        <ShieldCheck class="h-3.5 w-3.5 text-amber-600" />
                        起舞前自动执行 2 米安全净空核验，请安排专人现场监护
                      </p>
                    </div>

                    <template v-else-if="step.type === 'countdown_photo'">
                      <div class="grid grid-cols-2 gap-3">
                        <div>
                          <label class="block text-[11px] font-semibold text-nanhu-jade">倒计时（秒）</label>
                          <input
                            v-model.number="step.countdown_sec"
                            type="number"
                            min="1"
                            max="10"
                            class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs tabular-nums focus:border-nanhu-gold focus:outline-none"
                          />
                        </div>
                        <div>
                          <label class="block text-[11px] font-semibold text-nanhu-jade">合影礼仪姿势</label>
                          <select
                            v-model="step.gesture_id"
                            class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                          >
                            <option v-for="opt in GESTURE_OPTIONS" :key="opt.value" :value="opt.value">
                              {{ opt.label }}
                            </option>
                          </select>
                        </div>
                      </div>
                      <div>
                        <label class="block text-[11px] font-semibold text-nanhu-jade">合影语音引导语</label>
                        <input
                          v-model="step.prompt_text"
                          type="text"
                          class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
                        />
                      </div>
                    </template>
                  </div>
                </div>
              </div>
            </section>
          </fieldset>

          <footer class="flex flex-wrap items-center justify-end gap-2 border-t border-nanhu-border bg-white px-5 py-3.5">
            <button
              type="button"
              class="rounded-xl border border-nanhu-border bg-white px-4 py-2 text-xs font-semibold text-nanhu-ink-muted hover:bg-nanhu-mist"
              @click="closeEditor"
            >
              取消
            </button>
            <button
              type="button"
              :disabled="saving"
              class="inline-flex items-center gap-1.5 rounded-xl border border-nanhu-border bg-white px-4 py-2 text-xs font-semibold text-nanhu-jade hover:bg-nanhu-mist disabled:opacity-50"
              @click="saveDraft(false)"
            >
              <Save class="h-3.5 w-3.5 text-nanhu-gold-dark" />
              <span>{{ saving ? '保存中…' : '保存节目' }}</span>
            </button>
            <button
              type="button"
              :disabled="saving || startBlocked"
              class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-jade px-4 py-2 text-xs font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
              @click="saveDraft(true)"
            >
              <Play class="h-3.5 w-3.5" />
              <span>保存并演出</span>
            </button>
          </footer>
        </aside>
      </div>
    </Teleport>

    <!-- Program Runs History Drawer -->
    <Teleport to="body">
      <div
        v-if="runsDrawerOpen"
        class="fixed inset-0 z-50 flex justify-end bg-nanhu-jade-deep/55 backdrop-blur-[2px]"
        @click.self="runsDrawerOpen = false"
      >
        <aside class="flex h-full w-full max-w-md flex-col border-l border-nanhu-border bg-white shadow-2xl">
          <header class="flex items-center justify-between border-b border-nanhu-border px-5 py-4">
            <div class="flex items-center gap-2">
              <History class="h-4 w-4 text-nanhu-gold-dark" />
              <h2 class="panel-heading">近期演出执行记录</h2>
            </div>
            <button
              type="button"
              aria-label="关闭演出记录"
              class="rounded-lg p-1.5 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade"
              @click="runsDrawerOpen = false"
            >
              <X class="h-5 w-5" />
            </button>
          </header>

          <div class="flex-1 overflow-y-auto p-4">
            <div
              v-if="!runs.length"
              class="rounded-xl border border-dashed border-nanhu-border bg-[#f8faf9] py-12 text-center text-xs text-nanhu-ink-muted"
            >
              暂无演出执行记录
            </div>
            <ul v-else class="space-y-2.5 text-xs">
              <li
                v-for="r in runs"
                :key="r.id"
                class="rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3.5"
              >
                <div class="flex items-center justify-between gap-2">
                  <span class="font-semibold text-nanhu-ink">{{ r.name }}</span>
                  <span class="rounded-full border px-2 py-0.5 text-[10px] font-medium" :class="runStatusBadge(r.status).cls">
                    {{ runStatusBadge(r.status).label }}
                  </span>
                </div>
                <p v-if="r.detail" class="mt-1.5 text-nanhu-ink-muted">{{ r.detail }}</p>
                <p class="mt-1 font-mono text-[10px] tabular-nums text-nanhu-ink-subtle">{{ r.ts }}</p>
              </li>
            </ul>
          </div>
        </aside>
      </div>
    </Teleport>

    <ClearanceBlockedModal
      :open="clearanceModal.open"
      :program-name="clearanceModal.programName"
      :min-obstacle-m="clearanceModal.minObstacleM"
      :reason="clearanceModal.reason"
      :retrying="Boolean(startingId || triggeringActionId)"
      @close="clearanceModal.open = false"
      @retry="retryClearance"
    />
  </div>
</template>
