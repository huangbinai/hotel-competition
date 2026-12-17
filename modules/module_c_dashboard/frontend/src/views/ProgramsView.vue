<script setup lang="ts">
import {
  AlertOctagon,
  CalendarClock,
  Check,
  Clock,
  Copy,
  MonitorPlay,
  Play,
  Plus,
  Save,
  ShieldCheck,
  Sparkles,
  Trash2
} from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import ClearanceBlockedModal from '@/components/ClearanceBlockedModal.vue'
import EstopModal from '@/components/EstopModal.vue'
import ProgramTimelineEditor from '@/components/ProgramTimelineEditor.vue'
import { useDashboardSocket } from '@/composables/useDashboardSocket'
import { PRESET_PROGRAMS, THEME_OPTIONS } from '@/data/programTemplates'
import { api } from '@/services/api'
import type { AlertItem, HubEventItem, ProgramRecord, ProgramRunRecord } from '@/types/api'

const programs = ref<ProgramRecord[]>([])
const runs = ref<ProgramRunRecord[]>([])
const alerts = ref<AlertItem[]>([])
const draft = ref<ProgramRecord>(cloneProgram(PRESET_PROGRAMS[0]))
const activeItemIndex = ref<number | null>(null)
const liveStatusText = ref<string>('')
const lastClearanceInfo = ref<{ ok: boolean; distance: number | null } | null>(null)
const timeScale = ref<number>(1.0)

const saving = ref(false)
const starting = ref(false)
const stopping = ref(false)
const alertDrawerOpen = ref(false)
const estopModalOpen = ref(false)
const estopLoading = ref(false)
const ackingId = ref<string | null>(null)
const toast = ref<{ ok: boolean; text: string } | null>(null)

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

function cloneProgram(src: ProgramRecord): ProgramRecord {
  return JSON.parse(JSON.stringify(src)) as ProgramRecord
}

function showToast(ok: boolean, text: string) {
  toast.value = { ok, text }
  window.setTimeout(() => {
    toast.value = null
  }, 4500)
}

function handleHubEvent(evt: HubEventItem) {
  if (evt.event_type === 'program_execution_event') {
    const p = evt.payload
    const pid = String(p.program_id || '')
    const phase = String(p.phase || '')
    if (phase === 'STARTED') {
      activeItemIndex.value = 0
      liveStatusText.value = `正在执行《${String(p.program_name || pid)}》...`
      lastClearanceInfo.value = null
    } else if (phase === 'ITEM_STARTED') {
      const idx = typeof p.item_index === 'number' ? p.item_index : null
      activeItemIndex.value = idx
      liveStatusText.value = `执行节点 #${idx !== null ? idx + 1 : '-'} (${String(p.item_type || '')})`
    } else if (phase === 'CLEARANCE_CHECKED') {
      const dist = typeof p.min_obstacle_m === 'number' ? p.min_obstacle_m : null
      lastClearanceInfo.value = { ok: true, distance: dist }
      liveStatusText.value = `2 米净空校验通过${dist !== null ? `（最近障碍物 ${dist.toFixed(2)} m）` : ''}`
    } else if (phase === 'CLEARANCE_BLOCKED') {
      const dist = typeof p.min_obstacle_m === 'number' ? p.min_obstacle_m : null
      activeItemIndex.value = null
      lastClearanceInfo.value = { ok: false, distance: dist }
      liveStatusText.value = '2 米净空不足，已阻止起舞'
      clearanceModal.value = {
        open: true,
        programId: pid || draft.value.program_id,
        programName: String(p.program_name || draft.value.name),
        minObstacleM: dist,
        reason: dist === null ? '机器人未在线或未收到 2 米净空检测响应' : `最近障碍物 ${dist.toFixed(2)} m < 2.00 m`
      }
      void refreshRunsAndAlerts()
    } else if (phase === 'COMPLETED' || phase === 'STOPPED' || phase === 'FAILED') {
      activeItemIndex.value = null
      liveStatusText.value =
        phase === 'COMPLETED' ? '节目演出已圆满完成，互斥锁已释放' : phase === 'STOPPED' ? '节目已被紧急中止' : '节目执行失败'
      void refreshRunsAndAlerts()
      window.setTimeout(() => requestRefresh(), 150)
    }
  } else if (evt.event_type === 'front_desk_assist' || evt.event_type === 'robot_health_alert') {
    void loadAlerts()
  }
}

