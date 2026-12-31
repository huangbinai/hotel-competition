<script setup lang="ts">
import { AudioLines, Copy, Hand, LockKeyhole, Magnet, Maximize, Minus, PauseCircle, Plus, Scissors, Smile, Trash2 } from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { motionSource } from './robotMotion'
import { waitRoles } from './steps'
import {
  clampClipStart, clipTitle, isSyncWork, minScreenDuration, round1, safePausePosition,
  totalDuration, type StudioClip, type StudioPause, type StudioTrack
} from './studioModel'
import { timecode } from './tracks'

const props = defineProps<{
  clips: StudioClip[]
  pauses: StudioPause[]
  playheadSec: number
  selectedId: string | null
  selectedKind: 'clip' | 'pause' | null
  playing: boolean
  disabled: boolean
  canSplit: boolean
  capacityFull: boolean
  notice?: string
}>()

const emit = defineEmits<{
  seek: [seconds: number]
  selectClip: [id: string, track?: StudioTrack]
  selectPause: [id: string]
  moveClip: [id: string, start: number]
  resizeScreen: [id: string, start: number, duration: number]
  movePause: [id: string, at: number]
  copy: []
  split: []
  remove: []
  addPause: []
  quickAdd: [track: StudioTrack, at: number]
  dropAsset: [event: DragEvent, track: StudioTrack, at: number]
}>()

const lanes = [
  { key: 'screen' as const, name: '画面', icon: Smile },
  { key: 'speech' as const, name: '语音', icon: AudioLines },
  { key: 'motion' as const, name: '动作', icon: Hand }
]

const viewport = ref<HTMLElement>()
const strip = ref<HTMLElement>()
const size = ref(900)
const zoom = ref<number | 'fit'>()
const magnet = ref(true)
const menu = ref<{ x: number; y: number }>()
const dropLane = ref<StudioTrack | null>(null)

const contentDuration = computed(() => totalDuration(props.clips, props.pauses))
const spanSec = computed(() => Math.max(15, contentDuration.value + 5))
const fit = computed(() => Math.max(2, Math.min(120, (size.value - 24) / (spanSec.value || 15))))
const scale = computed(() => zoom.value === 'fit' ? fit.value : zoom.value ?? Math.max(24, Math.min(56, fit.value)))
const stripWidth = computed(() => Math.max(size.value, Math.ceil(spanSec.value * scale.value)))
const playheadX = computed(() => Math.max(0, props.playheadSec * scale.value))

const marks = computed(() => {
  const spacing = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300].find(n => n * scale.value >= 64 && spanSec.value / n <= 500) || 300
  const ticks: { x: number; label: string }[] = []
  for (let t = 0; t <= spanSec.value; t += spacing) {
    ticks.push({ x: t * scale.value, label: timecode(t, spacing < 1) })
  }
  return ticks
})

function reveal() {
  const el = viewport.value
  if (!el || !el.clientWidth) return
  if (playheadX.value < el.scrollLeft + 2 || playheadX.value > el.scrollLeft + el.clientWidth - 16) {
    el.scrollLeft = Math.max(0, playheadX.value - el.clientWidth * (props.playing ? 0.15 : 0.35))
  }
}

function changeZoom(value: number | 'fit') {
  const el = viewport.value
  const anchor = playheadX.value - (el?.scrollLeft || 0)
  zoom.value = value === 'fit' ? value : Math.min(160, Math.max(2, value))
  void nextTick(() => {
    if (el) el.scrollLeft = value === 'fit' ? 0 : Math.max(0, playheadX.value - anchor)
    reveal()
  })
}

function zoomWheel(e: WheelEvent) {
  if (!e.ctrlKey && !e.metaKey) return
  e.preventDefault()
  changeZoom(scale.value * (e.deltaY < 0 ? 1.2 : 1 / 1.2))
}

function closeMenu() { menu.value = undefined }
function openMenu(e: MouseEvent, id: string, kind: 'clip' | 'pause') {
  if (props.disabled) return
  if (kind === 'clip') emit('selectClip', id)
  else emit('selectPause', id)
  menu.value = {
    x: Math.max(4, Math.min(e.clientX, window.innerWidth - 176)),
    y: Math.max(4, Math.min(e.clientY, window.innerHeight - 156))
  }
}
function onEscape(e: KeyboardEvent) { if (e.key === 'Escape') closeMenu() }

