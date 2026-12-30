<script setup lang="ts">
import { ArrowLeft, ArrowRight, Copy, GripVertical, Layers3, Link2, LockKeyhole, Magnet, Maximize, Minus, PauseCircle, Plus, Scissors, Trash2, Ungroup } from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { ProgramItem } from '@/services/api'
import { stepMeta, waitRoles } from './steps'
import {
  canLayer, clipsFor, delayKey, groupOf, itemCount, layerAt, layersOf, layoutTracks, moveClip, screenLength, stepNumber, timecode, trackStart,
  tracks, triggerFor, triggerText, trimScreen, waitWidth, type Clip, type Track
} from './tracks'
import { motionSource } from './robotMotion'

const props = defineProps<{
  items: ProgramItem[]; index: number; track: Track; seconds: number; playing: boolean; disabled: boolean
  layer?: number; selectedClip?: boolean; notice?: string; transition?: boolean; canSplit?: boolean
}>()
const emit = defineEmits<{
  seek: [i: number, seconds: number, track?: Track, layer?: number, scrub?: boolean, cut?: boolean]
  retime: [i: number, clip: Clip, start: number]
  resize: [i: number, patch: Partial<ProgramItem>, layer: number]
  reorder: [from: number, to: number]
  copy: [asClip: boolean]
  remove: [asClip: boolean]
  combine: []
  ungroup: []
  split: []
  transfer: [from: number, clip: Clip, to: number, offset: number]
  insert: [i: number, key: Track, at: number]
  palette: [event: DragEvent, i: number, at: number]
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
const scale = computed(() => zoom.value === 'fit' ? fit.value : zoom.value ?? Math.max(36, fit.value))
const cues = computed(() => layoutTracks(props.items, scale.value))
const width = computed(() => {
  const last = cues.value[cues.value.length - 1]
  return last.x + last.width
})
const selected = computed(() => cues.value[props.index] || cues.value[0])
const selectedPart = computed(() => layerAt(selected.value.item, props.layer))
const chosen = (i: number, p: Clip) => i === props.index && p.track === props.track && (p.layer ?? 0) === (props.layer ?? 0) &&
  !!p.transition === !!props.transition
const activeClip = computed(() => selected.value.clips.find(p => chosen(props.index, p)))
const isClip = computed(() => !!props.selectedClip && !!activeClip.value && canLayer(selected.value.item))
const capacity = computed(() => itemCount(props.items) < 60)
const canCombine = computed(() => canLayer(selected.value.item) && canLayer(props.items[props.index - 1]))
const magnet = ref(true)
const menu = ref<{ x: number; y: number }>()
function closeMenu() { menu.value = undefined }
function context(e: MouseEvent, i: number, clip?: Clip) {
  if (props.disabled) return
  emit('seek', i, clip?.start || 0, clip?.track, clip?.layer ?? 0, false, clip?.transition)
  menu.value = { x: Math.max(4, Math.min(e.clientX, window.innerWidth - 186)),
    y: Math.max(4, Math.min(e.clientY, window.innerHeight - 218)) }
}
function escape(e: KeyboardEvent) { if (e.key === 'Escape') closeMenu() }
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
  const el = viewport.value
  const anchor = playhead.value - (el?.scrollLeft || 0)
  zoom.value = value === 'fit' ? value : Math.min(160, Math.max(0.1, value))
  void nextTick(() => {
    if (el) el.scrollLeft = value === 'fit' ? 0 : Math.max(0, playhead.value - anchor)
    reveal()
  })
}
function zoomWheel(e: WheelEvent) {
  if (!e.ctrlKey && !e.metaKey) return
  e.preventDefault()
  changeZoom(scale.value * (e.deltaY < 0 ? 1.2 : 1 / 1.2))
}
let observer: ResizeObserver | undefined
onMounted(() => {
  window.addEventListener('pointerdown', closeMenu)
  window.addEventListener('keydown', escape)
  window.addEventListener('scroll', closeMenu, true)
  if (typeof ResizeObserver !== 'undefined' && viewport.value) {
    observer = new ResizeObserver(([e]) => { size.value = e.contentRect.width })
    observer.observe(viewport.value)
  }
  reveal()
})
onBeforeUnmount(() => {
  observer?.disconnect()
  window.removeEventListener('pointerdown', closeMenu)
  window.removeEventListener('keydown', escape)
  window.removeEventListener('scroll', closeMenu, true)
})
watch([playhead, size, () => props.index], () => { if (!pointer.value) reveal() }, { flush: 'post' })

