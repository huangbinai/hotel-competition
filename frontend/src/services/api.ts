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

export interface RobotTelemetry {
  battery_pct?: number | Array<number | null> | null
  charging?: boolean | null
  estop?: boolean | null
  mode?: string
  active_mode?: string
  localization_ok?: boolean
  pose?: {
    x?: number
    y?: number
    yaw?: number
    floor?: string
  }
  [key: string]: unknown
}

export interface RobotStatusPayload {
  online?: boolean
  health?: Record<string, unknown>
  telemetry?: RobotTelemetry
  last_head_screen?: string
  error?: string
  detail?: string
}

export interface ActiveTask {
  kind?: string
  owner_id?: string
  phase?: string
  hold_id?: string | null
  pause_reason?: string | null
  paused_returning?: boolean
  resume_authority?: 'voice' | 'dashboard' | 'staff_takeover' | 'expired' | 'none' | null
  voice_remaining_sec?: number
  ending_route?: boolean
  tour_index?: number
  total_stops?: number
  priority?: number
  task_id?: string | number
  poi_id?: string
  target_poi?: string
  dining_id?: string | null
  dining_name?: string
  dining_floor?: number
  program_id?: string
  name?: string
  step_index?: number
  step_number?: number
  total_steps?: number
  step_type?: string
  step_label?: string
  progress_pct?: number
  status?: string
  detail?: string
  [key: string]: unknown
}

export interface TopDemandItem {
  category: string
  count: number
}

export interface FirstAudioGroup {
  turns: number
  samples: number
  count: number
  avg_ms: number | null
  mean_ms: number | null
  p95_ms: number | null
  under_2s_count: number
  under_2s_rate: number | null
  within_2s_pct: number | null
}

export interface FirstAudioStats {
  overall: FirstAudioGroup
  by_lang: Record<string, FirstAudioGroup>
}

export interface DialogueStats {
  total_turns: number
  resolved_turns: number
  escalated_count: number
  by_lang: Record<string, number>
  ota_triggered_count: number
  ota_conversion_rate: number
  hourly_today: number[]
  today_total: number
  yesterday_total: number
  first_audio?: FirstAudioStats
}

export interface ReplenishmentAlert {
  incoming_qty?: number
  overdue_qty?: number
  next_eta?: string | null
  item: string
  label_zh: string
  stock: number
  safety: number
  demand_3d: number
  suggested: number
  unit: string
  level: 'urgent' | 'warning'
}

export interface DashboardSummary {
  generated_at: string
  mock: boolean
  robot: {
    online: boolean
    active_mode: string
    battery_pct: number | Array<number | null> | null
    charging: boolean
    estop: boolean
    localization_ok: boolean
    floor: string
    motion_paused: boolean
    motion_pause_reason: string
    proactive_muted: boolean
    active_task: ActiveTask | null
  }
  kpis: {
    total_dialogue_turns: number
    avg_response_ms: number | null
    ota_triggered_count: number
    nav_arrived_count: number
    nav_total_terminal: number
    nav_success_rate: number
    task_completion_rate: number
  }
  top_demands: TopDemandItem[]
  dialogue_stats: DialogueStats
  pms_summary: {
    horizon_days?: number
    open_tasks_count?: number
    overdue_purchases?: number
    source_label?: string
    source_revision?: string
    synced_at?: string | null
    sync_error?: string | null
    occupancy: {
      occupied: number
      total: number
      occupancy_rate: number
      stayovers: number
      checked_out: number
      dirty: number
      date: string
    }
    shortage_items: number
    replenishment_alerts: ReplenishmentAlert[]
    core_status_counts?: {
      vacant_clean: number
      occupied: number
      expected_arrival: number
      expected_departure: number
    }
    exceptions?: {
      overdue_checkout_count: number
      rush_room_count: number
      total: number
      items?: PmsException[]
    }
  }
  unacked_alerts_count: number
  recent_events: Array<{
    id: number
    ts: string
    category: string
    name: string
    payload: Record<string, unknown>
  }>
}

export type ResolutionCode = 'handled_onsite' | 'false_alarm' | 'guest_assisted' | 'other'

export interface AlertRecord {
  id: number
  ts: string
  level: string
  code: string
  message: string
  acknowledged: boolean
  acknowledged_at?: string | null
  resolved: boolean
  resolution_code?: string | null
  resolved_at?: string | null
}

export interface PoiItem {
  poi_id: string
  name_zh: string
  name_en: string
  floor: string
  category: string
  is_origin?: boolean
  colocated_with?: string
  guide_name_zh?: string
}

