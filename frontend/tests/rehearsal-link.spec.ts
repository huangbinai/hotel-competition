import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import App from '@/App.vue'
import dashboardRouter from '@/router'

const show = {
  program_id: 'preset_lobby', name: '初见南湖 · 大堂迎宾', builtin: true, duration_sec: 3,
  items: [{ type: 'speech', label: '迎宾', text: '欢迎', estimated_sec: 3 }]
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

async function openLink() {
  const history = createMemoryHistory()
  history.replace('/programs/rehearsal')
  const router = createRouter({ history, routes: dashboardRouter.options.routes })
  const w = mount(App, { global: { plugins: [router] } })
  await router.isReady()
  await flushPromises()
  return w
}

describe('独立彩排链接', () => {
  it('opens paused without mounting live controls and reads only the built-in catalog once', async () => {
    const socket = vi.fn()
    vi.stubGlobal('WebSocket', socket)
    const fetcher = vi.fn().mockResolvedValue({
      ok: true, json: async () => ({ templates: [show, { ...show, builtin: false, name: '私人草稿' }] })
    })
    vi.stubGlobal('fetch', fetcher)
    const w = await openLink()
    expect(w.text()).toContain('初见南湖 · 大堂迎宾')
    expect(w.text()).not.toContain('开始演出')
    expect(w.get('[data-testid=rehearsal-play]').text()).toBe('开始彩排')
    await w.get('[data-testid=rehearsal-play]').trigger('click')
    await w.get('[aria-label="返回编排或节目库"]').trigger('click')
    expect(w.text()).toContain('选择彩排节目')
    expect(w.text()).not.toContain('私人草稿')
    await w.get('button').trigger('click')
    expect(w.get('[data-testid=rehearsal-play]').text()).toBe('开始彩排')
    expect(socket).not.toHaveBeenCalled()
    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(fetcher.mock.calls[0][0]).toBe('/api/programs/templates')
    expect(fetcher.mock.calls[0][1].method ?? 'GET').toBe('GET')
    w.unmount()
  })

  it('keeps a failed load on the rehearsal page and retries without falling back to live controls', async () => {
    const fetcher = vi.fn().mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({ ok: true, json: async () => ({ templates: [show] }) })
    vi.stubGlobal('fetch', fetcher)
    const w = await openLink()
    expect(w.get('[role=alert]').text()).toContain('重新载入')
    await w.get('button').trigger('click')
    await flushPromises()
    expect(w.get('[data-testid=rehearsal-play]').text()).toBe('开始彩排')
    expect(fetcher.mock.calls.map(args => args[0])).toEqual(['/api/programs/templates', '/api/programs/templates'])
    w.unmount()
  })
})
