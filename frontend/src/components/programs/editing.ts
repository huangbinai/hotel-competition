import type { ProgramItem } from '@/services/api'
import { canLayer, delayKey, groupOf, hasTrack, layerAt, layersOf, minScreenLength, removeTrack, screenSwitch,
  tracks, trackStart, triggerFor, type Clip, type Track } from './tracks'

// Local estimates keep the ruler responsive between edits. Playback and saving
// always use the validated plan returned by the service.
export function project(s: ProgramItem, lengths: Map<string, number>): ProgramItem {
  if (s.type === 'parallel') return groupOf(layersOf(s).map(p => project(p, lengths)), s.label)
  if (s.type === 'wait') return { ...s, estimated_sec: 0 }
  const p = { ...s }
  const speechLength = (text: string) => Math.max(1, Math.ceil(10 * (p.lang === 'en'
    ? text.trim().split(/\s+/).length / 2.45 : text.replace(/\s/g, '').length / 4.3)) / 10)
  if (p.gesture_id) p.motion_sec ??= lengths.get(p.gesture_id) ?? 4
  if (s.type === 'countdown_photo') {
    const count = Number(s.countdown_sec) || 3
    const pose = p.gesture_id ? p.motion_sec || 0 : 0
    p.prompt_sec ??= p.prompt_text ? speechLength(p.prompt_text) : 0
    p.motion_delay_sec = pose && count > pose ? count - pose + 1 : 0
    return { ...p, estimated_sec: p.prompt_sec + Math.max(count, p.motion_delay_sec + pose) }
  }
  if (p.text) p.speech_sec ??= speechLength(p.text)
  p.estimated_sec = Math.max(.1, ...intervals(p).map(span => span.end))
  return p
}

function intervals(s: ProgramItem) {
  return tracks.filter(t => hasTrack(s, t.key)).map(({ key }) => {
    const start = trackStart(s, key)
    const duration = key === 'speech' ? s.speech_sec || 1 : key === 'motion' ? s.motion_sec || 4 :
      Math.max(minScreenLength(s), Number(s.duration_sec) || 2)
    return { key, start, end: start + duration }
  })
}

export function collision(s: ProgramItem) {
  if (s.type !== 'parallel') return ''
  const spans = layersOf(s).flatMap(intervals)
  for (const { key, name } of tracks) {
    const lane = spans.filter(span => span.key === key).sort((a, b) => a.start - b.start)
    for (let i = 1; i < lane.length; i++) {
      if (lane[i].start < lane[i - 1].end - 1e-6) {
        return `${name}轨已占用至 ${+lane[i - 1].end.toFixed(2)} 秒。请移到空白位置，或插入下一环节。`
      }
    }
  }
  return ''
}

// Only root triggers move when positioning a scene. Its followers retain their lag.
export function shiftPart(s: ProgramItem, seconds: number): ProgramItem {
  const result = { ...s }
  for (const { key } of tracks) {
    if (hasTrack(s, key) && triggerFor(s, key) === 'time') {
      const field = delayKey(key)
      result[field] = +(Number(s[field] || 0) + seconds).toFixed(1)
    }
  }
  return result
}

export function nextFree(s: ProgramItem, addition: ProgramItem, at: number) {
  let t = Math.max(0, Math.round(at * 10) / 10)
  const occupied = layersOf(s).flatMap(intervals).sort((a, b) => a.start - b.start)
  const incoming = intervals(addition)
  // Shifting a linked scene to clear one lane can put a follower inside
  // a previously checked window on a different lane.
  for (;;) {
    const before = t
    for (const span of occupied) {
      const same = incoming.find(p => p.key === span.key)
      if (same && t + same.end > span.start + 1e-6 && t + same.start < span.end - 1e-6)
        t = Math.ceil((span.end - same.start - 1e-6) * 10) / 10
    }
    if (t === before) return t
  }
}

export function withoutClip(s: ProgramItem, n: number, track: Track, transition?: boolean): ProgramItem | undefined {
  if (!canLayer(s)) return undefined
  const parts = [...layersOf(s)]
  const part = parts[n]
  if (!part) return s
  const cut = screenSwitch(part)
  if (cut && track === 'screen' && transition !== undefined) {
    // Two visible clips share one legacy screen track. Deleting either
    // keeps the other at its original start and preserves its timing mode.
    parts[n] = transition
      ? { ...part, expression_id: '', expression_delay_sec: undefined, screen_end: 'timed', duration_sec: cut }
      : { ...part, asset_id: '', expression_delay_sec: undefined,
          screen_delay_sec: +((part.screen_delay_sec || 0) + cut).toFixed(2),
          duration_sec: Math.max(1, +((part.duration_sec || 0) - cut).toFixed(2)) }
  } else if (tracks.some(t => t.key !== track && hasTrack(part, t.key))) {
    parts[n] = { ...part, ...removeTrack(part, track) }
    if (track === 'motion' || (track === 'speech' && !part.gesture_id)) delete parts[n].static_text
  } else parts.splice(n, 1)
  return parts.length ? groupOf(parts, s.label) : undefined
}

// Moving one clip into a different cue detaches its former local trigger.
// The remaining scene retains its other tracks and any dependent start times.
export function isolatedClip(s: ProgramItem, n: number, track: Track, start: number): ProgramItem {
  const part = layerAt(s, n)
  const base = { label: part.label, [delayKey(track)]: Math.max(0, +start.toFixed(1)) }
  if (track === 'screen') return { ...base, type: part.type,
    asset_id: part.asset_id, expression_id: part.expression_id, screen_end: part.screen_end,
    expression_delay_sec: part.expression_delay_sec, duration_sec: part.duration_sec }
  const backup = { static_text: part.static_text, lang: part.lang }
  if (track === 'speech') return { ...base, type: 'speech', text: part.text, speech_sec: part.speech_sec,
    lang: part.lang, ...(!part.gesture_id ? backup : {}) }
  return { ...base, ...backup, type: part.type,
    gesture_id: part.gesture_id, motion_sec: part.motion_sec }
}

// Only screen media is trimmable. A TTS request and a robot action are
// indivisible device commands. Never create an arbitrary second motion.
export function splitScreen(cue: ProgramItem, clip: Clip, position: number): ProgramItem | undefined {
  if (clip.track !== 'screen' || !canLayer(cue)) return
  const n = clip.layer ?? 0
  const part = layerAt(cue, n)
  if (screenSwitch(part) || triggerFor(part, 'screen') !== 'time') return
  const at = +position.toFixed(1)
  const left = +(at - clip.start).toFixed(2)
  const right = +(clip.length - left).toFixed(2)
  if (at > 600 || left > 600 || right > 600 || Math.min(left, right) < minScreenLength(part)) return
  const parts = [...layersOf(cue)]
  // The next clip replaces the first one without a transient neutral frame.
  parts[n] = { ...part, screen_end: undefined, duration_sec: left }
  const tail = isolatedClip(cue, n, 'screen', at)
  tail.duration_sec = part.screen_end === 'timed' ? right : Math.max(minScreenLength(part), +((part.duration_sec || 0) - left).toFixed(2))
  parts.splice(n + 1, 0, tail)
  return groupOf(parts, cue.label)
}
