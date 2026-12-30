import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import FloorAccess from '@/components/dispatch/FloorAccess.vue'
import { api, type FloorCheckStep, type FloorRecord, type FloorScenario } from '@/services/api'
import { scenarioLabels } from '@/data/floorAccess'
import { __resetBotStateForTests } from '@/composables/useBotState'

const rules = {
  guest_floors: ['1F'], staff_floors: ['1F', '18F'],
  zones: [
    { key: 'lobby', name: '大堂公共区', floors: '1F', policy: 'allow' },
    { key: 'meeting', name: '会议区域', floors: '2F', policy: 'guide' },
    { key: 'dining', name: '餐饮区域', floors: '12–13F', policy: 'guide' },
    { key: 'rooms', name: '客房区域', floors: '14–22F', policy: 'no_stop' },
    { key: 'staff', name: '员工区域', floors: '待配置', policy: 'authorized' }
  ]
}

function example(scenario: FloorScenario, id = 1): FloorRecord {
  const steps: FloorCheckStep[] = []
  function step(stage: FloorCheckStep['stage'], status: FloorCheckStep['status']) {
    steps.push({ stage, status, detail: `${stage}-${status}` })
  }
  step('policy', scenario === 'guest_floor' ? 'blocked' : 'passed')
  if (scenario !== 'guest_floor') step('access', scenario === 'unauthorized' ? 'blocked' : 'passed')
  if (scenario === 'guest_floor' || scenario === 'unauthorized') {
    step('lift', 'skipped')
    step('door', 'skipped')
  } else if (scenario === 'lift_timeout') {
    step('lift', 'timeout')
    step('door', 'skipped')
  } else {
    step('lift', 'passed')
    step('board', 'passed')
    const badFloor = scenario === 'guest_stop' || scenario === 'unknown_stop'
    step('arrival', badFloor ? 'blocked' : 'passed')
    step('door', badFloor ? 'skipped' : scenario === 'door_timeout' ? 'timeout' : scenario === 'door_denied' ? 'blocked' : 'passed')
  }
  const base = {
    id, ts: '2026-12-30T10:02:01+08:00', role: 'staff', scenario, steps, simulated: true, hardware_commands: 0,
    authorized: scenario !== 'unauthorized', zone: '员工区域', policy: 'authorized', floor: null
  } as const
  switch (scenario) {
    case 'guest_floor': return { ...base, floor: '18F', zone: '客房区域', policy: 'no_stop', decision: 'blocked', reason: '客房楼层禁止机器人停留或出梯' }
    case 'staff_authorized': return { ...base, decision: 'allowed', reason: '已到员工区，门禁模拟放行' }
    case 'guest_stop': return { ...base, decision: 'blocked', reason: '客房层临停，机器人不出梯' }
    case 'unknown_stop': return { ...base, decision: 'blocked', reason: '未知区域禁止出梯' }
    case 'door_denied': return { ...base, decision: 'blocked', reason: '门禁拒绝，禁止通过' }
    case 'door_timeout': return { ...base, decision: 'handoff', reason: '门禁应答超时' }
    case 'unauthorized': return { ...base, decision: 'blocked', reason: '未获得通行授权' }
    case 'lift_timeout': return { ...base, decision: 'handoff', reason: '模拟梯控应答超时，已终止流程，未进入轿厢' }
  }
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  __resetBotStateForTests()
})

