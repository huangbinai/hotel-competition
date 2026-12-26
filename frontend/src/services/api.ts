export interface HealthStatus {
  status: string
  version: string
  mode: 'mock' | 'real'
  mock: boolean
  robot_online: boolean
  motion_paused: boolean
  proactive_muted: boolean
  voice_enabled: boolean
  db_ok: boolean
  uptime_sec: number
}

export interface PoiItem {
  poi_id: string
  name_zh: string
  name_en: string
  floor: string
  category: string
  is_origin?: boolean
  colocated_with?: string
}

export interface CatalogItem {
  id: string
  label: string
  kind?: string
  duration_sec?: number
  clearance_m: number
}

export interface HeadScreenAsset {
  asset_id: string
  group: string
  label_zh: string
  default_repeat: number
}

export interface LogEntry {
  ts: string
  level: string
  logger: string
  message: string
  traceback?: string | null
}

export interface DialogueTurnResult {
  channel: string
  intent: string
  lang: string
  user_text: string
  normalized_text: string
  reply: string
  tool_calls: Array<{ name: string; arguments: Record<string, unknown> }>
  tool_results: Array<Record<string, unknown>>
  elapsed_ms: number
  cached_tokens?: number | null
}

export interface PmsRoom {
  room_no: string
  floor: number
  room_type: string
  label: string
  status: string
  guest_label: string
}

export interface PmsBooking {
  id: number
  booking_ref: string
  guest_label: string
  room_no: string
  status: string
  vip: boolean
  check_in?: string | null
  check_out?: string | null
  created_at: string
}

export interface ConsumableForecast {
  item: string
  label_zh: string
  unit: string
  stock: number
  safety: number
  day1_demand: number
  demand_3d: number
  replenish_qty: number
  status: 'ok' | 'shortage'
}

export interface PmsOverview {
  rooms: PmsRoom[]
  bookings: PmsBooking[]
  forecast: ConsumableForecast[]
  stats: {
    mode: string
    total_rooms: number
    occupied_rooms: number
    occupancy_rate: number
    total_bookings: number
    vip_bookings: number
    shortage_items: number
  }
}

export interface ProgramRecord {
  program_id: string
  name: string
  theme: string
  description: string
  items: Array<Record<string, unknown>>
}

export interface ProgramRun {
  id: number
  ts: string
  program_id: string
  name: string
  status: string
  detail: string
}

export interface CheckinSession {
  session_id: string
  guest_label: string
  lang: string
  step: string
  status: string
  retries: number
  updated_at: string
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    ...init,
    headers: {
      ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
      ...(init?.headers ?? {})
    }
  })
  if (!resp.ok) {
    const text = await resp.text()
    throw new Error(`HTTP ${resp.status}: ${text}`)
  }
  return (await resp.json()) as T
}