const from = ref<number>()
const over = ref<number>()
function resetDrag() { from.value = over.value = undefined }
function offsetAt(e: MouseEvent, i: number) {
  const cue = cues.value[i]
  return Math.round(Math.max(0, Math.min(1, (localX(e.clientX) - cue.x) / cue.width)) * cue.length * 10) / 10
}
function dropAsset(e: DragEvent, i: number) {
  if (from.value !== undefined) reorder(i)
  else {
    if (!props.disabled) emit('palette', e, i, offsetAt(e, i))
    resetDrag()
  }
}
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
  destination?: { i: number; at: number; x: number }; snapX?: number; origin: number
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
  const layers = [...layersOf(c.item)]
  const n = d.clip?.layer ?? 0
  layers[n] = { ...layers[n], ...d.patch }
  const item = groupOf(layers, c.item.label)
  result[d.i] = { ...c, item, clips: clipsFor(item, c.length) }
  return result
})
const hint = computed(() => {
  const d = pointer.value
  if (d?.destination) return `移至环节 ${stepNumber(d.destination.i)} · ${timecode(d.destination.at)}`
  if (d?.patch && d.clip) {
    const item = layerAt(visibleCues.value[d.i].item, d.clip.layer)
    if (d.kind === 'left' || d.kind === 'right') return `定时结束 · 显示 ${item.duration_sec} 秒`
    if (d.clip.transition) return `头屏显示 ${item.expression_delay_sec} 秒后切换表情`
    const key = d.clip.track
    return triggerFor(item, key) === 'time' ? `片段起点 +${(item[delayKey(key)] || 0).toFixed(1)} 秒` : triggerText(item, key)
  }
  if (selected.value.wait) return selected.value.item.wait_mode === 'optional'
    ? '普通等待 · 可跳过，不计入时长' : '必需确认 · 不可跳过，不计入时长'
  if (selected.value.item.type === 'countdown_photo') return '合影三轨联动，倒计时自动对齐'
  if (triggerFor(selectedPart.value, props.track) !== 'time') return '已关联 · 横拖调整触发后的延迟'
  return '拖片段移位 · 拖标题换序 · 右键更多'
})
function localX(clientX: number) { return clientX - (strip.value?.getBoundingClientRect().left || 0) }
function locate(x: number) {
  return cues.value.find(c => x < c.x + c.width) || cues.value[cues.value.length - 1]
}
function grab(e: PointerEvent, kind: Drag['kind'], i = 0, clip?: Clip) {
  if (e.button !== 0 || pointer.value || props.disabled) return
  const el = e.currentTarget as HTMLElement
  el.focus({ preventScroll: true })
  el.setPointerCapture?.(e.pointerId)
  pointer.value = { id: e.pointerId, x: localX(e.clientX), kind, i, clip, moved: false, origin: playhead.value }
  if (kind === 'cue') from.value = over.value = i
  if (kind === 'scrub') move(e)
  else emit('seek', i, clip?.start || 0, clip?.track, clip?.layer ?? 0, false, clip?.transition)
}
function snap(drag: Drag, cue: typeof selected.value, at: number, bypass: boolean) {
  drag.snapX = undefined
  if (!magnet.value || bypass) return at
  const px = cue.width / cue.length
  const anchors = [0, (drag.origin - cue.x) / px, ...cue.clips.filter(c =>
    cue.i !== drag.i || c.track !== drag.clip?.track || c.layer !== drag.clip?.layer
  ).flatMap(c => [c.start, c.start + c.length])]
  const closest = anchors.filter(t => t >= 0 && t <= cue.length).sort((a,b) => Math.abs(a-at) - Math.abs(b-at))[0]
  if (Math.abs(closest - at) * px > 5) return at
  drag.snapX = cue.x + closest * px
  return closest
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
    emit('seek', cue.i, cue.length * fraction, undefined, undefined, true)
  } else if (drag.kind === 'cue') over.value = cue.i
  else if (drag.clip && (Math.abs(x - drag.x) >= 3 || drag.moved)) {
    const clip = drag.clip
    const original = cues.value[drag.i]
    if (original.item.type === 'countdown_photo') return
    const delta = (x - drag.x) * original.length / original.width
    const part = layerAt(original.item, clip.layer)
    drag.destination = undefined
    drag.snapX = undefined
    over.value = undefined
    if (drag.kind === 'clip') {
      const startX = original.x + (clip.start + delta) * original.width / original.length
      const target = locate(startX)
      if (!clip.transition && target.i !== original.i) {
        const raw = target.wait ? 0 : (startX - target.x) * target.length / target.width
        const at = target.wait ? 0 : Math.min(600, Math.max(0, +snap(drag, target, raw, e.altKey).toFixed(1)))
        drag.destination = { i: target.i, at, x: target.x + (target.wait ? 0 : at * target.width / target.length) }
        over.value = target.i
        drag.patch = undefined
      } else {
        drag.patch = moveClip(part, clip, snap(drag, original, clip.start + delta, e.altKey))
      }
    } else {
      const at = drag.kind === 'left' ? clip.start : clip.start + screenLength(screenPart(original, clip))
      drag.patch = trimScreen(screenPart(original, clip), drag.kind, snap(drag, original, at + delta, e.altKey) - at)
    }
    drag.moved = true
  }
}
function drop(e: PointerEvent, cancelled = false) {
  const drag = pointer.value
  if (!drag || drag.id !== e.pointerId) return
  pointer.value = undefined
  if (!cancelled && !props.disabled) {
    if (drag.kind === 'cue' && over.value !== undefined) reorder(over.value)
    if (drag.clip && drag.destination) emit('transfer', drag.i, drag.clip, drag.destination.i, drag.destination.at)
    else if (drag.clip && drag.patch) {
      if (drag.kind === 'clip') {
        const item = { ...layerAt(props.items[drag.i], drag.clip.layer), ...drag.patch }
        const start = trackStart(item, drag.clip.track) + (drag.clip.transition ? item.expression_delay_sec || 0 : 0)
        if (start !== drag.clip.start) emit('retime', drag.i, drag.clip, start)
      } else if (drag.patch.duration_sec != null) emit('resize', drag.i, drag.patch, drag.clip.layer ?? 0)
    }
  }
  resetDrag()
}
function dragging(i: number, clip: Clip) {
  const d = pointer.value
  return d?.moved && d.i === i && d.clip?.track === clip.track && d.clip.layer === clip.layer && (d.kind !== 'clip' || d.clip.transition === clip.transition)
}
function clipStyle(i: number, clip: Clip) {
  const c = cues.value[i]
  const destination = dragging(i, clip) && pointer.value?.destination
  return { left: destination ? `${destination.x - c.x}px` : `${clip.start * 100 / c.length}%`, width: `${Math.max(3, clip.length * c.width / c.length - 2)}px` }
}
function screenPart(c: typeof selected.value, clip: Clip) {
  const part = layerAt(c.item, clip.layer)
  const end = c.clips.filter(p => p.track === 'screen' && p.layer === clip.layer).reduce((t,p) => Math.max(t, p.start + p.length), 0)
  return { ...part, estimated_sec: end }
}
function edgeStyle(i: number, edge: Edge, clip: Clip) {
  const c = visibleCues.value[i]
  const start = clip.start
  const length = screenLength(screenPart(c, clip))
  const pixels = length * c.width / c.length
  const x = edge === 'left' ? start : start + length
  // At low zoom leave room to select the clip between the handles.
  return { left: `${x * 100 / c.length}%`, width: `${Math.min(12, pixels / 4)}px`,
    visibility: pixels < 12 && !pointer.value ? 'hidden' as const : 'visible' as const }
}
function trimByKey(i: number, edge: Edge, delta: number, clip: Clip) {
  const patch = trimScreen(screenPart(cues.value[i], clip), edge, delta)
  if (patch.duration_sec != null && !props.disabled) emit('resize', i, patch, clip.layer ?? 0)
}
function clipTitle(item: ProgramItem, p: Clip) {
  const timing = triggerFor(item, p.track) !== 'time' ? `${triggerText(item,p.track)} · 预计起点` : '起点'
  const duration = p.track === 'screen' && item.screen_end === 'timed' ? '显示' : '约'
  return `${p.title} · ${p.detail} · ${timing} ${p.start.toFixed(1)} 秒 · ${duration} ${p.length.toFixed(1)} 秒${p.track === 'motion' ? ` · ${motionSource(item.gesture_id || '')}` : ''}`
}
function clipDetail(item: ProgramItem, p: Clip) {
  if (p.transition) return '切换表情'
  if (triggerFor(item, p.track) !== 'time') return triggerText(item, p.track)
  if (p.track === 'motion') return motionSource(item.gesture_id || '')
  if (p.track !== 'screen') return p.detail
  if (item.asset_id && item.expression_id && item.type === 'scene') return '主题头屏'
  return item.screen_end === 'timed' ? '定时结束' : '自动延续'
}
function nudge(dir: number) {
  const c = selected.value
  const target = props.seconds + dir * 0.1
  if (target < 0 && c.i > 0) emit('seek', c.i - 1, cues.value[c.i - 1].length)
  else if (target > c.length && c.i + 1 < cues.value.length) emit('seek', c.i + 1, 0)
  else emit('seek', c.i, Math.min(c.length, Math.max(0, target)), undefined, undefined, true)
}
</script>