type DragKind = 'scrub' | 'clip' | 'left' | 'right' | 'pause'
type DragState = {
  id: number
  kind: DragKind
  startX: number
  targetId?: string
  origStart: number
  origDur: number
  curStart: number
  curDur: number
  snapX?: number
  moved: boolean
}
const drag = ref<DragState>()

function localX(clientX: number) {
  return clientX - (strip.value?.getBoundingClientRect().left || 0)
}

function snapTime(desired: number, ignoreId: string | undefined, bypass: boolean): { t: number; snapX?: number } {
  if (!magnet.value || bypass) return { t: round1(desired) }
  const anchors = [0, props.playheadSec, ...props.pauses.filter(p => p.id !== ignoreId).map(p => p.at)]
  for (const c of props.clips) {
    if (c.id === ignoreId) continue
    anchors.push(c.start, round1(c.start + c.duration))
  }
  let best = desired
  let bestDist = Infinity
  for (const a of anchors) {
    const d = Math.abs(a - desired)
    if (d < bestDist) { bestDist = d; best = a }
  }
  if (bestDist * scale.value <= 7) return { t: round1(best), snapX: best * scale.value }
  return { t: round1(desired) }
}

function startGrab(e: PointerEvent, kind: DragKind, targetId?: string) {
  if (e.button !== 0 || drag.value || props.disabled) return
  const el = e.currentTarget as HTMLElement
  el.setPointerCapture?.(e.pointerId)
  const clip = kind !== 'pause' && targetId ? props.clips.find(c => c.id === targetId) : undefined
  const pause = kind === 'pause' && targetId ? props.pauses.find(p => p.id === targetId) : undefined
  const x = localX(e.clientX)
  drag.value = {
    id: e.pointerId,
    kind,
    startX: x,
    targetId,
    origStart: clip ? clip.start : pause ? pause.at : props.playheadSec,
    origDur: clip?.duration || 0,
    curStart: clip ? clip.start : pause ? pause.at : props.playheadSec,
    curDur: clip?.duration || 0,
    moved: false
  }
  if (kind === 'scrub') {
    emit('seek', round1(Math.max(0, x / scale.value)))
  } else if (kind === 'pause' && pause) {
    emit('selectPause', pause.id)
    emit('seek', pause.at)
  } else if (clip) {
    emit('selectClip', clip.id, clip.track)
  }
}

function onMove(e: PointerEvent) {
  const d = drag.value
  if (!d || d.id !== e.pointerId || !viewport.value) return
  const rect = viewport.value.getBoundingClientRect()
  if (e.clientX < rect.left + 12) viewport.value.scrollLeft -= 14
  if (e.clientX > rect.right - 12) viewport.value.scrollLeft += 14
  const x = localX(e.clientX)
  const dt = (x - d.startX) / scale.value
  if (d.kind === 'scrub') {
    const raw = Math.max(0, x / scale.value)
    const snapped = snapTime(raw, undefined, e.altKey)
    d.snapX = snapped.snapX
    emit('seek', round1(Math.max(0, snapped.t)))
    return
  }
  if (!d.moved && Math.abs(x - d.startX) < 3) return
  d.moved = true

  if (d.kind === 'pause' && d.targetId) {
    const raw = Math.max(0, d.origStart + dt)
    const snapped = snapTime(raw, d.targetId, e.altKey)
    d.snapX = snapped.snapX
    d.curStart = safePausePosition(props.clips, snapped.t)
    return
  }

  const clip = d.targetId ? props.clips.find(c => c.id === d.targetId) : undefined
  if (!clip) return

  if (d.kind === 'clip') {
    const snapped = snapTime(Math.max(0, d.origStart + dt), clip.id, e.altKey)
    d.snapX = snapped.snapX
    d.curStart = clampClipStart(props.clips, props.pauses, clip, snapped.t)
  } else if (d.kind === 'left' || d.kind === 'right') {
    const minDur = minScreenDuration(clip.asset_id)
    if (d.kind === 'right') {
      const snapped = snapTime(d.origStart + d.origDur + dt, clip.id, e.altKey)
      d.snapX = snapped.snapX
      let maxEnd = 3599
      for (const other of props.clips) {
        if (other.id === clip.id || other.track !== 'screen') continue
        if (other.start >= clip.start + clip.duration - 1e-4) maxEnd = Math.min(maxEnd, other.start)
      }
      const nextEnd = Math.max(clip.start + minDur, Math.min(maxEnd, snapped.t))
      d.curStart = clip.start
      d.curDur = round1(nextEnd - clip.start)
    } else {
      const end = clip.start + clip.duration
      const snapped = snapTime(Math.max(0, d.origStart + dt), clip.id, e.altKey)
      d.snapX = snapped.snapX
      let minStart = 0
      for (const other of props.clips) {
        if (other.id === clip.id || other.track !== 'screen') continue
        const oEnd = other.start + other.duration
        if (oEnd <= clip.start + 1e-4) minStart = Math.max(minStart, oEnd)
      }
      const nextStart = Math.max(minStart, Math.min(end - minDur, snapped.t))
      d.curStart = round1(nextStart)
      d.curDur = round1(end - nextStart)
    }
  }
}

