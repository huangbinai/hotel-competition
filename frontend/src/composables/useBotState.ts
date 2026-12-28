import { computed, reactive, ref } from 'vue'
import {
  api,
  formatApiError,
  type ActiveTask,
  type AlertRecord,
  type DashboardSummary,
  type HealthStatus,
  type ResolutionCode,
  type RobotStatusPayload,
  type RobotTelemetry
} from '@/services/api'

const health = ref<HealthStatus | null>(null)
const snapshot = reactive<Record<string, unknown>>({})
const summary = ref<DashboardSummary | null>(null)
const alerts = ref<AlertRecord[]>([])
const alertsNotice = ref('')
const wsConnected = ref(false)
const refreshing = ref(false)
const lastUpdatedAt = ref('')
const toastMessage = ref('')
const toastTone = ref<'info' | 'warn' | 'error'>('info')
const programEvent = ref<{ id: number; name: string; payload: Record<string, unknown> } | null>(null)
const pmsEvent = ref(0)
let taskEpoch = 0
let refreshEpoch = 0
let stateRead = 0
let readingState = false
const stateAt = ref<number | null>(null)
const clockMs = ref(Date.now())
const sendingMotion = ref(false)
const sendingBrake = ref(false)
let clockTimer: number | undefined

let ws: WebSocket | null = null
let reconnectTimer: number | undefined
let reconnectDelayMs = 2000
let debounceRefreshTimer: number | undefined
let pollTimer: number | undefined
let toastTimer: number | undefined
let initialized = false

function nowStamp(): string {
  const d = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

export function showToast(message: string, tone: 'info' | 'warn' | 'error' = 'info') {
  toastMessage.value = message
  toastTone.value = tone
  window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => {
    toastMessage.value = ''
  }, 3800)
}

export async function refreshAlerts(silent = true) {
  try {
    const res = await api.getAlerts(false, 50)
    alerts.value = Array.isArray(res.alerts) ? res.alerts : []
    alertsNotice.value = ''
  } catch (err) {
    alertsNotice.value = `告警列表暂时无法更新：${formatApiError(err)}`
    if (!silent) {
      showToast(alertsNotice.value, 'error')
    }
  }
}

function invalidateMotion() {
  taskEpoch++
  stateAt.value = null
}

// A summary, an unversioned event or a late response must not authorize movement.
// Read this independently so a slow chart/alerts response cannot delay a stop update.
export async function refreshNavigation(): Promise<boolean> {
  const ticket = ++stateRead
  const before = taskEpoch
  const sent = Date.now()
  readingState = true
  try {
    const state = await api.getState()
    if (ticket !== stateRead || before !== taskEpoch) return false
    if (!state || typeof state !== 'object' || !('active_task' in state)) {
      invalidateMotion()
      return false
    }
    // Both telemetry objects must belong to this response. Older dashboard
    // charts and an omitted field cannot stand in for a current safety reading.
    Object.assign(snapshot, { robot_status: null, robot_telemetry: null }, state)
    clockMs.value = Date.now()
    stateAt.value = typeof state.motion_revision === 'string' && state.motion_revision.length > 0
      && typeof state.motion_paused === 'boolean' && typeof state.dashboard_motion_pending === 'boolean'
      && typeof (state.robot_status as RobotStatusPayload | undefined)?.online === 'boolean'
      && (state.active_task === null || typeof state.active_task === 'object') ? sent : null
    if (document.visibilityState === 'hidden') stateAt.value = null
    return stateAt.value !== null
  } catch {
    if (ticket === stateRead && before === taskEpoch) invalidateMotion()
    return false
  } finally {
    if (ticket === stateRead) readingState = false
  }
}

export async function refreshAll(silent = false) {
  const ticket = ++refreshEpoch
  refreshing.value = true
  try {
    const [h, s, sumRes, alRes] = await Promise.allSettled([
      api.getHealth(),
      refreshNavigation(),
      api.getDashboardSummary(),
      api.getAlerts(false, 50)
    ])
    if (ticket !== refreshEpoch) return
    if (h.status === 'fulfilled') {
      health.value = h.value
    }
    if (sumRes.status === 'fulfilled' && sumRes.value && typeof sumRes.value === 'object') {
      summary.value = sumRes.value
    }
    if (alRes.status === 'fulfilled' && alRes.value) {
      alerts.value = Array.isArray(alRes.value.alerts) ? alRes.value.alerts : []
      alertsNotice.value = ''
    }
    if (h.status === 'rejected' && (s.status === 'rejected' || !s.value)) {
      throw h.reason
    }
    lastUpdatedAt.value = nowStamp()
  } catch (err) {
    if (!silent) {
      showToast(`刷新状态失败: ${formatApiError(err)}`, 'error')
    }
  } finally {
    if (ticket === refreshEpoch) refreshing.value = false
  }
}

