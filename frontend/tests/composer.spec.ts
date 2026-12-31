import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ProgramComposer from '@/components/programs/ProgramComposer.vue'
import ProgramReview from '@/components/programs/ProgramReview.vue'
import ProgramStudio from '@/components/programs/ProgramStudio.vue'
import { api, type ProgramRecord } from '@/services/api'

const draft: ProgramRecord = {
  name: '南湖相聚', theme: 'wedding', description: '仪式交接', revision: 3, review_state: 'pending',
  program_id: 'demo', duration_sec: 8, has_motion: true, has_wait: true, items: [
    { type: 'scene', label: '开场致意', lang: 'zh', text: '各位亲友，欢迎光临。', expression_id: 'love',
      asset_id: 'hotel_banner_wedding', expression_delay_sec: 2, gesture_id: 'hand_heart', estimated_sec: 5,
      static_text: '愿大家喜乐常在。' },
    { type: 'wait', label: '摄影师确认', estimated_sec: 0 },
    { type: 'countdown_photo', label: '合影', countdown_sec: 3, prompt_text: '请看镜头。', estimated_sec: 3 }
  ]
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('AI 编排', () => {
  it('keeps the empty and unconfigured states inert', async () => {
    const generate = vi.spyOn(api, 'generateProgram')
    const w = mount(ProgramComposer, { props: { available: false } })
    expect(w.get('[role=alert]').text()).toContain('尚未配置')
    expect(w.get('button.primary').attributes('disabled')).toBeDefined()
    await w.get('textarea').setValue('不可提交的演出需求')
    await w.get('form').trigger('submit')
    expect(generate).not.toHaveBeenCalled()
    w.unmount()
  })

  it('submits once, keeps the brief on failure, and emits only an editable pending draft', async () => {
    const generate = vi.spyOn(api, 'generateProgram').mockRejectedValueOnce(new Error('模型未返回完整的节目单'))
      .mockResolvedValue({ ok: true, program: draft })
    const w = mount(ProgramComposer, { props: { available: true } })
    await w.findAll('button').find(b => b.text().includes('大堂双语迎宾'))!.trigger('click')
    const text = w.get('textarea').element.value
    expect(text).toContain('双语迎宾')
    const form = w.get('form')
    await Promise.all([form.trigger('submit'), form.trigger('submit')])
    await flushPromises()
    expect(generate).toHaveBeenCalledTimes(1)
    expect(w.get('[role=alert]').text()).toContain('未返回完整')
    expect(w.get('textarea').element.value).toBe(text)
    await form.trigger('submit')
    await flushPromises()
    await w.get('[data-testid="composer-review-btn"]').trigger('click')
    expect(w.emitted('generated')).toEqual([[draft]])
    w.unmount()
  })

  it.each(['pending', 'approved'] as const)('never offers direct execution, copying or template export in a %s editor', async review_state => {
    const update = vi.spyOn(api, 'updateProgram').mockResolvedValue({ ok: true, program: draft })
    const w = mount(ProgramStudio, { props: {
      source: { ...draft, review_state }, templates: [], gestures: [], dances: [], screens: [], startBlocked: false
    } })
    expect(w.text()).not.toContain('保存并演出')
    expect(w.text()).not.toContain('另存为预设')
    expect(w.text()).toContain('保存并预览确认')
    await w.get('[data-testid=studio-save]').trigger('click')
    expect(update).toHaveBeenCalledWith('demo', expect.objectContaining({ revision: 3 }))
    expect(w.emitted('saved')).toEqual([[draft, false]])
    w.unmount()
  })

  it('renders all spoken text and channels and makes approval a separate non-playing operation', async () => {
    const start = vi.spyOn(api, 'startProgram')
    const schedule = vi.spyOn(api, 'scheduleProgram')
    vi.spyOn(api, 'reviewProgram').mockResolvedValue({ ok: true, program: draft, preview_id: 'one' })
    const approved = { ...draft, review_state: 'approved' as const, revision: 4 }
    const approve = vi.spyOn(api, 'approveProgram').mockResolvedValue({ ok: true, program: approved })
    const w = mount(ProgramReview, { props: { source: draft } })
    await flushPromises()
    for (const text of ['请看镜头。', '各位亲友，欢迎光临。', '婚宴喜庆主题屏', '比心祝福', '比心礼仪',
      '2 秒后切换', '摄影师确认', '3 秒倒计时', '版本 3', '两米净空']) expect(w.text()).toContain(text)
    expect(w.text()).not.toContain('愿大家喜乐常在。')
    expect(w.text()).not.toContain('静态演出')
    expect(w.get('button.primary').attributes('disabled')).toBeDefined()
    await w.get('[type=checkbox]').setValue(true)
    await w.get('button.primary').trigger('click')
    expect(approve).toHaveBeenCalledWith(draft, 'one')
    expect(w.emitted('approved')).toEqual([[approved]])
    expect(start).not.toHaveBeenCalled()
    expect(schedule).not.toHaveBeenCalled()
    w.unmount()
  })

  it('resets consent and obtains a new preview after rejection', async () => {
    const review = vi.spyOn(api, 'reviewProgram').mockResolvedValue({ ok: true, program: draft, preview_id: 'old' })
    vi.spyOn(api, 'approveProgram').mockResolvedValue({ ok: false, detail: '预览已过期' })
    const w = mount(ProgramReview, { props: { source: draft } })
    await flushPromises()
    await w.get('[type=checkbox]').setValue(true)
    await w.get('button.primary').trigger('click')
    await flushPromises()
    expect(w.get('[role=alert]').text()).toContain('过期')
    expect(w.emitted('approved')).toBeUndefined()
    review.mockResolvedValue({ ok: true, program: draft, preview_id: 'fresh' })
    await w.get('footer button').trigger('click')
    await flushPromises()
    expect(w.get('button.primary').attributes('disabled')).toBeDefined()
    expect(review).toHaveBeenCalledTimes(2)
    w.unmount()
  })
})