function onDropPointer(e: PointerEvent, cancelled = false) {
  const d = drag.value
  if (!d || d.id !== e.pointerId) return
  drag.value = undefined
  if (cancelled || props.disabled || !d.moved || !d.targetId) return
  if (d.kind === 'pause') {
    if (Math.abs(d.curStart - d.origStart) > 0.01) emit('movePause', d.targetId, d.curStart)
  } else if (d.kind === 'clip') {
    if (Math.abs(d.curStart - d.origStart) > 0.01) emit('moveClip', d.targetId, d.curStart)
  } else if (d.kind === 'left' || d.kind === 'right') {
    if (Math.abs(d.curStart - d.origStart) > 0.01 || Math.abs(d.curDur - d.origDur) > 0.01) {
      emit('resizeScreen', d.targetId, d.curStart, d.curDur)
    }
  }
}

function clipStyle(c: StudioClip) {
  const active = drag.value?.moved && drag.value.targetId === c.id && drag.value.kind !== 'pause'
  const start = active ? drag.value!.curStart : c.start
  const dur = active && (drag.value!.kind === 'left' || drag.value!.kind === 'right') ? drag.value!.curDur : c.duration
  return {
    left: `${start * scale.value}px`,
    width: `${Math.max(16, dur * scale.value - 2)}px`
  }
}

function pauseX(p: StudioPause) {
  const active = drag.value?.moved && drag.value.kind === 'pause' && drag.value.targetId === p.id
  return (active ? drag.value!.curStart : p.at) * scale.value
}

function onLaneDrop(e: DragEvent, track: StudioTrack) {
  dropLane.value = null
  if (props.disabled) return
  const at = round1(Math.max(0, localX(e.clientX) / scale.value))
  emit('dropAsset', e, track, at)
}

function nudgePlayhead(dir: number) {
  emit('seek', round1(Math.max(0, props.playheadSec + dir * 0.1)))
}

const activeHint = computed(() => {
  const d = drag.value
  if (d?.moved && d.kind === 'clip') return `起点 ${timecode(d.curStart)}`
  if (d?.moved && (d.kind === 'left' || d.kind === 'right')) return `时长 ${d.curDur.toFixed(1)}s`
  if (d?.moved && d.kind === 'pause') return `暂停于 ${timecode(d.curStart)}`
  return '拖片段自由排布 · 拖边缘改时长 · Alt 关吸附'
})

const selectedSummary = computed(() => {
  if (props.selectedKind === 'pause' && props.selectedId) {
    const p = props.pauses.find(item => item.id === props.selectedId)
    return p ? `暂停标记 · ${waitRoles[p.wait_role]} · ${timecode(p.at)}` : ''
  }
  if (props.selectedKind === 'clip' && props.selectedId) {
    const c = props.clips.find(item => item.id === props.selectedId)
    if (!c) return ''
    return `${c.track === 'screen' ? '画面' : c.track === 'speech' ? '语音' : '动作'} · ${clipTitle(c)} · ${timecode(c.start)} – ${timecode(c.start + c.duration)}`
  }
  return ''
})