export async function ackAlertItem(alertId: number) {
  const res = await api.ackAlert(alertId)
  if (!res.ok) {
    throw new Error(res.detail || res.error || '接手告警失败')
  }
  await refreshAll(true)
  return res
}

export async function resolveAlertItem(alertId: number, resolutionCode: ResolutionCode) {
  const res = await api.resolveAlert(alertId, resolutionCode)
  if (!res.ok) {
    throw new Error(res.detail || res.error || '归档告警失败')
  }
  await refreshAll(true)
  return res
}

export async function triggerDemoReset() {
  const res = await api.resetDemoData()
  if (res.summary) {
    summary.value = res.summary
  }
  await refreshAll(true)
  return res
}

function scheduleRefresh() {
  window.clearTimeout(debounceRefreshTimer)
  debounceRefreshTimer = window.setTimeout(() => {
    void refreshAll(true)
  }, 250)
}

function connectWs() {
  if (typeof WebSocket === 'undefined') return
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const url = `${proto}//${window.location.host}/ws`
  try {
    ws = new WebSocket(url)
    ws.onopen = () => {
      wsConnected.value = true
      reconnectDelayMs = 2000
      scheduleRefresh()
    }
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data) as { type: string; data: Record<string, unknown> }
        if (msg.type === 'snapshot' && msg.data && typeof msg.data === 'object') {
          invalidateMotion()
          Object.assign(snapshot, msg.data)
          lastUpdatedAt.value = nowStamp()
          void refreshNavigation()
        } else if (msg.type === 'event') {
          const event = msg.data
          const payload = (event.payload || {}) as Record<string, unknown>
          if (event.category === 'pms' || event.name === 'demo_reset') pmsEvent.value++
          if (event.name === 'active_task_changed') {
            invalidateMotion()
            snapshot.active_task = payload.active_task ?? null
          } else if (event.name === 'motion_pause_changed' || event.name === 'estop_cleared') {
            invalidateMotion()
            if (payload.paused === true) snapshot.motion_paused = true
          }
          if (event.category === 'program') {
            programEvent.value = { id: Number(event.id), name: String(event.name), payload }
            if (event.name === 'schedule_triggered' && !payload.ok)
              showToast(`排期未开演 · ${payload.detail || '请查看演出记录'}`, 'warn')
            if (event.name === 'step_finished' && ['blocked', 'failed'].includes(String(payload.status)))
              showToast(`第 ${payload.step_number} 步 · ${payload.detail || '请前往节目演出处理'}`, 'error')
            if (event.name === 'run_finished') {
              const outcome = String(payload.status)
              const done = outcome === 'completed' || outcome === 'degraded'
              showToast(`《${payload.name || '节目'}》${payload.detail || (done ? '演出完成' : '演出已结束，请核对记录')}`,
                outcome === 'failed' ? 'error' : done ? 'info' : 'warn')
            }
          }
          scheduleRefresh()
        }
      } catch {
        // Ignore malformed event frames.
      }
    }
    ws.onclose = () => {
      wsConnected.value = false
      invalidateMotion()
      scheduleRefresh()
      window.clearTimeout(reconnectTimer)
      reconnectTimer = window.setTimeout(connectWs, reconnectDelayMs)
      reconnectDelayMs = Math.min(10000, Math.round(reconnectDelayMs * 1.5))
    }
    ws.onerror = () => {
      wsConnected.value = false
      invalidateMotion()
      scheduleRefresh()
    }
  } catch {
    wsConnected.value = false
  }
}

const robotStatus = computed<RobotStatusPayload>(() => {
  return (snapshot.robot_status as RobotStatusPayload | undefined) ?? {}
})

const robotTelemetry = computed<RobotTelemetry>(() => {
  const fromSnap = (snapshot.robot_telemetry as RobotTelemetry | undefined) ?? {}
  const fromStatus = robotStatus.value.telemetry ?? {}
  if ('robot_status' in snapshot) return { ...fromStatus, ...fromSnap }
  const fromSummary = summary.value?.robot
    ? {
        battery_pct: summary.value.robot.battery_pct,
        charging: summary.value.robot.charging,
        estop: summary.value.robot.estop,
        active_mode: summary.value.robot.active_mode,
        localization_ok: summary.value.robot.localization_ok,
        pose: { floor: summary.value.robot.floor }
      }
    : {}
  return { ...fromSummary, ...fromSnap }
})

export function parseBatteryPct(raw: unknown): number | null {
  if (typeof raw === 'number' && Number.isFinite(raw)) {
    return Math.round(raw)
  }
  if (Array.isArray(raw)) {
    const valid = raw.filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
    if (valid.length > 0) {
      return Math.round(valid.reduce((sum, n) => sum + n, 0) / valid.length)
    }
  }
  return null
}

const batteryPct = computed<number | null>(() => parseBatteryPct(robotTelemetry.value.battery_pct))