const { summary, wsConnected, lastUpdatedAt, requestRefresh } = useDashboardSocket(handleHubEvent)
const unackedCount = computed(() => alerts.value.filter((a) => !a.acknowledged).length)
const isProgramRunning = computed(
  () => activeItemIndex.value !== null || summary.value?.mutex.current?.task_kind === 'program_performing'
)

async function loadPrograms() {
  const res = await api.getPrograms()
  programs.value = res.items
}

async function loadRuns() {
  const res = await api.getProgramRuns(undefined, 15)
  runs.value = res.items
}

async function loadAlerts() {
  const res = await api.getAlerts(false, 30)
  alerts.value = res.items
}

async function refreshRunsAndAlerts() {
  await Promise.all([loadRuns(), loadAlerts()])
  requestRefresh()
}

async function refreshAll() {
  await Promise.all([loadPrograms(), loadRuns(), loadAlerts()])
  requestRefresh()
}

function selectProgram(prog: ProgramRecord) {
  draft.value = cloneProgram({
    ...prog,
    mutex_policy: prog.mutex_policy || {
      lock_robot: true,
      pause_proactive_dialogue: true,
      pause_pms_claim: true
    }
  })
}

function createBlankProgram() {
  const suffix = Date.now().toString(36)
  draft.value = {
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
  }
}

async function importTemplate(template: ProgramRecord) {
  const copy = cloneProgram(template)
  saving.value = true
  try {
    const res = await api.createProgram(copy)
    await loadPrograms()
    selectProgram(res.program)
    showToast(true, `已导入预设模板「${res.program.name}」并保存`)
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    saving.value = false
  }
}

async function duplicateProgram(prog: ProgramRecord) {
  const copy = cloneProgram(prog)
  copy.program_id = `${prog.program_id}_copy_${Date.now().toString(36).slice(-4)}`
  copy.name = `${prog.name} (副本)`
  const res = await api.createProgram(copy)
  await loadPrograms()
  selectProgram(res.program)
  showToast(true, `已复制生成「${res.program.name}」`)
}

async function handleDelete(prog: ProgramRecord) {
  await api.deleteProgram(prog.program_id)
  await loadPrograms()
  if (draft.value.program_id === prog.program_id) {
    if (programs.value.length > 0) {
      selectProgram(programs.value[0])
    } else {
      createBlankProgram()
    }
  }
  showToast(true, `已删除「${prog.name}」`)
}

async function handleSave(): Promise<ProgramRecord | null> {
  saving.value = true
  try {
    const payload = cloneProgram(draft.value)
    const exists = programs.value.some((p) => p.program_id === payload.program_id)
    const res = exists
      ? await api.updateProgram(payload.program_id, payload)
      : await api.createProgram(payload)
    await loadPrograms()
    selectProgram(res.program)
    showToast(true, `节目单「${res.program.name}」保存成功`)
    return res.program
  } catch (err) {
    showToast(false, (err as Error).message)
    return null
  } finally {
    saving.value = false
  }
}

async function handleStart(programIdOverride?: string) {
  starting.value = true
  try {
    let targetId = programIdOverride
    if (!targetId) {
      const saved = await handleSave()
      if (!saved) return
      targetId = saved.program_id
    }
    const res = await api.startProgram(targetId, timeScale.value, 'manual')
    clearanceModal.value.open = false
    liveStatusText.value = `已启动演出（run_id: ${res.run.run_id}）`
    await loadRuns()
    requestRefresh()
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    starting.value = false
  }
}

async function handleStopProgram() {
  stopping.value = true
  try {
    await api.stopActiveProgram('manager_program_stop')
    activeItemIndex.value = null
    liveStatusText.value = '已触发节目单急停'
    await refreshRunsAndAlerts()
    showToast(true, '已紧急中止当前节目演出')
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    stopping.value = false
  }
}

async function handleAcknowledge(alertId: string) {
  ackingId.value = alertId
  try {
    await api.acknowledgeAlert(alertId)
    await loadAlerts()
  } finally {
    ackingId.value = null
  }
}

