import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ProgramStudio from '@/components/programs/ProgramStudio.vue'
import ProgramTimeline from '@/components/programs/ProgramTimeline.vue'
import ProgramRehearsal from '@/components/programs/ProgramRehearsal.vue'
import { addTrack, clipsFor, layoutTracks, moveClip, removeTrack, trackStart, triggerChoices, trimScreen, waitWidth } from '@/components/programs/tracks'
import { api, type ProgramItem, type ProgramRecord } from '@/services/api'

const scene: ProgramItem = {
  type: 'scene', label: '祝福', text: '为两位新人送上祝福！', lang: 'zh',
  asset_id: 'hotel_banner_wedding', expression_id: 'love', screen_delay_sec: 1, expression_delay_sec: 2,
  gesture_id: 'hand_heart', motion_delay_sec: 4, motion_sec: 5, speech_delay_sec: 2, speech_sec: 2.4,
  duration_sec: 2, estimated_sec: 9
}
const wait: ProgramItem = { type: 'wait', label: '摄影师就位', estimated_sec: 0 }
const photo: ProgramItem = {
  type: 'countdown_photo', label: '合影', prompt_text: '看镜头', countdown_sec: 10, prompt_sec: 1,
  gesture_id: 'photo_pose', motion_delay_sec: 6, motion_sec: 5, estimated_sec: 12
}
const source: ProgramRecord = {
  program_id: 'demo', review_state: 'manual', revision: 3, name: '时间轴', theme: 'wedding', description: '',
  duration_sec: 21, items: [scene, wait, photo], has_motion: true, has_wait: true
}
const props = {
  source, screens: [{ asset_id: 'hotel_expr_love', label_zh: '比心祝福', group: '酒店表情', default_repeat: -1 }],
  gestures: [{ id: 'hand_heart', label: '比心礼仪', clearance_m: 2 }], dances: [], templates: [], startBlocked: false
}
const net = vi.fn()
beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', net)
  vi.spyOn(api, 'previewProgram').mockImplementation(async draft => ({ ok: true, program: { ...source, ...draft } }))
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  net.mockClear()
})

