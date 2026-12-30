import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { __resetBotStateForTests, refreshNavigation } from '@/composables/useBotState'
import type { MapWorkspace } from '@/services/api'
import DispatchView from '@/views/DispatchView.vue'

function makeWorkspace(): MapWorkspace {
  return {
    ok: true,
    map_id: '1798522500001',
    active_map_id: '1798522500001',
    map_revision: 'map-rev-1',
    map_name: 'nanhu_hotel',
    source: 'backup_bundle',
    image_url: '/api/map/image?map_id=1798522500001',
    width: 600,
    height: 320,
    resolution: 0.05,
    origin: [-10, 10, 0],
    content_bounds: { min_u: 60, min_v: 40, max_u: 540, max_v: 280 },
    safety_margin_m: 0.35,
    has_overrides: false,
    waypoints: [
      {
        id: 'builtin:front_desk',
        map_id: '1798522500001',
        source: 'builtin',
        poi_id: 'front_desk',
        name: '前台',
        x: 2.0,
        y: 2.0,
        yaw: 0,
        category: 'builtin',
        note: '原图自带',
        enabled: true,
        overridden: false
      }
    ],
    zones: [
      {
        id: 'builtin:region_2',
        map_id: '1798522500001',
        source: 'builtin',
        name: '沙发禁区',
        zone_type: 'forbidden',
        points: [
          { x: 5, y: 1 },
          { x: 7, y: 1 },
          { x: 7, y: 3 },
          { x: 5, y: 3 }
        ],
        enabled: true,
        overridden: false
      }
    ]
  }
}

function makeMockFetch(overrides: Record<string, (url: string, init?: RequestInit) => unknown> = {}) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    for (const [prefix, handler] of Object.entries(overrides)) {
      if (url.startsWith(prefix)) {
        const data = await handler(url, init)
        return { ok: true, status: 200, json: async () => data, text: async () => JSON.stringify(data) }
      }
    }
    let data: unknown = { ok: true }
    if (url.startsWith('/api/state')) {
      data = {
        mock: true,
        motion_revision: 'rev-map-1',
        dashboard_motion_pending: false,
        motion_paused: false,
        motion_safety: { ok: true, code: null, detail: '', battery_min_pct: 92, battery_threshold_pct: 20 },
        active_task: null,
        robot_telemetry: { online: true, pose: { x: 0, y: 2, yaw: 0, floor: '1F' }, battery_pct: 92, charging: false, estop: false, localization_ok: true },
        robot_status: { online: true, telemetry: { online: true, pose: { x: 0, y: 2, yaw: 0, floor: '1F' }, battery_pct: 92, charging: false, estop: false, localization_ok: true } }
      }
    } else if (url.startsWith('/api/catalog')) {
      data = {
        pois: [{ poi_id: 'front_desk', name_zh: '大堂前台', floor: '1F', category: 'service' }],
        dining: [],
        gestures: [],
        dances: [],
        head_screen: []
      }
    } else if (url.startsWith('/api/map/list')) {
      data = { ok: true, active_map_id: '1798522500001', maps: [
        { map_id: '1798522500001', map_name: '一楼大堂', active: true, available: true },
        { map_id: 'second', map_name: '宴会区', active: false, available: true }
      ] }
    } else if (url.startsWith('/api/map/workspace')) {
      data = makeWorkspace()
    } else if (url.startsWith('/api/alerts')) {
      data = { alerts: [], unacked_count: 0 }
    } else if (url.startsWith('/api/whitelist/floors')) {
      data = { guest_floors: ['1F'], staff_floors: ['1F', '14F'] }
    } else if (url.startsWith('/api/checkin/sessions')) {
      data = { sessions: [] }
    }
    return { ok: true, status: 200, json: async () => data, text: async () => JSON.stringify(data) }
  })
}

async function clickMap(wrapper: ReturnType<typeof mount>, x = 200) {
  const svg = wrapper.get('[data-testid="map-svg"]')
  await svg.trigger('pointerdown', { button: 0, clientX: x, clientY: 120 })
  await svg.trigger('pointerup', { button: 0, clientX: x, clientY: 120 })
  await flushPromises()
}

