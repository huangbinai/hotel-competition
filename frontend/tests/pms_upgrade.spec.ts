import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import InventoryPanel from '@/components/InventoryPanel.vue'
import { __resetBotStateForTests } from '@/composables/useBotState'
import type { PmsOverview } from '@/services/api'
import { projectSupply, remainingDemand } from '@/services/supplyPreview'
import DashboardView from '@/views/DashboardView.vue'
import PmsView from '@/views/PmsView.vue'

function mockJsonResponse(data: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => data,
    text: async () => JSON.stringify(data)
  }
}

function makeRichOverview(overrides: Partial<PmsOverview> = {}): PmsOverview {
  return {
    rooms: [
      {
        room_no: '1501',
        floor: 15,
        room_type: 'king',
        label: '湖景大床房',
        status: 'vacant_clean',
        guest_label: '',
        core_status: 'vacant_clean',
        core_status_zh: '空净',
        is_due_out: false,
        is_expected_arrival: false,
        has_same_day_turn: false,
        overdue_checkout: false,
        rush_room: false
      },
      {
        room_no: '1502',
        floor: 15,
        room_type: 'twin',
        label: '雅致双床房',
        status: 'occupied',
        guest_label: '张*',
        core_status: 'expected_departure',
        core_status_zh: '预离',
        is_due_out: true,
        is_expected_arrival: false,
        has_same_day_turn: false,
        overdue_checkout: true,
        rush_room: false,
        active_booking_ids: [11]
      },
      {
        room_no: '1503',
        floor: 15,
        room_type: 'twin',
        label: '雅致双床房',
        status: 'occupied',
        guest_label: '李*',
        core_status: 'occupied',
        core_status_zh: '在住',
        is_due_out: false,
        is_expected_arrival: false,
        has_same_day_turn: false,
        overdue_checkout: false,
        rush_room: false,
        active_booking_ids: [12]
      },
      {
        room_no: '1504',
        floor: 15,
        room_type: 'family',
        label: '家庭亲子房',
        status: 'vacant_clean',
        guest_label: '',
        core_status: 'expected_arrival',
        core_status_zh: '预抵',
        is_due_out: false,
        is_expected_arrival: true,
        has_same_day_turn: false,
        overdue_checkout: false,
        rush_room: false
      },
      {
        room_no: '1509',
        floor: 15,
        room_type: 'king',
        label: '湖景大床房',
        status: 'dirty',
        guest_label: '',
        core_status: 'dirty',
        core_status_zh: '待洁',
        is_due_out: false,
        is_expected_arrival: true,
        has_same_day_turn: false,
        overdue_checkout: false,
        rush_room: true
      }
    ],
    bookings: [
      {
        id: 11,
        booking_ref: 'NH261203',
        guest_label: '张*',
        room_no: '1502',
        check_in: '2026-12-26',
        check_out: '2026-12-27',
        status: 'checked_in',
        created_at: '2026-12-26T14:00:00+08:00'
      },
      {
        id: 12,
        booking_ref: 'NH261205',
        guest_label: '李*',
        room_no: '1503',
        check_in: '2026-12-27',
        check_out: '2026-12-30',
        status: 'checked_in',
        created_at: '2026-12-27T14:00:00+08:00'
      },
      {
        id: 13,
        booking_ref: 'NH261204',
        guest_label: '王*',
        room_no: '1509',
        check_in: '2026-12-28',
        check_out: '2026-12-29',
        status: 'reserved',
        created_at: '2026-12-28T08:00:00+08:00'
      }
    ],
    forecast: [
      {
        item: 'water',
        label_zh: '饮用水',
        unit: '瓶',
        stock: 20,
        safety: 20,
        daily_bias: 0,
        par_level: 90,
        reorder_point: 35,
        revision: 3,
        base_demand: [12, 10, 10],
        daily_demand: [12, 10, 10],
        day1_demand: 12,
        day2_demand: 10,
        day3_demand: 10,
        demand_3d: 32,
        demand_horizon: 32,
        horizon_days: 3,
        projected_end_stock: -12,
        par_gap: 70,
        replenish_qty: 32,
        recommended_order_qty: 70,
        reorder_triggered: true,
        trigger_reason: 'projected_shortage',
        scenario_demand: { stayover: 12, checkout_turnover: 14, pre_arrival: 6 },
        status: 'shortage',
        shortage_date: '2026-12-28'
      },
      {
        item: 'dental',
        label_zh: '牙具',
        unit: '套',
        stock: 50,
        safety: 10,
        daily_bias: 0,
        par_level: 60,
        reorder_point: 18,
        revision: 1,
        base_demand: [4, 2, 2],
        daily_demand: [4, 2, 2],
        day1_demand: 4,
        day2_demand: 2,
        day3_demand: 2,
        demand_3d: 8,
        demand_horizon: 8,
        horizon_days: 3,
        projected_end_stock: 42,
        par_gap: 10,
        replenish_qty: 0,
        recommended_order_qty: 0,
        reorder_triggered: false,
        trigger_reason: 'ok',
        scenario_demand: { stayover: 0, checkout_turnover: 8, pre_arrival: 0 },
        status: 'ok',
        shortage_date: null
      }
    ],
    inventory_moves: [
      {
        id: 101,
        ts: '2026-12-28T09:15:00+08:00',
        item: 'water',
        operation: 'checkout_deduct',
        stock_before: 22,
        stock_after: 20,
        safety_before: 20,
        safety_after: 20,
        bias_before: 0,
        bias_after: 0
      }
    ],
    plan: [
      { date: '2026-12-28', turnovers: 2, stayovers: 1 },
      { date: '2026-12-29', turnovers: 1, stayovers: 2 },
      { date: '2026-12-30', turnovers: 1, stayovers: 1 }
    ],
    scenario_plan: [
      { date: '2026-12-28', stayovers: 1, checkout_turnovers: 1, pre_arrivals: 2 },
      { date: '2026-12-29', stayovers: 2, checkout_turnovers: 1, pre_arrivals: 0 },
      { date: '2026-12-30', stayovers: 1, checkout_turnovers: 1, pre_arrivals: 0 }
    ],
    horizon_days: 3,
    business_date: '2026-12-28',
    source_revision: 'rev-pms-1',
    sources: [
      { mode: 'demo_225', label: '全店演示', read_only: false }
    ],
    exceptions: [
      {
        id: 'overdue:1502:11',
        type: 'overdue_checkout',
        label_zh: '超时未退',
        severity: 'critical',
        room_no: '1502',
        booking_id: 11,
        booking_ref: 'NH261203',
        guest_label: '张*',
        check_in: '2026-12-26',
        check_out: '2026-12-27',
        room_status: 'occupied',
        message: '1502 室住客已超离店日（应退 2026-12-27）仍未退房',
        suggested_action: '联系宾客确认续住或办理退房手续'
      },
      {
        id: 'rush:1509:13',
        type: 'rush_room',
        label_zh: '抢房风险',
        severity: 'high',
        room_no: '1509',
        booking_id: 13,
        booking_ref: 'NH261204',
        guest_label: '王*',
        check_in: '2026-12-28',
        check_out: '2026-12-29',
        room_status: 'dirty',
        message: '1509 室：今日预抵已排房，客房仍待洁',
        suggested_action: '立即加急安排客房翻房清洁'
      }
    ],
    tasks: [
      {
        id: 21,
        source_mode: 'demo_225',
        idempotency_key: 'rush:1509:13',
        task_type: 'rush_turnover',
        room_no: '1509',
        booking_id: 13,
        item: '',
        priority: 'urgent',
        status: 'dispatched',
        assignee_type: 'housekeeping',
        title: '1509 室加急抢房清理',
        detail: '今日预抵已排房，当前房态 dirty，需加急清理并备房',
        payload: { bom: { water: 2, dental: 2 } },
        created_at: '2026-12-28T08:05:00+08:00',
        updated_at: '2026-12-28T08:05:00+08:00'
      },
      {
        id: 22,
        source_mode: 'demo_225',
        idempotency_key: 'replenish:water:2026-12-28',
        task_type: 'consumables_replenish',
        room_no: '',
        booking_id: null,
        item: 'water',
        priority: 'high',
        status: 'dispatched',
        assignee_type: 'purchasing',
        title: '饮用水补货（建议 70 瓶）',
        detail: '现存 20 瓶，触发点 35，安全 20，基准 90',
        created_at: '2026-12-28T08:10:00+08:00',
        updated_at: '2026-12-28T08:10:00+08:00'
      }
    ],
    replenishment_orders: [
      {
        item: 'water',
        label_zh: '饮用水',
        unit: '瓶',
        stock: 20,
        safety: 20,
        reorder_point: 35,
        par_level: 90,
        demand_horizon: 32,
        replenish_qty: 32,
        recommended_order_qty: 70,
        trigger_reason: 'projected_shortage',
        shortage_date: '2026-12-28',
        task_id: 22,
        task_status: 'dispatched'
      }
    ],
    stats: {
      mode: 'demo_225',
      label: '全店演示',
      read_only: false,
      synced_at: null,
      sync_error: null,
      total_rooms: 5,
      occupied_rooms: 2,
      occupancy_rate: 0.4,
      total_bookings: 3,
      shortage_items: 1,
      open_tasks_count: 2,
      core_status_counts: {
        vacant_clean: 1,
        occupied: 2,
        expected_arrival: 2,
        expected_departure: 1
      },
      dirty_rooms: 1,
      maintenance_rooms: 0,
      overdue_checkout_count: 1,
      rush_room_count: 1,
      exception_count: 2
    },
    ...overrides
  }
}

