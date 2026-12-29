import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ProgramStudio from '@/components/programs/ProgramStudio.vue'
import ProgramRehearsal from '@/components/programs/ProgramRehearsal.vue'
import { draftOf, newDraft } from '@/components/programs/steps'
import { useTimeline } from '@/components/programs/useTimeline'
import { api, type ProgramPlan, type ProgramRecord } from '@/services/api'

const source: ProgramRecord = {
  ...newDraft(), program_id: 'hotel-show', review_state: 'manual', revision: 8,
  duration_sec: 5, has_motion: true, has_wait: true, items: [
    { type: 'speech', label: '开场', text: '请各位就座', estimated_sec: 1 },
    { type: 'wait', label: '司仪就绪', estimated_sec: 0 },
    { type: 'gesture', label: '致敬', gesture_id: 'wave_hands', estimated_sec: 4 }
  ]
}
const props = {
  source, templates: [], gestures: [{ id: 'wave_hands', label: '挥手致意', clearance_m: 2 }],
  dances: [], screens: [{ asset_id: 'hotel_expr_smile', label_zh: '微笑', group: '酒店表情', default_repeat: -1 }],
  startBlocked: false
}
const net = vi.fn()
beforeEach(() => {
  vi.stubGlobal('fetch', net)
  vi.spyOn(api, 'previewProgram').mockResolvedValue({ ok: true, program: source })
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  net.mockClear()
})

describe('编排工作台', () => {
  it('undoes typing groups, ordering and complete template replacement without changing the source', () => {
    const t = useTimeline(draftOf(source))
    t.patchStep({ text: '新' }, 'text')
    t.patchStep({ text: '新内容' }, 'text')
    t.undo()
    expect(t.current.value.text).toBe('请各位就座')
    t.redo()
    expect(t.current.value.text).toBe('新内容')
    t.insert('copy')
    t.patchStep({ text: '仅副本' })
    t.move(1, 3)
    expect(t.draft.value.items[3].text).toBe('仅副本')
    expect(t.draft.value.items[0].text).toBe('新内容')
    t.applyTemplate(newDraft())
    t.undo()
    expect(t.current.value.text).toBe('仅副本')
    expect(t.index.value).toBe(3)
    t.remove()
    expect(t.canRedo.value).toBe(false)
    expect(source.items[0].text).toBe('请各位就座')
    expect(t.draft.value.revision).toBe(8)
    for (let i = 0; i < 65; i++) t.insert('wait')
    expect(t.draft.value.items.length).toBe(60)
    for (let i = 0; i < 65; i++) t.remove()
    expect(t.draft.value.items.length).toBe(0)
    t.undo()
    expect(t.draft.value.items.length).toBe(1)
  })

  it('inserts before, duplicates, reorders by drag, saves a template and preserves optimistic revision on PUT', async () => {
    const create = vi.spyOn(api, 'createProgram').mockResolvedValue({ ok: true, program: { ...source, is_template: true } })
    const put = vi.spyOn(api, 'updateProgram').mockResolvedValue({ ok: true, program: source })
    const w = mount(ProgramStudio, { props })
    await w.get('select[aria-label="插入位置"]').setValue('before')
    await w.get('button[aria-label="插入倒计时合影"]').trigger('click')
    expect(w.get('li').text()).toContain('倒计时合影')
    await w.get('input[type=number]').setValue(7)
    await w.get('button[aria-label="复制环节"]').trigger('click')
    await w.get('button[aria-label="撤销"]').trigger('click')
    expect(w.findAll('li')).toHaveLength(4)
    await w.get('button[aria-label="重做"]').trigger('click')
    expect(w.findAll('li')).toHaveLength(5)
    await w.get('button[aria-label="删除环节"]').trigger('click')
    await w.findAll('li')[0].trigger('dragstart')
    await w.findAll('li')[3].trigger('drop')
    expect(w.findAll('li')[3].text()).toContain('7 秒')
    await w.findAll('button').find(b => b.text() === '另存为预设')!.trigger('click')
    await flushPromises()
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ is_template: true }))
    expect(create.mock.calls[0][0].revision).toBeUndefined()
    expect(w.emitted('saved')).toBeUndefined()
    await w.get('[data-testid=studio-save]').trigger('click')
    expect(put).toHaveBeenCalledWith(source.program_id, expect.objectContaining({ revision: 8, is_template: false }))
    expect(put.mock.calls[0][1].items[3].countdown_sec).toBe(7)
    w.unmount()
  })

  it('uses a template as a new non-template program and guards against losing changes', async () => {
    const create = vi.spyOn(api, 'createProgram').mockResolvedValue({ ok: true, program: source })
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const w = mount(ProgramStudio, { props: { ...props, source: { ...source, is_template: true }, asCopy: true } })
    await w.get('input[aria-label="节目名称"]').setValue('复制后的节目')
    await w.get('button[aria-label="返回节目库"]').trigger('click')
    expect(confirm).toHaveBeenCalled()
    expect(w.emitted('close')).toBeUndefined()
    await w.get('[data-testid=studio-save]').trigger('click')
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ name: '复制后的节目', is_template: false }))
    expect(create.mock.calls[0][0].revision).toBeUndefined()
    w.unmount()
  })

  it('shows a compile error, and a late preview cannot overwrite a newer draft', async () => {
    vi.useFakeTimers()
    let finish!: (response: { ok: boolean; program: ProgramPlan }) => void
    vi.mocked(api.previewProgram).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
      .mockRejectedValueOnce(new Error('第 1 步 · 主持词不能为空'))
    const w = mount(ProgramStudio, { props })
    await vi.advanceTimersByTimeAsync(260)
    await w.get('textarea').setValue('')
    await vi.advanceTimersByTimeAsync(260)
    finish({ ok: true, program: source })
    await flushPromises()
    expect(w.get('[role=alert]').text()).toContain('第 1 步')
    expect(w.text()).not.toContain('编排校验通过')
    w.unmount()
  })
})

