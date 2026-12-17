export interface HotelPoiMeta {
  poi_id: string
  name_zh: string
  name_en: string
  floor: string
  zone: '礼宾接待' | '餐饮会宴' | '交通与运维'
  note: string
}

export const HOTEL_PROFILE = {
  name: '嘉兴南湖雷迪森酒店',
  shortName: '南湖雷迪森',
  enName: 'LANDISON HOTEL · JIAXING NANHU',
  address: '浙江省嘉兴市南湖区亚太路 906 号',
  scaleSummary: '22 层商旅地标 · 225 间智能客房',
  motto: '科技赋能旅居 · 人文铸就服务'
} as const

export const HOTEL_POIS: HotelPoiMeta[] = [
  {
    poi_id: 'welcome_origin',
    name_zh: '迎宾原点',
    name_en: 'Welcome Origin',
    floor: '1F',
    zone: '礼宾接待',
    note: '大堂主迎宾待命位'
  },
  {
    poi_id: 'front_desk',
    name_zh: '前台',
    name_en: 'Front Desk',
    floor: '1F',
    zone: '礼宾接待',
    note: '24 小时人工接待与 VIP 礼宾'
  },
  {
    poi_id: 'self_checkin',
    name_zh: '自助入住机',
    name_en: 'Self Check-in Kiosk',
    floor: '1F',
    zone: '礼宾接待',
    note: '实名核验 · 人脸 · 自助发卡'
  },
  {
    poi_id: 'luggage',
    name_zh: '行李寄存处',
    name_en: 'Luggage Storage',
    floor: '1F',
    zone: '礼宾接待',
    note: '住客行李免费暂存与派送'
  },
  {
    poi_id: 'lobby_bar',
    name_zh: '曜大堂吧',
    name_en: 'Yao Lobby Lounge',
    floor: '1F',
    zone: '餐饮会宴',
    note: '10:00–20:00 · 茗茶咖啡下午茶'
  },
  {
    poi_id: 'restaurant',
    name_zh: '全日餐厅',
    name_en: 'All-Day Dining Restaurant',
    floor: '1F / 13F',
    zone: '餐饮会宴',
    note: '“嘉”咖啡西餐厅 · 环球自助餐'
  },
  {
    poi_id: 'ballroom',
    name_zh: '四季国际宴会厅',
    name_en: 'Four Seasons Ballroom',
    floor: '1F',
    zone: '餐饮会宴',
    note: '750㎡ 无柱宴会厅 · 婚宴盛典'
  },
  {
    poi_id: 'meeting_stairs',
    name_zh: '二楼会议区指引口',
    name_en: '2F Meeting Area Entrance',
    floor: '1F → 2F',
    zone: '餐饮会宴',
    note: '中兴厅 · 科创厅 · 菱舟会客厅'
  },
  {
    poi_id: 'elevator',
    name_zh: '电梯口',
    name_en: 'Elevator Lobby',
    floor: '1F',
    zone: '交通与运维',
    note: '梯控白名单权限护送登梯'
  },
  {
    poi_id: 'restroom',
    name_zh: '洗手间',
    name_en: 'Restroom',
    floor: '1F',
    zone: '交通与运维',
    note: '大堂公共卫生间指引'
  },
  {
    poi_id: 'charging_station',
    name_zh: '机器人充电桩',
    name_en: 'Robot Charging Dock',
    floor: '1F',
    zone: '交通与运维',
    note: 'A3-Ultra 自动回充补能位'
  }
]

export const HOTEL_FACILITY_HOURS = [
  { name: '“曜”大堂吧', floor: '1F', hours: '10:00 – 20:00', desc: '咖啡茗茶 · 预约下午茶' },
  { name: '“云禾”中餐厅', floor: '12F', hours: '11:00–14:00 · 17:00–21:00', desc: '新派杭帮 · 江南 12 雅室' },
  { name: '“嘉”咖啡西餐厅', floor: '13F', hours: '早餐 07:00 – 10:00', desc: '周末延至 10:30 · 周五六自助晚宴' },
  { name: '云顶健身房', floor: '13F', hours: '06:00 – 22:00', desc: '住店宾客免费畅享' }
] as const

export const QUICK_SELECT_FLOORS = [1, 2, 12, 13, 18]

export function getFloorLabel(floor: number): string {
  if (floor === 1) return '大堂·宴会'
  if (floor === 2) return '会议区'
  if (floor === 12) return '云禾中餐'
  if (floor === 13) return '嘉咖啡·康体'
  if (floor === 18) return '客房·洗衣房'
  if (floor >= 14 && floor <= 22) return '全景客房'
  return ''
}

const EVENT_TYPE_LABELS: Record<string, string> = {
  dialogue_metric: '四语礼宾交互统计',
  nav_status_changed: '大堂带路导航状态',
  front_desk_assist: '前台人工接手请求',
  elevator_task_event: '智能梯控乘梯事件',
  program_execution_event: '大堂节目单演出',
  robot_health_alert: '机器人安全健康告警',
  ui_screen_action: '大堂公屏画面联动',
  checkin_fsm_state: '自助入住引导流程',
  pms_task_claimed: 'PMS 工单领单调度',
  pms_vip_welcome: 'VIP 贵宾抵店迎宾',
  whitelist_synced: '梯控白名单同步'
}

const SOURCE_MODULE_LABELS: Record<string, string> = {
  module_a_nav: 'A · 导航运控',
  module_b_pms: 'B · 酒店 PMS',
  module_c_dashboard: 'C · 礼宾看板',
  module_d_dialogue: 'D · 四语对话',
  hub: 'Hub · 联调中枢'
}

export function formatEventType(type: string): string {
  return EVENT_TYPE_LABELS[type] || type
}

export function formatSourceModule(mod: string): string {
  return SOURCE_MODULE_LABELS[mod] || mod
}

export function getTimeGreeting(now: Date): { period: string; greeting: string; tip: string } {
  const h = now.getHours()
  if (h >= 6 && h < 11) {
    return {
      period: '晨安',
      greeting: '晨光初照南湖，祝今日接待顺遂有序',
      tip: '13F “嘉”咖啡西餐厅早茶与早餐时段服务中'
    }
  }
  if (h >= 11 && h < 14) {
    return {
      period: '午安',
      greeting: '正午礼宾高峰，智元 A3-Ultra 在岗护航',
      tip: '12F “云禾”中餐厅及 1F “曜”大堂吧接待中'
    }
  }
  if (h >= 14 && h < 18) {
    return {
      period: '午后',
      greeting: '烟雨江南午后时光，宾至如归自南湖始',
      tip: '1F 下午茶与 2F 会议区会务接待时段'
    }
  }
  if (h >= 18 && h < 22) {
    return {
      period: '暮色',
      greeting: '华灯初上南湖畔，晚间入住与宴会平稳守候',
      tip: '适合开启四季国际宴会厅或大堂晚间迎宾秀'
    }
  }
  return {
    period: '晚安',
    greeting: '夜深枕水安眠，前台与智能礼宾 24 小时值守',
    tip: '深夜模式建议关注低电量回充与静音提示'
  }
}
