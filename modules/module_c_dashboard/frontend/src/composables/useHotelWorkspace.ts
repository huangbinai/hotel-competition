import { computed, inject, onBeforeUnmount, onMounted, provide, ref, watch, type InjectionKey } from 'vue'
import { useDashboardSocket } from '@/composables/useDashboardSocket'
import { api } from '@/services/api'
import type { AlertItem, DashboardSummary, HubEventItem } from '@/types/api'

export interface WorkspaceOptions {
  eventLimit?: number
  onEvent?: (evt: HubEventItem) => void
  onRefresh?: () => Promise<void>
  onProgramStopped?: () => void
}

type EventListenerFn = (evt: HubEventItem) => void
type RefreshListenerFn = () => Promise<void>
type ProgramStoppedFn = () => void

function createWorkspaceCore(eventLimit = 18) {
  const activeSummary = ref<DashboardSummary | null>(null)
  const alerts = ref<AlertItem[]>([])
  const alertError = ref('')
  const alertsLoaded = ref(false)
  let alertRequest = 0
  let summaryRequest = 0
  let toastTimer: number | undefined
  const recentEvents = ref<HubEventItem[]>([])
  const alertDrawerOpen = ref(false)
  const estopModalOpen = ref(false)
  const estopLoading = ref(false)
  const unlockLoading = ref(false)
  const estopResult = ref<'sent' | 'unconfirmed' | 'failed' | null>(null)
  const ackingId = ref<string | null>(null)
  const toastMsg = ref<{ ok: boolean; text: string } | null>(null)

  const eventListeners = new Set<EventListenerFn>()
  const refreshListeners = new Set<RefreshListenerFn>()
  const programStoppedListeners = new Set<ProgramStoppedFn>()
  let refreshOverride: (() => void | Promise<void>) | null = null

  const {
    summary: liveSummary,
    recentEvents: liveWsEvents,
    wsConnected,
    lastUpdatedAt,
    requestRefresh
  } = useDashboardSocket((evt) => {
    if (evt.event_type === 'front_desk_assist' || evt.event_type === 'robot_health_alert'
      || (evt.event_type === 'program_execution_event' && evt.payload.phase === 'CLEARANCE_BLOCKED')) {
      void loadAlerts()
    }
    for (const fn of eventListeners) fn(evt)
  })

  watch(liveSummary, (next, previous) => {
    if (!next || (activeSummary.value && next.generated_at < activeSummary.value.generated_at)) return
    activeSummary.value = next
    if (previous && previous.kpis.unacknowledged_alerts !== next.kpis.unacknowledged_alerts) {
      void loadAlerts()
    }
  })

  let connectedOnce = false
  watch(wsConnected, connected => {
    if (!connected) return
    if (connectedOnce) void refreshBase()
    connectedOnce = true
  })

  watch(alertDrawerOpen, open => {
    if (open) void loadAlerts()
  })

  const observeOnly = computed(() => {
    const lock = activeSummary.value?.mutex.current
    const robot = activeSummary.value?.robot
    return lock?.task_kind === 'observe_only' || Boolean(robot?.alerts?.some(item => item.code === 'OBSERVE_ONLY'))
  })

  // The manager event is emitted by the Hub even when A is offline. Only
  // the robot snapshot can establish that the device reports an E-stop.
  const estopNotice = computed(() => {
    const robot = activeSummary.value?.robot
    const lock = activeSummary.value?.mutex.current
    if (wsConnected.value && robot?.online && robot.estop === true) {
      return '机器人上报急停状态，请现场确认已停稳。'
    }
    if (estopResult.value === 'failed') return '未能确认软急停请求，请立即核实现场状态，必要时使用本机急停。'
    if (estopResult.value === 'unconfirmed') {
      const offline = wsConnected.value && robot?.online === false ? '机器人当前离线，' : ''
      return `${offline}急停未获机器人确认，请立即现场检查并按需使用本机急停。`
    }
    if (estopResult.value === 'sent') return '机器人已受理软急停，尚未确认机器人急停状态。请立即现场确认停稳。'
    if (lock?.task_kind === 'manual_estop') return '云端已锁定任务，机器人急停状态未确认。请现场核实。'
    if (lock?.priority === 0 && lock?.task_kind !== 'observe_only') {
      if (robot?.online && robot.estop === false && robot.active_mode === 'FAULT') {
        return '机器人安全锁定中（链路租约超时或保护触发），现场确认安全后可点击解锁。'
      }
      return '机器人安全锁定中，请现场核实急停或故障状态。'
    }
    return ''
  })

  watch(activeSummary, next => {
    if (next?.robot.online && next.robot.estop === true && wsConnected.value) estopResult.value = null
  })

  const mergedEvents = computed(() => {
    const seen = new Set<string>()
    const combined: HubEventItem[] = []
    for (const evt of [...liveWsEvents.value, ...recentEvents.value]) {
      if (!seen.has(evt.event_id)) {
        seen.add(evt.event_id)
        combined.push(evt)
      }
    }
    return combined.sort((a, b) => Date.parse(b.timestamp) - Date.parse(a.timestamp)).slice(0, eventLimit)
  })

  const pendingCount = computed(() => alerts.value.filter(a => !a.acknowledged).length)
  const unackedCount = computed(() => activeSummary.value?.kpis.unacknowledged_alerts ?? pendingCount.value)
  const alertNotice = computed(() => {
    if (alertError.value) return alertError.value
    if (!alertsLoaded.value) return '正在获取待处理告警…'
    if (unackedCount.value > pendingCount.value) {
      return `共 ${unackedCount.value} 条待接手，当前显示 ${pendingCount.value} 条，确认接手后将继续加载。`
    }
    return ''
  })

  function showToast(ok: boolean, text: string) {
    toastMsg.value = { ok, text }
    window.clearTimeout(toastTimer)
    toastTimer = window.setTimeout(() => {
      toastMsg.value = null
    }, 4000)
  }

  async function loadSummary() {
    const request = ++summaryRequest
    const snapshot = liveSummary.value
    const next = await api.getDashboardSummary()
    if (request === summaryRequest && (!activeSummary.value || next.generated_at >= activeSummary.value.generated_at)
      && (snapshot === liveSummary.value || next.generated_at > lastUpdatedAt.value)) {
      activeSummary.value = next
    }
  }

  async function loadAlerts() {
    const request = ++alertRequest
    const [pending, recent] = await Promise.allSettled([api.getAlerts(true, 500), api.getAlerts(false, 40)])
    if (request !== alertRequest) return
    if (pending.status === 'rejected') {
      alertError.value = '待处理告警刷新失败，请检查连接并刷新数据。'
      return
    }
    const history = recent.status === 'fulfilled' ? recent.value.items : []
    const ids = new Set(pending.value.items.map(a => a.alert_id))
    alerts.value = [
      ...pending.value.items,
      ...history.filter(a => a.acknowledged && !ids.has(a.alert_id))
    ]
    alertsLoaded.value = true
    alertError.value = recent.status === 'rejected' ? '近期已接手记录暂时不可用。' : ''
  }

  async function loadRecentEvents() {
    if (!eventLimit) return
    const res = await api.getEvents(eventLimit)
    recentEvents.value = res.items
  }

  async function refreshBase() {
    try {
      const extras = [...refreshListeners].map(fn => fn())
      await Promise.all([loadSummary(), loadAlerts(), loadRecentEvents(), ...extras])
      requestRefresh()
    } catch {
      showToast(false, '部分数据刷新失败，请检查连接后重试')
    }
  }

  function triggerHeaderRefresh() {
    if (refreshOverride) {
      void refreshOverride()
      return
    }
    void refreshBase()
  }

  async function handleAcknowledge(alertId: string) {
    if (ackingId.value) return
    ackingId.value = alertId
    try {
      const res = await api.acknowledgeAlert(alertId)
      if (!res.ok || !res.alert.acknowledged) throw new Error()
      await refreshBase()
      if (!alertError.value) showToast(true, '已完成人工接手确认')
    } catch {
      alertError.value = '接手确认失败，请刷新后重试。'
    } finally {
      ackingId.value = null
    }
  }

  async function handleEstopConfirm(reason: string) {
    if (estopLoading.value) return
    estopLoading.value = true
    try {
      const res = await api.triggerRobotEstop(reason)
      estopResult.value = !res.ok ? 'failed' : res.robot_notified ? 'sent' : 'unconfirmed'
      if (res.program_stopped) {
        for (const fn of programStoppedListeners) fn()
      }
    } catch {
      estopResult.value = 'failed'
    } finally {
      estopModalOpen.value = false
      estopLoading.value = false
      void refreshBase()
    }
  }

  async function handleUnlockSafety() {
    if (unlockLoading.value) return
    unlockLoading.value = true
    try {
      const res = await api.unlockRobotSafety('manager_unlock')
      if (res.ok && res.unlocked) {
        estopResult.value = null
        showToast(true, res.robot_notified ? '已解除安全锁定，机器人正在恢复待命' : '已解除云端手动锁定（机器人当前离线）')
      } else {
        const msgMap: Record<string, string> = {
          HARDWARE_ESTOP_ACTIVE: '硬件物理急停按钮仍处于按下状态，请先现场旋开急停按钮后再解锁。',
          TELEMETRY_UNAVAILABLE: '暂无法确认机器人硬件急停状态，请稍后重试。',
          CHANNEL_BUSY: '机器人仍有活动任务通道，请先停止任务后再解锁。',
          OBSERVE_ONLY: '当前处于只读观察模式，无法远程解锁。',
          robot_offline: '机器人当前离线，请恢复连接后再解锁。',
          robot_unlock_timeout: '等待机器人确认解锁超时，请检查链路后重试。'
        }
        showToast(false, msgMap[res.reason || ''] || `解除安全锁定失败（${res.reason || '未知原因'}）`)
      }
    } catch {
      showToast(false, '解除安全锁定请求失败，请检查网络或登录后重试。')
    } finally {
      unlockLoading.value = false
      void refreshBase()
    }
  }

  function subscribeEvents(fn: EventListenerFn) {
    eventListeners.add(fn)
    return () => { eventListeners.delete(fn) }
  }

  function registerRefresh(fn: RefreshListenerFn) {
    refreshListeners.add(fn)
    return () => { refreshListeners.delete(fn) }
  }

  function registerProgramStopped(fn: ProgramStoppedFn) {
    programStoppedListeners.add(fn)
    return () => { programStoppedListeners.delete(fn) }
  }

  function setRefreshOverride(fn: (() => void | Promise<void>) | null) {
    refreshOverride = fn
  }

  onMounted(() => {
    void refreshBase()
  })
  onBeforeUnmount(() => window.clearTimeout(toastTimer))

  return {
    activeSummary,
    alerts,
    alertNotice,
    observeOnly,
    estopNotice,
    estopPending: computed(() => Boolean(estopNotice.value)),
    mergedEvents,
    unackedCount,
    wsConnected,
    lastUpdatedAt,
    alertDrawerOpen,
    estopModalOpen,
    estopLoading,
    unlockLoading,
    ackingId,
    toastMsg,
    showToast,
    loadSummary,
    loadAlerts,
    loadRecentEvents,
    refreshBase,
    triggerHeaderRefresh,
    requestRefresh,
    handleAcknowledge,
    handleEstopConfirm,
    handleUnlockSafety,
    subscribeEvents,
    registerRefresh,
    registerProgramStopped,
    setRefreshOverride
  }
}