export interface DiningVenue {
  key: string
  name: string
  floor: number
  number: number | null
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
  faq_id?: string | null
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
  active_booking_ids?: number[]
  needs_review?: boolean
  core_status?: 'vacant_clean' | 'occupied' | 'expected_arrival' | 'expected_departure' | 'dirty' | 'maintenance' | string
  core_status_zh?: string
  is_due_out?: boolean
  is_expected_arrival?: boolean
  has_same_day_turn?: boolean
  overdue_checkout?: boolean
  rush_room?: boolean
}

export interface PmsBooking {
  id: number
  booking_ref: string
  guest_label: string
  guest_count?: number | null
  room_no: string
  status: string
  check_in?: string | null
  check_out?: string | null
  created_at: string
}

export interface PmsException {
  id: string
  type: 'overdue_checkout' | 'rush_room' | 'maintenance_room' | 'manual_exception' | string
  label_zh: string
  severity: 'critical' | 'high' | string
  show_in_banner?: boolean
  room_no: string
  booking_id?: number
  booking_ref?: string
  guest_label?: string
  check_in?: string | null
  check_out?: string | null
  room_status?: string
  task_id?: number
  title?: string
  assignee_type?: string
  message: string
  suggested_action?: string
}

export interface PmsOpsExceptionRule {
  enabled: boolean
  severity: 'critical' | 'high'
  banner: boolean
}

export interface PmsOpsTaskRule {
  enabled: boolean
  priority: 'urgent' | 'high' | 'normal'
  assignee_type: 'housekeeping' | 'front_desk' | 'purchasing' | 'engineering' | 'concierge'
}

export interface PmsOpsRules {
  checkout_cutoff_hour: number
  exceptions: {
    overdue_checkout: PmsOpsExceptionRule
    rush_room: PmsOpsExceptionRule
    maintenance_room: PmsOpsExceptionRule
  }
  auto_tasks: {
    turnover_clean: PmsOpsTaskRule
    pre_arrival_prep: PmsOpsTaskRule
    rush_turnover: PmsOpsTaskRule
    overdue_followup: PmsOpsTaskRule
    consumables_replenish: PmsOpsTaskRule
    maintenance_check: PmsOpsTaskRule
  }
}

export interface PmsTaskCreatePayload {
  title: string
  detail?: string
  room_no?: string
  priority: 'urgent' | 'high' | 'normal'
  assignee_type: 'housekeeping' | 'front_desk' | 'purchasing' | 'engineering' | 'concierge'
  task_type: string
  is_exception?: boolean
}

export interface PmsTaskBatchResult {
  ok: boolean
  action: 'start' | 'complete'
  updated_ids: number[]
  skipped: Array<{ id: number; error: string; detail: string }>
}

export interface PmsTask {
  id: number
  source_mode?: string
  idempotency_key?: string
  task_type:
    | 'turnover_clean'
    | 'pre_arrival_prep'
    | 'rush_turnover'
    | 'overdue_followup'
    | 'consumables_replenish'
    | 'maintenance_check'
    | 'custom'
    | string
  room_no?: string | null
  booking_id?: number | null
  item?: string | null
  priority: 'urgent' | 'high' | 'normal' | string
  status: 'pending' | 'dispatched' | 'in_progress' | 'completed' | 'cancelled' | string
  assignee_type?: string
  origin?: 'auto' | 'manual'
  is_exception?: boolean
  title: string
  detail?: string
  payload?: Record<string, unknown>
  payload_json?: string
  created_at?: string
  updated_at?: string
  completed_at?: string | null
}

export interface ScenarioPlanDay {
  date: string
  stayovers: number
  checkout_turnovers: number
  pre_arrivals: number
}

export interface ReplenishmentOrder {
  item: string
  label_zh?: string
  unit?: string
  stock?: number
  safety?: number
  reorder_point?: number
  par_level?: number
  replenish_qty?: number
  recommended_order_qty: number
  trigger_reason?: string
  task_id?: number | null
  task_status?: string | null
}