const activeTask = computed<ActiveTask | null>(() => {
  const raw = 'active_task' in snapshot ? snapshot.active_task : summary.value?.robot.active_task
  return raw && typeof raw === 'object' ? (raw as ActiveTask) : null
})

const motionPaused = computed(() =>
  Boolean(snapshot.motion_paused ?? health.value?.motion_paused ?? summary.value?.robot.motion_paused)
)
const motionPauseReason = computed(() =>
  String(snapshot.motion_pause_reason ?? summary.value?.robot.motion_pause_reason ?? '')
)
const voiceMuted = computed(() =>
  Boolean(health.value?.proactive_muted ?? summary.value?.robot.proactive_muted ?? snapshot.proactive_muted)
)
const estopActive = computed(() => Boolean(robotTelemetry.value.estop))
const robotOnline = computed(() =>
  Boolean(robotStatus.value.online ?? health.value?.robot_online ?? summary.value?.robot.online)
)

const motionKnown = computed(() => stateAt.value !== null && clockMs.value >= stateAt.value &&
  clockMs.value - stateAt.value < 20000 && robotOnline.value)
const motionRevision = computed(() => motionKnown.value ? String(snapshot.motion_revision || '') : '')
const motionPending = computed(() => Boolean(snapshot.dashboard_motion_pending) || sendingMotion.value || sendingBrake.value)
const canReleaseLock = computed(() => motionKnown.value && !motionPending.value &&
  !['GUEST_STOPPING', 'STOP_UNCONFIRMED'].includes(activeTask.value?.phase || ''))
const voiceRemaining = computed(() => {
  if (stateAt.value === null || !motionKnown.value || activeTask.value?.resume_authority !== 'voice') return 0
  const seconds = activeTask.value.voice_remaining_sec
  if (typeof seconds !== 'number' || !Number.isFinite(seconds)) return 0
  return Math.max(0, seconds - Math.floor((clockMs.value - stateAt.value) / 1000))
})

function visibilityChanged() {
  invalidateMotion()
  if (document.visibilityState !== 'hidden') void refreshNavigation()
}

const unackedAlertsCount = computed(() => {
  if (alerts.value.length > 0) {
    return alerts.value.filter((a) => !a.acknowledged && !a.resolved).length
  }
  if (typeof summary.value?.unacked_alerts_count === 'number') {
    return summary.value.unacked_alerts_count
  }
  const open = snapshot.open_alerts
  return Array.isArray(open) ? open.length : 0
})

export function useBotState() {
  if (!initialized) {
    initialized = true
    void refreshAll(true)
    connectWs()
    document.addEventListener('visibilitychange', visibilityChanged)
    clockTimer = window.setInterval(() => {
      clockMs.value = Date.now()
      if (document.visibilityState === 'hidden' || readingState || sendingBrake.value) return
      const pending = motionPending.value || ['STARTING', 'GUEST_STOPPING', 'GUEST_RESUMING'].includes(activeTask.value?.phase || '')
      if (pending && (stateAt.value === null || clockMs.value - stateAt.value >= 2000)) void refreshNavigation()
    }, 1000)
    pollTimer = window.setInterval(() => {
      if (typeof document === 'undefined' || document.visibilityState !== 'hidden') {
        void refreshAll(true)
      }
    }, 15000)
  }
  return {
    health,
    snapshot,
    summary,
    alerts,
    alertsNotice,
    unackedAlertsCount,
    robotStatus,
    robotTelemetry,
    batteryPct,
    activeTask,
    programEvent,
    pmsEvent,
    motionPaused,
    motionKnown,
    motionRevision,
    motionPending,
    canReleaseLock,
    sendingMotion,
    sendingBrake,
    voiceRemaining,
    invalidateMotion,
    refreshNavigation,
    motionPauseReason,
    voiceMuted,
    estopActive,
    robotOnline,
    wsConnected,
    refreshing,
    lastUpdatedAt,
    toastMessage,
    toastTone,
    refreshAll,
    refreshAlerts,
    ackAlertItem,
    resolveAlertItem,
    triggerDemoReset,
    showToast
  }
}

export function __resetBotStateForTests() {
  refreshEpoch++
  stateRead++
  readingState = false
  invalidateMotion()
  sendingMotion.value = sendingBrake.value = false
  window.clearInterval(clockTimer)
  document.removeEventListener('visibilitychange', visibilityChanged)
  programEvent.value = null
  window.clearTimeout(reconnectTimer)
  window.clearTimeout(debounceRefreshTimer)
  window.clearTimeout(toastTimer)
  window.clearInterval(pollTimer)
  if (ws) {
    ws.onclose = null
    ws.close()
    ws = null
  }
  health.value = null
  summary.value = null
  alerts.value = []
  alertsNotice.value = ''
  for (const key of Object.keys(snapshot)) {
    delete snapshot[key]
  }
  wsConnected.value = false
  toastMessage.value = ''
  lastUpdatedAt.value = ''
  initialized = false
}
