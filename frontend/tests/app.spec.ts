import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import AppShell from '@/components/AppShell.vue'
import DashboardView from '@/views/DashboardView.vue'
import DebugView from '@/views/DebugView.vue'
import DispatchView from '@/views/DispatchView.vue'
import PmsView from '@/views/PmsView.vue'
import ProgramsView from '@/views/ProgramsView.vue'
import { __resetBotStateForTests, parseBatteryPct } from '@/composables/useBotState'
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
      occupied: 19,
      total: 30,
      occupancy_rate: 0.633,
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
        motion_paused: false,
        proactive_muted: false,
        active_task: null,
        robot_telemetry: {},
        robot_status: { online: true, telemetry: defaultSummary.robot },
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
            theme: 'vip_ceremony',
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
            vip: false,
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
          mode: 'embedded_sqlite',
          total_rooms: 30,
          occupied_rooms: 19,
          occupancy_rate: 0.633,
          total_bookings: 1,
          vip_bookings: 0,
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
    vi.stubGlobal('fetch', makeFetchMock())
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

  it('switches PmsView 3 sub-tabs cleanly with zero VIP text and triggers general check-in welcome', async () => {
    const welcomeSpy = vi.fn(() => ({ ok: true, nav: { ok: true }, tts: { ok: true } }))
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
    expect(wrapper.text()).toContain('前台预订与接待')

    await wrapper.find('[data-testid="pms-tab-bookings"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('input[placeholder="单号（选填）"]').exists()).toBe(true)

    const welcomeBtn = wrapper.findAll('button').find((b) => b.text().trim() === '迎宾联动')
    expect(welcomeBtn).toBeDefined()
    await welcomeBtn!.trigger('click')
    await flushPromises()
    expect(welcomeSpy).toHaveBeenCalledTimes(1)

    const checkinBtn = wrapper.findAll('button').find((b) => b.text().trim() === '入住')
    expect(checkinBtn).toBeDefined()
    await checkinBtn!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('目标房间已被占用')

    await wrapper.find('[data-testid="pms-tab-forecast"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('饮用水')

    wrapper.unmount()
  })

  it('switches DispatchView right-column 3 sub-tabs with zero VIP text', async () => {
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

    await wrapper.find('[data-testid="dispatch-tab-headscreen"]').trigger('click')
    expect(wrapper.find('[data-testid="dispatch-tab-headscreen"]').attributes('aria-selected')).toBe('true')
    expect(wrapper.text()).toContain('热情迎宾')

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
    expect(formatHumanEvent({ id: 1, ts: '2026-12-27T09:05:00+08:00', category: 'pms', name: 'checkin_welcome_dispatched', payload: { nav_ok: true } })?.title).toBe('入住迎宾联动')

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

  it('formats nav tour events and launches multi-point lobby tour from DispatchView', async () => {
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

    expect(wrapper.text()).toContain('大堂多点位联动导览')
    expect(wrapper.text().toLowerCase()).not.toContain('vip')
    expect(wrapper.text()).not.toContain('poi_id')

    await wrapper.find('[data-testid="tour-preset-btn"]').trigger('click')
    await flushPromises()
    expect(tourSpy).toHaveBeenCalledTimes(1)
    const sentBody = JSON.parse(String(tourSpy.mock.calls[0][1]?.body || '{}'))
    expect(sentBody.poi_ids).toEqual(['front_desk', 'self_checkin', 'ballroom', 'elevator', 'restroom'])

    // Toggle off front_desk and start custom 4-stop route
    await wrapper.find('[data-testid="tour-stop-front_desk"]').trigger('click')
    await wrapper.find('[data-testid="tour-start-btn"]').trigger('click')
    await flushPromises()
    expect(tourSpy).toHaveBeenCalledTimes(2)
    const customBody = JSON.parse(String(tourSpy.mock.calls[1][1]?.body || '{}'))
    expect(customBody.poi_ids).toEqual(['self_checkin', 'ballroom', 'elevator', 'restroom'])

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
    expect(wrapper2.text()).toContain('导览结束 · 正在返回迎宾点')
    expect(wrapper2.text()).not.toContain('导览中 · 第 5/5 站')

    wrapper2.unmount()
  })
})