export interface ConsumableForecast {
  manual_base?: number[]
  issued_today?: number
  ewma_enabled?: boolean
  ewma_samples?: number
  ewma_factor?: number
  ewma_last_day?: string | null
  ewma_last_plan?: number | null
  ewma_last_issued?: number | null
  ewma_today_plan?: number | null
  ewma_today_excluded?: number | null
  ewma_min_days?: number
  ewma_alpha?: number
  ewma_suggested?: number[]
  ewma_applied?: number[]
  incoming_daily?: number[]
  incoming_qty?: number
  in_transit_qty?: number
  overdue_qty?: number
  next_eta?: string | null
  replenishment_task_id?: number | null
  pending_issue?: number
  item: string
  label_zh: string
  unit: string
  stock: number
  safety: number
  par_level?: number
  reorder_point?: number
  par_gap?: number
  projected_end_stock?: number
  below_safety?: boolean
  below_reorder?: boolean
  reorder_triggered?: boolean
  trigger_reason?: 'below_safety' | 'projected_shortage' | 'below_reorder_point' | 'ok' | string
  recommended_order_qty?: number
  day1_demand: number
  day2_demand?: number
  day3_demand?: number
  daily_demand: number[]
  base_demand: number[]
  daily_bias: number
  shortage_date: string | null
  revision: number
  demand_3d: number
  demand_horizon?: number
  replenish_qty: number
  scenario_demand?: {
    stayover: number
    checkout_turnover: number
    pre_arrival: number
  }
  status: 'ok' | 'reorder' | 'shortage'
}

export interface PmsStats {
  overdue_purchases?: number
  task_count?: number
  open_tasks_count?: number
  mode: string
  label: string
  read_only: boolean
  synced_at?: string | null
  sync_error?: string | null
  total_rooms: number
  occupied_rooms: number
  occupancy_rate: number
  total_bookings: number
  shortage_items: number
  core_status_counts?: {
    vacant_clean: number
    occupied: number
    expected_arrival: number
    expected_departure: number
  }
  dirty_rooms?: number
  maintenance_rooms?: number
  expected_arrivals_today?: number
  expected_departures_today?: number
  overdue_checkout_count?: number
  rush_room_count?: number
  exception_count?: number
}

export interface CatalogValues {
  item: string
  label_zh: string
  unit: string
  stock: number
  safety: number
  par_level: number
  reorder_point: number
  stayover: number | null
  checkout_turnover: number | null
  pre_arrival: number | null
}
export interface CatalogItemRow extends CatalogValues {
  revision: number
  active: boolean
  origin: string
}
export interface CatalogPreview {
  token: string
  changes: { action: 'create' | 'update' | 'skip'; before: CatalogValues | null; after: CatalogValues }[]
}

export interface PmsOverview {
  catalog_supported?: boolean
  catalog?: CatalogItemRow[]
  catalog_columns?: string[]
  staff_tasks_supported?: boolean
  purchases_supported?: boolean
  purchases?: PurchaseOrder[]
  business_date: string
  source_revision: string
  horizon_days?: number
  sources: { mode: string; label: string; read_only: boolean }[]
  plan: { date: string; turnovers: number; stayovers: number }[]
  scenario_plan?: ScenarioPlanDay[]
  inventory_moves: InventoryMove[]
  rooms: PmsRoom[]
  bookings: PmsBooking[]
  forecast: ConsumableForecast[]
  exceptions?: PmsException[]
  ops_rules?: PmsOpsRules
  tasks?: PmsTask[]
  replenishment_orders?: ReplenishmentOrder[]
  stats: PmsStats
}

export interface PurchaseOrder {
  id: number
  item: string
  quantity: number
  received: number
  remaining: number
  eta: string
  overdue: boolean
  revision: number
  status: 'open' | 'received' | 'cancelled'
}
export type PurchaseChange =
  | { operation: 'receive'; revision: number; quantity: number }
  | { operation: 'reschedule'; revision: number; eta: string }
  | { operation: 'cancel'; revision: number }

export type InventoryOperation = 'receive' | 'issue' | 'count' | 'settings' | 'checkout_deduct'
export interface InventoryChange {
  operation: InventoryOperation
  revision: number
  quantity?: number
  safety?: number
  daily_bias?: number
  par_level?: number
  reorder_point?: number
  ewma_enabled?: boolean
  reset_ewma?: boolean
  unlinked_receipt?: boolean
}
export interface InventoryMove {
  purchase_id?: number | null
  id: number
  ts: string
  item: string
  operation: InventoryOperation | 'catalog_create' | 'catalog_update' | 'catalog_disable' | 'catalog_restore'
  stock_before: number
  stock_after: number
  safety_before: number
  safety_after: number
  bias_before: number
  bias_after: number
  par_before?: number
  par_after?: number
  reorder_before?: number
  reorder_after?: number
}

export type ProgramItemType = 'speech' | 'head_screen' | 'expression' | 'gesture' | 'dance' | 'countdown_photo' | 'wait' | 'scene'
export type TrackTrigger = 'time' | 'speech_start' | 'speech_end' | 'motion_end'

