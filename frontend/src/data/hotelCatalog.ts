export interface PoiMeta {
  poi_id: string
  name_zh: string
  floor: string
  zone: '礼宾接待' | '餐饮会宴与设施' | '交通与运维'
  note: string
}

export const POI_META_MAP: Record<string, PoiMeta> = {
  welcome_origin: {
    poi_id: 'welcome_origin',
    name_zh: '迎宾原点',
    floor: '1F',
    zone: '礼宾接待',
    note: '大堂主入口礼宾迎候位，日常待命与归位起点'
  },
  front_desk: {
    poi_id: 'front_desk',
    name_zh: '大堂前台',
    floor: '1F',
    zone: '礼宾接待',
    note: '总台接待区，办理入住登记、发票与人工礼宾咨询'
  },
  self_checkin: {
    poi_id: 'self_checkin',
    name_zh: '自助入住机',
    floor: '1F',
    zone: '礼宾接待',
    note: '按现场设备提示操作，异常时联系前台'
  },
  luggage: {
    poi_id: 'luggage',
    name_zh: '行李寄存咨询',
    floor: '1F',
    zone: '礼宾接待',
    note: '引导至前台，确认寄存时长和可存物品'
  },
  restaurant: {
    poi_id: 'restaurant',
    name_zh: '嘉·咖啡西餐厅（乘梯指引）',
    floor: '1F',
    zone: '餐饮会宴与设施',
    note: '仅到一楼电梯通道口，宾客自行乘梯前往嘉·咖啡西餐厅'
  },
  ballroom: {
    poi_id: 'ballroom',
    name_zh: '四季国际宴会厅',
    floor: '1F',
    zone: '餐饮会宴与设施',
    note: '仅用于明确指定四季国际宴会厅的带路'
  },
  niandai: {
    poi_id: 'niandai',
    name_zh: '年代厅（步行指引）',
    floor: '1F',
    zone: '餐饮会宴与设施',
    note: '与洗手间共用停靠点，向前指引宾客直走至道路尽头后右转'
  },
  hecheng: {
    poi_id: 'hecheng',
    name_zh: '禾城会客厅（步行指引）',
    floor: '1F',
    zone: '餐饮会宴与设施',
    note: '停在走廊入口，向左指引宾客从左前方进入走廊，右转直走至尽头左侧'
  },
  restroom: {
    poi_id: 'restroom',
    name_zh: '大堂洗手间',
    floor: '1F',
    zone: '餐饮会宴与设施',
    note: '引领至大堂洗手间指引点'
  },
  elevator: {
    poi_id: 'elevator',
    name_zh: '电梯通道口',
    floor: '1F',
    zone: '交通与运维',
    note: '在大堂一侧停靠，向前指引宾客沿通道直走，在告示牌处右转'
  },
  charging_station: {
    poi_id: 'charging_station',
    name_zh: '礼宾回充位',
    floor: '1F',
    zone: '交通与运维',
    note: '机器人运维补能泊位，仅限值班人员调度使用'
  }
}

export const HEAD_SCREEN_LABELS: Record<string, string> = {
  hotel_expr_neutral: '待机守候',
  hotel_expr_smile: '礼貌微笑',
  hotel_expr_welcome: '热情迎宾',
  hotel_expr_happy: '开心庆祝',
  hotel_expr_love: '比心祝福',
  hotel_expr_celebrate: '盛典欢呼',
  hotel_expr_wink: '俏皮眨眼',
  hotel_expr_guiding: '引导指路',
  hotel_expr_listening: '倾听专注',
  hotel_expr_farewell: '礼貌送别',
  hotel_expr_apology: '安抚致歉',
  hotel_photo_countdown_321: '合影倒计时 3-2-1',
  hotel_ota_qr_zh: '中文评价引导码',
  hotel_ota_qr_en: '英文评价引导码',
  hotel_ota_qr_ja: '日文评价引导码',
  hotel_ota_qr_ko: '韩文评价引导码',
  hotel_banner_welcome: '大堂迎宾主题屏',
  hotel_banner_wedding: '婚宴喜庆主题屏',
  hotel_banner_gala: '盛典年会主题屏',
  hotel_banner_festival: '佳节庆典主题屏',
  hotel_banner_clearance_warn: '2 米安全净空提示屏'
}

