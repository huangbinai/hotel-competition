import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { api, type RobotLibrary, type RobotResource } from '@/services/api'
import RobotResourceLibrary from '@/components/programs/RobotResourceLibrary.vue'
import ProgramInspector from '@/components/programs/ProgramInspector.vue'
import { canLayer } from '@/components/programs/tracks'

const pending: RobotResource = {
  key: 'sync_dance_' + 'a'.repeat(24), kind: 'dance', name: '待验舞蹈', seconds: 20.1,
  status: 'pending', aliases: [], source: 'firmware'
}
const creations: RobotResource[] = Array.from({ length: 13 }, (_, i) => ({
  key: `work-${i}`, kind: 'offring_work', name: `作品${i + 1}`, resource_id: i + 1, seconds: 35,
  status: 'listed', aliases: [], source: i ? 'custom' : 'linkcraft',
  whole_body: true, tracks: { motions: 1, audios: 1 }, interruptible: false
}))
const library: RobotLibrary = {
  mock: true, revision: 'b'.repeat(32), current: true, error: '', items: [pending, ...creations], missing: ['point_left'],
  synced_at: '2026-12-30T06:00:00Z', added: 14, changed: 0, removed: 0
}
const work: RobotResource = {
  ...creations[0], change: 'added', seconds: 34.86,
  package: { check: 'verified', feedback: false, player: false, dof: 29, motion_ms: 34860, audio_ms: 32982 }
}

async function start(data: RobotLibrary = library) {
  vi.spyOn(api, 'getRobotLibrary').mockResolvedValue(data)
  const wrapper = mount(RobotResourceLibrary)
  await flushPromises()
  return wrapper
}

afterEach(() => vi.restoreAllMocks())

