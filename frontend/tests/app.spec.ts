import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import AppShell from '@/components/AppShell.vue'
import DashboardView from '@/views/DashboardView.vue'
import DebugView from '@/views/DebugView.vue'
import DispatchView from '@/views/DispatchView.vue'
import PmsView from '@/views/PmsView.vue'
import ProgramsView from '@/views/ProgramsView.vue'
import { __resetBotStateForTests, parseBatteryPct, refreshNavigation } from '@/composables/useBotState'
import { formatHumanEvent } from '@/data/hotelCatalog'

function mockJsonResponse(data: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => data,
    text: async () => JSON.stringify(data)
  }
}

const defaultHealth = {
  status: 'ok',
  version: '2.0.0',
  mode: 'mock',
  mock: true,
  robot_online: true,
  motion_paused: false,
  proactive_muted: false,
  voice_enabled: false,
  db_ok: true,
  uptime_sec: 12.5
}

const defaultSummary = {
  generated_at: '2026-12-27T10:15:00+08:00',
  mock: true,
  robot: {
    online: true,
    active_mode: 'IDLE',
    battery_pct: [82, 86],
    charging: false,
    estop: false,
    localization_ok: true,
    floor: '1F',
    motion_paused: false,
    motion_pause_reason: '',
    proactive_muted: false,
    active_task: null
  },
  kpis: {
    total_dialogue_turns: 36,
    avg_response_ms: 620.5,
    ota_triggered_count: 7,
    nav_arrived_count: 11,
    nav_total_terminal: 12,
    nav_success_rate: 0.917,
    task_completion_rate: 0.941
  },
  top_demands: [
    { category: '大堂带路', count: 12 },
    { category: '早餐与餐饮', count: 9 },
    { category: '周边游玩', count: 6 }
  ],
  dialogue_stats: {
    total_turns: 36,
    resolved_turns: 36,
    escalated_count: 1,
    by_lang: { zh: 22, en: 7, ja: 4, ko: 3 },
    ota_triggered_count: 7,
    ota_conversion_rate: 0.194,
    hourly_today: [0, 0, 0, 0, 0, 0, 1, 3, 5, 6, 4, 3, 2, 2, 3, 2, 2, 1, 1, 1, 0, 0, 0, 0],
    today_total: 36,
    yesterday_total: 30,
    first_audio: {
      overall: {
        turns: 36,
        samples: 36,
        count: 36,
        avg_ms: 620.5,
        mean_ms: 620.5,
        p95_ms: 1480,
        under_2s_count: 35,
        under_2s_rate: 0.972,
        within_2s_pct: 97.2
      },
      by_lang: {
        zh: { turns: 22, samples: 22, count: 22, avg_ms: 520, mean_ms: 520, p95_ms: 1200, under_2s_count: 22, under_2s_rate: 1, within_2s_pct: 100 },
        en: { turns: 7, samples: 7, count: 7, avg_ms: 710, mean_ms: 710, p95_ms: 1500, under_2s_count: 7, under_2s_rate: 1, within_2s_pct: 100 },
        ja: { turns: 4, samples: 4, count: 4, avg_ms: 780, mean_ms: 780, p95_ms: 1620, under_2s_count: 3, under_2s_rate: 0.75, within_2s_pct: 75 },
        ko: { turns: 3, samples: 3, count: 3, avg_ms: 790, mean_ms: 790, p95_ms: 1580, under_2s_count: 3, under_2s_rate: 1, within_2s_pct: 100 }
      }
    }
  },
  pms_summary: {
    occupancy: {
      occupied: 137,
      total: 225,
      occupancy_rate: 0.609,
      stayovers: 16,
      checked_out: 2,
      dirty: 2,
      date: '2026-12-27'
    },
    shortage_items: 4,
    replenishment_alerts: [
      { item: 'water', label_zh: '饮用水', stock: 20, safety: 20, demand_3d: 76, suggested: 76, unit: '瓶', level: 'urgent' }
    ]
  },
  unacked_alerts_count: 1,
  recent_events: [
    { id: 101, ts: '2026-12-27T10:12:00+08:00', category: 'robot', name: 'active_task_changed', payload: { owner_id: 'nav:1' } },
    { id: 102, ts: '2026-12-27T10:13:00+08:00', category: 'robot', name: 'nav_arrived', payload: { poi_id: 'front_desk' } },
    { id: 103, ts: '2026-12-27T10:14:00+08:00', category: 'head_screen', name: 'played', payload: { asset_id: 'hotel_expr_welcome' } }
  ]
}

const defaultAlerts = {
  count: 1,
  unacked_count: 1,
  alerts: [
    {
      id: 1,
      ts: '2026-12-27T10:10:00+08:00',
      level: 'WARN',
      code: 'CHECKIN_HANDOFF',
      message: '自助入住机外籍宾客请求前台协助',
      acknowledged: false,
      acknowledged_at: null,
      resolved: false,
      resolution_code: null,
      resolved_at: null
    }
  ]
}

function navigationState(task: unknown = null, revision = 'revision-1') {
  return {
    motion_revision: revision, dashboard_motion_pending: false, motion_paused: false,
    active_task: task, robot_telemetry: { ...defaultSummary.robot, pose: { floor: '1F' } },
    robot_status: { online: true, telemetry: defaultSummary.robot }
  }
}

