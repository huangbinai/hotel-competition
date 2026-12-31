<script setup lang="ts">
import {
  AlertTriangle,
  Crosshair,
  EyeOff,
  Layers,
  MapPin,
  MapPinPlus,
  Minus,
  Navigation,
  Plus,
  RotateCcw,
  ShieldBan,
  Undo2,
  X
} from 'lucide-vue-next'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import type { DispatchControl } from '@/composables/useDispatchControl'
import {
  api,
  formatApiError,
  type MapCheckResult,
  type MapPoint,
  type MapWaypoint,
  type MapWorkspace
} from '@/services/api'

export type MapMode = 'navigate' | 'waypoint' | 'zone'

const props = defineProps<{
  workspace: MapWorkspace | null
  loading: boolean
  currentMap: boolean
  position: { u: number; v: number; yawDeg: number | null } | null
  busy: boolean
  error: string
  mode: MapMode
  control: DispatchControl
  highlightedPoi?: string
  selectedWaypointId?: string
  pickedCoord?: MapPoint | null
  zoneDrawType: 'wall' | 'forbidden'
  draftZonePoints: MapPoint[]
}>()

const emit = defineEmits<{
  'update:mode': [mode: MapMode]
  retry: []
  'raster-state': [status: 'ready' | 'failed']
  'pick-waypoint-coord': [pt: MapPoint]
  'select-waypoint': [wp: MapWaypoint]
  'add-zone-point': [pt: MapPoint]
  'undo-zone-point': []
  'finish-zone': []
  'cancel-zone': []
}>()

const svgRef = ref<SVGSVGElement | null>(null)
const viewport = reactive({ w: 620, h: 360 })
let observer: ResizeObserver | undefined
watch(svgRef, svg => {
  observer?.disconnect()
  if (!svg || typeof ResizeObserver !== 'function') return
  observer = new ResizeObserver(([entry]) => {
    if (entry.contentRect.width && entry.contentRect.height) {
      viewport.w = entry.contentRect.width
      viewport.h = entry.contentRect.height
    }
  })
  observer.observe(svg)
})
const layersOpen = ref(false)
const showWaypoints = ref(true)
const showZones = ref(true)
const showDisabled = ref(true)

const viewBox = reactive({ x: 0, y: 0, w: 1200, h: 600 })
const dragging = ref(false)
const dragMoved = ref(false)
const dragStart = reactive({ clientX: 0, clientY: 0, vx: 0, vy: 0 })

const previewCheck = ref<MapCheckResult | null>(null)
const checking = ref(false)
const checkError = ref('')
const previewYawDeg = ref(0)
const selectedMapWaypoint = ref<MapWaypoint | null>(null)
const cursorWorld = ref<MapPoint | null>(null)
const raster = ref<'loading' | 'ready' | 'failed'>('loading')
const imageRef = ref<SVGImageElement | null>(null)
let imageTimeout: number | undefined
const ready = computed(() => raster.value === 'ready' && !props.loading && !props.busy &&
  !!props.workspace && props.workspace.capabilities?.editable !== false)
let previewSeq = 0
function clearPreview() {
  ++previewSeq
  checking.value = false
  selectedMapWaypoint.value = null
  previewCheck.value = null
  checkError.value = ''
}
function settleRaster(status: 'ready' | 'failed') {
  window.clearTimeout(imageTimeout)
  raster.value = status
  emit('raster-state', status)
  if (status === 'failed') clearPreview()
}
function imageState(event: Event, status: 'ready' | 'failed') {
  if (raster.value === 'failed' || event.currentTarget !== imageRef.value ||
      imageRef.value?.getAttribute('href') !== props.workspace?.image_url) return
  settleRaster(status)
}

function fitToContent() {
  const ws = props.workspace
  if (!ws) return
  const b = ws.content_bounds || { min_u: 0, min_v: 0, max_u: ws.width, max_v: ws.height }
  const cw = Math.max(100, b.max_u - b.min_u)
  const ch = Math.max(100, b.max_v - b.min_v)
  viewBox.x = b.min_u
  viewBox.y = b.min_v
  viewBox.w = cw
  viewBox.h = ch
}

watch(() => props.workspace?.map_id, () => {
  fitToContent()
  cursorWorld.value = null
  dragging.value = false
  layersOpen.value = false
}, { immediate: true })

watch(() => props.workspace?.image_url, url => {
  window.clearTimeout(imageTimeout)
  raster.value = 'loading'
  if (url && props.workspace?.capabilities?.editable !== false) {
    imageTimeout = window.setTimeout(() => {
      if (raster.value === 'loading' && props.workspace?.image_url === url) settleRaster('failed')
    }, 20_000)
  }
}, { immediate: true })
watch([() => props.mode, () => props.currentMap, () => props.workspace?.map_revision,
  () => props.workspace?.map_id, () => props.control.choosingRoute], clearPreview)

function worldToPixel(x: number, y: number): { u: number; v: number } {
  const ws = props.workspace
  if (!ws) return { u: 0, v: 0 }
  return {
    u: (x - ws.origin[0]) / ws.resolution,
    v: (ws.origin[1] - y) / ws.resolution
  }
}

