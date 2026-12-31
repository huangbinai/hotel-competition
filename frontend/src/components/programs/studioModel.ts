import { formatGestureName, formatHeadScreenName } from '@/data/hotelCatalog'
import type { ProgramItem, ProgramPlan } from '@/services/api'
import { project } from './editing'
import { layersOf, screenSwitch, trackStart } from './tracks'

export type StudioTrack = 'screen' | 'speech' | 'motion'

export interface StudioClip {
  id: string
  track: StudioTrack
  start: number
  duration: number
  label?: string
  asset_id?: string
  screen_end?: 'timed' | 'cue'
  text?: string
  lang?: string
  gesture_id?: string
  motion_label?: string
  motion_sec?: number
}

export interface StudioPause {
  id: string
  at: number
  label: string
  wait_role: 'stage' | 'host' | 'photo' | 'safety'
  wait_mode: 'required' | 'optional'
}

export interface StudioDoc {
  name: string
  theme: string
  description: string
  revision?: number
  is_template?: boolean
  clips: StudioClip[]
  pauses: StudioPause[]
}

export const STUDIO_TRACKS = [
  { key: 'screen' as const, name: '画面' },
  { key: 'speech' as const, name: '语音' },
  { key: 'motion' as const, name: '动作' }
] as const

export const MAX_STUDIO_ITEMS = 60
export const PHOTO_PROMPT_DEFAULT = '请各位来宾看向镜头，保持微笑。'

let seq = 1
export function nextStudioId(prefix: string) {
  return `${prefix}-${seq++}-${Date.now().toString(36)}`
}

export function round1(n: number) {
  return Math.round(Math.max(0, n) * 10) / 10
}

export function minScreenDuration(assetId?: string) {
  return assetId === 'hotel_photo_countdown_321' ? 3 : 0.5
}

export function estimateSpeechSec(text: string, lang = 'zh'): number {
  const clean = text.trim()
  if (!clean) return 1
  const units = lang === 'en'
    ? clean.split(/\s+/).length / 2.45
    : clean.replace(/\s/g, '').length / 4.3
  return Math.max(1, Math.ceil(units * 10) / 10)
}

export function clipTitle(clip: StudioClip) {
  if (clip.track === 'screen') return formatHeadScreenName(clip.asset_id || '') || clip.label || '头屏画面'
  if (clip.track === 'speech') return clip.text?.trim() || clip.label || '请填写播报台词'
  return clip.motion_label || formatGestureName(clip.gesture_id || '') || clip.label || '动作片段'
}

export function totalDuration(clips: StudioClip[], pauses: StudioPause[]) {
  return round1(Math.max(
    0,
    ...clips.map(c => c.start + c.duration),
    ...pauses.map(p => p.at)
  ))
}

export function isSyncWork(clip?: Pick<StudioClip, 'gesture_id'> | null) {
  return Boolean(clip?.gesture_id?.startsWith('sync_work_'))
}

export function hasOverlap(
  clips: StudioClip[],
  candidate: { track: StudioTrack; start: number; duration: number; gesture_id?: string },
  ignoreId?: string
): boolean {
  const end = candidate.start + candidate.duration
  const candidateSync = isSyncWork(candidate)
  for (const other of clips) {
    if (other.id === ignoreId) continue
    const otherEnd = other.start + other.duration
    const overlapsTime = candidate.start < otherEnd - 1e-4 && other.start < end - 1e-4
    if (!overlapsTime) continue
    if (candidateSync || isSyncWork(other) || other.track === candidate.track) return true
  }
  return false
}

export function crossesPause(pauses: StudioPause[], start: number, duration: number): boolean {
  const end = start + duration
  return pauses.some(p => p.at > start + 1e-4 && p.at < end - 1e-4)
}