describe('节目机器人资源库', () => {
  it('shows delivered works and both track lengths without allowing unsafe live playback', async () => {
    const w = await start({ ...library, mock: false, items: [work, creations[1]] })
    await w.findAll('[aria-label="资源分类"] button')[1].trigger('click')
    expect(w.text()).toContain('共 2 条')
    await w.get('[aria-label="仅看本次新增和更新"]').setValue(true)
    expect(w.text()).toContain('共 1 条')
    expect(w.text()).toContain('动作 34.86 秒 · 音频 32.982 秒')
    expect(w.text()).toContain('设备未允许中断')
    expect(w.text()).toContain('未接通会话回执')
    expect(w.find('[aria-label$="模拟编排"]').exists()).toBe(false)
    expect(w.find('[aria-label$="核验资源"]').exists()).toBe(false)
    w.unmount()
  })

  it('selects a simulation without attesting to a real test', async () => {
    const row = { ...work, simulation: true }
    const review = vi.spyOn(api, 'reviewRobotResource').mockResolvedValue({
      ...library, items: [{ ...row, status: 'approved' }]
    })
    const w = await start({ ...library, items: [row] })
    await w.findAll('[aria-label="资源分类"] button')[1].trigger('click')
    await w.get('[aria-label$=" · 模拟编排"]').trigger('click')
    expect(w.find('[aria-label="已监护试演并验证中止"]').exists()).toBe(false)
    const allow = () => w.findAll('button').find(b => b.text() === '加入模拟编排')!
    expect(allow().attributes('disabled')).toBeDefined()
    await w.get('[aria-label="仅加入模拟编排"]').setValue(true)
    await allow().trigger('click')
    await flushPromises()
    expect(review).toHaveBeenCalledWith({ key: row.key, revision: library.revision, approve: true,
      compatible: true, supervised_test: false })
    expect(w.text()).toContain('仅限模拟编排')
    w.unmount()
  })

  it('offers packages only as standalone dance cues and locks layering in both editors', async () => {
    const id = 'sync_work_' + 'a'.repeat(24)
    const step = { type: 'dance' as const, gesture_id: id, motion_sec: 34.86 }
    const w = mount(ProgramInspector, { props: { number: '01', step, track: 'motion', estimate: step,
      gestures: [], screens: [], dances: [{ id, label: '新作品', duration_sec: 34.86, clearance_m: 2, package: true }] } })
    expect(w.text()).toContain('新作品 · 34.86 秒 · 灵创整包')
    expect(w.get('[data-track="speech"]').attributes('disabled')).toBeDefined()
    expect(w.get('[data-track="screen"]').attributes('disabled')).toBeDefined()
    expect(canLayer(step)).toBe(false)
    await w.setProps({ group: { type: 'parallel', layers: [step] } })
    expect(w.text()).not.toContain('新作品')
    await w.setProps({ step: { type: 'scene' }, group: undefined })
    expect(w.text()).not.toContain('新作品')
    w.unmount()
  })

  it('only reads local state on open and never infers a live list from mock data', async () => {
    const sync = vi.spyOn(api, 'syncRobotLibrary').mockResolvedValue(library)
    const w = await start({ ...library, current: false, items: [], missing: [], synced_at: null })
    expect(w.text()).toContain('还没有完整的同步记录')
    expect(sync).not.toHaveBeenCalled()
    await w.get('header button').trigger('click')
    await flushPromises()
    expect(sync).toHaveBeenCalledTimes(1)
    expect(w.text()).toContain('模拟环境')
    expect(w.text()).toContain('14 条目录记录')
    expect(w.text()).toContain('左向指引')
    expect(w.emitted('changed')).toHaveLength(1)
    w.unmount()
  })

  it('resets filters and pagination, preserving type 8 track details without playback or approval', async () => {
    const w = await start()
    const categories = w.findAll('[aria-label="资源分类"] button')
    expect(categories).toHaveLength(5)
    await categories[1].trigger('click')
    expect(w.text()).toContain('全身舞蹈 × 1 · 音频 × 1')
    expect(w.text()).toContain('未声明可中断')
    expect(w.find('[aria-label*="核验资源"]').exists()).toBe(false)
    await w.get('[aria-label="下一页"]').trigger('click')
    expect(w.text()).toContain('作品13')
    await w.get('[aria-label="资源来源"]').setValue('linkcraft')
    expect(w.text()).toContain('共 1 条')
    expect(w.text()).toContain('作品1')
    await w.get('[aria-label="搜索资源"]').setValue('未找到')
    expect(w.text()).toContain('没有匹配的资源')
    await categories[0].trigger('click')
    expect(w.text()).toContain('待验舞蹈')
    w.unmount()
  })

  it('requires both confirmations, sends only the key and revision and supports withdrawal', async () => {
    const review = vi.spyOn(api, 'reviewRobotResource')
      .mockResolvedValueOnce({ ...library, revision: 'c'.repeat(32), items: [{ ...pending, status: 'approved' }] })
      .mockResolvedValueOnce(library)
    const w = await start()
    await w.get('[aria-label$="核验资源"]').trigger('click')
    const allow = () => w.findAll('button').find(b => b.text() === '允许加入编排')!
    expect(allow().attributes('disabled')).toBeDefined()
    await w.get('[aria-label="已核对机型与动作范围"]').setValue(true)
    expect(allow().attributes('disabled')).toBeDefined()
    await w.get('[aria-label="已监护试演并验证中止"]').setValue(true)
    await allow().trigger('click')
    await flushPromises()
    expect(review).toHaveBeenCalledWith({ key: pending.key, revision: library.revision, approve: true,
      compatible: true, supervised_test: true })
    await w.get('[aria-label$="管理核验"]').trigger('click')
    await w.findAll('button').find(b => b.text() === '确认撤销')!.trigger('click')
    await flushPromises()
    expect(review).toHaveBeenLastCalledWith(expect.objectContaining({ approve: false, revision: 'c'.repeat(32) }))
    expect(w.emitted('changed')).toHaveLength(2)
    w.unmount()
  })

  it('retains the last complete snapshot on failure and disables stale confirmation', async () => {
    vi.spyOn(api, 'syncRobotLibrary').mockResolvedValue({ ...library, error: '桥接不支持', current: false })
    const w = await start()
    await w.get('header button').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('历史快照')
    expect(w.get('[role="alert"]').text()).toContain('桥接不支持')
    expect(w.get('[aria-label$="核验资源"]').attributes('disabled')).toBeDefined()
    w.unmount()
  })

  it('prevents duplicate in-flight sync, and surfaces a transport failure', async () => {
    let fail!: (e: Error) => void
    const sync = vi.spyOn(api, 'syncRobotLibrary').mockImplementation(() => new Promise((_, reject) => { fail = reject }))
    const w = await start()
    await w.get('header button').trigger('click')
    await w.get('header button').trigger('click')
    expect(sync).toHaveBeenCalledTimes(1)
    fail(new Error('网络不可用'))
    await flushPromises()
    expect(w.get('[role="alert"]').text()).toContain('网络不可用')
    expect(w.get('[aria-label$="核验资源"]').attributes('disabled')).toBeDefined()
    w.unmount()
  })
})
