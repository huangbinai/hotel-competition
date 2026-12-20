import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { api } from '@/services/api'
import { useAuthStore } from '@/stores/auth'
import { PRESET_PROGRAMS } from '@/data/programTemplates'
import LobbyOpsView from '@/views/LobbyOpsView.vue'
import DashboardView from '@/views/DashboardView.vue'
import ProgramsView from '@/views/ProgramsView.vue'
import DispatchView from '@/views/DispatchView.vue'

vi.mock('@/services/api', () => ({
  withBase: (path: string) => path,
  api: {
    getDashboardSummary: vi.fn(), getHealth: vi.fn(), getEvents: vi.fn(), getFloorWhitelist: vi.fn(),
    dispatchGotoPoi: vi.fn(), cancelRobotNav: vi.fn(), updateFloorWhitelist: vi.fn(),
    getAlerts: vi.fn(), acknowledgeAlert: vi.fn(), triggerRobotEstop: vi.fn(),
    getPrograms: vi.fn(), getProgramRuns: vi.fn(), stopActiveProgram: vi.fn(),
    createProgram: vi.fn(), updateProgram: vi.fn(), deleteProgram: vi.fn(), startProgram: vi.fn()
  }
}))

class DashboardSocket {
  static current: DashboardSocket
  onmessage!: (event: { data: string }) => void
  onopen!: () => void
  close = vi.fn()
  constructor() { DashboardSocket.current = this }
  async send(message: object) {
    this.onmessage({ data: JSON.stringify(message) })
    await nextTick()
  }
}

const pending = {
  alert_id: 'first', code: 'card_empty', location_poi: 'self_checkin', severity: 'urgent',
  acknowledged: false, created_at: '2026-12-18T10:00:00+08:00', message: '请前台接手'
}
const history = Array.from({ length: 40 }, (_, i) => ({
  ...pending, alert_id: String(i), acknowledged: true, created_at: '2026-12-18T11:00:00+08:00'
}))
const summary = {
  kpis: { unacknowledged_alerts: 1, task_completion_rate: 0, nav_success_rate: 0, avg_response_ms: null }, robot: { online: false, estop: false },
  pms_summary: { bridge: { online: false }, occupancy: null, replenishment_alerts: [] },
  mutex: { current: null }, generated_at: '2026-12-18T12:00:00+08:00'
}
const program = PRESET_PROGRAMS[0]
const mocks = vi.mocked(api, true)

async function open(path = '/programs') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: DashboardView }, { path: '/lobby', component: LobbyOpsView },
      { path: '/programs', component: ProgramsView }, { path: '/security', redirect: '/dispatch' },
      { path: '/dispatch', component: DispatchView },
      { path: '/:pathMatch(.*)*', component: { template: '<div />' } }
    ]
  })
  await router.push(path)
  const page = mount(RouterView, { global: { plugins: [router], stubs: {
    teleport: true, PmsSummaryCard: true, TopDemandsChart: true, DialogueOtaChart: true
  } } })
  await flushPromises()
  const button = (name: string) => {
    const result = page.findAll('button').find(candidate => candidate.text() === name)
    if (!result) throw new Error(`Missing button ${name}`)
    return result
  }
  return { page, button, router }
}

enableAutoUnmount(afterEach)
beforeEach(() => {
  vi.stubGlobal('WebSocket', DashboardSocket)
  Object.assign(HTMLDialogElement.prototype, { showModal: vi.fn(), close: vi.fn() })
  sessionStorage.clear()
  useAuthStore().setSession('local-test', 'test-manager')
  mocks.getDashboardSummary.mockResolvedValue(summary)
  mocks.getHealth.mockResolvedValue({
    deploy_mode: 'lan_fallback', mock_robot_enabled: true, db_ok: true, pms: { online: true },
    robot: { online: true, alerts: [] }
  })
  mocks.getAlerts.mockImplementation(async onlyPending => ({ items: onlyPending ? [pending] : history }))
  mocks.getEvents.mockResolvedValue({ items: [] })
  mocks.getPrograms.mockResolvedValue({ items: [program] })
  mocks.getProgramRuns.mockResolvedValue({ items: [] })
  mocks.getFloorWhitelist.mockResolvedValue({ whitelist: null, elevator_events: [] })
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.resetAllMocks()
  vi.unstubAllGlobals()
})

