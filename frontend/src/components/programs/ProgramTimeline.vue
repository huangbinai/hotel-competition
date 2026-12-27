<script setup lang="ts">
import { ArrowLeft, ArrowRight, Copy, GripVertical, Link2, LockKeyhole, Maximize, Minus, PauseCircle, Plus, Trash2 } from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { ProgramItem } from '@/services/api'
import { stepMeta } from './steps'
import {
  clipsFor, delayKey, layoutTracks, moveClip, screenLength, stepNumber, timecode, trackStart,
  tracks, triggerFor, triggerText, trimScreen, waitWidth, type Clip, type Track
} from './tracks'

const props = defineProps<{
  items: ProgramItem[]; index: number; track: Track; seconds: number; playing: boolean; disabled: boolean
}>()
const emit = defineEmits<{
  seek: [i: number, seconds: number, track?: Track]
  retime: [i: number, clip: Clip, start: number]
  resize: [i: number, patch: Partial<ProgramItem>]
  reorder: [from: number, to: number]
  copy: []
  remove: []
}>()
const viewport = ref<HTMLElement>()
const strip = ref<HTMLElement>()
const size = ref(900)
const zoom = ref<number | 'fit'>()
const total = computed(() => props.items.reduce((sum, item) => sum + (item.estimated_sec || 0), 0))
const fit = computed(() => {
  const room = size.value - props.items.filter(s => s.type === 'wait').length * waitWidth - 4
  return Math.max(0.1, Math.min(140, room / (total.value || 1)))
})
const scale = computed(() => zoom.value === 'fit' ? fit.value : zoom.value ?? Math.max(18, fit.value))
const cues = computed(() => layoutTracks(props.items, scale.value))
const width = computed(() => {
  const last = cues.value[cues.value.length - 1]
  return last.x + last.width
})
const selected = computed(() => cues.value[props.index] || cues.value[0])
const playhead = computed(() => {
  const c = selected.value
  return c.x + (c.wait ? c.width / 2 : Math.min(1, props.seconds / c.length) * c.width)
})
const marks = computed(() => {
  const spacing = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1200].find(n => n * scale.value >= 66 && total.value / n <= 800) || 1200
  const ticks: { x: number; label: string }[] = []
  for (const cue of cues.value) {
    if (cue.wait) continue
    for (let t = Math.ceil((cue.start - 1e-6) / spacing) * spacing; t < cue.start + cue.length - 1e-6; t += spacing) {
      ticks.push({ x: cue.x + (t - cue.start) * cue.width / cue.length, label: timecode(t, spacing < 1) })
    }
  }
  return ticks
})

function reveal() {
  const el = viewport.value
  if (!el || !el.clientWidth) return
  const x = playhead.value
  if (x < el.scrollLeft + 1 || x > el.scrollLeft + el.clientWidth - 12) {
    el.scrollLeft = Math.max(0, x - el.clientWidth * (props.playing ? 0.15 : 0.35))
  }
}
function changeZoom(value: number | 'fit') {
  zoom.value = value === 'fit' ? value : Math.min(160, Math.max(0.1, value))
  void nextTick(reveal)
}
let observer: ResizeObserver | undefined
onMounted(() => {
  if (typeof ResizeObserver !== 'undefined' && viewport.value) {
    observer = new ResizeObserver(([e]) => { size.value = e.contentRect.width })
    observer.observe(viewport.value)
  }
  reveal()
})
onBeforeUnmount(() => observer?.disconnect())
watch([playhead, size, () => props.index], () => { if (!pointer.value) reveal() }, { flush: 'post' })

