import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import AppShell from '@/components/AppShell.vue'

vi.stubGlobal(
  'fetch',
  vi.fn(async () => ({
    ok: true,
    json: async () => ({
      status: 'ok',
      version: '2.0.0',
      mode: 'mock',
      mock: true,
      robot_online: true,
      motion_paused: false,
      proactive_muted: false,
      voice_enabled: false,
      db_ok: true,
      uptime_sec: 1.0
    }),
    text: async () => '{}'
  }))
)

describe('V2 Zero-Login Dashboard', () => {
  it('mounts straight into dashboard with motion-pause and mute toggles and no login gate', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div>home</div>' } },
        { path: '/dispatch', component: { template: '<div>dispatch</div>' } },
        { path: '/programs', component: { template: '<div>programs</div>' } },
        { path: '/pms', component: { template: '<div>pms</div>' } },
        { path: '/debug', component: { template: '<div>debug</div>' } }
      ]
    })
    router.push('/')
    await router.isReady()

    const wrapper = mount(AppShell, { global: { plugins: [router] } })
    expect(wrapper.text()).toContain('嘉兴南湖雷迪森酒店')
    expect(wrapper.find('[data-testid="toggle-motion-pause"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="toggle-voice-mute"]').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('登录')
  })
})