let observer: ResizeObserver | undefined
onMounted(() => {
  window.addEventListener('pointerdown', closeMenu)
  window.addEventListener('keydown', onEscape)
  window.addEventListener('scroll', closeMenu, true)
  if (typeof ResizeObserver !== 'undefined' && viewport.value) {
    observer = new ResizeObserver(([e]) => { size.value = Math.max(300, e.contentRect.width) })
    observer.observe(viewport.value)
  }
  reveal()
})
onBeforeUnmount(() => {
  observer?.disconnect()
  window.removeEventListener('pointerdown', closeMenu)
  window.removeEventListener('keydown', onEscape)
  window.removeEventListener('scroll', closeMenu, true)
})
watch(playheadX, () => { if (!drag.value) reveal() })
</script>

<template>
  <section class="timeline" aria-label="三轨自由时间轴" data-testid="program-timeline">
    <div class="timeline-tools">
      <div class="flex items-center gap-0.5">
        <button type="button" :title="selectedKind === 'clip' ? '复制片段 (Ctrl+D)' : '复制'" aria-label="复制片段"
          :disabled="disabled || selectedKind !== 'clip' || capacityFull" @click="emit('copy')"><Copy /></button>
        <button type="button" title="在播放头分割画面 (Ctrl+B)" aria-label="在播放头分割画面"
          :disabled="disabled || !canSplit || capacityFull" @click="emit('split')"><Scissors /></button>
        <button type="button" class="tool-label delete-tool" title="删除选中项 (Delete)" aria-label="删除选中项"
          :disabled="disabled || !selectedId" @click="emit('remove')"><Trash2 />删除</button>
        <span class="mx-1.5 h-4 w-px bg-nanhu-border"></span>
        <button type="button" class="tool-label pause-tool" title="在播放头插入现场确认暂停点" aria-label="插入暂停点"
          :disabled="disabled || capacityFull" @click="emit('addPause')"><PauseCircle />插入暂停点</button>
      </div>
      <span class="timeline-hint" role="status">{{ notice || selectedSummary || activeHint }}</span>
      <div class="flex items-center gap-0.5">
        <button type="button" :aria-pressed="magnet" aria-label="自动吸附" title="吸附到播放头、暂停点与片段边界，按住 Alt 临时关闭"
          @click="magnet = !magnet"><Magnet /></button>
        <button type="button" title="缩小" aria-label="缩小时间轴" :disabled="scale <= 2" @click="changeZoom(scale / 1.4)"><Minus /></button>
        <input aria-label="时间轴缩放" type="range" min="1" max="7.322" step=".02" :value="Math.log2(scale)"
          class="w-20 accent-nanhu-jade" @input="changeZoom(2 ** Number(($event.target as HTMLInputElement).value))" />
        <button type="button" title="放大" aria-label="放大时间轴" :disabled="scale >= 160" @click="changeZoom(scale * 1.4)"><Plus /></button>
        <button type="button" title="适配全片" aria-label="适配全片" @click="changeZoom('fit')"><Maximize /></button>
      </div>
    </div>

    <div class="track-grid" @pointermove="onMove" @pointerup="onDropPointer($event)"
      @pointercancel="onDropPointer($event, true)" @lostpointercapture="onDropPointer($event, true)">
      <div class="track-names">
        <div class="track-corner">轨道</div>
        <div v-for="t in lanes" :key="t.key" :data-track="t.key" class="track-head">
          <span class="flex items-center gap-1.5"><component :is="t.icon" />{{ t.name }}</span>
          <button type="button" class="lane-add" :disabled="disabled || capacityFull" :aria-label="`在${t.name}轨添加`"
            :title="`在播放头添加${t.name}`" @click="emit('quickAdd', t.key, playheadSec)"><Plus /></button>
        </div>
      </div>

      <div ref="viewport" class="track-scroll" @wheel="zoomWheel">
        <div ref="strip" class="track-strip" :style="{ width: `${stripWidth}px` }">
          <div role="slider" tabindex="0" class="time-ruler" aria-label="预览时间" :aria-valuemax="contentDuration"
            aria-valuemin="0" :aria-valuenow="Math.min(contentDuration, playheadSec)" :aria-valuetext="timecode(playheadSec)"
            :style="{ '--tick': `${Math.max(8, scale / 2)}px` }"
            @keydown.left.prevent="nudgePlayhead(-1)" @keydown.right.prevent="nudgePlayhead(1)"
            @keydown.home.prevent="emit('seek', 0)" @keydown.end.prevent="emit('seek', contentDuration)"
            @pointerdown.prevent="startGrab($event, 'scrub')">
            <span v-for="m in marks" :key="m.x" :style="{ left: `${m.x}px` }">{{ m.label }}</span>
          </div>

          <div class="continuous-lanes">
            <div v-for="t in lanes" :key="t.key" :data-track="t.key" class="track-lane"
              :class="{ 'drop-active': dropLane === t.key }"
              @pointerdown.self.prevent="startGrab($event, 'scrub')"
              @dragover.prevent="dropLane = t.key"
              @dragleave.self="dropLane = null"
              @drop.prevent="onLaneDrop($event, t.key)">
              <div v-for="c in clips.filter(item => item.track === t.key)" :key="c.id"
                class="track-clip" role="button" tabindex="0"
                :class="{
                  chosen: selectedKind === 'clip' && selectedId === c.id,
                  dragging: drag?.moved && drag.targetId === c.id,
                  compact: c.duration * scale < 52
                }"
                :style="clipStyle(c)"
                :aria-label="`${t.name} · ${clipTitle(c)}`"
                :aria-pressed="selectedKind === 'clip' && selectedId === c.id"
                :title="`${clipTitle(c)} · ${timecode(c.start)} – ${timecode(c.start + c.duration)}`"
                @pointerdown.prevent="startGrab($event, 'clip', c.id)"
                @contextmenu.prevent="openMenu($event, c.id, 'clip')"
                @keydown.enter.prevent="emit('selectClip', c.id, c.track)">
                <span>{{ clipTitle(c) }}</span>
                <small>
                  <LockKeyhole v-if="c.track !== 'screen'" />{{ c.track === 'screen' && c.screen_end !== 'cue' ? '' : '≈' }}{{ +c.duration.toFixed(1) }}s
                  <template v-if="c.track === 'screen'"> · {{ c.screen_end === 'cue' ? '自动延续' : '定时' }}</template>
                  <template v-else-if="c.track === 'motion'"> · {{ isSyncWork(c) ? '灵创整包' : motionSource(c.gesture_id || '') }}</template>
                </small>
                <template v-if="c.track === 'screen'">
                  <button type="button" class="clip-trim left" aria-label="调整画面左边界" title="拖动调整开始时间"
                    @pointerdown.stop.prevent="startGrab($event, 'left', c.id)" />
                  <button type="button" class="clip-trim right" aria-label="调整画面右边界" title="拖动调整时长"
                    @pointerdown.stop.prevent="startGrab($event, 'right', c.id)" />
                </template>
              </div>
            </div>

            <div v-for="p in pauses" :key="p.id" class="pause-flag"
              :class="{ chosen: selectedKind === 'pause' && selectedId === p.id }"
              :style="{ left: `${pauseX(p)}px` }">
              <button type="button" class="pause-badge" :title="`${waitRoles[p.wait_role]} · ${p.label}（${timecode(p.at)}）`"
                :aria-label="`暂停标记 ${waitRoles[p.wait_role]} ${p.label}`"
                @pointerdown.stop.prevent="startGrab($event, 'pause', p.id)"
                @contextmenu.prevent="openMenu($event, p.id, 'pause')">
                <PauseCircle />{{ waitRoles[p.wait_role] }}
              </button>
            </div>
          </div>

          <div class="playhead" aria-hidden="true" :style="{ transform: `translateX(${Math.max(0, playheadX - 1)}px)` }"></div>
          <div v-if="drag?.snapX != null" class="snap-guide" :style="{ left: `${drag.snapX}px` }"></div>
        </div>
      </div>
    </div>

    <div v-if="menu" class="timeline-menu" role="menu" :style="{ left: `${menu.x}px`, top: `${menu.y}px` }"
      @pointerdown.stop @click="closeMenu">
      <button v-if="selectedKind === 'clip'" :disabled="capacityFull" role="menuitem" @click="emit('copy')">复制片段</button>
      <button v-if="canSplit" :disabled="capacityFull" role="menuitem" @click="emit('split')">在播放头分割</button>
      <button role="menuitem" class="delete-tool" @click="emit('remove')">删除{{ selectedKind === 'pause' ? '暂停点' : '片段' }}</button>
    </div>
  </section>
</template>