export interface ProgramItem {
  type: ProgramItemType | string
  layers?: ProgramItem[]
  label?: string
  duration_sec?: number
  text?: string
  lang?: string
  asset_id?: string
  static_text?: string
  expression_id?: string
  gesture_id?: string
  countdown_sec?: number
  prompt_text?: string
  prompt_sec?: number
  speech_sec?: number
  motion_sec?: number
  screen_delay_sec?: number
  speech_delay_sec?: number
  motion_delay_sec?: number
  screen_trigger?: TrackTrigger
  speech_trigger?: TrackTrigger
  motion_trigger?: TrackTrigger
  screen_end?: 'cue' | 'timed'
  estimated_sec?: number
  expression_delay_sec?: number
  [key: string]: unknown
}

export interface ProgramDraft {
  name: string
  theme: string
  description: string
  items: ProgramItem[]
  is_template?: boolean
  revision?: number
}

export interface ProgramPlan extends ProgramDraft {
  duration_sec: number
  has_motion: boolean
  has_wait: boolean
}

export interface ProgramRecord extends ProgramPlan {
  program_id: string
  review_state: 'manual' | 'pending' | 'approved'
  invalid?: string
  builtin?: boolean
}

export interface ProgramLive extends ActiveTask {
  owner_id: string
  run_id?: number
  version: number
  controls: string[]
  status: string
  next_label: string
  remaining_sec: number
  countdown_left?: number
  min_obstacle_m?: number | null
  static_mode: boolean
  transitioning?: boolean
  awaiting_completion?: boolean
  last_result?: ProgramStepResult
}

export interface SchedulerStatus {
  running: boolean
  last_tick_at: string | null
  interval_sec: number
}

export interface ComposerOptions {
  scene_preset?: string
  target_duration_sec?: number
  langs?: string[]
  tone?: string
  motion_mode?: 'static' | 'gesture' | 'dance'
  include_photo?: boolean
  include_wait?: boolean
  include_clearance_notice?: boolean
  step_count?: number
}

export interface ComposerResources {
  ok: boolean
  ai_available?: boolean
  error?: string
  detail?: string
  resources: {
    gestures: Record<string, string>
    dances: Record<string, string>
    screens: Record<string, string>
    expressions: Record<string, string>
    countdown_seconds: number[]
  }
}

export interface TtsBroadcastResponse {
  ok: boolean
  error?: string
  detail?: string
  trace_id?: string
  lang?: string
  asset_id?: string
  screen_ok?: boolean | null
}

export interface ProgramSchedule {
  schedule_id: string
  program_id: string
  program_name: string
  run_at?: string
  cron_expr?: string
  next_run_at: string | null
  enabled: boolean
  last_status?: string
  last_detail?: string
  last_fired_at?: string
  revision: number
  has_wait: boolean
  has_motion?: boolean
  needs_supervision: boolean
  supervised: boolean
  fallback_static?: boolean
  busy_wait_sec?: number
  waiting_for_idle?: boolean
}

export interface ProgramStepResult {
  step_number: number
  label: string
  status: string
  elapsed_sec: number
  detail: string
  channels?: Record<string, string>
}

export interface ProgramRun {
  id: number
  ts: string
  program_id: string
  name: string
  status: string
  detail: string
  steps?: ProgramStepResult[]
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

export interface ActionResponse {
  ok: boolean
  error?: string
  detail?: string
  paused?: boolean
  returning_origin?: boolean
  route_retained?: boolean
  resume_stage?: 'preflight' | 'rejected' | 'taken_over' | 'unconfirmed' | 'changed' | 'ended'
  min_obstacle_m?: number | null
  [key: string]: unknown
}

function extractErrorMessage(status: number, raw: string): string {
  const trimmed = raw.trim()
  if (trimmed) {
    try {
      const parsed = JSON.parse(trimmed) as { detail?: unknown; error?: unknown; message?: unknown }
      const detail = parsed.detail ?? parsed.message ?? parsed.error
      if (typeof detail === 'string' && detail.trim()) return detail.trim()
      if (Array.isArray(detail) && detail.length > 0) {
        const first = detail[0] as { msg?: string }
        if (first?.msg) return first.msg
      }
    } catch {
      return `HTTP ${status}: ${trimmed.slice(0, 180)}`
    }
  }
  return `请求失败 (HTTP ${status})`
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
    const text = typeof resp.text === 'function' ? await resp.text() : ''
    throw new Error(extractErrorMessage(resp.status, text))
  }
  return (await resp.json()) as T
}

