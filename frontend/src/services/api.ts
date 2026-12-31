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
  hardware_estop?: boolean | null
  estop_latched?: boolean
  motion_stop_unconfirmed?: boolean
  motion_lock_reason?: string | null
  action_receipt?: { cmd_id: string; status: string }
  is_dancing?: boolean
  motion_running?: boolean
  motion_paused?: boolean
  stationary?: boolean
  motion_free?: boolean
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

export interface MotionSafety {
  ok: boolean
  code: string | null
  detail: string
  battery_min_pct: number | null
  battery_threshold_pct: number
}

export interface CheckinPreemption {
  confirm_preempt: true
  owner_id: string
  motion_revision: string
}

export type GuidanceReceipt = 'pending' | 'awaiting' | 'running' | 'completed' | 'interrupted' | 'failed'
  | 'disabled' | 'clearance_blocked' | 'clearance_unknown' | 'skipped' | 'timeout' | 'unconfirmed'
export interface LiftGuidance {
  destination: string
  lang: 'zh' | 'en' | 'ja' | 'ko'
  auto_return: boolean
  arrived: boolean
  speech: GuidanceReceipt
  gesture: GuidanceReceipt
  name?: string
  floor?: number
  prompt?: string
}

export interface ActiveTask {
  session_id?: string
  checkin_version?: number
  privacy_hold?: boolean
  step?: string
  started_at?: string
  kind?: string
  owner_id?: string
  phase?: string
  hold_id?: string | null
  pause_reason?: string | null
  paused_returning?: boolean
  auto_return?: boolean
  resume_authority?: 'voice' | 'dashboard' | 'staff_takeover' | 'expired' | 'none' | null
  voice_remaining_sec?: number
  ending_route?: boolean
  tour_index?: number
  total_stops?: number
  priority?: number
  task_id?: string | number
  poi_id?: string
  target_poi?: string
  custom_label?: string
  target_x?: number
  target_y?: number
  target_yaw?: number
  map_id?: string | null
  waypoint_id?: string | null
  arrival_task?: WaypointReceipt | null
  dining_id?: string | null
  dining_name?: string
  dining_floor?: number
  lift_guidance?: LiftGuidance | null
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
  advance_qty?: number
  after_advance_qty?: number | null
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
  checkin_linked?: boolean
  checkin_task_id?: number | null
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
  voice_triggers?: string[]
  guide_targets?: string[]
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
  arrival_clearance_m?: number
  kind?: string
  duration_sec?: number
  clearance_m: number
  program_only?: boolean
  package?: boolean
}

export interface RobotResource {
  key: string
  name: string
  kind: 'dance' | 'skill' | 'offring_work' | 'action' | 'motion' | 'emoticon' | 'audio'
  status: 'mapped' | 'approved' | 'pending' | 'listed'
  source: 'firmware' | 'native' | 'default' | 'custom' | 'linkcraft' | 'linksoul' | 'unknown'
  seconds: number | null
  aliases: string[]
  resource_id?: number
  tracks?: Record<string, number>
  whole_body?: boolean
  interruptible?: boolean
  style?: string
  change?: 'added' | 'updated' | null
  simulation?: boolean
  package?: {
    check: 'verified' | 'missing' | 'invalid' | 'mismatch' | 'unsupported' | 'reader_unavailable'
    player: boolean
    feedback: boolean
    motion_ms?: number
    audio_ms?: number
    audio_start_ms?: number
    dof?: number
  }
}