function pixelToWorld(u: number, v: number): MapPoint {
  const ws = props.workspace
  if (!ws) return { x: 0, y: 0 }
  return {
    x: Number((ws.origin[0] + u * ws.resolution).toFixed(3)),
    y: Number((ws.origin[1] - v * ws.resolution).toFixed(3))
  }
}

function clientToPixel(clientX: number, clientY: number): { u: number; v: number } {
  const svg = svgRef.value
  if (!svg) return { u: viewBox.x + viewBox.w / 2, v: viewBox.y + viewBox.h / 2 }
  const rect = svg.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return { u: viewBox.x, v: viewBox.y }
  // Respect preserveAspectRatio="xMidYMid meet"
  const scale = Math.min(rect.width / viewBox.w, rect.height / viewBox.h)
  const drawnW = viewBox.w * scale
  const drawnH = viewBox.h * scale
  const offsetX = rect.left + (rect.width - drawnW) / 2
  const offsetY = rect.top + (rect.height - drawnH) / 2
  return {
    u: viewBox.x + (clientX - offsetX) / scale,
    v: viewBox.y + (clientY - offsetY) / scale
  }
}

const visibleWaypoints = computed(() =>
  (props.workspace?.waypoints ?? []).filter(w => showDisabled.value || w.enabled)
)

const visibleZones = computed(() =>
  (props.workspace?.zones ?? []).filter(z => showDisabled.value || z.enabled)
)

const robotMarker = computed(() => ready.value && props.currentMap ? props.position : null)

const previewPin = computed(() => {
  if (!previewCheck.value) return null
  return worldToPixel(previewCheck.value.x, previewCheck.value.y)
})
const draftPin = computed(() => {
  const point = props.pickedCoord
  if (!point || props.mode !== 'waypoint') return null
  const wp = props.workspace?.waypoints.find(item => item.id === props.selectedWaypointId)
  if (wp && (wp.category === 'ops' || ['hecheng', 'elevator', 'restroom'].includes(wp.poi_id))) return null
  return worldToPixel(point.x, point.y)
})

const previewPathPoints = computed(() => {
  const path = previewCheck.value?.preview_path
  if (!path || path.length < 2) return ''
  return path.map(p => {
    const { u, v } = worldToPixel(p.x, p.y)
    return `${u.toFixed(1)},${v.toFixed(1)}`
  }).join(' ')
})

function zoneSvgPoints(pts: MapPoint[]): string {
  return pts.map(p => {
    const { u, v } = worldToPixel(p.x, p.y)
    return `${u.toFixed(1)},${v.toFixed(1)}`
  }).join(' ')
}

const draftZoneSvgPoints = computed(() => zoneSvgPoints(props.draftZonePoints))
const draftZonePreviewLine = computed(() => {
  if (props.mode !== 'zone' || !props.draftZonePoints.length || !cursorWorld.value) return ''
  const last = worldToPixel(props.draftZonePoints[props.draftZonePoints.length - 1].x, props.draftZonePoints[props.draftZonePoints.length - 1].y)
  const curr = worldToPixel(cursorWorld.value.x, cursorWorld.value.y)
  return `${last.u.toFixed(1)},${last.v.toFixed(1)} ${curr.u.toFixed(1)},${curr.v.toFixed(1)}`
})

function zoomBy(factor: number, centerU?: number, centerV?: number) {
  const ws = props.workspace
  if (!ws) return
  const cu = centerU ?? (viewBox.x + viewBox.w / 2)
  const cv = centerV ?? (viewBox.y + viewBox.h / 2)
  const minW = Math.min(120, ws.width / 3)
  const maxW = ws.width * 1.4
  const nextW = Math.max(minW, Math.min(maxW, viewBox.w * factor))
  const ratio = nextW / viewBox.w
  const nextH = viewBox.h * ratio
  viewBox.x = cu - (cu - viewBox.x) * ratio
  viewBox.y = cv - (cv - viewBox.y) * ratio
  viewBox.w = nextW
  viewBox.h = nextH
}

function focusRobot() {
  if (!robotMarker.value) return
  viewBox.x = robotMarker.value.u - viewBox.w / 2
  viewBox.y = robotMarker.value.v - viewBox.h / 2
}

function focusWorldPoint(x: number, y: number) {
  const { u, v } = worldToPixel(x, y)
  viewBox.x = u - viewBox.w / 2
  viewBox.y = v - viewBox.h / 2
}

defineExpose({ fitToContent, focusWorldPoint })

function onWheel(event: WheelEvent) {
  if (!props.workspace) return
  event.preventDefault()
  const { u, v } = clientToPixel(event.clientX, event.clientY)
  zoomBy(event.deltaY > 0 ? 1.15 : 0.87, u, v)
}

function onPointerDown(event: PointerEvent) {
  if (event.button !== 0 || !ready.value || dragging.value) return
  dragging.value = true
  dragMoved.value = false
  dragStart.clientX = event.clientX
  dragStart.clientY = event.clientY
  dragStart.vx = viewBox.x
  dragStart.vy = viewBox.y
  svgRef.value?.setPointerCapture?.(event.pointerId)
}