function makeDashboardSummary() {
  return {
    generated_at: '2026-12-28T10:15:00+08:00',
    mock: true,
    robot: {
      online: true,
      active_mode: 'IDLE',
      battery_pct: [88, 90],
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
      total_dialogue_turns: 40,
      avg_response_ms: 580,
      ota_triggered_count: 8,
      nav_arrived_count: 11,
      nav_total_terminal: 12,
      nav_success_rate: 0.917,
      task_completion_rate: 0.95
    },
    top_demands: [{ category: '大堂带路', count: 14 }],
    dialogue_stats: {
      total_turns: 40,
      resolved_turns: 40,
      escalated_count: 0,
      by_lang: { zh: 26, en: 7, ja: 4, ko: 3 },
      ota_triggered_count: 8,
      ota_conversion_rate: 0.2,
      hourly_today: Array(24).fill(1),
      today_total: 40,
      yesterday_total: 32,
      first_audio: {
        overall: { turns: 40, samples: 40, count: 40, avg_ms: 580, mean_ms: 580, p95_ms: 1320, under_2s_count: 39, under_2s_rate: 0.975, within_2s_pct: 97.5 },
        by_lang: {
          zh: { turns: 26, samples: 26, count: 26, avg_ms: 500, mean_ms: 500, p95_ms: 1100, under_2s_count: 26, under_2s_rate: 1, within_2s_pct: 100 },
          en: { turns: 7, samples: 7, count: 7, avg_ms: 680, mean_ms: 680, p95_ms: 1400, under_2s_count: 7, under_2s_rate: 1, within_2s_pct: 100 },
          ja: { turns: 4, samples: 4, count: 4, avg_ms: 720, mean_ms: 720, p95_ms: 1450, under_2s_count: 3, under_2s_rate: 0.75, within_2s_pct: 75 },
          ko: { turns: 3, samples: 3, count: 3, avg_ms: 710, mean_ms: 710, p95_ms: 1420, under_2s_count: 3, under_2s_rate: 1, within_2s_pct: 100 }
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
        date: '2026-12-28'
      },
      shortage_items: 1,
      replenishment_alerts: [
        { item: 'water', label_zh: '饮用水', stock: 20, safety: 20, demand_3d: 32, suggested: 70, unit: '瓶', level: 'urgent' }
      ],
      core_status_counts: {
        vacant_clean: 7,
        occupied: 137,
        expected_arrival: 3,
        expected_departure: 3
      },
      exceptions: {
        overdue_checkout_count: 1,
        rush_room_count: 1,
        total: 2,
        items: []
      }
    },
    unacked_alerts_count: 1,
    recent_events: []
  }
}

function makeFetchMock(routes: Record<string, (url: string, init?: RequestInit) => Response | Promise<Response>> = {}) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    for (const [prefix, handler] of Object.entries(routes)) {
      if (url.startsWith(prefix)) {
        return handler(url, init)
      }
    }
    if (url.startsWith('/api/health')) {
      return mockJsonResponse({ status: 'ok', version: '2.0.0', mode: 'mock', mock: true, robot_online: true, motion_paused: false, proactive_muted: false, voice_enabled: false, db_ok: true, uptime_sec: 10 }) as unknown as Response
    }
    if (url.startsWith('/api/state')) {
      return mockJsonResponse({
        mock: true,
        motion_revision: 'motion-rev-9',
        dashboard_motion_pending: false,
        motion_paused: false,
        active_task: null,
        robot_telemetry: { online: true, active_mode: 'IDLE', pose: { floor: '1F' }, battery_pct: [88, 90], charging: false, estop: false },
        robot_status: { online: true, telemetry: { online: true, active_mode: 'IDLE' } },
        proactive_muted: false,
        open_alerts: [],
        recent_events: []
      }) as unknown as Response
    }
    if (url.startsWith('/api/dashboard/summary')) return mockJsonResponse(makeDashboardSummary()) as unknown as Response
    if (url.startsWith('/api/alerts')) return mockJsonResponse({ count: 0, unacked_count: 0, alerts: [] }) as unknown as Response
    if (url.startsWith('/api/pms/overview')) return mockJsonResponse(makeRichOverview()) as unknown as Response
    return mockJsonResponse({ ok: true }) as unknown as Response
  })
}