const diningCatalog = {
  pois: [
    { poi_id: 'front_desk', name_zh: '前台', floor: '1F', category: 'service' },
    { poi_id: 'restaurant', name_zh: '嘉·咖啡西餐厅', floor: '1F', category: 'dining', colocated_with: 'elevator' },
    { poi_id: 'elevator', name_zh: '电梯通道口', floor: '1F', category: 'transit' }
  ],
  dining: [
    { key: 'restaurant', name: '嘉·咖啡西餐厅', floor: 13, number: null },
    { key: 'yunhe', name: '云禾中餐厅', floor: 12, number: null },
    { key: 'hexiaoguan', name: '禾小馆平价海鲜餐厅', floor: 12, number: null },
    { key: 'lobby_bar', name: '曜大堂吧', floor: 1, number: null },
    { key: 'chinese_private', name: '中餐包厢', floor: 12, number: null },
    { key: 'yunding', name: '云顶包厢', floor: 13, number: null },
    { key: 'vip_1', name: '1号包厢烟雨画楼', floor: 12, number: 1 },
    { key: 'vip_10', name: '10号包厢西塘廊影', floor: 12, number: 10 },
    { key: 'vip_12', name: '12号由拳包厢', floor: 13, number: 12 }
  ]
}

function makeFetchMock(overrides: Record<string, (url: string, init?: RequestInit) => unknown> = {}) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    for (const [prefix, handler] of Object.entries(overrides)) {
      if (url.startsWith(prefix)) {
        return mockJsonResponse(handler(url, init))
      }
    }
    if (url.startsWith('/api/health')) return mockJsonResponse(defaultHealth)
    if (url.startsWith('/api/dashboard/summary')) return mockJsonResponse(defaultSummary)
    if (url.startsWith('/api/alerts')) return mockJsonResponse(defaultAlerts)
    if (url.startsWith('/api/state')) {
      return mockJsonResponse({
        mock: true,
        ...navigationState(),
        proactive_muted: false,
        open_alerts: [],
        recent_events: defaultSummary.recent_events
      })
    }
    if (url.startsWith('/api/programs/runs')) return mockJsonResponse({ runs: [] })
    if (url.startsWith('/api/programs')) {
      if (init?.method === 'PUT') {
        const body = JSON.parse(String(init.body || '{}'))
        return mockJsonResponse({ ok: true, program: { program_id: 'prog_flash', ...body } })
      }
      return mockJsonResponse({
        programs: [
          {
            program_id: 'prog_flash',
            name: '大堂活力迎宾快闪',
            theme: 'lobby_activity',
            description: '大堂快闪迎宾',
            items: [{ type: 'gesture', label: '挥手致意', gesture_id: 'wave_hands', duration_sec: 2 }]
          }
        ]
      })
    }
    if (url.startsWith('/api/catalog')) {
      return mockJsonResponse({
        pois: [
          { poi_id: 'front_desk', name_zh: '前台', name_en: 'Front Desk', floor: '1F', category: 'service' }
        ],
        gestures: [{ id: 'wave_hands', label: '挥手致意', clearance_m: 2.0 }],
        dances: [{ id: 'solo_dance_01', label: '活力独舞', duration_sec: 21, clearance_m: 2.0 }],
        head_screen: [{ asset_id: 'hotel_expr_welcome', group: '酒店表情', label_zh: '热情迎宾', default_repeat: -1 }]
      })
    }
    if (url.startsWith('/api/whitelist/floors')) return mockJsonResponse({ guest_floors: ['1F'], staff_floors: ['1F', '13F'] })
    if (url.startsWith('/api/checkin/sessions')) return mockJsonResponse({ sessions: [] })
    if (url.startsWith('/api/head-screen/assets')) {
      return mockJsonResponse({ assets: [], last_asset_id: 'hotel_expr_welcome' })
    }
    if (url.startsWith('/api/debug/logs')) return mockJsonResponse({ count: 0, logs: [] })
    if (url.startsWith('/api/pms/overview')) {
      return mockJsonResponse({
        rooms: [
          { room_no: '1501', floor: 15, room_type: 'king', label: '湖景大床房', status: 'vacant_clean', guest_label: '' },
          { room_no: '1502', floor: 15, room_type: 'twin', label: '雅致双床房', status: 'occupied', guest_label: '王先生' }
        ],
        bookings: [
          {
            id: 7,
            booking_ref: 'BK1001',
            guest_label: '陈先生',
            room_no: '1502',
            status: 'reserved',
            created_at: '2026-12-27T10:00:00+08:00'
          }
        ],
        forecast: [
          {
            item: 'water',
            label_zh: '饮用水',
            unit: '瓶',
            stock: 20,
            safety: 20,
            day1_demand: 24,
            demand_3d: 76,
            replenish_qty: 76,
            status: 'shortage'
          }
        ],
        stats: {
          mode: 'demo_225',
          label: '全店演示',
          total_rooms: 225,
          occupied_rooms: 137,
          occupancy_rate: 0.609,
          total_bookings: 1,
          shortage_items: 1
        }
      })
    }
    return mockJsonResponse({ ok: true })
  })
}

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: DashboardView },
      { path: '/pms', component: PmsView },
      { path: '/dispatch', component: DispatchView },
      { path: '/programs', component: ProgramsView },
      { path: '/debug', component: DebugView }
    ]
  })
}