<template>
  <section class="timeline" aria-label="三轨时间轴" data-testid="program-timeline">
    <div class="timeline-tools">
      <div class="flex items-center gap-0.5">
        <strong class="mr-2">时间轴</strong>
        <button title="环节前移" aria-label="上移" :disabled="index === 0" @click="emit('reorder',index,index-1)"><ArrowLeft /></button>
        <button title="环节后移" aria-label="下移" :disabled="index === items.length - 1" @click="emit('reorder',index,index+1)"><ArrowRight /></button>
        <button :title="isClip ? '复制片段 (Ctrl+D)' : '复制环节 (Ctrl+D)'" :aria-label="isClip ? '复制片段' : '复制环节'" :disabled="!capacity" @click="emit('copy',isClip)"><Copy /></button>
        <button class="split-tool" title="选中独立画面，移动播放头后分割 (Ctrl+B)。语音和动作不可剪断。" aria-label="在播放头分割画面" :disabled="!canSplit" @click="emit('split')"><Scissors /></button>
        <button class="tool-label delete-tool" :title="isClip ? '删除片段 (Delete)' : '删除环节 (Delete)'" :aria-label="isClip ? '删除片段' : '删除环节'" @click="emit('remove',isClip)">
          <Trash2 />{{ isClip ? '删除片段' : '删除环节' }}
        </button>
        <button v-if="canCombine" class="tool-label" title="和前一环节从同一时刻开始" @click="emit('combine')"><Layers3 />与前段并行</button>
        <button v-if="selected.item.layers" class="tool-label" title="按添加顺序拆成独立环节，保留片段起点" @click="emit('ungroup')"><Ungroup />拆为顺序</button>
      </div>
      <span class="timeline-hint" role="status">{{ hint }}</span>
      <div class="flex items-center gap-0.5">
        <button :aria-pressed="magnet" aria-label="自动吸附" title="吸附到播放头和片段边界，按住 Alt 临时关闭" @click="magnet = !magnet"><Magnet /></button>
        <button title="缩小" aria-label="缩小时间轴" :disabled="scale <= 0.1" @click="changeZoom(scale / 1.4)"><Minus /></button>
        <input aria-label="时间轴缩放" type="range" min="-3.322" max="7.322" step=".02" :value="Math.log2(scale)"
          class="w-20 accent-nanhu-jade" @input="changeZoom(2 ** Number(($event.target as HTMLInputElement).value))" />
        <button title="放大" aria-label="放大时间轴" :disabled="scale >= 160" @click="changeZoom(scale * 1.4)"><Plus /></button>
        <button title="适配全片" aria-label="适配全片" @click="changeZoom('fit')"><Maximize /></button>
      </div>
    </div>
    <div class="timeline-selection" :class="{ 'has-notice': notice }" aria-live="polite">
      <template v-if="notice">{{ notice }}</template>
      <template v-else>
        <b>{{ stepNumber(index) }}</b>
        <span :class="selected.wait ? 'whitespace-normal break-words' : 'truncate'">{{ isClip ? activeClip?.title : selected.item.label || stepMeta(selected.item.type).name }}</span>
        <span v-if="selected.item.layers" class="shrink-0 font-medium text-nanhu-jade">{{ selected.item.layers.length }} 段并行</span>
        <span v-if="!selected.wait" class="shrink-0 font-mono text-[#526e68]">{{ timecode(selected.start + (isClip ? activeClip?.start || 0 : 0)) }} – {{ timecode(selected.start + (isClip ? (activeClip?.start || 0) + (activeClip?.length || 0) : selected.length)) }}</span>
        <button v-if="isClip" class="ml-auto shrink-0" title="选中本环节的所有片段" @click="emit('seek',index,seconds)">选整个环节</button>
      </template>
    </div>
    <div class="track-grid" @pointermove="move" @pointerup="drop($event)" @pointercancel="drop($event,true)" @lostpointercapture="drop($event,true)">
      <div class="track-names">
        <div class="track-corner">环节</div>
        <button v-for="t in tracks" :key="t.key" :data-track="t.key" :aria-label="`选中${t.name}轨`"
          :class="{ active: t.key === track && isClip }" @click="emit('seek',index,seconds,t.key)">
          <component :is="t.icon" />{{ t.name }}
        </button>
      </div>
      <div ref="viewport" class="track-scroll" @wheel="zoomWheel" @dragleave.self="over = undefined">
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
              :class="{ current: index === c.i, 'whole-cue': index === c.i && !isClip, 'drop-target': over === c.i, lifting: pointer?.moved && pointer.i === c.i }"
              @dragstart="nativeDrag($event,c.i)" @dragend="resetDrag" @dragover.prevent="over = c.i" @drop.prevent="dropAsset($event,c.i)">
              <button class="cue-name" :title="`${stepNumber(c.i)} · ${c.item.label} · ${c.wait ? '人工确认' : timecode(c.length)}`"
                :aria-current="c.i === index ? 'step' : undefined" :aria-label="`环节 ${c.i+1} ${c.item.label || ''}`"
                @pointerdown.prevent="grab($event,'cue',c.i)" @click="!$event.detail && emit('seek',c.i,0)" @contextmenu.prevent="context($event,c.i)">
                <span class="cue-caption">
                  <GripVertical v-if="c.width > 90" /><b>{{ stepNumber(c.i) }}</b>
                  <Layers3 v-if="c.item.layers && c.width > 60" />
                  <span>{{ c.item.label || stepMeta(c.item.type).name }}</span>
                </span>
              </button>
              <button v-if="c.wait" class="wait-marker" :title="c.item.label"
                :aria-label="`${waitRoles[c.item.wait_role || 'stage']} · ${c.item.wait_mode === 'optional' ? '可跳过' : '必需确认'} · ${c.item.label}`"
                @click="emit('seek',c.i,0)">
                <PauseCircle /><span>{{ waitRoles[c.item.wait_role || 'stage'] }}</span>{{ c.item.wait_mode === 'optional' ? '可跳过' : '必确认' }}
              </button>
              <template v-else>
                <div v-for="t in tracks" :key="t.key" :data-track="t.key" class="track-lane"
                  @pointerdown.self.prevent="grab($event, 'scrub')" @dblclick.self="canLayer(c.item) && emit('insert',c.i,t.key,offsetAt($event,c.i))">
                  <button v-if="!c.clips.some(p => p.track === t.key) && c.item.type !== 'countdown_photo'"
                    class="empty-slot" :aria-label="`第 ${c.i+1} 环节添加${t.name}`" :title="`在本环节添加${t.name}`"
                    :disabled="!capacity" @click="emit('insert',c.i,t.key,c.i === index ? seconds : 0)"><Plus /></button>
                  <button v-for="(p,k) in c.clips.filter(p => p.track === t.key)" :key="k"
                    class="track-clip" :class="{ chosen: isClip && chosen(c.i,p), dragging: dragging(c.i,p), linked: c.item.type === 'countdown_photo', compact: p.length*c.width/c.length < 48 }"
                    :style="clipStyle(c.i,p)" :title="clipTitle(layerAt(c.item,p.layer),p)"
                    :aria-label="`第 ${c.i+1} 环节${t.name} · ${p.title}`" :aria-pressed="isClip && chosen(c.i,p)"
                    @pointerdown.prevent="grab($event,'clip',c.i,p)" @click="!$event.detail && emit('seek',c.i,p.start,t.key,p.layer ?? 0,false,p.transition)" @contextmenu.prevent="context($event,c.i,p)">
                    <span><Link2 v-if="triggerFor(layerAt(c.item,p.layer),t.key) !== 'time'" />{{ p.title }}</span>
                    <small v-if="c.item.type === 'countdown_photo'">{{ p.detail }} · {{ +p.length.toFixed(1) }}s</small>
                    <small v-else>
                      <LockKeyhole v-if="t.key !== 'screen'" />{{ t.key === 'screen' && layerAt(c.item,p.layer).screen_end === 'timed' ? '' : '≈' }}{{ +p.length.toFixed(1) }}s ·
                      {{ clipDetail(layerAt(c.item,p.layer),p) }}
                    </small>
                  </button>
                  <template v-if="t.key === 'screen' && canLayer(c.item)">
                    <template v-for="p in c.clips.filter(v => v.track === 'screen' && !v.transition)" :key="p.layer ?? 0">
                      <button v-for="edge in edges" :key="edge" type="button" class="clip-trim" :class="edge"
                        :style="edgeStyle(c.i,edge,p)" :aria-label="`调整第 ${c.i+1} 环节表情${edge === 'left' ? '左' : '右'}边界`"
                        title="拖动调整画面时长，左右键微调 0.1 秒"
                        @pointerdown.prevent="grab($event,edge,c.i,p)"
                        @keydown.left.prevent="trimByKey(c.i,edge,-0.1,p)" @keydown.right.prevent="trimByKey(c.i,edge,0.1,p)" />
                    </template>
                  </template>
                </div>
              </template>
            </li>
          </ol>
          <div class="playhead" aria-hidden="true" :style="{ transform: `translateX(${Math.max(0,playhead-1)}px)` }"></div>
          <div v-if="pointer?.snapX != null" class="snap-guide" :style="{ left: `${pointer.snapX}px` }"></div>
        </div>
      </div>
    </div>
    <div v-if="menu" class="timeline-menu" role="menu" :style="{ left: `${menu.x}px`, top: `${menu.y}px` }" @pointerdown.stop @click="closeMenu">
      <button v-if="isClip" :disabled="!capacity" role="menuitem" @click="emit('copy',true)">复制片段</button>
      <button v-if="isClip" class="delete-tool" role="menuitem" @click="emit('remove',true)">删除片段</button>
      <button v-if="canCombine" role="menuitem" @click="emit('combine')">与前段并行</button>
      <button v-if="selected.item.layers" role="menuitem" @click="emit('ungroup')">拆为顺序环节</button>
      <button :disabled="!capacity" role="menuitem" @click="emit('copy',false)">复制整个环节</button>
      <button role="menuitem" class="delete-tool" @click="emit('remove',false)">删除整个环节</button>
    </div>
  </section>
</template>