function assertCleanPublicText(text: string) {
  expect(text).not.toContain('张三丰')
  expect(text).not.toContain('13812345678')
  expect(text).not.toContain('secret-pms-tok')
  expect(text.toLowerCase()).not.toContain('vip')
  expect(text).not.toContain('贵宾')
  expect(text).not.toContain('SQLite WAL')
  expect(text).not.toContain('MOCK 仿真')
}

describe('PMS R2 & R3 Upgrade Frontend Acceptance', () => {
  beforeEach(() => {
    __resetBotStateForTests()
    vi.stubGlobal('WebSocket', undefined)
  })

  afterEach(() => {
    __resetBotStateForTests()
    vi.unstubAllGlobals()
  })

  it('shows a single floor, locates cross-floor matches and clears unrelated details', async () => {
    const view = makeRichOverview()
    view.rooms.push({ ...view.rooms[0], room_no: '2201', floor: 22 })
    vi.stubGlobal('fetch', makeFetchMock({ '/api/pms/overview': () => mockJsonResponse(view) as unknown as Response }))
    const wrapper = mount(PmsView)
    await flushPromises()
    expect(wrapper.find('[data-testid="room-2201"]').exists()).toBe(false)
    await wrapper.get('[data-testid="room-1501"]').trigger('click')
    await wrapper.get('[data-testid="floor-22"]').trigger('click')
    expect(wrapper.find('[data-testid="room-actions"]').exists()).toBe(false)
    expect(wrapper.findAll('.tile')).toHaveLength(1)
    await wrapper.get('[aria-label="搜索房号或房型"]').setValue('1509')
    expect(wrapper.get('[data-testid="floor-15"]').attributes('aria-pressed')).toBe('true')
    expect(wrapper.get('.tile').text()).toContain('1509')
    expect(wrapper.get('[data-testid="floor-22"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[aria-label="搜索房号或房型"]').setValue('2201')
    await wrapper.get('[data-testid="pms-exceptions-trigger"]').trigger('click')
    const inspect = wrapper.get('[data-testid="exception-overdue_checkout-1502"]').findAll('button').find(b => b.text() === '查看房态')
    await inspect!.trigger('click')
    expect(wrapper.get('[data-testid="room-actions"]').text()).toContain('1502')
    expect(wrapper.get('[data-testid="floor-15"]').attributes('aria-pressed')).toBe('true')
    wrapper.unmount()
  })

  it('paginates long lists and returns to the first page when filtering or changing page size', async () => {
    const view = makeRichOverview()
    view.bookings = Array.from({ length: 23 }, (_, i) => ({
      ...view.bookings[0], id: i + 1, booking_ref: `B-${i + 1}`, status: i ? 'reserved' : 'checked_in',
      check_in: view.business_date, check_out: i ? '2026-12-30' : view.business_date
    }))
    vi.stubGlobal('fetch', makeFetchMock({ '/api/pms/overview': () => mockJsonResponse(view) as unknown as Response }))
    const wrapper = mount(PmsView, { attachTo: document.body })
    await flushPromises()
    await wrapper.get('[data-testid="pms-tab-bookings"]').trigger('click')
    const click = (name: string) => wrapper.findAll('button').find(button => button.text().startsWith(name))!.trigger('click')
    expect(wrapper.find('form[data-testid="booking-modal-form"]').exists()).toBe(false)
    await click('新建预订')
    expect(wrapper.find('form[data-testid="booking-modal-form"]').exists()).toBe(true)
    await wrapper.get('dialog button[aria-label="关闭新建预订"]').trigger('click')
    expect(wrapper.findAll('.booking-table tbody tr')).toHaveLength(10)
    await click('下一页')
    await click('下一页')
    expect(wrapper.findAll('.booking-table tbody tr')).toHaveLength(3)
    await click('今日预离')
    expect(wrapper.findAll('.booking-table tbody tr')).toHaveLength(1)
    expect(wrapper.get('[data-testid="booking-1"]').text()).toContain('B-1')
    await click('今日预抵')
    await wrapper.get('[aria-label="每页订单数"]').setValue(20)
    expect(wrapper.findAll('.booking-table tbody tr')).toHaveLength(20)
    await click('下一页')
    await wrapper.get('[aria-label="搜索订单"]').setValue('B-15')
    expect(wrapper.get('[data-testid="booking-15"]').text()).toContain('B-15')
    wrapper.unmount()
  })

  it('previews a new item before committing its CSV with the same source revision, then confirms retirement', async () => {
    const columns = ['耗材编码', '名称', '单位', '实盘库存', '安全库存', '基准库存', '补货触发点', '续住用量', '翻房用量', '预抵用量']
    const item = { item: 'pad', label_zh: '化妆棉', unit: '包', stock: 8, safety: 0, par_level: 0, reorder_point: 0,
      stayover: 0, checkout_turnover: 1, pre_arrival: 0, active: true, revision: 1, origin: '自定义' }
    const view = makeRichOverview({ catalog_supported: true, catalog: [], catalog_columns: columns })
    const change = vi.fn((_url: string, init?: RequestInit) => {
      const data = JSON.parse(String(init?.body))
      expect(init?.headers).toMatchObject({ 'X-Pms-Revision': view.source_revision })
      return mockJsonResponse(data.token ? { applied: 1 } : {
        changes: [{ action: 'create', before: null, after: item }], token: 'preview-token'
      }) as unknown as Response
    })
    const toggle = vi.fn((_url: string, _init?: RequestInit) => mockJsonResponse({ active: false }) as unknown as Response)
    vi.stubGlobal('fetch', makeFetchMock({ '/api/pms/catalog/import': change, '/api/pms/catalog/pad/active': toggle }))
    const wrapper = mount(InventoryPanel, { props: { view, disabled: false } })
    await wrapper.get('[data-testid="supply-more-menu"]').trigger('click')
    await wrapper.get('[data-testid="catalog-add"]').trigger('click')
    for (const [i, value] of ['pad', '化妆棉', '包', 8].entries()) await wrapper.get(`[aria-label="${columns[i]}"]`).setValue(value)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(change).toHaveBeenCalledOnce()
    expect(JSON.parse(String(change.mock.calls[0][1]?.body))).toMatchObject({ create_only: true, content: expect.stringContaining('"pad","化妆棉","包","8"') })
    expect(wrapper.emitted('changed')).toBeUndefined()
    await wrapper.get('[data-testid="catalog-commit"]').trigger('click')
    await flushPromises()
    expect(JSON.parse(String(change.mock.calls[1][1]?.body)).token).toBe('preview-token')
    expect(wrapper.emitted('changed')).toHaveLength(1)
    await wrapper.setProps({ view: { ...view, catalog: [item] } })
    await wrapper.get('[data-testid="supply-more-menu"]').trigger('click')
    await wrapper.get('[data-testid="catalog-list"]').trigger('click')
    await wrapper.get('[data-testid="catalog-toggle-pad"]').trigger('click')
    expect(toggle).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="catalog-toggle-confirm"]').trigger('click')
    await flushPromises()
    expect(JSON.parse(String(toggle.mock.calls[0][1]?.body))).toEqual({ revision: 1, active: false })
    expect(wrapper.emitted('changed')).toHaveLength(2)
    wrapper.unmount()
  })

  it('renders 4 core room statuses, filters, and high-priority exception banner with quick actions in PmsView', async () => {
    const view = makeRichOverview()
    const checkoutSpy = vi.fn(() => {
      view.exceptions = view.exceptions!.filter(e => e.type !== 'overdue_checkout')
      return mockJsonResponse({ ok: true, room: { status: 'dirty' } }) as unknown as Response
    })
    const roomPatchSpy = vi.fn(() => {
      view.rooms.find(r => r.room_no === '1509')!.status = 'vacant_clean'
      return mockJsonResponse({ ok: true }) as unknown as Response
    })

    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/overview': () => mockJsonResponse(structuredClone(view)) as unknown as Response,
      '/api/pms/bookings/11/checkout': checkoutSpy,
      '/api/pms/rooms/1509': roomPatchSpy
    }))

    const wrapper = mount(PmsView)
    await flushPromises()

    await wrapper.get('[data-testid="pms-exceptions-trigger"]').trigger('click')
    const drawer = wrapper.get('[data-testid="pms-exceptions-drawer"]')
    expect(drawer.text()).toContain('高优先级运营异常')
    expect(drawer.text()).toContain('超时未退')
    expect(drawer.text()).toContain('抢房风险')
    expect(drawer.text()).toContain('1502')
    expect(drawer.text()).toContain('1509')
    await drawer.get('button[aria-label="关闭高优先级运营异常"]').trigger('click')

    // 4 core room status KPIs
    const metricsText = wrapper.find('[aria-label="核心房态统计"]').text()
    expect(metricsText).toContain('空净')
    expect(metricsText).toContain('在住')
    expect(metricsText).toContain('预抵')
    expect(metricsText).toContain('预离')

    await wrapper.findAll('.filter').find(b => b.text() === '在住 2')!.trigger('click')
    expect(wrapper.findAll('.tile').map(t => t.attributes('data-testid'))).toEqual(['room-1502', 'room-1503'])
    expect(wrapper.get('[data-testid="room-1502"]').text()).toContain('预离')
    // Filter by 预抵 -> 1504 and 1509 (1509 is dirty + has today's arrival)
    await wrapper.findAll('.filter').find(b => b.text().includes('预抵'))!.trigger('click')
    expect(wrapper.findAll('.tile').map(t => t.attributes('data-testid'))).toEqual(['room-1504', 'room-1509'])

    // Filter by 预离 -> 1502
    await wrapper.findAll('.filter').find(b => b.text().includes('预离'))!.trigger('click')
    expect(wrapper.findAll('.tile').map(t => t.attributes('data-testid'))).toEqual(['room-1502'])

    // Quick action: open exceptions drawer and click 立即退房 on overdue 1502
    await wrapper.get('[data-testid="pms-exceptions-trigger"]').trigger('click')
    const overdueCard = wrapper.get('[data-testid="exception-overdue_checkout-1502"]')
    await overdueCard.findAll('button').find(b => b.text().trim() === '立即退房')!.trigger('click')
    await flushPromises()
    expect(checkoutSpy).toHaveBeenCalledTimes(1)

    // Quick action: 确认已清洁 on dirty rush room 1509
    await wrapper.get('[data-testid="pms-exceptions-trigger"]').trigger('click')
    const rushCard = wrapper.get('[data-testid="exception-rush_room-1509"]')
    await rushCard.findAll('button').find(b => b.text().trim() === '确认已清洁')!.trigger('click')
    await flushPromises()
    expect(roomPatchSpy).toHaveBeenCalledTimes(1)

    assertCleanPublicText(wrapper.text())
    wrapper.unmount()
  })

  it('shows only the full hotel and refreshes its overview without a source picker', async () => {
    const view = makeRichOverview()
    view.stats.total_rooms = 225
    const fetch = makeFetchMock({
      '/api/pms/overview': () => mockJsonResponse(structuredClone(view)) as unknown as Response
    })
    vi.stubGlobal('fetch', fetch)
    const wrapper = mount(PmsView)
    await flushPromises()
    expect(wrapper.text()).toContain('225 间客房')
    expect(wrapper.find('[aria-label="房态数据源"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="open-external-config"]').exists()).toBe(false)
    expect(wrapper.text()).not.toMatch(/精简演示|外部 PMS|切换全部看板/)
    await wrapper.findAll('button').find(b => b.text() === '刷新')!.trigger('click')
    await flushPromises()
    const requests = fetch.mock.calls.map(([url]) => String(url)).filter(url => url.startsWith('/api/pms/'))
    expect(requests).toEqual(['/api/pms/overview', '/api/pms/overview'])
    wrapper.unmount()
  })

  it('completes employee work orders without robot controls', async () => {
    const view = makeRichOverview()
    const completeSpy = vi.fn((_url: string, init?: RequestInit) => {
      expect(JSON.parse(String(init?.body))).toEqual({ complete_cleaning: false })
      view.tasks![0].status = 'completed'
      return mockJsonResponse({ ok: true, task: view.tasks![0] }) as unknown as Response
    })
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/overview': () => mockJsonResponse(structuredClone(view)) as unknown as Response,
      '/api/pms/tasks/21/complete': completeSpy,
    }))

    const wrapper = mount(PmsView)
    await flushPromises()

    await wrapper.get('[data-testid="pms-tab-tasks"]').trigger('click')
    await flushPromises()

    const panel = wrapper.get('[data-testid="pms-tasks-panel"]')
    expect(panel.text()).toContain('1509 室加急抢房清理')
    await panel.get('[data-testid="expand-task-21"]').trigger('click')
    const drawer = wrapper.get('[data-testid="task-detail-drawer"]')
    expect(drawer.text()).toContain('饮用水(瓶) ×2')
    expect(drawer.text()).toContain('牙具(套) ×2')

    expect(panel.text()).not.toContain('机器人')
    expect(panel.find('[data-testid^="dispatch-robot-"]').exists()).toBe(false)
    // Complete task 21
    await panel.get('[data-testid="complete-task-21"]').trigger('click')
    await flushPromises()
    expect(completeSpy).toHaveBeenCalledTimes(1)
    assertCleanPublicText(wrapper.text())
    wrapper.unmount()
  })

  it('starts a staff order and opens receipt for the exact replenishment item', async () => {
    const view = makeRichOverview()
    const start = vi.fn(() => {
      view.tasks![1].status = 'in_progress'
      return mockJsonResponse({ ok: true, task: view.tasks![1] }) as unknown as Response
    })
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/overview': () => mockJsonResponse(structuredClone(view)) as unknown as Response,
      '/api/pms/tasks/22/start': start
    }))
    const wrapper = mount(PmsView)
    await flushPromises()
    await wrapper.get('[data-testid="pms-tab-tasks"]').trigger('click')
    await wrapper.get('[data-testid="expand-task-22"]').trigger('click')
    await wrapper.get('[data-testid="start-task-22"]').trigger('click')
    await flushPromises()
    expect(start).toHaveBeenCalledOnce()
    expect(wrapper.get('[data-testid="pms-task-22"]').text()).toContain('处理中')
    expect(wrapper.find('[data-testid="complete-task-22"]').exists()).toBe(false)
    await wrapper.get('[data-testid="receive-task-22"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('form').text()).toContain('饮用水')
    expect(wrapper.find('[data-testid="stock-confirm"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('paginates all work orders and resets the page on closed filter', async () => {
    const view = makeRichOverview()
    view.stats.task_count = 73
    view.stats.open_tasks_count = 65
    const pages: string[] = []
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/overview': () => mockJsonResponse(view) as unknown as Response,
      '/api/pms/tasks?': url => {
        pages.push(url)
        const id = url.includes('done') ? 73 : url.includes('offset=50') ? 51 : 1
        return mockJsonResponse({ source_revision: view.source_revision, count: 1,
          tasks: [{ ...view.tasks![0], id }] }) as unknown as Response
      }
    }))
    const wrapper = mount(PmsView)
    await flushPromises()
    await wrapper.get('[data-testid="pms-tab-tasks"]').trigger('click')
    await flushPromises()
    const panel = wrapper.get('[data-testid="pms-tasks-panel"]')
    expect(panel.text()).toContain('待处理 (65)')
    await panel.findAll('button').find(b => b.text() === '下一页')!.trigger('click')
    await flushPromises()
    expect(panel.find('[data-testid="pms-task-51"]').exists()).toBe(true)
    await panel.findAll('button').find(b => b.text().includes('已完结 (8)'))!.trigger('click')
    await flushPromises()
    expect(pages.at(-1)).toContain('status=done&offset=0')
    expect(panel.find('[data-testid="pms-task-73"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('keeps the selected forecast horizon when the demo is reset', async () => {
    let reset = false
    const viewFor = (days: number) => {
      const view = makeRichOverview({ horizon_days: days })
      if (reset) view.source_revision = 'rev-2'
      return mockJsonResponse(view) as unknown as Response
    }
    const requests: string[] = []
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/overview': url => { requests.push(url); return viewFor(url.includes('horizon_days=7') ? 7 : 3) },
    }))
    const wrapper = mount(PmsView)
    await flushPromises()
    await wrapper.get('[data-testid="pms-tab-forecast"]').trigger('click')
    await wrapper.get('[data-testid="horizon-7"]').trigger('click')
    await flushPromises()
    reset = true
    await wrapper.findAll('button').find(b => b.text() === '刷新')!.trigger('click')
    await flushPromises()
    expect(requests.filter(u => u.includes('horizon_days=7')).length).toBeGreaterThanOrEqual(2)
    expect(wrapper.get('[data-testid="horizon-7"]').attributes('aria-pressed')).toBe('true')
    wrapper.unmount()
  })

  it('supports 3/5/7 horizon selector, 3-scenario cards, par/reorder editor, and checkout_deduct labels in InventoryPanel', async () => {
    const view = makeRichOverview()
    const settingsSpy = vi.fn((_url: string, init?: RequestInit) => {
      expect(JSON.parse(String(init?.body))).toEqual({
        operation: 'settings',
        revision: 3,
        safety: 25,
        daily_bias: 1,
        reorder_point: 40,
        par_level: 100
      })
      return mockJsonResponse({ ok: true }) as unknown as Response
    })

    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/inventory/water': settingsSpy
    }))

    const wrapper = mount(InventoryPanel, {
      props: { view, disabled: false, horizonDays: 3 }
    })

    // Open room demand basis dialog via more menu
    await wrapper.get('[data-testid="supply-more-menu"]').trigger('click')
    await wrapper.findAll('[role="menuitem"]').find(b => b.text().includes('房态需求依据'))!.trigger('click')
    expect(wrapper.get('dialog').text()).toContain('续住 1')
    expect(wrapper.get('dialog').text()).toContain('翻房 1')
    expect(wrapper.get('dialog').text()).toContain('预抵 2')
    await wrapper.get('dialog button[aria-label="关闭房态需求依据"]').trigger('click')

    // Open ledger dialog via more menu
    await wrapper.get('[data-testid="supply-more-menu"]').trigger('click')
    await wrapper.findAll('[role="menuitem"]').find(b => b.text().includes('最近库存流水'))!.trigger('click')
    expect(wrapper.get('[data-testid="inventory-ledger-dialog"]').text()).toContain('退房扣减')
    await wrapper.get('dialog button[aria-label="关闭最近库存流水"]').trigger('click')

    // 3/5/7 horizon selector emits horizonChange
    expect(wrapper.get('[data-testid="horizon-selector"]').text()).toContain('3 天')
    await wrapper.get('[data-testid="horizon-5"]').trigger('click')
    await wrapper.get('[data-testid="horizon-7"]').trigger('click')
    expect(wrapper.emitted('horizonChange')).toEqual([[5], [7]])

    // Open water detail drawer for scenario demand, linked task and management actions
    await wrapper.get('[data-testid="inspect-water"]').trigger('click')
    const drawer = wrapper.get('[data-testid="supply-detail-drawer"]')
    expect(drawer.text()).toContain('续住 12 · 翻房 14 · 预抵 6')
    expect(drawer.text()).toContain('补货单 #22')

    // Linked replenishment badge emits openTasks
    await drawer.findAll('button').find(b => b.text().includes('补货单 #22'))!.trigger('click')
    expect(wrapper.emitted('openTasks')).toHaveLength(1)

    // Par / reorder settings editor + client validation
    await wrapper.get('[aria-label="管理饮用水库存"]').trigger('click')
    await wrapper.findAll('.filter').find(b => b.text().trim() === '调整参数')!.trigger('click')

    await wrapper.get('[data-testid="settings-par"]').setValue('30')
    await wrapper.get('[data-testid="settings-reorder"]').setValue('45')
    expect(wrapper.get('[role="alert"]').text()).toContain('补货触发点不可高于基准库存')
    expect(wrapper.get('[data-testid="stock-confirm"]').attributes('disabled')).toBeDefined()

    await wrapper.get('[data-testid="settings-safety"]').setValue('25')
    await wrapper.get('[data-testid="settings-par"]').setValue('100')
    await wrapper.get('[data-testid="settings-reorder"]').setValue('40')
    await wrapper.get('[data-testid="settings-bias"]').setValue('1')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(settingsSpy).toHaveBeenCalledTimes(1)

    wrapper.unmount()
  })

  it('sends the full party size once and resets it for the next booking', async () => {
    const view = makeRichOverview()
    const create = vi.fn((_url: string, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body))
      const booked = { ...body, id: 100, status: 'reserved', created_at: '' }
      view.bookings.push(booked)
      return mockJsonResponse({ ok: true, booking: booked }) as unknown as Response
    })
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/overview': () => mockJsonResponse(structuredClone(view)) as unknown as Response,
      '/api/pms/bookings': create
    }))
    const wrapper = mount(PmsView)
    await flushPromises()
    await wrapper.get('[data-testid="pms-tab-bookings"]').trigger('click')
    await wrapper.get('[data-testid="toggle-booking-form"]').trigger('click')
    await wrapper.get('[aria-label="选择房号"]').setValue('1501')
    await wrapper.get('input[placeholder*="脱敏称呼"]').setValue('宾客')
    await wrapper.get('[data-testid="guest-count"]').setValue('3')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(create).toHaveBeenCalledOnce()
    expect(JSON.parse(String(create.mock.calls[0][1]?.body))).toMatchObject({ guest_count: 3, room_no: '1501' })
    expect(wrapper.get('[data-testid="booking-100"]').text()).toContain('3 人')
    await wrapper.get('[data-testid="toggle-booking-form"]').trigger('click')
    expect((wrapper.get('[data-testid="guest-count"]').element as HTMLInputElement).value).toBe('')
    wrapper.unmount()
  })

  it('previews the EWMA toggle separately from manual corrections and preserves pending issues', async () => {
    const view = makeRichOverview()
    const f = view.forecast[0]
    Object.assign(f, {
      ewma_enabled: true, ewma_samples: 6, ewma_factor: 1.5, ewma_min_days: 3, ewma_alpha: 0.3,
      ewma_suggested: [3, 5, 5], manual_base: [6, 10, 10], pending_issue: 6, issued_today: 2, daily_bias: 1
    })
    const save = vi.fn((_url: string, _init?: RequestInit) => mockJsonResponse({ ok: true }) as unknown as Response)
    vi.stubGlobal('fetch', makeFetchMock({ '/api/pms/inventory/water': save }))
    const wrapper = mount(InventoryPanel, { props: { view, disabled: false } })
    await wrapper.get('[data-testid="inspect-water"]').trigger('click')
    expect(wrapper.get('[data-testid="ewma-water"]').text()).toContain('×1.50')
    await wrapper.get('[data-testid="ewma-water"]').trigger('click')
    expect(wrapper.get('form').text()).toContain('3 日需求 46')
    await wrapper.get('[data-testid="ewma-enabled"]').setValue(false)
    expect(wrapper.get('form').text()).toContain('3 日需求 33')
    await wrapper.get('[data-testid="ewma-reset"]').setValue(true)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(save).toHaveBeenCalledOnce()
    expect(JSON.parse(String(save.mock.calls[0][1]?.body))).toMatchObject({ daily_bias: 1, ewma_enabled: false, reset_ewma: true })
    expect(remainingDemand(f, -100, true, 2)).toEqual([4, 0, 0])
    expect(remainingDemand(f, 1, false, 8)).toEqual([3, 11, 11])
    wrapper.unmount()
  })

  it('registers a dated purchase and preserves the early shortfall in the preview', async () => {
    const view = makeRichOverview({ purchases: [] })
    const create = vi.fn((_url: string, _init?: RequestInit) => mockJsonResponse({ ok: true }) as unknown as Response)
    vi.stubGlobal('fetch', makeFetchMock({ '/api/pms/purchases': create }))
    const wrapper = mount(InventoryPanel, { props: { view, disabled: false } })
    await wrapper.get('[data-testid="inspect-water"]').trigger('click')
    await wrapper.get('[data-testid="order-water"]').trigger('click')
    await flushPromises()
    const editor = wrapper.get('[data-testid="purchase-editor"]')
    expect(editor.text()).toContain('提交后现存 20，仍建议采购 0 瓶')
    await editor.get('[data-testid="purchase-eta"]').setValue('2026-12-30')
    expect(editor.text()).toContain('仍建议采购 22 瓶')
    expect(editor.text()).toContain('2026-12-28 首次低于安全量')
    expect(projectSupply(view.forecast[0], [12, 10, 10], [0, 0, 70], 20).needed).toBe(22)
    await editor.trigger('submit')
    await flushPromises()
    expect(create).toHaveBeenCalledOnce()
    expect(create.mock.calls[0][1]?.headers).toMatchObject({ 'X-Pms-Revision': view.source_revision })
    expect(JSON.parse(String(create.mock.calls[0][1]?.body))).toEqual({ item: 'water', revision: 3, quantity: 70, eta: '2026-12-30' })
    expect(wrapper.emitted('changed')).toHaveLength(1)
    wrapper.unmount()
  })

  it.each([
    ['登记收货', { operation: 'receive', quantity: 8, revision: 2 }],
    ['改期', { operation: 'reschedule', eta: '2026-12-29', revision: 2 }],
    ['取消余量', { operation: 'cancel', revision: 2 }]
  ] as const)('opens the right overdue purchase from the staff ticket for %s', async (label, body) => {
    const view = makeRichOverview({ purchases: [
      { id: 37, item: 'water', quantity: 70, received: 10, remaining: 60, eta: '2026-12-27', overdue: true, revision: 2, status: 'open' }
    ] })
    Object.assign(view.forecast[0], { in_transit_qty: 60, overdue_qty: 60, incoming_qty: 0, incoming_daily: [0, 0, 0] })
    view.tasks![1].payload = { in_transit_qty: 60 }
    const update = vi.fn((_url: string, _init?: RequestInit) => mockJsonResponse({ ok: true }) as unknown as Response)
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/overview': () => mockJsonResponse(structuredClone(view)) as unknown as Response,
      '/api/pms/purchases/37': update
    }))
    const wrapper = mount(PmsView)
    await flushPromises()
    await wrapper.get('[data-testid="pms-tab-tasks"]').trigger('click')
    await wrapper.get('[data-testid="receive-task-22"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('逾期 1 单')
    expect(wrapper.find('[data-testid="stock-confirm"]').exists()).toBe(false)
    const row = wrapper.get('[data-testid="purchase-37"]')
    expect(row.text()).toContain('待收 60')
    await row.findAll('button').find(b => b.text() === label)!.trigger('click')
    await flushPromises()
    const form = wrapper.get('[data-testid="purchase-editor"]')
    if (label === '登记收货') {
      await form.get('[data-testid="purchase-quantity"]').setValue('8')
      expect(form.text()).toContain('提交后现存 28')
    } else if (label === '改期') {
      await form.get('[data-testid="purchase-eta"]').setValue('2026-12-29')
    } else {
      expect(form.text()).toContain('确认取消剩余 60')
    }
    expect(update).not.toHaveBeenCalled()
    await form.trigger('submit')
    await flushPromises()
    expect(update).toHaveBeenCalledOnce()
    expect(JSON.parse(String(update.mock.calls[0][1]?.body))).toEqual(body)
    wrapper.unmount()
  })

  it('blocks an open purchase draft after the inventory revision changes', async () => {
    const view = makeRichOverview({ purchases: [] })
    const wrapper = mount(InventoryPanel, { props: { view, disabled: false } })
    await wrapper.get('[data-testid="inspect-water"]').trigger('click')
    await wrapper.get('[data-testid="order-water"]').trigger('click')
    await flushPromises()
    const updated = structuredClone(view)
    updated.forecast[0].revision++
    await wrapper.setProps({ view: updated })
    expect(wrapper.get('[data-testid="purchase-save"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[role="alert"]').text()).toContain('已变化')
    wrapper.unmount()
  })

  it('requires explicit selection of an unrelated receipt while an item is on order', async () => {
    const view = makeRichOverview({ purchases: [
      { id: 38, item: 'water', quantity: 7, received: 0, remaining: 7, eta: '2026-12-28', overdue: false, revision: 0, status: 'open' }
    ] })
    Object.assign(view.forecast[0], { in_transit_qty: 7, incoming_qty: 7, incoming_daily: [7, 0, 0] })
    const save = vi.fn((_url: string, _init?: RequestInit) => mockJsonResponse({ ok: true }) as unknown as Response)
    vi.stubGlobal('fetch', makeFetchMock({ '/api/pms/inventory/water': save }))
    const wrapper = mount(InventoryPanel, { props: { view, disabled: false } })
    await wrapper.get('[data-testid="inspect-water"]').trigger('click')
    await wrapper.get('[aria-label="管理饮用水库存"]').trigger('click')
    await wrapper.findAll('button').find(b => b.text() === '单外到货')!.trigger('click')
    expect(wrapper.get('form').text()).toContain('此次入库不冲减待收的 7 瓶')
    await wrapper.get('[data-testid="stock-quantity"]').setValue('4')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(JSON.parse(String(save.mock.calls[0][1]?.body))).toEqual({
      operation: 'receive', revision: 3, unlinked_receipt: true, quantity: 4
    })
    wrapper.unmount()
  })

  it('passes horizon_days query when switching horizon in PmsView and surfaces exceptions/core statuses in DashboardView', async () => {
    const requestedUrls: string[] = []
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/overview': (url) => {
        requestedUrls.push(url)
        const h = url.includes('horizon_days=7') ? 7 : 3
        return mockJsonResponse(makeRichOverview({ horizon_days: h })) as unknown as Response
      }
    }))

    const pmsWrapper = mount(PmsView)
    await flushPromises()
    await pmsWrapper.get('[data-testid="pms-tab-forecast"]').trigger('click')
    await pmsWrapper.get('[data-testid="horizon-7"]').trigger('click')
    await flushPromises()
    expect(requestedUrls.some(u => u.includes('horizon_days=7'))).toBe(true)
    pmsWrapper.unmount()

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: DashboardView },
        { path: '/pms', component: PmsView },
        { path: '/dispatch', component: DashboardView }
      ]
    })
    router.push('/')
    await router.isReady()

    const dash = mount(DashboardView, { global: { plugins: [router] } })
    await flushPromises()

    const core = dash.get('[data-testid="dashboard-core-status"]').text()
    expect(core).toContain('空净 7')
    expect(core).toContain('在住 137')
    expect(core).toContain('预抵 3')
    expect(core).toContain('预离 3')

    const exc = dash.get('[data-testid="dashboard-pms-exceptions"]').text()
    expect(exc).toContain('超时未退 1 间')
    expect(exc).toContain('抢房风险 1 间')
    assertCleanPublicText(dash.text())
    dash.unmount()
  })

  it('clamps task pagination back to page 1 when filtered total shrinks below current page', async () => {
    let total = 51
    const baseTask = {
      source_mode: 'embedded_sqlite', task_type: 'manual_note', priority: 'normal',
      status: 'pending', assignee_type: 'front_desk', origin: 'manual',
      is_exception: false, created_at: '2026-12-29T00:00:00Z', updated_at: '2026-12-29T00:00:00Z',
      payload: {}
    }
    vi.stubGlobal('fetch', makeFetchMock({
      '/api/pms/overview': () => mockJsonResponse(makeRichOverview({
        stats: {
          total_rooms: 20, available_clean: 10, available_dirty: 0, occupied: 10, out_of_order: 0,
          arrivals_today: 0, departures_today: 0, open_tasks: 60, task_count: 60,
          overdue_checkouts: 0, active_conflicts: 0, low_stock_items: 0
        } as PmsOverview['stats']
      })),
      '/api/pms/tasks': (url: string) => {
        const parsed = new URL(url, 'http://localhost')
        const offset = Number(parsed.searchParams.get('offset') || '0')
        const rows = offset >= total ? [] : [{ ...baseTask, id: offset + 1, title: `任务 ${offset + 1}`, detail: '详情' }]
        return mockJsonResponse({ tasks: rows, total, source_revision: makeRichOverview().source_revision })
      }
    }))
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/pms', component: PmsView }]
    })
    await router.push('/pms?tab=tasks')
    await router.isReady()
    const wrapper = mount(PmsView, { global: { plugins: [router] } })
    await flushPromises()
    await wrapper.findAll('button').find(b => b.text() === '下一页')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('第 2 / 2 页')
    total = 50
    await wrapper.get('[data-testid="pms-tab-forecast"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="pms-tab-tasks"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('第 2 / 1 页')
    wrapper.unmount()
  })
})