describe('V2 Compact Executive Cockpit Dashboard (Wave 3)', () => {
  beforeEach(() => {
    __resetBotStateForTests()
    vi.stubGlobal('WebSocket', undefined)
    vi.stubGlobal('fetch', makeFetchMock())
  })
  afterEach(() => {
    __resetBotStateForTests()
    vi.useRealTimers()
  })

  it('renders restrained 4-tab header with zero VIP/jargon/raw JSON on homepage', async () => {
    const router = makeRouter()
    router.push('/')
    await router.isReady()

    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()

    const desktopNav = wrapper.find('nav[aria-label="主导航"]')
    expect(desktopNav.findAll('a').map((a) => a.text())).toEqual(['运营总览', '房态与业务', '带路与安全 1', '节目演出'])
    expect(wrapper.find('nav[aria-label="移动导航"]').findAll('a')).toHaveLength(4)

    const text = wrapper.text()
    expect(text).toContain('嘉兴南湖雷迪森酒店')
    expect(text).toContain('84%')
    expect(text).toContain('宾客高频咨询需求排行')
    expect(text).toContain('四语接待分布与评价转化')
    expect(text).toContain('四语语音首响达标')
    expect(text).toContain('97.2%')
    expect(text).toContain('大堂带路到达')
    expect(text).toContain('大堂前台')

    // Zero VIP, login wall, engineering jargon, or raw JSON leaks
    expect(text.toLowerCase()).not.toContain('vip')
    expect(text).not.toContain('贵宾')
    expect(text).not.toContain('登录')
    expect(text).not.toContain('MOCK 仿真')
    expect(text).not.toContain('SQLite WAL')
    expect(text).not.toContain('active_task_changed')
    expect(text).not.toContain('owner_id')
    expect(text).not.toContain('poi_id')

    wrapper.unmount()
  })

  it('keeps PMS orders independent of robot dispatch while handling room conflicts', async () => {
    const welcomeSpy = vi.fn()
    const checkinSpy = vi.fn(() => ({ ok: false, error: 'ROOM_ALREADY_OCCUPIED', detail: '目标房间已被占用' }))
    vi.stubGlobal(
      'fetch',
      makeFetchMock({
        '/api/pms/bookings/7/welcome': welcomeSpy,
        '/api/pms/bookings/7/checkin': checkinSpy
      })
    )

    const router = makeRouter()
    router.push('/pms')
    await router.isReady()

    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()

    expect(wrapper.text().toLowerCase()).not.toContain('vip')
    expect(wrapper.text()).not.toContain('贵宾')
    expect(wrapper.text()).toContain('房态与预订')

    await wrapper.find('[data-testid="pms-tab-bookings"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('input[placeholder="单号（选填）"]').exists()).toBe(true)

    expect(wrapper.text()).not.toContain('手动召至前台')

    const checkinBtn = wrapper.findAll('button').find((b) => b.text().trim() === '入住')
    expect(checkinBtn).toBeDefined()
    await checkinBtn!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('目标房间已被占用')
    expect(welcomeSpy).not.toHaveBeenCalled()

    await wrapper.find('[data-testid="pms-tab-forecast"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('饮用水')

    wrapper.unmount()
  })

  it('distinguishes the hotel totals from simulated floor and room assignments', async () => {
    const view = (await (await makeFetchMock()('/api/pms/overview')).json()) as any
    vi.stubGlobal('fetch', makeFetchMock({ '/api/pms/overview': () => view }))
    const wrapper = mount(PmsView)
    await flushPromises()
    expect(wrapper.text()).toContain('全店演示 · 225 间')
    expect(wrapper.text()).toContain('客房位于 14–22 层')
    expect(wrapper.text()).toContain('演示按每层 25 间排布，房号、房型分布和订单均为模拟')
    wrapper.unmount()
  })

  it('inspects a room without changing status, filters maintenance and confirms cancellation with the source revision', async () => {
    const view = (await (await makeFetchMock()('/api/pms/overview')).json()) as any
    Object.assign(view, { business_date: '2026-12-28', source_revision: 'sample', sources: [] })
    view.rooms.push({ room_no: '1601', floor: 16, label: '标准间', room_type: 'twin', status: 'maintenance' })
    view.bookings[0].room_no = '1501'
    const patchRoom = vi.fn()
    const cancel = vi.fn((_url: string, init?: RequestInit) => {
      expect(init?.headers).toMatchObject({ 'X-Pms-Revision': 'sample' })
      view.bookings[0].status = 'cancelled'
      return { ok: true }
    })
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/overview': () => structuredClone(view), '/api/pms/rooms/': patchRoom, '/api/pms/bookings/7/cancel': cancel
    }))
    const wrapper = mount(PmsView)
    await flushPromises()
    await wrapper.get('[data-testid="room-1501"]').trigger('click')
    expect(patchRoom).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="room-actions"]').text()).not.toContain('转维修')
    await wrapper.findAll('.filter').find(b => b.text().includes('维修'))!.trigger('click')
    expect(wrapper.findAll('.tile')).toHaveLength(1)
    await wrapper.get('[data-testid="pms-tab-bookings"]').trigger('click')
    expect(wrapper.get('[aria-label="选择房号"]').text()).not.toContain('1601')
    expect(wrapper.findAll('input[type="date"]').map(i => (i.element as HTMLInputElement).value)).toEqual(['2026-12-28', '2026-12-29'])
    await wrapper.findAll('button').find(b => b.text() === '取消预订')!.trigger('click')
    expect(cancel).not.toHaveBeenCalled()
    await wrapper.findAll('button').find(b => b.text() === '确认取消')!.trigger('click')
    await flushPromises()
    expect(cancel).toHaveBeenCalledTimes(1)
    expect(wrapper.get('[data-testid="booking-7"]').text()).toContain('已取消')
    wrapper.unmount()
  })

  it('requires a new room choice if another desk takes the selected room', async () => {
    const view = (await (await makeFetchMock()('/api/pms/overview')).json()) as any
    Object.assign(view, { business_date: '2026-12-28', source_revision: 'sample', sources: [] })
    view.rooms.push({ room_no: '1503', floor: 15, label: '标准间', room_type: 'twin', status: 'vacant_clean' })
    const create = vi.fn()
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/overview': () => structuredClone(view), '/api/pms/bookings': create
    }))
    const wrapper = mount(PmsView)
    await flushPromises()
    await wrapper.get('[data-testid="pms-tab-bookings"]').trigger('click')
    const room = wrapper.get('[aria-label="选择房号"]')
    await room.setValue('1501')
    await wrapper.get('input[placeholder*="脱敏称呼"]').setValue('宾客')
    view.bookings.push({ ...view.bookings[0], id: 8, room_no: '1501', check_in: '2026-12-28', check_out: '2026-12-30' })
    await wrapper.findAll('button').find(b => b.text() === '刷新')!.trigger('click')
    await flushPromises()
    expect((room.element as HTMLSelectElement).value).toBe('')
    expect(wrapper.get('[role="alert"]').text()).toContain('1501 室在所选时段不可订')
    await wrapper.get('form').trigger('submit')
    expect(create).not.toHaveBeenCalled()
    await room.setValue('1503')
    expect(wrapper.get('button[type="submit"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('previews partial receipt, updates shortages and displays the inventory ledger after confirmation', async () => {
    const view = (await (await makeFetchMock()('/api/pms/overview')).json()) as any
    view.source_revision = 'source-test'
    const water = view.forecast[0]
    Object.assign(water, { revision: 4, daily_demand: [24, 26, 26], base_demand: [24, 26, 26], daily_bias: 0 })
    const receive = vi.fn((_url: string, init?: RequestInit) => {
      expect(JSON.parse(String(init?.body))).toEqual({ operation: 'receive', revision: 4, quantity: 24 })
      expect(init?.headers).toMatchObject({ 'X-Pms-Revision': 'source-test' })
      Object.assign(water, { stock: 44, replenish_qty: 52, revision: 5 })
      view.inventory_moves = [{ id: 1, ts: '2026-12-28T10:00:00+08:00', stock_before: 20, stock_after: 44, item: 'water', operation: 'receive' }]
      return { ok: true }
    })
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/overview': () => structuredClone(view), '/api/pms/inventory/water': receive
    }))
    const wrapper = mount(PmsView)
    await flushPromises()
    await wrapper.get('[data-testid="pms-tab-forecast"]').trigger('click')
    await wrapper.get('[aria-label="管理饮用水库存"]').trigger('click')
    await wrapper.get('[data-testid="stock-quantity"]').setValue('24')
    expect(wrapper.get('form').text()).toContain('仍需补货 52')
    expect(receive).not.toHaveBeenCalled()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(receive).toHaveBeenCalledTimes(1)
    expect(wrapper.get('[data-testid="inventory-water"]').text()).toContain('+52')
    expect(wrapper.get('details').text()).toContain('20 → 44')
    wrapper.unmount()
  })

  it('switches DispatchView right-column 2 sub-tabs with zero VIP text', async () => {
    const router = makeRouter()
    router.push('/dispatch')
    await router.isReady()

    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()

    expect(wrapper.text().toLowerCase()).not.toContain('vip')
    expect(wrapper.text()).not.toContain('贵宾')
    expect(wrapper.find('[data-testid="dispatch-tab-whitelist"]').attributes('aria-selected')).toBe('true')

    await wrapper.find('[data-testid="dispatch-tab-checkin"]').trigger('click')
    expect(wrapper.find('[data-testid="dispatch-tab-checkin"]').attributes('aria-selected')).toBe('true')
    expect(wrapper.text()).toContain('忆客自助入住伴随引导')

    expect(wrapper.find('[data-testid="dispatch-tab-headscreen"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('曲面头屏')

    wrapper.unmount()
  })

  it('switches ProgramsView 2 sub-tabs, removes VIP badge, and saves timeline editor via PUT', async () => {
    const putSpy = vi.fn((_url: string, init?: RequestInit) => ({
      ok: true,
      program: { program_id: 'prog_flash', ...JSON.parse(String(init?.body || '{}')) }
    }))
    vi.stubGlobal(
      'fetch',
      makeFetchMock({
        '/api/programs/prog_flash': putSpy
      })
    )

    const router = makeRouter()
    router.push('/programs')
    await router.isReady()

    const wrapper = mount(AppShell, { global: { plugins: [router] }, attachTo: document.body })
    await flushPromises()

    expect(wrapper.text()).toContain('1F 大堂 · 迎宾快闪')
    expect(wrapper.text().toLowerCase()).not.toContain('vip')

    await wrapper.find('[data-testid="programs-tab-actions"]').trigger('click')
    expect(wrapper.find('[data-testid="programs-tab-actions"]').attributes('aria-selected')).toBe('true')
    expect(wrapper.text()).toContain('活力独舞')
    expect(wrapper.text()).toContain('机器人头屏试播')
    expect(wrapper.text()).toContain('热情迎宾')

    await wrapper.find('[data-testid="programs-tab-list"]').trigger('click')
    await wrapper.find('[data-testid="edit-program-btn"]').trigger('click')
    await flushPromises()

    const editor = document.body.querySelector('[data-testid="program-editor-drawer"]')
    expect(editor).not.toBeNull()
    const saveBtn = Array.from(document.body.querySelectorAll('button')).find((b) => b.textContent?.includes('保存节目'))
    saveBtn!.click()
    await flushPromises()
    expect(putSpy).toHaveBeenCalledTimes(1)

    wrapper.unmount()
  })

  it('opens AlertBellDrawer, parses 2-slot battery_pct, and keeps /debug with single return pill', async () => {
    const ackSpy = vi.fn(() => ({ ok: true, alert: { ...defaultAlerts.alerts[0], acknowledged: true } }))
    const resolveSpy = vi.fn(() => ({ ok: true, alert: { ...defaultAlerts.alerts[0], acknowledged: true, resolved: true, resolution_code: 'handled_onsite' } }))
    vi.stubGlobal(
      'fetch',
      makeFetchMock({
        '/api/alerts/1/ack': ackSpy,
        '/api/alerts/1/resolve': resolveSpy
      })
    )

    expect(parseBatteryPct([80, 90])).toBe(85)
    expect(formatHumanEvent({ id: 1, ts: '2026-12-27T09:05:00+08:00', category: 'pms', name: 'booking_cancelled', payload: { room_no: '1501' } })?.title).toBe('取消预订')

    const router = makeRouter()
    router.push('/')
    await router.isReady()

    const wrapper = mount(AppShell, { global: { plugins: [router] }, attachTo: document.body })
    await flushPromises()

    await wrapper.find('[data-testid="open-alerts"]').trigger('click')
    await flushPromises()
    const ackBtn = Array.from(document.body.querySelectorAll('button')).find((b) => b.textContent?.includes('确认接手'))
    ackBtn!.click()
    await flushPromises()
    expect(ackSpy).toHaveBeenCalledTimes(1)

    const resolveBtn = Array.from(document.body.querySelectorAll('button')).find((b) => b.textContent?.includes('结案归档'))
    resolveBtn!.click()
    await flushPromises()
    expect(resolveSpy).toHaveBeenCalledTimes(1)

    await router.push('/debug')
    await flushPromises()
    const returnMatches = wrapper.text().match(/返回运营总览/g) ?? []
    expect(returnMatches).toHaveLength(1)

    wrapper.unmount()
  })

  it('pauses and resumes the same route independently of the global motion lock', async () => {
    let floor: string | null = null
    const task = { kind: 'nav', phase: 'NAVIGATING', owner_id: 'route-1', poi_id: 'front_desk', hold_id: '', pause_reason: '' }
    const pause = vi.fn((_url, init) => {
      expect(JSON.parse(init.body)).toEqual({ owner_id: 'route-1' })
      task.phase = 'WAITING_GUEST'
      task.hold_id = 'hold-1'
      task.pause_reason = 'dashboard'
      return { ok: true }
    })
    const resume = vi.fn((_url, init) => {
      expect(JSON.parse(init.body)).toEqual({ hold_id: 'hold-1', motion_revision: 'v-WAITING_GUEST' })
      task.phase = 'NAVIGATING'
      return { ok: true }
    })
    const fetch = makeFetchMock({
      '/api/dashboard/summary': () => ({ ...defaultSummary, robot: { ...defaultSummary.robot, floor: '' } }),
      '/api/state': () => ({ ...navigationState({ ...task }, `v-${task.phase}`), robot_telemetry: { pose: { floor } }, recent_events: [] }),
      '/api/robot/nav/pause': pause, '/api/robot/nav/resume': resume
    })
    vi.stubGlobal('fetch', fetch)
    const router = makeRouter()
    await router.push('/dispatch')
    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()
    const button = () => wrapper.get('[data-testid="guide-wait-toggle"]')
    expect(button().text()).toBe('暂停带路')
    await button().trigger('click')
    await flushPromises()
    expect(pause).toHaveBeenCalledOnce()
    expect(button().text()).toBe('继续带路')
    expect(wrapper.text()).toContain('等待期间不会自动出发')
    expect(wrapper.text()).toContain('本次由看板暂停')
    expect(wrapper.text()).toContain('楼层未确认')
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeDefined()
    expect(button().attributes('disabled')).toBeDefined()
    await button().trigger('click')
    expect(resume).not.toHaveBeenCalled()
    floor = '1F'
    await refreshNavigation()
    await flushPromises()
    await button().trigger('click')
    await flushPromises()
    expect(resume).toHaveBeenCalledOnce()
    expect(button().text()).toBe('暂停带路')
    expect(fetch.mock.calls.some(([url]) => String(url).includes('motion-pause'))).toBe(false)
    wrapper.unmount()
  })

  it.each([
    ['ARRIVED', '暂停带路'],
    ['SPEAKING_ARRIVAL', '暂停带路'],
    ['DWELLING', '暂停带路'],
    ['STOP_UNCONFIRMED', '重试停车'],
    ['WAITING_GUEST', '继续返航']
  ])('shows the appropriate tour control for %s', async (phase, label) => {
    const task = {
      kind: 'nav', mode: 'tour', owner_id: 'route-2', tour_index: 0, total_stops: 2, phase,
      poi_id: phase === 'WAITING_GUEST' ? 'welcome_origin' : 'front_desk',
      paused_returning: phase === 'WAITING_GUEST', hold_id: 'hold-2'
    }
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/state': () => navigationState(task)
    }))
    const router = makeRouter()
    await router.push('/dispatch')
    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()
    expect(wrapper.get('[data-testid="guide-wait-toggle"]').text()).toBe(label)
    if (phase === 'STOP_UNCONFIRMED') {
      expect(wrapper.text()).toContain('必要时使用硬件急停')
      expect(wrapper.text()).not.toContain('已停稳')
      expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeDefined()
    }
    wrapper.unmount()
  })

  it('lists each dining destination once and sends only the selected key and current page revision', async () => {
    const send = vi.fn((_url: string, _init?: RequestInit) => ({ ok: true }))
    const gotoPoi = vi.fn()
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/catalog': () => diningCatalog, '/api/robot/goto-dining': send, '/api/robot/goto': gotoPoi
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    expect(wrapper.text()).toContain('餐饮带路')
    expect(wrapper.text()).toContain('机器人只带到一楼电梯通道口')
    for (const venue of diningCatalog.dining.filter(v => v.number === null)) {
      const buttons = wrapper.findAll(`[data-testid="goto-${venue.key}"]`)
      expect(buttons).toHaveLength(1)
      const card = buttons[0].element.parentElement!.textContent!
      expect(card).toContain(venue.name)
      expect(card).toContain(`${venue.floor}F`)
      expect(card).toContain(venue.floor === 1 ? '同层步行' : `自行乘梯至 ${venue.floor} 楼`)
      await buttons[0].trigger('click')
      await flushPromises()
      expect(JSON.parse(String(send.mock.lastCall?.[1]?.body))).toEqual({
        dining_id: venue.key, lang: 'zh', motion_revision: 'revision-1'
      })
    }
    expect(send).toHaveBeenCalledTimes(6)
    expect(gotoPoi).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('filters rooms by exact number or name and requires an explicit dispatch click', async () => {
    const send = vi.fn((_url: string, _init?: RequestInit) => ({ ok: true }))
    vi.stubGlobal('fetch', makeFetchMock({ '/api/catalog': () => diningCatalog, '/api/robot/goto-dining': send }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    const input = wrapper.get('[aria-label="按名称或编号查找包厢"]')
    const matches = () => wrapper.findAll('[data-testid^="goto-vip_"]').map(b => b.attributes('aria-label'))
    expect(matches()).toEqual([])
    await wrapper.get('button[aria-expanded="false"]').trigger('click')
    expect(matches()).toHaveLength(3)
    await input.setValue('1')
    expect(matches()).toEqual(['派往1号包厢烟雨画楼'])
    await input.setValue('4号')
    expect(matches()).toEqual([])
    expect(wrapper.text()).toContain('没有匹配的包厢')
    await input.setValue('西塘')
    expect(matches()).toEqual(['派往10号包厢西塘廊影'])
    await input.setValue('１２ 号包厢')
    await input.trigger('keydown.enter')
    expect(matches()).toEqual(['派往12号由拳包厢'])
    const button = wrapper.get('[data-testid="goto-vip_12"]')
    expect(button.element.parentElement!.textContent).toContain('13F')
    expect(send).not.toHaveBeenCalled()
    await Promise.all([button.trigger('click'), wrapper.get('[data-testid="goto-yunhe"]').trigger('click')])
    await flushPromises()
    expect(send).toHaveBeenCalledOnce()
    expect(JSON.parse(String(send.mock.calls[0][1]?.body))).toEqual({
      dining_id: 'vip_12', lang: 'zh', motion_revision: 'revision-1'
    })
    wrapper.unmount()
  })

  it('highlights only the selected venue and preserves its name when the room list is closed', async () => {
    const task = { kind: 'nav', phase: 'NAVIGATING', poi_id: 'elevator', target_poi: 'elevator',
      dining_id: 'vip_12', dining_name: '12号由拳包厢', dining_floor: 13 }
    vi.stubGlobal('fetch', makeFetchMock({ '/api/catalog': () => diningCatalog, '/api/state': () => navigationState(task) }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    expect(wrapper.get('[data-testid="nav-target"]').text()).toContain('电梯通道口（12号由拳包厢指引）')
    await wrapper.get('[aria-label="按名称或编号查找包厢"]').setValue('由拳')
    const current = wrapper.findAll('[aria-current="true"]')
    expect(current).toHaveLength(1)
    expect(current[0].text()).toContain('由拳包厢')
    expect(wrapper.findAll('[data-testid^="goto-"]:enabled')).toHaveLength(0)
    wrapper.unmount()
  })

  it('shows a same-floor walk for the lobby bar at the shared corridor entrance', async () => {
    const task = {
      kind: 'nav', poi_id: 'elevator', target_poi: 'elevator',
      dining_id: 'lobby_bar', dining_name: '曜大堂吧', dining_floor: 1
    }
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/state': () => ({ active_task: task, robot_telemetry: {}, recent_events: [] }),
      '/api/catalog': () => ({
        pois: [{ poi_id: 'elevator', name_zh: '电梯通道口', floor: '1F', category: 'transit' }],
        head_screen: []
      })
    }))
    const router = makeRouter()
    await router.push('/dispatch')
    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()
    expect(wrapper.text()).toContain('同层步行指引 · 曜大堂吧')
    expect(wrapper.text()).not.toContain('乘梯指引 · 1楼')
    const arrival = formatHumanEvent({ category: 'nav', name: 'arrived', payload: task })
    expect(arrival?.summary).toBe('电梯通道口 · 同层步行指引至曜大堂吧')
    wrapper.unmount()
  })

  it('shows the front desk target, counts down voice access, and hands a failed stop to staff with a new hold', async () => {
    vi.useFakeTimers()
    const task = {
      kind: 'nav', owner_id: 'nav-7', phase: 'WAITING_GUEST', target_poi: 'front_desk',
      resume_authority: 'voice', hold_id: 'guest-hold', voice_remaining_sec: 3
    }
    const retry = vi.fn((_url, init) => {
      expect(JSON.parse(init.body)).toEqual({ owner_id: 'nav-7', hold_id: 'guest-hold' })
      Object.assign(task, { phase: 'WAITING_GUEST', resume_authority: 'staff_takeover', hold_id: 'staff-hold' })
      return { ok: true, paused: true }
    })
    const resume = vi.fn(() => ({ ok: true }))
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/state': () => navigationState({ ...task }, `page-${task.hold_id}`),
      '/api/robot/nav/pause': retry, '/api/robot/nav/resume': resume
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    const button = () => wrapper.get('[data-testid="guide-wait-toggle"]')
    expect(wrapper.get('[data-testid="nav-target"]').text()).toContain('目标 · 大堂前台')
    expect(wrapper.text()).toContain('去程暂停')
    expect(wrapper.text()).toContain('语音续带剩余 3 秒')
    await vi.advanceTimersByTimeAsync(2000)
    expect(wrapper.text()).toContain('语音续带剩余 1 秒')
    await vi.advanceTimersByTimeAsync(1000)
    expect(wrapper.text()).toContain('语音续带已过期')
    expect(wrapper.text()).toContain('不会自动返航')
    expect(button().attributes('disabled')).toBeDefined()
    await button().trigger('click')
    expect(resume).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="nav-return"]').attributes('disabled')).toBeDefined()
    task.phase = 'STOP_UNCONFIRMED'
    await refreshNavigation()
    expect(button().text()).toBe('重试停车')
    await button().trigger('click')
    await flushPromises()
    expect(retry).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('已由工作人员接管，仅可通过看板继续')
    await button().trigger('click')
    await flushPromises()
    expect(resume).toHaveBeenCalledWith('/api/robot/nav/resume', expect.objectContaining({
      body: JSON.stringify({ hold_id: 'staff-hold', motion_revision: 'page-staff-hold' })
    }))
    wrapper.unmount()
  })

  it.each([
    ['NAVIGATING', 'guide-wait-toggle', '/api/robot/nav/pause'],
    ['STOP_UNCONFIRMED', 'guide-wait-toggle', '/api/robot/nav/pause'],
    ['WAITING_GUEST', 'guide-wait-toggle', '/api/robot/nav/resume'],
    ['NAVIGATING', 'nav-end', '/api/robot/cancel'],
    ['NAVIGATING', 'nav-return', '/api/robot/cancel'],
    ['', 'goto-front_desk', '/api/robot/goto'],
  ])('times out %s %s including a hung body, refreshes, never resends or treats timeout as a stop', async (phase, id, endpoint) => {
    vi.useFakeTimers()
    const task = phase ? { kind: 'nav', phase, owner_id: 'route', hold_id: phase === 'NAVIGATING' ? undefined : 'h' } : null
    const hanging = new Promise<never>(() => {})
    const request = vi.fn(() => hanging)
    let state = navigationState(task)
    const read = vi.fn(() => state)
    vi.stubGlobal('fetch', makeFetchMock({ '/api/state': read, [endpoint]: request }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    const button = wrapper.get(`[data-testid="${id}"]`)
    await Promise.all([button.trigger('click'), button.trigger('click')])
    expect(request).toHaveBeenCalledOnce()
    expect(button.attributes('disabled')).toBeDefined()
    state = { ...navigationState(task, 'pending'), dashboard_motion_pending: true }
    const reads = read.mock.calls.length
    await vi.advanceTimersByTimeAsync(7100)
    await flushPromises()
    expect(read.mock.calls.length).toBeGreaterThan(reads)
    expect(wrapper.text()).toContain('后台仍在处理移动请求')
    expect(wrapper.text()).not.toContain('确认中…')
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeDefined()
    if (phase === 'WAITING_GUEST') expect(button.attributes('disabled')).toBeDefined()
    state = navigationState(null, 'settled')
    await vi.advanceTimersByTimeAsync(3000)
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeUndefined()
    expect(request).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('keeps movement blocked after failed refresh and ignores out-of-order reads while allowing a stop', async () => {
    vi.useFakeTimers()
    const waiting = { kind: 'nav', phase: 'WAITING_GUEST', hold_id: 'h', owner_id: 'o', paused_returning: true }
    const read = vi.fn<() => unknown>(() => navigationState(waiting))
    const resume = vi.fn(() => { throw new Error('disconnected') })
    const stop = vi.fn(() => ({ ok: true }))
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/state': read, '/api/robot/nav/resume': resume, '/api/robot/nav/pause': stop
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    const button = () => wrapper.get('[data-testid="guide-wait-toggle"]')
    expect(wrapper.text()).toContain('返航暂停')
    read.mockImplementationOnce(() => new Promise(() => {}))
    await button().trigger('click')
    await vi.advanceTimersByTimeAsync(3600)
    expect(button().text()).toBe('继续返航')
    expect(button().attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('状态待核实')
    expect(resume).toHaveBeenCalledOnce()
    let late!: (data: unknown) => void
    read.mockImplementationOnce(() => new Promise(resolve => { late = resolve }))
    const old = refreshNavigation()
    read.mockImplementation(() => ({ ...navigationState({ ...waiting, phase: 'GUEST_RESUMING' }, 'next'), dashboard_motion_pending: true }))
    await refreshNavigation()
    late(navigationState(null, 'stale'))
    await old
    expect(wrapper.text()).toContain('正在复检并确认返航')
    expect(button().text()).toBe('暂停返航')
    await button().trigger('click')
    await flushPromises()
    expect(stop).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it.each([
    { motion_paused: true }, { dashboard_motion_pending: true }, { motion_revision: '' },
    { robot_status: { online: false } }, { robot_telemetry: { pose: { floor: '2F' } } },
    { robot_status: { online: true }, robot_telemetry: { pose: { floor: '1F' } } },
    { robot_status: { online: true }, robot_telemetry: undefined },
    { robot_telemetry: { estop: true } }, { robot_telemetry: { charging: true } },
    { robot_telemetry: { localization_ok: false } }
  ])('never enables dispatch with stale or unsafe state %o', async patch => {
    const goto = vi.fn()
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/state': () => ({ ...navigationState(), ...patch }), '/api/robot/goto': goto,
      '/api/catalog': () => diningCatalog
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    await wrapper.get('[aria-label="按名称或编号查找包厢"]').setValue('由拳')
    for (const id of ['front_desk', 'restaurant', 'lobby_bar', 'vip_12']) {
      const button = wrapper.get(`[data-testid="goto-${id}"]`)
      expect(button.attributes('disabled')).toBeDefined()
      await button.trigger('click')
    }
    if (patch.robot_telemetry?.charging) expect(wrapper.text()).toContain('充电中，暂不可派发')
    expect(goto).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('dispatches Niandai Hall by its own id while displaying the shared restroom stop', async () => {
    const goto = vi.fn((_url: string, _init?: RequestInit) => ({ ok: true }))
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/robot/goto': goto,
      '/api/catalog': () => ({
        pois: [
          { poi_id: 'niandai', name_zh: '年代厅', name_en: 'Niandai Hall', floor: '1F', category: 'event', colocated_with: 'restroom' },
          { poi_id: 'restroom', name_zh: '洗手间', name_en: 'Restroom', floor: '1F', category: 'facility' }
        ],
        gestures: [], dances: [], head_screen: []
      })
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    expect(wrapper.text()).toContain('共位 · 大堂洗手间')
    expect(wrapper.text()).toContain('直走至道路尽头后右转')
    await wrapper.get('[data-testid="goto-niandai"]').trigger('click')
    await flushPromises()
    expect(goto).toHaveBeenCalledTimes(1)
    expect(JSON.parse(String(goto.mock.calls[0][1]?.body))).toMatchObject({ poi_id: 'niandai', motion_revision: 'revision-1' })
    expect(formatHumanEvent({ category: 'nav', name: 'arrived', payload: { poi_id: 'niandai', target_poi: 'restroom' } })?.summary).toBe('年代厅（步行指引）')
    wrapper.unmount()
  })

  it('dispatches the Hecheng hallway entrance as an independent stop with left guidance', async () => {
    const goto = vi.fn((_url: string, _init?: RequestInit) => ({ ok: true }))
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/robot/goto': goto,
      '/api/catalog': () => ({
        pois: [{ poi_id: 'hecheng', name_zh: '禾城会客厅', name_en: 'Hecheng Reception Room', floor: '1F', category: 'event' }],
        gestures: [], dances: [], head_screen: []
      })
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    expect(wrapper.text()).toContain('停在走廊入口，向左指引')
    expect(wrapper.text()).not.toContain('共位 ·')
    await wrapper.get('[data-testid="goto-hecheng"]').trigger('click')
    await flushPromises()
    expect(goto).toHaveBeenCalledTimes(1)
    expect(JSON.parse(String(goto.mock.calls[0][1]?.body))).toMatchObject({ poi_id: 'hecheng', motion_revision: 'revision-1' })
    expect(formatHumanEvent({ category: 'nav', name: 'arrived', payload: { poi_id: 'hecheng', target_poi: 'hecheng' } })?.summary).toBe('禾城会客厅（步行指引）')
    wrapper.unmount()
  })

  it('reads historical tour events but offers only single-destination guidance', async () => {
    const tourSpy = vi.fn((_url: string, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body || '{}'))
      return { ok: true, mode: 'tour', poi_ids: body.poi_ids }
    })
    vi.stubGlobal(
      'fetch',
      makeFetchMock({
        '/api/robot/tour': tourSpy,
        '/api/catalog': () => ({
          pois: [
            { poi_id: 'welcome_origin', name_zh: '迎宾原点', name_en: 'Welcome Origin', floor: '1F', category: 'origin' },
            { poi_id: 'front_desk', name_zh: '前台', name_en: 'Front Desk', floor: '1F', category: 'service' },
            { poi_id: 'self_checkin', name_zh: '自助入住机', name_en: 'Self Check-in', floor: '1F', category: 'service' },
            { poi_id: 'ballroom', name_zh: '四季国际宴会厅', name_en: 'Ballroom', floor: '1F', category: 'event' },
            { poi_id: 'elevator', name_zh: '电梯口', name_en: 'Elevator', floor: '1F', category: 'transit' },
            { poi_id: 'restroom', name_zh: '洗手间', name_en: 'Restroom', floor: '1F', category: 'facility' }
          ],
          gestures: [],
          dances: [],
          head_screen: [{ asset_id: 'hotel_expr_welcome', group: '酒店表情', label_zh: '热情迎宾', default_repeat: -1 }]
        })
      })
    )

    expect(formatHumanEvent({ id: 1, ts: '2026-12-27T10:00:00+08:00', category: 'nav', name: 'arrived', payload: { poi_id: 'front_desk' } })?.title).toBe('大堂带路到达')
    const dining = formatHumanEvent({ category: 'nav', name: 'arrived', payload: {
      poi_id: 'elevator', dining_name: '云禾中餐厅', dining_floor: 12
    } })
    expect(dining?.summary).toContain('电梯通道口')
    expect(dining?.summary).toContain('指引乘梯至12楼云禾中餐厅')
    expect(formatHumanEvent({ id: 2, ts: '2026-12-27T10:01:00+08:00', category: 'nav', name: 'tour_stop_arrived', payload: { poi_id: 'self_checkin', tour_index: 1, total_stops: 5 } })?.summary).toContain('第 2/5 站')
    expect(formatHumanEvent({ id: 3, ts: '2026-12-27T10:02:00+08:00', category: 'nav', name: 'tour_completed', payload: { poi_ids: ['front_desk', 'restroom'] } })?.summary).toBe('大堂前台 → 大堂洗手间')
    expect(formatHumanEvent({ id: 4, ts: '2026-12-27T10:03:00+08:00', category: 'nav', name: 'returning_origin', payload: {} })?.title).toBe('自动返回迎宾位')
    expect(formatHumanEvent({ id: 5, ts: '2026-12-27T10:04:00+08:00', category: 'nav', name: 'return_paused', payload: {} })?.title).toBe('返航途中停候对话')
    expect(formatHumanEvent({ id: 6, ts: '2026-12-27T10:05:00+08:00', category: 'nav', name: 'stalled', payload: { poi_id: 'ballroom' } })?.statusLabel).toBe('需关注')
    expect(formatHumanEvent({ id: 7, ts: '2026-12-27T10:06:00+08:00', category: 'nav', name: 'ended', payload: { poi_id: 'elevator', status: 'CANCELLED' } })?.statusLabel).toBe('已取消')

    const router = makeRouter()
    router.push('/dispatch')
    await router.isReady()

    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()

    expect(wrapper.text()).not.toContain('大堂多点位联动导览')
    expect(wrapper.text().toLowerCase()).not.toContain('vip')
    expect(wrapper.text()).not.toContain('poi_id')
    expect(wrapper.get('[data-testid="goto-front_desk"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid^="tour-"]').exists()).toBe(false)
    expect(tourSpy).not.toHaveBeenCalled()

    wrapper.unmount()

    // Returning phase during tour shows returning indicator instead of stop counter
    __resetBotStateForTests()
    vi.stubGlobal(
      'fetch',
      makeFetchMock({
        '/api/state': () => ({
          mock: true,
          motion_paused: false,
          proactive_muted: false,
          active_task: {
            kind: 'nav',
            mode: 'tour',
            poi_id: 'welcome_origin',
            tour_index: 4,
            total_stops: 5,
            phase: 'RETURNING_ORIGIN'
          },
          robot_telemetry: {},
          robot_status: { online: true, telemetry: defaultSummary.robot },
          open_alerts: [],
          recent_events: []
        })
      })
    )
    const router2 = makeRouter()
    router2.push('/dispatch')
    await router2.isReady()
    const wrapper2 = mount(AppShell, { global: { plugins: [router2] } })
    await flushPromises()
    expect(wrapper2.get('[data-testid="nav-target"]').text()).toContain('返航 · 迎宾原点')
    expect(wrapper2.text()).not.toContain('导览中 · 第 5/5 站')

    wrapper2.unmount()
  })
})