const from = ref<number>()
const over = ref<number>()
function resetDrag() { from.value = over.value = undefined }
function reorder(to: number) {
  if (from.value !== undefined && !props.disabled) {
    if (from.value === to) emit('seek', to, 0)
    else emit('reorder', from.value, to)
  }
  resetDrag()
}
function nativeDrag(e: DragEvent, i: number) {
  if (props.disabled || pointer.value) { e.preventDefault(); return }
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', String(i))
  }
  from.value = i
}
type Edge = 'left' | 'right'
type Drag = {
  id: number; x: number; kind: 'scrub' | 'clip' | 'cue' | Edge
  i: number; clip?: Clip; moved: boolean; patch?: Partial<ProgramItem>
}
const pointer = ref<Drag>()
const edges: Edge[] = ['left', 'right']
// Keep the ruler and neighbouring cue positions fixed until the pointer is
// released. Linked clips still move together during the drag.
const visibleCues = computed(() => {
  const d = pointer.value
  if (!d?.patch) return cues.value
  const result = [...cues.value]
  const c = result[d.i]
  const item = { ...c.item, ...d.patch }
  result[d.i] = { ...c, item, clips: clipsFor(item, c.length) }
  return result
})
const hint = computed(() => {
  const d = pointer.value
  if (d?.patch && d.clip) {
    const item = visibleCues.value[d.i].item
    if (d.kind === 'left' || d.kind === 'right') return `定时结束 · 显示 ${item.duration_sec} 秒`
    if (d.clip.transition) return `头屏显示 ${item.expression_delay_sec} 秒后切换表情`
    const key = d.clip.track
    return triggerFor(item, key) === 'time' ? `片段起点 +${(item[delayKey(key)] || 0).toFixed(1)} 秒` : triggerText(item, key)
  }
  if (selected.value.wait) return '人工确认后继续，不计入时长'
  if (selected.value.item.type === 'countdown_photo') return '合影三轨联动，倒计时自动对齐'
  if (triggerFor(selected.value.item, props.track) !== 'time') return '已关联 · 横拖调整触发后的延迟'
  return '横拖移位 · 拖表情两端调时长 · 拖标题换序'
})
function localX(clientX: number) { return clientX - (strip.value?.getBoundingClientRect().left || 0) }
function locate(x: number) {
  return cues.value.find(c => x < c.x + c.width) || cues.value[cues.value.length - 1]
}
function grab(e: PointerEvent, kind: Drag['kind'], i = 0, clip?: Clip) {
  if (e.button !== 0 || pointer.value || props.disabled) return
  const el = e.currentTarget as HTMLElement
  el.setPointerCapture?.(e.pointerId)
  pointer.value = { id: e.pointerId, x: localX(e.clientX), kind, i, clip, moved: false }
  if (kind === 'cue') from.value = over.value = i
  if (kind === 'scrub') move(e)
  else emit('seek', i, clip?.start || 0, clip?.track)
}
function move(e: PointerEvent) {
  const drag = pointer.value
  if (!drag || drag.id !== e.pointerId || !viewport.value) return
  const rect = viewport.value.getBoundingClientRect()
  if (e.clientX < rect.left + 12) viewport.value.scrollLeft -= 12
  if (e.clientX > rect.right - 12) viewport.value.scrollLeft += 12
  const x = localX(e.clientX)
  const cue = locate(x)
  if (drag.kind === 'scrub') {
    const fraction = Math.min(1, Math.max(0, (x - cue.x) / cue.width))
    emit('seek', cue.i, cue.length * fraction)
  } else if (drag.kind === 'cue') over.value = cue.i
  else if (drag.clip && (Math.abs(x - drag.x) >= 3 || drag.moved)) {
    const clip = drag.clip
    const original = cues.value[drag.i]
    if (original.item.type === 'countdown_photo') return
    const delta = (x - drag.x) * original.length / original.width
    drag.patch = drag.kind === 'clip' ? moveClip(original.item, clip, clip.start + delta) : trimScreen(original.item, drag.kind, delta)
    drag.moved = true
  }
}
function drop(e: PointerEvent, cancelled = false) {
  const drag = pointer.value
  if (!drag || drag.id !== e.pointerId) return
  pointer.value = undefined
  if (!cancelled && !props.disabled) {
    if (drag.kind === 'cue' && over.value !== undefined) reorder(over.value)
    if (drag.clip && drag.patch) {
      if (drag.kind === 'clip') {
        const item = { ...props.items[drag.i], ...drag.patch }
        const start = trackStart(item, drag.clip.track) + (drag.clip.transition ? item.expression_delay_sec || 0 : 0)
        if (start !== drag.clip.start) emit('retime', drag.i, drag.clip, start)
      } else if (drag.patch.duration_sec != null) emit('resize', drag.i, drag.patch)
    }
  }
  resetDrag()
}
function dragging(i: number, clip: Clip) {
  const d = pointer.value
  return d?.moved && d.i === i && d.clip?.track === clip.track && (d.kind !== 'clip' || d.clip.transition === clip.transition)
}
function clipStyle(i: number, clip: Clip) {
  const c = cues.value[i]
  return { left: `${clip.start * 100 / c.length}%`, width: `${Math.max(3, clip.length * c.width / c.length - 2)}px` }
}
function edgeStyle(i: number, edge: Edge) {
  const c = visibleCues.value[i]
  const start = trackStart(c.item, 'screen')
  const length = screenLength(c.item, c.length)
  const pixels = length * c.width / c.length
  const x = edge === 'left' ? start : start + length
  // At low zoom leave room to select the clip between the handles.
  return { left: `${x * 100 / c.length}%`, width: `${Math.min(12, pixels / 4)}px`,
    visibility: pixels < 12 && !pointer.value ? 'hidden' as const : 'visible' as const }
}
function trimByKey(i: number, edge: Edge, delta: number) {
  const patch = trimScreen(props.items[i], edge, delta)
  if (patch.duration_sec != null && !props.disabled) emit('resize', i, patch)
}
function clipTitle(item: ProgramItem, p: Clip) {
  const timing = triggerFor(item, p.track) !== 'time' ? `${triggerText(item,p.track)} · 预计起点` : '起点'
  const duration = p.track === 'screen' && item.screen_end === 'timed' ? '显示' : '约'
  return `${p.title} · ${p.detail} · ${timing} ${p.start.toFixed(1)} 秒 · ${duration} ${p.length.toFixed(1)} 秒`
}
function clipDetail(item: ProgramItem, p: Clip) {
  if (p.transition) return '切换表情'
  if (triggerFor(item, p.track) !== 'time') return triggerText(item, p.track)
  if (p.track !== 'screen') return p.detail
  if (item.asset_id && item.expression_id && item.type === 'scene') return '主题头屏'
  return item.screen_end === 'timed' ? '定时结束' : '自动延续'
}
function nudge(dir: number) {
  const c = selected.value
  const target = props.seconds + dir * 0.1
  if (target < 0 && c.i > 0) emit('seek', c.i - 1, cues.value[c.i - 1].length)
  else if (target > c.length && c.i + 1 < cues.value.length) emit('seek', c.i + 1, 0)
  else emit('seek', c.i, Math.min(c.length, Math.max(0, target)))
}
</script>