it('labels the embedded simulator separately from a real connection', async () => {
  const { page } = await open('/')
  const status = page.get('[aria-label="运行环境"]')
  expect(status.text()).toContain('内置仿真已配置')
  expect(status.text()).toContain('数据库正常')
  expect(status.text()).toContain('PMS 在线')
  mocks.getHealth.mockRejectedValueOnce(new Error('offline'))
  DashboardSocket.current.onopen()
  await flushPromises()
  expect(status.text()).toContain('运行环境未确认')
  expect(status.text()).not.toContain('数据库正常')
})

it('keeps an observer locked even if it reports IDLE', async () => {
  const robot = { online: true, active_mode: 'IDLE', localization_ok: true, estop: false,
    alerts: [{ code: 'OBSERVE_ONLY' }] }
  mocks.getHealth.mockResolvedValue({ deploy_mode: 'cloud_nginx', db_ok: true, pms: { online: false }, robot })
  mocks.getDashboardSummary.mockResolvedValue({ ...summary, robot, mutex: { idle: true, current: null } })
  const { page, button } = await open('/dispatch')
  DashboardSocket.current.onopen()
  await flushPromises()
  expect(page.get('[aria-label="运行环境"]').text()).toContain('只读联调 · 禁止派单')
  const controls = page.findAll('button').filter(b => b.text() === '派往')
  expect(controls).toHaveLength(11)
  for (const control of [...controls, button('回迎宾原点'), button('去充电桩')]) {
    expect(control.element.disabled).toBe(true)
    await control.trigger('click')
  }
  expect(mocks.dispatchGotoPoi).not.toHaveBeenCalled()
})

it('blocks manual show starts while the robot is observe-only', async () => {
  const robot = { online: true, active_mode: 'IDLE', estop: false, alerts: [{ code: 'OBSERVE_ONLY' }] }
  mocks.getDashboardSummary.mockResolvedValue({ ...summary, robot })
  const { button } = await open('/programs')
  expect(button('开始演出').element.disabled).toBe(true)
  await button('开始演出').trigger('click')
  expect(mocks.startProgram).not.toHaveBeenCalled()
})

it('finds an older pending alert behind 40 handled alerts and clears it after acknowledgement', async () => {
  const { page, button, router } = await open('/security')
  expect(router.currentRoute.value.path).toBe('/dispatch')
  await page.findAll('button').find(b => b.text().includes('人工接手告警'))!.trigger('click')
  expect(mocks.getAlerts).toHaveBeenCalledWith(true, 500)
  expect(page.get('aside section:last-child').text()).toContain('自助入住机缺卡')
  expect(page.get('aside section:last-child').text()).toContain('自助入住机')
  expect(page.get('[aria-label*="查看告警"]').attributes('aria-label')).toContain('1 条待处理')
  mocks.acknowledgeAlert.mockResolvedValue({ ok: true, alert: { ...pending, acknowledged: true } })
  mocks.getAlerts.mockImplementation(async onlyPending => ({ items: onlyPending ? [] : history }))
  mocks.getDashboardSummary.mockResolvedValue({ ...summary, kpis: { unacknowledged_alerts: 0 } })
  await button('确认接手').trigger('click')
  await flushPromises()
  expect(mocks.acknowledgeAlert).toHaveBeenCalledWith('first')
  expect(page.text()).toContain('待接手 (0)')
})

