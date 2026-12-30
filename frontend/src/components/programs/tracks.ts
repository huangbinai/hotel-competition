import { AudioLines, Hand, Smile } from 'lucide-vue-next'
import { formatGestureName, formatHeadScreenName, LANG_LABELS } from '@/data/hotelCatalog'
import type { ProgramItem, TrackTrigger } from '@/services/api'
import { newStep } from './steps'

export const tracks = [
  { key: 'screen', name: '表情', icon: Smile, delay: 'screen_delay_sec' },
  { key: 'speech', name: 'TTS', icon: AudioLines, delay: 'speech_delay_sec' },
  { key: 'motion', name: '动作', icon: Hand, delay: 'motion_delay_sec' }
] as const
export type Track = typeof tracks[number]['key']
export type Clip = { track: Track; start: number; length: number; title: string; detail: string; transition?: boolean; layer?: number }
export const layersOf = (s: ProgramItem): ProgramItem[] => s.type === 'parallel' ? s.layers || [] : [s]
export const layerAt = (s: ProgramItem, n = 0): ProgramItem => s.layers?.[n] ?? s
export const canLayer = (s?: ProgramItem) => !!s && s.type !== 'wait' && s.type !== 'countdown_photo' &&
  !layersOf(s).some(part => part.gesture_id?.startsWith('sync_work_'))
export const itemCount = (items: ProgramItem[]) => items.reduce((total, s) => total + layersOf(s).length, 0)
export function groupOf(parts: ProgramItem[], label?: string): ProgramItem {
  if (parts.length === 1) return parts[0]
  return { type: 'parallel', label: label || '并行环节', layers: parts,
    estimated_sec: Math.max(0, ...parts.map(p => p.estimated_sec || 0)) }
}
export const delayKey = (key: Track) => tracks.find(t => t.key === key)!.delay
export const stepNumber = (i: number) => String(i + 1).padStart(2, '0')
export const triggerLabels: Record<TrackTrigger, string> = {
  time: '指定时间', speech_start: '跟随 TTS 开始', speech_end: '跟随 TTS 结束', motion_end: '跟随动作结束'
}
export const triggerFor = (s: ProgramItem, key: Track) => s[`${key}_trigger`] ?? 'time'
const sourceFor = (trigger: TrackTrigger) => trigger === 'time' ? null : trigger === 'motion_end' ? 'motion' : 'speech'
const clamp = (n: number, low = 0, high = 600) => Math.min(high, Math.max(low, Math.round(n * 10) / 10))

export function triggerChoices(s: ProgramItem, track: Track) {
  return (Object.keys(triggerLabels) as TrackTrigger[]).filter(k => sourceFor(k) !== track).map(value => {
    const source = sourceFor(value)
    const reason = !source ? '' : !hasTrack(s, source) ? `需添加${source === 'speech' ? 'TTS' : '动作'}` :
      sourceFor(triggerFor(s, source)) === track ? '互相等待' : ''
    return { value, label: triggerLabels[value], reason }
  })
}

// Local rehearsal uses the compiler's duration estimates. The robot instead
// waits for playback events. Never write the projected start back as a lag.
export function trackStart(s: ProgramItem, track: Track, path: Track[] = []): number {
  const lag = Number(s[delayKey(track)]) || 0
  const trigger = triggerFor(s, track)
  const source = sourceFor(trigger)
  if (!source || path.includes(source)) return lag
  const duration = trigger === 'speech_end' ? s.speech_sec : trigger === 'motion_end' ? s.motion_sec : 0
  return +(trackStart(s, source, [...path, track]) + (duration || 0) + lag).toFixed(4)
}

export function triggerText(s: ProgramItem, track: Track) {
  const trigger = triggerFor(s, track)
  const delay = s[delayKey(track)] || 0
  if (trigger === 'time') return delay ? `${s.type === 'countdown_photo' ? '倒数' : '环节'}开始 ${delay} 秒后` : ''
  return `${triggerLabels[trigger]}${delay ? ` +${delay} 秒` : ''}`
}