export const GESTURE_LABELS: Record<string, string> = {
  wave_hands: '挥手致意',
  bow_welcome: '轻躬身礼',
  hand_heart: '比心礼仪',
  greet_wave: '见面招手',
  taiji_pose: '打太极拳',
  shrug_apology: '摊手致意',
  look_around: '观望巡视',
  photo_pose: '合影比心',
  point_left: '左向指引',
  point_right: '右向指引',
  point_front: '前方指引',
  simple_action_dance: '轻快简单舞',
  solo_dance_01: '活力独舞',
  wedding_celebration_01: '婚宴庆典迎宾舞',
  festival_dance_01: '太极韵律主题舞',
  welcome_dance_01: '放克派对迎宾舞'
}

export const THEME_OPTIONS = [
  { value: 'wedding', label: '四季宴会厅 · 婚宴' },
  { value: 'banquet', label: '宴会厅盛典' },
  { value: 'lobby_activity', label: '1F 大堂 · 迎宾快闪' },
  { value: 'festival', label: '佳节庆典' },
  { value: 'custom', label: '自定义编排' }
] as const

export const EXPRESSION_OPTIONS = [
  { value: 'welcome', asset_id: 'hotel_expr_welcome', label: '热情迎宾' },
  { value: 'smile', asset_id: 'hotel_expr_smile', label: '礼貌微笑' },
  { value: 'happy', asset_id: 'hotel_expr_happy', label: '开心庆祝' },
  { value: 'love', asset_id: 'hotel_expr_love', label: '比心祝福' },
  { value: 'celebrate', asset_id: 'hotel_expr_celebrate', label: '盛典欢呼' },
  { value: 'wink', asset_id: 'hotel_expr_wink', label: '俏皮眨眼' },
  { value: 'guiding', asset_id: 'hotel_expr_guiding', label: '引导指路' },
  { value: 'listening', asset_id: 'hotel_expr_listening', label: '倾听专注' },
  { value: 'farewell', asset_id: 'hotel_expr_farewell', label: '礼貌送别' },
  { value: 'apology', asset_id: 'hotel_expr_apology', label: '安抚致歉' },
  { value: 'neutral', asset_id: 'hotel_expr_neutral', label: '待机守候' }
] as const

export const HEAD_SCREEN_OPTIONS = Object.entries(HEAD_SCREEN_LABELS).map(([value, label]) => ({
  value,
  label
}))

export const GESTURE_OPTIONS = [
  { value: 'wave_hands', label: '挥手致意' },
  { value: 'bow_welcome', label: '轻躬身礼' },
  { value: 'hand_heart', label: '比心礼仪' },
  { value: 'greet_wave', label: '见面招手' },
  { value: 'taiji_pose', label: '打太极拳' },
  { value: 'shrug_apology', label: '摊手致意' },
  { value: 'look_around', label: '观望巡视' },
  { value: 'photo_pose', label: '合影比心' },
  { value: 'point_left', label: '左向指引（≥0.5m）' },
  { value: 'point_right', label: '右向指引（≥0.5m）' },
  { value: 'point_front', label: '前方指引（≥0.5m）' }
] as const

export const DANCE_OPTIONS = [
  { value: 'simple_action_dance', label: '轻快简单舞（约 15 秒）' },
  { value: 'solo_dance_01', label: '活力独舞（约 21 秒）' },
  { value: 'wedding_celebration_01', label: '婚宴庆典迎宾舞（约 28 秒）' },
  { value: 'festival_dance_01', label: '太极韵律主题舞（约 41 秒）' },
  { value: 'welcome_dance_01', label: '放克派对迎宾舞（约 46 秒）' }
] as const