it('uses the full KPI when the list is truncated and distinguishes fetch errors from an empty list', async () => {
  mocks.getDashboardSummary.mockResolvedValue({ ...summary, kpis: { unacknowledged_alerts: 503 } })
  const { page } = await open()
  expect(page.get('[aria-label*="查看告警"]').attributes('aria-label')).toContain('503 条待处理')
  expect(page.text()).toContain('当前显示 1 条')
  mocks.getAlerts.mockRejectedValue(new Error('offline'))
  await page.get('[aria-label*="查看告警"]').trigger('click')
  await flushPromises()
  expect(page.text()).toContain('告警刷新失败')
  expect(page.text()).not.toContain('当前暂无待处置告警')
})

it.each([
  [false, '机器人当前离线，急停未获机器人确认'],
  [true, '机器人已受理软急停，尚未确认'],
  [null, '未能确认软急停请求']
])('never equates an E-stop response (%s) with a robot report', async (notified, expected) => {
  if (notified === null) mocks.triggerRobotEstop.mockRejectedValue(new Error('offline'))
  else mocks.triggerRobotEstop.mockResolvedValue({ ok: true, robot_notified: notified, program_stopped: false })
  const { page, button } = await open()
  const socket = DashboardSocket.current
  socket.onopen()
  await button('软急停').trigger('click')
  await button('发送软急停指令').trigger('click')
  await flushPromises()
  await socket.send({ type: 'hub.event', event: {
    event_type: 'robot_health_alert', source_module: 'module_c', payload: { estop: true }
  } })
  expect(page.get('[role="alert"]').text()).toContain(expected)
  await socket.send({ type: 'dashboard.snapshot', data: { ...summary, robot: { online: true, estop: true } } })
  expect(page.get('[role="alert"]').text()).toContain('机器人上报急停状态')
})

it('disables stop while idle and handles a race where the show just ended', async () => {
  const { page, button } = await open()
  expect(button('停止演出').element.disabled).toBe(true)
  await DashboardSocket.current.send({ type: 'hub.event', event: {
    event_type: 'program_execution_event', payload: { phase: 'STARTED', program_id: program.program_id }
  } })
  mocks.stopActiveProgram.mockResolvedValue({ stopped: false, reason: 'no_active_program' })
  await button('停止演出').trigger('click')
  await flushPromises()
  expect(mocks.stopActiveProgram).toHaveBeenCalledOnce()
  expect(page.text()).toContain('当前没有正在执行的演出')
  expect(button('停止演出').element.disabled).toBe(true)
})

it('protects edits during navigation, restores the tab draft and clears it on save', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  const { page, button, router } = await open()
  await button('编辑流程').trigger('click')
  await page.get('input[aria-label="节目名称"]').setValue('未保存的演出')
  await button('新建活动').trigger('click')
  await page.get('button[title="删除此活动"]').trigger('click')
  expect(mocks.deleteProgram).not.toHaveBeenCalled()
  await router.push('/security')
  expect(router.currentRoute.value.path).toBe('/programs')
  expect(confirm).toHaveBeenCalledTimes(3)
  page.unmount()
  const restored = await open()
  expect(restored.page.text()).toContain('已恢复未保存的草稿')
  expect(restored.page.text()).toContain('未保存的演出')
  mocks.updateProgram.mockImplementation(async (_, data) => ({ ok: true, program: data }))
  await restored.button('保存活动').trigger('click')
  await flushPromises()
  expect(mocks.updateProgram).toHaveBeenCalledOnce()
  expect(sessionStorage.length).toBe(0)
})

it('imports an independent copy and never activates a duplicate schedule', async () => {
  mocks.createProgram.mockImplementation(async data => ({ ok: true, program: data }))
  const { page } = await open()
  const template = page.findAll('button').find(b => b.text().includes('导入'))!
  await template.trigger('click')
  await flushPromises()
  const copy = mocks.createProgram.mock.calls[0][0]
  expect(copy.program_id).not.toBe(program.program_id)
  expect(copy.schedule).toMatchObject({ mode: 'manual', enabled: false })
})

