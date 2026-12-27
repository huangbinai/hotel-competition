<script setup lang="ts">
import { AudioLines, Check, Focus, Orbit, PauseCircle, RotateCcw, Square, UserRound, Volume2 } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { formatGestureName, HEAD_SCREEN_LABELS } from '@/data/hotelCatalog'
import type { ProgramPlayer } from './useProgramPlayer'
import type { createRobot } from './robotRenderer'
import { stepNumber } from './tracks'

const props = withDefaults(defineProps<{ player: ProgramPlayer; validated?: boolean; large?: boolean }>(), { validated: true })
const { index, step, playing, speed, done, waiting, counting, screen, screenAsset, screenSeconds, line, motionProgress,
  listen, listening, sampleText, soundSupported, soundError } = props.player
const canvas = ref<HTMLCanvasElement>()
const video = ref<HTMLVideoElement>()
const videoError = ref(false)
const model = ref<'loading' | 'ready' | 'unavailable'>('loading')
const close = ref(false)
const initialAngle = -.25
const angle = ref(initialAngle)
const source = computed(() => {
  if (counting.value) return `/program-media/hotel_p2_countdown_${step.value.countdown_sec}/emoticon.mp4`
  const id = screenAsset.value
  return Object.hasOwn(HEAD_SCREEN_LABELS, id) && id !== 'hotel_banner_clearance_warn' ? `/preview-media/${id}.mp4` : ''
})
const repeat = computed(() => !counting.value && screenAsset.value !== 'hotel_photo_countdown_321')
const caption = computed(() => waiting.value ? `${step.value.label}，就绪后手动继续` : listening.value ? sampleText.value : line.value)
const motion = computed(() => motionProgress.value === null ? '' : step.value.gesture_id || '')
const sampled = ref(false)
const controller = new AbortController()
let view: Awaited<ReturnType<typeof createRobot>>
let hasSamples: ((id: string) => boolean) | undefined
let observer: ResizeObserver | undefined
let pointer: { id: number; x: number; from: number } | undefined

function draw() {
  sampled.value = !!hasSamples?.(motion.value)
  view?.draw({ angle: angle.value, close: close.value, gesture: motion.value, progress: motionProgress.value,
    video: videoError.value ? undefined : video.value })
}
function syncVideo() {
  const el = video.value
  if (!el?.readyState || !Number.isFinite(el.duration) || !el.duration) return
  const t = screenSeconds.value
  const target = repeat.value ? t % el.duration : Math.min(t, el.duration - .001)
  el.playbackRate = speed.value
  if (Math.abs(el.currentTime - target) > (playing.value ? .15 : .015)) el.currentTime = target
  if (!playing.value || (!repeat.value && t >= el.duration)) {
    if (!el.paused) el.pause()
  } else if (el.paused && !el.seeking) {
    void el.play().catch((err: DOMException) => {
      if (err.name !== 'AbortError' && video.value === el && playing.value) videoError.value = true
    })
  }
}
function startDrag(e: PointerEvent) {
  if (e.button !== 0) return
  canvas.value?.setPointerCapture(e.pointerId)
  pointer = { id: e.pointerId, x: e.clientX, from: angle.value }
}
function rotate(e: PointerEvent) {
  if (pointer && e.pointerId === pointer.id) angle.value = pointer.from - (e.clientX - pointer.x) * .017
}
function onFrame() { syncVideo(); draw() }
watch([index, source], () => { videoError.value = false })
watch([video, playing, speed, screenSeconds], syncVideo, { flush: 'post' })
watch([motion, motionProgress, angle, close, video, videoError, screenSeconds], draw, { flush: 'post' })
onMounted(async () => {
  if (!canvas.value || !window.WebGL2RenderingContext) { model.value = 'unavailable'; return }
  try {
    const [{ createRobot }, { sampledMotion }] = await Promise.all([import('./robotRenderer'), import('./robotMotion')])
    if (!canvas.value || controller.signal.aborted) return
    hasSamples = id => !!sampledMotion(id)
    view = await createRobot(canvas.value, controller.signal)
    if (!view || controller.signal.aborted || !canvas.value) { view?.dispose(); model.value = 'unavailable'; return }
    model.value = 'ready'
    observer = new ResizeObserver(draw)
    observer.observe(canvas.value)
    draw()
  } catch (error) {
    if (controller.signal.aborted) return
    console.error('A3 Ultra 模型加载失败', error)
    model.value = 'unavailable'
  }
})
onBeforeUnmount(() => {
  controller.abort()
  observer?.disconnect()
  view?.dispose()
})
</script>

