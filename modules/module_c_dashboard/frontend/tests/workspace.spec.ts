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
import SecurityView from '@/views/SecurityView.vue'

vi.mock('@/services/api', () => ({
  withBase: (path: string) => path,
  api: {
    getDashboardSummary: vi.fn(), getEvents: vi.fn(), getFloorWhitelist: vi.fn(),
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
  kpis: { unacknowledged_alerts: 1 }, robot: { online: false, estop: false },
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
      { path: '/programs', component: ProgramsView }, { path: '/security', component: SecurityView },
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

it('finds an older pending alert behind 40 handled alerts and clears it after acknowledgement', async () => {
  const { page, button } = await open('/security')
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
  [false, '机器人离线，指令未送达'],
  [true, '已发送软急停指令，尚未确认'],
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
  await button('节目与定时').trigger('click')
  await page.get('input[aria-label="节目名称"]').setValue('未保存的演出')
  await button('新建').trigger('click')
  await page.get('button[title="删除"]').trigger('click')
  expect(mocks.deleteProgram).not.toHaveBeenCalled()
  await router.push('/security')
  expect(router.currentRoute.value.path).toBe('/programs')
  expect(confirm).toHaveBeenCalledTimes(3)
  page.unmount()
  const restored = await open()
  expect(restored.page.text()).toContain('已恢复未保存的草稿')
  expect(restored.page.text()).toContain('未保存的演出')
  mocks.updateProgram.mockImplementation(async (_, data) => ({ ok: true, program: data }))
  await restored.button('保存').trigger('click')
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
  await button('一键启动').trigger('click')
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

it('keeps the mobile timeline open when reordering and offers a stop action from the inspector', async () => {
  const { page, button } = await open()
  await page.get('button[title="下移"]').trigger('click')
  expect(button('时间轴').attributes('aria-pressed')).toBe('true')
  await button('编辑与定时').trigger('click')
  await DashboardSocket.current.send({ type: 'hub.event', event: {
    event_type: 'program_execution_event', payload: { phase: 'STARTED', program_id: program.program_id }
  } })
  expect(button('停止演出').element.disabled).toBe(false)
  expect(button('停止演出').classes()).toContain('lg:hidden')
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
  const { page } = await open('/lobby')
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
