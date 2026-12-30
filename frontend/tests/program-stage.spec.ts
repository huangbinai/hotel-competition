import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import App from '@/App.vue'
import dashboardRouter from '@/router'
import ProgramDirector from '@/components/programs/ProgramDirector.vue'
import ProgramPreflight from '@/components/programs/ProgramPreflight.vue'
import ProgramRehearsal from '@/components/programs/ProgramRehearsal.vue'
import ProgramDiagnostics from '@/components/programs/ProgramDiagnostics.vue'
import ProgramReview from '@/components/programs/ProgramReview.vue'
import ProgramSchedules from '@/components/programs/ProgramSchedules.vue'
import { stepChipLabel } from '@/components/programs/steps'
import { __resetBotStateForTests, openEstopKey } from '@/composables/useBotState'
import { api, type ProgramLive, type ProgramRecord, type ProgramPreflight as Report } from '@/services/api'

const show: ProgramRecord = {
  name: '婚宴示例', program_id: 'wedding', theme: 'wedding', revision: 3, review_state: 'manual', description: '',
  has_wait: true, has_motion: true, duration_sec: 31, static_duration_sec: 7, fallback_duration_sec: 31,
  items: [
    { type: 'dance', label: '开场舞', gesture_id: 'wedding_celebration_01', estimated_sec: 28 },
    { type: 'wait', label: '确认构图', wait_role: 'photo', wait_mode: 'required', estimated_sec: 0 },
    { type: 'speech', label: '收尾', text: '交给司仪。', estimated_sec: 3 }
  ],
  static_items: [
    { type: 'speech', label: '开场舞', text: '请大家一起祝福新人！', estimated_sec: 4 },
    { type: 'wait', label: '确认构图', wait_role: 'photo', wait_mode: 'required', estimated_sec: 0 },
    { type: 'speech', label: '收尾', text: '交给司仪。', estimated_sec: 3 }
  ]
}
const live: ProgramLive = {
  owner_id: 'today', version: 1, status: 'waiting', controls: ['confirm', 'skip'], step_type: 'wait',
  wait_role: 'photo', step_label: '确认构图', step_number: 2, total_steps: 3, next_label: '收尾',
  next_line: '交给司仪。', photo_next: true, remaining_sec: 3, static_mode: false
}
const report: Report = {
  ok: true, ready: true, needs_supervision: true, static_mode: false, revision: 3, mock: false,
  checks: [{ key: 'clearance', title: '2 米净空', detail: '最近障碍物 3 米', ok: true, required: true }]
}