async function handleEstopConfirm(reason: string) {
  estopLoading.value = true
  try {
    await api.triggerRobotEstop(reason)
    estopModalOpen.value = false
    activeItemIndex.value = null
    await refreshRunsAndAlerts()
    showToast(true, '已执行机器人软急停')
  } finally {
    estopLoading.value = false
  }
}

function runStatusLabel(status: string) {
  switch (status) {
    case 'COMPLETED':
      return '已完成'
    case 'CLEARANCE_BLOCKED':
      return '2m 净空拦截'
    case 'STOPPED':
      return '已急停'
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
      return '四季国际宴会厅 · 婚宴盛典'
    case 'banquet':
      return '宴会厅礼宾主持'
    case 'lobby_activity':
      return '1F 迎宾大堂 · 互动演出'
    case 'vip_ceremony':
      return 'VIP 贵宾专享迎宾礼'
    default:
      return '自定义礼宾编排'
  }
}

onMounted(async () => {
  await refreshAll()
  if (programs.value.length > 0) {
    selectProgram(programs.value[0])
  }
})
</script>

<template>
  <AppShell
    :ws-connected="wsConnected"
    :robot-online="Boolean(summary?.robot.online)"
    :unacked-count="unackedCount"
    :last-updated-at="lastUpdatedAt"
    @open-alerts="alertDrawerOpen = true"
    @open-estop="estopModalOpen = true"
    @refresh="refreshAll"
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

    <div class="grid grid-cols-1 gap-4 xl:grid-cols-12">
      <!-- Left Column: Presets + Saved Programs -->
      <aside class="space-y-4 xl:col-span-4">
        <section class="nanhu-card p-4">
          <div class="flex items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
                <Sparkles class="h-4 w-4" />
              </span>
              <h2 class="font-serif text-sm font-bold text-nanhu-jade">南湖酒店盛典预设模板</h2>
            </div>
          </div>
          <div class="mt-3 space-y-2.5">
            <button
              v-for="tpl in PRESET_PROGRAMS"
              :key="tpl.program_id"
              type="button"
              class="flex w-full items-center justify-between rounded-xl border border-nanhu-gold/35 bg-nanhu-gold-wash/60 px-3.5 py-2.5 text-left transition hover:border-nanhu-gold hover:bg-nanhu-gold-wash"
              @click="importTemplate(tpl)"
            >
              <div class="min-w-0">
                <p class="truncate text-xs font-bold text-nanhu-jade">{{ tpl.name }}</p>
                <p class="mt-0.5 truncate text-[11px] text-nanhu-ink-muted">
                  {{ themeSceneTag(tpl.theme) }} · {{ tpl.items.length }} 节点
                </p>
              </div>
              <span class="ml-2 shrink-0 rounded-lg bg-nanhu-jade px-2.5 py-1 text-[11px] font-semibold text-nanhu-gold-light">
                导入
              </span>
            </button>
          </div>
        </section>

        <section class="nanhu-card p-4">
          <div class="flex items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
                <CalendarClock class="h-4 w-4" />
              </span>
              <h2 class="font-serif text-sm font-bold text-nanhu-jade">节目单列表 ({{ programs.length }})</h2>
            </div>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded-lg bg-nanhu-jade px-2.5 py-1.5 text-xs font-semibold text-nanhu-gold-light hover:bg-nanhu-jade-mid"
              @click="createBlankProgram"
            >
              <Plus class="h-3.5 w-3.5" />
              新建
            </button>
          </div>

          <div
            v-if="programs.length === 0"
            class="mt-4 rounded-xl border border-dashed border-nanhu-border bg-white/60 py-8 text-center text-xs text-nanhu-ink-subtle"
          >
            暂无已保存节目单，可点击上方南湖预设模板一键导入
          </div>

          <div v-else class="mt-3 space-y-2">
            <div
              v-for="prog in programs"
              :key="prog.program_id"
              class="relative cursor-pointer rounded-xl border p-3 transition"
              :class="
                draft.program_id === prog.program_id
                  ? 'border-nanhu-gold bg-nanhu-gold-wash/60 ring-1 ring-nanhu-gold/30'
                  : 'border-nanhu-border bg-white hover:border-nanhu-gold/50 hover:bg-nanhu-gold-wash/25'
              "
              @click="selectProgram(prog)"
            >
              <span
                v-if="draft.program_id === prog.program_id"
                class="absolute left-0 top-2 bottom-2 w-1 rounded-r-full bg-nanhu-gold-dark"
              />
              <div class="flex items-start justify-between gap-2 pl-1">
                <div class="min-w-0">
                  <p class="truncate text-xs font-bold text-nanhu-jade">{{ prog.name }}</p>
                  <p class="mt-0.5 text-[11px] text-nanhu-ink-muted">
                    {{ themeSceneTag(prog.theme) }} · {{ prog.items.length }} 节点 ·
                    {{ prog.schedule.mode === 'scheduled' ? (prog.schedule.enabled ? '定时已开启' : '定时已关闭') : '手动触发' }}
                  </p>
                </div>
                <div class="flex shrink-0 items-center gap-1" @click.stop>
                  <button
                    type="button"
                    class="rounded-md p-1 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade"
                    title="复制"
                    @click="duplicateProgram(prog)"
                  >
                    <Copy class="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    class="rounded-md p-1 text-nanhu-ink-subtle hover:bg-nanhu-cinnabar-wash hover:text-nanhu-cinnabar"
                    title="删除"
                    @click="handleDelete(prog)"
                  >
                    <Trash2 class="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            </div>
          </div>
        </section>
      </aside>

      <!-- Right Column: Program Control + Timeline Editor + Runs -->
      <div class="space-y-4 xl:col-span-8">
        <!-- Control Bar -->
        <section class="nanhu-card p-4 sm:p-5">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 class="font-serif text-base font-bold text-nanhu-jade sm:text-lg">
                {{ draft.name || '未命名节目单' }}
              </h2>
              <p class="mt-0.5 text-xs text-nanhu-ink-muted">
                编号 <code class="rounded bg-white px-1.5 py-0.5 font-mono text-[11px] text-nanhu-jade">{{ draft.program_id }}</code> · 演出期间自动加锁，暂停后台派单与主动迎宾
              </p>
            </div>

            <div class="flex flex-wrap items-center gap-2">
              <select
                v-model.number="timeScale"
                class="rounded-xl border border-nanhu-border bg-white px-2.5 py-2 text-xs text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
                title="演示速度倍率"
              >
                <option :value="1.0">1.0x 原速</option>
                <option :value="0.4">0.4x 快速演示</option>
              </select>

              <button
                type="button"
                class="inline-flex items-center gap-1.5 rounded-xl border border-nanhu-border bg-white px-3.5 py-2 text-xs font-semibold text-nanhu-jade hover:bg-nanhu-mist disabled:opacity-50"
                :disabled="saving"
                @click="handleSave"
              >
                <Save class="h-3.5 w-3.5 text-nanhu-gold-dark" />
                {{ saving ? '保存中...' : '保存' }}
              </button>

              <button
                type="button"
                class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-jade px-4 py-2 text-xs font-semibold text-nanhu-gold-light shadow-sm hover:bg-nanhu-jade-mid disabled:opacity-50"
                :disabled="starting || isProgramRunning"
                @click="handleStart()"
              >
                <Play class="h-3.5 w-3.5 text-nanhu-gold-light" />
                {{ starting ? '启动中...' : '一键启动' }}
              </button>

              <button
                type="button"
                class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-cinnabar px-3.5 py-2 text-xs font-semibold text-white shadow-sm hover:bg-red-700 disabled:opacity-50"
                :disabled="stopping"
                @click="handleStopProgram"
              >
                <AlertOctagon class="h-3.5 w-3.5" />
                急停节目
              </button>

              <RouterLink
                to="/screen"
                class="inline-flex items-center gap-1 rounded-xl border border-nanhu-gold/40 bg-nanhu-gold-wash px-3 py-2 text-xs font-semibold text-nanhu-gold-dark hover:bg-nanhu-gold/20"
              >
                <MonitorPlay class="h-3.5 w-3.5" />
                预览大堂大屏
              </RouterLink>
            </div>
          </div>

          <!-- Live Status & Clearance Strip -->
          <div
            v-if="liveStatusText || lastClearanceInfo"
            class="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3.5 py-2 text-xs"
            :class="
              lastClearanceInfo && !lastClearanceInfo.ok
                ? 'border-nanhu-cinnabar/35 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
                : 'border-emerald-200 bg-emerald-50/80 text-emerald-900'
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

          <!-- Metadata & Schedule Form -->
          <div class="mt-4 grid grid-cols-1 gap-3 border-t border-nanhu-border pt-4 sm:grid-cols-12">
            <div class="sm:col-span-5">
              <label class="block text-[11px] font-semibold text-nanhu-jade">节目名称</label>
              <input
                v-model="draft.name"
                type="text"
                class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
              />
            </div>
            <div class="sm:col-span-3">
              <label class="block text-[11px] font-semibold text-nanhu-jade">活动主题</label>
              <select
                v-model="draft.theme"
                class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
              >
                <option v-for="opt in THEME_OPTIONS" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>
            </div>
            <div class="sm:col-span-2">
              <label class="block text-[11px] font-semibold text-nanhu-jade">调度方式</label>
              <select
                v-model="draft.schedule.mode"
                class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
              >
                <option value="manual">手动启动</option>
                <option value="scheduled">定时启动</option>
              </select>
            </div>
            <div class="flex items-end sm:col-span-2">
              <label class="inline-flex w-full items-center justify-center gap-1.5 rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs font-medium text-nanhu-jade">
                <input v-model="draft.schedule.enabled" type="checkbox" class="rounded text-nanhu-jade" />
                启用定时
              </label>
            </div>

            <div class="sm:col-span-7">
              <label class="block text-[11px] font-semibold text-nanhu-jade">节目描述</label>
              <input
                v-model="draft.description"
                type="text"
                class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
              />
            </div>
            <div class="sm:col-span-5">
              <label class="block text-[11px] font-semibold text-nanhu-jade">
                Cron 表达式（如 0 18 * * *）
              </label>
              <input
                v-model="draft.schedule.cron"
                type="text"
                :disabled="draft.schedule.mode !== 'scheduled'"
                placeholder="0 18 * * *"
                class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 font-mono text-xs disabled:bg-nanhu-mist focus:border-nanhu-gold focus:outline-none"
              />
            </div>
          </div>
        </section>

        <!-- Timeline Drag Editor -->
        <section class="nanhu-card p-4 sm:p-5">
          <ProgramTimelineEditor
            v-model:items="draft.items"
            :active-item-index="activeItemIndex"
            :disabled="isProgramRunning"
          />
        </section>

        <!-- Execution History -->
        <section class="nanhu-card p-4 sm:p-5">
          <div class="flex items-center gap-2">
            <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
              <Clock class="h-4 w-4" />
            </span>
            <h3 class="font-serif text-sm font-bold text-nanhu-jade">近期演出执行记录</h3>
          </div>

          <div
            v-if="runs.length === 0"
            class="mt-3 rounded-xl border border-dashed border-nanhu-border bg-white/60 py-6 text-center text-xs text-nanhu-ink-subtle"
          >
            暂无执行记录
          </div>

          <div v-else class="mt-3 space-y-2">
            <div
              v-for="run in runs.slice(0, 8)"
              :key="run.run_id"
              class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-nanhu-border bg-white px-3 py-2 text-xs"
            >
              <div class="flex flex-wrap items-center gap-2">
                <span
                  class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold"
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
                <span class="font-semibold text-nanhu-jade">{{ run.program_id }}</span>
                <span class="text-nanhu-ink-subtle">({{ run.trigger_source }})</span>
                <span v-if="run.min_obstacle_m !== null" class="tabular-nums text-nanhu-ink-muted">
                  净空: {{ run.min_obstacle_m.toFixed(2) }}m
                </span>
              </div>
              <span class="tabular-nums text-[11px] text-nanhu-ink-subtle">
                {{ run.started_at.replace('T', ' ').slice(0, 19) }}
                <template v-if="run.duration_ms !== null"> · {{ run.duration_ms }} ms</template>
              </span>
            </div>
          </div>
        </section>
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