export function findNextFreeStart(
  clips: StudioClip[],
  pauses: StudioPause[],
  track: StudioTrack,
  duration: number,
  desiredStart: number,
  syncWork = false
): number {
  let t = round1(Math.max(0, desiredStart))
  for (let guard = 0; guard < 200; guard++) {
    let moved = false
    for (const c of clips) {
      if (!syncWork && !isSyncWork(c) && c.track !== track) continue
      const cEnd = c.start + c.duration
      if (t < cEnd - 1e-4 && c.start < t + duration - 1e-4) {
        t = round1(Math.ceil((cEnd - 1e-4) * 10) / 10)
        moved = true
      }
    }
    if (!moved && (track === 'speech' || track === 'motion' || syncWork)) {
      for (const p of pauses) {
        if (p.at > t + 1e-4 && p.at < t + duration - 1e-4) {
          t = round1(p.at)
          moved = true
        }
      }
    }
    if (!moved) return t
  }
  return t
}

export function clampClipStart(
  clips: StudioClip[],
  pauses: StudioPause[],
  clip: StudioClip,
  desiredStart: number
): number {
  const desired = round1(Math.max(0, desiredStart))
  const sync = isSyncWork(clip)
  let low = 0
  let high = 3599
  for (const other of clips) {
    if (other.id === clip.id) continue
    if (!sync && !isSyncWork(other) && other.track !== clip.track) continue
    const otherEnd = other.start + other.duration
    if (otherEnd <= clip.start + 1e-4) low = Math.max(low, otherEnd)
    else if (other.start >= clip.start + clip.duration - 1e-4) high = Math.min(high, other.start - clip.duration)
  }
  // Indivisible speech/motion/sync clips must stay within the same pause interval.
  if (clip.track !== 'screen' || sync) {
    for (const p of pauses) {
      if (p.at <= clip.start + 1e-4) low = Math.max(low, p.at)
      else if (p.at >= clip.start + clip.duration - 1e-4) high = Math.min(high, p.at - clip.duration)
    }
  }
  if (low > high + 1e-4) return clip.start
  return round1(Math.min(high, Math.max(low, desired)))
}

export function safePausePosition(clips: StudioClip[], desiredAt: number): number {
  let at = round1(Math.max(0, desiredAt))
  for (let guard = 0; guard < 100; guard++) {
    const blocking = clips.find(c =>
      (c.track !== 'screen' || isSyncWork(c)) &&
      c.start < at - 1e-4 &&
      c.start + c.duration > at + 1e-4
    )
    if (!blocking) return at
    at = round1(blocking.start + blocking.duration)
  }
  return at
}

export function splitScreenClip(clips: StudioClip[], id: string, at: number): { clips: StudioClip[]; newId?: string } {
  const target = clips.find(c => c.id === id)
  if (!target || target.track !== 'screen') return { clips }
  const point = round1(at)
  const minDur = minScreenDuration(target.asset_id)
  const leftDur = round1(point - target.start)
  const rightDur = round1(target.start + target.duration - point)
  if (leftDur < minDur || rightDur < minDur) return { clips }
  const tailId = nextStudioId('screen')
  const head: StudioClip = { ...target, duration: leftDur, screen_end: 'timed' }
  const tail: StudioClip = { ...target, id: tailId, start: point, duration: rightDur }
  const next = clips.map(c => (c.id === id ? head : c))
  const idx = next.findIndex(c => c.id === id)
  next.splice(idx + 1, 0, tail)
  return { clips: next, newId: tailId }
}