export function changeTrigger(s: ProgramItem, key: Track, value: TrackTrigger): Partial<ProgramItem> {
  return { [`${key}_trigger`]: value === 'time' ? undefined : value,
    [delayKey(key)]: value === 'time' ? clamp(trackStart(s, key)) : 0 }
}

export function screenSwitch(s: ProgramItem) {
  return s.type === 'scene' && s.asset_id && s.expression_id ? Number(s.expression_delay_sec ?? 1.5) : 0
}

export function minScreenLength(s: ProgramItem) {
  return Math.max(s.asset_id === 'hotel_photo_countdown_321' ? 3 : 0.5, screenSwitch(s) ? screenSwitch(s) + 1 : 0)
}

export function screenLength(s: ProgramItem, length = Number(s.estimated_sec) || 0) {
  const hold = Number(s.duration_sec) || 0
  if (s.screen_end === 'timed') return hold
  return Math.max(hold, screenSwitch(s) ? screenSwitch(s) + 1 : 0, length - trackStart(s, 'screen'))
}

// A trim makes the visible range explicit. Keep the opposite edge and any
// existing banner-to-expression cut stationary when trimming from the left.
export function trimScreen(s: ProgramItem, edge: 'left' | 'right', delta: number): Partial<ProgramItem> {
  const length = screenLength(s)
  const cut = screenSwitch(s)
  let shift = 0
  const patch: Partial<ProgramItem> = { screen_end: 'timed' }
  if (edge === 'left') {
    const lag = s.screen_delay_sec || 0
    const min = Math.max(-lag, length - 600, cut ? cut - 60 : -Infinity)
    const max = Math.min(600 - lag, cut ? cut - 0.5 : length - minScreenLength(s))
    if (min > max) return {}
    shift = clamp(delta, min, max)
    patch.screen_delay_sec = +(lag + shift).toFixed(1)
    if (cut) patch.expression_delay_sec = +(cut - shift).toFixed(1)
  }
  patch.duration_sec = clamp(length + (edge === 'right' ? delta : -shift), minScreenLength({ ...s, ...patch }))
  return patch
}

export function moveClip(s: ProgramItem, clip: Clip, start: number): Partial<ProgramItem> {
  if (clip.transition) {
    const max = s.screen_end === 'timed' ? Math.min(60, (s.duration_sec || 0) - 1) : 60
    return { expression_delay_sec: clamp(start - trackStart(s, 'screen'), 0.5, max) }
  }
  const field = delayKey(clip.track)
  const base = trackStart(s, clip.track) - (Number(s[field]) || 0)
  return { [field]: clamp(start - base) }
}

