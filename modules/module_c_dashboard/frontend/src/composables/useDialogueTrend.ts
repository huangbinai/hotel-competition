import { ref, shallowRef } from 'vue'
import { api } from '@/services/api'
import type { HubEventItem } from '@/types/api'

const hour = 3_600_000
const day = 24 * hour
const offset = 8 * hour // Hotel business days use China Standard Time.
const limit = 500

export function useDialogueTrend() {
  const times = shallowRef(new Map<string, number>())
  const status = ref<'loading' | 'ready' | 'error'>('loading')
  let request = 0
  let incoming = new Map<string, number>()

  function recordDialogue(event: HubEventItem) {
    if (event.event_type !== 'dialogue_turn_metrics') return
    const time = Date.parse(event.timestamp)
    if (status.value === 'loading') incoming.set(event.event_id, time)
    else if (status.value === 'ready') {
      times.value = trim(new Map(times.value).set(event.event_id, time))
    }
  }

  function trim(values: Map<string, number>) {
    if (values.size <= limit) return values
    return new Map([...values].sort((a, b) => b[1] - a[1]).slice(0, limit))
  }

  async function refreshTrend() {
    const id = ++request
    status.value = 'loading'
    incoming = new Map()
    try {
      const { items } = await api.getEvents(limit, 'dialogue_turn_metrics')
      if (id !== request) return
      const history = new Map(items.map(event => [event.event_id, Date.parse(event.timestamp)]))
      times.value = trim(new Map([...history, ...incoming]))
      status.value = 'ready'
    } catch {
      if (id === request) status.value = 'error'
    }
  }

  function trendAt(asOf?: string) {
    const now = Date.parse(asOf || '')
    if (status.value !== 'ready' || !Number.isFinite(now)) return null
    const start = Math.floor((now + offset) / day) * day - offset
    // Hub summaries have second precision, events may include milliseconds.
    const end = Math.floor(now / 1000) * 1000 + 1000
    const hours = Array<number>(24).fill(0)
    let today = 0
    let yesterday = 0
    let oldest = Infinity
    for (const time of times.value.values()) {
      if (!Number.isFinite(time)) return null
      oldest = Math.min(oldest, time)
      if (time >= start && time < end) {
        today++
        hours[Math.floor((time - start) / hour)]++
      }
      if (time >= start - day && time < end - day) yesterday++
    }
    const truncated = times.value.size === limit
    const partial = truncated && oldest >= start - day
    const todayPartial = truncated && oldest >= start
    const comparable = !partial && oldest < start
    return { today, yesterday, hours, peak: Math.max(1, ...hours), partial, todayPartial, comparable }
  }

  return { status, refreshTrend, recordDialogue, trendAt }
}