function onPointerMove(event: PointerEvent) {
  if (!props.workspace) return
  const { u, v } = clientToPixel(event.clientX, event.clientY)
  cursorWorld.value = pixelToWorld(u, v)
  if (!dragging.value) return
  const dx = event.clientX - dragStart.clientX
  const dy = event.clientY - dragStart.clientY
  if (Math.hypot(dx, dy) > 5) dragMoved.value = true
  if (!dragMoved.value) return
  const svg = svgRef.value
  if (!svg) return
  const rect = svg.getBoundingClientRect()
  const scale = Math.min(rect.width / viewBox.w, rect.height / viewBox.h) || 1
  viewBox.x = dragStart.vx - dx / scale
  viewBox.y = dragStart.vy - dy / scale
}

async function onPointerUp(event: PointerEvent) {
  if (!dragging.value) return
  dragging.value = false
  svgRef.value?.releasePointerCapture?.(event.pointerId)
  if (dragMoved.value) return
  const { u, v } = clientToPixel(event.clientX, event.clientY)
  const world = pixelToWorld(u, v)
  await handleCanvasClick(world)
}

async function handleCanvasClick(world: MapPoint) {
  const ws = props.workspace
  if (!ready.value || !ws) return
  layersOpen.value = false
  if (props.mode === 'waypoint') {
    emit('pick-waypoint-coord', world)
    return
  }
  if (props.mode === 'zone') {
    emit('add-zone-point', world)
    return
  }
  clearPreview()
  if (!props.currentMap || props.control.mapBlock) {
    checkError.value = props.control.mapBlock || '所选地图仅供编辑'
    return
  }
  const request = previewSeq
  checking.value = true
  try {
    const res = await api.checkMapPoint(world.x, world.y, ws)
    if (request !== previewSeq) return
    if (res.allowed && (res.map_id !== ws.map_id || res.map_revision !== ws.map_revision ||
        !Number.isFinite(res.x) || !Number.isFinite(res.y))) throw new Error('地图或落点已变化，请重新选点')
    previewCheck.value = { ...res, x: res.x ?? world.x, y: res.y ?? world.y }
    previewYawDeg.value = Math.round(((res.yaw ?? 0) * 180) / Math.PI)
  } catch (err) {
    if (request !== previewSeq) return
    checkError.value = formatApiError(err)
    previewCheck.value = null
  } finally {
    if (request === previewSeq) checking.value = false
  }
}

function onWaypointClick(wp: MapWaypoint) {
  if (!ready.value) return
  clearPreview()
  layersOpen.value = false
  if (props.mode === 'zone') {
    emit('add-zone-point', { x: wp.x, y: wp.y })
    return
  }
  if (props.mode === 'waypoint') {
    emit('select-waypoint', wp)
    return
  }
  selectedMapWaypoint.value = wp
}

async function confirmPreviewGoto() {
  const res = previewCheck.value
  if (!ready.value || !res || !res.allowed || !props.control.canDispatch || res.map_revision !== props.workspace?.map_revision) return
  const yawRad = (previewYawDeg.value * Math.PI) / 180
  await props.control.dispatchPose(res.x, res.y, yawRad)
  if (previewCheck.value === res) clearPreview()
}

async function confirmWaypointGoto() {
  const wp = selectedMapWaypoint.value
  if (!ready.value || !wp || !wp.enabled || wp.category === 'ops' || !props.control.canDispatch) return
  await props.control.dispatchPose(wp.x, wp.y, wp.yaw, wp.name, wp.id)
  if (selectedMapWaypoint.value === wp) clearPreview()
}

const sourceBadge = computed(() => {
  const s = props.workspace?.source
  if (s === 'live_hdu') return '机器人原图'
  if (s === 'backup_bundle') return '备份底图'
  return '示意底图'
})

// Markers stay finger-sized even when the bitmap spans thousands of pixels.
const mapScaleFactor = computed(() => Math.max(viewBox.w / viewport.w, viewBox.h / viewport.h))
const labels = computed(() => {
  const scale = mapScaleFactor.value
  const result = new Map<string, { y: number; text: string; leader?: number }>()
  const points = visibleWaypoints.value.map(wp => {
    const pos = worldToPixel(wp.x, wp.y)
    const selected = wp.id === props.selectedWaypointId || wp.id === selectedMapWaypoint.value?.id ||
      (props.highlightedPoi && [wp.id, wp.poi_id].includes(props.highlightedPoi))
    return { wp, x: pos.u / scale, y: pos.v / scale, selected: !!selected }
  }).sort((a, b) => Number(b.selected) - Number(a.selected))
  const occupied = points.map(p => ({ x: p.x, y: p.y, r: 9, h: 9 }))
  const middle = (viewBox.x + viewBox.w / 2) / scale
  for (const { wp, x, y, selected } of points) {
    const name = Array.from(wp.name)
    const text = name.length > 9 ? `${name.slice(0, 8).join('')}…` : wp.name
    const r = Array.from(text).length * 6 + 3
    if (!selected && Math.abs(x - middle) + r >= viewport.w / 2) continue
    const offset = [-18, 18, -36, 36].find(dy => !occupied.some(box =>
      Math.abs(x - box.x) < r + box.r && Math.abs(y + dy - box.y) < 8 + box.h))
    if (!offset && !selected) continue
    const dy = offset || -18
    occupied.push({ x, y: y + dy, r, h: 8 })
    result.set(wp.id, { y: (dy + 4) * scale, text, leader: Math.abs(dy) > 20 ? (dy - Math.sign(dy) * 9) * scale : undefined })
  }
  return result
})

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    clearPreview()
    layersOpen.value = false
  }
}