export function formatApiError(err: unknown): string {
  if (err instanceof Error && err.message) return err.message
  return String(err || '未知错误')
}

// Bound both connection and body reads. Aborting the browser cannot revoke a
// command already accepted by FastAPI. Only a fresh state read may follow it.
async function robotRequest<T>(url: string, init?: RequestInit): Promise<T> {
  const controller = new AbortController()
  const write = init?.method === 'POST'
  let timer: number | undefined
  const deadline = new Promise<never>((_, reject) => {
    timer = window.setTimeout(() => {
      reject(new Error(write ? '请求超时，后台可能仍在执行，正在核实状态' : '读取机器人状态超时'))
      controller.abort()
    }, write ? 7000 : 3500)
  })
  try {
    return await Promise.race([req<T>(url, { ...init, cache: 'no-store', signal: controller.signal }), deadline])
  } finally {
    window.clearTimeout(timer)
  }
}

// A half-open connection must not leave the operator waiting indefinitely.
// A timed-out command may already have arrived, so never retry a write here.
async function directorRequest<T>(url: string, init?: RequestInit): Promise<T> {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), init?.method === 'POST' ? 5000 : 3000)
  try {
    return await req<T>(url, { ...init, signal: controller.signal })
  } catch (err) {
    if (controller.signal.aborted) throw new Error('与导演台连接超时，请核实机器人状态')
    throw err
  } finally {
    window.clearTimeout(timeout)
  }
}

// Correlates reads within this tab. This is not an operator identity or a credential.
const dashboardPage = Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16)).join('-')

function pmsWrite<T>(path: string, revision: string, data?: unknown, method = 'POST') {
  return req<T>(`/api/pms/${path}`, {
    method, headers: { 'X-Pms-Revision': revision }, body: data ? JSON.stringify(data) : undefined
  })
}