it.each(['leave', 'estop'])('cancels a pending start during save on %s', async action => {
  let finish!: () => void
  mocks.updateProgram.mockImplementationOnce((_, data) => new Promise(resolve => {
    finish = () => resolve({ ok: true, program: data })
  }))
  const { router, button } = await open()
  await button('编辑流程').trigger('click')
  await button('保存并开始演出').trigger('click')
  expect(mocks.updateProgram).toHaveBeenCalledOnce()
  if (action === 'leave') await router.push('/security')
  else {
    await button('软急停').trigger('click')
    await button('取消').trigger('click')
  }
  finish()
  await flushPromises()
  expect(mocks.startProgram).not.toHaveBeenCalled()
})

it('keeps the timeline open on reorder and allows stopping an active show in the editor', async () => {
  const { page, button } = await open()
  await button('编辑流程').trigger('click')
  const editor = page.get('aside')
  const first = editor.get('input[aria-label="节目名称"]').element.value
  expect(first).toBe(program.name)
  await editor.get('button[title="下移"]').trigger('click')
  const steps = page.get('aside').findAll('[draggable]')
  expect(steps[0].text()).toContain(program.items[1].label)
  expect(steps[1].text()).toContain(program.items[0].label)
  await DashboardSocket.current.send({ type: 'hub.event', event: {
    event_type: 'program_execution_event', payload: { phase: 'STARTED', program_id: program.program_id }
  } })
  const stop = page.get('aside').findAll('button').find(b => b.text() === '停止演出')!
  expect(stop.element.disabled).toBe(false)
  mocks.stopActiveProgram.mockResolvedValue({ stopped: true, run: { status: 'STOPPED', error: null } })
  await stop.trigger('click')
  await flushPromises()
  expect(mocks.stopActiveProgram).toHaveBeenCalledOnce()
})

it('rejects fractional floors and preserves local edits when elevator events refresh the same version', async () => {
  mocks.getFloorWhitelist.mockImplementation(async () => ({
    whitelist: { version: 2, guest_floors: [1], staff_floors: [1, 18], synced_to_robot: true },
    elevator_events: []
  }))
  const { page, button } = await open('/security')
  const input = page.get('input[aria-label="添加宾客楼层"]')
  await input.setValue('12.5')
  await input.trigger('keyup.enter')
  expect(page.text()).toContain('整数楼层号')
  expect(page.find('[aria-label="移除宾客 12 楼权限"]').exists()).toBe(false)
  await input.setValue('12')
  await input.trigger('keyup.enter')
  await DashboardSocket.current.send({ type: 'hub.event', event: { event_type: 'elevator_task_event' } })
  await flushPromises()
  expect(page.text()).toContain('有未保存的修改')
  expect(page.get('[aria-label="移除员工 12 楼权限"]').attributes('disabled')).toBeDefined()
  expect(button('重发同步').element.disabled).toBe(true)
})

it('only marks robot-confirmed arrivals and matches the live destination to the current task', async () => {
  const nav = (poi_id: string, nav_status: string, source_module = 'module_a') => ({
    event_id: poi_id, event_type: 'nav_task_event', task_id: poi_id, timestamp: summary.generated_at,
    source_module, payload: { poi_id, nav_status }
  })
  mocks.getEvents.mockResolvedValue({ items: [
    nav('front_desk', 'ARRIVED'), nav('restaurant', 'STARTED'), nav('restroom', 'FAILED'),
    nav('elevator', 'ARRIVED', 'module_d'), nav('ballroom', 'CANCELLED')
  ] })
  mocks.getDashboardSummary.mockResolvedValue({ ...summary, robot: {
    online: true, active_mode: 'NAVIGATING', current_task_id: 'restaurant'
  } })
  const { page } = await open('/dispatch')
  expect(page.text().match(/近期已到达/g)).toHaveLength(1)
  expect(page.text()).not.toContain('当前目的地')
  DashboardSocket.current.onopen()
  await nextTick()
  expect(page.text()).toContain('正在前往 · 全日餐厅')
  await DashboardSocket.current.send({ type: 'hub.event', event: {
    ...nav('restaurant', 'FAILED'), event_id: 'terminal'
  } })
  expect(page.text()).not.toContain('当前目的地')
  expect(page.text().match(/近期已到达/g)).toHaveLength(1)
})