describe('楼层通行管理', () => {
  it('runs each fixed scenario via the simulation route only and reopens stored results', async () => {
    const records: FloorRecord[] = []
    const fetch = vi.fn(async (url: string, init?: RequestInit) => {
      const response = (value: unknown) => ({ ok: true, json: async () => value })
      if (url === '/api/whitelist/floors' && !init?.method) return response(rules)
      if (url === '/api/floor-access/records') return response({ records })
      if (url === '/api/floor-access/simulate') {
        const body = JSON.parse(String(init?.body))
        expect(Object.keys(body)).toEqual(['scenario'])
        const row = example(body.scenario, records.length + 1)
        records.unshift(row)
        return response(row)
      }
      throw new Error(`unexpected ${url}`)
    })
    vi.stubGlobal('fetch', fetch)
    const wrapper = mount(FloorAccess)
    await flushPromises()
    expect(wrapper.get('[data-testid="zone-rooms"]').text()).toContain('14–22F')
    expect(wrapper.get('[data-testid="zone-staff"]').text()).toContain('待配置')
    expect(wrapper.get('[data-testid="zone-meeting"]').text()).toContain('仅指引')
    expect(fetch).toHaveBeenCalledTimes(1)
    for (const key of ['guest_floor', 'staff_authorized', 'guest_stop', 'unknown_stop', 'door_denied', 'door_timeout',
      'unauthorized', 'lift_timeout'] as const) {
      await wrapper.get(`[data-testid="scenario-${key}"]`).trigger('click')
      await flushPromises()
      expect(wrapper.get('#floor-tab-simulation').attributes('aria-selected')).toBe('true')
      const result = wrapper.get('[data-testid="floor-result"]').text()
      expect(result).toContain(scenarioLabels[key])
      expect(wrapper.find('[aria-label="目标楼层"]').exists()).toBe(false)
      expect(result).toContain(example(key).reason)
      expect(result).toContain('本次未发送任何硬件控制指令')
      expect(result).not.toContain('可模拟通行')
      for (const step of example(key).steps!) {
        expect(wrapper.get(`[data-testid="floor-step-${step.stage}"]`).attributes('data-status')).toBe(step.status)
      }
    }
    expect(fetch.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url]) => url))
      .toEqual(Array(8).fill('/api/floor-access/simulate'))
    await wrapper.get('#floor-panel-simulation').findAll('button').find(b => b.text().includes('自定义核验'))!.trigger('click')
    expect(wrapper.find('[data-testid="floor-result"]').exists()).toBe(false)
    expect(wrapper.find('[aria-label="目标楼层"]').exists()).toBe(true)
    const panel = wrapper.get('[role="tabpanel"]').element
    panel.scrollTop = 210
    await wrapper.get('#floor-tab-policy').trigger('click')
    expect(wrapper.get('[role="tabpanel"]').element.scrollTop).toBe(0)
    wrapper.unmount()
    const reopened = mount(FloorAccess)
    await flushPromises()
    await reopened.get('#floor-tab-policy').trigger('keydown', { key: 'End' })
    await flushPromises()
    const rows = reopened.findAll('[data-testid="floor-records"] details')
    expect(rows).toHaveLength(8)
    expect(rows[0].text()).toContain('呼梯超时')
    expect(rows[7].text()).toContain('客房楼层禁止机器人停留')
    expect(rows[7].text()).toContain('2026-12-30 10:02:01')
    expect(rows[7].get('[data-testid="floor-step-policy"]').attributes('data-status')).toBe('blocked')
    expect(rows[2].get('[data-testid="floor-step-door"]').attributes('data-status')).toBe('timeout')
    reopened.unmount()
  })

  it('keeps old policy records readable but requires complete device feedback for a new pass', async () => {
    vi.spyOn(api, 'getWhitelist').mockResolvedValue(rules as Awaited<ReturnType<typeof api.getWhitelist>>)
    const legacy = { ...example('staff_authorized'), steps: undefined }
    const denied = { ...example('unauthorized', 2), steps: undefined }
    vi.spyOn(api, 'getFloorRecords').mockResolvedValue({ records: [legacy, denied] })
    const current = example('staff_authorized')
    vi.spyOn(api, 'simulateFloor').mockResolvedValueOnce(legacy)
      .mockResolvedValueOnce({ ...current, steps: current.steps!.slice(0, -1) })
      .mockResolvedValueOnce({ ...current, role: 'guest' })
      .mockResolvedValueOnce({ ...current, hardware_commands: 1 } as unknown as FloorRecord)
    const wrapper = mount(FloorAccess)
    await flushPromises()
    for (let i = 0; i < 4; i++) {
      await wrapper.get('[data-testid="scenario-staff_authorized"]').trigger('click')
      await flushPromises()
      expect(wrapper.get('[role="alert"]').text()).toContain('核验异常')
      expect(wrapper.find('[data-testid="floor-result"]').exists()).toBe(false)
    }
    await wrapper.get('#floor-tab-records').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="floor-records"]').text()).not.toContain('可模拟通行')
    expect(wrapper.get('[data-testid="floor-records"]').text()).toContain('旧版策略核验')
    expect(wrapper.find('[data-testid="floor-step-door"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('separates the staff whitelist from robot policy and prevents using unsaved changes', async () => {
    vi.spyOn(api, 'getWhitelist').mockResolvedValue(rules as Awaited<ReturnType<typeof api.getWhitelist>>)
    const manual = vi.spyOn(api, 'checkFloor').mockResolvedValue({
      ok: true, allowed: rules.staff_floors, record: { ...example('guest_floor'), scenario: 'manual' }
    })
    const wrapper = mount(FloorAccess)
    await flushPromises()
    await wrapper.get('#floor-tab-simulation').trigger('click')
    await wrapper.get('[aria-label="核验角色"]').setValue('staff')
    await wrapper.get('[aria-label="目标楼层"]').setValue('１８ｆ')
    await wrapper.get('[aria-label="目标楼层"]').trigger('keyup.enter')
    await flushPromises()
    expect(manual).toHaveBeenCalledWith('staff', '18F')
    expect(wrapper.get('[data-testid="floor-result"]').text()).toContain('员工在该层白名单内')
    expect(wrapper.get('[data-testid="floor-result"]').text()).toContain('已拦截')
    await wrapper.get('#floor-tab-policy').trigger('click')
    await wrapper.get('summary').trigger('click')
    await wrapper.get('[data-testid="guest-floors"]').setValue('1F, 2F')
    await wrapper.get('#floor-tab-simulation').trigger('click')
    expect(wrapper.text()).toContain('保存或放弃白名单修改')
    await wrapper.get('[aria-label="目标楼层"]').trigger('keyup.enter')
    expect(manual).toHaveBeenCalledOnce()
    expect(wrapper.find('[data-testid="floor-result"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('never shows a success for missing simulation evidence and allows history recovery', async () => {
    vi.spyOn(api, 'getWhitelist').mockResolvedValue(rules as Awaited<ReturnType<typeof api.getWhitelist>>)
    vi.spyOn(api, 'simulateFloor').mockResolvedValue({ ...example('staff_authorized'), simulated: false } as unknown as FloorRecord)
    vi.spyOn(api, 'getFloorRecords').mockRejectedValueOnce(new Error('服务离线')).mockResolvedValue({ records: [] })
    const wrapper = mount(FloorAccess)
    await flushPromises()
    await wrapper.get('[data-testid="scenario-staff_authorized"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('核验异常')
    expect(wrapper.find('[data-testid="floor-result"]').exists()).toBe(false)
    await wrapper.get('#floor-tab-records').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('服务离线')
    await wrapper.get('#floor-panel-records button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('暂无核验记录')
    wrapper.unmount()
  })
})
