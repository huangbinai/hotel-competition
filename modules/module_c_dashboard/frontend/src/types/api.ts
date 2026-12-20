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

export interface PmsSummary {
  bridge: {
    online: boolean
    base_url: string
    last_sync_at: string | null
    last_error: string | null
    claimed_count: number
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
  idle: boolean
  current: {
    task_id: string
    priority: number
    priority_name: string
    owner_module: string
    task_kind: string
    atomic: boolean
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

export interface DashboardSummary {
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
  trigger_source?: string
  timestamp?: string
}
