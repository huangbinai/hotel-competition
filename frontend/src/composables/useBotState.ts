import { computed, reactive, ref, type InjectionKey } from 'vue'
import {
  api,
  formatApiError,
  type ActiveTask,
  type AlertRecord,
  type DashboardSummary,
  type HealthStatus,
  type MotionSafety,
  type ResolutionCode,
  type RobotStatusPayload,
  type RobotTelemetry
} from '@/services/api'

const health = ref<HealthStatus | null>(null)
const snapshot = reactive<Record<string, unknown>>({})
const summary = ref<DashboardSummary | null>(null)
const alerts = ref<AlertRecord[]>([])
// The state read often finishes before the alert history after a stop. Both
// the dispatch panel and the drawer must be able to locate that same record.
const dashboardAlerts = computed(() => {
  const open: AlertRecord[] = Array.isArray(snapshot.open_alerts) ? snapshot.open_alerts : []
  const byId = new Map(alerts.value.map(item => [item.id, item]))
  for (const item of open) {
    const existing = byId.get(item.id)
    if (!existing || (!existing.resolved && !existing.acknowledged && item.acknowledged)) byId.set(item.id, item)
  }
  return [...byId.values()]
})
const alertsNotice = ref('')
const unackedCount = ref<number | null>(null)
let alertRead = 0
let countRead = 0
let appliedCountRead = 0
let commandSequence = 0
export const openAlertKey: InjectionKey<(id: number) => void> = Symbol('openAlert')
export const openEstopKey: InjectionKey<() => void> = Symbol('openEstop')
const wsConnected = ref(false)
const refreshing = ref(false)
const lastUpdatedAt = ref('')
const toastMessage = ref('')
const toastTone = ref<'info' | 'warn' | 'error'>('info')
const programEvent = ref<{ id: number; name: string; payload: Record<string, unknown> } | null>(null)
const pmsEvent = ref(0)
const checkinEvent = ref(0)
let taskEpoch = 0
let refreshEpoch = 0
let stateRead = 0
const readingState = ref(false)
const stateAt = ref<number | null>(null)
const receivedAt = ref<number | null>(null)
const clockMs = ref(Date.now())
const sendingMotion = ref(false)
const sendingBrake = ref(false)
const estopPending = ref(false)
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

// A brake can overtake a dispatch even after its initiating view was replaced.
export function beginRobotCommand() {
  const sequence = ++commandSequence
  return () => sequence === commandSequence
}