export const RESOLUTION_OPTIONS = [
  { value: 'handled_onsite', label: '现场已妥善处理' },
  { value: 'guest_assisted', label: '已协助宾客解决' },
  { value: 'false_alarm', label: '确认误报归档' },
  { value: 'other', label: '其他方式结案' }
] as const

export const ROOM_STATUS_LABELS: Record<string, string> = {
  vacant_clean: '空净',
  occupied: '在住',
  dirty: '待洁',
  maintenance: '维修'
}

export const CORE_ROOM_STATUS_LABELS: Record<string, string> = {
  vacant_clean: '空净',
  occupied: '在住',
  expected_arrival: '预抵',
  expected_departure: '预离',
  dirty: '待洁',
  maintenance: '维修'
}

export const PMS_TASK_TYPE_LABELS: Record<string, string> = {
  checkin_help: '入住求助',
  turnover_clean: '退房翻房清洁',
  pre_arrival_prep: '预抵客房准备',
  rush_turnover: '抢房加急翻房',
  overdue_followup: '超时未退跟进',
  consumables_replenish: '耗材补货备货',
  maintenance_check: '维修房巡检',
  custom: '人工运维'
}

export const PMS_DEPARTMENT_LABELS: Record<string, string> = {
  housekeeping: '客房部',
  front_desk: '前台',
  purchasing: '采购部',
  engineering: '工程部',
  concierge: '礼宾部'
}

export const LANG_LABELS: Record<string, string> = {
  zh: '中文',
  en: '英语',
  ja: '日语',
  ko: '韩语'
}

export function formatPoiName(poiId: unknown): string {
  const key = String(poiId || '').trim()
  if (!key) return '大堂区域'
  return POI_META_MAP[key]?.name_zh || '大堂服务点位'
}

export function formatHeadScreenName(assetId: unknown): string {
  const key = String(assetId || '').trim()
  if (!key) return '迎宾主题屏'
  return HEAD_SCREEN_LABELS[key] || '曲面头屏画面'
}

let programResourceLabels = new Map<string, string>()

export function setProgramResourceLabels(items: { id: string; label: string }[]) {
  programResourceLabels = new Map(items.map(item => [item.id, item.label]))
}

export function formatGestureName(gestureId: unknown): string {
  const key = String(gestureId || '').trim()
  if (!key) return '礼仪动作'
  if (key.startsWith('sync_')) return programResourceLabels.get(key) || '待重新核验的动作'
  return GESTURE_LABELS[key] || '礼仪互动'
}

export function formatThemeLabel(theme: string): string {
  return THEME_OPTIONS.find((item) => item.value === theme)?.label || '大堂特色节目'
}

export function formatRobotMode(mode: string | null | undefined): string {
  switch (String(mode || '').toUpperCase()) {
    case 'IDLE':
      return '大堂待命'
    case 'NAVIGATING':
      return '带路引导中'
    case 'STARTING':
      return '正在准备带路'
    case 'RETURNING_ORIGIN':
      return '正在返回迎宾点'
    case 'ARRIVED':
    case 'SPEAKING_ARRIVAL':
      return '正在到站指引'
    case 'DWELLING':
    case 'WAITING_CONVERSATION':
      return '到站停候'
    case 'GUEST_STOPPING':
      return '正在确认停车'
    case 'GUEST_RESUMING':
      return '正在复检并确认续带'
    case 'STOP_UNCONFIRMED':
      return '停车未确认'
    case 'WAITING_GUEST':
      return '已停稳，等待客人'
    case 'RETURN_PAUSED':
      return '返航途中停候对话'
    case 'PROGRAM_PERFORMING':
    case 'PERFORMING':
      return '盛典演出中'
    case 'CHECKIN_GUIDE':
      return '入住陪护中'
    case 'CHECKIN_PRIVACY':
      return '入住隐私锁定'
    case 'ELEVATOR_ESCORT':
      return '乘梯指引中'
    case 'PAUSED':
      return '移动已暂停'
    case 'RECHARGING':
    case 'CHARGING':
      return '回充补能中'
    case 'ESTOP':
      return '安全急停'
    case 'FAULT':
      return '设备异常'
    case 'OFFLINE':
      return '暂未连接'
    default:
      return '大堂待命'
  }
}