export type SharedHotelWorkspace = ReturnType<typeof createWorkspaceCore>

const HOTEL_WORKSPACE_KEY: InjectionKey<SharedHotelWorkspace> = Symbol('hotel-workspace')

export function provideHotelWorkspace() {
  const workspace = createWorkspaceCore(18)
  provide(HOTEL_WORKSPACE_KEY, workspace)
  return workspace
}

export function useHotelWorkspace(options?: WorkspaceOptions) {
  const shared = inject(HOTEL_WORKSPACE_KEY, null)
  if (shared) {
    const cleanups: Array<() => void> = []
    if (options?.onEvent) cleanups.push(shared.subscribeEvents(options.onEvent))
    if (options?.onRefresh) cleanups.push(shared.registerRefresh(options.onRefresh))
    if (options?.onProgramStopped) cleanups.push(shared.registerProgramStopped(options.onProgramStopped))
    onMounted(() => {
      if (options?.onRefresh) void options.onRefresh()
    })
    onBeforeUnmount(() => {
      for (const cleanup of cleanups) cleanup()
    })
    return shared
  }

  const local = createWorkspaceCore(options?.eventLimit ?? 16)
  if (options?.onEvent) local.subscribeEvents(options.onEvent)
  if (options?.onRefresh) local.registerRefresh(options.onRefresh)
  if (options?.onProgramStopped) local.registerProgramStopped(options.onProgramStopped)
  return local
}
