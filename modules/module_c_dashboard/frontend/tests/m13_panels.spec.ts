import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import CheckinCompanionPanel from '@/components/CheckinCompanionPanel.vue'
import FloorWhitelistPanel from '@/components/FloorWhitelistPanel.vue'
import HeadScreenPanel from '@/components/HeadScreenPanel.vue'
import { api } from '@/services/api'

vi.mock('@/services/api', () => ({
  api: {
    updateFloorWhitelist: vi.fn(),
    syncFloorWhitelist: vi.fn(),
    checkFloorAccess: vi.fn(),
    getHeadScreenAssets: vi.fn(),
    playHeadScreenAsset: vi.fn(),
    getCheckinSessions: vi.fn(),
    startCheckin: vi.fn(),
    transitionCheckin: vi.fn(),
    handoffCheckin: vi.fn()
  }
}))

const mocks = vi.mocked(api, true)

enableAutoUnmount(afterEach)
beforeEach(() => {
  vi.resetAllMocks()
})

it('runs local floor access check and renders WHITELIST_BLOCKED badge', async () => {
  const wl = {
    version: 2,
    guest_floors: [1, 2, 12, 13],
    staff_floors: [1, 2, 12, 13, 18],
    synced_to_robot: true,
    last_sync_cmd_id: 'c1',
    last_synced_at: '2026-12-26T10:00:00+08:00',
    updated_at: '2026-12-26T10:00:00+08:00'
  }
  mocks.checkFloorAccess.mockResolvedValue({
    ok: true,
    allowed: false,
    phase: 'WHITELIST_BLOCKED',
    detail: '该楼层未授权，请联系前台。',
    target_floor: 18,
    role: 'guest',
    whitelist: wl
  })
  const w = mount(FloorWhitelistPanel, {
    props: { whitelist: wl, elevatorEvents: [], robotOnline: true }
  })
  await w.findAll('button').find(b => b.text().includes('发往机器人验权'))!.trigger('click')
  await flushPromises()
  expect(mocks.checkFloorAccess).toHaveBeenCalledWith('guest', 18)
  expect(w.text()).toContain('WHITELIST_BLOCKED')
  expect(w.text()).toContain('该楼层未授权')
})

it('lists head-screen assets and triggers quick audition playback', async () => {
  mocks.getHeadScreenAssets.mockResolvedValue({
    enabled: true,
    robot_online: true,
    last_asset_id: 'hotel_expr_neutral',
    items: [
      { asset_id: 'hotel_expr_welcome', group: '酒店表情', label_zh: '热情迎宾', default_repeat: -1 }
    ]
  })
  mocks.playHeadScreenAsset.mockResolvedValue({ ok: true, asset_id: 'hotel_expr_welcome', repeat: -1 })
  const w = mount(HeadScreenPanel, { props: { robotOnline: true } })
  await flushPromises()
  expect(w.text()).toContain('自动联动已开启')
  await w.findAll('button').find(b => b.text() === '热情迎宾')!.trigger('click')
  await flushPromises()
  expect(mocks.playHeadScreenAsset).toHaveBeenCalledWith('hotel_expr_welcome')
  expect(w.text()).toContain('已推送至机器人头屏：hotel_expr_welcome')
})

it('starts and advances the Yike kiosk companion guidance session', async () => {
  const baseSession = {
    session_id: 'chk_1',
    task_id: 'task_chk_1',
    guest_salutation: '客人' as const,
    current_state: 'ARRIVED' as const,
    lang: 'zh' as const,
    lifecycle: 'active' as const,
    version: 1,
    retry_count: 0,
    step_retry_count: 0,
    retry_from: null,
    arrival_source: 'staff_manual' as const,
    pms_task_id: null,
    deadline_at: '2026-12-26T12:00:00+08:00',
    escalated: false,
    ota_triggered: false
  }
  mocks.getCheckinSessions.mockResolvedValue({ items: [], count: 0 })
  mocks.startCheckin.mockResolvedValue({ ok: true, session: baseSession as never })
  mocks.transitionCheckin.mockResolvedValue({
    ok: true,
    session: { ...baseSession, current_state: 'WAIT_ID', version: 2 } as never
  })
  const w = mount(CheckinCompanionPanel, { props: { robotOnline: true } })
  await flushPromises()
  await w.findAll('button').find(b => b.text().includes('开始伴随引导'))!.trigger('click')
  await flushPromises()
  expect(mocks.startCheckin).toHaveBeenCalled()
  expect(w.text()).toContain('引导进行中')
  await w.findAll('button').find(b => b.text().includes('下一步'))!.trigger('click')
  await flushPromises()
  expect(mocks.transitionCheckin).toHaveBeenCalledWith('chk_1', expect.objectContaining({ target_state: 'WAIT_ID', proof_source: 'manual_staff_confirmed' }))
})