export function formatSeverity(level: string | null | undefined): string {
  switch (String(level || '').toUpperCase()) {
    case 'CRITICAL':
    case 'URGENT':
      return '紧急'
    case 'ERROR':
      return '异常'
    case 'WARN':
    case 'WARNING':
      return '提醒'
    case 'INFO':
      return '通知'
    default:
      return '提醒'
  }
}

export function formatAlertCode(code: string | null | undefined): string {
  const map: Record<string, string> = {
    ESTOP_TRIGGERED: '安全急停已触发',
    ESTOP_ACTIVE: '急停锁定状态',
    CHECKIN_HANDOFF: '自助入住求助',
    CHECKIN_DOCUMENT_TIP: '入住证件提示',
    CHECKIN_STOP_UNCONFIRMED: '核验前停车未确认',
    FRONT_DESK_ASSIST: '前台礼宾协助请求',
    CLEARANCE_BLOCKED: '2 米安全净空拦截',
    WHITELIST_BLOCKED: '楼层乘梯权限拦截',
    LOW_BATTERY: '机器人电量提醒',
    NAV_FAILED: '大堂带路遇阻',
    NAV_STALLED: '带路通道持续受阻',
    NAV_PATH_BLOCKED: '带路通道受阻',
    NAV_LEG_TIMEOUT: '带路超时',
    NAV_CANCEL_FAILED: '结束带路时停车未确认',
    NAV_RETURN_DENIED: '返航复检或下发未通过',
    NAV_MAP_CHANGED: '地图或停靠点已变更，请重新确认路线',
    ARRIVAL_ACTION_UNCONFIRMED: '到点动作结束未确认，已取消返航',
    TOUR_STOP_DENIED: '导览点位复检未通过',
    NAV_STOP_UNCONFIRMED: '导航停车未确认，请立即现场核实',
    ROBOT_OFFLINE: '设备连接中断',
    GUEST_ASSIST_NEEDED: '宾客请求人工协助'
  }
  const key = String(code || '').toUpperCase()
  return map[key] || '现场运营提醒'
}

export function formatResolutionCode(code: string | null | undefined): string {
  if (!code) return ''
  return RESOLUTION_OPTIONS.find((r) => r.value === code)?.label || '已结案归档'
}

export function toPct(raw: number | null | undefined, digits = 1): string {
  if (typeof raw !== 'number' || !Number.isFinite(raw)) return '—'
  const val = raw <= 1 ? raw * 100 : raw
  return `${val.toFixed(digits)}`
}

export function formatClock(ts: string | null | undefined): string {
  if (!ts) return ''
  if (ts.includes('T')) return ts.replace('T', ' ').slice(11, 19)
  return ts.length >= 8 ? ts.slice(-8) : ts
}

export function formatDateTime(ts: string | null | undefined): string {
  if (!ts) return ''
  return ts.replace('T', ' ').slice(0, 19)
}

export interface HumanEventView {
  id: string
  time: string
  moduleLabel: string
  title: string
  summary: string
  statusLabel: string
  statusClass: string
}

export const CHECKIN_STEP_ZH: Record<string, string> = {
  welcome_kiosk: '询问是否需要陪护',
  scan_id: '证件读取指引',
  face_verify: '核验静候',
  take_card: '取卡指引',
  elevator_offer: '询问电梯带路',
  completed: '陪护结束'
}

