import { Camera, Hand, Layers3, MessageSquareText, MonitorPlay, Music2, PauseCircle, Smile, TriangleAlert } from 'lucide-vue-next'
import { formatGestureName, formatHeadScreenName } from '@/data/hotelCatalog'
import type { ProgramDraft, ProgramItem, ProgramItemType, ProgramRecord } from '@/services/api'

const kinds = {
  speech: { name: '语音播报', short: '播报', icon: MessageSquareText, badge: 'p2-speech' },
  head_screen: { name: '主题头屏', short: '头屏', icon: MonitorPlay, badge: 'p2-screen' },
  expression: { name: '面部表情', short: '表情', icon: Smile, badge: 'p2-screen' },
  gesture: { name: '礼仪动作', short: '礼仪', icon: Hand, badge: 'p2-motion' },
  dance: { name: '迎宾舞蹈', short: '迎宾舞', icon: Music2, badge: 'p2-motion' },
  countdown_photo: { name: '倒计时合影', short: '合影', icon: Camera, badge: 'bg-nanhu-paper text-nanhu-jade-deep border-nanhu-celadon' },
  scene: { name: '多通道同步', short: '同步', icon: Layers3, badge: 'bg-nanhu-paper text-nanhu-jade-deep border-nanhu-celadon' },
  wait: { name: '人工确认', short: '等待', icon: PauseCircle, badge: 'bg-nanhu-gold-wash/50 text-nanhu-gold-dark border-nanhu-gold/50' }
}
export const stepTypes = Object.keys(kinds) as ProgramItemType[]
export function stepMeta(type: string) {
  if (type === 'parallel') return { ...kinds.scene, name: '并行组', short: '并行' }
  return Object.prototype.hasOwnProperty.call(kinds, type) ? kinds[type as ProgramItemType] :
    { name: '未识别环节', short: '待修复', icon: TriangleAlert, badge: 'text-nanhu-cinnabar bg-nanhu-cinnabar-wash border-nanhu-cinnabar/30' }
}

export function newStep(type: ProgramItemType): ProgramItem {
  const initial: Record<ProgramItemType, Partial<ProgramItem>> = {
    speech: { text: '欢迎各位莅临嘉兴南湖雷迪森酒店！', lang: 'zh' },
    head_screen: { asset_id: 'hotel_banner_welcome', duration_sec: 3 },
    expression: { expression_id: 'smile', asset_id: 'hotel_expr_smile', duration_sec: 2 },
    gesture: { gesture_id: 'bow_welcome' },
    dance: { gesture_id: 'simple_action_dance' },
    countdown_photo: { countdown_sec: 3, lang: 'zh', prompt_text: '请各位来宾看向镜头，保持微笑。', gesture_id: 'photo_pose' },
    scene: { text: '欢迎各位来宾！', lang: 'zh', asset_id: 'hotel_banner_welcome', expression_id: 'welcome', expression_delay_sec: 1.5, duration_sec: 3 },
    wait: { label: '请司仪确认现场就绪', wait_mode: 'required', wait_role: 'host' }
  }
  return { type, label: kinds[type].name, ...initial[type] }
}

export function newDraft(): ProgramDraft {
  return { name: '未命名节目', theme: 'custom', description: '', items: [] }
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
  if (step.type === 'wait') return `${waitRoles[step.wait_role || 'stage']}${step.wait_mode === 'optional' ? '等待' : '确认'}`
  if (step.layers) return `并行 × ${step.layers.length}`
  const raw = String(step.label || '').trim()
  if (raw) {
    const chars = Array.from(raw)
    return chars.length <= 9 ? raw : `${chars.slice(0, 8).join('')}…`
  }
  return step.type === 'gesture' ? formatGestureName(step.gesture_id) : stepMeta(step.type).short
}

export const waitRoles = { stage: '现场人员', host: '司仪', photo: '摄影师', safety: '监护员' }

export function cueLine(step?: ProgramItem) {
  if (!step) return ''
  return (step.layers ?? [step]).map(part => part.text || part.prompt_text).filter(Boolean).join(' ')
}

export function timingDelta(delta: number) {
  return Math.abs(delta) < 0.005 ? '时间相同' : `${delta < 0 ? '提前' : '延后'} ${+Math.abs(delta).toFixed(2)} 秒`
}