export const api = {
  getHealth: () => req<HealthStatus>('/api/health'),
  getState: () => req<Record<string, unknown>>('/api/state'),
  getCatalog: () =>
    req<{ pois: PoiItem[]; gestures: CatalogItem[]; dances: CatalogItem[]; head_screen: HeadScreenAsset[] }>(
      '/api/catalog'
    ),
  getLogs: (limit = 100, level?: string) =>
    req<{ count: number; logs: LogEntry[] }>(
      `/api/debug/logs?limit=${limit}${level && level !== 'ALL' ? `&level=${encodeURIComponent(level)}` : ''}`
    ),
  setMotionPause: (paused: boolean, reason = '') =>
    req<{ ok: boolean; motion_paused: boolean; reason: string }>('/api/robot/motion-pause', {
      method: 'POST',
      body: JSON.stringify({ paused, reason })
    }),
  setVoiceMute: (muted: boolean) =>
    req<{ ok: boolean; proactive_muted: boolean }>('/api/voice/mute', {
      method: 'POST',
      body: JSON.stringify({ muted })
    }),
  estop: (reason = '看板紧急急停') =>
    req<{ ok: boolean; reason?: string; error?: string }>('/api/robot/estop', {
      method: 'POST',
      body: JSON.stringify({ reason })
    }),
  unlock: (reason = '看板解除急停') =>
    req<{ ok: boolean; reason?: string; error?: string }>('/api/robot/unlock', {
      method: 'POST',
      body: JSON.stringify({ reason })
    }),
  gotoPoi: (poi_id: string, lang = 'zh') =>
    req<{ ok: boolean; error?: string; detail?: string }>('/api/robot/goto', {
      method: 'POST',
      body: JSON.stringify({ poi_id, lang })
    }),
  cancelNav: (return_origin = true, lang = 'zh') =>
    req<{ ok: boolean; returning_origin: boolean; detail?: string }>('/api/robot/cancel', {
      method: 'POST',
      body: JSON.stringify({ return_origin, lang })
    }),
  performAction: (gesture_id: string, lang = 'zh') =>
    req<{ ok: boolean; error?: string; detail?: string }>('/api/robot/action', {
      method: 'POST',
      body: JSON.stringify({ gesture_id, lang })
    }),
  playHeadScreen: (asset_id: string, repeat?: number) =>
    req<{ ok: boolean; asset_id?: string; error?: string; detail?: string }>('/api/head-screen/play', {
      method: 'POST',
      body: JSON.stringify({ asset_id, ...(repeat !== undefined ? { repeat } : {}) })
    }),
  getHeadScreenAssets: () => req<{ assets: HeadScreenAsset[]; last_asset_id: string }>('/api/head-screen/assets'),
  getWhitelist: () => req<{ guest_floors: string[]; staff_floors: string[] }>('/api/whitelist/floors'),
  updateWhitelist: (guest_floors: string[], staff_floors: string[]) =>
    req<{ ok: boolean; guest_floors: string[]; staff_floors: string[] }>('/api/whitelist/floors', {
      method: 'PUT',
      body: JSON.stringify({ guest_floors, staff_floors })
    }),
  checkFloor: (role: string, floor: string) =>
    req<{ ok: boolean; error?: string; allowed: string[] }>('/api/robot/floor-check', {
      method: 'POST',
      body: JSON.stringify({ role, floor })
    }),
  testDialogue: (text: string, session_id = 'web-debug') =>
    req<DialogueTurnResult>('/api/dialogue/test', {
      method: 'POST',
      body: JSON.stringify({ text, session_id })
    }),
  getDialogueTurns: (limit = 40) =>
    req<{ count: number; turns: Array<Record<string, unknown>> }>(`/api/dialogue/turns?limit=${limit}`),
  getPrograms: () => req<{ programs: ProgramRecord[] }>('/api/programs'),
  startProgram: (program_id: string) =>
    req<{ ok: boolean; error?: string; detail?: string }>(`/api/programs/${encodeURIComponent(program_id)}/start`, {
      method: 'POST'
    }),
  stopProgram: () => req<{ ok: boolean }>('/api/programs/stop', { method: 'POST' }),
  getProgramRuns: () => req<{ runs: ProgramRun[] }>('/api/programs/runs'),
  getCheckinSessions: () => req<{ sessions: CheckinSession[] }>('/api/checkin/sessions'),
  startCheckin: (guest_label: string, lang = 'zh') =>
    req<{ ok: boolean; session: CheckinSession; prompt: string }>('/api/checkin/sessions', {
      method: 'POST',
      body: JSON.stringify({ guest_label, lang })
    }),
  stepCheckin: (session_id: string) =>
    req<{ ok: boolean; session: CheckinSession; prompt: string }>(
      `/api/checkin/sessions/${encodeURIComponent(session_id)}/step`,
      { method: 'POST' }
    ),
  handoffCheckin: (session_id: string, reason = '前台协助处理') =>
    req<{ ok: boolean; session: CheckinSession }>(
      `/api/checkin/sessions/${encodeURIComponent(session_id)}/handoff`,
      { method: 'POST', body: JSON.stringify({ reason }) }
    ),
  cancelCheckin: (session_id: string) =>
    req<{ ok: boolean; session: CheckinSession }>(
      `/api/checkin/sessions/${encodeURIComponent(session_id)}/cancel`,
      { method: 'POST' }
    ),
  getPmsOverview: () => req<PmsOverview>('/api/pms/overview'),
  updateRoomStatus: (room_no: string, status: string, guest_label = '') =>
    req<{ ok: boolean; room: PmsRoom }>(`/api/pms/rooms/${encodeURIComponent(room_no)}`, {
      method: 'PATCH',
      body: JSON.stringify({ status, guest_label })
    }),
  createBooking: (body: { booking_ref: string; guest_label: string; room_no: string; vip: boolean }) =>
    req<{ ok: boolean; booking: PmsBooking }>('/api/pms/bookings', {
      method: 'POST',
      body: JSON.stringify(body)
    }),
  checkinBooking: (id: number) =>
    req<{ ok: boolean; error?: string }>(`/api/pms/bookings/${id}/checkin`, { method: 'POST' }),
  checkoutBooking: (id: number) =>
    req<{ ok: boolean; error?: string }>(`/api/pms/bookings/${id}/checkout`, { method: 'POST' }),
  dispatchVipWelcome: (id: number) =>
    req<{ ok: boolean; nav?: Record<string, unknown>; tts?: Record<string, unknown> }>(
      `/api/pms/bookings/${id}/vip-welcome`,
      { method: 'POST' }
    )
}