const CATEGORY_ZH: Record<string, string> = {
  robot: '礼宾带路',
  nav: '礼宾带路',
  dialogue: '四语咨询',
  pms: '房态前台',
  program: '节目演出',
  checkin: '自助入住',
  head_screen: '曲面头屏',
  safety: '安全护航',
  voice: '语音礼宾',
  ota: '宾客评价'
}

const RUN_STATUS_ZH: Record<string, { label: string; cls: string }> = {
  completed: { label: '已完成', cls: 'bg-emerald-50 text-emerald-800' },
  arrived: { label: '已抵达', cls: 'bg-emerald-50 text-emerald-800' },
  succeeded: { label: '已完成', cls: 'bg-emerald-50 text-emerald-800' },
  started: { label: '进行中', cls: 'bg-sky-50 text-sky-800' },
  running: { label: '进行中', cls: 'bg-sky-50 text-sky-800' },
  stopped: { label: '已中止', cls: 'bg-nanhu-gold-wash text-nanhu-gold-dark' },
  blocked: { label: '已拦截', cls: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar' },
  failed: { label: '需关注', cls: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar' },
  cancelled: { label: '已取消', cls: 'bg-nanhu-mist text-nanhu-ink-muted' }
}

export function formatHumanEvent(ev: {
  id?: unknown
  ts?: unknown
  category?: unknown
  name?: unknown
  payload?: unknown
}): HumanEventView | null {
  const cat = String(ev.category || '').toLowerCase()
  const name = String(ev.name || '').toLowerCase()
  const p = (ev.payload && typeof ev.payload === 'object' ? ev.payload : {}) as Record<string, unknown>

  // Suppress purely internal state plumbing events on executive pages.
  if (cat === 'floor_access' || name === 'active_task_changed' || name === 'step_started') {
    return null
  }

  const moduleLabel = CATEGORY_ZH[cat] || '礼宾中枢'
  const time = formatClock(String(ev.ts || ''))
  let title = '礼宾服务同步'
  let summary = ''
  let statusLabel = ''
  let statusClass = 'bg-nanhu-mist text-nanhu-ink-muted'

  const setStatus = (key: string) => {
    const found = RUN_STATUS_ZH[key.toLowerCase()]
    if (found) {
      statusLabel = found.label
      statusClass = found.cls
    }
  }

  if (cat === 'robot') {
    if (name === 'nav_arrived' || name === 'arrival_completed') {
      title = '大堂带路到达'
      summary = formatPoiName(p.poi_id || p.target_poi)
      setStatus('arrived')
    } else if (name === 'nav_started' || name === 'goto_started') {
      title = '发起大堂带路'
      summary = `前往${formatPoiName(p.poi_id || p.target_poi)}`
      setStatus('started')
    } else if (name === 'nav_cancelled') {
      title = '带路已取消'
      summary = p.returning_origin ? '已返航迎宾原点' : '已安全原地停稳'
      setStatus('cancelled')
    } else if (name === 'nav_failed') {
      title = '大堂带路未完成'
      summary = formatPoiName(p.poi_id || p.target_poi)
      setStatus('failed')
    } else if (name === 'gesture_started') {
      title = '礼仪互动展示'
      summary = formatGestureName(p.gesture_id)
      setStatus('completed')
    } else if (name === 'returning_origin') {
      title = '自动返回迎宾位'
      summary = '服务完成，返航迎宾原点'
      setStatus('started')
    } else {
      title = '礼宾机器人联动'
      summary = p.poi_id ? formatPoiName(p.poi_id) : '状态已同步'
    }
  } else if (cat === 'nav') {
    if (name === 'arrived') {
      title = '大堂带路到达'
      summary = formatPoiName(p.poi_id || p.target_poi)
      if (p.poi_id === 'elevator' && typeof p.dining_name === 'string' && typeof p.dining_floor === 'number') {
        summary += p.dining_floor === 1
          ? ` · 同层步行指引至${p.dining_name}`
          : ` · 指引乘梯至${p.dining_floor}楼${p.dining_name}`
      }
      setStatus('arrived')
    } else if (name === 'tour_stop_arrived') {
      const idx = typeof p.tour_index === 'number' ? p.tour_index + 1 : 1
      const total = typeof p.total_stops === 'number' ? p.total_stops : idx
      title = '多点导览到站'
      summary = `${formatPoiName(p.poi_id)}（第 ${idx}/${total} 站）`
      setStatus('arrived')
    } else if (name === 'tour_completed') {
      const stops = Array.isArray(p.poi_ids) ? p.poi_ids.map((id) => formatPoiName(id)).join(' → ') : ''
      title = '多点位导览完成'
      summary = stops || '历史路线已完成'
      setStatus('completed')
    } else if (name === 'returning_origin') {
      title = '自动返回迎宾位'
      summary = '服务完成，返航迎宾原点'
      setStatus('started')
    } else if (name === 'return_resumed') {
      title = '恢复返航迎宾位'
      summary = '对话结束，继续返回迎宾原点'
      setStatus('started')
    } else if (name === 'returned_origin') {
      title = '已返回迎宾原点'
      summary = '归位就绪，等待宾客'
      setStatus('completed')
    } else if (name === 'waiting_guest') {
      title = '带路已暂停'
      summary = `已停稳，保留前往${formatPoiName(p.poi_id)}的路线`
      setStatus('stopped')
    } else if (name === 'guest_wait_expired') {
      title = '等待超时，已原地结束'
      summary = `已结束前往${formatPoiName(p.poi_id)}的路线，未启动返航`
      setStatus('stopped')
    } else if (name === 'guest_redirected') {
      title = '已更改带路目的地'
      summary = `前往${p.dining_name || formatPoiName(p.poi_id)}`
      setStatus('started')
    } else if (name === 'guest_resumed') {
      title = '继续原路线'
      summary = `前往${formatPoiName(p.poi_id)}`
      setStatus('started')
    } else if (name === 'stop_unconfirmed') {
      title = '停车未确认'
      summary = '请立即现场核实，必要时使用硬件急停'
      setStatus('failed')
    } else if (name === 'return_paused') {
      title = '返航途中停候对话'
      summary = '已平稳停候，优先响应宾客咨询'
      setStatus('stopped')
    } else if (name === 'stall_warn') {
      title = '通道受阻提示'
      summary = `${formatPoiName(p.poi_id)}前方通道请借过一下`
      setStatus('running')
    } else if (name === 'stalled') {
      title = '带路通道受阻停止'
      summary = `${formatPoiName(p.poi_id)}通道持续受阻，已安全停止`
      setStatus('failed')
    } else if (name === 'ended') {
      const st = String(p.status || '').toLowerCase()
      title = '大堂带路结束'
      summary = formatPoiName(p.poi_id || p.target_poi)
      setStatus(st || 'cancelled')
    } else {
      title = '礼宾带路动态'
      summary = p.poi_id ? formatPoiName(p.poi_id) : '状态已同步'
    }
  } else if (cat === 'dialogue') {
    const langName = LANG_LABELS[String(p.lang || 'zh')] || '多语'
    title = `${langName}宾客咨询`
    summary = typeof p.category === 'string' && p.category
      ? p.category
      : typeof p.summary === 'string' && p.summary
        ? p.summary
        : '已完成礼宾语音回复'
    setStatus('completed')
  } else if (cat === 'head_screen') {
    title = '曲面头屏切换'
    summary = formatHeadScreenName(p.asset_id)
    setStatus('completed')
  } else if (cat === 'pms') {
    const roomNo = p.room_no ? `${String(p.room_no)} 室` : ''
    if (name === 'booking_created') {
      title = '新增前台预订'
      summary = roomNo ? `预留 ${roomNo}` : '预订信息已同步'
      setStatus('completed')
    } else if (name === 'booking_checked_in') {
      title = '宾客办理入住'
      summary = roomNo || '房态已更新为在住'
      setStatus('completed')
    } else if (name === 'booking_checked_out') {
      title = '宾客退房离店'
      summary = p.status === 'occupied' ? `${roomNo} 仍有在住订单` : roomNo ? `${roomNo} 已转为待洁` : '房态已更新'
      setStatus('completed')
    } else if (name === 'booking_cancelled') {
      title = '取消预订'
      summary = `${roomNo} 已释放预订时段`
      setStatus('completed')
    } else if (name === 'inventory_updated') {
      title = '耗材库存更新'
      summary = '已登记库存变更，补货建议已重算'
      setStatus('completed')
    } else if (name === 'checkout_closure') {
      title = '退房处理完成'
      summary = p.deducted ? `${roomNo} 已登记耗材和清洁工单` : `${roomNo} 仍有在住订单，请核对`
      setStatus('completed')
    } else if (name === 'task_started') {
      title = '员工已开始处理工单'
      const taskLabel = PMS_TASK_TYPE_LABELS[String(p.task_type || '')] || '客房运维任务'
      summary = roomNo ? `${roomNo} · ${taskLabel}` : taskLabel
      setStatus('started')
    } else if (name === 'task_completed') {
      title = '运维任务已完成'
      const taskLabel = PMS_TASK_TYPE_LABELS[String(p.task_type || '')] || '客房运维任务'
      summary = roomNo ? `${roomNo} · ${taskLabel}` : taskLabel
      setStatus('completed')
    } else if (name === 'tasks_reconciled') {
      title = '员工工单已核对'
      summary = '已按当前房态、预订和库存更新任务'
      setStatus('completed')
    } else if (name === 'task_cancelled') {
      title = '运维任务已取消'
      summary = roomNo ? `${roomNo} 关联预订已释放` : '关联任务已关闭'
      setStatus('cancelled')
    } else if (name === 'room_updated') {
      const st = ROOM_STATUS_LABELS[String(p.status || '')] || '已更新'
      title = '客房状态更新'
      summary = roomNo ? `${roomNo} · ${st}` : st
    } else {
      title = '前台房态联动'
      summary = roomNo || '数据已同步'
    }
  } else if (cat === 'program') {
    const progName = typeof p.name === 'string' && p.name ? `《${p.name}》` : '大堂迎宾节目'
    if (name === 'run_finished') {
      const st = String(p.status || 'completed')
      title = st === 'completed' ? '节目演出圆满完成' : st === 'blocked' ? '节目起舞安全拦截' : '节目演出已结束'
      summary = progName
      setStatus(st)
    } else {
      title = '节目演出动态'
      summary = progName
    }
  } else if (cat === 'checkin') {
    if (name === 'started') {
      title = '开启自助入住陪护'
      summary = `${LANG_LABELS[String(p.lang || 'zh')] || '中文'}伴随引导`
      setStatus('started')
    } else if (name === 'settings_changed') {
      title = '已更新自助入住默认设置'
      summary = `快速引导 ${p.quick_sec} 秒 · 按需陪护 ${p.assisted_sec} 秒，下次生效`
      setStatus('completed')
    } else if (name === 'waiting') {
      title = '自助入住原地静候'
      const outcome = p.privacy_hold ? '仍保持隐私运动锁' : p.return_on_end ? '复检通过后返回迎宾点' : '原地结束'
      summary = `无交互 ${p.idle_sec} 秒后${outcome}`
      setStatus('running')
    } else if (name === 'step_changed') {
      const stepZh = CHECKIN_STEP_ZH[String(p.step || '')] || '推进下一环节'
      title = '自助入住进度更新'
      summary = p.return_pending ? '已结束陪护，正在核对返航状态' : stepZh
      setStatus(p.status === 'completed' ? 'completed' : 'running')
    } else if (name === 'handoff') {
      title = '自助入住转前台人工'
      summary = typeof p.reason === 'string' && p.reason ? p.reason : '等待前台接手'
      setStatus('blocked')
    } else if (name === 'ticket_updated') {
      title = `入住求助工单 #${p.task_id}`
      summary = p.task_status === 'completed' ? '前台已处理' : p.task_status === 'in_progress' ? '前台已接手' : '等待前台接手'
      setStatus(p.task_status === 'completed' ? 'completed' : 'running')
    } else if (name === 'privacy_released') {
      title = '现场确认核验结束'
      summary = '隐私运动锁已解除，其他安全限制仍生效'
      setStatus('completed')
    } else if (name === 'prompt_unconfirmed') {
      title = '入住陪护语音未确认播完'
      summary = '请现场说明，必要时重播'
      setStatus('blocked')
    } else if (name === 'timed_out') {
      title = '自助入住陪护超时'
      summary = p.privacy_hold ? '仍保持隐私运动锁，待现场确认' : p.return_pending ? '已结束陪护，正在核对返航状态' : '已结束陪护，未自动返航'
      setStatus('cancelled')
    } else if (name === 'return_started') {
      title = '入住陪护结束，返回迎宾点'
      summary = `${p.trigger === 'declined' ? '宾客谢绝陪护' : '等候结束'} · 已派发返航任务 #${p.task_id}`
      setStatus('running')
    } else if (name === 'return_blocked') {
      title = '入住陪护结束，返航未确认'
      summary = p.code === 'NAV_CHANGED' ? '任务或安全状态已变化，未重试' : '请核对当前任务和现场安全状态，系统不会自动重试'
      setStatus('blocked')
    } else if (name === 'return_cancelled') {
      title = '已取消本次入住陪护的自动返航'
      summary = '收到停止指令，结束陪护后留在原地'
      setStatus('cancelled')
    } else if (name === 'cancelled') {
      title = '结束自助入住陪护'
      summary = p.privacy_hold ? '仍保持隐私运动锁，待现场确认' : p.return_pending ? '已结束陪护，正在核对返航状态' : '会话已结束'
      setStatus('cancelled')
    } else {
      title = '自助入住伴随'
      summary = '流程已更新'
    }
  } else if (cat === 'ota') {
    title = '宾客评价引导'
    summary = `${LANG_LABELS[String(p.lang || 'zh')] || '多语'}住客评价码已展示`
    setStatus('completed')
  } else if (cat === 'safety') {
    if (name === 'motion_pause_changed') {
      title = p.paused ? '已暂停机器人移动' : '已恢复机器人移动'
      summary = p.paused ? '语音播报与取消指令保持可用' : '底盘与礼仪动作使能恢复'
      setStatus(p.paused ? 'stopped' : 'completed')
    } else if (name === 'estop_cleared') {
      title = '已解除安全急停锁定'
      summary = '机器人恢复大堂待命状态'
      setStatus('completed')
    } else if (name === 'whitelist_updated') {
      title = '人员楼层白名单已更新'
      summary = '已保存宾客与员工的模拟核验规则，机器人仍限于 1F'
      setStatus('completed')
    } else if (name === 'floor_access_blocked') {
      const roleZh = p.role === 'staff' ? '员工' : '宾客'
      title = '人员白名单模拟拦截'
      summary = `${roleZh}访问 ${String(p.floor || '')} 未在授权范围内`
      setStatus('blocked')
    } else if (name === 'goto_denied' || name === 'gesture_denied') {
      title = '运动安全门控拦截'
      summary = typeof p.message === 'string' && p.message ? p.message : '当前不满足安全条件'
      setStatus('blocked')
    } else {
      title = '安全护航通知'
      summary = '安全检查已执行'
    }
  } else if (cat === 'voice') {
    title = p.muted ? '本地问答已静音' : '本地问答已恢复'
    summary = '灵心平台的陌生人迎宾由平台独立控制'
  }

  return {
    id: String(ev.id ?? `${time}-${title}`),
    time,
    moduleLabel,
    title,
    summary,
    statusLabel,
    statusClass
  }
}
