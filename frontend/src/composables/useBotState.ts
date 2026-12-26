import { reactive, ref } from 'vue'
import { api, type HealthStatus } from '@/services/api'

const health = ref<HealthStatus | null>(null)
const snapshot = reactive<Record<string, unknown>>({})
const wsConnected = ref(false)
const toastMessage = ref('')
const toastTone = ref<'info' | 'warn' | 'error'>('info')

let ws: WebSocket | null = null
let reconnectTimer: number | undefined
let toastTimer: number | undefined
let initialized = false

export function showToast(message: string, tone: 'info' | 'warn' | 'error' = 'info') {
  toastMessage.value = message
  toastTone.value = tone
  window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => {
    toastMessage.value = ''
  }, 3500)
}

export async function refreshAll() {
  try {
    const [h, s] = await Promise.all([api.getHealth(), api.getState()])
    health.value = h
    Object.assign(snapshot, s)
  } catch (err) {
    showToast(`刷新状态失败: ${err instanceof Error ? err.message : String(err)}`, 'error')
  }
}

function connectWs() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const url = `${proto}//${window.location.host}/ws`
  try {
    ws = new WebSocket(url)
    ws.onopen = () => {
      wsConnected.value = true
    }
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data) as { type: string; data: Record<string, unknown> }
        if (msg.type === 'snapshot') {
          Object.assign(snapshot, msg.data)
        } else if (msg.type === 'event') {
          void refreshAll()
        }
      } catch {
        // Ignore malformed event frames.
      }
    }
    ws.onclose = () => {
      wsConnected.value = false
      window.clearTimeout(reconnectTimer)
      reconnectTimer = window.setTimeout(connectWs, 2500)
    }
    ws.onerror = () => {
      wsConnected.value = false
    }
  } catch {
    wsConnected.value = false
  }
}

export function useBotState() {
  if (!initialized) {
    initialized = true
    void refreshAll()
    connectWs()
  }
  return {
    health,
    snapshot,
    wsConnected,
    toastMessage,
    toastTone,
    refreshAll,
    showToast
  }
}
