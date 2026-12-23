import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import LobbyOpsView from '@/views/LobbyOpsView.vue'

vi.mock('@/composables/useHotelWorkspace', async () => {
  const { ref } = await import('vue')
  let refreshFn: (() => void) | null = null
  return {
    useHotelWorkspace: () => ({
      activeSummary: ref(null), alerts: [], alertNotice: '', observeOnly: false, estopNotice: '', unackedCount: 0,
      wsConnected: false, lastUpdatedAt: '', alertDrawerOpen: false, estopModalOpen: false,
      estopLoading: false, ackingId: null, toastMsg: null, refreshBase: vi.fn(),
      setRefreshOverride: (fn: (() => void) | null) => { refreshFn = fn },
      triggerHeaderRefresh: () => refreshFn?.()
    })
  }
})

enableAutoUnmount(afterEach)
afterEach(() => vi.restoreAllMocks())

const base = process.env.VITE_BASE_PATH || '/'
const origin = window.location.origin
const tabs = [
  ['前台与订单', '#lobby'], ['房态管理', '#rooms'], ['派单记录', '#tasks'], ['耗材补货', '#supplies']
] as const

async function open(path = '/lobby') {
  const router = createRouter({
    history: createMemoryHistory(base),
    routes: [{ path: '/lobby', component: LobbyOpsView }]
  })
  await router.push(path)
  const { defineComponent, h } = await import('vue')
  const { useHotelWorkspace } = await import('@/composables/useHotelWorkspace')
  const Host = defineComponent({
    setup() {
      const ws = useHotelWorkspace()
      return () => h('div', [
        h('button', { onClick: () => ws.triggerHeaderRefresh() }, '刷新'),
        h(RouterView)
      ])
    }
  })
  const page = mount(Host, {
    attachTo: document.body,
    global: {
      plugins: [router]
    }
  })
  await flushPromises()
  const button = (name: string) => page.findAll('button').find(item => item.text() === name)!
  const selected = () => page.get('[aria-current="page"]').text()
  const frame = () => page.get('iframe')
  const child = () => (frame().element as HTMLIFrameElement).contentWindow!
  const load = async () => {
    const post = vi.spyOn(child(), 'postMessage').mockImplementation(() => {})
    await frame().trigger('load')
    return post
  }
  const receive = async (data: unknown, source: Window | null = child(), from = origin) => {
    window.dispatchEvent(new MessageEvent('message', { source, origin: from, data }))
    await flushPromises()
  }
  return { page, button, selected, frame, child, load, receive, router }
}

it('routes all four parent tabs within the current base and preserves the child document', async () => {
  expect(import.meta.env.BASE_URL).toBe(base)
  const { page, frame, child, load, button, selected, receive, router } = await open('/lobby?display=compact')
  expect(frame().attributes('src')).toBe(`${base}pms/?embed=1#lobby`)
  expect(page.get('a[target="_blank"]').attributes('href')).toBe(`${base}pms/`)
  const original = child()
  const post = await load()
  expect(post).toHaveBeenCalledWith({ type: 'pms:nav', hash: '#lobby' }, origin)
  for (const [name, hash] of [...tabs.slice(1), tabs[0]]) {
    post.mockClear()
    await button(name).trigger('click')
    await flushPromises()
    expect(post.mock.calls).toEqual([[{ type: 'pms:nav', hash }, origin]])
    expect(child()).toBe(original)
    expect(selected()).toBe(name)
    expect(router.resolve(router.currentRoute.value).href).toBe(`${base}lobby?display=compact${hash}`)
    await receive({ type: 'pms:status', hash, loggedIn: true })
    expect(post).toHaveBeenCalledOnce()
  }
  await button('前台已登录').trigger('click')
  await button('活动与节假日').trigger('click')
  expect(post.mock.calls.slice(-2)).toEqual([
    [{ type: 'pms:click', id: 'account' }, origin], [{ type: 'pms:click', id: 'settings' }, origin]
  ])
})