export interface RobotLibrary {
  items: RobotResource[]
  current: boolean
  mock: boolean
  revision: string
  missing: string[]
  synced_at: string | null
  error: string
  added?: number
  removed?: number
  changed?: number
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
    | 'checkin_help'
    | 'custom'
    | string
  room_no?: string | null
  booking_id?: number | null
  item?: string | null
  priority: 'urgent' | 'high' | 'normal' | string
  status: 'pending' | 'dispatched' | 'in_progress' | 'completed' | 'cancelled' | string
  assignee_type?: string
  origin?: 'auto' | 'manual' | 'checkin'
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
  advance_plan?: ConsumableForecast['advance_plan']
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
  projected_daily_stock?: number[]
  minimum_stock?: number
  stockout_date?: string | null
  advance_plan?: {
    advance_qty: number
    order_qty: number
    moves: { from_date: string; to_date: string; quantity: number }[]
    incoming_daily: number[]
    projected_daily_stock: number[]
  } | null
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

export interface InventoryHistory {
  simulation?: boolean
  item: string
  source_revision: string
  revision: number
  days: number
  daily: {
    day: string
    occupied?: number
    stock: number | null
    safety: number | null
    received: number
    issued: number
    turnover: number
    adjustment: number
    moves: number
  }[]
}

export interface ForecastValidation {
  simulation?: boolean
  item: string
  source_revision: string
  example: boolean
  days: number
  start: string
  end: string
  matched_days: number
  all_baseline: { days: number; wape: number | null; mae: number | null }
  baseline: { wape: number | null; mae: number | null }
  calibrated: { wape: number | null; mae: number | null }
  daily: {
    day: string
    baseline: number | null
    calibrated: number | null
    issued: number | null
    status: 'ready' | 'warming' | 'disabled' | 'no_snapshot' | 'unrecorded' | 'unsealed' | 'excluded'
  }[]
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
  simulation_supported?: boolean
  simulation?: { days: number; start: string; end: string; occupied: number }
  task_horizon_days?: number
  validation_supported?: boolean
  inventory_history_supported?: boolean
  validation_example?: boolean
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

export type InventoryOperation = 'receive' | 'issue' | 'count' | 'settings' | 'checkout_deduct' | 'night_audit'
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
  wait_mode?: 'required' | 'optional'
  wait_role?: 'stage' | 'host' | 'photo' | 'safety'
  handoff_role?: 'host'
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
  motion_label?: string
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
  static_duration_sec?: number
  fallback_duration_sec?: number
  static_items?: ProgramItem[]
  diagnostics?: { step_number: number; code: string; message: string }[]
  has_motion: boolean
  has_wait: boolean
}

export interface ProgramRecord extends ProgramPlan {
  program_id: string
  review_state: 'manual' | 'pending' | 'approved'
  invalid?: string
  builtin?: boolean
  archived?: boolean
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
  current_line?: string
  next_line?: string
  step_remaining_sec?: number
  wait_elapsed_sec?: number
  wait_mode?: ProgramItem['wait_mode']
  wait_role?: ProgramItem['wait_role']
  photo_next?: boolean
  mock?: boolean
  handoff?: { step_number: number; label: string; in_sec: number }
}

export type ProgramCues = Pick<ProgramLive, 'name' | 'status' | 'step_number' | 'total_steps' | 'step_label' |
  'step_type' | 'next_label' | 'current_line' | 'next_line' | 'remaining_sec' | 'step_remaining_sec' |
  'wait_elapsed_sec' | 'wait_mode' | 'wait_role' | 'static_mode' | 'photo_next' | 'mock' | 'handoff' |
  'transitioning' | 'countdown_left'>

export interface ProgramPreflight {
  ok: boolean
  detail?: string
  ready: boolean
  mock: boolean
  static_mode: boolean
  revision: number
  needs_supervision: boolean
  checks: { key: string; title: string; ok: boolean; required: boolean; detail: string }[]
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
  buffer_sec?: number
  reserved_sec?: number
  waiting_for_idle?: boolean
}

export interface ProgramStepResult {
  step_number: number
  label: string
  status: string
  elapsed_sec: number
  detail: string
  channels?: Record<string, string>
  step_type?: string
  planned_sec?: number
  run_elapsed_sec?: number
  run_total_sec?: number
  mock?: boolean
  delta_sec?: number | null
  static_mode?: boolean
  revision?: number
  wait_mode?: ProgramItem['wait_mode']
  wait_role?: ProgramItem['wait_role']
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

export type CheckinMode = 'quick' | 'assisted'
export interface CheckinSettings {
  default_mode: CheckinMode
  quick_sec: number
  assisted_sec: number
  revision: number
}

export interface CheckinAttention {
  alert_id: number
  task_id: number | null
  lang: string
  help_label: string
  requested_at: string
}

export interface CheckinSession {
  mode?: CheckinMode
  quiet_hold?: boolean
  return_on_end?: boolean
  idle_sec?: number
  remaining_sec?: number | null
  version: number
  task_id?: number | null
  task_status?: PmsTask['status'] | null
  alert_id?: number | null
  privacy_hold?: boolean
  stop_unconfirmed?: boolean
  prompt?: string
  prompt_unconfirmed?: boolean
  help_label?: string
  session_id: string
  guest_label: string
  lang: string
  step: string
  status: string
  retries: number
  updated_at: string
}

export interface CheckinResponse {
  ok: boolean
  session?: CheckinSession
  prompt?: string
  spoken?: boolean
  error?: string
  detail?: string
}

export interface ActionResponse {
  ok: boolean
  error?: string
  detail?: string
  paused?: boolean
  returning_origin?: boolean
  stopped?: boolean
  stop_unconfirmed?: boolean
  return_error?: string
  route_retained?: boolean
  resume_stage?: 'preflight' | 'rejected' | 'taken_over' | 'unconfirmed' | 'changed' | 'ended'
  min_obstacle_m?: number | null
  [key: string]: unknown
}

export interface MapPoint {
  x: number
  y: number
}

export interface MapChoice {
  map_id: string
  map_name: string
  source: string
  active: boolean
  available: boolean
}

export interface MapSelection {
  map_id: string
  map_revision: string
}

export interface WaypointArrival {
  speech: string
  lang: 'zh' | 'en' | 'ja' | 'ko'
  expression: string
  gesture: string
}

export interface WaypointReceipt {
  speech: GuidanceReceipt
  expression: 'pending' | 'shown' | 'deferred' | 'disabled' | 'interrupted' | 'failed' | 'unconfirmed'
  gesture: GuidanceReceipt
  map_id?: string
  waypoint_id?: string | null
  observed_at?: string
}

export interface MapWaypointInput extends MapPoint {
  name: string
  yaw: number
  note: string
  enabled: boolean
  arrival?: WaypointArrival | null
}

export interface MapWaypoint {
  id: string
  map_id: string
  source: 'builtin' | 'custom'
  poi_id: string
  native_id?: number | null
  name: string
  x: number
  y: number
  yaw: number
  category: string
  note: string
  enabled: boolean
  overridden: boolean
  arrival?: WaypointArrival | null
}

export interface MapZone {
  id: string
  map_id: string
  source: 'builtin' | 'custom'
  native_id?: number | null
  name: string
  zone_type: 'wall' | 'forbidden'
  points: MapPoint[]
  enabled: boolean
  overridden: boolean
}

export interface MapWorkspace extends MapSelection {
  ok: boolean
  active_map_id: string | null
  hotel_catalog_available?: boolean
  welcome_origin_available?: boolean
  controller_unconfirmed?: boolean
  topology_confirmed?: boolean
  disabled_pois?: string[]
  map_name: string
  source: 'live_hdu' | 'backup_bundle' | 'fallback' | string
  image_url: string
  width: number
  height: number
  resolution: number
  origin: [number, number, number]
  content_bounds: { min_u: number; min_v: number; max_u: number; max_v: number }
  safety_margin_m: number
  waypoints: MapWaypoint[]
  zones: MapZone[]
  has_overrides: boolean
  capabilities?: {
    editable: boolean
    controller_wall_sync: boolean
    pose_navigation: boolean
    waypoint_live_effect: boolean
    virtual_wall_v2_intercept: boolean
    topology_export: boolean
  }
}

export interface MapCheckResult {
  map_id?: string
  map_revision?: string
  allowed: boolean
  code: string
  reason: string
  x: number
  y: number
  yaw?: number
  zone_id?: string
  distance_m?: number | null
  preview_path?: MapPoint[]
}

export interface GotoPosePayload extends MapSelection {
  x: number
  y: number
  yaw: number
  label?: string
  waypoint_id?: string
  hold_id?: string
  auto_return?: boolean
  lang?: string
  motion_revision: string
}

export function mapSelection(ws: MapSelection): MapSelection {
  return { map_id: ws.map_id, map_revision: ws.map_revision }
}

function editQuery(ws: MapSelection) {
  return `?${new URLSearchParams({ map_id: ws.map_id, revision: ws.map_revision })}`
}

export type FloorScenario = 'guest_floor' | 'staff_authorized' | 'unauthorized' | 'lift_timeout'
  | 'guest_stop' | 'unknown_stop' | 'door_denied' | 'door_timeout'
export type FloorPolicy = 'allow' | 'guide' | 'no_stop' | 'authorized' | 'deny'
export interface FloorCheckStep {
  stage: 'policy' | 'access' | 'lift' | 'board' | 'arrival' | 'door'
  status: 'passed' | 'blocked' | 'timeout' | 'skipped' | 'info'
  detail: string
}
export interface FloorZone {
  key: 'lobby' | 'meeting' | 'dining' | 'rooms' | 'staff'
  name: string
  floors: string
  policy: FloorPolicy
}
export interface FloorRecord {
  id: number
  ts: string
  scenario: FloorScenario | 'manual'
  role: 'guest' | 'staff'
  floor: string | null
  authorized: boolean
  zone: string
  policy: FloorPolicy
  decision: 'allowed' | 'blocked' | 'guide' | 'handoff'
  reason: string
  steps?: FloorCheckStep[]
  simulated: true
  hardware_commands: 0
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
async function robotRequest<T>(url: string, init?: RequestInit, readTimeoutMs = 3500): Promise<T> {
  const controller = new AbortController()
  const write = !!init?.method && init.method !== 'GET'
  let timer: number | undefined
  const deadline = new Promise<never>((_, reject) => {
    timer = window.setTimeout(() => {
      reject(new Error(write ? '请求超时，后台可能仍在执行，正在核实状态' : '读取机器人状态超时'))
      controller.abort()
    }, write ? 7000 : readTimeoutMs)
  })
  try {
    return await Promise.race([req<T>(url, { ...init, cache: 'no-store', signal: controller.signal }), deadline])
  } finally {
    window.clearTimeout(timer)
  }
}

// A half-open connection must not leave the operator waiting indefinitely.
// A timed-out command may already have arrived, so never retry a write here.
async function directorRequest<T>(url: string, init?: RequestInit, timeoutMs?: number): Promise<T> {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), timeoutMs ?? (init?.method === 'POST' ? 5000 : 3000))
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
  getState: (readId: number) => robotRequest<Record<string, unknown>>('/api/state', {
    headers: { 'X-Dashboard-Page': dashboardPage, 'X-Dashboard-Read': String(readId) }
  }),
  getDashboardSummary: () => robotRequest<DashboardSummary>('/api/dashboard/summary'),
  getAlerts: (unacknowledgedOnly = false, limit = 50) =>
    robotRequest<{ count: number; unacked_count: number; alerts: AlertRecord[] }>(
      `/api/alerts?unacknowledged_only=${unacknowledgedOnly ? 'true' : 'false'}&limit=${limit}`
    ),
  ackAlert: (alertId: number) =>
    robotRequest<{ ok: boolean; alert?: AlertRecord; error?: string; detail?: string }>(
      `/api/alerts/${alertId}/ack`,
      { method: 'POST' }
    ),
  resolveAlert: (alertId: number, resolutionCode: ResolutionCode) =>
    robotRequest<{ ok: boolean; alert?: AlertRecord; error?: string; detail?: string }>(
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
    robotRequest<{ pois: PoiItem[]; dining?: DiningVenue[]; gestures: CatalogItem[]; dances: CatalogItem[]; program_only?: CatalogItem[]; head_screen: HeadScreenAsset[] }>(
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
  estop: (reason = '看板顶栏软件急停') =>
    robotRequest<{ ok: boolean; reason?: string; error?: string; detail?: string }>('/api/robot/estop', {
      method: 'POST',
      body: JSON.stringify({ reason })
    }),
  unlock: (motion_revision: string, reason = '看板解除急停') =>
    robotRequest<ActionResponse>('/api/robot/unlock', {
      method: 'POST',
      body: JSON.stringify({ reason, motion_revision })
    }),
  gotoPoi: (poi_id: string, motion_revision: string, lang = 'zh', route?: Partial<MapSelection> & { hold_id?: string }) =>
    robotRequest<ActionResponse>('/api/robot/goto', {
      method: 'POST',
      body: JSON.stringify({ poi_id, lang, motion_revision, ...route })
    }),
  gotoDining: (dining_id: string, motion_revision: string, lang = 'zh', route?: Partial<MapSelection> & { hold_id?: string }) =>
    robotRequest<ActionResponse>('/api/robot/goto-dining', {
      method: 'POST',
      body: JSON.stringify({ dining_id, lang, motion_revision, ...route })
    }),
  gotoPose: (payload: GotoPosePayload) =>
    robotRequest<ActionResponse>('/api/robot/goto-pose', {
      method: 'POST',
      body: JSON.stringify({ lang: 'zh', ...payload })
    }),
  // The first read can include a compressed floor plan and grid construction.
  // This budget applies to map reads only, never motion or live state checks.
  getRobotMaps: () => robotRequest<{ ok: boolean; active_map_id: string | null; maps: MapChoice[]; notice?: string }>(
    '/api/map/list', undefined, 10000),
  getMapWorkspace: (mapId?: string) =>
    robotRequest<MapWorkspace>(mapId ? `/api/map/workspace?map_id=${encodeURIComponent(mapId)}` : '/api/map/workspace',
      undefined, 20000),
  checkMapPoint: (x: number, y: number, ws: MapSelection, yaw?: number) =>
    req<MapCheckResult>('/api/map/check-point', {
      method: 'POST',
      body: JSON.stringify({ x, y, yaw, ...mapSelection(ws) })
    }),
  createMapWaypoint: (body: MapWaypointInput, ws: MapSelection) =>
    req<{ ok: boolean; waypoint: MapWaypoint; workspace: MapWorkspace }>(`/api/map/waypoints${editQuery(ws)}`, {
      method: 'POST',
      body: JSON.stringify(body)
    }),
  updateMapWaypoint: (id: string, body: Partial<MapWaypointInput>, ws: MapSelection) =>
    req<{ ok: boolean; waypoint: MapWaypoint; workspace: MapWorkspace }>(`/api/map/waypoints/${encodeURIComponent(id)}${editQuery(ws)}`, {
      method: 'PUT',
      body: JSON.stringify(body)
    }),
  deleteMapWaypoint: (id: string, ws: MapSelection) =>
    req<{ ok: boolean; workspace: MapWorkspace }>(`/api/map/waypoints/${encodeURIComponent(id)}${editQuery(ws)}`, {
      method: 'DELETE'
    }),
  createMapZone: (body: { name: string; zone_type: 'wall' | 'forbidden'; points: MapPoint[]; enabled?: boolean }, ws: MapSelection) =>
    req<{ ok: boolean; zone: MapZone; workspace: MapWorkspace }>(`/api/map/zones${editQuery(ws)}`, {
      method: 'POST',
      body: JSON.stringify(body)
    }),
  updateMapZone: (id: string, body: { name?: string; zone_type?: 'wall' | 'forbidden'; points?: MapPoint[]; enabled?: boolean }, ws: MapSelection) =>
    req<{ ok: boolean; zone: MapZone; workspace: MapWorkspace }>(`/api/map/zones/${encodeURIComponent(id)}${editQuery(ws)}`, {
      method: 'PUT',
      body: JSON.stringify(body)
    }),
  deleteMapZone: (id: string, ws: MapSelection) =>
    req<{ ok: boolean; workspace: MapWorkspace }>(`/api/map/zones/${encodeURIComponent(id)}${editQuery(ws)}`, {
      method: 'DELETE'
    }),
  resetMapWorkspace: (ws: MapSelection) =>
    req<MapWorkspace>(`/api/map/reset${editQuery(ws)}`, { method: 'POST' }),
  exportMapTopology: (ws: MapSelection) =>
    req<{ map_id: string; map_name: string; source: string; topology_info: unknown[] }>(`/api/map/export-topology${editQuery(ws)}`),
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
    robotRequest<ActionResponse>('/api/robot/action', {
      method: 'POST',
      body: JSON.stringify({ gesture_id, lang, supervised })
    }),
  getActionReceipt: (cmd: string) => robotRequest<ActionResponse>(
    `/api/robot/action/status?cmd_id=${encodeURIComponent(cmd)}`),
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
  getWhitelist: () =>
    robotRequest<{ guest_floors: string[]; staff_floors: string[]; zones: FloorZone[] }>('/api/whitelist/floors'),
  updateWhitelist: (guest_floors: string[], staff_floors: string[]) =>
    robotRequest<{ ok: boolean; guest_floors: string[]; staff_floors: string[]; error?: string; detail?: string }>(
      '/api/whitelist/floors',
      {
        method: 'PUT',
        body: JSON.stringify({ guest_floors, staff_floors })
      }
    ),
  checkFloor: (role: string, floor: string) =>
    robotRequest<{ ok: boolean; error?: string; detail?: string; allowed: string[]; record: FloorRecord }>('/api/robot/floor-check', {
      method: 'POST',
      body: JSON.stringify({ role, floor })
    }),
  simulateFloor: (scenario: FloorScenario) =>
    robotRequest<FloorRecord>('/api/floor-access/simulate', { method: 'POST', body: JSON.stringify({ scenario }) }),
  getFloorRecords: () => robotRequest<{ records: FloorRecord[] }>('/api/floor-access/records'),
  testDialogue: (text: string, session_id = 'web-debug') =>
    req<DialogueTurnResult>('/api/dialogue/test', {
      method: 'POST',
      body: JSON.stringify({ text, session_id })
    }),
  getDialogueTurns: (limit = 40) =>
    req<{ count: number; turns: Array<Record<string, unknown>> }>(`/api/dialogue/turns?limit=${limit}`),
  getRobotLibrary: () => robotRequest<RobotLibrary>('/api/programs/resources'),
  syncRobotLibrary: () => directorRequest<RobotLibrary>('/api/programs/resources/sync', { method: 'POST' }, 16000),
  reviewRobotResource: (body: { key: string; revision: string; approve: boolean; compatible: boolean; supervised_test: boolean }) =>
    robotRequest<RobotLibrary>('/api/programs/resources/review', { method: 'POST', body: JSON.stringify(body) }),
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
  archiveProgram: (program_id: string, archived: boolean, revision?: number) =>
    req<{ ok: boolean; program?: ProgramRecord; error?: string; detail?: string }>(
      `/api/programs/${encodeURIComponent(program_id)}/archive`,
      { method: 'POST', body: JSON.stringify({ archived, revision }) }
    ),
  restoreDefaultPrograms: () =>
    req<{ ok: boolean; restored: number; programs: ProgramRecord[] }>('/api/programs/restore-defaults', {
      method: 'POST'
    }),
  startProgram: (program_id: string, revision?: number, supervised = false, static_mode = false) =>
    directorRequest<ActionResponse>(`/api/programs/${encodeURIComponent(program_id)}/start`, {
      method: 'POST', body: JSON.stringify({ revision, supervised, static_mode })
    }),
  stopProgram: (owner_id?: string) =>
    directorRequest<{ ok: boolean; stopped?: boolean; error?: string; detail?: string }>('/api/programs/stop', {
      method: 'POST', body: JSON.stringify({ owner_id })
    }),
  getProgramLive: () => directorRequest<{ active: ProgramLive | null }>('/api/programs/live'),
  getProgramCues: () => directorRequest<{ active: ProgramCues | null }>('/api/programs/cues'),
  getProgramPreflight: (program: ProgramRecord, staticMode: boolean) =>
    directorRequest<ProgramPreflight>(`/api/programs/${encodeURIComponent(program.program_id)}/preflight?revision=${program.revision}&static_mode=${staticMode}`, undefined, 10000),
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
    buffer_sec?: number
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
  getCheckinSessions: () => robotRequest<{ sessions: CheckinSession[]; settings?: CheckinSettings }>('/api/checkin/sessions'),
  saveCheckinSettings: (settings: CheckinSettings) =>
    robotRequest<{ ok: boolean; settings: CheckinSettings; detail?: string }>('/api/checkin/settings', {
      method: 'PUT', body: JSON.stringify(settings)
    }),
  startCheckin: (guest_label: string, lang = 'zh', preemption?: CheckinPreemption, mode?: CheckinMode) =>
    robotRequest<CheckinResponse>(
      '/api/checkin/sessions',
      {
        method: 'POST',
        body: JSON.stringify({ guest_label, lang, mode, ...preemption })
      }
    ),
  checkinCommand: (session: CheckinSession, command: 'step' | 'repeat' | 'handoff' | 'cancel' | 'release-privacy' | 'guide'
      | 'face_start' | 'card_taken' | 'stay' | 'quick',
    options: { confirmed?: boolean; motion_revision?: string; reason?: string } = {}) =>
    {
      const assist = ['face_start', 'card_taken', 'stay', 'quick'].includes(command)
      return robotRequest<CheckinResponse>(
        `/api/checkin/sessions/${encodeURIComponent(session.session_id)}/${assist ? 'assist' : command}`,
        { method: 'POST', body: JSON.stringify({ version: session.version, ...(assist ? { command } : {}), ...options }) }
      )
    },
  getPmsOverview: (horizonDays?: number) =>
    req<PmsOverview>(
      horizonDays
        ? `/api/pms/overview?horizon_days=${encodeURIComponent(String(horizonDays))}`
        : '/api/pms/overview',
      { cache: 'no-store' }
    ),
  simulatePmsToday: (revision?: string) =>
    req<{ ok: boolean; overview: PmsOverview }>('/api/pms/simulate-today', {
      method: 'POST',
      headers: revision ? { 'X-Pms-Revision': revision } : {}
    }),
  getSupplySimulation: (horizon: number) =>
    req<PmsOverview>(`/api/pms/simulation?horizon_days=${horizon}`, { cache: 'no-store' }),
  getSimulationHistory: (item: string, days: number, revision: string) =>
    req<InventoryHistory>(`/api/pms/simulation/${encodeURIComponent(item)}/history?days=${days}`,
      { cache: 'no-store', headers: { 'X-Pms-Revision': revision } }),
  getSimulationValidation: (item: string, days: number, revision: string) =>
    req<ForecastValidation>(`/api/pms/simulation/${encodeURIComponent(item)}/validation?days=${days}`,
      { cache: 'no-store', headers: { 'X-Pms-Revision': revision } }),
  exportSupplySimulation: async (revision: string) => {
    const response = await fetch('/api/pms/simulation/export.csv', {
      cache: 'no-store', headers: { 'X-Pms-Revision': revision }
    })
    if (!response.ok) throw new Error(extractErrorMessage(response.status, await response.text()))
    return response.blob()
  },
  getInventoryHistory: (item: string, days: number, revision: string) =>
    req<InventoryHistory>(
      `/api/pms/inventory/${encodeURIComponent(item)}/history?days=${days}`,
      { cache: 'no-store', headers: { 'X-Pms-Revision': revision } }
    ),
  getForecastValidation: (item: string, days: number, example: boolean, revision: string) =>
    req<ForecastValidation>(
      `/api/pms/forecast/${encodeURIComponent(item)}/validation?days=${days}&example=${example}`,
      { cache: 'no-store', headers: { 'X-Pms-Revision': revision } }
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
  deleteCatalogItem: (item: CatalogItemRow, revision: string) =>
    pmsWrite<{ deleted: string }>(`catalog/${encodeURIComponent(item.item)}/delete`, revision, { revision: item.revision }),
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