describe('三轨时间轴', () => {
  it('projects chained links, shifts their origins with the source, and detaches without leaving an orphan', () => {
    const linked: ProgramItem = { ...scene, motion_trigger: 'speech_end', motion_delay_sec: 0.3, screen_trigger: 'motion_end' }
    expect(trackStart(linked, 'motion')).toBe(4.7)
    expect(trackStart(linked, 'screen')).toBe(10.7)
    expect(trackStart({ ...linked, speech_sec: 4.3 }, 'screen')).toBe(12.6)
    const motion = clipsFor(linked, 15).find(p => p.track === 'motion')!
    expect(moveClip(linked, motion, 0)).toEqual({ motion_delay_sec: 0 })
    expect(moveClip(linked, motion, 5.4)).toEqual({ motion_delay_sec: 1 })
    expect(triggerChoices(linked, 'speech').find(t => t.value === 'motion_end')?.reason).toBe('互相等待')
    const detached = { ...linked, ...removeTrack(linked, 'speech') }
    expect(detached.motion_trigger).toBeUndefined()
    expect(detached.motion_delay_sec).toBe(4.7)
    expect(trackStart(detached, 'screen')).toBe(10.7)
    expect(triggerChoices(detached, 'motion').find(t => t.value === 'speech_start')?.reason).toContain('需添加')
    expect(triggerChoices(linked, 'speech').some(t => t.value === 'speech_end')).toBe(false)
  })

  it('trims either edge while preserving the opposite edge and the banner cut', () => {
    expect(trimScreen(scene, 'left', 0.5)).toEqual({
      screen_end: 'timed', screen_delay_sec: 1.5, duration_sec: 7.5, expression_delay_sec: 1.5
    })
    expect(trimScreen(scene, 'left', -20)).toMatchObject({ screen_delay_sec: 0, duration_sec: 9, expression_delay_sec: 3 })
    expect(trimScreen(scene, 'right', -20)).toEqual({ screen_end: 'timed', duration_sec: 3 })
    const trimmed = { ...scene, ...trimScreen(scene, 'right', -2.2) }
    const screen = clipsFor(trimmed, 9).filter(c => c.track === 'screen')
    expect(screen.map(p => [p.start, p.length])).toEqual([[1, 2], [3, 3.8]])
    expect(moveClip(trimmed, screen[1], 8)).toEqual({ expression_delay_sec: 4.8 })
    expect(clipLengths(trimmed)).toEqual(clipLengths(scene))
    function clipLengths(s: ProgramItem) {
      return clipsFor(s, 9).filter(c => c.track !== 'screen').map(c => c.length)
    }
  })

  it('edits linked trigger modes and offsets, prevents circular links and preserves both through save', async () => {
    const update = vi.spyOn(api, 'updateProgram').mockResolvedValue({ ok: true, program: source })
    const w = mount(ProgramStudio, { props })
    await w.get('button[aria-label="编辑动作轨"]').trigger('click')
    await w.get('[aria-label="动作触发方式"]').setValue('speech_end')
    expect(w.get('[aria-label="动作延迟（秒）"]').element).toHaveProperty('value', '0')
    await w.get('[aria-label="动作延迟（秒）"]').setValue(0.4)
    expect(w.get('.p2-inspector').text()).toContain('第 4.8 秒开始')
    expect(w.get('button[aria-label^="第 1 环节动作"]').attributes('title')).toContain('跟随 TTS 结束 +0.4 秒')
    await w.get('button[aria-label="编辑TTS轨"]').trigger('click')
    expect(w.get('[aria-label="TTS触发方式"] option[value="motion_end"]').attributes('disabled')).toBeDefined()
    expect(w.find('[aria-label="表情轨时长（秒）"]').exists()).toBe(false)
    await w.get('button[aria-label="编辑表情轨"]').trigger('click')
    await w.get('[aria-label="表情触发方式"]').setValue('motion_end')
    await w.get('[aria-label="画面结束方式"]').setValue('timed')
    await w.get('[aria-label="表情轨时长（秒）"]').setValue(3.8)
    await w.get('[data-testid=studio-save]').trigger('click')
    expect(update.mock.calls[0][1].items[0]).toMatchObject({
      motion_trigger: 'speech_end', motion_delay_sec: 0.4, screen_trigger: 'motion_end',
      screen_delay_sec: 0, screen_end: 'timed', duration_sec: 3.8
    })
    w.unmount()
  })

  it('keeps follow links while rewriting the host line, then releases them on explicit removal', async () => {
    const linked: ProgramItem = { ...scene, motion_trigger: 'speech_end', motion_delay_sec: 0.3 }
    const w = mount(ProgramStudio, { props: { ...props, source: { ...source, items: [linked] } } })
    await w.get('button[aria-label="编辑TTS轨"]').trigger('click')
    const text = w.get('textarea')
    const motion = () => w.get('button[aria-label^="第 1 环节动作"]').attributes('title')
    expect(motion()).toContain('预计起点 4.7 秒')
    await text.setValue('')
    await text.setValue('欢迎各位')
    expect(motion()).toContain('跟随 TTS 结束')
    // The shorter line takes 1 s at the local estimate, starting at 2 s with a 0.3 s follower delay.
    expect(motion()).toContain('预计起点 3.3 秒')
    await w.findAll('button').find(b => b.text() === '移除TTS片段')!.trigger('click')
    expect(motion()).toContain('起点 3.3 秒')
    expect(motion()).not.toContain('跟随')
    w.unmount()
  })

  it('offers handles only on ordinary screen clips, supports cancelling and one undo per drag', async () => {
    const w = mount(ProgramStudio, { props })
    expect(w.findAll('.clip-trim')).toHaveLength(2)
    const handle = w.get('.clip-trim.right')
    const scale = parseFloat((w.get('li').element as HTMLElement).style.width) / 9
    const start = { pointerId: 7, button: 0, clientX: 300 }
    const end = { ...start, clientX: 300 - 2.21 * scale }
    await handle.trigger('pointerdown', start)
    await handle.trigger('pointermove', end)
    expect(w.get('.timeline-hint').text()).toContain('5.8 秒')
    await handle.trigger('pointercancel', end)
    expect(w.get('[aria-label="撤销"]').attributes('disabled')).toBeDefined()
    await handle.trigger('pointerdown', start)
    await handle.trigger('pointermove', end)
    await handle.trigger('pointerup', end)
    expect(w.get('[aria-label="表情轨时长（秒）"]').element).toHaveProperty('value', '5.8')
    await w.get('.clip-trim.left').trigger('keydown.right')
    expect(w.get('[aria-label="表情起点（秒）"]').element).toHaveProperty('value', '1.1')
    await w.get('[aria-label="撤销"]').trigger('click')
    await w.get('[aria-label="撤销"]').trigger('click')
    expect(w.get('[aria-label="画面结束方式"]').element).toHaveProperty('value', 'cue')
    expect(w.get('[aria-label="撤销"]').attributes('disabled')).toBeDefined()
    w.unmount()
  })

  it('rehearses the projected linked start and timed screen release without robot commands', async () => {
    const linked: ProgramItem = {
      ...scene, speech_delay_sec: 0.5, speech_sec: 2, screen_trigger: 'speech_start', screen_delay_sec: 0,
      asset_id: '', expression_delay_sec: undefined, screen_end: 'timed', duration_sec: 1,
      motion_trigger: 'speech_end', motion_delay_sec: 0.5, estimated_sec: 8
    }
    const w = mount(ProgramRehearsal, { props: { plan: { ...source, items: [linked], duration_sec: 8 } } })
    await w.get('[data-testid=rehearsal-play]').trigger('click')
    await vi.advanceTimersByTimeAsync(800)
    expect(w.text()).toContain('比心祝福')
    expect(w.text()).toContain('为两位新人')
    await vi.advanceTimersByTimeAsync(1000)
    expect(w.text()).toContain('画面已结束')
    expect(w.text()).not.toContain('动作示意')
    await vi.advanceTimersByTimeAsync(900)
    expect(w.text()).not.toContain('为两位新人')
    expect(w.text()).not.toContain('动作示意')
    await vi.advanceTimersByTimeAsync(500)
    expect(w.text()).toContain('动作示意')
    w.unmount()
    expect(net).not.toHaveBeenCalled()
  })

  it('maps head screen transitions, speech, gesture and linked countdown to a single clock', () => {
    const [opening, hold, shot] = layoutTracks(source.items, 20)
    expect(opening.width).toBe(180)
    expect(opening.clips.map(c => [c.track, c.start, c.length])).toEqual([
      ['screen', 1, 2], ['screen', 3, 6], ['speech', 2, 2.4], ['motion', 4, 5]
    ])
    expect(hold).toMatchObject({ wait: true, length: 0, start: 9, clips: [] })
    expect(shot).toMatchObject({ x: 180 + waitWidth, start: 9, length: 12 })
    expect(shot.clips.map(c => [c.track, c.start, c.length])).toEqual([
      ['screen', 1, 10], ['speech', 0, 1], ['speech', 1, 10], ['motion', 7, 5]
    ])
    expect(clipsFor({ ...photo, gesture_id: '' }, 11).some(c => c.track === 'motion')).toBe(false)
  })

  it('adds a track to an expression without duplicating it or leaving orphaned timing fields', () => {
    const s = { type: 'expression', asset_id: 'hotel_expr_love', expression_id: 'love', duration_sec: 3, screen_delay_sec: 2 }
    const expanded = { ...s, ...addTrack(s, 'speech') }
    expect(expanded).toMatchObject({ type: 'scene', asset_id: '', expression_id: 'love', screen_delay_sec: 2 })
    expect(clipsFor(expanded, 5).filter(c => c.track === 'screen')).toHaveLength(1)
    const trimmed = { ...expanded, ...removeTrack(expanded, 'screen') }
    expect(trimmed).toMatchObject({ screen_delay_sec: 0, expression_id: '', duration_sec: 0 })
    expect(removeTrack(trimmed, 'speech')).toEqual({})
    expect(addTrack(wait, 'motion')).toEqual({})
    expect(addTrack(photo, 'screen')).toEqual({})
  })

  it('edits independent offsets, preserves other fields through undo and saves the same revision', async () => {
    const update = vi.spyOn(api, 'updateProgram').mockResolvedValue({ ok: true, program: source })
    const w = mount(ProgramStudio, { props })
    expect(w.findAll('.track-names button').map(b => b.text())).toEqual(['表情', 'TTS', '动作'])
    await w.get('button[aria-label^="第 1 环节TTS"]').trigger('click')
    await w.get('input[aria-label="TTS起点（秒）"]').setValue(0.9)
    await w.get('button[aria-label^="第 1 环节动作"]').trigger('click')
    await w.get('input[aria-label="动作起点（秒）"]').setValue(1.9)
    await w.get('button[aria-label="撤销"]').trigger('click')
    await w.get('button[aria-label="重做"]').trigger('click')
    await vi.advanceTimersByTimeAsync(250)
    expect(w.get('button[aria-label^="第 1 环节TTS"]').attributes('title')).toContain('起点 0.9 秒')
    await w.get('[data-testid=studio-save]').trigger('click')
    await flushPromises()
    expect(update.mock.calls[0][1].items[0]).toMatchObject({ ...scene, speech_delay_sec: 0.9, motion_delay_sec: 1.9 })
    expect(update.mock.calls[0][1].revision).toBe(3)
    expect(source.items[0].motion_delay_sec).toBe(4)
    expect(net).not.toHaveBeenCalled()
    w.unmount()
  })

  it('drags on the ruler and snaps clips to tenths, cancels drags, and never retimes a photo', async () => {
    const w = mount(ProgramTimeline, { props: {
      items: source.items, index: 0, track: 'screen', seconds: 0, playing: false, disabled: false
    } })
    const clip = w.get('button[aria-label^="第 1 环节动作"]')
    const scale = parseFloat((w.get('li').element as HTMLElement).style.width) / 9
    const start = { pointerId: 7, button: 0, clientX: 100 }
    const end = { ...start, clientX: 100 + 1.21 * scale }
    await clip.trigger('pointerdown', start)
    await clip.trigger('pointermove', end)
    await clip.trigger('pointercancel', end)
    expect(w.emitted('retime')).toBeUndefined()
    await clip.trigger('pointerdown', start)
    await clip.trigger('pointermove', end)
    await clip.trigger('pointerup', end)
    expect(w.emitted('retime')![0]).toEqual([0, expect.objectContaining({ track: 'motion' }), 5.2])
    const linked = w.get('button[aria-label^="第 3 环节动作"]')
    await linked.trigger('pointerdown', start)
    await linked.trigger('pointermove', end)
    await linked.trigger('pointerup', end)
    expect(w.emitted('retime')).toHaveLength(1)
    await w.get('[role=slider]').trigger('pointerdown', { ...start, clientX: scale * 3 })
    expect(w.emitted('seek')!.at(-1)![1]).toBeCloseTo(3)
    w.unmount()
  })

  it('uses the editor clock for local preview and holds at the manual confirmation', async () => {
    const w = mount(ProgramStudio, { props })
    await vi.advanceTimersByTimeAsync(250)
    const preview = w.get('[aria-label="本机预览"]')
    const play = w.get('[data-testid=timeline-play]')
    await play.trigger('click')
    await vi.advanceTimersByTimeAsync(1200)
    expect(preview.text()).toContain('婚宴喜庆主题屏')
    expect(preview.text()).not.toContain('为两位新人')
    await vi.advanceTimersByTimeAsync(2000)
    expect(preview.text()).toContain('比心祝福')
    expect(preview.text()).toContain('为两位新人')
    expect(preview.text()).not.toContain('比心礼仪')
    await vi.advanceTimersByTimeAsync(1600)
    expect(preview.text()).toContain('比心礼仪')
    expect(preview.text()).not.toContain('为两位新人')
    await vi.advanceTimersByTimeAsync(6000)
    expect(play.attributes('aria-label')).toBe('确认并继续预览')
    expect(preview.text()).toContain('摄影师就位')
    await play.trigger('click')
    await vi.advanceTimersByTimeAsync(1250)
    expect(preview.get('video').attributes('src')).toContain('countdown_10')
    expect(net).not.toHaveBeenCalled()
    w.unmount()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('keeps the same offset semantics on the independent rehearsal page', async () => {
    const w = mount(ProgramRehearsal, { props: { plan: source } })
    expect(w.text()).toContain('等待画面')
    await w.get('[data-testid=rehearsal-play]').trigger('click')
    await vi.advanceTimersByTimeAsync(2500)
    expect(w.text()).toContain('婚宴喜庆主题屏')
    expect(w.text()).toContain('为两位新人')
    expect(w.text()).not.toContain('动作示意')
    await vi.advanceTimersByTimeAsync(2200)
    expect(w.text()).toContain('动作示意')
    expect(w.text()).not.toContain('为两位新人')
    w.unmount()
    expect(net).not.toHaveBeenCalled()
  })
})
