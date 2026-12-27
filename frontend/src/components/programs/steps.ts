import { Camera, Hand, Layers3, MessageSquareText, MonitorPlay, Music2, PauseCircle, Smile, TriangleAlert } from 'lucide-vue-next'
import { formatGestureName, formatHeadScreenName } from '@/data/hotelCatalog'
import type { ProgramDraft, ProgramItem, ProgramItemType, ProgramRecord } from '@/services/api'

const kinds = {
  speech: { name: '语音播报', short: '播报', icon: MessageSquareText, badge: 'bg-sky-50 text-sky-800 border-sky-200' },
  head_screen: { name: '主题头屏', short: '头屏', icon: MonitorPlay, badge: 'bg-indigo-50 text-indigo-800 border-indigo-200' },
  expression: { name: '面部表情', short: '表情', icon: Smile, badge: 'bg-purple-50 text-purple-800 border-purple-200' },
  gesture: { name: '礼仪动作', short: '礼仪', icon: Hand, badge: 'bg-nanhu-mist text-nanhu-jade border-nanhu-celadon' },
  dance: { name: '迎宾舞蹈', short: '迎宾舞', icon: Music2, badge: 'bg-nanhu-gold-wash text-nanhu-gold-dark border-nanhu-gold/40' },
  countdown_photo: { name: '倒计时合影', short: '合影', icon: Camera, badge: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border-nanhu-cinnabar/30' },
  scene: { name: '多通道同步', short: '同步', icon: Layers3, badge: 'bg-teal-50 text-teal-800 border-teal-200' },
  wait: { name: '人工确认', short: '等待', icon: PauseCircle, badge: 'bg-amber-50 text-amber-900 border-amber-200' }
}
export const stepTypes = Object.keys(kinds) as ProgramItemType[]
export function stepMeta(type: string) {
  return Object.prototype.hasOwnProperty.call(kinds, type) ? kinds[type as ProgramItemType] :
    { name: '未识别环节', short: '待修复', icon: TriangleAlert, badge: 'text-nanhu-cinnabar bg-red-50 border-red-200' }
}

export function newStep(type: ProgramItemType): ProgramItem {
  const initial: Record<ProgramItemType, Partial<ProgramItem>> = {
    speech: { text: '欢迎各位莅临嘉兴南湖雷迪森酒店！', lang: 'zh' },
    head_screen: { asset_id: 'hotel_banner_welcome', duration_sec: 3 },
    expression: { expression_id: 'smile', asset_id: 'hotel_expr_smile', duration_sec: 2 },
    gesture: { gesture_id: 'bow_welcome' },
    dance: { gesture_id: 'wedding_celebration_01' },
    countdown_photo: { countdown_sec: 3, lang: 'zh', prompt_text: '请各位来宾看向镜头，保持微笑。', gesture_id: 'photo_pose' },
    scene: { text: '欢迎各位来宾！', lang: 'zh', asset_id: 'hotel_banner_welcome', expression_id: 'welcome', expression_delay_sec: 1.5, duration_sec: 3 },
    wait: { label: '请司仪确认现场就绪' }
  }
  return { type, label: kinds[type].name, ...initial[type] }
}

export function newDraft(): ProgramDraft {
  return {
    name: '南湖大堂迎宾', theme: 'lobby_activity', description: '大堂接待与迎宾致意',
    items: [
      { type: 'scene', label: '开场欢迎辞', expression_id: 'welcome', lang: 'zh',
        text: '欢迎各位莅临嘉兴南湖雷迪森酒店！', speech_delay_sec: 0.5,
        gesture_id: 'bow_welcome', motion_trigger: 'speech_start', motion_delay_sec: 1 },
      { type: 'scene', label: '前台指引', expression_id: 'guiding', lang: 'zh',
        text: '办理入住或寄存行李，请前往一楼前台。' },
      { type: 'scene', label: '微笑致意', expression_id: 'smile', lang: 'zh',
        text: '祝您在南湖畔度过愉快的一天。' }
    ]
  }
}

export function draftOf(record: ProgramRecord): ProgramDraft {
  const { name, theme, description, items, revision, is_template } = record
  return {
    name, theme: theme === 'vip_ceremony' ? 'lobby_activity' : theme || 'custom',
    description: description || '', revision, is_template: !!is_template,
    items: items.map(item => ({ ...item, ...(['speech', 'scene', 'countdown_photo'].includes(item.type) && !item.lang ? { lang: 'zh' } : {}) }))
  }
}

export function screenLabel(step: ProgramItem) {
  if (step.type === 'countdown_photo') return `${step.countdown_sec} 秒倒计时`
  const names = [step.asset_id, step.expression_id && `hotel_expr_${step.expression_id}`].filter(Boolean)
  return [...new Set(names)].map(formatHeadScreenName).join(' → ')
}

export function clockText(seconds: number) {
  const n = Math.max(0, Math.ceil(seconds))
  return `${String(Math.floor(n / 60)).padStart(2, '0')}:${String(n % 60).padStart(2, '0')}`
}

export function stepChipLabel(step: ProgramItem) {
  const raw = String(step.label || '').trim()
  if (raw && raw.length <= 7) return raw
  return step.type === 'gesture' ? formatGestureName(step.gesture_id) : stepMeta(step.type).short
}