if (typeof window !== 'undefined') window.addEventListener('keydown', onKeydown)
onBeforeUnmount(() => {
  ++previewSeq
  window.clearTimeout(imageTimeout)
  observer?.disconnect()
  if (typeof window !== 'undefined') window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <div class="nanhu-card relative isolate flex min-h-[405px] flex-col overflow-hidden bg-[#eef3f2]" data-testid="lobby-map-canvas">
    <!-- Persistent mode toolbar with optional right-side controls (e.g. global motion pause) -->
    <div class="relative z-20 flex flex-wrap items-center justify-between gap-2 border-b border-nanhu-border bg-white p-2.5">
      <div class="pointer-events-auto inline-flex flex-wrap items-center gap-1 rounded-xl border border-nanhu-border bg-white/95 p-1 shadow-sm">
        <button
          type="button"
          data-testid="map-mode-navigate"
          :disabled="!workspace || busy"
          :aria-pressed="mode === 'navigate'"
          class="mode-btn"
          :class="{ active: mode === 'navigate' }"
          @click="emit('update:mode', 'navigate')"
        >
          <Navigation class="h-3.5 w-3.5" />指哪去哪
        </button>
        <button
          type="button"
          data-testid="map-mode-waypoint"
          :disabled="!workspace || !ready"
          :aria-pressed="mode === 'waypoint'"
          class="mode-btn"
          :class="{ active: mode === 'waypoint' }"
          @click="emit('update:mode', 'waypoint')"
        >
          <MapPinPlus class="h-3.5 w-3.5" />编辑导航点
        </button>
        <button
          type="button"
          data-testid="map-mode-zone"
          :disabled="!workspace || !ready"
          :aria-pressed="mode === 'zone'"
          class="mode-btn"
          :class="{ active: mode === 'zone' }"
          @click="emit('update:mode', 'zone')"
        >
          <ShieldBan class="h-3.5 w-3.5" />画虚拟墙
        </button>
      </div>

      <div class="pointer-events-auto ml-auto flex flex-wrap items-center gap-1.5">
        <span v-if="workspace" class="hidden rounded-lg border border-nanhu-border bg-white/90 px-2 py-1 text-[11px] font-medium text-nanhu-ink-muted shadow-sm sm:inline">
          {{ sourceBadge }}
        </span>
        <div v-if="workspace" class="relative">
          <button
            type="button"
            class="inline-flex h-10 items-center gap-1 rounded-xl border border-nanhu-border bg-white/95 px-2.5 text-xs font-medium text-nanhu-jade shadow-sm hover:bg-nanhu-mist"
            :aria-expanded="layersOpen"
            @click="layersOpen = !layersOpen"
          >
            <Layers class="h-3.5 w-3.5" />图层
          </button>
          <div v-if="layersOpen" class="absolute right-0 top-11 w-44 rounded-xl border border-nanhu-border bg-white px-3 py-1 text-xs shadow-xl">
            <label class="flex min-h-10 cursor-pointer items-center justify-between gap-2">
              <span>导航点</span>
              <input v-model="showWaypoints" type="checkbox" class="accent-nanhu-jade" />
            </label>
            <label class="flex min-h-10 cursor-pointer items-center justify-between gap-2">
              <span>虚拟墙与禁行区</span>
              <input v-model="showZones" type="checkbox" class="accent-nanhu-jade" />
            </label>
            <label class="flex min-h-10 cursor-pointer items-center justify-between gap-2">
              <span>显示已停用项</span>
              <input v-model="showDisabled" type="checkbox" class="accent-nanhu-jade" />
            </label>
          </div>
        </div>
        <slot name="toolbar-right" />
      </div>
    </div>

    <!-- Loading / Error state -->
    <div v-if="loading && !workspace" class="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-xs text-nanhu-ink-muted">
      <Navigation class="h-6 w-6 animate-pulse text-nanhu-jade" />
      正在加载所选地图…
    </div>
    <div v-else-if="error && !workspace" class="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center text-xs text-nanhu-ink-muted">
      <AlertTriangle class="h-6 w-6 text-nanhu-cinnabar" />
      <p>地图暂时无法加载：{{ error }}</p>
      <p>底图未核实，地图选点已暂停。</p>
      <button type="button" class="min-h-10 rounded-lg bg-nanhu-jade px-3 py-1.5 font-semibold text-white" @click="emit('retry')">重新加载地图</button>
    </div>

    <template v-else-if="workspace">

      <!-- Zone drawing floating action bar -->
      <div
        v-if="mode === 'zone'"
        class="flex flex-wrap items-center gap-2 border-b border-amber-200 bg-amber-50 px-3 py-1.5 text-xs text-amber-900"
      >
        <span>
          {{ zoneDrawType === 'wall' ? '虚拟墙' : '禁行区' }} · 已选 {{ draftZonePoints.length }} 点
        </span>
        <button type="button" class="inline-flex min-h-9 items-center gap-1 rounded-md border border-amber-300 bg-white px-2 py-0.5 font-medium" :disabled="busy || !draftZonePoints.length" @click="emit('undo-zone-point')">
          <Undo2 class="h-3 w-3" />撤销
        </button>
        <button
          type="button"
          class="min-h-9 rounded-md bg-nanhu-jade px-2.5 py-0.5 font-semibold text-white disabled:opacity-40"
          :disabled="!ready || draftZonePoints.length < (zoneDrawType === 'wall' ? 2 : 3)"
          data-testid="finish-zone-on-map"
          @click="emit('finish-zone')"
        >
          完成绘制
        </button>
        <button type="button" :disabled="busy" class="min-h-9 rounded-md px-1.5 py-0.5 text-amber-800 hover:bg-amber-100" @click="emit('cancel-zone')">取消</button>
      </div>

      <div class="relative min-h-[300px] flex-1">
      <div v-if="raster !== 'ready' || workspace.capabilities?.editable === false" data-testid="raster-status"
        class="absolute inset-0 z-30 flex flex-col items-center justify-center gap-3 bg-nanhu-paper/95 px-5 text-center text-sm text-nanhu-ink-muted" role="status">
        <template v-if="raster === 'failed' || workspace.capabilities?.editable === false">
          <AlertTriangle class="h-6 w-6 text-nanhu-cinnabar" />
          <p>底图无法读取，已暂停选点和绘制。请刷新或切换地图。</p>
          <button type="button" class="h-10 rounded-lg bg-nanhu-jade px-4 font-semibold text-white" @click="emit('retry')">重新加载地图</button>
        </template>
        <span v-else>正在读取底图…</span>
      </div>
      <svg
        ref="svgRef"
        class="absolute inset-0 h-full w-full touch-none select-none bg-[#f8faf9]"
        :class="dragging ? 'cursor-grabbing' : mode === 'navigate' ? 'cursor-crosshair' : 'cursor-cell'"
        :viewBox="`${viewBox.x} ${viewBox.y} ${viewBox.w} ${viewBox.h}`"
        preserveAspectRatio="xMidYMid meet"
        data-testid="map-svg"
        @wheel="onWheel"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
        @pointercancel="dragging = false"
        @pointerleave="dragging = false; cursorWorld = null"
      >
        <defs>
          <pattern id="nanhu-forbidden-hatch" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <rect width="8" height="8" fill="#dc2626" fill-opacity="0.12" />
            <line x1="0" y1="0" x2="0" y2="8" stroke="#b84638" stroke-width="2" stroke-opacity="0.38" />
          </pattern>
        </defs>

        <!-- Real scanned raster map -->
        <image
          v-if="workspace.capabilities?.editable !== false"
          ref="imageRef"
          :key="workspace.image_url"
          :href="workspace.image_url"
          @load="imageState($event, 'ready')"
          @error="imageState($event, 'failed')"
          x="0"
          y="0"
          :width="workspace.width"
          :height="workspace.height"
          class="map-raster"
          style="image-rendering: pixelated;"
        />

        <!-- Virtual walls & forbidden zones -->
        <g v-if="showZones">
          <template v-for="z in visibleZones" :key="z.id">
            <polygon
              v-if="z.zone_type === 'forbidden'"
              :points="zoneSvgPoints(z.points)"
              :fill="z.enabled ? 'url(#nanhu-forbidden-hatch)' : 'rgba(148,163,184,0.12)'"
              :stroke="z.enabled ? '#b84638' : '#94a3b8'"
              :stroke-width="2 * mapScaleFactor"
              :stroke-dasharray="z.enabled ? '' : `${6 * mapScaleFactor} ${4 * mapScaleFactor}`"
            >
              <title>{{ z.name }}（{{ z.enabled ? '禁行区' : '已停用' }}）</title>
            </polygon>
            <polyline
              v-else
              :points="zoneSvgPoints(z.points)"
              fill="none"
              :stroke="z.enabled ? '#c0392b' : '#94a3b8'"
              :stroke-width="3 * mapScaleFactor"
              :stroke-dasharray="`${8 * mapScaleFactor} ${4 * mapScaleFactor}`"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <title>{{ z.name }}（{{ z.enabled ? '虚拟墙' : '已停用' }}）</title>
            </polyline>
          </template>
        </g>

        <!-- Draft zone preview -->
        <g v-if="mode === 'zone' && draftZonePoints.length">
          <polygon
            v-if="zoneDrawType === 'forbidden' && draftZonePoints.length >= 3"
            :points="draftZoneSvgPoints"
            fill="rgba(184, 70, 56, 0.18)"
            stroke="#b84638"
            :stroke-width="2.5 * mapScaleFactor"
          />
          <polyline
            v-else
            :points="draftZoneSvgPoints"
            fill="none"
            stroke="#b84638"
            :stroke-width="3 * mapScaleFactor"
            stroke-linecap="round"
          />
          <polyline
            v-if="draftZonePreviewLine"
            :points="draftZonePreviewLine"
            fill="none"
            stroke="#b84638"
            :stroke-width="1.8 * mapScaleFactor"
            :stroke-dasharray="`${5 * mapScaleFactor} ${4 * mapScaleFactor}`"
          />
          <circle
            v-for="(p, idx) in draftZonePoints"
            :key="idx"
            :cx="worldToPixel(p.x, p.y).u"
            :cy="worldToPixel(p.x, p.y).v"
            :r="4.5 * mapScaleFactor"
            fill="#ffffff"
            stroke="#b84638"
            :stroke-width="2 * mapScaleFactor"
          />
        </g>

        <!-- Preview path from robot to clicked pose -->
        <polyline
          v-if="previewCheck?.allowed && previewPathPoints"
          :points="previewPathPoints"
          fill="none"
          stroke="#0a796a"
          :stroke-width="3.2 * mapScaleFactor"
          :stroke-dasharray="`${9 * mapScaleFactor} ${5 * mapScaleFactor}`"
          stroke-linecap="round"
          stroke-linejoin="round"
        />

        <!-- Waypoints -->
        <g v-if="showWaypoints">
          <g
            v-for="wp in visibleWaypoints"
            :key="wp.id"
            :data-testid="`map-wp-${wp.poi_id || wp.id}`"
            class="cursor-pointer"
            tabindex="0"
            role="button"
            :aria-label="`地图点位 · ${wp.name}`"
            :transform="`translate(${worldToPixel(wp.x, wp.y).u}, ${worldToPixel(wp.x, wp.y).v})`"
            @pointerdown.stop
            @click.stop="onWaypointClick(wp)"
            @keydown.enter.prevent="onWaypointClick(wp)"
            @keydown.space.prevent="onWaypointClick(wp)"
          >
            <title>{{ wp.name }}</title>
            <circle :r="13 * mapScaleFactor" fill="transparent" />
            <line v-if="labels.get(wp.id)?.leader" x1="0" y1="0" x2="0" :y2="labels.get(wp.id)?.leader"
              stroke="#648781" :stroke-width="mapScaleFactor" pointer-events="none" />
            <circle
              v-if="(highlightedPoi && (wp.poi_id === highlightedPoi || wp.id === highlightedPoi)) || wp.id === selectedWaypointId"
              data-testid="highlighted-stop"
              :r="15 * mapScaleFactor"
              fill="#0a796a"
              fill-opacity="0.18"
              stroke="#0a796a"
              :stroke-width="1.5 * mapScaleFactor"
            />
            <circle
              :r="(wp.id === selectedWaypointId || selectedMapWaypoint?.id === wp.id ? 9 : 7) * mapScaleFactor"
              :fill="!wp.enabled ? '#94a3b8' : wp.source === 'custom' ? '#b88939' : wp.category === 'ops' ? '#475569' : '#0a796a'"
              stroke="#ffffff"
              :stroke-width="2.2 * mapScaleFactor"
            />
            <text
              v-if="labels.has(wp.id)"
              :y="labels.get(wp.id)?.y"
              text-anchor="middle"
              :font-size="12 * mapScaleFactor"
              font-weight="600"
              :fill="!wp.enabled ? '#64748b' : '#163937'"
              paint-order="stroke"
              stroke="#ffffff"
              :stroke-width="3.2 * mapScaleFactor"
              stroke-linejoin="round"
            >
              {{ labels.get(wp.id)?.text }}
            </text>
          </g>
        </g>

        <g v-if="draftPin" data-testid="draft-waypoint-pin" pointer-events="none"
          :transform="`translate(${draftPin.u},${draftPin.v}) scale(${mapScaleFactor})`">
          <circle r="12" fill="#fff8e9" stroke="#a87219" stroke-width="2" stroke-dasharray="3 2" />
          <path d="M-6,0H6 M0,-6V6" stroke="#a87219" stroke-linecap="round" stroke-width="2" />
        </g>

        <!-- Clicked pose preview marker -->
        <g v-if="previewPin && previewCheck" :transform="`translate(${previewPin.u}, ${previewPin.v})`">
          <circle
            :r="11 * mapScaleFactor"
            :fill="previewCheck.allowed ? '#0a796a' : '#c0392b'"
            fill-opacity="0.2"
          />
          <circle
            :r="6.5 * mapScaleFactor"
            :fill="previewCheck.allowed ? '#0a796a' : '#c0392b'"
            stroke="#ffffff"
            :stroke-width="2 * mapScaleFactor"
          />
          <g v-if="previewCheck.allowed" :transform="`rotate(${-previewYawDeg})`">
            <line
              x1="0"
              y1="0"
              :x2="18 * mapScaleFactor"
              y2="0"
              stroke="#0a796a"
              :stroke-width="2.5 * mapScaleFactor"
              stroke-linecap="round"
            />
          </g>
        </g>

        <!-- Live robot marker -->
        <g
          v-if="robotMarker"
          pointer-events="none"
          data-testid="map-robot-marker"
          :transform="`translate(${robotMarker.u}, ${robotMarker.v}) rotate(${robotMarker.yawDeg ?? 0})`"
        >
          <path
            v-if="robotMarker.yawDeg !== null"
            :d="`M 0 0 L ${24 * mapScaleFactor} ${-11 * mapScaleFactor} A ${26 * mapScaleFactor} ${26 * mapScaleFactor} 0 0 1 ${24 * mapScaleFactor} ${11 * mapScaleFactor} Z`"
            fill="#159871"
            fill-opacity="0.22"
          />
          <circle :r="9 * mapScaleFactor" fill="#0d5e54" stroke="#ffffff" :stroke-width="2.5 * mapScaleFactor" />
          <polygon
            v-if="robotMarker.yawDeg !== null"
            :points="`${14 * mapScaleFactor},0 ${-5 * mapScaleFactor},${-5 * mapScaleFactor} ${-3 * mapScaleFactor},0 ${-5 * mapScaleFactor},${5 * mapScaleFactor}`"
            fill="#ffffff"
          />
        </g>
      </svg>

      <!-- Bottom-right zoom controls -->
      <div class="pointer-events-auto absolute bottom-3 right-2 z-20 flex flex-col gap-1 rounded-xl border border-nanhu-border bg-white/95 p-1 shadow-md backdrop-blur-sm">
        <button type="button" class="zoom-btn" title="放大" aria-label="放大地图" @click="zoomBy(0.8)"><Plus class="h-4 w-4" /></button>
        <button type="button" class="zoom-btn" title="缩小" aria-label="缩小地图" @click="zoomBy(1.25)"><Minus class="h-4 w-4" /></button>
        <button type="button" class="zoom-btn" title="定位机器人" aria-label="定位机器人" :disabled="!robotMarker" @click="focusRobot"><Crosshair class="h-4 w-4" /></button>
        <button type="button" class="zoom-btn" title="适配所选地图" aria-label="居中适配地图" @click="fitToContent"><RotateCcw class="h-4 w-4" /></button>
      </div>

      <!-- Bottom-left click confirmation bubble -->
      <div
        v-if="checking"
        class="pointer-events-auto absolute bottom-10 left-3 z-20 rounded-xl border border-nanhu-border bg-white/95 px-3.5 py-2 text-xs text-nanhu-ink-muted shadow-lg"
      >
        正在校验目标位置与虚拟墙…
      </div>
      <div
        v-else-if="checkError"
        role="alert"
        class="pointer-events-auto absolute bottom-10 left-3 z-20 flex items-center gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs text-nanhu-cinnabar shadow-lg"
      >
        <span>校验失败：{{ checkError }}</span>
        <button type="button" class="p-0.5" @click="checkError = ''"><X class="h-3.5 w-3.5" /></button>
      </div>
      <div
        v-else-if="previewCheck"
        data-testid="map-preview-bubble"
        class="pointer-events-auto absolute bottom-10 left-3 z-20 w-[min(320px,calc(100%-64px))] space-y-2.5 rounded-xl border bg-white/98 p-3.5 text-xs shadow-xl backdrop-blur-sm"
        :class="previewCheck.allowed ? 'border-emerald-200' : 'border-rose-200'"
      >
        <div class="flex items-start justify-between gap-2">
          <div class="space-y-0.5">
            <div class="flex items-center gap-1.5 font-semibold" :class="previewCheck.allowed ? 'text-nanhu-jade' : 'text-nanhu-cinnabar'">
              <MapPin class="h-3.5 w-3.5" />
              <span>{{ previewCheck.allowed ? '地图预检通过' : '不可前往此处' }}</span>
            </div>
            <p class="font-mono text-[11px] text-nanhu-ink-muted">
              X {{ previewCheck.x.toFixed(2) }}m · Y {{ previewCheck.y.toFixed(2) }}m
              <template v-if="previewCheck.distance_m != null"> · 约 {{ previewCheck.distance_m.toFixed(1) }}m</template>
            </p>
          </div>
          <button type="button" class="grid h-10 w-10 shrink-0 place-items-center rounded text-nanhu-ink-muted hover:bg-nanhu-mist" aria-label="取消落点" @click="clearPreview">
            <X class="h-3.5 w-3.5" />
          </button>
        </div>

        <p v-if="!previewCheck.allowed" data-testid="map-blocked-reason" class="rounded-lg bg-rose-50 px-2.5 py-1.5 text-nanhu-cinnabar">
          {{ previewCheck.reason }}
        </p>

        <template v-else>
          <label class="flex items-center justify-between gap-2 text-[11px] text-nanhu-ink-muted">
            <span>到达朝向（{{ previewYawDeg }}°）</span>
            <input v-model.number="previewYawDeg" type="range" min="-180" max="180" step="15" class="min-w-0 flex-1 accent-nanhu-jade" />
          </label>
          <label v-if="workspace.welcome_origin_available !== false" class="flex min-h-10 items-center gap-2"><input v-model="control.autoReturn" type="checkbox" class="accent-nanhu-jade" />到点后返回迎宾点</label>
          <div class="flex items-center justify-end gap-2">
            <button type="button" class="min-h-10 rounded-lg border border-nanhu-border bg-white px-3 font-medium text-nanhu-ink" @click="clearPreview">
              取消
            </button>
            <button
              type="button"
              data-testid="map-confirm-goto"
              :disabled="!control.canDispatch || Boolean(control.dispatchingId)"
              class="inline-flex min-h-10 items-center gap-1 rounded-lg bg-nanhu-jade px-3 font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
              @click="confirmPreviewGoto"
            >
              <Navigation class="h-3.5 w-3.5" />{{ control.choosingRoute ? '改带至此' : '前往此处' }}
            </button>
          </div>
        </template>
      </div>

      <!-- Existing waypoint quick popup in navigate mode -->
      <div
        v-else-if="selectedMapWaypoint"
        data-testid="map-waypoint-bubble"
        class="pointer-events-auto absolute bottom-10 left-3 z-20 w-[min(280px,calc(100%-64px))] space-y-2 rounded-xl border border-nanhu-border bg-white/98 p-3.5 text-xs shadow-xl"
      >
        <div class="flex items-start justify-between gap-2">
          <div>
            <b class="text-sm text-nanhu-ink">{{ selectedMapWaypoint.name }}</b>
            <p class="mt-0.5 font-mono text-[11px] text-nanhu-ink-muted">
              ({{ selectedMapWaypoint.x.toFixed(2) }}, {{ selectedMapWaypoint.y.toFixed(2) }})
            </p>
          </div>
          <button type="button" aria-label="关闭点位详情" class="grid h-10 w-10 shrink-0 place-items-center rounded text-nanhu-ink-muted hover:bg-nanhu-mist" @click="clearPreview">
            <X class="h-3.5 w-3.5" />
          </button>
        </div>
        <p v-if="selectedMapWaypoint.category === 'ops'" class="text-nanhu-gold-dark">运维点位，不可派发。</p>
        <p v-else-if="!currentMap" class="text-nanhu-gold-dark">仅供编辑，不能派发到此图。</p>
        <p v-else-if="!selectedMapWaypoint.enabled" class="flex items-center gap-1 rounded-lg bg-nanhu-paper px-2 py-1 text-nanhu-ink-muted">
          <EyeOff class="h-3.5 w-3.5" />该导航点已停用，可在「编辑导航点」中恢复。
        </p>
        <div v-else class="flex flex-wrap items-center justify-end gap-2">
          <label v-if="!selectedMapWaypoint.poi_id && workspace.welcome_origin_available !== false" class="mr-auto flex min-h-10 items-center gap-1.5">
            <input v-model="control.autoReturn" type="checkbox" class="accent-nanhu-jade" />到点后返航
          </label>
          <button
            type="button"
            class="inline-flex min-h-10 items-center gap-1 rounded-lg bg-nanhu-jade px-3 font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
            :disabled="!control.canDispatch || Boolean(control.dispatchingId)"
            @click="confirmWaypointGoto"
          >
            <Navigation class="h-3.5 w-3.5" />{{ control.choosingRoute ? '改带至此' : '前往此点' }}
          </button>
        </div>
      </div>
      </div>

      <!-- Subtle bottom legend & scope transparency strip -->
      <footer class="flex flex-wrap items-center justify-between gap-2 border-t border-nanhu-border bg-white px-3.5 py-2 text-[11px] text-nanhu-ink-muted">
        <div class="flex flex-wrap items-center gap-3">
          <span class="inline-flex items-center gap-1"><i class="h-2.5 w-2.5 rounded-full bg-nanhu-jade"></i>核心导航点</span>
          <span class="inline-flex items-center gap-1"><i class="h-2.5 w-2.5 rounded-full bg-[#b88939]"></i>自定义点位</span>
          <span class="inline-flex items-center gap-1"><i class="h-0.5 w-3.5 border-t-2 border-dashed border-[#c0392b]"></i>虚拟墙 / 禁行区</span>
          <span v-if="cursorWorld" class="hidden font-mono tabular-nums sm:inline">
            X {{ cursorWorld.x.toFixed(2) }} · Y {{ cursorWorld.y.toFixed(2) }}
          </span>
        </div>
        <span>{{ currentMap ? '路径仅供预览，发车前复检' : '仅编辑，不改变机器人定位' }}</span>
      </footer>
    </template>
  </div>
</template>

<style scoped>
.mode-btn {
  @apply inline-flex h-10 items-center gap-1 rounded-lg px-2 text-xs font-medium text-nanhu-ink-muted transition hover:bg-nanhu-mist hover:text-nanhu-jade disabled:opacity-50;
}
.mode-btn.active {
  @apply bg-nanhu-jade font-semibold text-white shadow-sm;
}
.zoom-btn {
  @apply grid h-10 w-10 place-items-center rounded-lg text-nanhu-jade transition hover:bg-nanhu-mist disabled:opacity-35;
}
.map-raster {
  filter: contrast(1.06) saturate(0.95);
}
@media (max-width: 639px) {
  .mode-btn { padding-inline: 6px; }
  .mode-btn svg { display: none; }
}
</style>
