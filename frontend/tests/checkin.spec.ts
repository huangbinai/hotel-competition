import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import CheckinCompanion from '@/components/dispatch/CheckinCompanion.vue'
import CheckinHelpNotice from '@/components/CheckinHelpNotice.vue'
import CheckinSettingsPanel from '@/components/dispatch/CheckinSettingsPanel.vue'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import PmsView from '@/views/PmsView.vue'
import DashboardView from '@/views/DashboardView.vue'
import DispatchView from '@/views/DispatchView.vue'
import { __resetBotStateForTests, refreshNavigation, useBotState } from '@/composables/useBotState'
import { api, type CheckinSession, type CheckinSettings, type PmsTask } from '@/services/api'
import { formatHumanEvent } from '@/data/hotelCatalog'

const timestamp = '2026-12-29T20:00:00+08:00'
const base = '/api/checkin/sessions'
const defaults: CheckinSettings = { default_mode: 'quick', quick_sec: 15, assisted_sec: 60, revision: 1 }
const ticket: PmsTask = {
  id: 76, task_type: 'checkin_help', origin: 'checkin', assignee_type: 'front_desk', priority: 'urgent',
  status: 'dispatched', title: '一楼自助入住机 · 现场协助', detail: '宾客反馈核验遇到困难 · 日语'
}
let session: CheckinSession
let task: PmsTask
let revision: string
let hold: string | null
let currentVersion: number
let wrapper: VueWrapper
let writes: Array<{ url: string; body: Record<string, unknown>; revision?: string }>
let respond: (url: string) => Promise<unknown>
let stateExtras: Record<string, unknown>

function response(payload: unknown) {
  return { ok: true, status: 200, json: async () => payload, text: async () => JSON.stringify(payload) }
}

function mockApi() {
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      const body = JSON.parse(String(init.body || '{}'))
      writes.push({ url, body, revision: (init.headers as Record<string, string>)['X-Pms-Revision'] })
      if (url.endsWith('/start')) task.status = 'in_progress'
      if (url.endsWith('/complete')) task.status = 'completed'
      return response(await respond(url))
    }
    if (url === base) return response({ sessions: [{ ...session }], settings: { ...defaults } })
    if (url === '/api/state') return response({
      ...stateExtras,
      robot_status: { online: true }, motion_revision: revision, dashboard_motion_pending: false, motion_paused: false,
      motion_safety: { ok: true, battery_min_pct: 80, battery_threshold_pct: 15 },
      privacy_session_id: hold, privacy_stop_unconfirmed: !!session.stop_unconfirmed,
      robot_telemetry: { ok: true, charging: false, estop: false, battery_pct: 80, pose: { floor: '1F' }, localization_ok: true },
      active_task: session.status !== 'active' ? null : {
        kind: 'checkin', session_id: session.session_id, checkin_version: currentVersion, step: session.step
      }
    })
    if (url.startsWith('/api/pms/overview')) return response({
      rooms: [], bookings: [], forecast: [], source_revision: 'staff-ledger', staff_tasks_supported: true,
      stats: { total_rooms: 225, mode: 'demo_225', occupancy_rate: 0.2 }, tasks: [{ ...task }]
    })
    if (url.startsWith('/api/pms/tasks?')) {
      const query = new URLSearchParams(url.split('?')[1])
      expect(query.get('origin')).toBe('checkin')
      const tasks = task.status === 'completed' ? [] : [{ ...task }]
      return response({ source_revision: 'staff-ledger', tasks, total: tasks.length })
    }
    if (url.startsWith('/api/alerts')) return response({ alerts: [] })
    if (url === '/api/catalog') return response({ pois: [], dining: [] })
    if (url === '/api/dashboard/summary') return response({ robot: { online: true, active_task: null, active_mode: 'IDLE' } })
    if (url === '/api/health') return response({ robot_online: true, motion_paused: false, proactive_muted: false })
    return response({})
  }))
}

async function routing(path = '/dispatch') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/dispatch', component: CheckinCompanion },
      { path: '/pms', component: PmsView }
    ]
  })
  await router.push(path)
  await router.isReady()
  return { plugins: [router] }
}

