import type { ProgramRecord } from '@/types/api'

export const EXPRESSION_OPTIONS = [
  { value: 'welcome', label: '热情迎宾 (welcome)' },
  { value: 'smile', label: '礼貌微笑 (smile)' },
  { value: 'happy', label: '开心庆祝 (happy)' },
  { value: 'apology', label: '安抚致歉 (apology)' },
  { value: 'neutral', label: '默认待机 (neutral)' }
]

export const GESTURE_OPTIONS = [
  { value: 'wave_hands', label: '挥手致意 (wave_hands)' },
  { value: 'bow_welcome', label: '轻躬身礼 (bow_welcome)' },
  { value: 'hand_heart', label: '比心礼仪 (hand_heart)' },
  { value: 'point_left', label: '左向指引 (point_left)' },
  { value: 'point_right', label: '右向指引 (point_right)' },
  { value: 'point_front', label: '前方指引 (point_front)' },
  { value: 'photo_pose', label: '合影比耶 (photo_pose)' }
]

export const DANCE_OPTIONS = [
  { value: 'wedding_celebration_01', label: '婚宴庆典迎宾舞 (wedding_celebration_01)' },
  { value: 'welcome_dance_01', label: '礼宾欢快迎宾舞 (welcome_dance_01)' },
  { value: 'festival_dance_01', label: '节日盛典主题舞 (festival_dance_01)' }
]

export const THEME_OPTIONS = [
  { value: 'wedding', label: '婚宴迎宾 (wedding)' },
  { value: 'banquet', label: '宴会厅活动 (banquet)' },
  { value: 'lobby_activity', label: '大堂活动 (lobby_activity)' },
  { value: 'vip_ceremony', label: '贵宾仪式 (vip_ceremony)' },
  { value: 'custom', label: '自定义 (custom)' }
]

export const PRESET_PROGRAMS: ProgramRecord[] = [
  {
    program_id: 'prog_nanhu_wedding_welcome',
    name: '南湖婚宴迎宾主持',
    theme: 'wedding',
    description: '四季国际宴会厅婚宴迎宾开场：主持欢迎 + 礼仪比心 + 2m 净空迎宾舞 + 3-2-1 嘉宾合影',
    mutex_policy: {
      lock_robot: true,
      pause_proactive_dialogue: true,
      pause_pms_claim: true
    },
    schedule: {
      mode: 'manual',
      cron: '0 18 * * *',
      run_at: null,
      enabled: true
    },
    items: [
      {
        item_id: 'wed_speech_1',
        order: 0,
        offset_sec: 0,
        duration_sec: 1.5,
        type: 'speech',
        label: '婚宴开场主持词',
        params: {
          text: '尊敬的各位来宾，欢迎莅临嘉兴南湖雷迪森酒店四季国际宴会厅，共同见证今日的幸福盛典！',
          lang: 'zh',
          speed: 1.0,
          screen_subtitle: '热烈欢迎各位亲友嘉宾莅临南湖婚宴盛典！'
        }
      },
      {
        item_id: 'wed_expr_2',
        order: 1,
        offset_sec: 1.5,
        duration_sec: 1.0,
        type: 'expression',
        label: '开心庆祝表情',
        params: { expression_id: 'happy' }
      },
      {
        item_id: 'wed_gest_3',
        order: 2,
        offset_sec: 2.5,
        duration_sec: 1.0,
        type: 'gesture',
        label: '比心祝福礼仪',
        params: { action_id: 'hand_heart' }
      },
      {
        item_id: 'wed_dance_4',
        order: 3,
        offset_sec: 3.5,
        duration_sec: 2.0,
        type: 'dance',
        label: '婚宴庆典迎宾舞',
        params: {
          dance_id: 'wedding_celebration_01',
          require_clearance_2m: true
        }
      },
      {
        item_id: 'wed_photo_5',
        order: 4,
        offset_sec: 5.5,
        duration_sec: 2.4,
        type: 'countdown_photo',
        label: '嘉宾 3-2-1 合影留念',
        params: {
          countdown_sec: 3,
          prompt_text: '请各位来宾面向大屏微笑，我们一起 3-2-1 合影留念！',
          pose_action_id: 'photo_pose'
        }
      }
    ]
  },
  {
    program_id: 'prog_lobby_evening_show',
    name: '大堂晚间迎宾秀',
    theme: 'lobby_activity',
    description: '晚间大堂高峰迎宾互动：热情问候 + 轻躬身礼 + 2m 净空迎宾舞 + 宾客留影倒计时',
    mutex_policy: {
      lock_robot: true,
      pause_proactive_dialogue: true,
      pause_pms_claim: true
    },
    schedule: {
      mode: 'scheduled',
      cron: '30 19 * * *',
      run_at: null,
      enabled: false
    },
    items: [
      {
        item_id: 'eve_speech_1',
        order: 0,
        offset_sec: 0,
        duration_sec: 1.5,
        type: 'speech',
        label: '晚间大堂迎宾主持',
        params: {
          text: '晚上好，欢迎下榻嘉兴南湖雷迪森酒店！我是智能迎宾助手，今晚为您献上大堂迎宾互动秀。',
          lang: 'zh',
          speed: 1.0,
          screen_subtitle: '南湖之夜 · 智元 A3-Ultra 大堂迎宾互动秀'
        }
      },
      {
        item_id: 'eve_expr_2',
        order: 1,
        offset_sec: 1.5,
        duration_sec: 1.0,
        type: 'expression',
        label: '热情迎宾表情',
        params: { expression_id: 'welcome' }
      },
      {
        item_id: 'eve_gest_3',
        order: 2,
        offset_sec: 2.5,
        duration_sec: 1.0,
        type: 'gesture',
        label: '轻躬身礼迎宾',
        params: { action_id: 'bow_welcome' }
      },
      {
        item_id: 'eve_dance_4',
        order: 3,
        offset_sec: 3.5,
        duration_sec: 2.0,
        type: 'dance',
        label: '礼宾欢快迎宾舞',
        params: {
          dance_id: 'welcome_dance_01',
          require_clearance_2m: true
        }
      },
      {
        item_id: 'eve_photo_5',
        order: 4,
        offset_sec: 5.5,
        duration_sec: 2.4,
        type: 'countdown_photo',
        label: '大堂欢聚合影倒计时',
        params: {
          countdown_sec: 3,
          prompt_text: '欢迎来到镜头前，3-2-1 留下南湖雷迪森美好瞬间！',
          pose_action_id: 'photo_pose'
        }
      }
    ]
  }
]
