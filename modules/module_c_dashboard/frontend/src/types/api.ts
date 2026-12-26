export interface TopDemandItem {
  category: string
  count: number
}

export interface FirstAudioGroup {
  turns: number
  samples: number
  missing_or_invalid: number
  coverage_pct: number | null
  mean_ms: number | null
  p95_ms: number | null
  within_2s: number
  within_2s_pct: number | null
  within_2s_all_turns_pct: number | null
}

export interface FirstAudioStats {
  overall: FirstAudioGroup
  by_lang: Record<'zh' | 'en' | 'ja' | 'ko', FirstAudioGroup>
}

export interface DialogueStats {
  total_turns: number
  resolved_turns: number
  ota_triggered_count: number
  escalated_count: number
  by_lang: Record<string, number>
  first_audio?: FirstAudioStats
  asr2llm_by_lang?: Record<string, number>
  audio2llm_by_lang?: Record<string, number>
}

export interface PmsOccupancy {
  date: string
  total: number
  occupied: number
  occupancy_rate: number
  stayovers: number
  checked_out: number
  bookings: Record<string, number>
}

export interface ReplenishmentAlertItem {
  item: string
  item_label: string
  unit: string
  stock: number
  safety: number
  needed: number
  suggested: number
  level: 'normal' | 'warning' | 'urgent' | string
  level_label: string
  shortage_date: string | null
}

export interface HotelContent {
  version: string | null
  published_at: string | null
  items: Array<{ kind: string; title: string; body: string; floor: number | null; source: string; conditions: string }>
}

export interface PmsSummary {
  inventory_source?: 'sandbox' | 'connected' | 'unknown'
  occupancy_state?: 'current' | 'missing' | 'stale'
  replenishment_state?: 'current' | 'missing' | 'stale'
  bridge: {
    online: boolean
    base_url: string
    last_sync_at: string | null
    last_error: string | null
    claimed_count: number
    occupancy_consistent?: boolean | null
  }
  occupancy: PmsOccupancy | null
  replenishment_alerts: ReplenishmentAlertItem[]
  replenishment_items?: ReplenishmentAlertItem[]
  replenishment_date: string | null
  vip_welcome_count: number
  public_view_url: string
}

export interface RobotTelemetry {
  device_id: string
  online: boolean
  battery_pct: number | null
  charging: boolean | null
  estop: boolean | null
  localization_ok: boolean
  pose: {
    x: number
    y: number
    yaw: number
    floor: string
  } | null
  active_mode: string
  current_task_id: string | null
  alerts: Array<{ code: string; severity: string; message: string }>
  connected_at: string | null
  last_heartbeat_at: string | null
  heartbeat_timeout_sec: number
}

export interface MutexSnapshot {
  generation?: number
  idle: boolean
  current: {
    task_id: string
    priority: number
    priority_name: string
    owner_module: string
    task_kind: string
    atomic: boolean
    generation?: number
    acquired_at: string
  } | null
  battery_pct: number | null
  charging: boolean | null
  low_battery_blocked: boolean
  can_claim_pms_task: boolean
  proactive_dialogue_paused: boolean
}

export interface AlertItem {
  alert_id: string
  source_module: string
  category: string
  code: string
  severity: string
  location_poi: string | null
  message: string
  acknowledged: boolean
  acknowledged_by: string | null
  acknowledged_at: string | null
  session_id?: string | null
  task_id?: string | null
  dedupe_key?: string | null
  resolved_at?: string | null
  resolved_by?: string | null
  resolution_code?: ResolutionCode | null
  already_acknowledged?: boolean
  already_resolved?: boolean
  created_at: string
}

export interface HubEventItem {
  event_id: string
  event_type: string
  source_module: string
  timestamp: string
  session_id: string | null
  task_id: string | null
  status: string | null
  elapsed_ms: number | null
  payload: Record<string, unknown>
}

export interface CompletionBreakdown {
  numerator: number
  denominator: number
  degraded_count: number
  needs_review_count: number
  in_progress_count: number
  cancelled_count: number
}