<template>
  <section class="timeline" aria-label="三轨时间轴" data-testid="program-timeline">
    <div class="timeline-tools">
      <div class="flex items-center gap-0.5">
        <strong class="mr-2 text-xs">时间轴</strong>
        <button title="环节前移" aria-label="上移" :disabled="index === 0" @click="emit('reorder',index,index-1)"><ArrowLeft /></button>
        <button title="环节后移" aria-label="下移" :disabled="index === items.length - 1" @click="emit('reorder',index,index+1)"><ArrowRight /></button>
        <button title="复制环节 (Ctrl+D)" aria-label="复制环节" :disabled="items.length >= 60" @click="emit('copy')"><Copy /></button>
        <button title="删除环节" aria-label="删除环节" :disabled="items.length <= 1" @click="emit('remove')"><Trash2 /></button>
      </div>
      <span class="timeline-hint" role="status">{{ hint }}</span>
      <div class="flex items-center gap-0.5">
        <button title="缩小" aria-label="缩小时间轴" :disabled="scale <= 0.1" @click="changeZoom(scale / 1.4)"><Minus /></button>
        <input aria-label="时间轴缩放" type="range" min="-3.322" max="7.322" step=".02" :value="Math.log2(scale)"
          class="w-20 accent-[#65dbbb]" @input="changeZoom(2 ** Number(($event.target as HTMLInputElement).value))" />
        <button title="放大" aria-label="放大时间轴" :disabled="scale >= 160" @click="changeZoom(scale * 1.4)"><Plus /></button>
        <button title="适配全片" aria-label="适配全片" @click="changeZoom('fit')"><Maximize /></button>
      </div>
    </div>
    <div class="track-grid" @pointermove="move" @pointerup="drop($event)" @pointercancel="drop($event,true)" @lostpointercapture="drop($event,true)">
      <div class="track-names">
        <div class="track-corner">环节</div>
        <button v-for="t in tracks" :key="t.key" :data-track="t.key" :aria-label="`选中${t.name}轨`"
          :class="{ active: t.key === track && !selected.wait }" @click="emit('seek',index,seconds,t.key)">
          <component :is="t.icon" />{{ t.name }}
        </button>
      </div>
      <div ref="viewport" class="track-scroll">
        <div ref="strip" class="track-strip" :style="{width: `${width}px`}">
          <div role="slider" tabindex="0" class="time-ruler" aria-label="预览时间" :aria-valuemax="total" aria-valuemin="0"
            :aria-valuenow="Math.min(total,selected.start+seconds)" :aria-valuetext="timecode(selected.start+seconds)"
            :style="{ '--tick': `${Math.max(8,scale / 2)}px` }"
            @keydown.left.prevent="nudge(-1)" @keydown.right.prevent="nudge(1)" @keydown.home.prevent="emit('seek',0,0)"
            @keydown.end.prevent="emit('seek',items.length-1,cues[items.length-1].length)" @pointerdown.prevent="grab($event,'scrub')">
            <span v-for="m in marks" :key="m.x" :style="{left:`${m.x}px`}">{{ m.label }}</span>
          </div>
          <ol aria-label="演出顺序" class="flex">
            <li v-for="c in visibleCues" :key="c.i" :style="{width: `${c.width}px`}" draggable="true"
              :class="{ current: index === c.i, 'drop-target': over === c.i, lifting: pointer?.moved && pointer.i === c.i }"
              @dragstart="nativeDrag($event,c.i)" @dragend="resetDrag" @dragover.prevent="over = c.i" @drop.prevent="reorder(c.i)">
              <button class="cue-name" :title="`${stepNumber(c.i)} · ${c.item.label} · ${c.wait ? '人工确认' : timecode(c.length)}`"
                :aria-current="c.i === index ? 'step' : undefined" :aria-label="`环节 ${c.i+1} ${c.item.label || ''}`"
                @pointerdown.prevent="grab($event,'cue',c.i)" @click="!$event.detail && emit('seek',c.i,0)">
                <GripVertical v-if="c.width > 65" /><b>{{ stepNumber(c.i) }}</b>
                <span>{{ c.item.label || stepMeta(c.item.type).name }}</span>
              </button>
              <button v-if="c.wait" class="wait-marker" :title="c.item.label" :aria-label="c.item.label" @click="emit('seek',c.i,0)">
                <PauseCircle />确认
              </button>
              <template v-else>
                <div v-for="t in tracks" :key="t.key" :data-track="t.key" class="track-lane">
                  <button v-if="!c.clips.some(p => p.track === t.key) && c.item.type !== 'countdown_photo'"
                    class="empty-slot" :aria-label="`第 ${c.i+1} 环节添加${t.name}`" :title="`在本环节添加${t.name}`"
                    @click="emit('seek',c.i,0,t.key)"><Plus /></button>
                  <button v-for="(p,k) in c.clips.filter(p => p.track === t.key)" :key="k"
                    class="track-clip" :class="{ chosen: index === c.i && track === t.key, dragging: dragging(c.i,p), linked: c.item.type === 'countdown_photo' }"
                    :style="clipStyle(c.i,p)" :title="clipTitle(c.item,p)"
                    :aria-label="`第 ${c.i+1} 环节${t.name} · ${p.title}`" :aria-pressed="index === c.i && track === t.key"
                    @pointerdown.prevent="grab($event,'clip',c.i,p)" @click="!$event.detail && emit('seek',c.i,p.start,t.key)">
                    <span><Link2 v-if="triggerFor(c.item,t.key) !== 'time'" />{{ p.title }}</span>
                    <small v-if="c.item.type === 'countdown_photo'">{{ p.detail }} · {{ +p.length.toFixed(1) }}s</small>
                    <small v-else>
                      <LockKeyhole v-if="t.key !== 'screen'" />{{ t.key === 'screen' && c.item.screen_end === 'timed' ? '' : '≈' }}{{ +p.length.toFixed(1) }}s ·
                      {{ clipDetail(c.item,p) }}
                    </small>
                  </button>
                  <template v-if="t.key === 'screen' && c.item.type !== 'countdown_photo' && c.clips.some(p => p.track === 'screen')">
                    <button v-for="edge in edges" :key="edge" type="button" class="clip-trim" :class="edge"
                      :style="edgeStyle(c.i,edge)" :aria-label="`调整第 ${c.i+1} 环节表情${edge === 'left' ? '左' : '右'}边界`"
                      title="拖动调整画面时长，左右键微调 0.1 秒"
                      @pointerdown.prevent="grab($event,edge,c.i,c.clips[0])"
                      @keydown.left.prevent="trimByKey(c.i,edge,-0.1)" @keydown.right.prevent="trimByKey(c.i,edge,0.1)" />
                  </template>
                </div>
              </template>
            </li>
          </ol>
          <div class="playhead" aria-hidden="true" :style="{ transform: `translateX(${Math.max(0,playhead-1)}px)` }"></div>
        </div>
      </div>
    </div>
  </section>
</template>
