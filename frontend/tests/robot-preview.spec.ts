import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { computed, defineComponent, nextTick } from 'vue'
import ProgramRehearsal from '@/components/programs/ProgramRehearsal.vue'
import { poseAt, sampledMotion, upperBody } from '@/components/programs/robotMotion'
import { useProgramPlayer, type ProgramPlayer } from '@/components/programs/useProgramPlayer'
import { GESTURE_LABELS } from '@/data/hotelCatalog'
import type { ProgramPlan } from '@/services/api'

const plan: ProgramPlan = {
  name: '迎宾', theme: 'custom', description: '', has_motion: true, has_wait: false, duration_sec: 12,
  items: [
    { type: 'scene', label: '欢迎', asset_id: 'hotel_banner_welcome', expression_id: 'smile', expression_delay_sec: 1.5,
      text: '欢迎来到南湖', lang: 'zh', speech_delay_sec: 1, speech_sec: 2, gesture_id: 'bow_welcome',
      motion_trigger: 'speech_end', motion_delay_sec: .5, motion_sec: 4, estimated_sec: 8 },
    { type: 'speech', label: '介绍', text: '这里是大堂', lang: 'zh', speech_sec: 2, estimated_sec: 2 },
    { type: 'expression', expression_id: 'love', screen_end: 'timed', duration_sec: 1, estimated_sec: 2 }
  ]
}

function speechMock() {
  const synth = Object.assign(new EventTarget(), {
    speak: vi.fn(), cancel: vi.fn(), getVoices: vi.fn(() => [{ localService: false, lang: 'zh-CN' }])
  })
  vi.stubGlobal('speechSynthesis', synth)
  vi.stubGlobal('SpeechSynthesisUtterance', class { constructor(public text: string) {} })
  return synth
}

beforeEach(() => { vi.useFakeTimers(); vi.stubGlobal('fetch', vi.fn()) })
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

describe('本机三维预演', () => {
  it('preserves both recorded endpoints and never invents poses for timing-only actions', () => {
    const idle = poseAt('', null)
    expect(upperBody).toHaveLength(19)
    expect(sampledMotion('photo_pose')).toBe(sampledMotion('hand_heart'))
    expect(Object.keys(GESTURE_LABELS).filter(id => sampledMotion(id)).sort()).toEqual(
      ['bow_welcome','hand_heart','photo_pose','point_front','point_left','point_right'])
    for (const id of Object.keys(GESTURE_LABELS)) {
      const pose = poseAt(id, .37)
      const sample = sampledMotion(id)
      if (!sample) {
        expect(pose, id).toEqual(idle)
        continue
      }
      expect(pose, id).not.toEqual(idle)
      expect(pose.angles).toHaveLength(19)
      expect(pose.angles.every(Number.isFinite)).toBe(true)
      expect(poseAt(id, .37)).toEqual(pose)
      expect(poseAt(id, 0).angles).toEqual(sample[0].map(v => v / 1000))
      expect(poseAt(id, 1).angles).toEqual(sample.at(-1)!.map(v => v / 1000))
    }
  })

  it('seeks the cut, timed screen, inherited screen and speech-linked joints from a single clock', async () => {
    let player!: ProgramPlayer
    const w = mount(defineComponent({ setup() { player = useProgramPlayer(computed(() => plan)); return () => null } }))
    player.seek(0, false, 5.5)
    expect(player.screenAsset.value).toBe('hotel_expr_smile')
    expect(player.screenSeconds.value).toBe(4)
    expect(player.motionProgress.value).toBe(.5)
    player.seek(1, false, 1)
    expect(player.screenSeconds.value).toBe(7.5)
    expect(player.motionProgress.value).toBeNull()
    player.seek(2, false, 1.2)
    expect(player.screenAsset.value).toBe('')
    player.seek(0, false, 1.2)
    expect(player.screenAsset.value).toBe('hotel_banner_welcome')
    expect(player.screenSeconds.value).toBe(1.2)
    await nextTick()
    w.unmount()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('plays a full line at normal speed while paused, waits for a local voice and stops on seek', async () => {
    const synth = speechMock()
    const w = mount(ProgramRehearsal, { props: { plan } })
    await w.get('select').setValue(4)
    const button = w.get('.sample-tools button')
    await button.trigger('click')
    expect(synth.speak).not.toHaveBeenCalled()
    const voice = { localService: true, lang: 'zh-CN' }
    synth.getVoices.mockReturnValue([voice])
    synth.dispatchEvent(new Event('voiceschanged'))
    await vi.advanceTimersByTimeAsync(2700)
    expect(synth.speak).toHaveBeenCalledTimes(1)
    expect(synth.speak).toHaveBeenCalledWith(expect.objectContaining({ text: '欢迎来到南湖', voice, rate: 1 }))
    expect(button.text()).toBe('停止试听')
    expect(w.get('[role=progressbar]').attributes('aria-valuenow')).toBe('0')
    await w.findAll('[aria-label="彩排环节"] button')[1].trigger('click')
    expect(synth.cancel).toHaveBeenCalledOnce()
    expect(fetch).not.toHaveBeenCalled()
    w.unmount()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('does not fall back to a remote voice or play a stale request after cancellation', async () => {
    const synth = speechMock()
    const w = mount(ProgramRehearsal, { props: { plan } })
    const button = w.get('.sample-tools button')
    await button.trigger('click')
    await vi.advanceTimersByTimeAsync(1250)
    expect(w.get('[role=status]').text()).toContain('离线语音')
    await button.trigger('click')
    await button.trigger('click')
    synth.getVoices.mockReturnValue([{ localService: true, lang: 'zh-CN' }])
    synth.dispatchEvent(new Event('voiceschanged'))
    await vi.advanceTimersByTimeAsync(1550)
    expect(synth.speak).not.toHaveBeenCalled()
    expect(fetch).not.toHaveBeenCalled()
    w.unmount()
  })

  it('recovers from a failed banner on the expression cut, with no control requests', async () => {
    const w = mount(ProgramRehearsal, { props: { plan } })
    expect(w.get('video').attributes('src')).toBe('/preview-media/hotel_banner_welcome.mp4')
    await w.get('video').trigger('error')
    expect(w.text()).toContain('解码失败')
    await w.get('[data-testid=rehearsal-play]').trigger('click')
    await vi.advanceTimersByTimeAsync(1600)
    expect(w.get('video').attributes('src')).toBe('/preview-media/hotel_expr_smile.mp4')
    expect(w.text()).not.toContain('解码失败')
    expect(fetch).not.toHaveBeenCalled()
    w.unmount()
  })
})