export function timecode(seconds: number, decimal = true) {
  const ticks = Math.round(10 * Math.max(0, seconds))
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${pad(Math.floor(ticks / 600))}:${pad(Math.floor(ticks / 10) % 60)}${decimal ? `.${ticks % 10}` : ''}`
}

export function hasTrack(s: ProgramItem, track: Track): boolean {
  if (s.type === 'parallel') return layersOf(s).some(p => hasTrack(p, track))
  if (s.type === 'wait') return false
  if (track === 'motion') return !!s.gesture_id
  if (s.type === 'countdown_photo') return true
  if (track === 'speech') return !!s.text?.trim() || s.type === 'speech'
  return !!(s.asset_id || s.expression_id)
}

export function firstTrack(s?: ProgramItem) {
  return (s && tracks.find(t => hasTrack(s, t.key))?.key) || 'screen'
}

// Turning a single-channel step into a scene must not play the same expression twice.
export function addTrack(s: ProgramItem, track: Track): Partial<ProgramItem> {
  if (s.type === 'wait' || s.type === 'countdown_photo' || hasTrack(s, track)) return {}
  const patch: Partial<ProgramItem> = { type: 'scene' }
  if (s.type === 'expression') patch.asset_id = ''
  if (track === 'screen') patch.expression_id = 'smile'
  if (track === 'speech') Object.assign(patch, { text: newStep('speech').text, lang: s.lang || 'zh' })
  if (track === 'motion') patch.gesture_id = 'bow_welcome'
  return patch
}

export function removeTrack(s: ProgramItem, track: Track): Partial<ProgramItem> {
  if (s.type !== 'scene' || !tracks.some(t => t.key !== track && hasTrack(s, t.key))) return {}
  if (track === 'screen') return { asset_id: '', expression_id: '', expression_delay_sec: undefined,
    screen_trigger: undefined, screen_delay_sec: 0, screen_end: undefined, duration_sec: 0 }
  const patch: Partial<ProgramItem> = track === 'speech' ? { text: '', speech_trigger: undefined, speech_delay_sec: 0 } :
    { gesture_id: '', motion_trigger: undefined, motion_delay_sec: 0 }
  for (const { key } of tracks) {
    if (sourceFor(triggerFor(s, key)) === track) Object.assign(patch, changeTrigger(s, key, 'time'))
  }
  return patch
}

// Durations come from the same validated plan used for playback. When the
// editor is waiting for validation, retain the last estimate for each cue.
export function clipsFor(s: ProgramItem, length: number): Clip[] {
  if (s.type === 'parallel') {
    const all = layersOf(s).flatMap((p, layer) =>
      clipsFor(p, p.estimated_sec || length).map(c => ({ ...c, layer })))
    // Auto-held visuals last up to the next screen clip, including during
    // longer audio or motion. A timed clip keeps its own explicit out-point.
    const screens = all.filter(c => c.track === 'screen').sort((a, b) => a.start - b.start)
    screens.forEach((c, i) => {
      if (layerAt(s, c.layer).screen_end !== 'timed') c.length = Math.max(0, (screens[i + 1]?.start ?? length) - c.start)
    })
    return all
  }
  const clips: Clip[] = []
  const put = (track: Track, start: number, duration: number, title: string, detail: string, transition = false) => {
    clips.push({ track, start, length: Math.max(0, duration), title, detail, transition })
  }
  const lang = LANG_LABELS[s.lang || 'zh']
  if (s.type === 'wait') return clips
  if (s.type === 'countdown_photo') {
    const prompt = s.prompt_sec || 0
    const count = Number(s.countdown_sec) || 0
    put('screen', prompt, count, `${count} 秒倒计时`, '合影头屏')
    if (s.prompt_text) put('speech', 0, prompt, s.prompt_text, `${lang} · 引导语`)
    put('speech', prompt, count, `${count} → 1`, `${lang} · 报数`)
    const start = prompt + (s.motion_delay_sec || 0)
    if (s.gesture_id) put('motion', start, s.motion_sec || length - start, formatGestureName(s.gesture_id), '合影姿势')
    return clips
  }
  const screen = trackStart(s, 'screen')
  const speech = trackStart(s, 'speech')
  const motion = trackStart(s, 'motion')
  const transition = screenSwitch(s)
  const visible = screenLength(s, length)
  if (s.asset_id) put('screen', screen, transition || visible, formatHeadScreenName(s.asset_id),
    s.asset_id.startsWith('hotel_expr_') ? '表情' : '头屏')
  if (s.expression_id && (!s.asset_id || transition)) {
    put('screen', screen + transition, visible - transition, formatHeadScreenName(`hotel_expr_${s.expression_id}`), '表情', !!transition)
  }
  if (hasTrack(s, 'speech')) put('speech', speech, s.speech_sec || length - speech, s.text || '请填写主持词', lang)
  if (s.gesture_id) put('motion', motion, s.motion_sec || length - motion, formatGestureName(s.gesture_id), '净空 ≥ 2 m')
  return clips
}

export const waitWidth = 46
export function layoutTracks(items: ProgramItem[], scale: number) {
  let x = 0
  let start = 0
  return items.map((item, i) => {
    const wait = item.type === 'wait'
    const length = wait ? 0 : Number(item.estimated_sec) || Number(item.duration_sec) || 2
    const width = wait ? waitWidth : Math.max(10, length * scale)
    const cue = { item, i, start, length, x, width, wait, clips: clipsFor(item, length) }
    x += width
    start += length
    return cue
  })
}
