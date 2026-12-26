import { useAuthStore } from '@/stores/auth'
import type {
  AlertItem,
  CheckinSession,
  CheckinStart,
  CheckinStop,
  CheckinTransition,
  ReceptionRun,
  ResolutionCode,
  DashboardSummary,
  FloorAccessCheckResult,
  HeadScreenSnapshot,
  HotelContent,
  HubEventItem,
  ProgramRecord,
  ProgramRunRecord,
  ScreenState,
  WhitelistResponse
} from '@/types/api'

export class ApiError extends Error {
  status: number
  detail: string

  constructor(status: number, detail: string, readonly session?: CheckinSession | null) {
    super(detail)
    this.status = status
    this.detail = detail
  }
}

const BASE_PREFIX = (import.meta.env.BASE_URL || '/').replace(/\/+$/, '')

export function withBase(path: string): string {
  const clean = path.startsWith('/') ? path : `/${path}`
  return BASE_PREFIX ? `${BASE_PREFIX}${clean}` : clean
}

let unauthorizedHandler: (() => void) | null = null

export function registerUnauthorizedHandler(handler: () => void) {
  unauthorizedHandler = handler
}

async function requestJson<T>(path: string, init: RequestInit = {}, auth = true): Promise<T> {
  const authStore = useAuthStore()
  const headers = new Headers(init.headers)
  if (init.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  if (auth && authStore.token.value) {
    headers.set('Authorization', `Bearer ${authStore.token.value}`)
  }

  const resp = await fetch(withBase(path), { ...init, headers })
  const text = await resp.text()
  let parsed: Record<string, unknown> = {}
  if (text) {
    try {
      parsed = JSON.parse(text) as Record<string, unknown>
    } catch {
      parsed = { detail: text }
    }
  }

  if (!resp.ok) {
    if (resp.status === 401 && auth) {
      authStore.clearSession()
      unauthorizedHandler?.()
    }
    const detail = typeof parsed.detail === 'string' ? parsed.detail : `HTTP ${resp.status}`
    throw new ApiError(resp.status, detail, parsed.session as CheckinSession | null | undefined)
  }

  return parsed as T
}

export interface LoginResponse {
  access_token: string
  token_type: string
  expires_in: number
  username: string
}

export const api = {
  login(username: string, password: string) {
    return requestJson<LoginResponse>(
      '/api/auth/login',
      {
        method: 'POST',
        body: JSON.stringify({ username, password })
      },
      false
    )
  },

  me() {
    return requestJson<{ username: string; role: string }>('/api/auth/me')
  },

  getHealth(signal?: AbortSignal) {
    return requestJson<{
      deploy_mode: string
      mock_robot_enabled?: boolean
      db_ok: boolean
      pms: { online: boolean }
      robot: { online: boolean; alerts: Array<{ code: string }> }
    }>('/api/health', { signal, cache: 'no-store' })
  },

  getHotelContent() {
    return requestJson<HotelContent>('/api/dashboard/content', { cache: 'no-store' })
  },

  getDashboardSummary() {
    return requestJson<DashboardSummary>('/api/dashboard/summary')
  },

  getEvents(limit = 30, eventType?: string) {
    const params = new URLSearchParams({ limit: String(limit) })
    if (eventType) params.set('event_type', eventType)
    return requestJson<{ items: HubEventItem[]; count: number }>(`/api/events?${params.toString()}`)
  },

  getAlerts(unacknowledgedOnly = false, limit = 50) {
    return requestJson<{ items: AlertItem[]; count: number }>(
      `/api/alerts?unacknowledged_only=${String(unacknowledgedOnly)}&limit=${limit}`
    )
  },

  acknowledgeAlert(alertId: string) {
    return requestJson<{ ok: boolean; alert: AlertItem; already_acknowledged: boolean }>(
      `/api/alerts/${encodeURIComponent(alertId)}/ack`, { method: 'POST' })
  },

  resolveAlert(alertId: string, resolution_code: ResolutionCode) {
    return requestJson<{ ok: boolean; alert: AlertItem; already_resolved: boolean }>(
      `/api/alerts/${encodeURIComponent(alertId)}/resolve`, { method: 'POST', body: JSON.stringify({ resolution_code }) })
  },

  getReceptionRuns(limit = 100) {
    return requestJson<{ items: ReceptionRun[]; count: number }>(`/api/reception/runs?limit=${limit}`)
  },

  cancelReception(taskId: string) {
    return requestJson<{ ok: boolean; run: ReceptionRun }>(
      `/api/reception/runs/${encodeURIComponent(taskId)}/cancel`, { method: 'POST' })
  },

  getCheckinSessions(limit = 50) {
    return requestJson<{ items: CheckinSession[]; count: number }>(`/api/checkin/sessions?limit=${limit}`)
  },

  getCheckinSession(id: string) {
    return requestJson<CheckinSession>(`/api/checkin/sessions/${encodeURIComponent(id)}`)
  },

  startCheckin(body: CheckinStart) {
    return requestJson<{ ok: boolean; session: CheckinSession }>(
      '/api/checkin/sessions', { method: 'POST', body: JSON.stringify(body) })
  },

  transitionCheckin(id: string, body: CheckinTransition) {
    return requestJson<{ ok: boolean; session: CheckinSession }>(
      `/api/checkin/sessions/${encodeURIComponent(id)}/transition`, { method: 'POST', body: JSON.stringify(body) })
  },

  cancelCheckin(id: string, body: CheckinStop) {
    return requestJson<{ ok: boolean; session: CheckinSession }>(
      `/api/checkin/sessions/${encodeURIComponent(id)}/cancel`, { method: 'POST', body: JSON.stringify(body) })
  },

  handoffCheckin(id: string, body: CheckinStop) {
    return requestJson<{ ok: boolean; session: CheckinSession }>(
      `/api/checkin/sessions/${encodeURIComponent(id)}/handoff`, { method: 'POST', body: JSON.stringify(body) })
  },

  getFloorWhitelist() {
    return requestJson<WhitelistResponse>('/api/whitelist/floors')
  },

  updateFloorWhitelist(guestFloors: number[], staffFloors: number[], autoSync = true) {
    return requestJson<{ synced: boolean; reason?: string; cmd_id?: string; whitelist: WhitelistResponse['whitelist'] }>(
      '/api/whitelist/floors',
      {
        method: 'PUT',
        body: JSON.stringify({
          guest_floors: guestFloors,
          staff_floors: staffFloors,
          auto_sync: autoSync
        })
      }
    )
  },

  syncFloorWhitelist() {
    return requestJson<{ synced: boolean; reason?: string; cmd_id?: string; whitelist: WhitelistResponse['whitelist'] }>(
      '/api/whitelist/floors/sync',
      { method: 'POST' }
    )
  },

  checkFloorAccess(role: 'guest' | 'staff', targetFloor: number) {
    return requestJson<FloorAccessCheckResult>(
      '/api/whitelist/floors/check',
      {
        method: 'POST',
        body: JSON.stringify({ role, target_floor: targetFloor })
      }
    )
  },

  getHeadScreenAssets() {
    return requestJson<HeadScreenSnapshot>('/api/head-screen/assets')
  },

  playHeadScreenAsset(assetId: string, repeat?: -1 | 1, durationSec = 0) {
    return requestJson<{ ok: boolean; asset_id: string; repeat?: number; reason?: string }>(
      '/api/head-screen/play',
      {
        method: 'POST',
        body: JSON.stringify({
          asset_id: assetId,
          ...(repeat !== undefined ? { repeat } : {}),
          duration_sec: durationSec
        })
      }
    )
  },

  triggerRobotEstop(reason = 'manager_estop') {
    return requestJson<{
      ok: boolean
      reason: string
      triggered_by: string
      program_stopped: boolean
      robot_notified: boolean
      alert_id: string
    }>('/api/robot/estop', {
      method: 'POST',
      body: JSON.stringify({ reason })
    })
  },

  unlockRobotSafety(reason = 'manager_unlock') {
    return requestJson<{
      ok: boolean
      unlocked: boolean
      robot_notified: boolean
      reason: string | null
      triggered_by: string
    }>('/api/robot/unlock', {
      method: 'POST',
      body: JSON.stringify({ reason })
    })
  },

  dispatchGotoPoi(poiId: string, autoReturnOrigin = true, spokenIntro = '') {
    return requestJson<{
      ok: boolean
      task_id: string
      poi_id: string
      poi_name: string
      auto_return_origin: boolean
      ack: { cmd_id?: string; accepted?: boolean; reject_reason?: string | null }
    }>('/api/robot/goto-poi', {
      method: 'POST',
      body: JSON.stringify({
        poi_id: poiId,
        auto_return_origin: autoReturnOrigin,
        spoken_intro: spokenIntro
      })
    })
  },

  cancelRobotNav(reason = 'manager_cancel_nav', returnOrigin = false) {
    return requestJson<{
      ok: boolean
      task_id: string | null
      robot_notified: boolean
      return_origin?: boolean
      lock_released: boolean
    }>('/api/robot/cancel-nav', {
      method: 'POST',
      body: JSON.stringify({ reason, return_origin: returnOrigin })
    })
  },

  getPrograms() {
    return requestJson<{ items: ProgramRecord[]; count: number }>('/api/programs')
  },

  createProgram(program: ProgramRecord) {
    return requestJson<{ ok: boolean; program: ProgramRecord }>('/api/programs', {
      method: 'POST',
      body: JSON.stringify(program)
    })
  },

  updateProgram(programId: string, program: ProgramRecord) {
    return requestJson<{ ok: boolean; program: ProgramRecord }>(
      `/api/programs/${encodeURIComponent(programId)}`,
      {
        method: 'PUT',
        body: JSON.stringify(program)
      }
    )
  },

  deleteProgram(programId: string) {
    return requestJson<{ ok: boolean; program_id: string }>(
      `/api/programs/${encodeURIComponent(programId)}`,
      { method: 'DELETE' }
    )
  },

  startProgram(programId: string, timeScale = 1.0, triggerSource = 'manual') {
    return requestJson<{ ok: boolean; run: ProgramRunRecord }>(
      `/api/programs/${encodeURIComponent(programId)}/start`,
      {
        method: 'POST',
        body: JSON.stringify({ trigger_source: triggerSource, time_scale: timeScale })
      }
    )
  },

  stopActiveProgram(reason = 'manager_estop') {
    return requestJson<{ stopped: boolean; run?: ProgramRunRecord | null; reason?: string }>(
      '/api/programs/stop',
      {
        method: 'POST',
        body: JSON.stringify({ reason })
      }
    )
  },

  getProgramRuns(programId?: string, limit = 20) {
    const path = programId
      ? `/api/programs/${encodeURIComponent(programId)}/runs?limit=${limit}`
      : `/api/program-runs?limit=${limit}`
    return requestJson<{ items: ProgramRunRecord[]; count: number }>(path)
  },

  getScreenState() {
    return requestJson<ScreenState>('/api/screen/state', {}, false)
  }
}