function safeSnapshot(task: unknown, revision: string) {
  const tele = { map_id: '1798522500001', pose: { x: 0, y: 2, yaw: 0, floor: '1F' }, battery_pct: 92, charging: false,
    estop: false, localization_ok: true }
  return { mock: true, motion_revision: revision, dashboard_motion_pending: false, motion_paused: false, active_task: task,
    motion_safety: { ok: true, detail: '', battery_min_pct: 92, battery_threshold_pct: 20 }, robot_telemetry: tele,
    robot_status: { online: true, telemetry: tele } }
}

describe('DispatchView Interactive SLAM Map', () => {
  beforeEach(() => {
    __resetBotStateForTests()
    vi.stubGlobal('WebSocket', undefined)
  })

  afterEach(() => {
    __resetBotStateForTests()
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('never infers live robot coordinates or a working map from an opened map', async () => {
    const state = safeSnapshot(null, 'live-read')
    state.mock = false
    state.robot_telemetry.map_id = ''
    const dispatch = vi.fn()
    vi.stubGlobal('fetch', makeMockFetch({
      '/api/state': () => structuredClone(state),
      '/api/map/workspace': () => ({ ...makeWorkspace(), topology_confirmed: true }),
      '/api/robot/goto': dispatch
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    expect(wrapper.get('[data-testid="selected-map-status"]').text()).toBe('定位待核实')
    expect(wrapper.find('[data-testid="map-robot-marker"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="goto-front_desk"]').exists()).toBe(false)
    state.robot_telemetry.map_id = makeWorkspace().map_id
    state.robot_telemetry.pose.x = Number.NaN
    await refreshNavigation()
    expect(wrapper.find('[data-testid="map-robot-marker"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeDefined()
    state.robot_telemetry.pose.x = -20
    await refreshNavigation()
    expect(wrapper.find('[data-testid="map-robot-marker"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="selected-map-status"]').text()).toBe('定位待核实')
    expect(wrapper.text()).toContain('机器人位置超出底图范围')
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeDefined()
    state.robot_telemetry.pose.x = 1
    state.robot_telemetry.pose.yaw = Number.NaN
    await refreshNavigation()
    expect(wrapper.get('[data-testid="map-robot-marker"]').find('polygon').exists()).toBe(false)
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeUndefined()
    expect(dispatch).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('starts a new form after changing editing tools without retaining a previous waypoint id', async () => {
    const save = vi.fn((url: string, init?: RequestInit) => ({
      workspace: makeWorkspace(), waypoint: JSON.parse(String(init?.body))
    }))
    vi.stubGlobal('fetch', makeMockFetch({ '/api/map/waypoints': save }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    await wrapper.get('[data-testid="map-mode-waypoint"]').trigger('click')
    await wrapper.get('[data-testid="map-wp-front_desk"]').trigger('click')
    expect(wrapper.get('[data-testid="waypoint-form"]').text()).toContain('编辑导航点')
    await wrapper.get('[data-testid="map-mode-zone"]').trigger('click')
    await wrapper.get('[data-testid="map-mode-waypoint"]').trigger('click')
    expect(wrapper.get('[data-testid="waypoint-form"]').text()).toContain('新增自定义点位')
    await clickMap(wrapper)
    await wrapper.get('[data-testid="waypoint-form"]').trigger('submit')
    await flushPromises()
    expect(save).toHaveBeenCalledOnce()
    expect(save.mock.calls[0][1]?.method).toBe('POST')
    expect(save.mock.calls[0][0]).not.toContain('builtin')
    wrapper.unmount()
  })

  it('discards out-of-order checks, closed previews and invalid raster responses', async () => {
    const pending: Array<(value: unknown) => void> = []
    const check = vi.fn(() => new Promise(resolve => pending.push(resolve)))
    vi.stubGlobal('fetch', makeMockFetch({ '/api/map/check-point': check }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeDefined()
    await clickMap(wrapper)
    expect(check).not.toHaveBeenCalled()
    await wrapper.get('.map-raster').trigger('load')
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeUndefined()
    const passed = { allowed: true, x: 1, y: 2, map_id: '1798522500001', map_revision: 'map-rev-1' }
    await clickMap(wrapper)
    await clickMap(wrapper, 215)
    pending[1]({ allowed: false, reason: '定位待核实' })
    await flushPromises()
    pending[0](passed)
    await flushPromises()
    expect(wrapper.get('[data-testid="map-blocked-reason"]').text()).toContain('定位待核实')
    expect(wrapper.find('[data-testid="map-confirm-goto"]').exists()).toBe(false)
    await clickMap(wrapper)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    pending[2](passed)
    await flushPromises()
    expect(wrapper.find('[data-testid="map-preview-bubble"]').exists()).toBe(false)
    await clickMap(wrapper)
    await wrapper.get('.map-raster').trigger('error')
    pending[3](passed)
    await flushPromises()
    await clickMap(wrapper)
    expect(check).toHaveBeenCalledTimes(4)
    expect(wrapper.get('[data-testid="raster-status"]').text()).toContain('底图无法读取')
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="map-confirm-goto"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="map-mode-zone"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('times out a stalled image, ignores late loads and requires a fresh read before dispatch', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    vi.stubGlobal('fetch', makeMockFetch())
    const wrapper = mount(DispatchView)
    await flushPromises()
    const old = wrapper.get('.map-raster')
    await vi.advanceTimersByTimeAsync(20_001)
    await old.trigger('load')
    expect(wrapper.get('[data-testid="raster-status"]').text()).toContain('底图无法读取')
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="raster-status"] button').trigger('click')
    await flushPromises()
    await old.trigger('load')
    expect(wrapper.get('[data-testid="selected-map-status"]').text()).toBe('读取底图中')
    await wrapper.get('.map-raster').trigger('load')
    expect(wrapper.get('[data-testid="selected-map-status"]').text()).toBe('当前定位')
    wrapper.unmount()
  })

  it('shows a bridge notice, preserves the surveyed yaw and waits for a replacement raster after saving', async () => {
    const ws = makeWorkspace()
    const point = { ...ws.waypoints[0], id: 'builtin:pt_8', name: '电梯', poi_id: 'elevator', yaw: 6.2534 }
    ws.waypoints.push(point)
    const save = vi.fn((_url: string, _init?: RequestInit) => ({
      waypoint: point, workspace: { ...ws, image_url: ws.image_url + '&v=new', map_revision: 'new' }
    }))
    vi.stubGlobal('fetch', makeMockFetch({
      '/api/map/list': () => ({ ok: true, active_map_id: ws.map_id, maps: [], notice: '备份地图仅可编辑。' }),
      '/api/map/workspace': () => ws, '/api/map/waypoints/': save
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    expect(wrapper.text()).toContain('备份地图仅可编辑。')
    await wrapper.get('.map-raster').trigger('load')
    await wrapper.get('[data-testid="map-mode-waypoint"]').trigger('click')
    await wrapper.get('[data-testid="map-wp-elevator"]').trigger('click')
    const form = wrapper.get('[data-testid="waypoint-form"]')
    expect(form.findAll('input[type="number"][readonly]')).toHaveLength(3)
    expect((form.element as HTMLFormElement).checkValidity()).toBe(true)
    await form.trigger('submit')
    await flushPromises()
    expect(JSON.parse(String(save.mock.calls[0][1]?.body)).yaw).toBe(point.yaw)
    expect(wrapper.get('[data-testid="selected-map-status"]').text()).toBe('读取底图中')
    expect(wrapper.get('[data-testid="save-waypoint-btn"]').attributes('disabled')).toBeDefined()
    await wrapper.get('.map-raster').trigger('load')
    await wrapper.get('[data-testid="map-mode-navigate"]').trigger('click')
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('keeps edits on the selected robot map and cannot send to another map or display its pose', async () => {
    const second = { ...makeWorkspace(), map_id: 'second', map_name: '宴会区', map_revision: 'edit-v2', image_url: '/two.png', waypoints: [] }
    const create = vi.fn((url: string, init?: RequestInit) => {
      const data = JSON.parse(String(init?.body))
      return { ok: true, waypoint: { ...data, id: 'custom:two' }, workspace: { ...second, map_revision: 'edit-v3' } }
    })
    vi.stubGlobal('fetch', makeMockFetch({
      '/api/map/workspace': url => url.endsWith('=second') ? second : makeWorkspace(),
      '/api/map/waypoints': create
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    await wrapper.get('[data-testid="robot-map-select"]').setValue('second')
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    expect(wrapper.get('[data-testid="selected-map-status"]').text()).toBe('仅编辑')
    expect(wrapper.find('[data-testid="map-robot-marker"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="goto-front_desk"]').exists()).toBe(false)
    await wrapper.get('[data-testid="waypoint-form"] input[placeholder*="茶歇区"]').setValue('宴会区迎宾')
    expect(wrapper.get('[data-testid="save-waypoint-btn"]').attributes('disabled')).toBeDefined()
    await clickMap(wrapper)
    expect(wrapper.get('[data-testid="draft-waypoint-pin"]').exists()).toBe(true)
    await wrapper.get('[data-testid="waypoint-form"]').trigger('submit')
    await flushPromises()
    expect(create.mock.calls[0][0]).toBe('/api/map/waypoints?map_id=second&revision=edit-v2')
    await wrapper.get('[data-testid="robot-map-select"]').setValue('1798522500001')
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    expect(wrapper.get('[data-testid="selected-map-status"]').text()).toBe('当前定位')
    expect((wrapper.get('[data-testid="waypoint-form"] input').element as HTMLInputElement).value).toBe('')
    wrapper.unmount()
  })

  it('searches unbound map points and keeps their stars and recent dispatches on the correct map', async () => {
    const key = 'nanhu.dispatch.favorites.v1.mock'
    localStorage.removeItem(key)
    const ws = makeWorkspace()
    const native = { ...ws.waypoints[0], id: 'builtin:pt_1', name: '大堂东门', poi_id: '' }
    const dock = { ...native, id: 'builtin:pt_2', name: '充电桩', category: 'ops' }
    const send = vi.fn((_url: string, _init?: RequestInit) => ({ ok: true }))
    vi.stubGlobal('fetch', makeMockFetch({
      '/api/state': () => ({ ...safeSnapshot(null, 'a'), recent_dispatches: [
        { destination_id: native.id, map_id: ws.map_id, dispatched_at: '2026-12-29T12:15:00+08:00' }
      ] }),
      '/api/map/workspace': url => {
        const second = url.endsWith('=second')
        const map_id = second ? 'second' : ws.map_id
        return { ...ws, map_id, image_url: '/raster/' + map_id, hotel_catalog_available: false,
          welcome_origin_available: false, waypoints: [{ ...native, map_id, name: second ? '展厅侧门' : native.name }, dock] }
      },
      '/api/robot/goto-pose': send
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    expect(wrapper.find('[data-testid="goto-front_desk"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="goto-builtin:pt_2"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="waypoint-auto-return"]').exists()).toBe(false)
    await wrapper.get('[aria-label="搜索全部目的地"]').setValue('东门')
    expect(wrapper.get('[data-testid="map-wp-builtin:pt_1"] [data-testid="highlighted-stop"]').exists()).toBe(true)
    await wrapper.get('[aria-label="设为常用 · 大堂东门"]').trigger('click')
    await wrapper.get('[data-testid="scope-recent"]').trigger('click')
    await wrapper.get('[data-testid="goto-builtin:pt_1"]').trigger('click')
    await flushPromises()
    expect(JSON.parse(String(send.mock.calls[0][1]?.body))).toMatchObject({
      waypoint_id: native.id, auto_return: false, map_id: ws.map_id
    })
    await wrapper.get('[data-testid="robot-map-select"]').setValue('second')
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    await wrapper.get('[data-testid="map-mode-navigate"]').trigger('click')
    expect(wrapper.get('[data-testid="goto-builtin:pt_1"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="highlighted-stop"]').exists()).toBe(false)
    for (const scope of ['favorites', 'recent']) {
      await wrapper.get(`[data-testid="scope-${scope}"]`).trigger('click')
      expect(wrapper.find('[data-testid="goto-builtin:pt_1"]').exists()).toBe(false)
    }
    expect(send).toHaveBeenCalledOnce()
    wrapper.unmount()
    localStorage.removeItem(key)
  })

  it('does not mark a same-numbered point on a different editing map as the current target', async () => {
    const ws = makeWorkspace()
    const native = { ...ws.waypoints[0], id: 'builtin:pt_1', name: '东门', poi_id: '' }
    const task = { kind: 'nav', owner_id: 'nav-1', phase: 'NAVIGATING', custom_label: native.name,
      waypoint_id: native.id, map_id: ws.map_id }
    vi.stubGlobal('fetch', makeMockFetch({
      '/api/state': () => safeSnapshot(task, 'running'),
      '/api/map/workspace': url => {
        const second = url.endsWith('=second')
        const map_id = second ? 'second' : ws.map_id
        return { ...ws, map_id, image_url: '/raster/' + map_id, hotel_catalog_available: false,
          waypoints: [{ ...native, map_id, name: second ? '西门' : native.name }] }
      }
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    expect(wrapper.get('[data-testid="goto-builtin:pt_1"]').text()).toContain('当前目标')
    await wrapper.get('[data-testid="robot-map-select"]').setValue('second')
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    await wrapper.get('[data-testid="map-mode-navigate"]').trigger('click')
    expect(wrapper.get('[data-testid="goto-builtin:pt_1"]').text()).not.toContain('当前目标')
    expect(wrapper.text()).toContain('宾客目标 · 东门')
    wrapper.unmount()
  })

  it('saves a combined spatial task, keeps edits after failure and sends only the versioned waypoint reference', async () => {
    const ws = makeWorkspace()
    const wp = { ...ws.waypoints[0], id: 'custom:tea', source: 'custom' as const, name: '茶歇区', x: 5.497, y: 4.92, yaw: 0.1234, poi_id: '' }
    ws.waypoints.push(wp)
    const save = vi.fn((_url: string, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body))
      if (save.mock.calls.length === 1) throw new Error('模拟写入失败')
      return { ok: true, waypoint: { ...wp, ...body }, workspace: { ...ws, map_revision: 'saved-2', waypoints: [{ ...wp, ...body }] } }
    })
    const send = vi.fn((_url: string, _init?: RequestInit) => ({ ok: true }))
    vi.stubGlobal('fetch', makeMockFetch({
      '/api/map/workspace': () => ws,
      '/api/map/waypoints/': save,
      '/api/catalog': () => ({ pois: [], gestures: [{ id: 'point_left', label: '左向指引', kind: 'action', clearance_m: 2, arrival_clearance_m: 0.5 }],
        head_screen: [{ asset_id: 'hotel_expr_welcome', label_zh: '热情迎宾' }, { asset_id: 'hotel_banner_warn', label_zh: '警示' }] }),
      '/api/robot/goto-pose': send
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    await wrapper.get('[data-testid="map-mode-waypoint"]').trigger('click')
    await wrapper.get('[data-testid="map-wp-custom:tea"]').trigger('click')
    await wrapper.get('[data-testid="enable-waypoint-task"]').setValue(true)
    await wrapper.get('#wp-speech').setValue('茶歇区到了，请慢用。')
    await wrapper.get('[data-testid="arrival-expression"]').setValue('hotel_expr_welcome')
    await wrapper.get('[data-testid="arrival-gesture"]').setValue('point_left')
    const form = wrapper.get('[data-testid="waypoint-form"]')
    expect(form.text()).toContain('净空 ≥ 0.5 米')
    expect(form.text()).not.toContain('警示')
    expect((form.element as HTMLFormElement).checkValidity()).toBe(true)
    await form.trigger('submit')
    await flushPromises()
    expect((wrapper.get('#wp-speech').element as HTMLTextAreaElement).value).toBe('茶歇区到了，请慢用。')
    await form.trigger('submit')
    await flushPromises()
    expect(save).toHaveBeenCalledTimes(2)
    const [url, request] = save.mock.calls[1]
    expect(url).toBe('/api/map/waypoints/custom%3Atea?map_id=1798522500001&revision=map-rev-1')
    const body = JSON.parse(String(request?.body))
    expect(body).not.toHaveProperty('id')
    expect(body).toMatchObject({ name: '茶歇区', x: 5.497, y: 4.92, yaw: 0.1234,
      arrival: { speech: '茶歇区到了，请慢用。', gesture: 'point_left', expression: 'hotel_expr_welcome', lang: 'zh' } })
    await wrapper.get('[data-testid="map-mode-navigate"]').trigger('click')
    await wrapper.get('[aria-label="搜索全部目的地"]').setValue('茶歇')
    expect(wrapper.get('[data-testid="goto-custom-custom:tea"]').text()).toContain('语音 + 表情 + 动作')
    await wrapper.get('[data-testid="waypoint-auto-return"]').setValue(true)
    await wrapper.get('[data-testid="goto-custom:tea"]').trigger('click')
    await flushPromises()
    const dispatch = JSON.parse(String(send.mock.calls[0][1]?.body))
    expect(dispatch).toMatchObject({ waypoint_id: wp.id, map_revision: 'saved-2', map_id: ws.map_id, auto_return: true })
    expect(dispatch).not.toHaveProperty('arrival')
    wrapper.unmount()
  })

  it.each([false, true])('requires a current stop, hold and confirmation for rerouting (returning=%s)', async returning => {
    const task = { kind: 'nav', phase: 'WAITING_GUEST', owner_id: 'route', hold_id: 'stop-a', pause_reason: 'dashboard',
      paused_returning: returning, poi_id: returning ? 'welcome_origin' : 'ballroom' }
    let revision = 'read-a'
    const send = vi.fn((_url: string, _init?: RequestInit) => ({ ok: true }))
    vi.stubGlobal('fetch', makeMockFetch({
      '/api/state': () => safeSnapshot({ ...task }, revision),
      '/api/robot/goto': send
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    const dest = () => wrapper.get('[data-testid="goto-front_desk"]')
    expect(dest().attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="nav-reroute"]').trigger('click')
    await dest().trigger('click')
    expect(send).not.toHaveBeenCalled()
    expect(wrapper.get('dialog').text()).toContain(returning ? '暂停返航' : '暂停带路')
    revision = 'read-b'
    await refreshNavigation()
    expect(wrapper.get('dialog').text()).toContain('安全状态已刷新')
    expect(wrapper.find('[data-testid="reroute-confirm"]').exists()).toBe(false)
    await wrapper.get('[data-testid="reroute-review"]').trigger('click')
    expect(send).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="reroute-confirm"]').isVisible()).toBe(true)
    task.hold_id = 'stop-b'
    await refreshNavigation()
    expect(wrapper.find('dialog').exists()).toBe(false)
    expect(dest().attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="nav-reroute"]').trigger('click')
    await dest().trigger('click')
    await wrapper.get('[data-testid="reroute-confirm"]').trigger('click')
    await flushPromises()
    expect(send).toHaveBeenCalledOnce()
    expect(JSON.parse(String(send.mock.calls[0][1]?.body))).toMatchObject({ poi_id: 'front_desk', hold_id: 'stop-b',
      motion_revision: 'read-b', map_id: '1798522500001', map_revision: 'map-rev-1' })
    wrapper.unmount()
  })

  it.each([true, false])('confirms and preserves the new waypoint return policy (return=%s)', async enabled => {
    const ws = makeWorkspace()
    ws.waypoints.push({ ...ws.waypoints[0], id: 'custom:tea', name: '茶歇区', source: 'custom', poi_id: '' })
    let task = { kind: 'nav', phase: 'WAITING_GUEST', owner_id: 'route', hold_id: 'return-stop',
      paused_returning: true, poi_id: 'welcome_origin', pause_reason: 'dashboard' }
    const send = vi.fn((_url: string, _init?: RequestInit) => ({ ok: true }))
    vi.stubGlobal('fetch', makeMockFetch({
      '/api/state': () => safeSnapshot({ ...task }, 'read-a'),
      '/api/map/workspace': () => ws,
      '/api/robot/goto-pose': send
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    await wrapper.get('[data-testid="nav-reroute"]').trigger('click')
    await wrapper.get('[data-testid="waypoint-auto-return"]').setValue(enabled)
    await wrapper.get('[data-testid="goto-custom:tea"]').trigger('click')
    expect(wrapper.get('[data-testid="reroute-return-policy"]').text()).toContain(enabled ? '返回迎宾点' : '原地停留')
    expect(send).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="reroute-confirm"]').trigger('click')
    await flushPromises()
    expect(send).toHaveBeenCalledOnce()
    expect(JSON.parse(String(send.mock.calls[0][1]?.body))).toMatchObject({
      auto_return: enabled, hold_id: 'return-stop', waypoint_id: 'custom:tea', map_id: ws.map_id
    })
    task = { ...task, phase: 'NAVIGATING', paused_returning: false, hold_id: '', poi_id: 'pose:custom:tea',
      ...{ custom_label: '茶歇区', auto_return: enabled } }
    await refreshNavigation()
    await flushPromises()
    expect(wrapper.get('[data-testid="route-return-policy"]').text()).toContain(enabled ? '复检并返航' : '原地停留')
    wrapper.unmount()
  })

  it('keeps a typed zone name when completing on the canvas and shows only matching arrival receipts', async () => {
    const ws = makeWorkspace()
    ws.waypoints.push({ ...ws.waypoints[0], id: 'custom:tea', source: 'custom', name: '茶歇区', poi_id: '' })
    const receipt = { map_id: ws.map_id, waypoint_id: 'custom:tea', speech: 'completed', expression: 'shown', gesture: 'clearance_blocked' }
    const save = vi.fn((_url: string, init?: RequestInit) => ({ zone: JSON.parse(String(init?.body)), workspace: ws }))
    vi.stubGlobal('fetch', makeMockFetch({
      '/api/state': () => ({ ...safeSnapshot(null, 'read-1'), last_waypoint_arrival: { ...receipt } }),
      '/api/map/workspace': () => ws, '/api/map/zones': save
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    expect(wrapper.get('[data-testid="waypoint-receipt"]').text()).toContain('净空不足，已跳过')
    receipt.map_id = 'second'
    await refreshNavigation()
    expect(wrapper.find('[data-testid="waypoint-receipt"]').exists()).toBe(false)
    await wrapper.get('.map-raster').trigger('load')
    await wrapper.get('[data-testid="map-mode-zone"]').trigger('click')
    await wrapper.get('input[placeholder*="施工围挡"]').setValue('西门施工')
    await clickMap(wrapper)
    await clickMap(wrapper, 250)
    await wrapper.get('[data-testid="finish-zone-on-map"]').trigger('click')
    await flushPromises()
    expect(save).toHaveBeenCalledOnce()
    expect(JSON.parse(String(save.mock.calls[0][1]?.body)).name).toBe('西门施工')
    wrapper.unmount()
  })

  it('validates clicked map coordinates, shows blocked reasons, and dispatches goto-pose on confirm', async () => {
    let allow = true
    const gotoPose = vi.fn((_url, init?: RequestInit) => {
      expect(JSON.parse(String(init?.body))).toMatchObject({ x: 3.5, y: 2.0, motion_revision: 'rev-map-1',
        map_id: '1798522500001', map_revision: 'map-rev-1', label: '地图选点' })
      return { ok: true, task_id: 99 }
    })
    vi.stubGlobal('fetch', makeMockFetch({
      '/api/map/check-point': () => allow
        ? { allowed: true, map_id: '1798522500001', map_revision: 'map-rev-1', code: 'OK', reason: '可安全前往', x: 3.5, y: 2.0, yaw: 0, distance_m: 3.5, preview_path: [{ x: 0, y: 2 }, { x: 3.5, y: 2 }] }
        : { allowed: false, code: 'IN_FORBIDDEN_ZONE', reason: '命中禁行区「沙发禁区」', x: 6.0, y: 2.0 },
      '/api/robot/goto-pose': gotoPose
    }))

    const wrapper = mount(DispatchView)
    await flushPromises()
    expect(wrapper.get('[data-testid="lobby-map-canvas"]').exists()).toBe(true)
    await wrapper.get('.map-raster').trigger('load')
    expect(wrapper.get('[data-testid="map-robot-marker"]').exists()).toBe(true)

    const svg = wrapper.get('[data-testid="map-svg"]')
    // First click -> allowed preview bubble
    await svg.trigger('pointerdown', { button: 0, clientX: 200, clientY: 120 })
    await svg.trigger('pointerup', { button: 0, clientX: 200, clientY: 120 })
    await flushPromises()
    expect(wrapper.get('[data-testid="map-preview-bubble"]').text()).toContain('地图预检通过')
    expect(gotoPose).not.toHaveBeenCalled()

    await wrapper.get('[data-testid="map-confirm-goto"]').trigger('click')
    await flushPromises()
    expect(gotoPose).toHaveBeenCalledOnce()

    // Second click -> blocked zone reason
    allow = false
    await svg.trigger('pointerdown', { button: 0, clientX: 300, clientY: 120 })
    await svg.trigger('pointerup', { button: 0, clientX: 300, clientY: 120 })
    await flushPromises()
    expect(wrapper.get('[data-testid="map-blocked-reason"]').text()).toContain('沙发禁区')
    expect(wrapper.find('[data-testid="map-confirm-goto"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('switches right sidebar to waypoint & virtual wall editor and supports reset defaults', async () => {
    const ws = makeWorkspace()
    const createWp = vi.fn((_url, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body))
      const created = { ...ws.waypoints[0], id: 'custom:tea', source: 'custom' as const, name: body.name, x: body.x, y: body.y, poi_id: '' }
      return { ok: true, waypoint: created, workspace: { ...ws, has_overrides: true, waypoints: [...ws.waypoints, created] } }
    })
    const resetFn = vi.fn(() => ({ ...ws, has_overrides: false }))
    vi.stubGlobal('fetch', makeMockFetch({
      '/api/map/waypoints': createWp,
      '/api/map/reset': resetFn
    }))

    const wrapper = mount(DispatchView)
    await flushPromises()
    await wrapper.get('.map-raster').trigger('load')
    await wrapper.get('[data-testid="map-mode-waypoint"]').trigger('click')
    expect(wrapper.get('[data-testid="map-editor-panel"]').text()).toContain('导航点管理')
    await wrapper.get('[data-testid="waypoint-form"] input[placeholder*="茶歇区"]').setValue('茶歇区')
    await clickMap(wrapper)
    await wrapper.get('[data-testid="waypoint-form"]').trigger('submit')
    await flushPromises()
    expect(createWp).toHaveBeenCalledOnce()

    // Switch to navigate mode and confirm custom waypoint appears in quick dispatch list
    await wrapper.get('[data-testid="map-mode-navigate"]').trigger('click')
    expect(wrapper.get('[data-testid="goto-custom-custom:tea"]').text()).toContain('茶歇区')

    // Reset defaults through confirmation dialog
    await wrapper.get('[data-testid="map-mode-zone"]').trigger('click')
    expect(wrapper.get('[data-testid="map-editor-panel"]').text()).toContain('虚拟墙与禁行区')
    await wrapper.get('[data-testid="map-reset-defaults"]').trigger('click')
    await wrapper.get('[data-testid="map-reset-confirm"]').trigger('click')
    await flushPromises()
    expect(resetFn).toHaveBeenCalledOnce()
    wrapper.unmount()
  })
})
