import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import ObservationView from '@/views/ObservationView.vue'

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function snapshot(samples = 4, ended = false) {
  return {
    source: 'hdu_readonly' as const, phase: ended ? 'ended' as const : 'collecting' as const,
    age_ms: 0, updated_at: '2026-12-18T12:32:01.062+08:00',
    report: {
      capture_complete: ended, samples, motion_authorized: false as const, estop_clear_confirmed: false as const,
      field_accepted: false as const, before: { passive_running: true, alerts: 0 }, issues: ['bms.1.low'],
      slots: [0, 1].map(index => ({
        index, charge_pct: [index ? 19 : 73, index ? 19 : 73] as [number, number],
        current_ma: null, plug_samples: samples, charging_samples: index ? samples : 0, current_samples: 0,
        abnormal_observed: null, direction: ended ? (index ? 'charging' as const : 'discharging' as const) : 'unknown' as const
      })),
      tf: { base_link: { valid: 0, age_ms: null }, pelvis_link: { valid: samples, age_ms: [5, 12] as [number, number] } }
    }
  }
}
const response = (data: unknown) => ({ ok: true, json: async () => data })

it('renders a sealed historical report without contacting any service or exposing controls', async () => {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  const page = mount(ObservationView, { props: { history: snapshot(20, true) } })
  await flushPromises()
  const text = page.text()
  for (const phrase of ['历史记录', '真机只读', '禁止派单', '未授权运动', '解除未确认', '采样后未取得',
    '73%', '19%', '放电', '充电', '0 / 20 有效', '20 / 20 有效',
    '2026-12-18 12:32:01', '下标 1 曾低于或等于 20%']) expect(text).toContain(phrase)
  expect(page.find('button,input,form,a,iframe').exists()).toBe(false)
  expect(fetch).not.toHaveBeenCalled()
})

it('stops refreshing after a clean terminal receipt and sends credentials only as a header', async () => {
  vi.useFakeTimers()
  const fetch = vi.fn().mockResolvedValueOnce(response(snapshot(19))).mockResolvedValue(response(snapshot(20, true)))
  vi.stubGlobal('fetch', fetch)
  const page = mount(ObservationView, { props: { token: 'private' } })
  await vi.advanceTimersByTimeAsync(0)
  expect(page.text()).toContain('采集中')
  expect(page.text()).toContain('方向待核')
  expect(fetch).toHaveBeenCalledWith('/api/observation', expect.objectContaining({
    cache: 'no-store', credentials: 'omit', headers: { Authorization: 'Bearer private' }
  }))
  await vi.advanceTimersByTimeAsync(5000)
  expect(page.text()).toContain('历史记录')
  expect(page.html()).not.toContain('private')
  expect(fetch).toHaveBeenCalledTimes(2)
})

it.each(['repeat', 'failed', 'slow', 'regressed', 'simulator', 'unsafe', 'stale'])(
  'does not keep a previous read live after %s', async reason => {
    vi.useFakeTimers()
    const fetch = vi.fn().mockResolvedValueOnce(response(snapshot()))
    if (reason === 'failed') fetch.mockRejectedValue(new Error())
    else if (reason === 'slow') fetch.mockImplementation(() => new Promise(() => {}))
    else if (reason === 'regressed') fetch.mockResolvedValue(response(snapshot(3)))
    else if (reason === 'simulator') fetch.mockResolvedValue(response({ ...snapshot(5), source: 'simulation' }))
    else if (reason === 'unsafe') fetch.mockResolvedValue(response({ ...snapshot(5),
      report: { ...snapshot(5).report, motion_authorized: true } }))
    else if (reason === 'stale') fetch.mockResolvedValue(response({ ...snapshot(5), age_ms: 1600 }))
    else fetch.mockResolvedValue(response(snapshot()))
    vi.stubGlobal('fetch', fetch)
    const page = mount(ObservationView, { props: { token: 'private' } })
    await vi.advanceTimersByTimeAsync(0)
    expect(page.text()).toContain('采集中')
    await vi.advanceTimersByTimeAsync(1700)
    expect(page.text()).toContain('数据已过期')
    expect(page.text()).not.toContain('采集中')
    const count = fetch.mock.calls.length
    await vi.advanceTimersByTimeAsync(3000)
    expect(fetch).toHaveBeenCalledTimes(count)
  })