async function panel() {
  wrapper = mount(CheckinCompanion, { props: { visible: true, destination: '' }, global: await routing() })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  __resetBotStateForTests()
  vi.stubGlobal('WebSocket', undefined)
  session = {
    session_id: 'chk_A', guest_label: '宾客', version: 3, step: 'face_verify', lang: 'ja', status: 'active',
    privacy_hold: true, prompt: '顔認証が終わったら教えてください。', retries: 0, updated_at: timestamp
  }
  revision = 'single-use-view'
  currentVersion = 3
  hold = session.session_id
  task = { ...ticket }
  stateExtras = {}
  writes = []
  respond = async () => ({ ok: true })
  mockApi()
})

afterEach(() => {
  wrapper?.unmount()
  __resetBotStateForTests()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('自助入住陪护', () => {
  it('keeps the end, dispatch, and blocked return messages distinct', () => {
    const event = (name: string, payload = {}) => formatHumanEvent({ category: 'checkin', name, payload })!
    expect(event('waiting', { idle_sec: 15, return_on_end: true }).summary).toContain('复检通过后返回迎宾点')
    expect(event('waiting', { idle_sec: 15, return_on_end: false }).summary).toContain('原地结束')
    expect(event('waiting', { idle_sec: 60, privacy_hold: true }).summary).toContain('隐私运动锁')
    expect(event('cancelled', { return_pending: true }).summary).toContain('核对返航状态')
    expect(event('step_changed', { return_pending: true }).summary).toContain('核对返航状态')
    expect(event('timed_out', { return_pending: true }).summary).toContain('核对返航状态')
    expect(event('timed_out', { privacy_hold: true }).summary).toContain('隐私运动锁')
    expect(event('return_started', { trigger: 'declined', task_id: 12 }).summary).toBe('宾客谢绝陪护 · 已派发返航任务 #12')
    expect(event('return_started', { trigger: 'timeout', task_id: 18 }).summary).not.toContain('已到达')
    expect(event('return_cancelled').title).toContain('已取消')
    expect(event('return_blocked', { code: 'CLEARANCE_BLOCKED' }).summary).toContain('不会自动重试')
  })

  it('shows the effective default and sends a one-time override without editing shared settings', async () => {
    hold = null
    session = { ...session, status: 'timed_out', privacy_hold: false }
    const ui = await panel()
    expect(ui.get('[data-testid="checkin-mode-quick"]').attributes('aria-pressed')).toBe('true')
    expect(ui.get('[data-testid="checkin-mode-quick"]').text()).toContain('15 秒')
    expect(ui.get('[data-testid="checkin-mode-assisted"]').text()).toContain('60 秒')
    expect(ui.text()).toContain('手动启动后在原地结束')
    await ui.get('[data-testid="checkin-mode-assisted"]').trigger('click')
    await ui.get('[data-testid="checkin-start"]').trigger('click')
    await flushPromises()
    expect(writes).toEqual([{ url: base, body: { guest_label: '宾客', lang: 'zh', mode: 'assisted' } }])
  })

  it('explains automatic return only for eligible arrivals and never orders motion from the countdown', async () => {
    vi.useFakeTimers()
    hold = null
    session = { ...session, step: 'welcome_kiosk', privacy_hold: false, quiet_hold: true,
      mode: 'quick', idle_sec: 15, remaining_sec: 1, return_on_end: true }
    const ui = await panel()
    const policy = () => ui.find('[data-testid="checkin-return-policy"]')
    expect(policy().text()).toContain('安全复检通过后返回迎宾点')
    expect(ui.get('[data-testid="checkin-cancel"]').text()).toContain('留在原地')
    session.remaining_sec = 0
    await vi.advanceTimersByTimeAsync(1500)
    await flushPromises()
    expect(policy().text()).toContain('核对返航条件')
    expect(writes).toEqual([])
    for (const change of [{ prompt_unconfirmed: true }, { privacy_hold: true }, { return_on_end: false }]) {
      session = { ...session, prompt_unconfirmed: false, privacy_hold: false, ...change }
      useBotState().checkinEvent.value++
      await flushPromises()
      expect(policy().exists()).toBe(false)
    }
    await ui.get('[data-testid="checkin-cancel"]').trigger('click')
    await flushPromises()
    expect(writes).toEqual([{ url: `${base}/chk_A/cancel`, body: { version: 3 } }])
  })

  it('uses a server countdown and asks for actual pickup before offering a route', async () => {
    vi.useFakeTimers()
    hold = null
    session = { ...session, step: 'welcome_kiosk', privacy_hold: false, quiet_hold: true,
      mode: 'quick', idle_sec: 30, remaining_sec: 25 }
    const ui = await panel()
    expect(ui.text()).toContain('静候保护中')
    expect(ui.text()).not.toContain('第 1 步')
    expect(ui.get('[role="timer"]').text()).toContain('25 秒')
    await vi.advanceTimersByTimeAsync(2000)
    expect(ui.get('[role="timer"]').text()).toContain('23 秒')
    await ui.get('[data-testid="checkin-pickup"]').trigger('click')
    expect(ui.get('[role="alertdialog"]').text()).toContain('不会发车')
    expect(writes).toEqual([])
    await ui.get('[data-testid="checkin-approve"]').trigger('click')
    await flushPromises()
    expect(writes).toEqual([{ url: `${base}/chk_A/assist`, body: { command: 'card_taken', version: 3, confirmed: true } }])
  })

  it('allows direct protection or extra time, and hides both shortcuts during verification', async () => {
    hold = null
    session = { ...session, step: 'welcome_kiosk', privacy_hold: false, mode: 'quick' }
    const ui = await panel()
    const shortcut = () => ui.find('[data-testid="checkin-mode-switch"]')
    await shortcut().trigger('click')
    await flushPromises()
    session.mode = 'assisted'
    session.version++
    useBotState().checkinEvent.value++
    await flushPromises()
    expect(shortcut().text()).toContain('切回快速')
    await ui.get('[data-testid="checkin-face"]').trigger('click')
    await flushPromises()
    expect(writes.map(w => w.body)).toEqual([{ command: 'stay', version: 3 }, { command: 'face_start', version: 4 }])
    session = { ...session, privacy_hold: true, step: 'face_verify', version: 5 }
    useBotState().checkinEvent.value++
    await flushPromises()
    expect(shortcut().exists()).toBe(false)
    expect(ui.find('[data-testid="checkin-pickup"]').exists()).toBe(false)
  })

  it('keeps the countdown and mode switch pending until arrival speech returns', async () => {
    hold = null
    session = { ...session, step: 'welcome_kiosk', privacy_hold: false, quiet_hold: true,
      mode: 'quick', idle_sec: 30, remaining_sec: null }
    const ui = await panel()
    expect(ui.get('[role="timer"]').text()).toContain('讲解中')
    expect(ui.text()).toContain('正在等待播报回执')
    expect(ui.text()).not.toContain('原地待命')
    expect(ui.find('[data-testid="checkin-return-policy"]').exists()).toBe(false)
    expect(ui.get('[data-testid="checkin-mode-switch"]').attributes('disabled')).toBeDefined()
    expect(ui.get('[data-testid="checkin-face"]').attributes('disabled')).toBeUndefined()
    session.remaining_sec = 30
    useBotState().checkinEvent.value++
    await flushPromises()
    expect(ui.get('[role="timer"]').text()).toContain('30 秒')
    expect(ui.get('[data-testid="checkin-mode-switch"]').attributes('disabled')).toBeUndefined()
    expect(writes).toEqual([])
  })

  it('also confirms pickup after step-by-step instructions before asking about the elevator', async () => {
    hold = null
    session = { ...session, step: 'take_card', privacy_hold: false, mode: 'assisted', remaining_sec: 65 }
    const ui = await panel()
    await ui.get('[data-testid="checkin-step"]').trigger('click')
    expect(ui.get('[role="alertdialog"]').text()).toContain('宾客已实际拿到房卡吗')
    expect(writes).toEqual([])
    await ui.get('[data-testid="checkin-keep-still"]').trigger('click')
    expect(writes).toEqual([])
    await ui.get('[data-testid="checkin-step"]').trigger('click')
    await ui.get('[data-testid="checkin-approve"]').trigger('click')
    await flushPromises()
    expect(writes).toEqual([{ url: `${base}/chk_A/assist`, body: { command: 'card_taken', version: 3, confirmed: true } }])
  })

  it('cannot submit an expired departure even when the previous task is still visible', async () => {
    vi.useFakeTimers()
    hold = null
    session = { ...session, step: 'elevator_offer', privacy_hold: false, remaining_sec: 2, idle_sec: 30, quiet_hold: true }
    const ui = await panel()
    await ui.get('[data-testid="checkin-guide"]').trigger('click')
    expect(ui.find('[data-testid="checkin-approve"]').exists()).toBe(true)
    session.remaining_sec = 0
    await vi.advanceTimersByTimeAsync(2500)
    await flushPromises()
    expect(ui.find('[data-testid="checkin-approve"]').exists()).toBe(false)
    expect(ui.get('[data-testid="checkin-guide"]').attributes('disabled')).toBeDefined()
    expect(writes).toEqual([])
  })

  it('keeps an edited draft on a cross-tab update and requires reloading before save', async () => {
    const save = vi.spyOn(api, 'saveCheckinSettings').mockResolvedValue({
      ok: true, settings: { ...defaults, revision: 3, quick_sec: 25, assisted_sec: 60 }
    })
    wrapper = mount(CheckinSettingsPanel, { props: { settings: { ...defaults } } })
    const quick = wrapper.get('[aria-label="快速引导秒数"]')
    const button = wrapper.get('[data-testid="checkin-settings-save"]')
    expect(quick.attributes('min')).toBe('15')
    await quick.setValue('14')
    expect(button.attributes('disabled')).toBeDefined()
    await quick.setValue('25')
    expect(button.attributes('disabled')).toBeUndefined()
    await wrapper.setProps({ settings: { ...defaults, assisted_sec: 60, revision: 2 } })
    expect(wrapper.text()).toContain('其他看板已更新')
    expect(button.attributes('disabled')).toBeDefined()
    await wrapper.get('button[type="button"]').trigger('click')
    expect((quick.element as HTMLInputElement).value).toBe('15')
    await quick.setValue('25')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(save).toHaveBeenCalledWith({ ...defaults, quick_sec: 25, assisted_sec: 60, revision: 2 })
  })

  it('keeps unclaimed help visible on other pages, reminds after 30s and accepts once with the real ledger revision', async () => {
    vi.useFakeTimers()
    wrapper = mount(CheckinHelpNotice, { props: { sound: false }, global: await routing() })
    await flushPromises()
    const queue = [{ alert_id: 11, lang: 'ja', task_id: 76, requested_at: timestamp, help_label: '支付遇到困难' }]
    const pending = { observed_at: '2026-12-29T20:00:19+08:00', checkin_attention: queue, pms_summary: { source_revision: 'staff-ledger' } }
    stateExtras = pending
    expect(await refreshNavigation()).toBe(true)
    await flushPromises()
    expect(wrapper.text()).toContain('已等 00:19')
    expect(wrapper.text()).toContain('支付遇到困难 · 日语')
    await vi.advanceTimersByTimeAsync(9000)
    await wrapper.get('[aria-expanded]').trigger('click')
    const accept = () => wrapper.find('[data-testid="checkin-help-accept"]')
    expect(accept().exists()).toBe(false)
    await vi.advanceTimersByTimeAsync(29000)
    expect(accept().exists()).toBe(false)
    stateExtras = { ...pending, observed_at: '2026-12-29T20:00:57+08:00', checkin_attention: [...queue] }
    expect(await refreshNavigation()).toBe(true)
    await vi.advanceTimersByTimeAsync(1000)
    expect(accept().exists()).toBe(true)
    respond = async () => ({ ok: true, task: { ...task, status: 'in_progress' } })
    await Promise.all([accept().trigger('click'), accept().trigger('click')])
    await flushPromises()
    expect(writes.map(w => [w.url, w.revision])).toEqual([['/api/pms/tasks/76/start', 'staff-ledger']])
    stateExtras = { ...pending, checkin_attention: [] }
    expect(await refreshNavigation()).toBe(true)
    await flushPromises()
    expect(wrapper.find('aside').exists()).toBe(false)
  })

  it('keeps unsynced requests visible without blocking a later actionable ticket', async () => {
    wrapper = mount(CheckinHelpNotice, { props: { sound: false }, global: await routing() })
    await flushPromises()
    stateExtras = { observed_at: timestamp, pms_summary: { source_revision: 'staff-ledger' }, checkin_attention: [
      { alert_id: 11, task_id: null, lang: 'zh', requested_at: timestamp, help_label: '暂未送达' },
      { alert_id: 12, task_id: 76, lang: 'ja', requested_at: timestamp, help_label: '证件读取困难' },
      { alert_id: 13, task_id: 77, lang: 'en', requested_at: timestamp, help_label: '求助' }
    ] }
    expect(await refreshNavigation()).toBe(true)
    await flushPromises()
    expect(wrapper.text()).toContain('#76')
    expect(wrapper.text()).toContain('共 3 条求助，1 条待同步')
    expect(wrapper.text()).toContain('证件读取困难 · 日语')
    const accept = () => wrapper.get('[data-testid="checkin-help-accept"]')
    useBotState().invalidateMotion()
    await flushPromises()
    expect(accept().attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('状态待核实')
    await accept().trigger('click')
    expect(writes).toEqual([])
    delete stateExtras.pms_summary
    expect(await refreshNavigation()).toBe(true)
    await flushPromises()
    expect(accept().attributes('disabled')).toBeDefined()
    stateExtras = {}
    expect(await refreshNavigation()).toBe(true)
    await flushPromises()
    expect(wrapper.find('aside').exists()).toBe(false)
  })

  it('keeps the request and checks the ledger if the acknowledgement is incomplete', async () => {
    wrapper = mount(CheckinHelpNotice, { props: { sound: false }, global: await routing() })
    await flushPromises()
    stateExtras = { observed_at: timestamp, pms_summary: { source_revision: 'staff-ledger' }, checkin_attention: [
      { alert_id: 12, task_id: 76, lang: 'ja', requested_at: timestamp, help_label: '未出卡' }
    ] }
    expect(await refreshNavigation()).toBe(true)
    await flushPromises()
    respond = async () => ({ ok: true, task: { ...task, id: 79, status: 'in_progress' } })
    await wrapper.get('[data-testid="checkin-help-accept"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('接手未确认')
    expect(wrapper.text()).toContain('未出卡')
    expect(writes).toHaveLength(1)
  })

  it('never offers a false acceptance for a missing ticket', async () => {
    wrapper = mount(CheckinHelpNotice, { props: { sound: false }, global: await routing() })
    await flushPromises()
    useBotState().snapshot.checkin_attention = [
      { alert_id: 12, lang: 'zh', task_id: null, requested_at: timestamp, help_label: '设备异常' }
    ]
    await flushPromises()
    expect(wrapper.text()).toContain('工单待同步')
    expect(wrapper.text()).toContain('请直接联系一楼前台')
    expect(wrapper.find('[data-testid="checkin-help-accept"]').exists()).toBe(false)
    expect(writes).toEqual([])
  })

  it('keeps the visual help queue if this browser refuses the optional alert sound', async () => {
    vi.stubGlobal('AudioContext', class { constructor() { throw new Error('audio unavailable') } })
    wrapper = mount(CheckinHelpNotice, { props: { sound: false }, global: await routing() })
    await flushPromises()
    useBotState().snapshot.checkin_attention = [
      { alert_id: 18, lang: 'ko', task_id: 76, requested_at: timestamp, help_label: '支付遇到困难' }
    ]
    await flushPromises()
    expect(wrapper.emitted('soundUnavailable')).toBeUndefined()
    await wrapper.setProps({ sound: true })
    await flushPromises()
    expect(wrapper.emitted('soundUnavailable')).toHaveLength(1)
    expect(wrapper.text()).toContain('支付遇到困难')
    expect(useBotState().toastMessage.value).toContain('提示音不可用')
    expect(writes).toEqual([])
  })

  it('keeps safety controls accessible and exposes the route after a brief idle transition', async () => {
    wrapper = mount(DispatchView, { global: await routing('/dispatch') })
    await flushPromises()
    const drawer = () => wrapper.find('[data-testid="dispatch-drawer-checkin"]')
    expect(drawer().exists()).toBe(true)
    expect(drawer().attributes('aria-modal')).toBeUndefined()
    const { snapshot } = useBotState()
    snapshot.privacy_session_id = null
    snapshot.active_task = null
    await flushPromises()
    expect(drawer().exists()).toBe(true)
    snapshot.active_task = { kind: 'nav', poi_id: 'elevator', phase: 'NAVIGATING', owner_id: 'nav:lift' }
    await flushPromises()
    expect(drawer().exists()).toBe(false)
    expect(wrapper.get('[data-testid="nav-target"]').text()).toContain('电梯')
    expect(writes).toEqual([])
  })

  it('shows the independent lock on the overview during verification and after handoff', async () => {
    wrapper = mount(DashboardView, {
      global: { ...await routing(), stubs: { DialogueOtaChart: true, FirstAudioPanel: true, TopDemandsChart: true } }
    })
    await flushPromises()
    const status = () => wrapper.get('section[aria-label="核心运行指标"] a').text()
    expect(status()).toContain('入住隐私锁定')
    session.status = 'handoff'
    await refreshNavigation()
    expect(status()).toContain('入住隐私锁定')
    session.stop_unconfirmed = true
    await refreshNavigation()
    expect(status()).toContain('停车未确认')
    hold = null
    session.stop_unconfirmed = false
    await refreshNavigation()
    expect(status()).toContain('大堂待命')
    expect(writes).toEqual([])
  })

  it('keeps an unresolved stop prominent in the task panel and the staff confirmation', async () => {
    session = { ...session, status: 'timed_out', stop_unconfirmed: true }
    wrapper = mount(DispatchView, { global: await routing('/dispatch?tab=checkin') })
    await flushPromises()
    const status = wrapper.get('[data-testid="task-status"]')
    expect(status.attributes('data-tone')).toBe('danger')
    expect(status.text()).toContain('核验期间停车未确认')
    expect(status.get('[role="alert"]').text()).toContain('硬件急停')
    await wrapper.get('[data-testid="checkin-release"]').trigger('click')
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('现场确认机器人已停稳')
    expect(writes).toEqual([])
  })

  it('keeps the privacy gate visible and separates answering, repeating and ending', async () => {
    const ui = await panel()
    expect(ui.text()).toContain('隐私运动锁已开启')
    expect(ui.get('[lang="ja"]').text()).toBe(session.prompt)
    expect(ui.find('[data-testid="checkin-guide"]').exists()).toBe(false)
    const step = ui.get('[data-testid="checkin-step"]')
    expect(step.text()).toContain('现场确认核验已结束')
    await step.trigger('click')
    expect(writes).toEqual([])
    expect(ui.get('[role="alertdialog"]').text()).toContain('仅解除隐私运动锁')
    await ui.get('[data-testid="checkin-approve"]').trigger('click')
    await flushPromises()
    await ui.get('[data-testid="checkin-repeat"]').trigger('click')
    await flushPromises()
    await ui.get('[data-testid="checkin-cancel"]').trigger('click')
    await flushPromises()
    expect(writes.map(w => [w.url, w.body])).toEqual([
      [`${base}/chk_A/step`, { version: 3, confirmed: true }],
      [`${base}/chk_A/repeat`, { version: 3 }],
      [`${base}/chk_A/cancel`, { version: 3 }]
    ])
  })

  it('displays an unconfirmed automatic arrival on a newly opened dashboard and clears it on the next turn', async () => {
    hold = null
    session = { ...session, step: 'welcome_kiosk', privacy_hold: false, prompt_unconfirmed: true, prompt: 'ご案内しましょうか？' }
    const ui = await panel()
    expect(ui.text()).toContain('语音未确认播完')
    expect(ui.get('[lang="ja"]').text()).toBe(session.prompt)
    session = { ...session, version: 4, prompt_unconfirmed: false }
    useBotState().checkinEvent.value++
    await flushPromises()
    expect(ui.text()).not.toContain('语音未确认播完')
    expect(writes).toEqual([])
  })

  it('shows the exact help category and keeps the lock after the staff ticket is closed', async () => {
    const ui = await panel()
    await ui.get('[aria-label="求助原因"]').setValue('verification')
    await ui.get('[data-testid="checkin-handoff"]').trigger('click')
    await flushPromises()
    expect(writes[0].body).toEqual({ version: 3, reason: 'verification' })
    session = { ...session, status: 'handoff', version: 4, help_label: '宾客反馈核验遇到困难', task_id: 76, task_status: 'dispatched' }
    expect(await refreshNavigation()).toBe(true)
    expect(useBotState().activeTask.value).toBeNull()
    useBotState().checkinEvent.value++
    await flushPromises()
    expect(ui.text()).toContain('待前台接手')
    expect(ui.get('a').attributes('href')).toContain('origin=checkin')
    session.task_status = 'completed'
    useBotState().checkinEvent.value++
    await flushPromises()
    expect(ui.text()).toContain('已结单')
    expect(ui.find('[data-testid="checkin-start"]').exists()).toBe(false)
    await ui.get('[data-testid="checkin-release"]').trigger('click')
    expect(writes).toHaveLength(1)
    await ui.get('[data-testid="checkin-approve"]').trigger('click')
    expect(writes.at(-1)).toMatchObject({ url: `${base}/chk_A/release-privacy`, body: { version: 4, confirmed: true } })
  })

  it('requires fresh matching motion and session state and sends only one elevator request', async () => {
    hold = null
    session = { ...session, step: 'elevator_offer', version: 5, privacy_hold: false, prompt: '1階のエレベーター前までご案内しましょうか？' }
    const ui = await panel()
    const guide = () => ui.get('[data-testid="checkin-guide"]')
    expect(guide().attributes('disabled')).toBeDefined()
    expect(ui.find('[data-testid="checkin-step"]').exists()).toBe(false)
    currentVersion = 5
    expect(await refreshNavigation()).toBe(true)
    await flushPromises()
    expect(useBotState().motionBlock.value).toBe('')
    expect(useBotState().activeTask.value?.checkin_version).toBe(5)
    expect(guide().attributes('disabled')).toBeUndefined()
    let finish!: (value: unknown) => void
    respond = () => new Promise(resolve => { finish = resolve })
    await guide().trigger('click')
    expect(writes).toHaveLength(0)
    const approve = ui.get('[data-testid="checkin-approve"]')
    await Promise.all([approve.trigger('click'), approve.trigger('click')])
    expect(writes).toHaveLength(1)
    expect(writes[0]).toMatchObject({
      url: `${base}/chk_A/guide`, body: { version: 5, confirmed: true, motion_revision: 'single-use-view' }
    })
    finish({ ok: false, detail: '带路请求已失效' })
    await flushPromises()
    expect(useBotState().toastMessage.value).toBe('带路请求已失效')
    expect(writes).toHaveLength(1)
  })

  it('discards a pending departure after a motion refresh, a user decline or a closed panel', async () => {
    hold = null
    session = { ...session, step: 'elevator_offer', privacy_hold: false }
    const ui = await panel()
    const review = async () => ui.get('[data-testid="checkin-guide"]').trigger('click')
    const pending = () => ui.find('[data-testid="checkin-approve"]').exists()
    await review()
    expect(pending()).toBe(true)
    revision = 'new-safety-view'
    await refreshNavigation()
    await flushPromises()
    expect(pending()).toBe(false)
    await review()
    await ui.get('[data-testid="checkin-keep-still"]').trigger('click')
    expect(pending()).toBe(false)
    await review()
    await ui.setProps({ visible: false })
    expect(pending()).toBe(false)
    expect(writes).toEqual([])
  })

  it('blocks departure during an unresolved safety refresh without resending a command', async () => {
    hold = null
    session = { ...session, step: 'elevator_offer', privacy_hold: false }
    const ui = await panel()
    const guide = () => ui.get('[data-testid="checkin-guide"]')
    expect(guide().attributes('disabled')).toBeUndefined()
    let finish!: () => void
    const fetch = globalThis.fetch
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/state') await new Promise<void>(resolve => { finish = resolve })
      return fetch(url, init)
    }))
    const refresh = refreshNavigation()
    await flushPromises()
    expect(guide().attributes('disabled')).toBeDefined()
    expect(useBotState().motionRevision.value).toBe('')
    finish()
    await refresh
    await flushPromises()
    expect(guide().attributes('disabled')).toBeUndefined()
    expect(writes).toEqual([])
  })

  it('cannot confirm a superseded privacy step and keeps the manual speech warning inline', async () => {
    const ui = await panel()
    expect(ui.text()).toContain('日语')
    await ui.get('[data-testid="checkin-step"]').trigger('click')
    session = { ...session, version: 4 }
    useBotState().checkinEvent.value++
    await flushPromises()
    expect(ui.find('[role="alertdialog"]').exists()).toBe(false)
    expect(writes).toEqual([])
    respond = async () => ({ ok: true, spoken: false })
    await ui.get('[data-testid="checkin-repeat"]').trigger('click')
    await flushPromises()
    expect(ui.text()).toContain('语音未确认播完')
    expect(ui.get('[data-testid="checkin-handoff"]').isVisible()).toBe(true)
  })

  it('offers an explicit decline without sending any motion request', async () => {
    hold = null
    session.step = 'elevator_offer'
    session.privacy_hold = false
    const ui = await panel()
    const cancel = ui.get('[data-testid="checkin-cancel"]')
    expect(cancel.text()).toContain('无需带路')
    await cancel.trigger('click')
    expect(writes).toHaveLength(1)
    expect(writes[0]).toMatchObject({ url: `${base}/chk_A/cancel`, body: { version: 3 } })
  })

  it('links a pending handoff to the staff ledger and never pretends delivery succeeded', async () => {
    session = { ...session, status: 'handoff', help_label: '自助机无法操作', task_id: null }
    const ui = await panel()
    expect(ui.text()).toContain('工单待同步，请直接联系前台')
    expect(ui.text()).not.toContain('已接手')
    expect(writes).toEqual([])
  })

  it('can request staff after timeout without releasing the lock or claiming a new session', async () => {
    session.status = 'timed_out'
    const ui = await panel()
    expect(ui.find('[data-testid="checkin-start"]').exists()).toBe(false)
    expect(ui.find('[data-testid="checkin-release"]').exists()).toBe(true)
    await ui.get('[data-testid="checkin-held-help"]').trigger('click')
    expect(writes).toEqual([{ url: `${base}/chk_A/handoff`, body: { version: 3, reason: 'staff_request' }, revision: undefined }])
  })

  it('routes a linked alert to staff tasks instead of independent acknowledgment', async () => {
    wrapper = mount(AlertBellDrawer, {
      global: { ...await routing(), stubs: { teleport: true } },
      props: { open: true, unackedCount: 1, busyId: null, notice: '', alerts: [{
        id: 9, ts: timestamp, level: 'WARN', code: 'CHECKIN_HANDOFF', message: '入住求助', checkin_linked: true,
        acknowledged: false, resolved: false
      }] }
    })
    await flushPromises()
    expect(wrapper.get('a').attributes('href')).toContain('tab=tasks&origin=checkin')
    expect(wrapper.text()).not.toContain('结案归档')
    await wrapper.setProps({ alerts: [{ ...wrapper.props('alerts')[0], checkin_task_id: null }] })
    expect(wrapper.text()).toContain('工单待同步')
    expect(wrapper.get('a').attributes('href')).toBe('/dispatch?tab=checkin')
  })

  it('opens filtered staff work, requires acceptance and updates after completion', async () => {
    wrapper = mount(PmsView, { global: await routing('/pms?tab=tasks&origin=checkin') })
    await flushPromises()
    expect(wrapper.get('[data-testid="pms-tab-tasks"]').attributes('aria-selected')).toBe('true')
    expect(wrapper.text()).toContain('宾客反馈核验遇到困难 · 日语')
    expect(wrapper.find('[data-testid="complete-task-76"]').exists()).toBe(false)
    await wrapper.get('[data-testid="start-task-76"]').trigger('click')
    await flushPromises()
    const done = wrapper.get('[data-testid="complete-task-76"]')
    expect(done.text()).toContain('现场已处理')
    await done.trigger('click')
    await flushPromises()
    expect(writes.map(w => [w.url, w.revision])).toEqual([
      ['/api/pms/tasks/76/start', 'staff-ledger'], ['/api/pms/tasks/76/complete', 'staff-ledger']
    ])
    expect(wrapper.find('[data-testid="pms-task-76"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('当前筛选下没有入住求助工单')
    expect(wrapper.text()).toContain('返回陪护与隐私锁')
  })

  it('keeps PmsSlideDrawer open when Escape dismisses a nested dialog or CheckinCompanion alertdialog', async () => {
    const PmsSlideDrawer = (await import('@/components/PmsSlideDrawer.vue')).default
    const onClose = vi.fn()
    const host = mount(PmsSlideDrawer, {
      props: { open: true, title: '测试抽屉' },
      slots: { default: '<div data-testid="inner-alert" @keydown.esc.stop="">确认框</div>' },
      attrs: { onClose },
      attachTo: document.body
    })
    await flushPromises()
    await host.get('[data-testid="inner-alert"]').trigger('keydown', { key: 'Escape' })
    expect(onClose).not.toHaveBeenCalled()
    const dialog = document.createElement('dialog')
    dialog.setAttribute('open', '')
    document.body.appendChild(dialog)
    try {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
      expect(onClose).not.toHaveBeenCalled()
    } finally {
      dialog.remove()
    }
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    expect(onClose).toHaveBeenCalledOnce()
    host.unmount()
  })
})
