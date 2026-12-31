import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ProgramSchedules from '@/components/programs/ProgramSchedules.vue'
import ProgramDirector from '@/components/programs/ProgramDirector.vue'
import { __resetBotStateForTests, useBotState } from '@/composables/useBotState'
import { api, type ProgramLive, type ProgramRecord, type ProgramSchedule } from '@/services/api'

const program: ProgramRecord = {
  program_id: 'wedding', theme: 'wedding', name: '婚宴开场', description: '',
  items: [{ type: 'gesture', gesture_id: 'hand_heart' }], revision: 2,
  duration_sec: 5, has_motion: true, has_wait: false, review_state: 'manual'
}
const row: ProgramSchedule = {
  schedule_id: 's', enabled: true, revision: 2, program_id: program.program_id, program_name: program.name,
  next_run_at: '2027-04-04T18:30:00+08:00', has_wait: false, needs_supervision: false, supervised: false,
  cron_expr: '30 18 * * 0,6'
}

beforeEach(() => {
  vi.stubGlobal('WebSocket', undefined)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({
    ok: true, json: async () => url === '/api/health' ? { mock: true } : { alerts: [], active_task: null }
  })))
})
afterEach(() => {
  __resetBotStateForTests()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('演出日程', () => {
  it('requires a fresh acknowledgement if the selected program changes in a second tab', async () => {
    vi.spyOn(api, 'getSchedules').mockResolvedValue({ schedules: [] })
    const save = vi.spyOn(api, 'scheduleProgram').mockResolvedValue({ ok: true, schedule: row })
    const wrapper = mount(ProgramSchedules, { props: { programs: [program] } })
    await flushPromises()
    await wrapper.get('header button').trigger('click')
    await wrapper.setProps({ programs: [{ ...program, revision: 3, duration_sec: 28 }] })
    expect(wrapper.get('[role=alert]').text()).toContain('核对新版')
    await wrapper.get('form').trigger('submit')
    expect(save).not.toHaveBeenCalled()
    await wrapper.get('[role=alert] button').trigger('click')
    await wrapper.get('form').trigger('submit')
    expect(save).toHaveBeenCalledWith(expect.objectContaining({ revision: 3 }))
    wrapper.unmount()
  })

  it.each(['once', 'daily', 'weekly'])('creates a %s schedule using hotel time', async (frequency) => {
    vi.spyOn(api, 'getSchedules').mockResolvedValue({ schedules: [] })
    const save = vi.spyOn(api, 'scheduleProgram').mockResolvedValue({ ok: true, schedule: row })
    const wrapper = mount(ProgramSchedules, { props: { programs: [program] } })
    await flushPromises()
    await wrapper.get('header button').trigger('click')
    await wrapper.findAll('select')[1].setValue(frequency)
    await wrapper.get('input[type=time]').setValue('18:30')
    if (frequency === 'once') await wrapper.get('input[type=date]').setValue('2027-04-04')
    if (frequency === 'weekly') await wrapper.findAll('input[type=checkbox]')[6].setValue(true)
    await wrapper.get('form').trigger('submit')
    expect(save).toHaveBeenCalledWith({
      program_id: 'wedding', revision: 2,
      fallback_static: false, busy_wait_sec: 120,
      ...(frequency === 'once' ? { run_at: '2027-04-04T18:30:00+08:00' } :
        { cron_expr: frequency === 'weekly' ? '30 18 * * 0,6' : '30 18 * * *' })
    })
    wrapper.unmount()
  })

  it('keeps conflicting input, previews missed shows and cancels a repeating schedule', async () => {
    vi.spyOn(api, 'getSchedules').mockResolvedValue({ schedules: [{ ...row, last_status: 'missed', last_detail: '设备忙' }] })
    vi.spyOn(api, 'scheduleProgram').mockRejectedValue(new Error('演出时段重叠'))
    const cancel = vi.spyOn(api, 'deleteSchedule').mockResolvedValue({ ok: true })
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const wrapper = mount(ProgramSchedules, { props: { programs: [program] } })
    await flushPromises()
    expect(wrapper.text()).toContain('设备忙')
    expect(wrapper.text()).toContain('2027-04-04 18:30')
    await wrapper.get('header button').trigger('click')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role=alert]').text()).toContain('时段重叠')
    expect(wrapper.find('form').exists()).toBe(true)
    await wrapper.findAll('li button').find(b => b.text().includes('取消排期'))!.trigger('click')
    expect(cancel).toHaveBeenCalledWith('s')
    wrapper.unmount()
  })
})

describe('现场导演', () => {
  const counting: ProgramLive = {
    kind: 'program', run_id: 8, owner_id: 'today', version: 9, name: '婚宴',
    step_number: 9, total_steps: 10, status: 'running', controls: ['pause', 'skip'],
    step_label: '合影', static_mode: false, next_label: '礼成', remaining_sec: 12, countdown_left: 2
  }

  it('prevents late snapshots from bringing back a past step, a higher digit or a finished show', async () => {
    const poll = vi.spyOn(api, 'getProgramLive').mockResolvedValue({ active: counting })
    const w = mount(ProgramDirector)
    const { snapshot, programEvent } = useBotState()
    await flushPromises()
    snapshot.active_task = { ...counting, version: 8, step_label: '旧环节' }
    await flushPromises()
    expect(w.text()).not.toContain('旧环节')
    snapshot.active_task = { ...counting, countdown_left: 5 }
    await flushPromises()
    expect(w.get('strong').text()).toContain('2')
    snapshot.active_task = { ...counting, countdown_left: 1 }
    await flushPromises()
    expect(w.get('strong').text()).toContain('1')
    poll.mockResolvedValue({ active: null })
    programEvent.value = { id: 42, name: 'run_finished', payload: { owner_id: 'today', run_id: 8 } }
    await flushPromises()
    snapshot.active_task = { ...counting }
    await flushPromises()
    expect(w.find('section').exists()).toBe(false)
    w.unmount()
  })

  it('disables recovery on disconnect, keeps stop reachable, and recovers on the next live read', async () => {
    vi.spyOn(api, 'getProgramLive').mockResolvedValueOnce({ active: counting })
      .mockRejectedValueOnce(new Error('暂时离线')).mockResolvedValue({ active: counting })
    const w = mount(ProgramDirector)
    await flushPromises()
    await w.vm.load()
    expect(w.get('[role=alert]').text()).toContain('硬件急停')
    expect(w.get('header button').attributes('disabled')).toBeUndefined()
    expect(w.findAll('button').find(b => b.text() === '暂停')!.attributes('disabled')).toBeDefined()
    await w.vm.load()
    expect(w.find('[role=alert]').exists()).toBe(false)
    expect(w.findAll('button').find(b => b.text() === '暂停')!.attributes('disabled')).toBeUndefined()
    w.unmount()
  })

  it('allows new starts only after a valid idle response, including after a disconnect', async () => {
    const poll = vi.spyOn(api, 'getProgramLive').mockResolvedValue({ active: null })
    const w = mount(ProgramDirector)
    expect(w.vm.verifiedIdle).toBe(false)
    await flushPromises()
    expect(w.vm.verifiedIdle).toBe(true)
    poll.mockRejectedValueOnce(new Error('断线'))
    await w.vm.load()
    expect(w.vm.verifiedIdle).toBe(false)
    poll.mockResolvedValueOnce({ active: counting })
    await w.vm.load()
    expect(w.vm.verifiedIdle).toBe(false)
    await w.vm.load()
    expect(w.vm.verifiedIdle).toBe(true)
    w.unmount()
  })

  it('bounds hung live reads and never automatically resubmits an uncertain command', async () => {
    vi.useFakeTimers()
    const fetcher = vi.fn((_url: string, init: RequestInit) => new Promise<Response>((_, reject) => {
      init.signal!.addEventListener('abort', () => reject(new Error('aborted')))
    }))
    vi.stubGlobal('fetch', fetcher)
    const read = expect(api.getProgramLive()).rejects.toThrow('连接超时')
    await vi.advanceTimersByTimeAsync(3100)
    await read
    const write = expect(api.controlProgram('skip', counting)).rejects.toThrow('连接超时')
    await vi.advanceTimersByTimeAsync(5100)
    await write
    expect(fetcher).toHaveBeenCalledTimes(2)
  })

  it('shows the failed step with an actionable recovery bound to the live owner', async () => {
    const live: ProgramLive = {
      kind: 'program', status: 'blocked', error: 'CLEARANCE_BLOCKED', name: program.name, step_number: 2,
      total_steps: 5, step_label: '开场', next_label: '致辞', remaining_sec: 72, owner_id: 'run-a',
      version: 4, controls: ['retry', 'static', 'skip'], static_mode: false, detail: '当前 1.2 m'
    }
    vi.spyOn(api, 'getProgramLive').mockResolvedValue({ active: live })
    const control = vi.spyOn(api, 'controlProgram').mockResolvedValue({ ok: true })
    const wrapper = mount(ProgramDirector)
    await flushPromises()
    expect(wrapper.text()).toContain('1:12')
    expect(wrapper.get('[role=alert]').text()).toContain('1.2 m')
    expect(wrapper.text()).toContain('致辞')
    await wrapper.findAll('button').find(btn => btn.text().includes('重试'))!.trigger('click')
    expect(control).toHaveBeenCalledWith('retry', expect.objectContaining({ owner_id: 'run-a', version: 4 }))
    wrapper.unmount()
  })
})
