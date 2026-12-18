import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useDashboardSocket } from '@/composables/useDashboardSocket'
import { api } from '@/services/api'
import type { AlertItem, DashboardSummary, HubEventItem } from '@/types/api'

export function useHotelWorkspace(options?: {
  eventLimit?: number
  onEvent?: (evt: HubEventItem) => void
  onRefresh?: () => Promise<void>
  onProgramStopped?: () => void
}) {
  const eventLimit = options?.eventLimit ?? 16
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
  const estopResult = ref<'sent' | 'unconfirmed' | 'failed' | null>(null)
  const ackingId = ref<string | null>(null)
  const toastMsg = ref<{ ok: boolean; text: string } | null>(null)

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
    options?.onEvent?.(evt)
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
    if (lock?.task_kind === 'observe_only') return '机器人仅上报状态，未授权运动。'
    if (lock?.priority === 0) return '机器人安全锁定中，请现场核实急停或故障状态。'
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
      await Promise.all([loadSummary(), loadAlerts(), loadRecentEvents(), options?.onRefresh?.()])
      requestRefresh()
    } catch {
      showToast(false, '部分数据刷新失败，请检查连接后重试')
    }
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
      if (res.program_stopped) options?.onProgramStopped?.()
    } catch {
      estopResult.value = 'failed'
    } finally {
      estopModalOpen.value = false
      estopLoading.value = false
      void refreshBase()
    }
  }

  onMounted(() => {
    void refreshBase()
  })
  onBeforeUnmount(() => window.clearTimeout(toastTimer))

  return {
    activeSummary,
    alerts,
    alertNotice,
    estopNotice,
    estopPending: computed(() => Boolean(estopNotice.value)),
    mergedEvents,
    unackedCount,
    wsConnected,
    lastUpdatedAt,
    alertDrawerOpen,
    estopModalOpen,
    estopLoading,
    ackingId,
    toastMsg,
    showToast,
    loadSummary,
    loadAlerts,
    loadRecentEvents,
    refreshBase,
    requestRefresh,
    handleAcknowledge,
    handleEstopConfirm
  }
}