export interface DashboardSummary {
  as_of?: string
  data_integrity?: { complete: boolean; corrupt_event_rows: number }
  completion_breakdown?: { numerator: number; denominator: number }
  checkin_breakdown?: CompletionBreakdown & { handed_over_count: number; expired_count: number; legacy_count: number }
  reception_breakdown?: CompletionBreakdown & { failed_count: number; cancel_requested_count: number }
  generated_at: string
  kpis: {
    avg_response_ms: number | null
    nav_success_rate: number
    task_completion_rate: number
    total_dialogue_turns: number
    nav_arrived_count: number
    nav_total_terminal: number
    ota_triggered_count: number
    unacknowledged_alerts: number
  }
  guide_stats?: { requested: number; accepted: number; arrived: number; failed: number }
  top_demands: TopDemandItem[]
  dialogue_stats: DialogueStats
  pms_summary: PmsSummary
  robot: RobotTelemetry
  mutex: MutexSnapshot
  recent_alerts: AlertItem[]
}

export interface FloorWhitelist {
  version: number
  guest_floors: number[]
  staff_floors: number[]
  synced_to_robot: boolean
  last_sync_cmd_id: string | null
  last_synced_at: string | null
  updated_at: string | null
}

export interface WhitelistResponse {
  whitelist: FloorWhitelist
  elevator_events: HubEventItem[]
}

export interface FloorAccessCheckResult {
  ok: boolean
  allowed?: boolean
  phase?: string
  detail?: string | null
  task_id?: string
  target_floor: number
  role: 'guest' | 'staff'
  cmd_id?: string
  reason?: string
  whitelist: FloorWhitelist
}

export interface HeadScreenAsset {
  asset_id: string
  group: string
  label_zh: string
  default_repeat: -1 | 1
}

export interface HeadScreenSnapshot {
  enabled: boolean
  robot_online: boolean
  last_asset_id: string | null
  items: HeadScreenAsset[]
}

export interface ProgramItem {
  item_id: string
  order: number
  offset_sec: number
  duration_sec: number
  type: 'speech' | 'expression' | 'gesture' | 'dance' | 'countdown_photo'
  label?: string
  params: Record<string, unknown>
}

export interface ProgramRecord {
  program_id: string
  name: string
  theme: 'wedding' | 'banquet' | 'lobby_activity' | 'vip_ceremony' | 'custom' | string
  description?: string | null
  mutex_policy?: {
    lock_robot: boolean
    pause_proactive_dialogue: boolean
    pause_pms_claim: boolean
  }
  schedule: {
    mode: 'manual' | 'scheduled'
    cron?: string | null
    run_at?: string | null
    enabled?: boolean
  }
  items: ProgramItem[]
  enabled?: boolean
  created_at?: string
  updated_at?: string
}

export interface ProgramRunRecord {
  run_id: string
  program_id: string
  trigger_source: string
  status: 'RUNNING' | 'COMPLETED' | 'CLEARANCE_BLOCKED' | 'STOPPED' | 'FAILED' | string
  clearance_ok: boolean | null
  min_obstacle_m: number | null
  started_at: string
  finished_at: string | null
  duration_ms: number | null
  error: string | null
}

export interface ScreenState {
  event_id?: string
  action: 'IDLE' | 'SHOW_OTA_QR' | 'SHOW_EVENT_BANNER' | 'SHOW_COUNTDOWN' | string
  lang: string
  duration_sec: number
  title: string | null
  subtitle: string | null
  countdown_sec: number | null
  expression_id?: string | null
  trigger_source?: string
  timestamp?: string
}

export type CheckinState =
  | 'ARRIVED'
  | 'WAIT_ID'
  | 'WAIT_FACE'
  | 'PAY_NOTICE'
  | 'ISSUE_CARD'
  | 'DONE'
  | 'ERR_RETRY'
  | 'ERR_CARD_EMPTY'
  | 'ERR_POLICY_BLOCK'
  | 'ERR_ESCALATE_HUMAN'
