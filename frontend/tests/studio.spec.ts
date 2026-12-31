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

const source: ProgramRecord = {
  program_id: 'p1', name: '迎宾仪式', theme: 'lobby_activity', description: '大堂开场', revision: 2,
  review_state: 'manual', duration_sec: 8, has_motion: true, has_wait: false,
  items: [
    { type: 'head_screen', label: '迎宾屏', asset_id: 'hotel_banner_welcome', duration_sec: 4, screen_end: 'timed', estimated_sec: 4 },
    { type: 'speech', label: '欢迎词', text: '欢迎光临', lang: 'zh', speech_sec: 2, estimated_sec: 2 },
    { type: 'gesture', label: '鞠躬', gesture_id: 'bow_welcome', motion_sec: 2, estimated_sec: 2 }
  ]
}

const props = {
  source,
  gestures: [{ id: 'bow_welcome', label: '轻躬身礼', duration_sec: 11.6, clearance_m: 2 }],
  dances: [{ id: 'welcome_dance_01', label: '放克派对迎宾舞', duration_sec: 46, clearance_m: 2 }],
  screens: [
    { asset_id: 'hotel_banner_welcome', group: '主题横幅', label_zh: '大堂迎宾主题屏', default_repeat: -1 },
    { asset_id: 'hotel_expr_smile', group: '酒店表情', label_zh: '礼貌微笑', default_repeat: -1 },
    { asset_id: 'hotel_photo_countdown_321', group: '合影倒计时', label_zh: '合影倒计时 3-2-1', default_repeat: 1 }
  ],
  startBlocked: false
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

describe('剪映式编排工作台', () => {
  it('supports unified media tabs, editing clip props, undo/redo, and optimistic revision PUT', async () => {
    const update = vi.spyOn(api, 'updateProgram').mockResolvedValue({ ok: true, program: { ...source, revision: 3 } })
    const w = mount(ProgramStudio, { props })
    await vi.advanceTimersByTimeAsync(200)
    await flushPromises()

    // Old UI elements must be completely gone
    for (const removed of ['多通道同步', '另存为预设', '与前段并行', '拆为顺序', '静态演出备用台词', '交还司仪', '触发方式', '编排建议']) {
      expect(w.text()).not.toContain(removed)
    }

    // Add an expression from unified 画面 tab
    await w.findAll('.p2-library .media-card').find(b => b.text().includes('礼貌微笑'))!.trigger('click')
    await w.find('[aria-label="画面时长（秒）"]').setValue(5)
    expect(w.get('[aria-label="撤销"]').attributes('disabled')).toBeUndefined()

    // Switch to 动作 tab and verify gestures & dances live together
    await w.findAll('.p2-library [aria-pressed]').find(b => b.text() === '动作')!.trigger('click')
    expect(w.text()).toContain('礼仪与指引')
    expect(w.text()).toContain('迎宾舞蹈')
    expect(w.text()).toContain('放克派对迎宾舞')

    // Undo restores previous clip duration
    await w.get('[aria-label="撤销"]').trigger('click')
    expect(w.get('[aria-label="画面时长（秒）"]').element).toHaveProperty('value', '3')

    // Redo brings 5 back
    await w.get('[aria-label="重做"]').trigger('click')
    expect(w.get('[aria-label="画面时长（秒）"]').element).toHaveProperty('value', '5')

    await w.get('[data-testid="studio-save"]').trigger('click')
    await flushPromises()
    expect(update).toHaveBeenCalledWith('p1', expect.objectContaining({ revision: 2, is_template: false }))
    expect(w.emitted('saved')).toBeTruthy()
    w.unmount()
  })

  it('creates a copy from a built-in preset without forwarding revision', async () => {
    const create = vi.spyOn(api, 'createProgram').mockResolvedValue({ ok: true, program: source })
    const w = mount(ProgramStudio, { props: { ...props, source: { ...source, is_template: true }, asCopy: true } })
    await vi.advanceTimersByTimeAsync(200)
    await w.get('[data-testid="studio-save"]').trigger('click')
    await flushPromises()
    expect(create).toHaveBeenCalledTimes(1)
    expect(create.mock.calls[0][0].revision).toBeUndefined()
    w.unmount()
  })

  it('surfaces a compile error and ignores stale preview responses', async () => {
    let failOld!: (e: Error) => void
    vi.spyOn(api, 'previewProgram')
      .mockImplementationOnce(() => new Promise((_, reject) => { failOld = reject }))
      .mockImplementation(async draft => ({ ok: true, program: compileLocal(draft) }))
    const w = mount(ProgramStudio, { props })
    await vi.advanceTimersByTimeAsync(200)
    // Trigger a newer edit while the first preview is still in flight
    await w.get('[aria-label="节目名称"]').setValue('新迎宾')
    await vi.advanceTimersByTimeAsync(200)
    await flushPromises()
    failOld(new Error('旧请求失败'))
    await flushPromises()
    expect(w.find('[role=alert]').exists()).toBe(false)

    vi.spyOn(api, 'previewProgram').mockRejectedValueOnce(new Error('校验失败测试'))
    await w.get('[aria-label="节目名称"]').setValue('再改一次')
    await vi.advanceTimersByTimeAsync(200)
    await flushPromises()
    expect(w.get('[role=alert]').text()).toContain('校验失败测试')
    w.unmount()
  })

  it('opens fullscreen rehearsal from the 3D preview expand icon without any control requests', async () => {
    const w = mount(ProgramStudio, { props })
    await vi.advanceTimersByTimeAsync(200)
    await flushPromises()
    await w.get('[aria-label="放大预览"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="rehearsal-play"]').exists()).toBe(true)
    expect(fetch).not.toHaveBeenCalled()
    w.unmount()
  })
})
