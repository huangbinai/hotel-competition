import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import App from '@/App.vue'
import EstopModal from '@/components/EstopModal.vue'
import dashboardRouter from '@/router'
import { __resetBotStateForTests, refreshAlerts, refreshNavigation, useBotState } from '@/composables/useBotState'
import { useDispatchControl } from '@/composables/useDispatchControl'
import { api, type ActionResponse } from '@/services/api'

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}

class Socket {
  static latest: Socket
  onmessage!: (msg: { data: string }) => void
  constructor() { Socket.latest = this }
  close() {}
  sendFrame(type: string, data: object) { this.onmessage({ data: JSON.stringify({ type, data }) }) }
}

function state(version: number, phase = '') {
  return {
    state_instance: 'current', task_version: version,
    motion_revision: `read-${version}`, motion_paused: false, dashboard_motion_pending: false,
    active_task: phase ? { kind: 'nav', phase, owner_id: 'guide', task_id: 7 } : null,
    robot_status: { online: true }, unacked_alerts_count: version,
    robot_telemetry: { battery_pct: 90, estop: false, charging: false, localization_ok: true, pose: { floor: '1F' } },
    motion_safety: { ok: true, battery_min_pct: 90, battery_threshold_pct: 15 }
  }
}

async function shortcuts() {
  vi.spyOn(api, 'getHealth').mockResolvedValue({ mock: true, robot_online: true } as Awaited<ReturnType<typeof api.getHealth>>)
  vi.spyOn(api, 'getPrograms').mockResolvedValue({ programs: [] })
  vi.spyOn(api, 'getProgramRuns').mockResolvedValue({ runs: [] } as never)
  vi.spyOn(api, 'getCatalog').mockResolvedValue({
    dances: [], gestures: [{ id: 'wave_hands', label: '挥手问候', clearance_m: 2 }], head_screen: []
  } as never)
  vi.spyOn(api, 'getProgramLive').mockResolvedValue({ active: null })
  const router = createRouter({ history: createMemoryHistory(), routes: dashboardRouter.options.routes })
  await router.push('/programs')
  await router.isReady()
  const wrapper = mount(App, { global: { plugins: [router] } })
  await flushPromises()
  const button = (label: string) => wrapper.findAll('button').find(b => b.text().includes(label))!
  await button('现场快捷操控').trigger('click')
  await wrapper.get('[aria-label="播报内容"]').setValue('欢迎光临')
  return { wrapper, button }
}

beforeEach(() => {
  __resetBotStateForTests()
  vi.stubGlobal('WebSocket', Socket)
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  vi.spyOn(api, 'getState').mockResolvedValue(state(1))
  vi.spyOn(api, 'getAlerts').mockResolvedValue({ count: 0, unacked_count: 1, alerts: [] })
})