export type ArrivalSource =
  | 'reception_arrived'
  | 'staff_manual'
  | 'simulated_arrival'
export type ReasonCode =
  | 'no_booking'
  | 'order_not_found'
  | 'room_not_ready'
  | 'payment_incomplete'
  | 'card_issue_failed'
  | 'card_empty'
  | 'timeout'
  | 'guest_left'
  | 'kiosk_fault'
  | 'network_unavailable'
  | 'pms_unavailable'
  | 'policy_block'
  | 'foreign_passport_assist'
  | 'checkin_retry_exceeded'
  | 'guest_cancelled'
  | 'other_assistance'
  | 'robot_fault'
  | 'elevator_failed'
  | 'interrupted'
  | 'restart_review'
  | 'ack_unknown'
  | 'task_expired'
  | 'task_cancelled'
  | 'cancel_unconfirmed'
  | 'action_unconfirmed'
export type ProofSource =
  | 'manual_staff_confirmed'
  | 'simulated_kiosk'
  | 'kiosk_receipt'
export type ResolutionCode =
  | 'handled_by_staff'
  | 'guest_declined'
  | 'verified_safe'
  | 'duplicate'
  | 'resolved'
export type CheckinLifecycle =
  | 'active'
  | 'suspended'
  | 'completed'
  | 'handed_over'
  | 'cancelled'
  | 'expired'
export type SendState =
  | 'pending'
  | 'sent'
  | 'confirmed'
  | 'failed'
  | 'unknown'
export type GestureStatus =
  | 'completed'
  | 'degraded_offline'
  | 'failed'
  | 'skipped_protected'
export type GuidanceOutcome =
  | 'completed_verified'
  | 'completed_degraded'
  | 'handed_over'
  | 'cancelled'
  | 'expired'

export interface CheckinStart {
  start_request_id: string
  lang: 'zh' | 'en' | 'ja' | 'ko'
  arrival_source: ArrivalSource
  guest_salutation?: '客人' | '贵宾'
  pms_task_id?: string
}

export interface CheckinStop {
  request_id: string
  expected_version: number
  reason_code: ReasonCode
}

export interface CheckinTransition extends Omit<CheckinStop, 'reason_code'> {
  target_state: CheckinState
  proof_source: ProofSource
  reason_code?: ReasonCode
  lang?: CheckinStart['lang']
}

export interface CheckinSession {
  session_id: string
  task_id: string | null
  guest_salutation: CheckinStart['guest_salutation'] | null
  current_state: CheckinState
  lang: CheckinStart['lang']
  lifecycle: CheckinLifecycle
  arrival_source: ArrivalSource | null
  pms_task_id: string | null
  version: number
  lease_generation: number
  retry_count: number
  step_retry_count: number
  retry_from: 'WAIT_ID' | 'WAIT_FACE' | null
  proof_source: ProofSource | null
  gesture_status: GestureStatus | null
  prompt_status: SendState | null
  guidance_outcome: GuidanceOutcome | null
  degraded: boolean
  escalated: boolean
  ota_triggered: boolean
  close_reason: ReasonCode | null
  last_activity_at: string | null
  deadline_at: string | null
  ended_at: string | null
  created_at: string
  updated_at: string
}

export interface ReceptionRun {
  pms_task_id: string
  kind: 'vip_welcome' | 'guide_check_in'
  phase: 'claimed' | 'ack_pending' | 'acknowledged' | 'running' | 'cancel_requested' | 'completed' | 'failed' | 'cancelled' | 'needs_review'
  ack_state: 'pending' | 'confirmed' | 'rejected' | 'unknown'
  destination: 'self_checkin' | 'front_desk' | null
  action_ref: string | null
  tts_status: SendState | null
  nav_status: SendState | null
  cancel_status: SendState | null
  reason_code: ReasonCode | null
  cancel_requested_at: string | null
  terminal_at: string | null
  claimed_at: string
  updated_at: string
}
