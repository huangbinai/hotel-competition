import { computed, onMounted, ref } from 'vue'
import { useDashboardSocket } from '@/composables/useDashboardSocket'
import { api } from '@/services/api'
import type { AlertItem, DashboardSummary, HubEventItem } from '@/types/api'

export function useHotelWorkspace(options?: {
  eventLimit?: number
  onEvent?: (evt: HubEventItem) => void
}) {
  const eventLimit = options?.eventLimit ?? 16
  const initialSummary = ref<DashboardSummary | null>(null)
  const alerts = ref<AlertItem[]>([])
  const recentEvents = ref<HubEventItem[]>([])
  const alertDrawerOpen = ref(false)
  const estopModalOpen = ref(false)
  const estopLoading = ref(false)
  const ackingId = ref<string | null>(null)
  const toastMsg = ref<{ ok: boolean; text: string } | null>(null)

  const {
    summary: liveSummary,
    recentEvents: liveWsEvents,
    wsConnected,
    lastUpdatedAt,
    requestRefresh
  } = useDashboardSocket((evt) => {
    if (evt.event_type === 'front_desk_assist' || evt.event_type === 'robot_health_alert') {
      void loadAlerts()
    }
    options?.onEvent?.(evt)
  })

  const activeSummary = computed(() => {
    const live = liveSummary.value
    const fetched = initialSummary.value
    if (!live || !fetched) return live ?? fetched
    return fetched.generated_at > live.generated_at ? fetched : live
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
    return combined.slice(0, eventLimit)
  })

  const unackedCount = computed(() => {
    if (alerts.value.length > 0) {
      return alerts.value.filter((a) => !a.acknowledged).length
    }
    return activeSummary.value?.kpis.unacknowledged_alerts ?? 0
  })

  function showToast(ok: boolean, text: string) {
    toastMsg.value = { ok, text }
    window.setTimeout(() => {
      toastMsg.value = null
    }, 4000)
  }

  async function loadSummary() {
    initialSummary.value = await api.getDashboardSummary()
  }

  async function loadAlerts() {
    const res = await api.getAlerts(false, 40)
    alerts.value = res.items
  }

  async function loadRecentEvents() {
    const res = await api.getEvents(eventLimit)
    recentEvents.value = res.items
  }

  async function refreshBase() {
    try {
      await Promise.all([loadSummary(), loadAlerts(), loadRecentEvents()])
      requestRefresh()
    } catch {
      showToast(false, '部分数据刷新失败，请检查连接后重试')
    }
  }

  async function handleAcknowledge(alertId: string) {
    ackingId.value = alertId
    try {
      await api.acknowledgeAlert(alertId)
      await Promise.all([loadAlerts(), loadSummary()])
      showToast(true, '已完成人工接手确认')
    } catch (err) {
      showToast(false, (err as Error).message)
    } finally {
      ackingId.value = null
    }
  }

  async function handleEstopConfirm(reason: string) {
    estopLoading.value = true
    try {
      const res = await api.triggerRobotEstop(reason)
      estopModalOpen.value = false
      showToast(
        res.robot_notified,
        res.robot_notified ? '机器人已受理软急停，请现场确认停稳' : '急停未获机器人确认，请立即现场检查并按需使用本机急停'
      )
      await refreshBase()
    } catch (err) {
      showToast(false, (err as Error).message)
    } finally {
      estopLoading.value = false
    }
  }

  onMounted(() => {
    void refreshBase()
  })

  return {
    activeSummary,
    alerts,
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