export function insertPhotoCombo(
  clips: StudioClip[],
  pauses: StudioPause[],
  at: number,
  lengths: Map<string, number>
): { clips: StudioClip[]; addedIds: string[] } {
  const speechDur = estimateSpeechSec(PHOTO_PROMPT_DEFAULT, 'zh')
  const poseDur = lengths.get('photo_pose') ?? 5
  const countDur = 3
  let t0 = round1(Math.max(0, at))
  // Pick the earliest start where prompt speech + 3s countdown + pose fit cleanly without collisions.
  for (let guard = 0; guard < 120; guard++) {
    const tCount = round1(t0 + speechDur)
    const okSpeech = !hasOverlap(clips, { track: 'speech', start: t0, duration: speechDur }) && !crossesPause(pauses, t0, speechDur)
    const okScreen = !hasOverlap(clips, { track: 'screen', start: tCount, duration: countDur })
    const okMotion = !hasOverlap(clips, { track: 'motion', start: tCount, duration: poseDur, gesture_id: 'photo_pose' }) && !crossesPause(pauses, tCount, poseDur)
    if (okSpeech && okScreen && okMotion) {
      const sId = nextStudioId('speech')
      const vId = nextStudioId('screen')
      const mId = nextStudioId('motion')
      const added: StudioClip[] = [
        { id: sId, track: 'speech', start: t0, duration: speechDur, text: PHOTO_PROMPT_DEFAULT, lang: 'zh', label: '合影引导' },
        { id: vId, track: 'screen', start: tCount, duration: countDur, asset_id: 'hotel_photo_countdown_321', screen_end: 'timed', label: '合影倒计时' },
        { id: mId, track: 'motion', start: tCount, duration: poseDur, gesture_id: 'photo_pose', label: '合影比心' }
      ]
      return { clips: [...clips, ...added], addedIds: [sId, vId, mId] }
    }
    t0 = round1(t0 + 0.5)
  }
  return { clips, addedIds: [] }
}

/** Flatten legacy sequential/scene/parallel/countdown_photo backend items into continuous timeline clips & pauses. */
export function fromBackendItems(
  items: ProgramItem[],
  lengths: Map<string, number>
): { clips: StudioClip[]; pauses: StudioPause[] } {
  const clips: StudioClip[] = []
  const pauses: StudioPause[] = []
  let cursor = 0

  for (const raw of items) {
    if (raw.type === 'wait') {
      pauses.push({
        id: nextStudioId('pause'),
        at: round1(cursor),
        label: raw.label || '请现场确认就绪',
        wait_role: raw.wait_role || 'stage',
        wait_mode: raw.wait_mode || 'required'
      })
      continue
    }

    const projected = project(raw, lengths)
    const cueLen = Number(projected.estimated_sec) || 0

    if (projected.type === 'countdown_photo') {
      const promptDur = Number(projected.prompt_sec) || 0
      const countDur = Math.max(3, Number(projected.countdown_sec) || 3)
      if (projected.prompt_text?.trim()) {
        clips.push({
          id: nextStudioId('speech'),
          track: 'speech',
          start: round1(cursor),
          duration: promptDur || estimateSpeechSec(projected.prompt_text, projected.lang || 'zh'),
          text: projected.prompt_text,
          lang: projected.lang || 'zh',
          label: '合影引导'
        })
      }
      clips.push({
        id: nextStudioId('screen'),
        track: 'screen',
        start: round1(cursor + promptDur),
        duration: countDur,
        asset_id: projected.asset_id || 'hotel_photo_countdown_321',
        screen_end: 'timed',
        label: '合影倒计时'
      })
      if (projected.gesture_id) {
        clips.push({
          id: nextStudioId('motion'),
          track: 'motion',
          start: round1(cursor + promptDur + (projected.motion_delay_sec || 0)),
          duration: Number(projected.motion_sec) || lengths.get(projected.gesture_id) || 5,
          gesture_id: projected.gesture_id,
          label: formatGestureName(projected.gesture_id)
        })
      }
      cursor += cueLen
      continue
    }

    for (const part of layersOf(projected)) {
      const hasScreen = Boolean(part.asset_id || part.expression_id)
      if (hasScreen) {
        const screenStart = round1(cursor + trackStart(part, 'screen'))
        const cut = screenSwitch(part)
        const partLen = Math.max(0.5, Number(part.estimated_sec) || cueLen)
        const totalVis = part.screen_end === 'timed'
          ? Math.max(minScreenDuration(part.asset_id), Number(part.duration_sec) || 2)
          : Math.max(Number(part.duration_sec) || 0, cut ? cut + 1 : 0, partLen - trackStart(part, 'screen'))
        if (part.asset_id && part.expression_id && cut > 0) {
          clips.push({
            id: nextStudioId('screen'),
            track: 'screen',
            start: screenStart,
            duration: round1(Math.max(0.5, cut)),
            asset_id: part.asset_id,
            screen_end: 'timed',
            label: formatHeadScreenName(part.asset_id)
          })
          clips.push({
            id: nextStudioId('screen'),
            track: 'screen',
            start: round1(screenStart + cut),
            duration: round1(Math.max(0.5, totalVis - cut)),
            asset_id: `hotel_expr_${part.expression_id}`,
            screen_end: part.screen_end === 'timed' ? 'timed' : 'cue',
            label: formatHeadScreenName(`hotel_expr_${part.expression_id}`)
          })
        } else {
          const aid = part.asset_id || `hotel_expr_${part.expression_id}`
          clips.push({
            id: nextStudioId('screen'),
            track: 'screen',
            start: screenStart,
            duration: round1(Math.max(minScreenDuration(aid), totalVis)),
            asset_id: aid,
            screen_end: part.screen_end === 'timed' ? 'timed' : 'cue',
            label: formatHeadScreenName(aid)
          })
        }
      }

      if (part.text?.trim() || part.type === 'speech') {
        const speechStart = round1(cursor + trackStart(part, 'speech'))
        const speechDur = Number(part.speech_sec) || estimateSpeechSec(part.text || '', part.lang || 'zh')
        clips.push({
          id: nextStudioId('speech'),
          track: 'speech',
          start: speechStart,
          duration: round1(Math.max(1, speechDur)),
          text: part.text || '',
          lang: part.lang || 'zh',
          label: part.label || '语音播报'
        })
      }

      if (part.gesture_id) {
        const motionStart = round1(cursor + trackStart(part, 'motion'))
        const motionDur = Number(part.motion_sec) || lengths.get(part.gesture_id) || 4
        clips.push({
          id: nextStudioId('motion'),
          track: 'motion',
          start: motionStart,
          duration: round1(Math.max(0.5, motionDur)),
          gesture_id: part.gesture_id,
          motion_label: part.motion_label,
          motion_sec: part.motion_sec,
          label: part.motion_label || formatGestureName(part.gesture_id)
        })
      }
    }

    cursor += cueLen
  }

  return {
    clips: clips.sort((a, b) => a.start - b.start),
    pauses: pauses.sort((a, b) => a.at - b.at)
  }
}

