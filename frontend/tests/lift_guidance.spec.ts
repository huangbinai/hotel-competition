import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import DispatchTaskPanel from '@/components/dispatch/DispatchTaskPanel.vue'
import { __resetBotStateForTests, refreshNavigation, useBotState } from '@/composables/useBotState'
import { useDispatchControl } from '@/composables/useDispatchControl'
import { api, type ActiveTask, type LiftGuidance } from '@/services/api'

const guide: LiftGuidance = {
  destination: 'restaurant', lang: 'zh', floor: 13, name: '嘉·咖啡西餐厅', prompt: '请乘电梯到十三楼。',
  arrived: false, auto_return: true, speech: 'pending', gesture: 'pending'
}
const route: ActiveTask = {
  kind: 'nav', owner_id: 'test-route', task_id: 20, phase: 'NAVIGATING', poi_id: 'restaurant', target_poi: 'elevator',
  dining_floor: 13, dining_name: guide.name, lift_guidance: guide, started_at: '2026-12-30T10:02:00+08:00'
}

let task: ActiveTask | null
let online: boolean

async function panel() {
  const control = useDispatchControl(ref([]))
  // jsdom only invalidates its computed display cache for nodes attached to the document.
  const wrapper = mount(DispatchTaskPanel, { attachTo: document.body, props: { control, dining: [], pois: [], catalogNotice: '' } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  __resetBotStateForTests()
  task = { ...route }
  online = true
  vi.stubGlobal('WebSocket', undefined)
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ alerts: [] }) })))
  vi.spyOn(api, 'getState').mockImplementation(async () => ({
    motion_revision: 'test-view', motion_paused: false, dashboard_motion_pending: false,
    observed_at: '2026-12-30T10:02:26+08:00', active_task: task, robot_status: { online },
    robot_telemetry: { battery_pct: 90, estop: false, charging: false, localization_ok: true, pose: { floor: '1F' } },
    motion_safety: { ok: true, code: null, battery_min_pct: 90, battery_threshold_pct: 15 }
  }))
})

