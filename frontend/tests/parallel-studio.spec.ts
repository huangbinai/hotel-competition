import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ProgramStudio from '@/components/programs/ProgramStudio.vue'
import { api, type ProgramDraft, type ProgramPlan, type ProgramRecord } from '@/services/api'

const compileLocal = (draft: ProgramDraft): ProgramPlan => ({
  ...draft,
  items: draft.items.map(s => ({ ...s, estimated_sec: s.type === 'wait' ? 0 : s.duration_sec || 4 })),
  duration_sec: draft.items.reduce((sum, s) => sum + (s.type === 'wait' ? 0 : s.duration_sec || 4), 0),
  has_motion: draft.items.some(s => Boolean(s.gesture_id)),
  has_wait: draft.items.some(s => s.type === 'wait')
})

const props = {
  gestures: [
    { id: 'bow_welcome', label: '轻躬身礼', duration_sec: 11.6, clearance_m: 2 },
    { id: 'photo_pose', label: '合影比心', duration_sec: 5, clearance_m: 2 }
  ],
  dances: [{ id: 'welcome_dance_01', label: '放克派对迎宾舞', duration_sec: 46, clearance_m: 2 }],
  screens: [
    { asset_id: 'hotel_expr_smile', group: '酒店表情', label_zh: '礼貌微笑', default_repeat: -1 },
    { asset_id: 'hotel_banner_welcome', group: '主题横幅', label_zh: '大堂迎宾主题屏', default_repeat: -1 },
    { asset_id: 'hotel_photo_countdown_321', group: '合影倒计时', label_zh: '合影倒计时 3-2-1', default_repeat: 1 }
  ],
  startBlocked: false
}

const source: ProgramRecord = {
  program_id: 'p1', name: '自由编排', theme: 'custom', description: '', revision: 2,
  review_state: 'manual', duration_sec: 0, has_motion: false, has_wait: false, items: []
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', vi.fn())
  vi.spyOn(api, 'previewProgram').mockImplementation(async draft => ({ ok: true, program: compileLocal(draft) }))
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('自由三轨并行编排', () => {
  it('starts empty, inserts a dance plus overlapping voice clips, nudges and saves with full-body preview', async () => {
    const update = vi.spyOn(api, 'updateProgram').mockResolvedValue({ ok: true, program: { ...source, revision: 3 } })
    const w = mount(ProgramStudio, { attachTo: document.body, props: { ...props, source } })
    expect(w.findAll('.track-clip')).toHaveLength(0)

    // Insert full-body dance from 动作 tab
    await w.findAll('.p2-library [aria-pressed]').find(b => b.text() === '动作')!.trigger('click')
    await w.findAll('.p2-library .media-card').find(b => b.text().includes('放克派对迎宾舞'))!.trigger('click')
    await vi.advanceTimersByTimeAsync(200)
    await flushPromises()
    expect(w.get('.robot-stage').text()).toContain('放克派对迎宾舞 · 动作示意 · 全身轨迹采样')

    // Insert two voice clips from 语音 tab; second automatically places after first without overwriting dance
    await w.findAll('.p2-library [aria-pressed]').find(b => b.text() === '语音')!.trigger('click')
    await w.get('.p2-library textarea').setValue('第一句')
    await w.findAll('.p2-library button').find(b => b.text().includes('添加到播放头'))!.trigger('click')
    await w.get('.p2-library textarea').setValue('第二句')
    await w.findAll('.p2-library button').find(b => b.text().includes('添加到播放头'))!.trigger('click')
    expect(w.findAll('[data-track="speech"] .track-clip')).toHaveLength(2)

    // Keyboard nudge second voice clip right by 1s (Shift+ArrowRight)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', shiftKey: true, bubbles: true }))
    await flushPromises()
    expect(w.get('[aria-label="语音起点（秒）"]').element).toHaveProperty('value', '2')

    // Delete first voice clip via timeline toolbar
    await w.findAll('[data-track="speech"] .track-clip')[0].trigger('pointerdown', { button: 0, pointerId: 1, clientX: 5 })
    await w.findAll('[data-track="speech"] .track-clip')[0].trigger('pointerup', { button: 0, pointerId: 1, clientX: 5 })
    await w.get('[aria-label="删除选中项"]').trigger('click')
    expect(w.findAll('[data-track="speech"] .track-clip')).toHaveLength(1)

    await vi.advanceTimersByTimeAsync(200)
    await flushPromises()
    await w.get('[data-testid="studio-save"]').trigger('click')
    await flushPromises()
    const saved = update.mock.calls[0][1]
    expect(saved.revision).toBe(2)
    expect(saved.items).toHaveLength(1)
    expect(saved.items[0].type).toBe('parallel')
    expect(saved.items[0].layers).toHaveLength(2)
    w.unmount()
  })

  it('inserts the one-click photo combo and pause markers cleanly on the continuous timeline', async () => {
    const w = mount(ProgramStudio, { attachTo: document.body, props: { ...props, source } })
    // Insert photo combo from 语音 tab
    await w.findAll('.p2-library [aria-pressed]').find(b => b.text() === '语音')!.trigger('click')
    await w.findAll('.p2-library button').find(b => b.text().includes('一键插入合影组合'))!.trigger('click')
    expect(w.findAll('.track-clip')).toHaveLength(3)
    expect(w.findAll('[data-track="screen"] .track-clip')).toHaveLength(1)
    expect(w.findAll('[data-track="speech"] .track-clip')).toHaveLength(1)
    expect(w.findAll('[data-track="motion"] .track-clip')).toHaveLength(1)

    // Insert a pause marker via timeline toolbar and edit its role
    await w.get('[aria-label="插入暂停点"]').trigger('click')
    expect(w.findAll('.pause-flag')).toHaveLength(1)
    expect(w.text()).toContain('暂停标记')
    await w.get('.p2-inspector select').setValue('photo')
    expect(w.get('.pause-badge').text()).toContain('摄影师')

    // Delete pause marker cleanly
    await w.get('[aria-label="删除选中项"]').trigger('click')
    expect(w.findAll('.pause-flag')).toHaveLength(0)
    w.unmount()
  })
})
