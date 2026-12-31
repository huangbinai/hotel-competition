import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ProgramTimeline from '@/components/programs/ProgramTimeline.vue'
import {
  clampClipStart, fromBackendItems, insertPhotoCombo, safePausePosition,
  splitScreenClip, toBackendItems, type StudioClip, type StudioPause
} from '@/components/programs/studioModel'
import type { ProgramItem } from '@/services/api'

const lengths = new Map([['bow_welcome', 11.6], ['photo_pose', 5], ['welcome_dance_01', 46]])
const dances = new Set(['welcome_dance_01'])

describe('连续三轨时间轴数据模型', () => {
  it('flattens legacy scene, countdown_photo, and wait items into editable clips and pauses', () => {
    const legacy: ProgramItem[] = [
      {
        type: 'scene', label: '迎宾开场', asset_id: 'hotel_banner_welcome', expression_id: 'smile',
        expression_delay_sec: 2, duration_sec: 5, text: '欢迎光临', lang: 'zh', gesture_id: 'bow_welcome', estimated_sec: 11.6
      },
      { type: 'wait', label: '摄影师确认', wait_role: 'photo', wait_mode: 'required', estimated_sec: 0 },
      { type: 'countdown_photo', label: '合影', countdown_sec: 3, prompt_text: '请看镜头', gesture_id: 'photo_pose', estimated_sec: 6 }
    ]
    const { clips, pauses } = fromBackendItems(legacy, lengths)
    expect(pauses).toHaveLength(1)
    expect(pauses[0].at).toBeCloseTo(11.6, 1)
    expect(pauses[0].wait_role).toBe('photo')
    expect(clips.filter(c => c.track === 'screen')).toHaveLength(3) // banner + expr + countdown_321
    expect(clips.filter(c => c.track === 'speech')).toHaveLength(2)
    expect(clips.filter(c => c.track === 'motion')).toHaveLength(2)

    const back = toBackendItems(clips, pauses, dances)
    expect(back.some(i => i.type === 'wait')).toBe(true)
    expect(back.filter(i => i.type === 'parallel')).toHaveLength(2)
  })

  it('prevents same-track overlap and keeps pauses outside indivisible speech/motion clips', () => {
    const clips: StudioClip[] = [
      { id: 's1', track: 'speech', start: 0, duration: 4, text: '你好', lang: 'zh' },
      { id: 's2', track: 'speech', start: 6, duration: 3, text: '欢迎', lang: 'zh' }
    ]
    expect(clampClipStart(clips, [], clips[1], 2)).toBe(4)
    expect(safePausePosition(clips, 2.5)).toBe(4)
    expect(safePausePosition(clips, 5)).toBe(5)
  })

  it('splits screen clips and inserts photo combos without collisions', () => {
    const clips: StudioClip[] = [
      { id: 'v1', track: 'screen', start: 0, duration: 6, asset_id: 'hotel_expr_smile', screen_end: 'timed' }
    ]
    const split = splitScreenClip(clips, 'v1', 2.5)
    expect(split.newId).toBeDefined()
    expect(split.clips).toHaveLength(2)
    expect(split.clips[0].duration).toBe(2.5)
    expect(split.clips[1].start).toBe(2.5)
    expect(split.clips[1].duration).toBe(3.5)

    const combo = insertPhotoCombo(split.clips, [], 0, lengths)
    expect(combo.addedIds).toHaveLength(3)
    expect(combo.clips).toHaveLength(5)
  })

  it('renders continuous lanes, trim handles on screen clips only, and draggable pause markers', async () => {
    const clips: StudioClip[] = [
      { id: 'v1', track: 'screen', start: 0, duration: 5, asset_id: 'hotel_banner_welcome', screen_end: 'timed' },
      { id: 't1', track: 'speech', start: 1, duration: 3, text: '欢迎各位嘉宾', lang: 'zh' },
      { id: 'm1', track: 'motion', start: 0, duration: 11.6, gesture_id: 'bow_welcome' }
    ]
    const pauses: StudioPause[] = [
      { id: 'w1', at: 12, label: '请司仪确认', wait_role: 'host', wait_mode: 'required' }
    ]
    const w = mount(ProgramTimeline, {
      props: {
        clips, pauses, playheadSec: 2, selectedId: 'v1', selectedKind: 'clip',
        playing: false, disabled: false, canSplit: true, capacityFull: false
      }
    })
    expect(w.findAll('.track-head').map(el => el.text())).toEqual(['画面', '语音', '动作'])
    expect(w.findAll('.clip-trim')).toHaveLength(2)
    expect(w.findAll('.pause-flag')).toHaveLength(1)
    await w.get('.pause-badge').trigger('pointerdown', { button: 0, pointerId: 9, clientX: 100 })
    expect(w.emitted('selectPause')?.[0]).toEqual(['w1'])
    w.unmount()
  })
})