afterEach(() => {
  __resetBotStateForTests()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('乘梯指引的真实任务显示', () => {
  it('keeps destination and physical stop separate, preserving only the disclosure across a state refresh', async () => {
    const wrapper = await panel()
    expect(wrapper.get('[data-testid="nav-target"]').text()).toContain('宾客目标 · 嘉·咖啡西餐厅')
    expect(wrapper.get('[data-testid="nav-stop"]').text()).toContain('1F 电梯通道口')
    const detail = () => wrapper.get('[data-testid="lift-guidance"]')
    expect(detail().text()).toContain('任务用时 00:26')
    expect(detail().text()).toContain('梯控未接入')
    expect(detail().get('[data-testid="lift-arrival"]').text()).toContain('带路中')
    expect(detail().text()).not.toContain('已完成')
    expect(detail().get('button').attributes('aria-expanded')).toBe('false')
    await detail().get('button').trigger('click')
    expect(detail().get('button').attributes('aria-expanded')).toBe('true')
    expect(detail().get('#lift-prompt').isVisible()).toBe(true)
    useBotState().invalidateMotion()
    await flushPromises()
    expect(wrapper.find('[data-testid="lift-guidance"]').exists()).toBe(false)
    task = { ...route, phase: 'SPEAKING_ARRIVAL', lift_guidance: {
      ...guide, arrived: true, speech: 'running', gesture: 'clearance_blocked'
    } }
    await refreshNavigation()
    expect(detail().get('#lift-prompt').isVisible()).toBe(true)
    expect(detail().get('[data-testid="lift-speech"]').text()).toContain('播报中')
    expect(detail().get('[data-testid="lift-gesture"]').text()).toContain('净空不足，已跳过')
    task = { ...route, phase: 'RETURNING_ORIGIN', poi_id: 'welcome_origin', target_poi: 'welcome_origin',
      dining_floor: undefined, dining_name: undefined,
      lift_guidance: { ...guide, arrived: true, speech: 'unconfirmed', gesture: 'completed' } }
    await refreshNavigation()
    expect(detail().text()).toContain('嘉·咖啡西餐厅 · 13F')
    expect(detail().get('[data-testid="lift-speech"]').text()).toContain('结果待确认')
    expect(detail().get('[data-testid="lift-return"]').text()).toContain('返航中')
    expect(detail().text()).not.toMatch(/已乘梯|已到达13楼|已返回/)
    task = { ...route, owner_id: 'another-route' }
    await refreshNavigation()
    expect(detail().get('button').attributes('aria-expanded')).toBe('false')
    expect(detail().get('#lift-prompt').isVisible()).toBe(false)
    task = null
    await refreshNavigation()
    expect(wrapper.find('[data-testid="lift-guidance"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('only shows generic corridor directions when a person asks for the elevator', async () => {
    task = { ...route, poi_id: 'elevator', dining_floor: undefined, dining_name: undefined,
      lift_guidance: { ...guide, destination: 'elevator', lang: 'en', floor: undefined, name: undefined,
        prompt: 'Turn right at the notice board.', auto_return: false, gesture: 'disabled' } }
    const wrapper = await panel()
    const detail = wrapper.get('[data-testid="lift-guidance"]')
    expect(detail.text()).toContain('电梯口方向指引')
    expect(detail.text()).toContain('英语')
    expect(detail.text()).toContain('不自动返航')
    expect(detail.text()).toContain('未启用')
    expect(wrapper.text()).not.toMatch(/自行乘梯至|13F|13 楼|嘉·咖啡/)
    wrapper.unmount()
  })

  it('keeps the disclosure across a socket phase change and confirms only the matching return', async () => {
    let socket!: { onmessage: (event: { data: string }) => void }
    vi.stubGlobal('WebSocket', class {
      onmessage!: (event: { data: string }) => void
      constructor() { socket = this }
      close() {}
    })
    const event = (name: string, payload: Record<string, unknown>) => socket.onmessage({ data: JSON.stringify({
      type: 'event', data: { category: name === 'active_task_changed' ? 'robot' : 'nav', name, payload }
    }) })
    const wrapper = await panel()
    const { toastMessage } = useBotState()
    await wrapper.get('[data-testid="lift-guidance"] button').trigger('click')
    const returned = { task_id: 21, poi_id: 'welcome_origin', status: 'SUCCEEDED' }
    event('returned_origin', { ...returned, task_id: 20 })
    expect(toastMessage.value).toBe('')
    const arrival = { ...guide, arrived: true, speech: 'completed', gesture: 'completed' } as const
    task = { ...route, phase: 'RETURNING_ORIGIN', task_id: 21, target_poi: 'welcome_origin',
      poi_id: 'welcome_origin', dining_name: undefined, dining_floor: undefined, lift_guidance: arrival }
    event('active_task_changed', { active_task: { ...task, lift_guidance: { ...arrival, prompt: undefined } } })
    await flushPromises()
    expect(wrapper.find('#lift-prompt').exists()).toBe(false)
    await refreshNavigation()
    expect(wrapper.get('#lift-prompt').isVisible()).toBe(true)
    event('returned_origin', { ...returned, task_id: 20 })
    event('returned_origin', { ...returned, status: 'FAILED' })
    event('returned_origin', { ...returned, poi_id: 'front_desk' })
    expect(toastMessage.value).toBe('')
    event('returned_origin', returned)
    expect(toastMessage.value).toBe('机器人已返回迎宾点')
    wrapper.unmount()
  })

  it.each([
    { poi_id: 'elevator', dining_id: 'lobby_bar', dining_floor: 1, dining_name: '曜大堂吧' },
    { poi_id: 'front_desk', target_poi: 'front_desk' },
    { custom_label: '地图点' }, { mode: 'tour' }, { dining_id: 'yunhe' },
    { phase: 'GUEST_STOPPING' }, { phase: 'STOP_UNCONFIRMED' },
    { phase: 'RETURNING_ORIGIN', target_poi: 'welcome_origin' }
  ])('does not reuse guidance for another stop, an early return or a brake %o', async override => {
    task = { ...route, ...override }
    const wrapper = await panel()
    expect(wrapper.find('[data-testid="lift-guidance"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('removes stale receipts on disconnect and never reads the raw conversation', async () => {
    task = { ...route, raw_text: '本次对话不应展示', room_no: '1708', guest_label: '测试宾客' }
    const wrapper = await panel()
    expect(wrapper.text()).not.toMatch(/本次对话|1708|测试宾客/)
    online = false
    await refreshNavigation()
    expect(wrapper.find('[data-testid="lift-guidance"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