beforeEach(() => {
  vi.stubGlobal('WebSocket', vi.fn(() => ({ close: vi.fn() })))
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ alerts: [], active_task: null }) })))
})
afterEach(() => {
  __resetBotStateForTests()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('现场导演与安全复核', () => {
  it('keeps readable stage names on compact cards and preserves role labels for holds', () => {
    expect(stepChipLabel({ type: 'scene', label: '庆典舞或宾客接话' })).toBe('庆典舞或宾客接话')
    expect(stepChipLabel({ type: 'scene', label: '邀请全体宾客一起看向主镜头' })).toBe('邀请全体宾客一起…')
    expect(stepChipLabel(show.items[1])).toBe('摄影师确认')
  })

  it('hides unsafe legacy skip, exposes the existing emergency dialog and keeps optional holds skippable', async () => {
    const poll = vi.spyOn(api, 'getProgramLive').mockResolvedValue({ active: live })
    const emergency = vi.fn()
    const w = mount(ProgramDirector, { global: { provide: { [openEstopKey as symbol]: emergency } } })
    await flushPromises()
    expect(w.text()).toContain('摄影师 · 必需确认，不可跳过')
    expect(w.text()).not.toContain('跳过本步')
    await w.findAll('button').find(b => b.text() === '全屏导演台')!.trigger('click')
    await w.findAll('button').find(b => b.text() === '紧急急停')!.trigger('click')
    expect(emergency).toHaveBeenCalledOnce()
    poll.mockResolvedValue({ active: { ...live, version: 2, wait_mode: 'optional' } })
    await w.vm.load()
    expect(w.text()).toContain('普通等待，可跳过')
    expect(w.text()).toContain('跳过后立即进入下一步')
    expect(w.text()).toContain('跳过本步')
    w.unmount()
  })

  it('requires supervision again after refresh and expires a previously successful inspection', async () => {
    vi.useFakeTimers()
    vi.spyOn(api, 'getProgramPreflight').mockResolvedValue(report)
    const w = mount(ProgramPreflight, { props: { program: show, initialStatic: false, blocked: false, starting: false } })
    await flushPromises()
    const start = () => w.get('footer button.primary')
    expect(start().attributes('disabled')).toBeDefined()
    await w.get('input').setValue(true)
    expect(start().attributes('disabled')).toBeUndefined()
    await w.get('footer button').trigger('click')
    await flushPromises()
    expect(start().attributes('disabled')).toBeDefined()
    await w.get('input').setValue(true)
    await vi.advanceTimersByTimeAsync(30001)
    expect(start().attributes('disabled')).toBeDefined()
    expect(w.text()).toContain('重新检查')
    expect(w.emitted('start')).toBeUndefined()
    w.unmount()
  })

  it('ignores an out-of-order preflight after switching modes and never starts on its own', async () => {
    let resolve!: (value: Report) => void
    vi.spyOn(api, 'getProgramPreflight').mockReturnValueOnce(new Promise(r => { resolve = r }))
      .mockResolvedValue({ ...report, static_mode: true, needs_supervision: false })
    const w = mount(ProgramPreflight, { props: { program: show, initialStatic: false, blocked: false, starting: false } })
    await w.findAll('[role=group] button')[1].trigger('click')
    await flushPromises()
    resolve(report)
    await flushPromises()
    expect(w.text()).toContain('仍会向设备下发')
    expect(w.text()).not.toContain('全程监护')
    expect(w.emitted('start')).toBeUndefined()
    await w.get('footer button.primary').trigger('click')
    expect(w.emitted('start')).toEqual([[true, false]])
    w.unmount()
  })

  it('keeps playback paused at the same cue, computes handoff differences, and never dispatches', async () => {
    const w = mount(ProgramRehearsal, { props: { plan: show } })
    await w.get('[data-testid=rehearsal-play]').trigger('click')
    await w.findAll('[aria-label="彩排版本"] button')[1].trigger('click')
    expect(w.text()).toContain('已暂停')
    expect(w.text()).toContain('请大家一起祝福新人！')
    expect(w.text()).toContain('约 4 秒处')
    expect(w.text()).toContain('静态版提前 24 秒')
    await w.findAll('[aria-label="彩排环节"] button')[1].trigger('click')
    await w.findAll('[aria-label="彩排版本"] button')[0].trigger('click')
    expect(w.text()).toContain('摄影师 · 必需确认')
    expect(w.text()).not.toContain('跳过本步')
    expect(fetch).not.toHaveBeenCalled()
    w.unmount()
  })

  it('shows the actual host handoff, independently of the change in overall duration', async () => {
    const host = { ...show.items[2], handoff_role: 'host' as const, label: '请主持人登场', estimated_sec: 11.58 }
    const gala = { ...show, duration_sec: 32.58, static_duration_sec: 8.5,
      items: [show.items[1], { ...show.items[0], estimated_sec: 21 }, host],
      static_items: [show.items[1], { ...show.static_items![0], estimated_sec: 3.8 }, { ...host, estimated_sec: 4.7 }] }
    const w = mount(ProgramRehearsal, { props: { plan: gala } })
    expect(w.text()).toContain('第 3 步 · 请主持人登场 · 约 21 秒处')
    expect(w.text()).toContain('静态版提前 17.2 秒')
    expect(w.text()).toContain('静态版结束提前 24.08 秒')
    await w.findAll('[aria-label="彩排版本"] button')[1].trigger('click')
    expect(w.text()).toContain('第 3 步 · 请主持人登场 · 约 3.8 秒处')
    w.unmount()
  })

  it('lets reviewers isolate differences without checking the approval box', async () => {
    const source = { ...show, review_state: 'pending' as const }
    vi.spyOn(api, 'reviewProgram').mockResolvedValue({ ok: true, program: source, preview_id: 'test-review' })
    const approve = vi.spyOn(api, 'approveProgram')
    const w = mount(ProgramReview, { props: { source } })
    await flushPromises()
    expect(w.get('ol').text()).toContain('摄影师 · 必需确认')
    const picker = w.get('[aria-label="审核版本"]')
    await picker.get('input').setValue(true)
    expect(w.findAll('ol li')).toHaveLength(1)
    expect(w.get('ol').text()).toContain('开场舞')
    await picker.findAll('button')[1].trigger('click')
    expect(w.get('ol').text()).toContain('请大家一起祝福新人！')
    expect(w.get('ol').text()).not.toContain('净空 ≥ 2 米')
    expect(w.get('footer button').attributes('disabled')).toBeDefined()
    expect(approve).not.toHaveBeenCalled()
    w.unmount()
  })

  it('refuses expired inspection even when browser timers have been suspended', async () => {
    vi.useFakeTimers()
    vi.spyOn(api, 'getProgramPreflight').mockResolvedValue({ ...report, needs_supervision: false })
    const w = mount(ProgramPreflight, { props: { program: show, initialStatic: false, blocked: false, starting: false } })
    await flushPromises()
    vi.setSystemTime(Date.now() + 31000)
    await w.get('footer button.primary').trigger('click')
    expect(w.emitted('start')).toBeUndefined()
    expect(w.text()).toContain('检查已超过 30 秒')
    w.unmount()
  })

  it('shows both scripts and changed lines without treating advice as approval', () => {
    const plan = { ...show, items: [...show.items.slice(0, 2), { ...show.items[2], text: '请司仪登场。' }],
      diagnostics: [{ step_number: 1, code: 'STAGE_READY', message: '核对净空' }] }
    const w = mount(ProgramDiagnostics, { props: { plan, previous: show, target: 45 } })
    expect(w.text()).toContain('1 处环节变化')
    expect(w.text()).toContain('交给司仪。')
    expect(w.text()).toContain('请司仪登场。')
    expect(w.text()).toContain('还差 14 秒')
    expect(w.text()).toContain('核对净空')
    w.unmount()
  })

  it('includes the selected buffer in the schedule estimate and request', async () => {
    vi.spyOn(api, 'getSchedules').mockResolvedValue({ schedules: [] })
    const save = vi.spyOn(api, 'scheduleProgram').mockRejectedValue(new Error('时段重叠'))
    const w = mount(ProgramSchedules, { props: { programs: [show] } })
    await flushPromises()
    await w.get('header button').trigger('click')
    expect(w.text()).toContain('冲突检查按约 91 秒')
    const field = w.findAll('label').find(label => label.text().includes('现场等待与转场预留'))!
    await field.get('select').setValue('120')
    expect(w.text()).toContain('冲突检查按约 151 秒')
    await w.get('form').trigger('submit')
    expect(save).toHaveBeenCalledWith(expect.objectContaining({ buffer_sec: 120 }))
    w.unmount()
  })
})

describe('只读现场提示屏', () => {
  it.each([
    ['host', '请等待摄影师确认构图', '准备就绪后，请向导演示意'],
    ['photo', '请核对构图，向导演示意', '请等待司仪示意']
  ])('directs only the responsible person on the %s display', async (role, photoPrompt, hostPrompt) => {
    vi.useFakeTimers()
    const history = createMemoryHistory()
    history.replace(`/programs/cues/${role}`)
    const router = createRouter({ history, routes: dashboardRouter.options.routes })
    const read = vi.spyOn(api, 'getProgramCues').mockResolvedValue({ active: live })
    const w = mount(App, { global: { plugins: [router] } })
    await router.isReady()
    await flushPromises()
    expect(w.get('h2').text()).toBe(photoPrompt)
    read.mockResolvedValue({ active: { ...live, wait_role: 'host' } })
    await vi.advanceTimersByTimeAsync(260)
    expect(w.get('h2').text()).toBe(hostPrompt)
    read.mockResolvedValue({ active: { ...live, transitioning: true } })
    await vi.advanceTimersByTimeAsync(260)
    expect(w.get('h2').text()).toBe('正在切换环节')
    expect(w.text()).not.toContain('下一句')
    w.unmount()
  })

  it.each(['photo', 'host'])('opens %s with one read-only endpoint and discards stale cues', async role => {
    vi.useFakeTimers()
    const history = createMemoryHistory()
    history.replace(`/programs/cues/${role}`)
    const router = createRouter({ history, routes: dashboardRouter.options.routes })
    const body = { active: { ...live, status: 'running', step_type: 'countdown_photo', countdown_left: 1, current_line: '请看镜头。' } }
    const fetcher = vi.fn().mockResolvedValueOnce({ ok: true, json: async () => body })
      .mockReturnValueOnce(new Promise(() => {}))
    vi.stubGlobal('fetch', fetcher)
    const w = mount(App, { global: { plugins: [router] } })
    await router.isReady()
    await flushPromises()
    expect(w.text()).toContain(role === 'photo' ? '按快门' : '请看镜头。')
    expect(w.findAll('button, a, form')).toHaveLength(0)
    expect(WebSocket).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1300)
    expect(w.text()).toContain('信号中断')
    expect(w.text()).not.toContain('按快门')
    expect(w.text()).not.toContain('请看镜头。')
    expect(fetcher.mock.calls.every(([path, options]) => path === '/api/programs/cues' && !options.method)).toBe(true)
    w.unmount()
  })

  it('opens ProgramReview on composer @generated and closes ClearanceBlockedModal on retry', async () => {
    const ProgramsView = (await import('@/views/ProgramsView.vue')).default
    vi.stubGlobal('WebSocket', undefined)
    vi.stubGlobal('fetch', vi.fn(async (url: string) => ({
      ok: true,
      json: async () => url.includes('/api/health')
        ? { mock: true, motion_paused: false }
        : { motion_paused: false, alerts: [], active_task: null, robot_telemetry: {} }
    })))
    vi.spyOn(api, 'getPrograms').mockResolvedValue({
      programs: [show], templates: [], gestures: [], dances: [], screens: []
    } as never)
    vi.spyOn(api, 'getProgramRuns').mockResolvedValue({ runs: [] } as never)
    vi.spyOn(api, 'getCatalog').mockResolvedValue({
      pois: [], gestures: [], dances: [], head_screens: []
    } as never)
    vi.spyOn(api, 'getProgramLive').mockResolvedValue({ active: null })
    vi.spyOn(api, 'reviewProgram').mockResolvedValue({ ok: true, program: show, preview_id: 'rev-1' })
    const startSpy = vi.spyOn(api, 'startProgram')
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/programs', component: ProgramsView }] })
    await router.push('/programs')
    await router.isReady()
    const w = mount(ProgramsView, { global: { plugins: [router] } })
    await flushPromises()
    await w.findAll('button').find(b => b.text().includes('AI'))?.trigger('click')
    await flushPromises()
    const composer = w.findComponent({ name: 'ProgramComposer' })
    expect(composer.exists()).toBe(true)
    composer.vm.$emit('generated', show)
    await flushPromises()
    expect(w.findComponent(ProgramReview).exists()).toBe(true)
    expect(startSpy).not.toHaveBeenCalled()
    w.unmount()
  })
})
