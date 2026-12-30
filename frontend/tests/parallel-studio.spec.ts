import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, nextTick } from 'vue'
import ProgramStudio from '@/components/programs/ProgramStudio.vue'
import ProgramReview from '@/components/programs/ProgramReview.vue'
import { collision, nextFree, project, splitScreen, withoutClip } from '@/components/programs/editing'
import { clipsFor, groupOf } from '@/components/programs/tracks'
import { useProgramPlayer, type ProgramPlayer } from '@/components/programs/useProgramPlayer'
import { api, type ProgramItem, type ProgramRecord } from '@/services/api'

const dance: ProgramItem = { type: 'dance', label: '迎宾舞', gesture_id: 'welcome_dance_01', motion_sec: 46, estimated_sec: 46 }
const voice: ProgramItem = { type: 'speech', label: '开场', text: '欢迎', speech_sec: 1, estimated_sec: 1 }
const face: ProgramItem = { type: 'expression', label: '微笑', expression_id: 'smile', duration_sec: 2, estimated_sec: 2 }
const source: ProgramRecord = {
  name: '多轨节目', program_id: 'mock', theme: 'custom', description: '', review_state: 'manual', revision: 2,
  has_motion: true, has_wait: false, duration_sec: 46, items: [dance]
}
const props = {
  source, templates: [], gestures: [], screens: [], startBlocked: false,
  dances: [{ id: 'welcome_dance_01', label: '放克派对迎宾舞', duration_sec: 46, clearance_m: 2 }]
}
function studio(items?: ProgramItem[]) {
  return mount(ProgramStudio, { attachTo: document.body, props: { ...props, source: items ? { ...source, items } : null } })
}
const onLane = (key: string) => `.track-lane[data-track=${key}] .track-clip`
beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', vi.fn())
  vi.spyOn(api, 'previewProgram').mockImplementation(async draft => {
    const items = draft.items.map(s => project(s, new Map([['welcome_dance_01',46]])))
    return { ok: true, program: { ...source, ...draft, items, duration_sec: items.reduce((t,p) => t + (p.estimated_sec ?? 0), 0) } }
  })
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('并行编排', () => {
  it('starts empty, allows the last clip to be deleted and protects text entry from shortcuts', async () => {
    const w = studio()
    await vi.advanceTimersByTimeAsync(300)
    expect(api.previewProgram).not.toHaveBeenCalled()
    expect(w.get('[data-testid=studio-save]').attributes('disabled')).toBeDefined()
    await w.get('[aria-label="插入语音播报"]').trigger('click')
    await w.get('textarea').trigger('keydown', { key: 'Backspace' })
    expect(w.findAll('.cue-name')).toHaveLength(1)
    await w.get('.track-clip').trigger('click')
    await w.get('.track-clip').trigger('keydown', { key: 'Delete' })
    expect(w.find('.empty-timeline').exists()).toBe(true)
    await w.get('.empty-timeline button').trigger('click')
    expect(w.findAll('.track-clip')).toHaveLength(1)
    await w.get('.p2-inspector .danger').trigger('click')
    expect(w.find('.empty-timeline').exists()).toBe(true)
    await w.get('[aria-label="撤销"]').trigger('click')
    await w.get('[aria-label="删除环节"]').trigger('click')
    expect(w.find('.empty-timeline').exists()).toBe(true)
    expect(fetch).not.toHaveBeenCalled()
    w.unmount()
  })

  it('inserts repeated voice clips over a full dance, nudges the selected one and saves exactly the surviving clip', async () => {
    const update = vi.spyOn(api, 'updateProgram').mockResolvedValue({ ok: true, program: source })
    const w = studio([dance])
    await w.get('[aria-label="第 1 环节添加TTS"]').trigger('click')
    await w.get('textarea').setValue('第一句')
    await w.get('[aria-label="插入语音播报"]').trigger('click')
    await w.get('textarea').setValue('第二句')
    expect(w.findAll('.cue-name')).toHaveLength(1)
    expect(w.findAll(onLane('speech'))).toHaveLength(2)
    expect(w.get('[aria-label="TTS起点（秒）"]').element).toHaveProperty('value','1')
    await w.findAll(onLane('speech'))[1].trigger('keydown', { key: 'ArrowRight', shiftKey: true })
    expect(w.get('[aria-label="TTS起点（秒）"]').element).toHaveProperty('value','2')
    await w.findAll(onLane('speech'))[0].trigger('contextmenu', { clientX: 100, clientY: 100 })
    await w.findAll('[role=menuitem]').find(b => b.text() === '删除片段')!.trigger('click')
    expect(w.findAll(onLane('speech'))).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(200)
    expect(w.get('.time-readout').text()).toContain('00:46.0')
    expect(w.get('.robot-stage').text()).toContain('缺少动作轨迹，仅预览时长')
    await w.get('[data-testid=studio-save]').trigger('click')
    const saved = update.mock.calls[0][1]
    expect(saved.revision).toBe(2)
    expect(saved.items).toHaveLength(1)
    expect(saved.items[0].layers).toMatchObject([dance,{ text: '第二句', speech_delay_sec: 2 }])
    w.unmount()
  })

  it('moves a clip across cues, undoes in one step, groups and ungroups adjacent cues', async () => {
    const w = studio([dance, voice])
    const clip = w.get(onLane('speech'))
    const start = { pointerId: 2, button: 0, clientX: 46 * 36 + 10 }
    const end = { ...start, clientX: 8 * 36 + 10 }
    await clip.trigger('pointerdown', start)
    await clip.trigger('pointermove', end)
    await clip.trigger('pointerup', end)
    expect(w.findAll('.cue-name')).toHaveLength(1)
    expect(w.get('[aria-label="TTS起点（秒）"]').element).toHaveProperty('value','8')
    await w.get('[aria-label="撤销"]').trigger('click')
    expect(w.findAll('.cue-name')).toHaveLength(2)
    await w.findAll('.cue-name')[1].trigger('click')
    await w.findAll('button').find(b => b.text() === '与前段并行')!.trigger('click')
    expect(w.findAll('.cue-name')).toHaveLength(1)
    await w.findAll('button').find(b => b.text() === '拆为顺序')!.trigger('click')
    expect(w.findAll('.cue-name')).toHaveLength(2)
    w.unmount()
  })

  it('switches to existing lanes and never widens a clip deletion into a group deletion', async () => {
    const w = studio([groupOf([dance, voice, face, { ...voice, speech_delay_sec: 3, text: '再见' }])])
    expect(w.findAll('.track-clip.chosen')).toHaveLength(0)
    await w.get(onLane('motion')).trigger('click')
    await w.get('[aria-label="编辑TTS轨"]').trigger('click')
    expect(w.get('.p2-inspector textarea').element).toHaveProperty('value', '欢迎')
    await w.get('[aria-label="删除片段"]').trigger('click')
    expect(w.get(`${onLane('speech')}.chosen`).text()).toContain('再见')
    await w.get('.track-clip.chosen').trigger('keydown', { key: 'Delete' })
    expect(w.findAll(onLane('speech'))).toHaveLength(0)
    expect(w.findAll(onLane('screen'))).toHaveLength(1)
    expect(w.findAll(onLane('motion'))).toHaveLength(1)
    expect(w.findAll('.track-clip.chosen')).toHaveLength(1)
    w.unmount()
  })

  it('keeps manual holds and physical lane conflicts intact on cross-cue drops', async () => {
    const w = studio([dance, { type: 'wait', label: '导演放行' }, voice])
    const clip = w.get(onLane('speech'))
    const start = { pointerId: 3, button: 0, clientX: 46 * 36 + 56 }
    const end = { ...start, clientX: 180 }
    await clip.trigger('pointerdown', start)
    await clip.trigger('pointermove', end)
    await clip.trigger('pointerup', end)
    expect(w.findAll('.cue-name')).toHaveLength(3)
    expect(w.get('.timeline-selection').text()).toContain('不能跨过人工确认')
    expect(collision(groupOf([dance, { ...dance, motion_delay_sec: 6 }]))).toContain('动作轨已占用')
    expect(nextFree(groupOf([voice, { ...voice, speech_delay_sec: 2 }]), { ...voice, speech_sec: 2 }, 0)).toBe(3)
    w.unmount()
  })

  it('supports screen-only splitting at the ruler without duplicating a motion or overlapping screens', async () => {
    const cue = groupOf([dance, face])
    const w = studio([cue])
    await w.get(onLane('screen')).trigger('click')
    await w.get('.time-ruler').trigger('pointerdown',{ pointerId: 11, button: 0, clientX: 36 * 8 })
    await w.get('.time-ruler').trigger('pointerup',{ pointerId: 11, button: 0, clientX: 36 * 8 })
    await w.get('[aria-label="在播放头分割画面"]').trigger('click')
    expect(w.findAll(onLane('screen'))).toHaveLength(2)
    expect(w.findAll(onLane('motion'))).toHaveLength(1)
    expect(w.get('[aria-label="表情起点（秒）"]').element).toHaveProperty('value','8')
    await w.get('[aria-label="删除片段"]').trigger('click')
    expect(w.findAll(onLane('screen'))).toHaveLength(1)
    expect(splitScreen(cue, clipsFor(cue,46)[0], 4)).toBeUndefined()
    w.unmount()
  })

  it('only removes the chosen side of a banner cut and leaves its sibling and the voice intact', () => {
    const cut = { type: 'scene', text: '开场', asset_id: 'hotel_banner_welcome', expression_id: 'smile',
      expression_delay_sec: 2, screen_delay_sec: 1, duration_sec: 6, screen_end: 'timed' as const }
    expect(withoutClip(cut, 0, 'screen', true)).toMatchObject({ text: '开场', asset_id: cut.asset_id,
      expression_id: '', screen_delay_sec: 1, duration_sec: 2 })
    expect(withoutClip(cut, 0, 'screen', false)).toMatchObject({ text: '开场', asset_id: '',
      expression_id: 'smile', screen_delay_sec: 3, duration_sec: 4 })
  })

  it('scrubs across independent lines, screens and recorded motions on one rehearsal clock', async () => {
    const cue = groupOf([dance, voice, face, { ...voice, text: '下一句', speech_delay_sec: 4 },
      { ...face, expression_id: 'happy', screen_delay_sec: 3, screen_end: 'timed' },
      { type: 'gesture', gesture_id: 'hand_heart', motion_delay_sec: 46, motion_sec: 5, estimated_sec: 51 }])
    let player!: ProgramPlayer
    const w = mount(defineComponent({ setup() {
      player = useProgramPlayer(computed(() => ({ ...source, items: [cue], duration_sec: 51 })))
      return () => null
    } }))
    player.seek(0,false,4.2)
    expect(player.line.value).toBe('下一句')
    expect(player.screenAsset.value).toBe('hotel_expr_happy')
    expect(player.motionId.value).toBe('welcome_dance_01')
    player.seek(0,false,48.5)
    expect(player.motionId.value).toBe('hand_heart')
    expect(player.motionProgress.value).toBe(.5)
    expect(player.screenAsset.value).toBe('')
    player.seek(0,false,.5)
    expect(player.line.value).toBe('欢迎')
    expect(player.screenAsset.value).toBe('hotel_expr_smile')
    await nextTick()
    expect(fetch).not.toHaveBeenCalled()
    w.unmount()
  })

  it('shows every branch and fallback during human review', async () => {
    const record: ProgramRecord = { ...source, review_state: 'pending', items: [
      groupOf([dance, voice, { ...voice, text: '第二段台词', speech_delay_sec: 9 }, face])
    ] }
    vi.spyOn(api, 'reviewProgram').mockResolvedValue({ ok: true, program: record,
      preview_id: 'preview', static_items: [groupOf([face, { ...voice, text: '静态备用台词' }])] })
    const w = mount(ProgramReview, { props: { source: record } })
    await flushPromises()
    for (const text of ['第二段台词','9 秒后','放克派对迎宾舞','礼貌微笑','静态备用台词']) expect(w.text()).toContain(text)
    const approval = w.get('footer button.primary')
    expect(approval.text()).toContain('确认并返回节目库')
    expect(approval.attributes('disabled')).toBeDefined()
    w.unmount()
  })
})
