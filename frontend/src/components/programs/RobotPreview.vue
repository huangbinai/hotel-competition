<script setup lang="ts">
import { AudioLines, Check, Focus, Maximize2, Orbit, PauseCircle, RotateCcw, Square, UserRound, Volume2 } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { formatGestureName, HEAD_SCREEN_LABELS } from '@/data/hotelCatalog'
import type { ProgramPlayer } from './useProgramPlayer'
import type { createRobot } from './robotRenderer'
import { stepNumber } from './tracks'
import { motionSource, sampledMotion } from './robotMotion'

const props = withDefaults(defineProps<{ player: ProgramPlayer; validated?: boolean; large?: boolean; expandable?: boolean }>(), { validated: true })
const emit = defineEmits<{ expand: [] }>()
const { index, step, playing, speed, done, waiting, counting, screen, screenAsset, screenSeconds, line, motionProgress,
  listen, listening, sampleText, soundSupported, soundError } = props.player
const canvas = ref<HTMLCanvasElement>()
const stage = ref<HTMLElement>()
const stageWidth = ref(0)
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
const motion = props.player.motionId
const sampled = computed(() => !!sampledMotion(motion.value))
const controller = new AbortController()
let view: Awaited<ReturnType<typeof createRobot>>
let observer: ResizeObserver | undefined
let pointer: { id: number; x: number; from: number } | undefined