function clipToBackendLayer(clip: StudioClip, localStart: number, dances: Set<string>): ProgramItem {
  const delay = round1(Math.max(0, localStart))
  if (clip.track === 'screen') {
    const aid = clip.asset_id || 'hotel_expr_smile'
    const minDur = minScreenDuration(aid)
    const dur = round1(Math.min(600, Math.max(minDur, clip.duration)))
    const isExpr = aid.startsWith('hotel_expr_')
    const base: ProgramItem = {
      type: isExpr ? 'expression' : 'head_screen',
      label: formatHeadScreenName(aid) || clip.label || '头屏画面',
      asset_id: aid,
      ...(isExpr ? { expression_id: aid.slice(11) } : {}),
      duration_sec: dur,
      ...(delay > 0 ? { screen_delay_sec: delay } : {}),
      ...(clip.screen_end === 'timed' ? { screen_end: 'timed' as const } : {})
    }
    return base
  }
  if (clip.track === 'speech') {
    return {
      type: 'speech',
      label: clip.label || (clip.text?.trim().slice(0, 16) || '语音播报'),
      text: clip.text || '',
      lang: clip.lang || 'zh',
      ...(delay > 0 ? { speech_delay_sec: delay } : {})
    }
  }
  const gid = clip.gesture_id || 'bow_welcome'
  const dance = dances.has(gid) || gid.startsWith('sync_work_') || gid.startsWith('native_dance_')
  return {
    type: dance ? 'dance' : 'gesture',
    label: clip.motion_label || formatGestureName(gid) || clip.label || '动作片段',
    gesture_id: gid,
    ...(clip.motion_label ? { motion_label: clip.motion_label } : {}),
    ...(clip.motion_sec ? { motion_sec: clip.motion_sec } : {}),
    ...(delay > 0 ? { motion_delay_sec: delay } : {})
  }
}