const turn = (event_id: string, timestamp: string) => ({ event_id, timestamp, event_type: 'dialogue_turn_metrics' })
it('compares equal time windows in Shanghai and de-duplicates live dialogue events', async () => {
  const midnight = turn('midnight', '2026-12-17T16:00:00Z')
  mocks.getEvents.mockImplementation(async (_, type) => ({ items: type ? [
    midnight, turn('today', '2026-12-18T12:00:00.500+08:00'),
    turn('yesterday', '2026-12-17T11:59:59+08:00'), turn('late', '2026-12-17T12:00:01+08:00')
  ] : [] }))
  const { page } = await open('/')
  const trend = page.get('[aria-label="今日对话趋势"]')
  expect(trend.text()).toContain('昨日同期 1 轮')
  expect(trend.text()).toContain('增加 1 轮')
  await DashboardSocket.current.send({ type: 'hub.event', event: midnight })
  expect(trend.text()).toContain('增加 1 轮')
  await DashboardSocket.current.send({ type: 'hub.event', event: turn('new', summary.generated_at) })
  expect(trend.text()).toContain('增加 2 轮')
})

it('withholds a misleading comparison when dialogue events are capped or unavailable', async () => {
  mocks.getEvents.mockImplementation(async (_, type) => ({
    items: type ? Array.from({ length: 500 }, (_, i) => turn(String(i), summary.generated_at)) : []
  }))
  const { page } = await open('/')
  const trend = page.get('[aria-label="今日对话趋势"]')
  expect(trend.text()).toContain('至少 500 轮')
  expect(trend.text()).toContain('昨日同期数据不完整')
  expect(trend.text()).not.toContain('增加')
  mocks.getEvents.mockRejectedValue(new Error('offline'))
  await page.get('[aria-label="刷新数据"]').trigger('click')
  await flushPromises()
  expect(trend.text()).toContain('对话趋势暂不可用')
})

it('preserves the PMS workspace and shares E-stop warnings there', async () => {
  const { page, button } = await open('/lobby')
  expect(page.get('iframe').attributes('src')).toContain('/pms/?embed=1#lobby')
  await button('耗材补货').trigger('click')
  expect(page.get('iframe').attributes('src')).toContain('#supplies')
  await DashboardSocket.current.send({ type: 'dashboard.snapshot', data: {
    ...summary, mutex: { current: { task_kind: 'manual_estop' } }, robot: { online: true, estop: null }
  } })
  expect(page.get('[role="alert"]').text()).toContain('急停状态未确认')
})

it('does not label a rejected or timed-out request as offline when telemetry is online', async () => {
  const online = { ...summary, robot: { online: true, estop: false } }
  mocks.getDashboardSummary.mockResolvedValue(online)
  mocks.triggerRobotEstop.mockResolvedValue({ ok: true, robot_notified: false, program_stopped: false })
  const { page, button } = await open('/dispatch')
  DashboardSocket.current.onopen()
  await button('软急停').trigger('click')
  await page.get('#estop-reason').setValue('abnormal_motion')
  await button('发送软急停指令').trigger('click')
  await flushPromises()
  expect(mocks.triggerRobotEstop).toHaveBeenCalledWith('abnormal_motion')
  expect(page.get('[role="alert"]').text()).toContain('急停未获机器人确认')
  expect(page.get('[role="alert"]').text()).not.toContain('离线')
  expect(page.get('[role="alert"]').text()).toContain('本机急停')
})

it('preserves zero first-audio latency and leaves unmeasured samples blank', async () => {
  const { page } = await open('/')
  const metrics = page.get('[aria-label="核心运行指标"]')
  expect(metrics.text()).toMatch(/对话首响时间\s*--/)
  await DashboardSocket.current.send({ type: 'dashboard.snapshot', data: {
    ...summary, kpis: { ...summary.kpis, avg_response_ms: 0 }
  } })
  expect(metrics.text()).toMatch(/对话首响时间\s*0\s*ms/)
})