function draw() {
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
  // A size container inside the studio fieldset can leave its children with
  // zero-size boxes after the first insert in Chromium. Observe the outer box.
  if (stage.value && typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(([entry]) => {
      stageWidth.value = entry.contentRect.width
      draw()
    })
    observer.observe(stage.value)
  }
  if (!canvas.value || !window.WebGL2RenderingContext) { model.value = 'unavailable'; return }
  try {
    const { createRobot } = await import('./robotRenderer')
    if (!canvas.value || controller.signal.aborted) return
    view = await createRobot(canvas.value, controller.signal)
    if (!view || controller.signal.aborted || !canvas.value) { view?.dispose(); model.value = 'unavailable'; return }
    model.value = 'ready'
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
  <div ref="stage" class="robot-stage" :class="{ expanded: large, narrow: stageWidth <= 420, wide: stageWidth >= 640 }">
    <header>
      <span class="stage-label"><i />{{ large ? '模拟彩排' : '本机预览' }} · {{ done ? '已结束' : waiting ? '等待确认' : playing ? (large ? '彩排中' : '预览中') : '已暂停' }}</span>
      <span v-if="!expandable && player.planLength.value" class="truncate">{{ stepNumber(index) }} / {{ player.planLength.value }} · {{ step.label }}</span>
      <button v-if="expandable && !large" type="button" class="expand-preview-btn" aria-label="放大预览" title="大屏模拟彩排" @click="emit('expand')"><Maximize2 /></button>
    </header>
    <div class="robot-view" :class="{ 'upper-body': close }">
      <canvas v-show="model !== 'unavailable'" ref="canvas" aria-label="A3 Ultra 三维模型，左右拖动旋转" tabindex="0"
        :data-model="model" :data-motion="motion" @pointerdown="startDrag" @pointermove="rotate"
        @lostpointercapture="pointer = undefined" @keydown.left.prevent="angle -= .2" @keydown.right.prevent="angle += .2"
        @dblclick="angle = initialAngle" @webglcontextlost.prevent="model = 'unavailable'" />
      <span v-if="model === 'loading'" class="loading">载入模型…</span>
      <div v-if="model === 'unavailable'" class="no-model"><UserRound />当前浏览器无法显示 3D</div>
      <div v-if="motion && !sampled" class="timing-only">缺少动作轨迹，仅预览时长
        <span v-if="large">{{ formatGestureName(motion) }} · {{ (motionProgress ?? 0) < 0.2 ? '开始' : (motionProgress ?? 0) < 0.8 ? '进行中' : '即将交接' }} {{ Math.round((motionProgress ?? 0) * 100) }}%</span>
        <progress :value="motionProgress ?? 0" max="1" aria-label="动作时间进度" />
      </div>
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
      <span class="truncate" :title="motion ? `${formatGestureName(motion)} · ${motionSource(motion)}` : ''">
        {{ motion ? `${formatGestureName(motion)} · ${sampled ? `动作示意 · ${motionSource(motion)}` : '仅预览时长'}` : 'A3 Ultra · T3.0' }}
      </span>
      <span class="shrink-0">不发送机器人指令</span>
    </footer>
  </div>
</template>

<style scoped>
.robot-stage {
  position: relative; isolation: isolate; display: grid; flex: 1; min-height: 0; min-width: 0; overflow: hidden;
  grid-template-columns: 49% minmax(0, 1fr); grid-template-rows: 30px minmax(0, 1fr) 28px;
  border: 1px solid theme('colors.nanhu.celadon'); color: theme('colors.nanhu.ink'); border-radius: 12px;
  background: radial-gradient(ellipse 60% 95% at 22% 66%, #d4e8e1, transparent),
    linear-gradient(114deg, #eff7f3 12%, #fafcf9 70%, #fbf8f0);
}
.robot-stage::before {
  content: ''; position: absolute; z-index: -1; pointer-events: none;
  left: 0; bottom: 8%; width: 67%; height: 72%; transform: scaleX(-1); opacity: .13;
  background: url('@/assets/nanhu-pagoda.svg') right bottom / 100% auto no-repeat;
}
.expanded { height: clamp(370px, 54dvh, 620px); border-radius: 16px; grid-template-rows: 46px minmax(0, 1fr) 44px; }
header, footer {
  grid-column: 1 / -1; z-index: 1; display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 0 14px; font-size: 11px; color: #49635f; pointer-events: none;
}
.stage-label { display: flex; align-items: center; gap: 7px; flex-shrink: 0; color: theme('colors.nanhu.jade-mid'); font-weight: 600; }
.expand-preview-btn { pointer-events: auto; padding: 3px 5px; border-radius: 6px; border-color: transparent; background: transparent; color: #49635f; }
.expand-preview-btn:enabled:hover { background: #ffffffcc; border-color: #c4dcd4; color: theme('colors.nanhu.jade'); }
.stage-label i { width: 6px; height: 6px; border-radius: 50%; background: theme('colors.nanhu.jade'); box-shadow: 0 0 0 3px #08685c15; }
.robot-view { position: relative; min-width: 0; min-height: 0; }
.robot-view:not(.upper-body)::before {
  content: ''; position: absolute; bottom: 0; width: 58%; left: 21%; height: 11%; border-radius: 50%;
  background: radial-gradient(ellipse, #173f3838 10%, #7eaa9c2b 55%, #f6fbf799 72%);
  border: 1px solid #91b5aa9c; box-shadow: 0 3px 8px #28554c12;
}
canvas { position: absolute; width: 100%; height: 100%; inset: 0; touch-action: none; cursor: grab; }
canvas:active { cursor: grabbing; }
.view-tools { display: grid; gap: 5px; position: absolute; left: 9px; top: 50%; transform: translateY(-50%); }
button { display: inline-flex; align-items: center; justify-content: center; gap: 5px; padding: 5px; border: 1px solid #c4dcd4;
  background: #ffffffdc; color: theme('colors.nanhu.jade'); font-size: 11px; font-weight: 600; border-radius: 8px; }
button:enabled:hover { background: theme('colors.nanhu.mist'); border-color: #86b5a8; }
button[aria-pressed=true], button[aria-pressed=true]:enabled:hover {
  background: theme('colors.nanhu.jade'); color: white; border-color: theme('colors.nanhu.jade');
}
button:disabled { opacity: .5; }
svg { width: 14px; height: 14px; flex-shrink: 0; }
.screen-column { min-height: 0; display: flex; flex-direction: column; align-items: flex-start; justify-content: safe center; gap: 6px; padding-right: 7%; overflow-y: auto; }
.screen-title, .sample-tools { display: flex; align-items: center; gap: 8px; color: #526e68; font-size: 11px; flex-shrink: 0; }
.screen-title strong { font-weight: 600; color: theme('colors.nanhu.jade-deep'); font-size: 13px; }
.screen-title span { color: theme('colors.nanhu.gold-dark'); }
.sample-tools button { padding: 4px 8px; }
video { width: auto; max-width: 100%; height: 53%; min-height: 44px; border-radius: 9px; border: 1px solid #19373024; background: black; object-fit: contain; }
.stage-script, .notice { flex-shrink: 0; max-height: 3.1em; overflow-y: auto; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
.notice { color: theme('colors.nanhu.cinnabar'); font-size: 11px; }
.timing-only { position: absolute; bottom: 1%; left: 5%; right: 5%; padding: 5px 8px; background: #fff9ecf2;
  border: 1px solid #e8d4ab; color: #775019; font-size: 11px; text-align: center; border-radius: 8px; pointer-events: none; }
.timing-only progress { appearance: none; display: block; width: 100%; height: 4px; margin-top: 4px; border: 0; background: #ecddbc; border-radius: 4px; }
.timing-only progress::-webkit-progress-bar { background: #ecddbc; border-radius: 4px; }
.timing-only progress::-webkit-progress-value { background: theme('colors.nanhu.gold-dark'); border-radius: 4px; }
.timing-only progress::-moz-progress-bar { background: theme('colors.nanhu.gold-dark'); border-radius: 4px; }
.stage-symbol svg { width: 32px; height: 32px; color: theme('colors.nanhu.jade'); }
.loading, .no-model { position: absolute; inset: 0; display: grid; place-content: center; justify-items: center; gap: 8px; font-size: 11px; color: #49635f; }
.no-model svg { width: 46px; height: 46px; }
.wide.expanded .screen-column { gap: 11px; padding-right: 10%; }
.wide.expanded .screen-title strong { font-size: 17px; }
.wide.expanded .stage-script { font-size: 16px; max-height: 4.55em; }
.wide header, .wide footer { padding-inline: 20px; font-size: 13px; }
.wide button { padding: 8px; }
.wide .sample-tools button { padding: 6px 10px; font-size: 13px; }
.narrow .screen-title span, .narrow .sample-tools > span:not(:only-child) { display: none; }
.narrow header, .narrow footer { font-size: 10px; padding: 0 8px; }
.narrow .stage-script, .narrow .screen-title strong { font-size: 12px; }
.narrow .view-tools { left: 4px; }
.narrow .screen-column { gap: 5px; }
.narrow:not(.expanded) { grid-template-rows: 25px minmax(0, 1fr) 23px; }
.narrow:not(.expanded) .screen-column { gap: 2px; padding-right: 5%; }
.narrow:not(.expanded) .stage-script { line-height: 1.35; max-height: 2.7em; }
.narrow:not(.expanded) .sample-tools button { padding: 2px 6px; line-height: 14px; }
.narrow:not(.expanded) video { border-radius: 6px; }
@media (max-height: 800px) {
  .robot-stage:not(.expanded) { grid-template-rows: 25px minmax(0, 1fr) 23px; }
  .robot-stage:not(.expanded) .screen-column { gap: 3px; }
}
</style>