afterEach(() => {
  __resetBotStateForTests()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

it.each(['snapshot', 'event'])('does not replace a confirmed stop warning with a late socket %s', async type => {
  vi.mocked(api.getState).mockResolvedValue(state(9, 'STOP_UNCONFIRMED'))
  const bot = useBotState()
  await flushPromises()
  const old = state(8, 'NAVIGATING')
  Socket.latest.sendFrame(type, type === 'event'
    ? { name: 'active_task_changed', category: 'robot', payload: old }
    : old)
  expect(bot.stopUnconfirmed.value).toBe(true)
  expect(bot.activeTask.value?.phase).toBe('STOP_UNCONFIRMED')
})

it('keeps task events ordered even when publication was delayed behind a newer event', async () => {
  const bot = useBotState()
  await flushPromises()
  for (const payload of [state(5, 'GUEST_STOPPING'), state(3, 'NAVIGATING')]) {
    Socket.latest.sendFrame('event', { name: 'active_task_changed', category: 'robot', payload })
  }
  expect(bot.activeTask.value?.phase).toBe('GUEST_STOPPING')
  expect(bot.motionRevision.value).toBe('')
})

it('does not allow a slow alert history to lower the count from a newer state read', async () => {
  const bot = useBotState()
  await flushPromises()
  const old = deferred<Awaited<ReturnType<typeof api.getAlerts>>>()
  vi.mocked(api.getAlerts).mockReturnValueOnce(old.promise)
  const history = refreshAlerts()
  vi.mocked(api.getState).mockResolvedValue(state(6))
  await refreshNavigation()
  old.resolve({ count: 0, unacked_count: 0, alerts: [] })
  await history
  expect(bot.unackedAlertsCount.value).toBe(6)
})

it('does not allow a slow state read to overwrite the count from a newer alert response', async () => {
  const bot = useBotState()
  await flushPromises()
  const old = deferred<Record<string, unknown>>()
  vi.mocked(api.getState).mockReturnValueOnce(old.promise)
  const pending = refreshNavigation()
  vi.mocked(api.getAlerts).mockResolvedValue({ count: 0, unacked_count: 0, alerts: [] })
  await refreshAlerts()
  old.resolve(state(4))
  await pending
  expect(bot.unackedAlertsCount.value).toBe(0)
})

it('preserves a brake message if a previous dispatch completes after a view change', async () => {
  const bot = useBotState()
  const oldView = useDispatchControl(ref([]))
  await flushPromises()
  const old = deferred<ActionResponse>()
  vi.spyOn(api, 'gotoPoi').mockReturnValue(old.promise)
  const sending = oldView.dispatch({ id: 'front_desk', name: '前台', stop: '前台', floor: '1F', note: '' })
  expect(api.gotoPoi).toHaveBeenCalledOnce()
  vi.mocked(api.getState).mockResolvedValue(state(2, 'NAVIGATING'))
  await refreshNavigation()
  const newView = useDispatchControl(ref([]))
  vi.spyOn(api, 'pauseNav').mockResolvedValue({ ok: false, stop_unconfirmed: true })
  await newView.changeGuide()
  expect(bot.toastMessage.value).toContain('停车未确认')
  old.resolve({ ok: true })
  await sending
  expect(bot.toastMessage.value).toContain('停车未确认')
})

it('keeps dispatch and unlocking disabled when a fresh read overtakes the emergency stop request', async () => {
  const { wrapper } = await shortcuts()
  const pending = deferred<{ ok: boolean }>()
  vi.spyOn(api, 'estop').mockReturnValue(pending.promise)
  const bot = useBotState()
  try {
    expect(bot.motionRevision.value).toBeTruthy()
    wrapper.getComponent(EstopModal).vm.$emit('confirm', '现场急停')
    expect(api.estop).toHaveBeenCalledOnce()
    await refreshNavigation()
    expect(bot.motionRevision.value).toBe('')
    expect(bot.canReleaseLock.value).toBe(false)
    expect(bot.motionBlock.value).toContain('急停')
  } finally {
    pending.resolve({ ok: true })
    await flushPromises()
    wrapper.unmount()
  }
})

it.each([true, false])('ignores the late broadcast reply after stop (success %s)', async ok => {
  const { wrapper, button } = await shortcuts()
  const pending = deferred<Awaited<ReturnType<typeof api.broadcastTts>>>()
  vi.spyOn(api, 'broadcastTts').mockReturnValue(pending.promise)
  vi.spyOn(api, 'stopTts').mockResolvedValue({ ok: true, stopped: true })
  const bot = useBotState()
  try {
    await button('立即播报').trigger('click')
    expect(api.broadcastTts).toHaveBeenCalledOnce()
    await button('停止播报').trigger('click')
    await flushPromises()
    expect(bot.toastMessage.value).toContain('已停止')
    pending.resolve({ ok, detail: '已过期的播报回复' })
    await flushPromises()
    expect(bot.toastMessage.value).toContain('已停止')
    expect(wrapper.text()).not.toContain('已过期的播报回复')
  } finally {
    wrapper.unmount()
  }
})

it('prevents a new broadcast until a previous stop has returned', async () => {
  const { wrapper, button } = await shortcuts()
  const pending = deferred<{ ok: boolean }>()
  vi.spyOn(api, 'stopTts').mockReturnValue(pending.promise)
  const broadcast = vi.spyOn(api, 'broadcastTts')
  try {
    await button('停止播报').trigger('click')
    await button('立即播报').trigger('click')
    expect(broadcast).not.toHaveBeenCalled()
  } finally {
    pending.resolve({ ok: true })
    await flushPromises()
    wrapper.unmount()
  }
})

it('does not resume receipt polling after leaving the shortcut view', async () => {
  vi.useFakeTimers()
  const { wrapper, button } = await shortcuts()
  const pending = deferred<ActionResponse>()
  vi.spyOn(api, 'performAction').mockReturnValue(pending.promise)
  const read = vi.spyOn(api, 'getActionReceipt').mockResolvedValue({ ok: true, status: 'STARTED' })
  await button('挥手问候').trigger('click')
  await wrapper.get('[data-testid="quick-action-confirm-btn"]').trigger('click')
  expect(api.performAction).toHaveBeenCalledOnce()
  wrapper.unmount()
  pending.resolve({ ok: true, status: 'STARTED', cmd_id: 'abcdef123456' })
  await flushPromises()
  await vi.advanceTimersByTimeAsync(2600)
  expect(read).not.toHaveBeenCalled()
})

it('preserves emergency feedback when a quick action completes late', async () => {
  const { wrapper, button } = await shortcuts()
  const pending = deferred<ActionResponse>()
  vi.spyOn(api, 'performAction').mockReturnValue(pending.promise)
  const bot = useBotState()
  try {
    await button('挥手问候').trigger('click')
    await wrapper.get('[data-testid="quick-action-confirm-btn"]').trigger('click')
    expect(api.performAction).toHaveBeenCalledOnce()
    bot.estopPending.value = true
    bot.showToast('急停正在确认', 'warn')
    pending.resolve({ ok: true, status: 'COMPLETED', cmd_id: 'abcdef123456' })
    await flushPromises()
    expect(bot.toastMessage.value).toBe('急停正在确认')
    expect(button('立即播报').attributes('disabled')).toBeDefined()
  } finally {
    wrapper.unmount()
  }
})