const noAudio = {
  turns: 0, samples: 0, missing_or_invalid: 0, coverage_pct: null,
  mean_ms: null, p95_ms: null, within_2s: 0, within_2s_pct: null, within_2s_all_turns_pct: null
}
const missingAudio = {
  ...noAudio, turns: 1, missing_or_invalid: 1, coverage_pct: 0, within_2s_all_turns_pct: 0
}
const zeroAudio = {
  turns: 1, samples: 1, missing_or_invalid: 0, coverage_pct: 100, mean_ms: 0, p95_ms: 0,
  within_2s: 1, within_2s_pct: 100, within_2s_all_turns_pct: 100
}

it('distinguishes unavailable wake statistics from zero turns and unmeasured turns', async () => {
  const { page } = await open('/')
  const panel = page.get('[aria-label="唤醒词到首音"]')
  expect(panel.text()).toContain('明细暂不可用')
  expect(panel.text()).not.toContain('0%')
  await DashboardSocket.current.send({ type: 'dashboard.snapshot', data: {
    ...summary, dialogue_stats: { first_audio: { overall: missingAudio, by_lang: { zh: missingAudio } } }
  } })
  expect(panel.text()).toContain('明细暂不可用')
  for (const overall of [noAudio, missingAudio]) {
    await DashboardSocket.current.send({ type: 'dashboard.snapshot', data: {
      ...summary, dialogue_stats: { first_audio: {
        overall, by_lang: { zh: overall, en: noAudio, ja: noAudio, ko: noAudio }
      } }
    } })
    if (!overall.turns) {
      expect(panel.text()).toContain('暂无唤醒词上报')
      expect(panel.find('table').exists()).toBe(false)
    } else {
      expect(panel.text()).toContain('已上报 1 轮唤醒，暂无有效首音样本')
      expect(panel.get('tbody tr').findAll('td').map(cell => cell.text()))
        .toEqual(['0 / 1', '1', '0.00%', '—', '—', '0 轮', '—', '0.00%'])
    }
  }
})

it('shows four language rows, both wake denominators and an unverified source independently of all triggers', async () => {
  mocks.getDashboardSummary.mockResolvedValue({
    ...summary, kpis: { ...summary.kpis, avg_response_ms: 320 }, dialogue_stats: { first_audio: {
      overall: { ...zeroAudio, turns: 2, missing_or_invalid: 1, coverage_pct: 50, within_2s_all_turns_pct: 50 },
      by_lang: { ko: missingAudio, ja: noAudio, zh: zeroAudio, en: noAudio }
    } }
  })
  const { page } = await open('/')
  expect(page.get('[aria-label="核心运行指标"]').text()).toMatch(/对话首响时间\s*320\s*ms/)
  const panel = page.get('[aria-label="唤醒词到首音"]')
  expect(panel.text()).toContain('D 累计上报 · 可能含演练数据 · 未经现场声学核验')
  expect(panel.findAll('tbody th').map(cell => cell.text())).toEqual(['总计', '中文', '英语', '日语', '韩语'])
  const rows = panel.findAll('tbody tr')
  expect(rows[0].findAll('td').map(cell => cell.text()))
    .toEqual(['1 / 2', '1', '50.00%', '0.00 ms', '0.00 ms', '1 轮', '100.00%', '50.00%'])
  expect(rows[1].text()).toContain('0.00 ms')
  expect(rows[2].text()).not.toContain('%')
  expect(rows[4].text()).toContain('0 / 1')
})

it('does not report a rejected required action as a running show', async () => {
  mocks.startProgram.mockResolvedValue({ ok: true, run: { status: 'FAILED', error: 'action_rejected' } })
  const { page, button } = await open()
  await button('开始演出').trigger('click')
  await flushPromises()
  expect(mocks.startProgram).toHaveBeenCalledOnce()
  expect(page.text()).toContain('节目未正常启动')
  expect(page.text()).not.toContain('节目已启动')
  expect(button('停止演出').element.disabled).toBe(true)
})

