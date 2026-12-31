import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import AppShell from '@/components/AppShell.vue'
import DashboardView from '@/views/DashboardView.vue'
import DispatchView from '@/views/DispatchView.vue'
import FloorAccessView from '@/views/FloorAccessView.vue'
import PmsView from '@/views/PmsView.vue'
import ProgramsView from '@/views/ProgramsView.vue'
import appRouter from '@/router'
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
    motion_safety: { ok: true, code: null, detail: '', battery_min_pct: 82, battery_threshold_pct: 15 },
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
    routes: appRouter.options.routes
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
    expect(desktopNav.findAll('a').map((a) => a.text())).toEqual(['运营总览', '房态与业务', '大堂带路 1', '楼层限权', '节目演出'])
    expect(wrapper.find('nav[aria-label="移动导航"]').findAll('a')).toHaveLength(5)

    const text = wrapper.text()
    expect(text).toContain('嘉兴南湖雷迪森酒店')
    expect(text).toContain('82%')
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
    expect(wrapper.text()).toContain('房态与业务')

    await wrapper.find('[data-testid="pms-tab-bookings"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="toggle-booking-form"]').trigger('click')
    expect(wrapper.find('input[placeholder="单号（选填）"]').exists()).toBe(true)
    await wrapper.get('dialog button[aria-label="关闭新建预订"]').trigger('click')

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
    expect(wrapper.text()).toContain('225 间客房')
    expect(wrapper.text()).toContain('营业日')
    expect(wrapper.text()).not.toContain('演示按每层 25 间排布')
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
    await wrapper.get('[data-testid="toggle-booking-form"]').trigger('click')
    expect(wrapper.get('[aria-label="选择房号"]').text()).not.toContain('1601')
    expect(wrapper.findAll('input[type="date"]').map(i => (i.element as HTMLInputElement).value)).toEqual(['2026-12-28', '2026-12-29'])
    await wrapper.get('dialog button[aria-label="关闭新建预订"]').trigger('click')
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
    await wrapper.get('[data-testid="toggle-booking-form"]').trigger('click')
    const room = wrapper.get('[aria-label="选择房号"]')
    await room.setValue('1501')
    await wrapper.get('input[placeholder*="脱敏称呼"]').setValue('宾客')
    view.bookings.push({ ...view.bookings[0], id: 8, room_no: '1501', check_in: '2026-12-28', check_out: '2026-12-30' })
    const { useBotState } = await import('@/composables/useBotState')
    useBotState().pmsEvent.value++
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
    await wrapper.get('[data-testid="inspect-water"]').trigger('click')
    await wrapper.get('[aria-label="管理饮用水库存"]').trigger('click')
    await wrapper.get('[data-testid="stock-quantity"]').setValue('24')
    expect(wrapper.get('form').text()).toContain('仍需补货 52')
    expect(receive).not.toHaveBeenCalled()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(receive).toHaveBeenCalledTimes(1)
    expect(wrapper.get('[data-testid="inventory-water"]').text()).toContain('+52')
    await wrapper.get('[data-testid="supply-more-menu"]').trigger('click')
    await wrapper.findAll('[role="menuitem"]').find(b => b.text().includes('最近库存流水'))!.trigger('click')
    expect(wrapper.get('[data-testid="inventory-ledger-dialog"]').text()).toContain('20 → 44')
    wrapper.unmount()
  })

  it('switches FloorAccessView and PmsView self check-in with zero VIP text', async () => {
    const fa = mount(FloorAccessView)
    await flushPromises()
    expect(fa.text().toLowerCase()).not.toContain('vip')
    expect(fa.text()).not.toContain('贵宾')
    expect(fa.text()).toContain('1F 安全锁定')
    fa.unmount()

    const pms = mount(PmsView)
    await flushPromises()
    expect(pms.find('[data-testid="pms-tab-checkin"]').attributes('aria-selected')).toBe('false')
    await pms.find('[data-testid="pms-tab-checkin"]').trigger('click')
    expect(pms.find('[data-testid="pms-tab-checkin"]').attributes('aria-selected')).toBe('true')
    expect(pms.text()).toContain('忆客自助入住伴随引导')
    pms.unmount()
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
    expect(wrapper.text()).toContain('机器人头屏显示')
    expect(wrapper.text()).toContain('热情迎宾')
    expect(wrapper.text()).not.toContain('TTS')
    expect(wrapper.text()).not.toContain('司仪提词屏')
    expect(wrapper.text()).not.toContain('摄影提示屏')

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

  it('opens AlertBellDrawer, parses 2-slot battery_pct, and removes /debug menu and route', async () => {
    const ackSpy = vi.fn(() => ({ ok: true, alert: { ...defaultAlerts.alerts[0], acknowledged: true } }))
    const resolveSpy = vi.fn(() => ({ ok: true, alert: { ...defaultAlerts.alerts[0], acknowledged: true, resolved: true, resolution_code: 'handled_onsite' } }))
    vi.stubGlobal(
      'fetch',
      makeFetchMock({
        '/api/alerts/1/ack': ackSpy,
        '/api/alerts/1/resolve': resolveSpy
      })
    )

    expect(parseBatteryPct([80, 90])).toBe(80)
    for (const invalid of [[85, null], [85, 101], [85, NaN], [85, false], [-1, 85], []]) {
      expect(parseBatteryPct(invalid)).toBeNull()
    }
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
    expect(router.currentRoute.value.path).toBe('/')
    expect(wrapper.text()).not.toContain('开发者调试与日志')

    wrapper.unmount()
  })

  it('honors an explicit telemetry disconnect even if the bridge responds, and keeps an emergency stop visible', async () => {
    const state = navigationState()
    vi.stubGlobal('fetch', makeFetchMock({ '/api/state': () => ({
      ...state, robot_telemetry: { ...state.robot_telemetry, online: false, estop: true }
    }) }))
    const router = makeRouter()
    await router.push('/dispatch')
    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()
    expect(wrapper.text()).toContain('急停锁定')
    expect(wrapper.text()).not.toContain('82%')
    expect(wrapper.text()).toContain('软件急停锁定')
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[aria-label="解除软件急停"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="global-motion-lock"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('keeps unlock disabled if a software latch fires while a dance is still running', async () => {
    const state = navigationState()
    const guard = { estop: true, estop_latched: true, hardware_estop: false, is_dancing: true,
      motion_stop_unconfirmed: true, motion_lock_reason: 'MOTION_MODE_UNAVAILABLE' }
    vi.stubGlobal('fetch', makeFetchMock({ '/api/state': () => ({
      ...state, robot_telemetry: { ...state.robot_telemetry, ...guard }
    }) }))
    const router = makeRouter()
    await router.push('/dispatch')
    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()
    expect(wrapper.text()).toContain('动作停止尚未确认')
    expect(wrapper.text()).not.toContain('硬件急停已触发')
    expect(wrapper.get('[aria-label="解除软件急停"]').attributes('disabled')).toBeDefined()
    guard.is_dancing = false
    guard.motion_stop_unconfirmed = false
    await refreshNavigation()
    await flushPromises()
    expect(wrapper.text()).toContain('软件安全锁已触发')
    expect(wrapper.text()).toContain('未取得运控模式')
    guard.hardware_estop = true
    await refreshNavigation()
    await flushPromises()
    expect(wrapper.text()).toContain('硬件急停已触发')
    expect(wrapper.get('[aria-label="解除软件急停"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('waits for a matching terminal receipt before reporting a quick dance as complete', async () => {
    const state = navigationState()
    const cmd = 'deadbeef01234567'
    const receipt = { cmd_id: cmd, status: 'STARTED' }
    const send = vi.fn(() => ({ ok: true, status: 'STARTED', cmd_id: cmd }))
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/programs/live': () => ({ active: null }),
      '/api/robot/action': send,
      '/api/state': () => ({ ...state, robot_telemetry: { ...state.robot_telemetry, action_receipt: { ...receipt } } })
    }))
    const router = makeRouter()
    await router.push('/programs')
    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()
    await wrapper.get('[data-testid="programs-tab-actions"]').trigger('click')
    const dance = wrapper.findAll('button').find(b => b.text().includes('活力独舞'))!
    await dance.trigger('click')
    expect(wrapper.text()).toContain('2 米以上')
    await wrapper.get('[data-testid="quick-action-confirm-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('正在等待完成回执')
    expect(dance.attributes('disabled')).toBeDefined()
    receipt.status = 'COMPLETED'
    receipt.cmd_id = 'deadbeef01234568'
    await refreshNavigation()
    await flushPromises()
    expect(wrapper.text()).toContain('正在等待完成回执')
    receipt.cmd_id = cmd
    await refreshNavigation()
    await flushPromises()
    expect(wrapper.text()).toContain('已收到「活力独舞」完成回执')
    expect(wrapper.text()).not.toContain('正在等待完成回执')
    expect(send).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('keeps a shortcut blocked on a legacy interrupt before telemetry catches up and reads only the original command', async () => {
    vi.useFakeTimers()
    const state = navigationState()
    const cmd = 'deadbeef01234567'
    const send = vi.fn(() => ({ ok: true, status: 'STARTED', cmd_id: cmd }))
    const read = vi.fn((_url: string, _init?: RequestInit) => ({ ok: false, cmd_id: cmd, error: 'STOP_UNCONFIRMED' }))
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/programs/live': () => ({ active: null }),
      '/api/robot/action/status': read,
      '/api/robot/action': send,
      '/api/state': () => state
    }))
    const router = makeRouter()
    await router.push('/programs')
    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()
    await wrapper.get('[data-testid="programs-tab-actions"]').trigger('click')
    const dance = wrapper.findAll('button').find(b => b.text().includes('活力独舞'))!
    await dance.trigger('click')
    await wrapper.get('[data-testid="quick-action-confirm-btn"]').trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(1300)
    expect(wrapper.text()).toContain('动作停止尚未确认')
    expect(dance.attributes('disabled')).toBeDefined()
    await vi.advanceTimersByTimeAsync(75000)
    expect(dance.attributes('disabled')).toBeDefined()
    const before = read.mock.calls.length
    await wrapper.findAll('button').find(b => b.text().includes('仅查询原动作回执'))!.trigger('click')
    await vi.advanceTimersByTimeAsync(1300)
    expect(read).toHaveBeenCalledTimes(before + 1)
    expect(read.mock.calls.every(([url, init]) => url.endsWith(`?cmd_id=${cmd}`) && (init?.method || 'GET') === 'GET')).toBe(true)
    expect(send).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).not.toContain('已收到「活力独舞」完成回执')
    wrapper.unmount()
  })

  it('does not refresh the robot timestamp or report cached telemetry as current when the state read fails', async () => {
    let unavailable = false
    vi.stubGlobal('fetch', makeFetchMock({ '/api/state': () => {
      if (unavailable) throw new Error('unavailable')
      return navigationState()
    } }))
    const router = makeRouter()
    await router.push('/dispatch')
    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()
    await wrapper.get('[aria-label="运行状态"] button').trigger('click')
    expect(wrapper.text()).toContain('82%')
    expect(wrapper.text()).toContain('最近更新')
    unavailable = true
    await wrapper.get('[aria-label="刷新数据"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('状态待核实')
    expect(wrapper.text()).not.toContain('82%')
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="global-motion-lock"]').attributes('disabled')).toBeUndefined()
    unavailable = false
    await wrapper.get('[aria-label="刷新数据"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('状态待核实')
    expect(wrapper.text()).toContain('82%')
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('surfaces an unconfirmed check-in stop in the header and task panel even after a global unlock', async () => {
    let paused = true
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/state': () => ({
        ...navigationState(), privacy_session_id: 'checkin', privacy_stop_unconfirmed: true, motion_paused: paused
      })
    }))
    const router = makeRouter()
    await router.push('/dispatch')
    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()
    for (paused of [true, false]) {
      await refreshNavigation()
      await flushPromises()
      expect(wrapper.get('header').text()).toContain('停车未确认')
      expect(wrapper.get('[data-testid="task-status"]').attributes('data-tone')).toBe('danger')
      expect(wrapper.text()).toContain('核验期间停车未确认')
      expect(wrapper.text()).toContain('必要时使用硬件急停')
      expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeDefined()
      expect(wrapper.find('[data-testid="guide-wait-toggle"]').exists()).toBe(false)
    }
    wrapper.unmount()
  })

  it('shows a pending stop immediately, keeps an unconfirmed stop red during retry and never infers a full stop', async () => {
    let phase = 'NAVIGATING'
    let finish!: (value: { ok: boolean }) => void
    const pause = vi.fn(() => new Promise<{ ok: boolean }>(resolve => { finish = resolve }))
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/state': () => navigationState({ kind: 'nav', phase, owner_id: 'route', poi_id: 'front_desk' }),
      '/api/robot/nav/pause': pause
    }))
    const router = makeRouter()
    await router.push('/dispatch')
    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()
    const status = () => wrapper.get('[data-testid="task-status"]')
    const brake = () => wrapper.get('[data-testid="guide-wait-toggle"]')
    expect(status().text()).toContain('带路引导中')
    await brake().trigger('click')
    expect(status().attributes('data-tone')).toBe('warning')
    expect(status().text()).toContain('正在确认停车')
    expect(status().text()).toContain('必要时使用硬件急停')
    expect(status().text()).not.toContain('已停稳')
    expect(wrapper.find('[data-testid="task-progress"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="global-motion-lock"]').attributes('disabled')).toBeUndefined()
    phase = 'GUEST_STOPPING'
    await refreshNavigation()
    expect(status().text()).toContain('正在确认停车')
    phase = 'STOP_UNCONFIRMED'
    finish({ ok: false })
    await flushPromises()
    expect(brake().text()).toBe('重试停车')
    await brake().trigger('click')
    expect(status().attributes('data-tone')).toBe('danger')
    expect(status().text()).toContain('停车未确认')
    expect(status().text()).not.toContain('已停稳')
    phase = 'WAITING_GUEST'
    finish({ ok: true })
    await flushPromises()
    expect(status().text()).toContain('已停稳，等待客人')
    expect(pause).toHaveBeenCalledTimes(2)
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
    await wrapper.get('[aria-label="运行状态"] button').trigger('click')
    expect(wrapper.text()).toContain('楼层未知')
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
    ['NAVIGATING', false, '暂停带路'],
    ['WAITING_GUEST', false, '继续带路'],
    ['RETURNING_ORIGIN', false, '暂停返航'],
    ['WAITING_GUEST', true, '继续返航']
  ])('distinguishes guest and solo trips to the same welcome point in %s (%s)', async (phase, paused, label) => {
    const task = { kind: 'nav', owner_id: 'welcome', poi_id: 'welcome_origin', phase, paused_returning: paused, hold_id: 'held' }
    vi.stubGlobal('fetch', makeFetchMock({ '/api/state': () => navigationState(task) }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    expect(wrapper.get('[data-testid="guide-wait-toggle"]').text()).toBe(label)
    expect(wrapper.find('[data-testid="nav-return"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="nav-end"]').attributes('disabled')).toBeUndefined()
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

  it('excludes operations-only stops and uses the lowest battery and current server threshold', async () => {
    let battery = 14
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/catalog': () => ({ ...diningCatalog, pois: [...diningCatalog.pois,
        { poi_id: 'charging_station', name_zh: '充电桩', category: 'transit' },
        { poi_id: 'service_bay', name_zh: '运维区', category: 'ops' }] }),
      '/api/state': () => {
        const state = navigationState()
        state.robot_telemetry.battery_pct = [battery, 86]
        return { ...state, motion_safety: { ...state.motion_safety, battery_min_pct: battery, ok: battery >= 15,
          detail: battery >= 15 ? '' : '机器人电量过低（14%），禁止运动' } }
      }
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    expect(wrapper.find('[data-testid="goto-charging_station"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="goto-service_bay"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('14%')
    expect(wrapper.text()).not.toContain('50%')
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeDefined()
    battery = 15
    await refreshNavigation()
    await flushPromises()
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('keeps check-in preemption bound to the original route and page, with explicit cancellation', async () => {
    const post = vi.fn()
    let owner = 'route-A'
    let suffix = '-view'
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/state': () => navigationState({ kind: 'nav', phase: 'NAVIGATING', owner_id: owner, poi_id: 'front_desk' }, owner + suffix),
      '/api/checkin/sessions': (_url, init) => {
        if (init?.method !== 'POST') return { sessions: [] }
        post(JSON.parse(String(init.body)))
        return { ok: true }
      }
    }))
    const wrapper = mount(PmsView)
    await flushPromises()
    await wrapper.get('[data-testid="pms-tab-checkin"]').trigger('click')
    await flushPromises()
    const start = () => wrapper.get('[data-testid="checkin-start"]').trigger('click')
    await start()
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('大堂前台')
    suffix = '-reauthorized'
    await refreshNavigation()
    await flushPromises()
    expect(wrapper.find('[data-testid="checkin-confirm"]').exists()).toBe(false)
    await wrapper.get('[data-testid="checkin-review-route"]').trigger('click')
    expect(wrapper.get('[data-testid="checkin-confirm"]').isVisible()).toBe(true)
    expect(post).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="checkin-keep"]').trigger('click')
    expect(post).not.toHaveBeenCalled()
    await start()
    owner = 'route-B'
    await refreshNavigation()
    await flushPromises()
    expect(wrapper.find('[data-testid="checkin-confirm"]').exists()).toBe(false)
    expect(post).not.toHaveBeenCalled()
    await start()
    await wrapper.get('[data-testid="checkin-confirm"]').trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledOnce()
    expect(post).toHaveBeenCalledWith(expect.objectContaining({ confirm_preempt: true, owner_id: owner, motion_revision: 'route-B-reauthorized' }))
    wrapper.unmount()
  })

  it('loads independent tools, never saves unread defaults, and ignores a stale floor check', async () => {
    let offline = true
    let finish!: (value: unknown) => void
    const saved = vi.fn()
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/whitelist/floors': (_url, init) => {
        if (offline) throw new Error('楼层服务离线')
        if (init?.method === 'PUT') {
          const body = JSON.parse(String(init.body))
          saved(body)
          return { ok: true, ...body }
        }
        return { guest_floors: ['1F'], staff_floors: ['1F', '13F'] }
      },
      '/api/checkin/sessions': () => { throw new Error('伴随服务离线') },
      '/api/robot/floor-check': () => new Promise(resolve => { finish = resolve })
    }))
    const dispatch = mount(DispatchView)
    await flushPromises()
    expect(dispatch.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeUndefined()
    dispatch.unmount()

    const wrapper = mount(FloorAccessView)
    await flushPromises()
    expect(wrapper.find('[data-testid="save-whitelist"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('楼层服务离线')
    offline = false
    await wrapper.get('[data-testid="retry-floor-rules"]').trigger('click')
    await flushPromises()
    const save = () => wrapper.get('[data-testid="save-whitelist"]')
    expect(save().attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="floor-tab-simulation"]').trigger('click')
    await wrapper.get('[aria-label="目标楼层"]').trigger('keyup.enter')
    await wrapper.get('[aria-label="核验角色"]').setValue('staff')
    finish({ ok: true, allowed: ['13F'] })
    await flushPromises()
    expect(wrapper.find('[data-testid="floor-result"]').exists()).toBe(false)
    await wrapper.get('[data-testid="floor-tab-policy"]').trigger('click')
    await wrapper.get('[data-testid="floor-access"] summary').trigger('click')
    const input = wrapper.get('[data-testid="guest-floors"]')
    await input.setValue('非法楼层')
    expect(save().attributes('disabled')).toBeDefined()
    await input.setValue('2f， 3F, 2F')
    await save().trigger('click')
    await flushPromises()
    expect(saved).toHaveBeenCalledWith({ guest_floors: ['1F', '2F', '3F'], staff_floors: ['1F', '13F'] })
    expect(save().attributes('disabled')).toBeDefined()
    wrapper.unmount()

    const pms = mount(PmsView)
    await flushPromises()
    await pms.get('[data-testid="pms-tab-checkin"]').trigger('click')
    await flushPromises()
    expect(pms.text()).toContain('伴随服务离线')
    expect(pms.find('[data-testid="checkin-start"]').exists()).toBe(false)
    pms.unmount()
  })

  it('searches the whole catalog, keeps room numbers exact and never dispatches on Enter', async () => {
    const send = vi.fn()
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/catalog': () => ({ ...diningCatalog, pois: [...diningCatalog.pois,
        { poi_id: 'restroom', name_zh: '洗手间', name_en: 'Restroom', floor: '1F', category: 'facility', voice_triggers: ['卫生间', 'WC'] }] }),
      '/api/robot/goto': send
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    const input = wrapper.get('[aria-label="搜索全部目的地"]')
    const matches = () => wrapper.findAll('[data-testid^="goto-"]').map(b => b.attributes('data-testid'))
    for (const query of ['卫生间', 'Rest Room', 'ＷＣ']) {
      await input.setValue(query)
      expect(matches()).toEqual(['goto-restroom'])
    }
    await input.setValue('１ 号包间')
    expect(matches()).toEqual(['goto-vip_1'])
    await input.setValue('由拳')
    await input.trigger('keydown.enter')
    expect(matches()).toEqual(['goto-vip_12'])
    expect(send).not.toHaveBeenCalled()
    await input.setValue('13楼')
    expect(matches()).toEqual(['goto-restaurant', 'goto-yunding', 'goto-vip_12'])
    await input.setValue('４号')
    expect(matches()).toEqual([])
    expect(wrapper.text()).toContain('没有匹配的目的地')
    await input.trigger('keydown.esc')
    expect(matches()).toContain('goto-front_desk')
    wrapper.unmount()
  })

  it('keeps favorites by environment and filters deleted and operations-only history', async () => {
    const key = 'nanhu.dispatch.favorites.v1.mock'
    localStorage.removeItem(key)
    let mock = true
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/catalog': () => diningCatalog,
      '/api/state': () => ({ ...navigationState(), mock, recent_dispatches: [
        { destination_id: 'vip_12', dispatched_at: '2026-12-29T21:45:02+08:00' },
        { destination_id: 'charging_station', dispatched_at: '2026-12-29T21:44:02+08:00' },
        { destination_id: 'missing', dispatched_at: '2026-12-29T21:43:02+08:00' },
        { destination_id: 'yunhe', dispatched_at: 'invalid' }
      ] })
    }))
    const first = mount(DispatchView)
    await flushPromises()
    await first.get('[aria-label="设为常用 · 云禾中餐厅"]').trigger('click')
    expect(JSON.parse(localStorage.getItem(key)!)).toEqual(['yunhe'])
    first.unmount()
    const wrapper = mount(DispatchView)
    await flushPromises()
    const matches = () => wrapper.findAll('[data-testid^="goto-"]').map(b => b.attributes('data-testid'))
    await wrapper.get('[data-testid="scope-favorites"]').trigger('click')
    expect(matches()).toEqual(['goto-yunhe'])
    mock = false
    await refreshNavigation()
    expect(matches()).toEqual([])
    await wrapper.get('[data-testid="scope-recent"]').trigger('click')
    expect(matches()).toEqual(['goto-vip_12'])
    expect(wrapper.text()).toContain('12-29 21:45 派发')
    expect(wrapper.text()).toContain('停靠 · 1F 电梯通道口')
    wrapper.unmount()
    localStorage.removeItem(key)
  })

  it('uses reported route stages and server time, and does not estimate arrivals while held', async () => {
    vi.useFakeTimers()
    const task = { kind: 'nav', phase: 'NAVIGATING', owner_id: 'route-1', poi_id: 'front_desk',
      started_at: '2026-12-29T10:00:00+08:00', tour_index: 1, total_stops: 3 }
    vi.stubGlobal('fetch', makeFetchMock({ '/api/state': () => ({
      ...navigationState({ ...task }), observed_at: '2026-12-29T10:01:05+08:00' })
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    expect(wrapper.get('[data-testid="task-progress"]').text()).toContain('01:05')
    expect(wrapper.get('[data-testid="task-progress"]').text()).toContain('第 2/3 站')
    expect(wrapper.get('[aria-current="step"]').text()).toContain('带路中')
    await vi.advanceTimersByTimeAsync(2000)
    expect(wrapper.get('[data-testid="task-progress"]').text()).toContain('01:07')
    task.phase = 'WAITING_GUEST'
    await refreshNavigation()
    expect(wrapper.find('[aria-current="step"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="task-status"]').attributes('data-tone')).toBe('warning')
    task.phase = 'STOP_UNCONFIRMED'
    await refreshNavigation()
    expect(wrapper.get('[data-testid="task-status"]').attributes('data-tone')).toBe('danger')
    expect(wrapper.find('[data-testid="task-progress"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('links a related alert to its drawer record without turning a closed or unrelated record into an active fault', async () => {
    const alerts = [
      { ...defaultAlerts.alerts[0], id: 5, code: 'PMS_INVENTORY' },
      { ...defaultAlerts.alerts[0], id: 4, code: 'ESTOP_ACTIVE', resolved: true },
      { ...defaultAlerts.alerts[0], id: 3, code: 'NAV_STALLED', level: 'CRITICAL' }
    ]
    vi.stubGlobal('fetch', makeFetchMock({ '/api/alerts': () => ({ alerts, unacked_count: 2 }) }))
    const router = makeRouter()
    await router.push('/dispatch')
    const wrapper = mount(AppShell, { global: { plugins: [router] }, attachTo: document.body })
    await flushPromises()
    const linked = wrapper.get('[data-testid="dispatch-alerts"]')
    expect(linked.findAll('button')).toHaveLength(1)
    expect(linked.text()).toContain('带路通道持续受阻')
    await linked.get('button').trigger('click')
    await flushPromises()
    expect(document.querySelector('[data-testid="alert-bell-drawer"] article')?.getAttribute('data-alert-id')).toBe('3')
    expect(document.querySelector('article[data-selected="true"]')?.textContent).toContain('已定位此告警')
    wrapper.unmount()
  })

  it('shows a stop alert from the state read in both views when alert history is unavailable', async () => {
    const warning = { ...defaultAlerts.alerts[0], id: 42, code: 'NAV_STOP_UNCONFIRMED', level: 'CRITICAL' }
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/state': () => ({ ...navigationState(), open_alerts: [warning], unacked_alerts_count: 1 }),
      '/api/alerts': () => { throw new Error('history unavailable') }
    }))
    const router = makeRouter()
    await router.push('/dispatch')
    const wrapper = mount(AppShell, { global: { plugins: [router] }, attachTo: document.body })
    await flushPromises()
    expect(wrapper.get('[data-testid="dispatch-alerts"]').text()).toContain('记录可能已过期')
    await wrapper.get('[data-testid="dispatch-alert-42"]').trigger('click')
    await flushPromises()
    expect(document.querySelector('article[data-selected="true"]')?.getAttribute('data-alert-id')).toBe('42')
    expect(document.querySelector('[data-testid="alert-bell-drawer"]')?.textContent).not.toContain('当前暂无待处置告警')
    wrapper.unmount()
  })

  it('keeps catalog failures local and does not advertise dispatch until a destination is available', async () => {
    let failed = true
    vi.stubGlobal('fetch', makeFetchMock({ '/api/catalog': () => {
      if (failed) throw new Error('catalog unavailable')
      return diningCatalog
    } }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    const status = () => wrapper.get('[data-testid="task-status"]')
    expect(status().text()).toContain('暂停派发')
    expect(status().text()).toContain('目的地目录载入失败')
    expect(wrapper.get('[data-testid="global-motion-lock"]').attributes('disabled')).toBeUndefined()
    failed = false
    await wrapper.findAll('button').find(b => b.text() === '重新载入')!.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="task-status"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="goto-front_desk"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('distinguishes an unavailable dispatch history from a confirmed empty history', async () => {
    let available = false
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/state': () => ({ ...navigationState(), recent_dispatches: available ? [] : undefined })
    }))
    const wrapper = mount(DispatchView)
    await flushPromises()
    await wrapper.get('[data-testid="scope-recent"]').trigger('click')
    expect(wrapper.text()).toContain('最近派发记录待核实')
    expect(wrapper.text()).not.toContain('暂无已确认的派发记录')
    available = true
    await refreshNavigation()
    expect(wrapper.text()).toContain('暂无已确认的派发记录')
    wrapper.unmount()
  })

  it('keeps a stop within reach after scrolling behind the header and never makes the shortcut resume a held route', async () => {
    let notify!: (records: Partial<IntersectionObserverEntry>[]) => void
    const disconnect = vi.fn()
    const original = window.IntersectionObserver
    vi.stubGlobal('IntersectionObserver', class {
      constructor(callback: typeof notify) { notify = callback }
      observe() {}
      disconnect = disconnect
    })
    let phase = 'NAVIGATING'
    const pause = vi.fn(() => { phase = 'WAITING_GUEST'; return { ok: true } })
    const resume = vi.fn()
    const motionLock = vi.fn()
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/state': () => navigationState({ kind: 'nav', phase, owner_id: 'route', poi_id: 'front_desk',
        hold_id: phase === 'WAITING_GUEST' ? 'retained' : null }),
      '/api/robot/nav/pause': pause, '/api/robot/nav/resume': resume, '/api/robot/motion-pause': motionLock
    }))
    const router = makeRouter()
    await router.push('/dispatch')
    const wrapper = mount(AppShell, { global: { plugins: [router] }, attachTo: document.body })
    try {
      await flushPromises()
      notify([{ isIntersecting: false, boundingClientRect: new DOMRect(0, 66, 320, 1), rootBounds: new DOMRect(0, 68, 320, 600) }])
      await flushPromises()
      const shortcuts = () => Array.from(document.querySelectorAll<HTMLButtonElement>('#dispatch-toolbar button'))
      expect(shortcuts().map(b => b.textContent?.trim())).toContain('暂停带路')
      shortcuts().find(b => b.textContent?.includes('暂停带路'))!.click()
      await flushPromises()
      expect(pause).toHaveBeenCalledOnce()
      expect(shortcuts()).toHaveLength(1)
      expect(shortcuts()[0].getAttribute('aria-label')).toBe('查看任务与安全')
      shortcuts()[0].click()
      await flushPromises()
      expect(document.activeElement).toBe(wrapper.get('#dispatch-task').element)
      expect(motionLock).not.toHaveBeenCalled()
      expect(pause).toHaveBeenCalledOnce()
      expect(resume).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
      vi.stubGlobal('IntersectionObserver', original)
    }
    expect(disconnect).toHaveBeenCalled()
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
    expect(wrapper.get('[data-testid="nav-target"]').text()).toContain('宾客目标 · 12号由拳包厢')
    expect(wrapper.get('[data-testid="nav-target"]').text()).toContain('13F')
    expect(wrapper.get('[data-testid="nav-stop"]').text()).toBe('实际停靠 · 1F 电梯通道口')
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
    { motion_safety: undefined }, { motion_safety: { ok: false, detail: '安全信息待核实' } },
    { privacy_session_id: 'held' }, { robot_telemetry: { battery_pct: [14, 86] } },
    { robot_telemetry: { battery_pct: [82, null] } }, { robot_telemetry: { battery_pct: [82, 101] } },
    { robot_status: { online: false } }, { robot_telemetry: { pose: { floor: '2F' } } },
    { robot_telemetry: { online: false } }, { robot_telemetry: { error: 'SENSOR_FAULT' } },
    { robot_telemetry: { ok: null } }, { robot_telemetry: { online: null } },
    { robot_status: { online: true, health: { online: false }, telemetry: defaultSummary.robot } },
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
    if ((patch as { privacy_session_id?: string }).privacy_session_id) {
      const btn = wrapper.get('[data-testid="goto-front_desk"]')
      expect(btn.attributes('disabled')).toBeDefined()
      await btn.trigger('click')
      expect(goto).not.toHaveBeenCalled()
      wrapper.unmount()
      return
    }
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
    expect(wrapper.text()).toContain('停靠 · 1F 大堂洗手间旁')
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
    expect(wrapper.text()).not.toContain('共位停靠 ·')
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

  it('surfaces actionStopUnconfirmed as critical red status on both AppShell and DashboardView', async () => {
    __resetBotStateForTests()
    vi.stubGlobal(
      'fetch',
      makeFetchMock({
        '/api/state': () => ({
          mock: true,
          motion_paused: false,
          proactive_muted: false,
          active_task: null,
          robot_telemetry: { estop: false, motion_stop_unconfirmed: true },
          robot_status: { online: true, telemetry: { ...defaultSummary.robot, estop: false, motion_stop_unconfirmed: true } },
          open_alerts: [],
          recent_events: []
        })
      })
    )
    const router = makeRouter()
    router.push('/')
    await router.isReady()
    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    await flushPromises()
    expect(wrapper.text()).toContain('动作停止未确认')
    expect(wrapper.text()).not.toContain('大堂待命')
    const heroDots = wrapper.findAll('.bg-red-400')
    expect(heroDots.length).toBeGreaterThanOrEqual(1)
    wrapper.unmount()
  })
})