<template>
  <div class="robot-stage" :class="{ expanded: large }">
    <header>
      <span class="stage-label"><i />{{ large ? '模拟彩排' : '本机预览' }} · {{ done ? '已结束' : waiting ? '等待确认' : playing ? (large ? '彩排中' : '预览中') : '已暂停' }}</span>
      <span class="truncate">{{ stepNumber(index) }} / {{ player.planLength.value }} · {{ step.label }}</span>
    </header>
    <div class="robot-view" :class="{ 'upper-body': close }">
      <canvas v-show="model !== 'unavailable'" ref="canvas" aria-label="A3 Ultra 三维模型，左右拖动旋转" tabindex="0"
        :data-model="model" :data-motion="motion" @pointerdown="startDrag" @pointermove="rotate"
        @lostpointercapture="pointer = undefined" @keydown.left.prevent="angle -= .2" @keydown.right.prevent="angle += .2"
        @dblclick="angle = initialAngle" @webglcontextlost.prevent="model = 'unavailable'" />
      <span v-if="model === 'loading'" class="loading">载入模型…</span>
      <div v-if="model === 'unavailable'" class="no-model"><UserRound />当前浏览器无法显示 3D</div>
      <div v-if="model === 'ready'" class="view-tools">
        <button type="button" aria-label="切换半身特写" :title="close ? '查看全身' : '查看半身'" :aria-pressed="close" @click="close = !close"><Focus /></button>
        <button type="button" aria-label="重置模型视角" title="左右拖动旋转，点击复位" @click="angle = initialAngle; close = false">
          <component :is="angle === initialAngle ? Orbit : RotateCcw" />
        </button>
      </div>
    </div>
    <div class="screen-column">
      <div class="screen-title">
        <strong>{{ screen }}</strong>
        <span v-if="source && !videoError">头屏原片</span>
      </div>
      <video v-if="source && !videoError" :key="`${index}-${source}`" ref="video" :src="source" muted playsinline
        disablepictureinpicture preload="auto" :loop="repeat" :aria-label="screen" @loadeddata="onFrame" @seeked="onFrame" @error="videoError = true" />
      <div v-else-if="waiting || done" class="stage-symbol"><component :is="done ? Check : PauseCircle" /></div>
      <p v-if="videoError" class="notice">头屏视频解码失败，已显示文字</p>
      <p v-if="caption && !counting" class="stage-script">{{ caption }}</p>
      <div v-if="sampleText && !waiting && !done" class="sample-tools">
        <button v-if="!playing" type="button" :disabled="!validated || !soundSupported" :aria-pressed="listening" @click="listen">
          <component :is="listening ? Square : Volume2" />{{ listening ? '停止试听' : '试听本句' }}
        </button>
        <span v-if="playing" class="inline-flex items-center gap-1"><AudioLines />{{ player.localSound.value ? '本机语音' : '静音预览' }}</span>
        <span v-else>{{ soundSupported ? '本机音色' : '浏览器不支持语音' }}</span>
      </div>
      <p v-if="soundError" role="status" class="notice">{{ soundError }}</p>
    </div>
    <footer>
      <span class="truncate" :title="motion ? '上身轨迹按片段估时播放，实际动作以机器人为准' : ''">
        {{ motion ? `动作示意 · ${formatGestureName(motion)}${sampled ? ' · 轨迹采样' : ''}` : 'A3 Ultra · T3.0' }}
      </span>
      <span class="shrink-0">不发送机器人指令</span>
    </footer>
  </div>