/** Serialize continuous timeline back into backend-compatible items (parallel groups + sequential sync_work/waits). */
export function toBackendItems(
  clips: StudioClip[],
  pauses: StudioPause[],
  dances: Set<string>
): ProgramItem[] {
  const sortedClips = [...clips].sort((a, b) => a.start - b.start)
  const sortedPauses = [...pauses].sort((a, b) => a.at - b.at)
  const items: ProgramItem[] = []

  const flushSegment = (segClips: StudioClip[], segStart: number) => {
    if (!segClips.length) return
    // Split out any sync_work_* clips as standalone sequential dance items.
    let bucket: StudioClip[] = []
    let bucketStart = segStart
    const emitBucket = (list: StudioClip[], origin: number) => {
      if (!list.length) return
      // Chunk if any clip starts > 600s from origin (backend *_delay_sec cap).
      let chunk: StudioClip[] = []
      let chunkOrigin = origin
      for (const c of list) {
        if (c.start - chunkOrigin > 600) {
          const layers = chunk.map(item => clipToBackendLayer(item, item.start - chunkOrigin, dances))
          items.push(layers.length === 1 ? layers[0] : { type: 'parallel', label: '并行片段', layers })
          chunkOrigin = Math.max(chunkOrigin, ...chunk.map(item => item.start + item.duration))
          chunk = []
        }
        chunk.push(c)
      }
      if (chunk.length) {
        const layers = chunk.map(item => clipToBackendLayer(item, item.start - chunkOrigin, dances))
        items.push(layers.length === 1 ? layers[0] : { type: 'parallel', label: '并行片段', layers })
      }
    }

    for (const c of segClips) {
      if (isSyncWork(c)) {
        emitBucket(bucket, bucketStart)
        bucket = []
        items.push(clipToBackendLayer(c, 0, dances))
        bucketStart = c.start + c.duration
      } else {
        bucket.push(c)
      }
    }
    emitBucket(bucket, bucketStart)
  }

  let prevAt = 0
  let clipCursor = 0
  for (const pause of sortedPauses) {
    const seg: StudioClip[] = []
    while (clipCursor < sortedClips.length && sortedClips[clipCursor].start < pause.at - 1e-4) {
      seg.push(sortedClips[clipCursor++])
    }
    flushSegment(seg, prevAt)
    items.push({
      type: 'wait',
      label: pause.label.trim() || '请现场确认就绪',
      wait_role: pause.wait_role,
      wait_mode: pause.wait_mode
    })
    prevAt = pause.at
  }
  if (clipCursor < sortedClips.length) {
    flushSegment(sortedClips.slice(clipCursor), prevAt)
  }
  return items
}

export function mapPlanTimeToGlobal(plan: ProgramPlan, index: number, seconds: number): number {
  let t = 0
  for (let i = 0; i < Math.min(index, plan.items.length); i++) {
    t += Number(plan.items[i].estimated_sec) || 0
  }
  return round1(t + seconds)
}

export function mapGlobalTimeToPlan(plan: ProgramPlan, globalSec: number): { index: number; seconds: number } {
  if (!plan.items.length) return { index: 0, seconds: 0 }
  const target = Math.max(0, globalSec)
  let acc = 0
  for (let i = 0; i < plan.items.length; i++) {
    const len = Number(plan.items[i].estimated_sec) || 0
    if (plan.items[i].type === 'wait') continue
    if (target < acc + len || i === plan.items.length - 1) {
      return { index: i, seconds: Math.min(len, Math.max(0, target - acc)) }
    }
    acc += len
  }
  const last = plan.items.length - 1
  return { index: last, seconds: Number(plan.items[last].estimated_sec) || 0 }
}
