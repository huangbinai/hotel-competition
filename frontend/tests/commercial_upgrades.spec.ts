import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import ProgramComposer from '@/components/programs/ProgramComposer.vue'
import ProgramSchedules from '@/components/programs/ProgramSchedules.vue'
import { __resetBotStateForTests, useBotState } from '@/composables/useBotState'
import PmsView from '@/views/PmsView.vue'
import ProgramsView from '@/views/ProgramsView.vue'

function mockJsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body)
  } as unknown as Response
}

beforeEach(() => {
  __resetBotStateForTests()
  vi.stubGlobal('WebSocket', undefined)
})

afterEach(() => {
  __resetBotStateForTests()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('Commercial Upgrades UI', () => {
  it('renders unified Quick Control console with TTS broadcast and head screen categories', async () => {
    const ttsSpy = vi.fn(() => mockJsonResponse({ ok: true, trace_id: 't1', lang: 'zh', screen_ok: true }))
    const screenSpy = vi.fn(() => mockJsonResponse({ ok: true, asset_id: 'hotel_expr_neutral' }))

    vi.stubGlobal(
      'fetch',
      vi.fn((url: string, init?: RequestInit) => {
        if (url === '/api/programs') return Promise.resolve(mockJsonResponse({ programs: [], templates: [], ai_available: true }))
        if (url === '/api/programs/runs') return Promise.resolve(mockJsonResponse({ runs: [] }))
        if (url === '/api/programs/live') return Promise.resolve(mockJsonResponse({ active: null }))
        if (url === '/api/programs/schedules') return Promise.resolve(mockJsonResponse({ schedules: [], scheduler: { running: true, last_tick_at: null, interval_sec: 1 } }))
        if (url === '/api/catalog') {
          return Promise.resolve(
            mockJsonResponse({
              pois: [],
              dances: [{ id: 'solo_dance_01', label: '活力独舞', duration_sec: 21, clearance_m: 2.0 }],
              gestures: [{ id: 'wave_hands', label: '挥手致意', clearance_m: 2.0 }],
              head_screen: [
                { asset_id: 'hotel_expr_welcome', group: '酒店表情', label_zh: '热情迎宾', default_repeat: -1 },
                { asset_id: 'hotel_banner_wedding', group: '主题横幅', label_zh: '婚宴喜庆主题屏', default_repeat: -1 }
              ]
            })
          )
        }
        if (url === '/api/health') {
          return Promise.resolve(mockJsonResponse({ status: 'ok', mock: true, robot_online: true, motion_paused: false }))
        }
        if (url === '/api/state') {
          return Promise.resolve(
            mockJsonResponse({
              mock: true,
              motion_paused: false,
              active_task: null,
              robot_telemetry: { online: true, active_mode: 'IDLE', estop: false, battery_pct: [90, 90] }
            })
          )
        }
        if (url === '/api/dashboard/summary') {
          return Promise.resolve(
            mockJsonResponse({ robot: { online: true, motion_paused: false, estop: false, active_task: null, battery_pct: [90, 90] } })
          )
        }
        if (url === '/api/robot/tts' && init?.method === 'POST') return Promise.resolve(ttsSpy())
        if (url === '/api/head-screen/play' && init?.method === 'POST') return Promise.resolve(screenSpy())
        return Promise.resolve(mockJsonResponse({ ok: true }))
      })
    )

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/programs', component: ProgramsView }]
    })
    router.push('/programs')
    await router.isReady()

    await useBotState().refreshAll(true)
    const wrapper = mount({ template: '<router-view />' }, { global: { plugins: [router] } })
    await flushPromises()
    await wrapper.get('[data-testid="programs-tab-actions"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="tts-broadcast-card"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="head-screen-card"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('即时语音播报')
    expect(wrapper.text()).not.toContain('TTS')
    expect(wrapper.text()).toContain('机器人头屏显示')
    expect(wrapper.text()).toContain('热情迎宾')
    expect(wrapper.text()).not.toContain('大堂迎宾')
    expect(wrapper.text().toLowerCase()).not.toContain('vip')

    // Input broadcast text & send
    await wrapper.get('textarea[aria-label="播报内容"]').setValue('欢迎光临嘉兴南湖雷迪森酒店')
    await wrapper.get('[data-testid="tts-send-btn"]').trigger('click')
    await flushPromises()
    expect(ttsSpy).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('shows scheduler status badge and supports pausing schedules', async () => {
    const patchSpy = vi.fn(() => Promise.resolve(mockJsonResponse({ ok: true, schedule: { enabled: false } })))
    vi.stubGlobal(
      'fetch',
      vi.fn((url: string, init?: RequestInit) => {
        if (url === '/api/programs/schedules' && (!init?.method || init.method === 'GET')) {
          return Promise.resolve(
            mockJsonResponse({
              scheduler: { running: true, last_tick_at: '2026-12-29T15:00:00+08:00', interval_sec: 1 },
              schedules: [
                {
                  schedule_id: 's1',
                  program_id: 'p1',
                  program_name: '大堂迎宾舞',
                  run_at: '2026-12-30T10:00:00+08:00',
                  next_run_at: '2026-12-30T10:00:00+08:00',
                  enabled: true,
                  revision: 1,
                  has_wait: false,
                  needs_supervision: true,
                  supervised: false,
                  fallback_static: true,
                  busy_wait_sec: 120
                }
              ]
            })
          )
        }
        if (url === '/api/programs/schedules/s1' && init?.method === 'PATCH') return patchSpy()
        return Promise.resolve(mockJsonResponse({ ok: true }))
      })
    )

    const wrapper = mount(ProgramSchedules, { props: { programs: [] } })
    await flushPromises()
    expect(wrapper.get('[data-testid="scheduler-status-badge"]').text()).toContain('调度器运行中')
    expect(wrapper.text()).not.toContain('静态降级')
    await wrapper.findAll('button').find(b => b.text().includes('暂停'))!.trigger('click')
    await flushPromises()
    expect(patchSpy).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('supports commercial presets, preview, and multi-turn refine in ProgramComposer', async () => {
    const genSpy = vi.fn(() =>
      Promise.resolve(
        mockJsonResponse({
          ok: true,
          program: {
            program_id: 'prog_ai_1',
            revision: 1,
            name: '政企贵宾迎宾',
            theme: 'lobby_activity',
            description: '双语静态迎宾',
            duration_sec: 18,
            has_motion: false,
            has_wait: false,
            review_state: 'pending',
            items: [{ type: 'speech', label: '中文开场', text: '欢迎各位贵宾', lang: 'zh', estimated_sec: 9 }]
          }
        })
      )
    )
    const refineSpy = vi.fn(() =>
      Promise.resolve(
        mockJsonResponse({
          ok: true,
          program: {
            program_id: 'prog_ai_1',
            revision: 2,
            name: '政企贵宾迎宾（庄重版）',
            theme: 'lobby_activity',
            description: '已微调',
            duration_sec: 20,
            has_motion: false,
            has_wait: false,
            review_state: 'pending',
            items: [{ type: 'speech', label: '中文致辞', text: '诚挚欢迎莅临', lang: 'zh', estimated_sec: 10 }]
          }
        })
      )
    )
    vi.stubGlobal(
      'fetch',
      vi.fn((url: string) => {
        if (url === '/api/programs/composer/resources') {
          return Promise.resolve(
            mockJsonResponse({ ok: true, resources: { gestures: { wave_hands: '挥手' }, dances: {}, screens: {}, expressions: {}, countdown_seconds: [] } })
          )
        }
        if (url === '/api/programs/generate') return genSpy()
        if (url === '/api/programs/refine') return refineSpy()
        return Promise.resolve(mockJsonResponse({ ok: true }))
      })
    )

    const wrapper = mount(ProgramComposer, { props: { available: true } })
    await flushPromises()
    expect(wrapper.text().toLowerCase()).not.toContain('vip')
    expect(wrapper.text()).toContain('礼仪手势 1 项')

    await wrapper.findAll('button').find(b => b.text().includes('政企贵宾接待'))!.trigger('click')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(genSpy).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('政企贵宾迎宾')

    await wrapper.findAll('button').find(b => b.text().includes('语气更庄重典雅一些'))!.trigger('click')
    await flushPromises()
    expect(refineSpy).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('已微调 1 次')
    expect(wrapper.text()).toContain('政企贵宾迎宾（庄重版）')
    wrapper.unmount()
  })

  it('opens PMS ops rules modal and creates a manual task', async () => {
    const saveRulesSpy = vi.fn(() => Promise.resolve(mockJsonResponse({ ok: true, rules: baseRules })))
    const createTaskSpy = vi.fn(() =>
      Promise.resolve(
        mockJsonResponse({ ok: true, task: { id: 99, task_type: 'custom', priority: 'urgent', status: 'dispatched', title: '巡检测试', origin: 'manual', is_exception: true } })
      )
    )
    const baseRules = {
      checkout_cutoff_hour: 14,
      exceptions: {
        overdue_checkout: { enabled: true, severity: 'critical', banner: true },
        rush_room: { enabled: true, severity: 'high', banner: true },
        maintenance_room: { enabled: false, severity: 'high', banner: true }
      },
      auto_tasks: {
        turnover_clean: { enabled: true, priority: 'high', assignee_type: 'housekeeping' },
        pre_arrival_prep: { enabled: true, priority: 'normal', assignee_type: 'housekeeping' },
        rush_turnover: { enabled: true, priority: 'urgent', assignee_type: 'housekeeping' },
        overdue_followup: { enabled: true, priority: 'urgent', assignee_type: 'front_desk' },
        consumables_replenish: { enabled: true, priority: 'urgent', assignee_type: 'purchasing' },
        maintenance_check: { enabled: false, priority: 'high', assignee_type: 'engineering' }
      }
    }
    vi.stubGlobal(
      'fetch',
      vi.fn((url: string, init?: RequestInit) => {
        if (url === '/api/pms/overview') {
          return Promise.resolve(
            mockJsonResponse({
              business_date: '2026-12-29',
              source_revision: 'rev-1',
              sources: [],
              plan: [],
              inventory_moves: [],
              rooms: [{ room_no: '1501', floor: 15, room_type: 'standard_twin', label: '标准双床', status: 'vacant_clean', guest_label: '' }],
              bookings: [],
              forecast: [],
              exceptions: [],
              ops_rules: baseRules,
              tasks: [],
              stats: { mode: 'embedded_sqlite', label: '全店演示', read_only: false, total_rooms: 1, occupied_rooms: 0, occupancy_rate: 0, total_bookings: 0, shortage_items: 0, task_count: 0, open_tasks_count: 0 }
            })
          )
        }
        if (url === '/api/pms/rules' && init?.method === 'PUT') return saveRulesSpy()
        if (url === '/api/pms/tasks' && init?.method === 'POST') return createTaskSpy()
        return Promise.resolve(mockJsonResponse({ ok: true }))
      })
    )

    const wrapper = mount(PmsView, { attachTo: document.body })
    await flushPromises()
    await wrapper.get('[data-testid="pms-tab-tasks"]').trigger('click')
    await wrapper.get('[data-testid="open-ops-rules"]').trigger('click')
    await flushPromises()
    const saveBtn = document.body.querySelector('[data-testid="save-ops-rules-btn"]') as HTMLButtonElement
    expect(saveBtn).not.toBeNull()
    saveBtn.click()
    await flushPromises()
    expect(saveRulesSpy).toHaveBeenCalledTimes(1)

    await wrapper.get('[data-testid="open-manual-task"]').trigger('click')
    await flushPromises()
    const modal = document.body.querySelector('[data-testid="pms-manual-task-modal"]') as HTMLElement
    const titleInput = modal.querySelector('input[required]') as HTMLInputElement
    titleInput.value = '巡检测试'
    titleInput.dispatchEvent(new Event('input'))
    modal.querySelector('form')!.dispatchEvent(new Event('submit'))
    await flushPromises()
    expect(createTaskSpy).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})