</template>

<style scoped>
.robot-stage {
  position: relative; isolation: isolate; display: grid; flex: 1; min-height: 0; min-width: 0; overflow: hidden;
  grid-template-columns: 49% minmax(0, 1fr); grid-template-rows: 30px minmax(0, 1fr) 28px;
  border: 1px solid #ffffff1f; color: #f6fafa; border-radius: 10px; container-type: inline-size;
  background: radial-gradient(ellipse 48% 110% at 24% 36%, #30586599, transparent), linear-gradient(120deg, #142f39, #10232d 70%);
}
.expanded { height: clamp(370px, 54dvh, 620px); border-radius: 16px; grid-template-rows: 46px minmax(0, 1fr) 44px; }
header, footer {
  grid-column: 1 / -1; z-index: 1; display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 0 14px; font-size: 11px; color: #c4d5dc; pointer-events: none;
}
.stage-label { display: flex; align-items: center; gap: 6px; flex-shrink: 0; color: #9af1d7; }
.stage-label i { width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.robot-view { position: relative; min-width: 0; min-height: 0; }
.robot-view:not(.upper-body)::before {
  content: ''; position: absolute; bottom: 0; width: 58%; left: 21%; height: 11%; border-radius: 50%;
  background: radial-gradient(ellipse, #041522a8 13%, #43839147 57%, #5bc9bd12 72%);
  border: 1px solid #85dbcf4d; box-shadow: 0 0 0 5px #81d4ce08;
}
canvas { position: absolute; width: 100%; height: 100%; inset: 0; touch-action: none; cursor: grab; }
canvas:active { cursor: grabbing; }
.view-tools { display: grid; gap: 5px; position: absolute; left: 9px; top: 50%; transform: translateY(-50%); }
button { display: inline-flex; align-items: center; justify-content: center; gap: 5px; padding: 5px; border: 1px solid #bad9e133;
  background: #10232d8a; color: #cce4ea; font-size: 11px; border-radius: 6px; }
button:hover, button[aria-pressed=true] { background: #265650; color: #abfce6; }
button:disabled { opacity: .5; }
svg { width: 14px; height: 14px; flex-shrink: 0; }
.screen-column { min-height: 0; display: flex; flex-direction: column; align-items: flex-start; justify-content: center; gap: 6px; padding-right: 7%; overflow-y: auto; }
.screen-title, .sample-tools { display: flex; align-items: center; gap: 8px; color: #a5bfc9; font-size: 11px; flex-shrink: 0; }
.screen-title strong { font-weight: 600; color: #f7fafb; font-size: 13px; }
.sample-tools button { padding: 4px 8px; color: #9de9ff; }
video { width: auto; max-width: 100%; height: 53%; min-height: 0; border-radius: 8px; border: 1px solid #7fa6b33d; background: black; object-fit: contain; }
.stage-script, .notice { flex-shrink: 0; max-height: 3.1em; overflow-y: auto; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
.notice { color: #ffdd9f; font-size: 11px; }
.stage-symbol svg { width: 32px; height: 32px; color: #8ae0c6; }
.loading, .no-model { position: absolute; inset: 0; display: grid; place-content: center; justify-items: center; gap: 8px; font-size: 11px; color: #bed3da; }
.no-model svg { width: 46px; height: 46px; }
@container (min-width: 640px) {
  .expanded .screen-column { gap: 11px; padding-right: 10%; }
  .expanded .screen-title strong { font-size: 17px; }
  .expanded .stage-script { font-size: 16px; max-height: 4.55em; }
  header, footer { padding-inline: 20px; font-size: 13px; }
  button { padding: 8px; }
  .sample-tools button { padding: 6px 10px; font-size: 13px; }
}
@container (max-width: 420px) {
  .screen-title span, .sample-tools > span:not(:only-child) { display: none; }
  header, footer { font-size: 10px; padding: 0 8px; }
  .stage-script, .screen-title strong { font-size: 12px; }
  .view-tools { left: 4px; }
  .screen-column { gap: 5px; }
}
</style>