it('keeps both unconfirmed stop and dialogue recovery warnings after a show ends', async () => {
  const { page, button } = await open()
  await DashboardSocket.current.send({ type: 'hub.event', event: {
    event_type: 'program_execution_event', payload: { phase: 'STARTED', program_id: program.program_id }
  } })
  await DashboardSocket.current.send({ type: 'hub.event', event: {
    event_type: 'program_execution_event', payload: { phase: 'ACTION_PROGRESS', action_status: 'COMPLETED' }
  } })
  expect(button('停止演出').element.disabled).toBe(false)
  mocks.stopActiveProgram.mockResolvedValue({ stopped: true, run: {
    status: 'STOPPED', error: 'estop_unconfirmed dialogue_restore_unconfirmed'
  } })
  await button('停止演出').trigger('click')
  await flushPromises()
  expect(page.text()).toContain('机器人未确认急停')
  expect(page.text()).toContain('主动问候恢复未确认')
})


it('blocks a program launch while a P0 lock survives unknown telemetry', async () => {
  const { page, button } = await open()
  await DashboardSocket.current.send({ type: 'dashboard.snapshot', data: {
    ...summary, mutex: { current: { priority: 0, task_kind: 'estop_fault' } }, robot: { online: true, estop: null }
  } })
  expect(page.get('[role="alert"]').text()).toContain('安全锁定中')
  expect(button('开始演出').element.disabled).toBe(true)
  await DashboardSocket.current.send({ type: 'dashboard.snapshot', data: {
    ...summary, robot: { online: true, estop: false, active_mode: 'IDLE' }
  } })
  expect(button('开始演出').element.disabled).toBe(false)
})

it('respects a terminal event arriving before the program start response', async () => {
  let finish!: () => void
  mocks.startProgram.mockImplementationOnce(() => new Promise(resolve => {
    finish = () => resolve({ ok: true, run: { status: 'RUNNING', program_id: program.program_id } })
  }))
  const { page, button } = await open()
  await button('开始演出').trigger('click')
  await DashboardSocket.current.send({ type: 'hub.event', event: {
    event_type: 'program_execution_event', source_module: 'module_c',
    payload: { phase: 'FAILED', program_id: program.program_id }
  } })
  finish()
  await flushPromises()
  expect(page.text()).toContain('演出未能顺利完成')
  expect(button('停止演出').element.disabled).toBe(true)
})

it('keeps saved floors pending until A confirms the same version', async () => {
  const whitelist = { version: 3, guest_floors: [1], staff_floors: [1, 18], synced_to_robot: false }
  mocks.getFloorWhitelist.mockResolvedValue({ whitelist, elevator_events: [] })
  mocks.updateFloorWhitelist.mockResolvedValue({ whitelist, synced: false, reason: 'ack_timeout' })
  const { page, button } = await open('/dispatch')
  await button('保存并同步梯控').trigger('click')
  await flushPromises()
  expect(page.text()).toContain('白名单已保存，同步待执行')
  expect(page.text()).not.toContain('已同步机器人')
  mocks.getFloorWhitelist.mockResolvedValue({ whitelist: { ...whitelist, synced_to_robot: true }, elevator_events: [] })
  await page.get('[aria-label="刷新数据"]').trigger('click')
  await flushPromises()
  expect(page.text()).toContain('已同步机器人')
  expect(page.text()).not.toContain('同步待执行')
})

it('treats a navigation cancellation ACK as pending and never as a terminal', async () => {
  mocks.getDashboardSummary.mockResolvedValue({ ...summary, robot: { online: true, active_mode: 'NAVIGATING' } })
  mocks.cancelRobotNav.mockResolvedValue({ ok: true, robot_notified: true, task_id: 'guide', lock_released: false })
  const { page, button } = await open('/dispatch')
  await button('取消带路').trigger('click')
  await flushPromises()
  expect(page.text()).toContain('已受理取消请求，请核对带路终态')
  expect(page.text()).not.toContain('已取消带路')
})
