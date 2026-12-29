// Local browser playback only. Both the editor and standalone rehearsal use
// the same clock and the same compiled track offsets.
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch, type ComputedRef } from 'vue'
import { formatHeadScreenName, LANG_LABELS } from '@/data/hotelCatalog'
import type { ProgramItem, ProgramPlan } from '@/services/api'
import { stepMeta } from './steps'
import { layersOf, screenSwitch, trackStart } from './tracks'

export function useProgramPlayer(plan: ComputedRef<ProgramPlan>, initialIndex = 0) {
  const index = ref(initialIndex)
  const seconds = ref(0)
  const speed = ref(1)
  const paused = ref(true)
  const done = ref(false)
  const localSound = ref(false)
  const soundError = ref('')
  const listening = ref(false)
  const strip = ref<HTMLElement>()
  const empty: ProgramItem = { type: 'empty', label: '等待添加片段', estimated_sec: 0 }
  const step = computed(() => plan.value.items[Math.min(index.value, plan.value.items.length - 1)] || empty)
  const parts = computed(() => layersOf(step.value))
  const duration = computed(() => Number(step.value.estimated_sec || 0))
  const waiting = computed(() => step.value.type === 'wait' && !done.value)
  const playing = computed(() => !done.value && !paused.value && !waiting.value)
  const elapsed = computed(() => plan.value.items.slice(0, index.value).reduce((t, s) => t + (s.estimated_sec || 0), 0) + seconds.value)
  const progress = computed(() => done.value ? 100 : Math.min(99.9, 100 * elapsed.value / (plan.value.duration_sec || 1)))
  const isPhoto = computed(() => step.value.type === 'countdown_photo')
  const sincePrompt = computed(() => seconds.value - (step.value.prompt_sec || 0))
  const counting = computed(() => isPhoto.value && sincePrompt.value >= 0 && sincePrompt.value < Number(step.value.countdown_sec) && !done.value)
  const numeral = computed(() => counting.value ? Math.ceil(Number(step.value.countdown_sec) - sincePrompt.value) : 0)
  // Reconstruct the most recent visible screen even after jumping backwards.
  // Auto-held media survives a speech-only cue or a new cue's delayed start.
  const screenFrame = computed(() => {
    if (done.value) return
    let clock = seconds.value
    for (let i = index.value; i >= 0; i--) {
      const cue = plan.value.items[i]
      if (!cue) continue
      if (i < index.value) clock += cue.estimated_sec || 0
      if (cue.type === 'countdown_photo') {
        if (clock >= (cue.prompt_sec || 0)) return
        continue
      }
      const s = layersOf(cue).filter(p => (p.expression_id || p.asset_id) && trackStart(p, 'screen') <= clock)
        .sort((a,b) => trackStart(b,'screen') - trackStart(a,'screen'))[0]
      if (!s) continue
      const t = clock - trackStart(s, 'screen')
      if (t < 0) continue
      if (s.screen_end === 'timed' && t >= (s.duration_sec || 0)) return
      const cut = screenSwitch(s)
      if (s.expression_id && t >= cut) return { id: `hotel_expr_${s.expression_id}`, t: t - cut }
      return { id: s.asset_id, t }
    }
  })
  const screenAsset = computed(() => screenFrame.value?.id || '')
  const screenSeconds = computed(() => counting.value ? sincePrompt.value : screenFrame.value?.t || 0)
  const screen = computed(() => {
    const s = step.value
    if (s.type === 'empty') return '从左侧选择素材开始编排'
    if (done.value) return '本场彩排已结束'
    if (waiting.value) return '等待现场确认'
    if (isPhoto.value) return counting.value ? `倒计时 ${numeral.value}` : sincePrompt.value < 0 ? '合影引导' : '合影定格'
    if (screenAsset.value) return formatHeadScreenName(screenAsset.value)
    if (s.screen_end === 'timed' && seconds.value >= trackStart(s, 'screen') + (s.duration_sec || 0)) return '画面已结束'
    if (s.asset_id || s.expression_id) return '等待画面'
    return stepMeta(s.type).name
  })
  const speechPart = computed(() => parts.value.find(p => {
    const t = seconds.value - trackStart(p, 'speech')
    return p.text && t >= 0 && t < (p.speech_sec ?? Infinity)
  }))
  const line = computed(() => {
    if (done.value || waiting.value) return ''
    if (!isPhoto.value) return speechPart.value?.text || ''
    return numeral.value ? String(numeral.value) : sincePrompt.value < 0 ? step.value.prompt_text || '' : ''
  })
  const motionFrame = computed(() => {
    if (done.value || waiting.value) return
    for (const p of parts.value) {
      const t = (isPhoto.value ? sincePrompt.value : seconds.value) - trackStart(p, 'motion')
      const length = p.motion_sec ?? duration.value
      if (p.gesture_id && t >= 0 && t < length) return { id: p.gesture_id, progress: t / length }
    }
  })
  const motionProgress = computed(() => motionFrame.value?.progress ?? null)
  const motionId = computed(() => motionFrame.value?.id ?? '')
  const samplePart = computed(() => speechPart.value ?? (step.value.type === 'parallel' ? undefined : step.value))
  const sampleText = computed(() => isPhoto.value ? line.value : samplePart.value?.text)
  const soundSupported = !!window.speechSynthesis && !!window.SpeechSynthesisUtterance
  let timer = 0
  let last = 0
  let utterance: SpeechSynthesisUtterance | null = null
  let pendingVoice: (() => void) | undefined
  let voiceTimeout = 0

  function stopVoice() {
    listening.value = false
    window.clearTimeout(voiceTimeout)
    if (pendingVoice) window.speechSynthesis.removeEventListener('voiceschanged', pendingVoice)
    pendingVoice = undefined
    if (utterance) {
      utterance.onerror = utterance.onend = null
      window.speechSynthesis.cancel()
      utterance = null
    }
  }
  function speak(text: string, single = false) {
    stopVoice()
    soundError.value = ''
    if (!text || !soundSupported) return
    const lang = samplePart.value?.lang || 'zh'
    const synth = window.speechSynthesis
    listening.value = single
    const start = () => {
      const voices = synth.getVoices().filter(v => v.localService && v.lang.toLowerCase().split(/[-_]/)[0] === lang)
      const voice = voices.find(v => lang === 'zh' && /^zh[-_]cn$/i.test(v.lang)) ?? voices[0]
      if (!voice) return false
      if (pendingVoice) synth.removeEventListener('voiceschanged', pendingVoice)
      pendingVoice = undefined
      window.clearTimeout(voiceTimeout)
      const sample = new window.SpeechSynthesisUtterance(text)
      utterance = sample
      sample.voice = voice
      sample.lang = voice.lang
      sample.rate = single ? 1 : Math.min(3, speed.value)
      sample.onend = () => { if (utterance === sample) { listening.value = false; utterance = null } }
      sample.onerror = () => {
        if (utterance !== sample) return
        listening.value = false
        utterance = null
        soundError.value = '本机试听不可用，继续显示字幕'
      }
      synth.speak(sample)
      return true
    }
    if (start()) return
    // Chromium may return an empty list while the OS voices initialize.
    pendingVoice = start
    synth.addEventListener('voiceschanged', start)
    voiceTimeout = window.setTimeout(() => {
      if (start()) return
      stopVoice()
      soundError.value = `本机没有可用的${LANG_LABELS[lang]}离线语音，继续显示字幕`
    }, 1200)
  }
  function listen() {
    if (listening.value) return stopVoice()
    if (!playing.value && !done.value && sampleText.value) speak(sampleText.value, true)
  }
  const generation = ref(0)
  function seek(to: number, run = playing.value, offset = 0) {
    stopVoice()
    generation.value++
    soundError.value = ''
    if (!plan.value.items.length) {
      index.value = seconds.value = 0
      paused.value = true
      done.value = false
      return
    }
    if (to >= plan.value.items.length) {
      done.value = true
      paused.value = true
      seconds.value = duration.value
      return
    }
    done.value = false
    index.value = Math.max(0, to)
    seconds.value = Math.min(duration.value, Math.max(0, offset))
    paused.value = !run || step.value.type === 'wait'
    last = performance.now()
    void nextTick(() => {
      const container = strip.value
      const selected = container?.querySelector<HTMLElement>('[aria-current="step"]')
      if (container && selected) {
        const offset = selected.getBoundingClientRect().top - container.getBoundingClientRect().top
        if (offset < 0 || offset + selected.offsetHeight > container.clientHeight) container.scrollTop += offset
      }
    })
  }
  function toggle() {
    if (done.value) return seek(0, true)
    if (waiting.value) return seek(index.value + 1, true)
    last = performance.now()
    paused.value = !paused.value
  }
  function tick() {
    if (!playing.value) return
    const now = performance.now()
    seconds.value += (now - last) / 1000 * speed.value
    last = now
    if (seconds.value >= duration.value) seek(index.value + 1, true, seconds.value - duration.value)
  }
  function onVisibilityChange() {
    if (!document.hidden) return
    stopVoice()
    if (playing.value) toggle()
  }
  watch([line, speechPart, playing, generation, speed, localSound], () => {
    speak(localSound.value && playing.value ? line.value : '')
  })
  onMounted(() => {
    if (soundSupported) window.speechSynthesis.getVoices()
    timer = window.setInterval(tick, 50)
    document.addEventListener('visibilitychange', onVisibilityChange)
  })
  onBeforeUnmount(() => {
    stopVoice()
    window.clearInterval(timer)
    document.removeEventListener('visibilitychange', onVisibilityChange)
  })
  return {
    index, seconds, speed, paused, done, localSound, soundError, strip, step, waiting, playing, sampleText, listening, listen,
    planLength: computed(() => plan.value.items.length),
    elapsed, progress, counting, screen, screenAsset, screenSeconds, line, motionId, motionProgress, soundSupported, seek, toggle
  }
}

export type ProgramPlayer = ReturnType<typeof useProgramPlayer>