it('accepts only a complete status from the current same-origin frame and generates both labels locally', async () => {
  const { page, selected, receive, child, load, router } = await open()
  await load()
  const status = { type: 'pms:status', hash: '#rooms', loggedIn: true }
  await receive(status, child(), 'https://other.invalid')
  await receive(status, window)
  await receive(status, null)
  for (const invalid of [
    null, 'pms:status', [status], { ...status, type: 'pms:click' }, { ...status, hash: '#account' },
    { ...status, loggedIn: 'false' }, { ...status, loggedIn: 1 }, { ...status, loggedIn: null },
    { type: 'pms:status', loggedIn: true }, { type: 'pms:status', hash: '#rooms' },
    { ...status, text: 'private-account' }, { ...status, token: 'private-account' }
  ]) {
    await receive(invalid)
    expect(selected()).toBe('前台与订单')
    expect(page.text()).toContain('PMS 前台登录')
    expect(page.text()).not.toContain('private-account')
  }
  expect(router.currentRoute.value.fullPath).toBe('/lobby')
  await receive(status)
  expect(selected()).toBe('房态管理')
  expect(page.text()).toContain('前台已登录')
  expect(router.currentRoute.value.fullPath).toBe('/lobby#rooms')
  await receive({ ...status, loggedIn: false })
  expect(page.text()).toContain('PMS 前台登录')
})

it('restores an explicit tab after iframe and dashboard refresh, ignoring stale windows and startup messages', async () => {
  const { page, frame, child, load, button, selected, receive, router } = await open('/lobby#tasks')
  expect(frame().attributes('src')).toBe(`${base}pms/?embed=1#tasks`)
  const oldChild = child()
  const oldStatus = { type: 'pms:status', hash: '#lobby', loggedIn: false }
  const status = { type: 'pms:status', hash: '#tasks', loggedIn: true }
  await receive(oldStatus)
  const post = await load()
  expect(post).toHaveBeenCalledWith({ type: 'pms:nav', hash: '#tasks' }, origin)
  await receive(status)
  expect(page.text()).toContain('前台已登录')
  await button('刷新').trigger('click')
  expect(frame().attributes('src')).toBe(`${base}pms/?embed=1&r=1#tasks`)
  expect(child()).not.toBe(oldChild)
  await receive(status, oldChild)
  expect(page.text()).toContain('PMS 前台登录')
  const next = await load()
  expect(next).toHaveBeenCalledWith({ type: 'pms:nav', hash: '#tasks' }, origin)
  await receive(oldStatus)
  expect(selected()).toBe('派单记录')
  await receive(status)
  await receive(oldStatus, oldChild)
  expect(selected()).toBe('派单记录')
  expect(page.text()).toContain('前台已登录')
  await button('耗材补货').trigger('click')
  await flushPromises()
  const url = router.currentRoute.value.fullPath
  page.unmount()
  const restored = await open(url)
  expect(restored.selected()).toBe('耗材补货')
  expect(restored.frame().attributes('src')).toBe(`${base}pms/?embed=1#supplies`)
})

it('keeps the latest request across load, a fast tab change and a late status', async () => {
  const { button, frame, selected, receive, load, router } = await open()
  await button('房态管理').trigger('click')
  expect(frame().attributes('src')).toBe(`${base}pms/?embed=1#rooms`)
  const post = await load()
  expect(post).toHaveBeenLastCalledWith({ type: 'pms:nav', hash: '#rooms' }, origin)
  await button('派单记录').trigger('click')
  await button('耗材补货').trigger('click')
  await receive({ type: 'pms:status', loggedIn: true, hash: '#tasks' })
  expect(selected()).toBe('耗材补货')
  expect(router.currentRoute.value.hash).toBe('#supplies')
  await receive({ type: 'pms:status', loggedIn: true, hash: '#supplies' })
  await receive({ type: 'pms:status', loggedIn: true, hash: '#rooms' })
  expect(selected()).toBe('房态管理')
  expect(router.currentRoute.value.hash).toBe('#rooms')
  expect(post.mock.calls.map(([data]) => data.hash)).toEqual(['#rooms', '#tasks', '#supplies'])
})

it('never forwards an arbitrary dashboard fragment to the child', async () => {
  const { frame, load, router, selected } = await open('/lobby#private-account')
  expect(frame().attributes('src')).toBe(`${base}pms/?embed=1#lobby`)
  const post = await load()
  await router.push('/lobby#tasks')
  expect(selected()).toBe('派单记录')
  await router.push('/lobby#private-account')
  expect(selected()).toBe('前台与订单')
  expect(post.mock.calls.map(([data]) => data.hash)).toEqual(['#lobby', '#tasks', '#lobby'])
})
