import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import ScreenView from '@/views/ScreenView.vue'
import { api } from '@/services/api'

class ScreenStream {
  static current: ScreenStream
  onmessage!: (event: { data: string }) => void
  close = vi.fn()
  constructor() { ScreenStream.current = this }
  async send(state: object) {
    this.onmessage({ data: JSON.stringify(state) })
    await nextTick()
  }
}

const ota = {
  action: 'SHOW_OTA_QR', lang: 'zh', duration_sec: 30, event_id: 'evt1',
  timestamp: '2026-12-18T12:00:00+08:00', title: null, subtitle: null, countdown_sec: null
}

enableAutoUnmount(afterEach)
beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date(ota.timestamp))
  vi.stubGlobal('EventSource', ScreenStream)
  vi.spyOn(api, 'getScreenState').mockResolvedValue(ota)
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

it('uses the hotel page as a labelled fallback and keeps order guidance when images fail', async () => {
  const page = mount(ScreenView)
  await flushPromises()
  const qr = page.get('figure img')
  expect(qr.attributes('src')).toContain('ctrip-hotel')
  expect(qr.attributes('alt')).toContain('查看酒店与住客点评')
  expect(page.text()).not.toContain('扫码前往评价')
  await qr.trigger('error')
  expect(page.find('figure').exists()).toBe(false)
  expect(page.text()).toContain('原预订平台')
})

it('resumes the original deadline after reconnect and ignores expired replays', async () => {
  vi.setSystemTime(Date.parse(ota.timestamp) + 27_000)
  const page = mount(ScreenView)
  await flushPromises()
  expect(page.text()).toContain('3 s')
  await vi.advanceTimersByTimeAsync(2000)
  await ScreenStream.current.send(ota)
  expect(page.text()).toContain('1 s')
  await vi.advanceTimersByTimeAsync(1000)
  expect(page.text()).toContain('欢迎莅临')
  await ScreenStream.current.send({ ...ota, event_id: 'another-expired' })
  expect(page.find('figure').exists()).toBe(false)
  expect(page.text()).toContain('欢迎莅临')
})

it('cycles the four languages and never lets an old timer interrupt the next program', async () => {
  const page = mount(ScreenView)
  await flushPromises()
  for (const lang of ['zh', 'en', 'ja', 'ko']) {
    expect(page.get('section[lang]').attributes('lang')).toBe(lang)
    await vi.advanceTimersByTimeAsync(4000)
  }
  await ScreenStream.current.send({ action: 'SHOW_EVENT_BANNER', title: '大堂活动' })
  await vi.advanceTimersByTimeAsync(30000)
  expect(page.text()).toContain('大堂活动')
  expect(page.find('figure').exists()).toBe(false)
})

it('gives a fresh stream event priority over a delayed HTTP snapshot, even for a one-second event', async () => {
  let deliver!: (value: typeof ota) => void
  vi.mocked(api.getScreenState).mockReturnValue(new Promise(resolve => { deliver = resolve }))
  const page = mount(ScreenView)
  await ScreenStream.current.send({ ...ota, event_id: 'new', duration_sec: 1 })
  deliver(ota)
  await flushPromises()
  expect(page.text()).toContain('1 s')
  await vi.advanceTimersByTimeAsync(1000)
  expect(page.text()).toContain('欢迎莅临')
  page.unmount()
  expect(ScreenStream.current.close).toHaveBeenCalledOnce()
  expect(vi.getTimerCount()).toBe(0)
})

it('renders dynamic SVG expression fallback on SHOW_EVENT_BANNER with expression_id', async () => {
  const page = mount(ScreenView)
  await flushPromises()
  await ScreenStream.current.send({
    action: 'SHOW_EVENT_BANNER', lang: 'zh', duration_sec: 3,
    title: '开心庆祝', subtitle: '欢聚南湖盛典', expression_id: 'happy'
  })
  expect(page.find('[data-expression="happy"]').exists()).toBe(true)
  expect(page.text()).toContain('Joyful')
  expect(page.text()).toContain('欢聚南湖盛典')
})

it('renders newly added dynamic SVG expressions (love, wink, guiding)', async () => {
  const page = mount(ScreenView)
  await flushPromises()
  for (const [id, label] of [
    ['love', 'Warm Love'],
    ['wink', 'Playful Wink'],
    ['guiding', 'Guiding Way'],
    ['celebrate', 'Celebrate'],
    ['listening', 'Listening'],
    ['farewell', 'Farewell']
  ] as const) {
    await ScreenStream.current.send({
      action: 'SHOW_EVENT_BANNER', lang: 'zh', duration_sec: 3,
      title: id, subtitle: label, expression_id: id
    })
    expect(page.find(`[data-expression="${id}"]`).exists()).toBe(true)
    expect(page.text()).toContain(label)
  }
})