describe('独立模拟彩排', () => {
  it('uses only preview compilation from unsaved work, with no start, control, TTS or motion requests', async () => {
    const w = mount(ProgramStudio, { props })
    await w.get('textarea').setValue('新的开场')
    await w.findAll('button').find(b => b.text() === '模拟彩排')!.trigger('click')
    await flushPromises()
    expect(vi.mocked(api.previewProgram).mock.calls[0][0].items[0].text).toBe('新的开场')
    expect(w.get('[data-testid=rehearsal]').exists()).toBe(true)
    await w.get('[data-testid=rehearsal-play]').trigger('click')
    await w.get('button[aria-label="返回编排或节目库"]').trigger('click')
    expect(w.get('textarea').element.value).toBe('新的开场')
    expect(net).not.toHaveBeenCalled()
    w.unmount()
  })

  it('pauses local time, holds for a director, then completes at the selected speed', async () => {
    vi.useFakeTimers()
    const w = mount(ProgramRehearsal, { props: { plan: source } })
    const button = w.get('[data-testid=rehearsal-play]')
    await button.trigger('click')
    await vi.advanceTimersByTimeAsync(400)
    await button.trigger('click')
    await vi.advanceTimersByTimeAsync(5000)
    expect(button.text()).toContain('继续彩排')
    await button.trigger('click')
    await vi.advanceTimersByTimeAsync(3000)
    expect(button.text()).toContain('确认并继续')
    await w.get('select').setValue(8)
    await button.trigger('click')
    await vi.advanceTimersByTimeAsync(750)
    expect(w.text()).toContain('本场彩排已结束')
    expect(w.get('[role=progressbar]').attributes('aria-valuenow')).toBe('100')
    await button.trigger('click')
    expect(w.text()).toContain('彩排中')
    w.unmount()
    expect(vi.getTimerCount()).toBe(0)
    expect(net).not.toHaveBeenCalled()
  })

  it('waits for the photo prompt before presenting its corresponding bundled clip', async () => {
    vi.useFakeTimers()
    const plan = { ...source, items: [{ type: 'countdown_photo', countdown_sec: 5, prompt_sec: 2, prompt_text: '看镜头', estimated_sec: 7 }] }
    const w = mount(ProgramRehearsal, { props: { plan } })
    await w.get('[data-testid=rehearsal-play]').trigger('click')
    expect(w.text()).toContain('看镜头')
    expect(w.find('video').exists()).toBe(false)
    await vi.advanceTimersByTimeAsync(2100)
    expect(w.get('video').attributes('src')).toContain('hotel_p2_countdown_5/emoticon.mp4')
    await vi.advanceTimersByTimeAsync(5100)
    expect(w.text()).toContain('本场彩排已结束')
    expect(net).not.toHaveBeenCalled()
    w.unmount()
  })
})