function acceptAlertCount(value: unknown, ticket: number) {
  if (ticket <= appliedCountRead || typeof value !== 'number' || !Number.isInteger(value) || value < 0) return
  appliedCountRead = ticket
  unackedCount.value = value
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
  const ticket = ++alertRead
  const countTicket = ++countRead
  try {
    const res = await api.getAlerts(false, 50)
    if (ticket !== alertRead) return
    if (!Array.isArray(res.alerts)) throw new Error('告警数据不完整')
    alerts.value = res.alerts
    acceptAlertCount(res.unacked_count, countTicket)
    alertsNotice.value = ''
  } catch (err) {
    if (ticket !== alertRead) return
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
  const countTicket = ++countRead
  const before = taskEpoch
  const sent = Date.now()
  readingState.value = true
  try {
    const state = await api.getState(ticket)
    if (ticket !== stateRead || before !== taskEpoch) return false
    if (!state || typeof state !== 'object' || !('active_task' in state) || (sameInstance(state) && olderTask(state))) {
      invalidateMotion()
      return false
    }
    // Both telemetry objects must belong to this response. Older dashboard
    // charts and an omitted field cannot stand in for a current safety reading.
    Object.assign(snapshot, {
      robot_status: null, robot_telemetry: null, motion_safety: null, privacy_session_id: null, privacy_stop_unconfirmed: false,
      observed_at: null, recent_dispatches: null, last_waypoint_arrival: null, open_alerts: null, unacked_alerts_count: null,
      checkin_attention: [], pms_summary: null,
      ...state
    })
    acceptAlertCount(state.unacked_alerts_count, countTicket)
    clockMs.value = Date.now()
    receivedAt.value = clockMs.value
    stateAt.value = typeof state.motion_revision === 'string' && state.motion_revision.length > 0
      && typeof state.motion_paused === 'boolean' && typeof state.dashboard_motion_pending === 'boolean'
      && typeof (state.robot_status as RobotStatusPayload | undefined)?.online === 'boolean'
      && (state.active_task === null || typeof state.active_task === 'object') ? sent : null
    if (document.visibilityState === 'hidden') stateAt.value = null
    if (stateAt.value !== null) lastUpdatedAt.value = nowStamp()
    return stateAt.value !== null
  } catch {
    if (ticket === stateRead && before === taskEpoch) invalidateMotion()
    return false
  } finally {
    if (ticket === stateRead) readingState.value = false
  }
}

export async function refreshAll(silent = false) {
  const ticket = ++refreshEpoch
  refreshing.value = true
  if (!silent) pmsEvent.value++
  try {
    const [h, s, sumRes] = await Promise.allSettled([
      api.getHealth(),
      refreshNavigation(),
      api.getDashboardSummary(),
      refreshAlerts(true)
    ])
    if (ticket !== refreshEpoch) return
    if (h.status === 'fulfilled') {
      health.value = h.value
    }
    if (sumRes.status === 'fulfilled' && sumRes.value?.robot && typeof sumRes.value.robot === 'object') {
      summary.value = sumRes.value
    }
    if (h.status === 'rejected' && (s.status === 'rejected' || !s.value)) {
      throw h.reason
    }
    if (!silent && s.status === 'fulfilled' && !s.value && !stateFresh.value) {
      showToast('未能核实机器人状态，请检查连接后重试', 'warn')
    }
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
  // A continuous stream of progress events must not postpone the read forever.
  if (debounceRefreshTimer !== undefined) return
  debounceRefreshTimer = window.setTimeout(() => {
    debounceRefreshTimer = undefined
    if (refreshing.value || readingState.value) {
      scheduleRefresh()
      return
    }
    void refreshAll(true)
  }, 250)
}

function sameInstance(frame: Record<string, unknown>) {
  return typeof frame.state_instance === 'string' && frame.state_instance === snapshot.state_instance
}

function olderTask(frame: Record<string, unknown>, includeEqual = false) {
  const incoming = frame.task_version
  const current = snapshot.task_version
  return typeof incoming === 'number' && typeof current === 'number' &&
    (incoming < current || (includeEqual && incoming === current))
}

function applySocketTask(frame: Record<string, unknown>) {
  if (sameInstance(frame) && olderTask(frame, true)) return
  invalidateMotion()
  // Only a live HTTP read may switch processes after a service restart.
  if (snapshot.state_instance && (!sameInstance(frame) || !Number.isSafeInteger(frame.task_version))) return
  if (!('active_task' in frame)) return
  snapshot.active_task = frame.active_task
  snapshot.task_version = frame.task_version
  snapshot.state_instance = frame.state_instance
}

function connectWs() {
  if (typeof WebSocket === 'undefined') return
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const url = `${proto}//${window.location.host}/ws`
  try {
    const socket = new WebSocket(url)
    ws = socket
    socket.onopen = () => {
      if (socket !== ws) return
      wsConnected.value = true
      reconnectDelayMs = 2000
      scheduleRefresh()
    }
    socket.onmessage = (ev) => {
      if (socket !== ws) return
      try {
        const msg = JSON.parse(ev.data) as { type: string; data: Record<string, unknown> }
        if (msg.type === 'snapshot' && msg.data && typeof msg.data === 'object') {
          // A delayed socket snapshot must not replace live safety readings.
          applySocketTask(msg.data)
          if (msg.data.motion_paused === true) snapshot.motion_paused = true
          invalidateMotion()
          void refreshNavigation()
        } else if (msg.type === 'event') {
          const event = msg.data
          const payload = (event.payload || {}) as Record<string, unknown>
          if (event.category === 'pms' || event.name === 'demo_reset' || event.name === 'ticket_updated') pmsEvent.value++
          if (event.category === 'checkin' || event.name === 'demo_reset') checkinEvent.value++
          if (event.category === 'nav' && event.name === 'returned_origin' && payload.status === 'SUCCEEDED'
              && payload.poi_id === 'welcome_origin' && activeTask.value?.phase === 'RETURNING_ORIGIN'
              && activeTask.value.lift_guidance?.arrived === true && Number.isInteger(payload.task_id)
              && activeTask.value.task_id === payload.task_id
              && (!toastMessage.value || toastTone.value === 'info')) {
            showToast('机器人已返回迎宾点', 'info')
          }
          if (event.name === 'active_task_changed') {
            applySocketTask(payload)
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
    socket.onclose = () => {
      if (socket !== ws) return
      ws = null
      wsConnected.value = false
      invalidateMotion()
      scheduleRefresh()
      window.clearTimeout(reconnectTimer)
      reconnectTimer = window.setTimeout(connectWs, reconnectDelayMs)
      reconnectDelayMs = Math.min(10000, Math.round(reconnectDelayMs * 1.5))
    }
    socket.onerror = () => {
      if (socket !== ws) return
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

// A lower-level disconnect must win over the bridge's successful HTTP reply.
const disconnected = computed(() => robotStatus.value.online === false ||
  robotStatus.value.health?.online === false || robotStatus.value.telemetry?.online === false ||
  (snapshot.robot_telemetry as RobotTelemetry | null)?.online === false)
const robotTelemetry = computed<RobotTelemetry>(() => {
  const fromSnap = (snapshot.robot_telemetry as RobotTelemetry | undefined) ?? {}
  if (disconnected.value) return {}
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
  const values = Array.isArray(raw) ? raw : [raw]
  if (!values.length || !values.every(v => typeof v === 'number' && Number.isFinite(v) && v >= 0 && v <= 100)) return null
  return Math.min(...values)
}

const motionSafety = computed(() => snapshot.motion_safety as MotionSafety | null | undefined)
const batteryPct = computed(() => parseBatteryPct(robotTelemetry.value.battery_pct))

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
const safetyReadings = computed(() => [robotStatus.value.telemetry, snapshot.robot_telemetry as RobotTelemetry | null])
const estopActive = computed(() => robotTelemetry.value.estop === true || robotStatus.value.health?.estop_latched === true ||
  safetyReadings.value.some(t => t?.estop === true || t?.hardware_estop === true || t?.estop_latched === true))
const actionStopUnconfirmed = computed(() => safetyReadings.value.some(t =>
  t?.motion_stop_unconfirmed === true || t?.action_receipt?.status === 'STOP_UNCONFIRMED' ||
  (estopActive.value && (t?.is_dancing === true || t?.motion_running === true ||
    t?.motion_paused === true || t?.stationary === false))) ||
  (estopActive.value && !!robotStatus.value.health?.active_action_cmd_id))
const emergencyMessage = computed(() => {
  if (actionStopUnconfirmed.value) return '动作停止尚未确认。请保持距离，必要时立即使用硬件急停，不要重试或解锁。'
  if (safetyReadings.value.some(t => t?.hardware_estop === true)) return '硬件急停已触发。请现场确认停稳并排除风险。'
  const tel = robotTelemetry.value
  if (tel.hardware_estop === false && (tel.estop_latched || robotStatus.value.health?.estop_latched)) {
    const reason = tel.motion_lock_reason === 'MOTION_MODE_UNAVAILABLE' ? '未取得运控模式。' : ''
    return `软件安全锁已触发。${reason}请现场确认停稳并核查原因，保持锁定直至风险排除。`
  }
  return '当前处于安全急停锁定状态，请现场确认停稳、排除风险后再解除。'
})
const robotOnline = computed(() =>
  !disconnected.value && (robotStatus.value.online ?? health.value?.robot_online ?? summary.value?.robot.online) === true
)

const stateFresh = computed(() => stateAt.value !== null && clockMs.value >= stateAt.value &&
  clockMs.value - stateAt.value < 20000)
const motionKnown = computed(() => stateFresh.value && robotOnline.value)
// A pending refresh replaces this tab's one-use view. Braking stays available.
const motionRevision = computed(() => !estopPending.value && !readingState.value && motionKnown.value
  ? String(snapshot.motion_revision || '') : '')
const taskElapsed = computed(() => {
  const start = activeTask.value?.started_at
  const observed = snapshot.observed_at
  if (!motionKnown.value || !receivedAt.value || !start || typeof observed !== 'string') return null
  const elapsed = Date.parse(observed) - Date.parse(start) + Math.max(0, clockMs.value - receivedAt.value)
  return Number.isFinite(elapsed) && elapsed >= 0 ? Math.floor(elapsed / 1000) : null
})
const motionPending = computed(() => Boolean(snapshot.dashboard_motion_pending) ||
  sendingMotion.value || sendingBrake.value || estopPending.value)
const stopPhase = computed(() => activeTask.value?.kind === 'nav' ? activeTask.value.phase : '')
const stopUnconfirmed = computed(() => stopPhase.value === 'STOP_UNCONFIRMED' || !!snapshot.privacy_stop_unconfirmed)
// The synchronous stop request can outlast a screen refresh. Show that we are
// awaiting confirmation without changing the reported phase or implying a stop.
const confirmingStop = computed(() => stopPhase.value === 'GUEST_STOPPING' ||
  (sendingBrake.value && activeTask.value?.kind === 'nav' && stopPhase.value !== 'STOP_UNCONFIRMED' &&
    !estopActive.value && !motionPaused.value))
const motionBlock = computed(() => {
  if (actionStopUnconfirmed.value) return '动作停止尚未确认，请立即现场核实'
  if (stopPhase.value === 'STOP_UNCONFIRMED') return '停车未确认，请立即现场核实'
  if (estopPending.value) return '正在确认急停，请保持距离'
  if (confirmingStop.value) return '正在确认停车，请保持距离'
  if (estopActive.value) return '安全急停锁定'
  if (snapshot.privacy_stop_unconfirmed) return '核验期间停车未确认，请立即现场核实'
  if (motionPaused.value) return '全局暂停移动'
  if (snapshot.privacy_session_id) return '入住隐私核验中，禁止运动'
  if (disconnected.value) return '机器人暂未连接'
  if (!motionKnown.value || !motionRevision.value) return '状态待核实'
  const safety = motionSafety.value
  if (safety?.ok !== true) return safety?.detail || '安全状态待核实'
  const tel = robotTelemetry.value
  if (('ok' in tel && tel.ok !== true) || ('online' in tel && tel.online !== true) ||
      tel.error || tel.estop !== false) return '遥测或急停状态待核实'
  if (tel.charging !== false) return tel.charging ? '充电中，暂不可派发' : '充电状态待核实'
  if (tel.localization_ok !== true) return '机器人定位未就绪'
  if (String(tel.pose?.floor || '').trim().toUpperCase() !== '1F') return '仅可在 1F 带路，请核实楼层'
  // Check even a contradictory/partial response conservatively. The threshold comes from RobotService.
  const pct = batteryPct.value
  if (pct === null || pct < 0 || pct > 100 || !Number.isFinite(safety.battery_threshold_pct)
      || safety.battery_threshold_pct <= 0 || safety.battery_min_pct !== pct) return '电量待核实'
  if (pct < safety.battery_threshold_pct) return `最低电量 ${pct}%，暂不可派发`
  if (motionPending.value) return '正在处理操作，请勿重复派发'
  return ''
})
const canReleaseLock = computed(() => !!motionRevision.value && !motionPending.value &&
  !actionStopUnconfirmed.value && !safetyReadings.value.some(t => t?.hardware_estop === true) &&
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
  if (unackedCount.value !== null) return unackedCount.value
  if (typeof snapshot.unacked_alerts_count === 'number') return snapshot.unacked_alerts_count
  if (alerts.value.length > 0) {
    return alerts.value.filter((a) => !a.acknowledged && !a.resolved).length
  }
  if (typeof summary.value?.unacked_alerts_count === 'number') {
    return summary.value.unacked_alerts_count
  }
  const open = snapshot.open_alerts
  return Array.isArray(open) ? open.filter(a => !a.acknowledged && !a.resolved).length : 0
})

export function useBotState() {
  if (!initialized) {
    initialized = true
    void refreshAll(true)
    connectWs()
    document.addEventListener('visibilitychange', visibilityChanged)
    clockTimer = window.setInterval(() => {
      clockMs.value = Date.now()
      if (document.visibilityState === 'hidden' || readingState.value || sendingBrake.value) return
      const task = activeTask.value
      // The two independent device replies can arrive between navigation phase changes.
      const awaitingGuidance = (task?.lift_guidance || task?.arrival_task) && ['ARRIVED', 'SPEAKING_ARRIVAL'].includes(task.phase || '')
      const pending = motionPending.value || awaitingGuidance || actionStopUnconfirmed.value ||
        !!robotStatus.value.health?.active_action_cmd_id ||
        ['STARTING', 'GUEST_STOPPING', 'GUEST_RESUMING'].includes(task?.phase || '')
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
    alerts: dashboardAlerts,
    alertsNotice,
    unackedAlertsCount,
    robotStatus,
    robotTelemetry,
    batteryPct,
    activeTask,
    programEvent,
    pmsEvent,
    checkinEvent,
    motionPaused,
    motionKnown,
    stateFresh,
    motionSafety,
    motionBlock,
    taskElapsed,
    motionRevision,
    motionPending,
    confirmingStop,
    stopUnconfirmed,
    canReleaseLock,
    sendingMotion,
    sendingBrake,
    estopPending,
    voiceRemaining,
    invalidateMotion,
    refreshNavigation,
    motionPauseReason,
    voiceMuted,
    estopActive,
    emergencyMessage,
    actionStopUnconfirmed,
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
  commandSequence++
  refreshEpoch++
  stateRead++
  readingState.value = false
  refreshing.value = false
  invalidateMotion()
  sendingMotion.value = sendingBrake.value = estopPending.value = false
  window.clearInterval(clockTimer)
  document.removeEventListener('visibilitychange', visibilityChanged)
  programEvent.value = null
  checkinEvent.value = 0
  window.clearTimeout(reconnectTimer)
  window.clearTimeout(debounceRefreshTimer)
  debounceRefreshTimer = undefined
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
  alertRead++
  unackedCount.value = null
  receivedAt.value = null
  alertsNotice.value = ''
  for (const key of Object.keys(snapshot)) {
    delete snapshot[key]
  }
  wsConnected.value = false
  toastMessage.value = ''
  lastUpdatedAt.value = ''
  initialized = false
}