export const api = {
  getHealth: () => robotRequest<HealthStatus>('/api/health'),
  getState: () => robotRequest<Record<string, unknown>>('/api/state', { headers: { 'X-Dashboard-Page': dashboardPage } }),
  getDashboardSummary: () => robotRequest<DashboardSummary>('/api/dashboard/summary'),
  getAlerts: (unacknowledgedOnly = false, limit = 50) =>
    robotRequest<{ count: number; unacked_count: number; alerts: AlertRecord[] }>(
      `/api/alerts?unacknowledged_only=${unacknowledgedOnly ? 'true' : 'false'}&limit=${limit}`
    ),
  ackAlert: (alertId: number) =>
    req<{ ok: boolean; alert?: AlertRecord; error?: string; detail?: string }>(
      `/api/alerts/${alertId}/ack`,
      { method: 'POST' }
    ),
  resolveAlert: (alertId: number, resolutionCode: ResolutionCode) =>
    req<{ ok: boolean; alert?: AlertRecord; error?: string; detail?: string }>(
      `/api/alerts/${alertId}/resolve`,
      {
        method: 'POST',
        body: JSON.stringify({ resolution_code: resolutionCode })
      }
    ),
  resetDemoData: () =>
    req<{ ok: boolean; seeded?: boolean; summary?: DashboardSummary }>('/api/demo/reset', {
      method: 'POST'
    }),
  getCatalog: () =>
    req<{ pois: PoiItem[]; dining?: DiningVenue[]; gestures: CatalogItem[]; dances: CatalogItem[]; head_screen: HeadScreenAsset[] }>(
      '/api/catalog'
    ),
  getLogs: (limit = 100, level?: string) =>
    req<{ count: number; logs: LogEntry[] }>(
      `/api/debug/logs?limit=${limit}${level && level !== 'ALL' ? `&level=${encodeURIComponent(level)}` : ''}`
    ),
  setMotionPause: (paused: boolean, reason = '', motion_revision?: string) =>
    robotRequest<ActionResponse>('/api/robot/motion-pause', {
      method: 'POST',
      body: JSON.stringify({ paused, reason, motion_revision })
    }),
  setVoiceMute: (muted: boolean) =>
    req<{ ok: boolean; proactive_muted: boolean }>('/api/voice/mute', {
      method: 'POST',
      body: JSON.stringify({ muted })
    }),
  estop: (reason = '看板顶栏紧急急停') =>
    robotRequest<{ ok: boolean; reason?: string; error?: string; detail?: string }>('/api/robot/estop', {
      method: 'POST',
      body: JSON.stringify({ reason })
    }),
  unlock: (motion_revision: string, reason = '看板解除急停') =>
    robotRequest<ActionResponse>('/api/robot/unlock', {
      method: 'POST',
      body: JSON.stringify({ reason, motion_revision })
    }),
  gotoPoi: (poi_id: string, motion_revision: string, lang = 'zh') =>
    robotRequest<ActionResponse>('/api/robot/goto', {
      method: 'POST',
      body: JSON.stringify({ poi_id, lang, motion_revision })
    }),
  gotoDining: (dining_id: string, motion_revision: string, lang = 'zh') =>
    robotRequest<ActionResponse>('/api/robot/goto-dining', {
      method: 'POST',
      body: JSON.stringify({ dining_id, lang, motion_revision })
    }),
  cancelNav: (owner_id: string, return_origin: boolean, motion_revision: string, hold_id?: string | null, lang = 'zh') =>
    robotRequest<ActionResponse>('/api/robot/cancel', {
      method: 'POST',
      body: JSON.stringify({ return_origin, lang, owner_id, motion_revision, hold_id: hold_id || undefined })
    }),
  pauseNav: (owner_id: string, hold_id?: string | null) =>
    robotRequest<ActionResponse>('/api/robot/nav/pause', {
      method: 'POST',
      body: JSON.stringify({ owner_id, hold_id: hold_id || undefined })
    }),
  resumeNav: (hold_id: string, motion_revision: string) =>
    robotRequest<ActionResponse>('/api/robot/nav/resume', {
      method: 'POST',
      body: JSON.stringify({ hold_id, motion_revision })
    }),
  performAction: (gesture_id: string, lang = 'zh', supervised = false) =>
    req<ActionResponse>('/api/robot/action', {
      method: 'POST',
      body: JSON.stringify({ gesture_id, lang, supervised })
    }),
  broadcastTts: (body: { text: string; lang: string; asset_id?: string }) =>
    req<TtsBroadcastResponse>('/api/robot/tts', {
      method: 'POST',
      body: JSON.stringify(body)
    }),
  stopTts: () =>
    req<{ ok: boolean; stopped?: boolean; trace_id?: string; error?: string; detail?: string }>('/api/robot/tts/stop', {
      method: 'POST'
    }),
  playHeadScreen: (asset_id: string, repeat?: number) =>
    req<{ ok: boolean; asset_id?: string; error?: string; detail?: string }>('/api/head-screen/play', {
      method: 'POST',
      body: JSON.stringify({ asset_id, ...(repeat !== undefined ? { repeat } : {}) })
    }),
  getHeadScreenAssets: () => req<{ assets: HeadScreenAsset[]; last_asset_id: string }>('/api/head-screen/assets'),
  getWhitelist: () => req<{ guest_floors: string[]; staff_floors: string[] }>('/api/whitelist/floors'),
  updateWhitelist: (guest_floors: string[], staff_floors: string[]) =>
    req<{ ok: boolean; guest_floors: string[]; staff_floors: string[]; error?: string; detail?: string }>(
      '/api/whitelist/floors',
      {
        method: 'PUT',
        body: JSON.stringify({ guest_floors, staff_floors })
      }
    ),
  checkFloor: (role: string, floor: string) =>
    req<{ ok: boolean; error?: string; detail?: string; allowed: string[] }>('/api/robot/floor-check', {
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
  getPrograms: () => req<{ programs: ProgramRecord[]; templates?: ProgramRecord[]; ai_available?: boolean }>('/api/programs'),
  getRehearsalTemplates: (signal: AbortSignal) =>
    req<{ templates: ProgramRecord[] }>('/api/programs/templates', { signal }),
  getComposerResources: () => req<ComposerResources>('/api/programs/composer/resources'),
  generateProgram: (brief: string, options?: ComposerOptions) =>
    req<{ ok: boolean; program: ProgramRecord }>('/api/programs/generate', {
      method: 'POST',
      body: JSON.stringify(options ? { brief, options } : { brief })
    }),
  refineProgram: (body: { program_id: string; revision: number; instruction: string; motion_mode?: string }) =>
    req<{ ok: boolean; program: ProgramRecord }>('/api/programs/refine', {
      method: 'POST',
      body: JSON.stringify(body)
    }),
  reviewProgram: (program: ProgramRecord) =>
    req<{ ok: boolean; program?: ProgramRecord; preview_id?: string; static_items?: ProgramItem[]; detail?: string }>(
      `/api/programs/${encodeURIComponent(program.program_id)}/review`, {
        method: 'POST', body: JSON.stringify({ revision: program.revision })
      }),
  approveProgram: (program: ProgramRecord, preview_id: string) =>
    req<{ ok: boolean; program?: ProgramRecord; detail?: string }>(
      `/api/programs/${encodeURIComponent(program.program_id)}/approve`, {
        method: 'POST', body: JSON.stringify({ revision: program.revision, preview_id, confirmed: true })
      }),
  previewProgram: (body: ProgramDraft) =>
    req<{ ok: boolean; program: ProgramPlan }>('/api/programs/preview', { method: 'POST', body: JSON.stringify(body) }),
  createProgram: (body: ProgramDraft) =>
    req<{ ok: boolean; program: ProgramRecord }>('/api/programs', {
      method: 'POST',
      body: JSON.stringify(body)
    }),
  updateProgram: (
    program_id: string,
    body: ProgramDraft
  ) =>
    req<{ ok: boolean; program: ProgramRecord }>(`/api/programs/${encodeURIComponent(program_id)}`, {
      method: 'PUT',
      body: JSON.stringify(body)
    }),
  deleteProgram: (program_id: string, revision?: number) =>
    req<{ ok: boolean; program_id?: string; error?: string; detail?: string }>(
      `/api/programs/${encodeURIComponent(program_id)}${revision ? `?revision=${revision}` : ''}`,
      { method: 'DELETE' }
    ),
  startProgram: (program_id: string, revision?: number, supervised = false, static_mode = false) =>
    req<ActionResponse>(`/api/programs/${encodeURIComponent(program_id)}/start`, {
      method: 'POST', body: JSON.stringify({ revision, supervised, static_mode })
    }),
  stopProgram: (owner_id?: string) =>
    directorRequest<{ ok: boolean; stopped?: boolean; error?: string; detail?: string }>('/api/programs/stop', {
      method: 'POST', body: JSON.stringify({ owner_id })
    }),
  getProgramLive: () => directorRequest<{ active: ProgramLive | null }>('/api/programs/live'),
  controlProgram: (action: string, live: ProgramLive) =>
    directorRequest<ActionResponse>('/api/programs/control', {
      method: 'POST', body: JSON.stringify({ action, owner_id: live.owner_id, version: live.version })
    }),
  getSchedules: () => req<{ schedules: ProgramSchedule[]; scheduler?: SchedulerStatus }>('/api/programs/schedules'),
  scheduleProgram: (body: {
    program_id: string
    revision?: number
    run_at?: string
    cron_expr?: string
    fallback_static?: boolean
    busy_wait_sec?: number
  }) =>
    req<{ ok: boolean; schedule: ProgramSchedule }>('/api/programs/schedules', {
      method: 'POST', body: JSON.stringify(body)
    }),
  updateSchedule: (
    id: string,
    patch: { enabled?: boolean; fallback_static?: boolean; busy_wait_sec?: number }
  ) =>
    req<{ ok: boolean; schedule: ProgramSchedule }>(`/api/programs/schedules/${encodeURIComponent(id)}`, {
      method: 'PATCH', body: JSON.stringify(patch)
    }),
  deleteSchedule: (id: string) =>
    req<ActionResponse>(`/api/programs/schedules/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  superviseSchedule: (row: ProgramSchedule) =>
    req<ActionResponse>(`/api/programs/schedules/${encodeURIComponent(row.schedule_id)}/supervise`, {
      method: 'POST', body: JSON.stringify({ next_run_at: row.next_run_at, revision: row.revision })
    }),
  getProgramRuns: () => req<{ runs: ProgramRun[] }>('/api/programs/runs'),
  getCheckinSessions: () => req<{ sessions: CheckinSession[] }>('/api/checkin/sessions'),
  startCheckin: (guest_label: string, lang = 'zh') =>
    req<{ ok: boolean; session?: CheckinSession; prompt?: string; error?: string; detail?: string }>(
      '/api/checkin/sessions',
      {
        method: 'POST',
        body: JSON.stringify({ guest_label, lang })
      }
    ),
  stepCheckin: (session_id: string) =>
    req<{ ok: boolean; session?: CheckinSession; prompt?: string; error?: string; detail?: string }>(
      `/api/checkin/sessions/${encodeURIComponent(session_id)}/step`,
      { method: 'POST' }
    ),
  handoffCheckin: (session_id: string, reason = '前台协助处理') =>
    req<{ ok: boolean; session?: CheckinSession; error?: string; detail?: string }>(
      `/api/checkin/sessions/${encodeURIComponent(session_id)}/handoff`,
      { method: 'POST', body: JSON.stringify({ reason }) }
    ),
  cancelCheckin: (session_id: string) =>
    req<{ ok: boolean; session?: CheckinSession; error?: string; detail?: string }>(
      `/api/checkin/sessions/${encodeURIComponent(session_id)}/cancel`,
      { method: 'POST' }
    ),
  getPmsOverview: (horizonDays?: number) =>
    req<PmsOverview>(
      horizonDays
        ? `/api/pms/overview?horizon_days=${encodeURIComponent(String(horizonDays))}`
        : '/api/pms/overview',
      { cache: 'no-store' }
    ),
  getPmsRules: () => req<{ source_revision: string; rules: PmsOpsRules }>('/api/pms/rules', { cache: 'no-store' }),
  updatePmsRules: (rules: PmsOpsRules, revision: string) =>
    pmsWrite<{ ok: boolean; rules: PmsOpsRules }>('rules', revision, { rules }, 'PUT'),
  getPmsTasks: (
    status: 'open' | 'all' | 'done' = 'all',
    offset = 0,
    limit = 50,
    filters?: { priority?: string; assignee_type?: string; task_type?: string; origin?: string; q?: string }
  ) => {
    const params = new URLSearchParams({ status, offset: String(offset), limit: String(limit) })
    if (filters?.priority) params.set('priority', filters.priority)
    if (filters?.assignee_type) params.set('assignee_type', filters.assignee_type)
    if (filters?.task_type) params.set('task_type', filters.task_type)
    if (filters?.origin) params.set('origin', filters.origin)
    if (filters?.q?.trim()) params.set('q', filters.q.trim())
    return req<{ count: number; total?: number; tasks: PmsTask[]; source_revision: string }>(
      `/api/pms/tasks?${params.toString()}`,
      { cache: 'no-store' }
    )
  },
  createPmsTask: (body: PmsTaskCreatePayload, revision: string) =>
    pmsWrite<{ ok: boolean; task: PmsTask }>('tasks', revision, body),
  batchPmsTasks: (body: { task_ids: number[]; action: 'start' | 'complete'; complete_cleaning?: boolean }, revision: string) =>
    pmsWrite<PmsTaskBatchResult>('tasks/batch', revision, body),
  startPmsTask: (taskId: number, revision: string) =>
    pmsWrite<{ ok: boolean; task: PmsTask }>(`tasks/${taskId}/start`, revision, {}),
  completePmsTask: (taskId: number, revision: string, completeCleaning = false) =>
    pmsWrite<{ ok: boolean; task?: PmsTask }>(`tasks/${taskId}/complete`, revision, {
      complete_cleaning: completeCleaning
    }),
  changeInventory: (item: string, change: InventoryChange, revision: string) =>
    pmsWrite<{ ok: boolean }>(`inventory/${encodeURIComponent(item)}`, revision, change),
  previewCatalog: (content: string, create_only: boolean, revision: string) =>
    pmsWrite<CatalogPreview>('catalog/import', revision, { content, create_only }),
  applyCatalog: (content: string, create_only: boolean, token: string, revision: string) =>
    pmsWrite<{ applied: number }>('catalog/import', revision, { content, create_only, token }),
  setCatalogActive: (item: CatalogItemRow, active: boolean, revision: string) =>
    pmsWrite<{ active: boolean }>(`catalog/${encodeURIComponent(item.item)}/active`, revision, { active, revision: item.revision }),
  createPurchase: (body: { item: string; quantity: number; eta: string; revision: number }, sourceRevision: string) =>
    pmsWrite<{ ok: boolean; purchase: PurchaseOrder }>('purchases', sourceRevision, body),
  updatePurchase: (id: number, body: PurchaseChange, sourceRevision: string) =>
    pmsWrite<{ ok: boolean; purchase: PurchaseOrder }>(`purchases/${id}`, sourceRevision, body),
  updateRoomStatus: (room: string, status: string, revision: string) =>
    pmsWrite<{ ok: boolean; room: PmsRoom }>(`rooms/${encodeURIComponent(room)}`, revision, { status }, 'PATCH'),
  createBooking: (body: { booking_ref: string; guest_label: string; room_no: string; check_in: string; check_out: string; guest_count?: number }, revision: string) =>
    pmsWrite<{ ok: boolean; booking: PmsBooking }>('bookings', revision, body),
  bookingAction: (id: number, action: 'checkin' | 'checkout' | 'cancel', revision: string) =>
    pmsWrite<{ ok: boolean; detail?: string; error?: string; room?: PmsRoom }>(`bookings/${id}/${action}`, revision)
}
