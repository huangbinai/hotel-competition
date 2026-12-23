import { onBeforeUnmount, onMounted, ref } from 'vue'
import { withBase } from '@/services/api'
import { useAuthStore } from '@/stores/auth'
import type { DashboardSummary, HubEventItem } from '@/types/api'

export function useDashboardSocket(onEvent?: (evt: HubEventItem) => void) {
  const summary = ref<DashboardSummary | null>(null)
  const recentEvents = ref<HubEventItem[]>([])
  const wsConnected = ref(false)
  const lastUpdatedAt = ref<string>('')

  let ws: WebSocket | null = null
  let reconnectTimer: number | null = null
  let refreshDebounce: number | null = null
  let backoffMs = 1000
  let disposed = false

  function buildWsUrl() {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    return `${proto}//${window.location.host}${withBase('/ws/dashboard')}`
  }

  function scheduleRefresh() {
    if (refreshDebounce !== null) return
    refreshDebounce = window.setTimeout(() => {
      refreshDebounce = null
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send('refresh')
      }
    }, 300)
  }

  function connect() {
    if (disposed) return
    try {
      ws = new WebSocket(buildWsUrl())
    } catch {
      scheduleReconnect()
      return
    }

    ws.onopen = () => {
      if (withBase('/ws/dashboard') === '/hotel/ws/dashboard') {
        ws?.send(JSON.stringify({ type: 'dashboard.auth', token: useAuthStore().token.value }))
      } else {
        wsConnected.value = true
        backoffMs = 1000
      }
    }

    ws.onmessage = (msg) => {
      try {
        const parsed = JSON.parse(msg.data as string) as {
          type: string
          data?: DashboardSummary
          event?: HubEventItem
        }
        if (parsed.type === 'dashboard.snapshot' && parsed.data) {
          wsConnected.value = true
          backoffMs = 1000
          summary.value = parsed.data
          lastUpdatedAt.value = parsed.data.generated_at
        } else if (parsed.type === 'hub.event' && parsed.event) {
          recentEvents.value = [parsed.event, ...recentEvents.value].slice(0, 25)
          onEvent?.(parsed.event)
          scheduleRefresh()
        }
      } catch {
        // Ignore malformed frames
      }
    }

    ws.onclose = () => {
      wsConnected.value = false
      ws = null
      if (!disposed) scheduleReconnect()
    }

    ws.onerror = () => {
      wsConnected.value = false
    }
  }

  function scheduleReconnect() {
    if (reconnectTimer !== null || disposed) return
    const wait = backoffMs
    backoffMs = Math.min(10000, backoffMs * 2)
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = null
      connect()
    }, wait)
  }

  function requestRefresh() {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send('refresh')
    }
  }

  onMounted(connect)

  onBeforeUnmount(() => {
    disposed = true
    if (reconnectTimer !== null) window.clearTimeout(reconnectTimer)
    if (refreshDebounce !== null) window.clearTimeout(refreshDebounce)
    if (ws) {
      ws.close()
      ws = null
    }
  })

  return {
    summary,
    recentEvents,
    wsConnected,
    lastUpdatedAt,
    requestRefresh
  }
}
