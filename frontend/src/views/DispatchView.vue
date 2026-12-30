<script setup lang="ts">
import {
  AlertTriangle,
  ArrowUp,
  Compass,
  CreditCard,
  History,
  LayoutGrid,
  RefreshCw,
  PauseCircle,
  Search,
  ShieldCheck,
  Star,
  X
} from 'lucide-vue-next'
import { computed, inject, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { routeLocationKey } from 'vue-router'
import DestinationCard from '@/components/dispatch/DestinationCard.vue'
import FloorAccess from '@/components/dispatch/FloorAccess.vue'
import CheckinCompanion from '@/components/dispatch/CheckinCompanion.vue'
import DispatchTaskPanel from '@/components/dispatch/DispatchTaskPanel.vue'
import LobbyMapCanvas, { type MapMode } from '@/components/dispatch/LobbyMapCanvas.vue'
import MapEditorPanel from '@/components/dispatch/MapEditorPanel.vue'
import SupplyDialog from '@/components/SupplyDialog.vue'
import PmsSlideDrawer from '@/components/PmsSlideDrawer.vue'
import { matchesDestination, normalizeQuery, useDestinationList, type DestinationGroup } from '@/composables/useDestinationList'
import { useBotState } from '@/composables/useBotState'
import { useDispatchControl, type Destination } from '@/composables/useDispatchControl'
import { formatPoiName, formatRobotMode, POI_META_MAP } from '@/data/hotelCatalog'
import {
  api,
  formatApiError,
  type CatalogItem,
  type DiningVenue,
  type HeadScreenAsset,
  type MapChoice,
  type MapWaypointInput,
  type MapPoint,
  type MapWaypoint,
  type MapWorkspace,
  type MapZone,
  type PoiItem
} from '@/services/api'

const { activeTask, motionBlock, motionKnown, robotTelemetry, health, snapshot, stopUnconfirmed, estopActive, showToast } = useBotState()
const activeDrawer = ref<'whitelist' | 'checkin' | null>(null)
const checkinAttention = computed(() => Boolean(activeTask.value?.kind === 'checkin' || snapshot.privacy_session_id))
const page = inject(routeLocationKey, null)

watch(() => page?.query.tab, tab => {
  if (tab === 'checkin' || tab === 'whitelist') activeDrawer.value = tab
}, { immediate: true })

// Releasing the companion and acquiring the route can produce an idle snapshot
// in between. Keep the drawer through that gap, then expose the route controls.
let followingCompanion = false
watch([() => activeTask.value?.kind, () => snapshot.privacy_session_id], ([kind, privacy]) => {
  if (kind === 'checkin' || privacy) {
    followingCompanion = true
    activeDrawer.value = 'checkin'
  } else if (kind && followingCompanion) {
    followingCompanion = false
    if (kind === 'nav' && activeDrawer.value === 'checkin') activeDrawer.value = null
  }
}, { immediate: true })

const pois = ref<PoiItem[]>([])
const dining = ref<DiningVenue[]>([])
const diningAliases = ref(new Map<string, string[]>())
const roomQuery = ref('')
const showAllRooms = ref(false)
const loading = ref(true)
const loadError = ref('')

// Map workspace state
const mapCanvasRef = ref<InstanceType<typeof LobbyMapCanvas> | null>(null)
const workspace = ref<MapWorkspace | null>(null)
const mapEditorRef = ref<InstanceType<typeof MapEditorPanel> | null>(null)
const mapChoices = ref<MapChoice[]>([])
const selectedMap = ref('')
const mapListError = ref('')
const gestures = ref<CatalogItem[]>([])
const expressions = ref<HeadScreenAsset[]>([])
const mapLoading = ref(true)
const mapError = ref('')
const raster = ref<'loading' | 'ready' | 'failed'>('loading')
const mapBusy = ref(false)
const mapMode = ref<MapMode>('navigate')
const highlightedPoi = ref('')
const pickedCoord = ref<MapPoint | null>(null)
const editingWaypoint = ref<MapWaypoint | null>(null)
const zoneDrawType = ref<'wall' | 'forbidden'>('wall')
const draftZonePoints = ref<MapPoint[]>([])

const simulated = computed(() => (snapshot.mock ?? health.value?.mock) === true)
const currentMap = computed(() => {
  const ws = workspace.value
  const live = String(robotTelemetry.value.map_id ?? '').trim()
  return !!ws && ws.active_map_id === ws.map_id && (live ? live === ws.map_id : simulated.value)
})
// One projection drives both the map marker and the permission to select a
// destination. Never draw an invented heading or accept an off-map start.
const robotPosition = computed(() => {
  const ws = workspace.value
  const tel = robotTelemetry.value
  const pose = tel.pose
  if (!ws || !currentMap.value || !motionKnown.value || tel.ok === false ||
      tel.localization_ok !== true || String(pose?.floor ?? '').trim().toUpperCase() !== '1F' ||
      typeof pose?.x !== 'number' || typeof pose.y !== 'number' || !Number.isFinite(pose.x) || !Number.isFinite(pose.y)) {
    return { error: '机器人起点未确认，请核实定位', marker: null }
  }
  const u = (pose.x - ws.origin[0]) / ws.resolution
  const v = (ws.origin[1] - pose.y) / ws.resolution
  if (!Number.isFinite(u) || !Number.isFinite(v) || u < 0 || v < 0 || u >= ws.width || v >= ws.height) {
    return { error: '机器人位置超出底图范围，请核实定位', marker: null }
  }
  const yawDeg = typeof pose.yaw === 'number' && Number.isFinite(pose.yaw) ? -pose.yaw * 180 / Math.PI : null
  return { error: '', marker: { u, v, yawDeg } }
})
const mapStatus = computed(() => {
  const ws = workspace.value
  if (ws?.capabilities?.editable === false || raster.value === 'failed') return '底图缺失'
  if (raster.value === 'loading') return '读取底图中'
  if (ws?.map_id !== ws?.active_map_id) return '仅编辑'
  return robotPosition.value.marker ? '当前定位' : '定位待核实'
})
const mapBlock = computed(() => {
  const ws = workspace.value
  if (mapLoading.value || mapBusy.value) return '正在核实地图，请稍候'
  // Legacy simulations can run the hotel catalog without a coordinate workspace.
  if (!ws) return simulated.value && !selectedMap.value ? '' : '地图未就绪，请重新读取'
  if (!simulated.value && !String(robotTelemetry.value.map_id ?? '').trim()) return '机器人定位地图未确认，暂不可派发'
  if (!currentMap.value) return '仅编辑此图。切回机器人当前定位地图后方可派发。'
  if (!ws.map_revision || ws.capabilities?.editable === false || raster.value === 'failed') return '底图或版本未确认，暂不可派发'
  if (raster.value !== 'ready') return '正在读取所选底图，请稍候'
  if (robotPosition.value.error) return robotPosition.value.error
  if (!simulated.value && ws.topology_confirmed !== true) return '原图安全边界待核实，暂不可派发'
  if (ws.capabilities?.pose_navigation === false) return ws.controller_unconfirmed
    ? '网页围挡未在底盘确认生效，已拦截派发' : '此图暂不可派发，请核实定位'
  return ''
})
const control = useDispatchControl(dining, workspace, mapBlock)
function blockedStop(id: string) {
  return workspace.value?.disabled_pois?.includes(id) ? '实际停靠点已停用或移除' : ''
}
watch(() => control.choosingRoute, async choosing => {
  if (!choosing) return
  mapMode.value = 'navigate'
  await nextTick()
  document.getElementById('destinations')?.scrollIntoView?.({ block: 'nearest' })
  searchInput.value?.focus({ preventScroll: true })
})

function diningCard(venue: DiningVenue): Destination {
  return {
    id: venue.key,
    name: venue.name,
    floor: `${venue.floor}F`,
    dining: true,
    blocked: blockedStop('elevator'),
    number: venue.number,
    stop: formatPoiName('elevator'),
    aliases: diningAliases.value.get(venue.key),
    note: venue.floor === 1 ? '同层步行，沿通道直走看左侧' : `客人自行乘梯至 ${venue.floor} 楼`
  }
}

const customWaypoints = computed(() =>
  (workspace.value?.waypoints ?? []).filter(w => w.source === 'custom' && w.enabled)
)
const nativeWaypoints = computed(() =>
  (workspace.value?.waypoints ?? []).filter(w => w.source === 'builtin' && !w.poi_id && w.enabled && w.category !== 'ops')
)

const rooms = computed(() => dining.value.filter(v => v.number !== null))
const roomFilter = computed(() => normalizeQuery(roomQuery.value))
const allGroups = computed(() => {
  const groups: DestinationGroup[] = []
  if (customWaypoints.value.length) groups.push({
    zone: '自定义导航点', kind: 'poi',
    items: customWaypoints.value.map(wp => {
      const task = wp.arrival
      const summary = task ? [task.speech && '语音', task.expression && '表情', task.gesture && '动作'].filter(Boolean).join(' + ') || '静默到点' : '默认到点提示'
      return { id: wp.id, name: wp.name, floor: currentMap.value ? '1F' : '仅编辑', waypoint: wp,
        stop: wp.name, note: [summary, wp.note].filter(Boolean).join(' · '), aliases: [wp.note || ''] }
    })
  })
  if (nativeWaypoints.value.length) groups.push({
    zone: '原图导航点', kind: 'poi',
    items: nativeWaypoints.value.map(wp => ({
      id: wp.id, name: wp.name, floor: currentMap.value ? '1F' : '仅编辑', waypoint: wp,
      stop: wp.name, note: wp.note || '原图导航点', aliases: [wp.note || '']
    }))
  })
  if (workspace.value && (!currentMap.value || workspace.value.hotel_catalog_available === false)) return groups
  const remaining = new Set(pois.value)
  function addPois(zone: string, ...categories: string[]) {
    const items: Destination[] = []
    for (const p of remaining) {
      if (categories.length && !categories.includes(p.category)) continue
      remaining.delete(p)
      const stop = p.poi_id === 'hecheng' ? '走廊入口' : formatPoiName(p.colocated_with || p.poi_id)
      items.push({
        id: p.poi_id,
        name: p.name_zh,
        floor: p.floor,
        stop,
        note: poiNote(p),
        blocked: blockedStop(p.colocated_with || p.poi_id),
        colocatedWith: p.colocated_with,
        aliases: poiAliases(p)
      })
    }
    if (items.length) groups.push({ zone, kind: 'poi', items })
  }
  addPois('礼宾接待', 'origin', 'service')
  const venues = dining.value.filter(v => v.number === null)
  if (venues.length) groups.push({ zone: '餐饮带路', kind: 'dining', items: venues.map(diningCard) })
  if (rooms.value.length) groups.push({ zone: '指定包厢', kind: 'rooms', items: rooms.value.map(diningCard) })
  addPois('会宴与公共设施', 'event', 'facility')
  addPois('大堂交通', 'transit')
  addPois('其他点位')
  return groups
})

const { query, normalizedQuery, scope, grouped, tabs, selectScope, selected, recentTimes, recentAvailable, favoriteIds, toggleFavorite } = useDestinationList(allGroups)
function physicalStop(item: Destination) {
  return item.dining ? 'elevator' : item.colocatedWith || item.id
}
const mapHighlight = computed(() => {
  if (mapMode.value !== 'navigate') return ''
  if (highlightedPoi.value) return highlightedPoi.value
  if (normalizedQuery.value && selected.value.length === 1) return physicalStop(selected.value[0])
  const task = activeTask.value
  if (!currentMap.value || task?.kind !== 'nav' || (task.map_id && task.map_id !== workspace.value?.map_id)) return ''
  if (control.returning) return 'welcome_origin'
  return task.custom_label ? control.activeDestinationId : task.target_poi || control.activePoiId
})
const catalogNotice = computed(() => {
  if (workspace.value && !currentMap.value) return ''
  if (loading.value) return '正在读取目的地目录。'
  if (loadError.value) return '目的地目录载入失败，请在右侧重新载入。'
  return allGroups.value.length ? '' : '目录中暂无可派发的宾客目的地。'
})
const dispatchGroups = computed(() => {
  if (!grouped.value) {
    return [{
      zone: normalizedQuery.value ? '搜索结果' : scope.value === 'recent' ? '最近派发' : '常用点位',
      kind: 'filtered',
      items: selected.value
    }]
  }
  return allGroups.value.map(group => group.kind !== 'rooms' ? group : {
    ...group,
    items: roomFilter.value
      ? group.items.filter(item => matchesDestination(item, roomFilter.value))
      : showAllRooms.value ? group.items : []
  })
})

const searchInput = ref<HTMLInputElement>()
function clearSearch() {
  query.value = ''
  roomQuery.value = ''
  void nextTick(() => searchInput.value?.focus())
}
watch(normalizedQuery, value => {
  highlightedPoi.value = ''
  if (value) roomQuery.value = ''
})

function poiAliases(p: PoiItem) {
  return [p.name_en, p.guide_name_zh, ...(p.guide_targets || []), ...(p.voice_triggers || [])]
    .filter((text): text is string => typeof text === 'string' && !!text)
}

function poiNote(poi: PoiItem): string {
  if (poi.poi_id === 'niandai' && poi.colocated_with === 'restroom') return '从停靠点直走至道路尽头后右转'
  return POI_META_MAP[poi.poi_id]?.note || poi.guide_name_zh || '一楼大堂礼宾导览点位'
}

async function loadCatalog() {
  loading.value = true
  loadError.value = ''
  try {
    const cat = await api.getCatalog()
    if (!Array.isArray(cat.pois) || (cat.dining !== undefined && !Array.isArray(cat.dining))) {
      throw new Error('未读取到完整的目的地目录')
    }
    pois.value = cat.pois.filter(p => p.category !== 'ops' && p.poi_id !== 'charging_station'
      && !(cat.dining && p.poi_id === 'restaurant'))
    diningAliases.value = new Map(cat.pois.filter(p => p.category === 'dining').map(p => [p.poi_id, poiAliases(p)]))
    dining.value = cat.dining ?? []
    gestures.value = (cat.gestures || []).filter(item => item.kind === 'action')
    expressions.value = (cat.head_screen || []).filter(item => item.asset_id.startsWith('hotel_expr_'))
  } catch (err) {
    loadError.value = formatApiError(err)
  } finally {
    loading.value = false
  }
}

let mapRead = 0
function clearDraft() {
  highlightedPoi.value = ''
  pickedCoord.value = null
  editingWaypoint.value = null
  draftZonePoints.value = []
  mapEditorRef.value?.clearForm()
}
async function loadMapWorkspace(id = selectedMap.value, refreshList = true) {
  if (mapBusy.value) return
  const ticket = ++mapRead
  mapLoading.value = true
  mapError.value = ''
  raster.value = 'loading'
  clearDraft()
  control.leaveReroute()
  control.autoReturn = false
  selectedMap.value = id
  workspace.value = null
  if (refreshList) {
    mapListError.value = ''
    try {
      const list = await api.getRobotMaps()
      if (ticket !== mapRead) return
      if (!Array.isArray(list.maps)) throw new Error('未获取到地图列表')
      mapListError.value = list.notice || ''
      mapChoices.value = list.maps
      if (!id) id = list.active_map_id || list.maps.find(m => m.available)?.map_id || ''
      selectedMap.value = id
    } catch (err) {
      if (ticket !== mapRead) return
      mapListError.value = formatApiError(err)
      mapChoices.value = []
    }
  }
  try {
    const ws = await api.getMapWorkspace(id)
    if (ticket !== mapRead) return
    if (!ws?.image_url || !ws.map_id || !ws.map_revision || !Array.isArray(ws.waypoints) || !Array.isArray(ws.zones)
        || !Array.isArray(ws.origin) || ![ws.origin[0], ws.origin[1]].every(Number.isFinite)
        || ![ws.width, ws.height, ws.resolution].every(n => Number.isFinite(n) && n > 0)) {
      throw new Error('没有可核实的地图数据，请刷新地图列表')
    }
    if (id && id !== ws.map_id) throw new Error('返回的底图与所选地图不一致')
    selectedMap.value = ws.map_id
    workspace.value = ws
    if (!mapChoices.value.some(m => m.map_id === ws.map_id)) {
      mapChoices.value.push({ map_id: ws.map_id, map_name: ws.map_name, active: currentMap.value,
        source: ws.source, available: ws.capabilities?.editable !== false })
    }
    if (ws.capabilities?.editable === false) mapMode.value = 'navigate'
    else if (ws.active_map_id !== ws.map_id && mapMode.value === 'navigate') mapMode.value = 'waypoint'
    query.value = ''
    roomQuery.value = ''
    selectScope('all')
  } catch (err) {
    if (ticket === mapRead) mapError.value = formatApiError(err)
  } finally {
    if (ticket === mapRead) mapLoading.value = false
  }
}
function selectMap(event: Event) {
  const id = (event.target as HTMLSelectElement).value
  if (id !== selectedMap.value) void loadMapWorkspace(id, false)
}
async function editMap(run: (ws: MapWorkspace) => Promise<{ workspace: MapWorkspace; message: string }>, resetDraft = false) {
  const ws = workspace.value
  if (!ws || mapLoading.value || mapBusy.value || raster.value !== 'ready' || ws.capabilities?.editable === false) return
  mapBusy.value = true
  try {
    const result = await run(ws)
    if (result.workspace?.map_id !== ws.map_id || !result.workspace.map_revision) throw new Error('保存回执与所选地图不符，请刷新核实')
    if (ws.image_url !== result.workspace.image_url) raster.value = 'loading'
    workspace.value = result.workspace
    if (resetDraft) clearDraft()
    showToast(result.message, 'info')
  } catch (err) {
    showToast(formatApiError(err), 'error')
  } finally {
    mapBusy.value = false
  }
}
function handleSaveWaypoint({ id, ...body }: MapWaypointInput & { id?: string }) {
  return editMap(async ws => {
    const res = id ? await api.updateMapWaypoint(id, body, ws) : await api.createMapWaypoint(body, ws)
    return { ...res, message: `已${id ? '更新' : '添加'}导航点「${res.waypoint.name}」` }
  }, true)
}
function handleToggleWaypoint(wp: MapWaypoint) {
  return editMap(async ws => {
    const res = await api.updateMapWaypoint(wp.id, { enabled: !wp.enabled }, ws)
    return { ...res, message: `${wp.name}已${res.waypoint.enabled ? '启用' : '停用'}` }
  }, editingWaypoint.value?.id === wp.id)
}
function handleDeleteWaypoint(wp: MapWaypoint) {
  return editMap(async ws => ({ ...await api.deleteMapWaypoint(wp.id, ws), message: `已移除导航点「${wp.name}」` }),
    editingWaypoint.value?.id === wp.id)
}
function handleSaveZone(payload: { name: string; zone_type: 'wall' | 'forbidden'; points: MapPoint[] }) {
  return editMap(async ws => {
    const res = await api.createMapZone(payload, ws)
    return { ...res, message: `已保存${payload.zone_type === 'wall' ? '虚拟墙' : '禁行区'}「${res.zone.name}」` }
  }, true)
}
function handleToggleZone(z: MapZone) {
  return editMap(async ws => {
    const res = await api.updateMapZone(z.id, { enabled: !z.enabled }, ws)
    return { ...res, message: `${z.name}已${res.zone.enabled ? '启用' : '停用'}` }
  })
}
function handleDeleteZone(z: MapZone) {
  return editMap(async ws => ({ ...await api.deleteMapZone(z.id, ws), message: `已移除「${z.name}」` }))
}
function handleResetMap() {
  return editMap(async ws => ({ workspace: await api.resetMapWorkspace(ws), message: `已恢复「${ws.map_name}」底图默认设置` }), true)
}
async function handleExportTopology() {
  const ws = workspace.value
  if (!ws || mapBusy.value) return
  mapBusy.value = true
  try {
    const data = await api.exportMapTopology(ws)
    if (data.map_id !== ws.map_id) throw new Error('导出地图与所选地图不一致')
    const blob = new Blob([JSON.stringify(data.topology_info, null, 2) + '\n'], { type: 'application/json;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `topology_info-${data.map_id}.json`
    a.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    showToast('已导出 A3-Ultra 标准拓扑 JSON', 'info')
  } catch (err) {
    showToast(formatApiError(err), 'error')
  } finally {
    mapBusy.value = false
  }
}
watch(zoneDrawType, () => { draftZonePoints.value = [] })
watch(mapMode, next => {
  if (next !== 'zone') draftZonePoints.value = []
  if (next !== 'waypoint') {
    editingWaypoint.value = null
    pickedCoord.value = null
  }
})

const taskOutOfView = ref(false)
const toolbar = ref<HTMLElement | null>(null)
const noticeHeight = ref(0)
const shortcutHeight = ref(0)
const shortcutLabel = computed(() => {
  if (control.stopPending) return formatRobotMode(control.navPhase)
  if (motionBlock.value) return motionBlock.value
  if (control.guideControl) return `${formatRobotMode(control.navPhase)} · ${activeTask.value?.dining_name || control.waitDestination}`
  return '查看任务与安全'
})
let observer: IntersectionObserver | undefined
let bannerObserver: ResizeObserver | undefined
function jumpToTask() {
  const panel = document.getElementById('dispatch-task')
  if (!panel) return
  const offset = Math.max(128, (toolbar.value?.getBoundingClientRect().bottom || 0) + 12)
  panel.style.scrollMarginTop = `${offset}px`
  panel.scrollIntoView?.({ block: 'start' })
  panel.focus({ preventScroll: true })
}
function observeActions() {
  // The fixed shortcut is not part of the banner's
  // height. Reserve its actual (possibly wrapped) height above the sticky map.
  noticeHeight.value = Math.ceil(toolbar.value?.parentElement?.getBoundingClientRect().height || 0)
  shortcutHeight.value = Math.ceil(toolbar.value?.getBoundingClientRect().height || 0)
  const marker = document.getElementById('route-controls-start')
  if (!marker || typeof window.IntersectionObserver !== 'function') return
  const top = Math.ceil(toolbar.value?.getBoundingClientRect().top || 68) + 4
  observer?.disconnect()
  observer = new IntersectionObserver(([entry]) => {
    taskOutOfView.value = !entry.isIntersecting && entry.boundingClientRect.bottom <= (entry.rootBounds?.top ?? top)
  }, { rootMargin: `-${top}px 0px 0px` })
  observer.observe(marker)
}
onMounted(() => {
  void loadCatalog()
  void loadMapWorkspace()
  toolbar.value = document.getElementById('dispatch-toolbar')
  observeActions()
  const banner = toolbar.value?.parentElement
  if (banner && typeof window.ResizeObserver === 'function') {
    bannerObserver = new ResizeObserver(observeActions)
    bannerObserver.observe(banner)
    if (toolbar.value) bannerObserver.observe(toolbar.value)
  }
})
onUnmounted(() => {
  mapRead++
  observer?.disconnect()
  bannerObserver?.disconnect()
})
</script>

<template>
  <div class="space-y-3.5" data-testid="dispatch-view" :style="{
    '--dispatch-notices-height': `${noticeHeight}px`, '--dispatch-bars-height': `${noticeHeight + shortcutHeight}px`
  }">
    <!-- Minimal top bar with secondary drawers -->
    <header class="nanhu-card flex flex-wrap items-center justify-between gap-2 px-3 py-3 sm:gap-3 sm:px-5">
      <div class="flex w-full min-w-0 flex-wrap items-center gap-2 sm:w-auto sm:gap-2.5">
        <span class="hidden h-8 w-8 items-center justify-center rounded-xl bg-nanhu-mist text-nanhu-jade sm:flex">
          <Compass class="h-4 w-4" />
        </span>
        <h1 class="panel-heading max-sm:sr-only">地图带路调度</h1>
        <label class="inline-flex min-w-0 flex-1 items-center gap-2 text-xs font-semibold text-nanhu-ink-muted sm:flex-none">
          <span class="shrink-0"><span class="max-[359px]:sr-only">机器人</span>地图</span>
          <select :value="selectedMap" data-testid="robot-map-select" aria-label="选择机器人地图" :disabled="mapBusy || !mapChoices.length"
            :title="workspace && workspace.map_name !== workspace.map_id ? `${workspace.map_name} · ${workspace.map_id}` : workspace?.map_id"
            class="h-10 w-full min-w-0 truncate rounded-xl border border-nanhu-border bg-white px-2 text-[13px] font-semibold text-nanhu-jade sm:w-[min(40vw,280px)]" @change="selectMap">
            <option v-if="!mapChoices.length" value="">{{ mapLoading ? '正在读取…' : '暂无地图列表' }}</option>
            <option v-for="entry in mapChoices" :key="entry.map_id" :value="entry.map_id" :disabled="!entry.available && !entry.active">
              {{ entry.map_name }}{{ entry.map_name === entry.map_id ? '' : ` · ${entry.map_id}` }}{{ !entry.available ? '（缺少底图）' : entry.active && entry.map_id !== selectedMap ? '（当前定位）' : '' }}
            </option>
          </select>
        </label>
        <button type="button" data-testid="refresh-robot-maps" class="grid h-10 w-10 place-items-center rounded-xl border border-nanhu-border text-nanhu-jade hover:bg-nanhu-mist"
          :disabled="mapLoading || mapBusy" aria-label="刷新机器人地图" title="刷新机器人地图" @click="loadMapWorkspace()">
          <RefreshCw class="h-4 w-4" :class="{ 'animate-spin': mapLoading }" />
        </button>
        <span v-if="workspace" data-testid="selected-map-status" class="hidden rounded-md px-2 py-1 text-xs font-semibold sm:inline"
          :class="currentMap && !mapBlock ? 'bg-nanhu-mist text-nanhu-jade' : 'bg-amber-50 text-amber-900'">
          {{ mapStatus }}
        </span>
      </div>

      <div class="flex flex-wrap items-center gap-2 max-sm:w-full" role="tablist" aria-label="安全与伴随抽屉">
        <span v-if="workspace" class="mr-auto rounded-md px-2 py-1 text-xs font-semibold sm:hidden"
          :class="currentMap && !mapBlock ? 'bg-nanhu-mist text-nanhu-jade' : 'bg-amber-50 text-amber-900'">{{ mapStatus }}</span>
        <button
          type="button"
          role="tab"
          data-testid="dispatch-tab-whitelist"
          :aria-selected="activeDrawer === 'whitelist'"
          class="inline-flex min-h-10 items-center gap-1.5 rounded-xl border px-3 text-xs font-semibold transition max-[379px]:gap-1 max-[379px]:px-2"
          :class="activeDrawer === 'whitelist' ? 'border-nanhu-jade bg-nanhu-jade text-white' : 'border-nanhu-border bg-white text-nanhu-jade hover:border-nanhu-jade hover:bg-nanhu-mist/60'"
          @click="activeDrawer = activeDrawer === 'whitelist' ? null : 'whitelist'"
        >
          <ShieldCheck class="h-3.5 w-3.5" />
          <span>楼层限权</span>
        </button>
        <button
          type="button"
          role="tab"
          data-testid="dispatch-tab-checkin"
          :aria-selected="activeDrawer === 'checkin'"
          class="relative inline-flex min-h-10 items-center gap-1.5 rounded-xl border px-3 text-xs font-semibold transition max-[379px]:gap-1 max-[379px]:px-2"
          :class="activeDrawer === 'checkin' ? 'border-nanhu-jade bg-nanhu-jade text-white' : 'border-nanhu-border bg-white text-nanhu-jade hover:border-nanhu-jade hover:bg-nanhu-mist/60'"
          @click="activeDrawer = activeDrawer === 'checkin' ? null : 'checkin'"
        >
          <CreditCard class="h-3.5 w-3.5" />
          <span>自助入住</span>
          <span v-if="checkinAttention" class="h-2 w-2 rounded-full bg-nanhu-cinnabar" aria-label="有活跃入住伴随或隐私锁"></span>
        </button>
      </div>
    </header>

    <p v-if="mapListError && !mapLoading" role="status" class="text-xs text-nanhu-gold-dark">{{ mapListError }}</p>
    <p v-if="workspace && (!currentMap || workspace.controller_unconfirmed || workspace.hotel_catalog_available === false)" data-testid="map-scope-note" class="rounded-xl border border-amber-200 bg-amber-50 px-4 py-2 text-xs leading-5 text-amber-900">
      <template v-if="!currentMap && workspace.active_map_id !== workspace.map_id">仅编辑「{{ workspace.map_name }}」的点位和围挡，不切换机器人定位。此图不可派发。</template>
      <template v-else-if="!currentMap">机器人当前定位地图待核实，请刷新地图列表。核实前仅可编辑。</template>
      <template v-else-if="workspace.hotel_catalog_available === false">当前地图未绑定酒店目的地，仅显示本图点位。迎宾点返航不可用。</template>
      <template v-if="workspace.controller_unconfirmed"> 网页围挡未同步到底盘。{{ snapshot.mock ? '仅供模拟预检。' : '已拦截此图上的实际派发。' }}</template>
    </p>
    <div class="grid grid-cols-1 items-start gap-3.5 lg:grid-cols-[minmax(0,3fr)_minmax(340px,2fr)] lg:grid-rows-[auto_1fr]">
      <DispatchTaskPanel class="lg:col-start-2 lg:row-start-1" :control="control" :dining="dining" :pois="pois" :workspace="workspace" :catalog-notice="catalogNotice" />
      <LobbyMapCanvas
        ref="mapCanvasRef"
        class="dispatch-map min-w-0 lg:sticky lg:col-start-1 lg:row-span-2 lg:row-start-1"
        :busy="mapBusy"
        :current-map="currentMap"
        :position="robotPosition.marker"
        :picked-coord="pickedCoord"
        :workspace="workspace"
        :loading="mapLoading"
        :error="mapError"
        v-model:mode="mapMode"
        :control="control"
        :highlighted-poi="mapHighlight"
        :selected-waypoint-id="editingWaypoint?.id"
        :zone-draw-type="zoneDrawType"
        :draft-zone-points="draftZonePoints"
        @retry="loadMapWorkspace()"
        @raster-state="state => { raster = state }"
        @pick-waypoint-coord="pt => { pickedCoord = pt }"
        @select-waypoint="wp => { editingWaypoint = wp; pickedCoord = null }"
        @add-zone-point="pt => { draftZonePoints = [...draftZonePoints, pt] }"
        @undo-zone-point="draftZonePoints = draftZonePoints.slice(0, -1)"
        @finish-zone="mapEditorRef?.submitZone()"
        @cancel-zone="draftZonePoints = []"
      />

      <!-- Edit mode sidebar -->
      <MapEditorPanel
        v-if="mapMode !== 'navigate' && workspace"
        ref="mapEditorRef"
        :key="workspace.map_id"
        class="min-w-0 lg:col-start-2"
        :expressions="expressions"
        :gestures="gestures"
        @clear-selection="editingWaypoint = null; pickedCoord = null"
        :workspace="workspace"
        :mode="mapMode"
        :busy="mapBusy || raster !== 'ready'"
        :picked-coord="pickedCoord"
        :editing-waypoint="editingWaypoint"
        v-model:zone-draw-type="zoneDrawType"
        :draft-zone-points="draftZonePoints"
        @save-waypoint="handleSaveWaypoint"
        @toggle-waypoint="handleToggleWaypoint"
        @delete-waypoint="handleDeleteWaypoint"
        @select-waypoint="wp => { editingWaypoint = wp; pickedCoord = null }"
        @locate-point="pt => mapCanvasRef?.focusWorldPoint(pt.x, pt.y)"
        @save-zone="handleSaveZone"
        @toggle-zone="handleToggleZone"
        @delete-zone="handleDeleteZone"
        @cancel-zone="draftZonePoints = []"
        @reset-defaults="handleResetMap"
        @export-topology="handleExportTopology"
      />

      <!-- Navigate mode sidebar: Destinations & quick dispatch -->
      <aside v-else id="destinations" tabindex="-1" class="nanhu-card flex max-h-[740px] min-w-0 flex-col overflow-hidden lg:col-start-2" aria-labelledby="dispatch-heading">
        <div class="border-b border-nanhu-border bg-[#fbfcfc] p-3.5 space-y-2.5">
          <div class="flex items-center justify-between gap-2">
            <h2 id="dispatch-heading" class="text-sm font-semibold text-nanhu-jade">{{ control.choosingRoute ? '选择新路线' : '目的地快派' }}</h2>
            <button v-if="control.choosingRoute" type="button" class="rounded-lg bg-nanhu-mist px-3 py-2 text-xs font-semibold text-nanhu-jade" @click="control.leaveReroute">退出改道</button>
            <span v-else class="text-xs text-nanhu-ink-muted">仅 1F 带路</span>
          </div>
          <div v-if="!loadError && !loading && allGroups.length" class="space-y-2">
            <div class="relative">
              <Search class="pointer-events-none absolute left-3 top-3.5 h-4 w-4 text-nanhu-jade" />
              <input
                ref="searchInput"
                v-model="query"
                type="search"
                aria-label="搜索全部目的地"
                autocomplete="off"
                placeholder="搜索目的地、楼层或包厢编号"
                class="destination-search h-11 w-full rounded-xl border border-nanhu-border bg-white pl-9 pr-11 text-sm text-nanhu-ink focus:border-nanhu-jade focus:outline-none"
                @keydown.esc.prevent="clearSearch"
              />
              <button
                v-if="query"
                class="absolute right-0 top-0 flex h-11 w-11 items-center justify-center rounded-lg text-nanhu-ink-muted"
                aria-label="清除搜索"
                @click="clearSearch"
              >
                <X class="h-3.5 w-3.5" />
              </button>
            </div>
            <div class="scope-tabs" role="group" aria-label="目的地范围">
              <button
                v-for="t in tabs"
                :key="t.key"
                :data-testid="`scope-${t.key}`"
                :aria-pressed="scope === t.key"
                :aria-label="t.label"
                @click="selectScope(t.key)"
              >
                <component :is="t.key === 'all' ? LayoutGrid : t.key === 'favorites' ? Star : History" class="h-3.5 w-3.5" />
                {{ t.label }}<span class="tabular-nums">{{ t.count }}</span>
              </button>
            </div>
          </div>
        </div>

        <div class="min-h-0 flex-1 space-y-3.5 overflow-y-auto p-3.5">
          <div v-if="!control.canDispatch" role="status" class="rounded-lg bg-nanhu-paper px-3 py-2 text-xs text-nanhu-ink-muted">
            {{ motionBlock || mapBlock || (control.waitingGuest ? '原路线已保留，可继续或改带新路线。' : '已有任务执行中，任务结束后可派发。') }}
          </div>

          <div
            v-if="loadError"
            role="alert"
            class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash px-3 py-2 text-xs text-nanhu-cinnabar"
          >
            <span class="inline-flex items-center gap-1.5 font-medium">
              <AlertTriangle class="h-3.5 w-3.5 shrink-0" />目录载入失败：{{ loadError }}
            </span>
            <button type="button" class="rounded-lg bg-nanhu-jade px-2.5 py-1 font-semibold text-white" @click="loadCatalog">重新载入</button>
          </div>

          <div v-else-if="loading" class="py-10 text-center text-xs text-nanhu-ink-muted">正在载入目的地…</div>

          <template v-else-if="allGroups.length">
            <label v-if="currentMap && (customWaypoints.length || nativeWaypoints.length) && workspace?.welcome_origin_available !== false" class="flex min-h-10 items-center gap-2 rounded-lg bg-nanhu-mist/60 px-3 text-xs text-nanhu-jade">
              <input v-model="control.autoReturn" type="checkbox" data-testid="waypoint-auto-return" class="h-4 w-4 accent-nanhu-jade" />
              {{ nativeWaypoints.length ? '原图及自定义点到点后返回迎宾点' : '自定义点到点任务完成后返回迎宾点' }}
            </label>
            <div v-for="group in dispatchGroups" :key="group.zone" class="space-y-1.5">
              <div class="flex flex-wrap items-center gap-2">
                <h3 class="text-xs font-semibold text-nanhu-gold-dark">{{ group.zone }}</h3>
                <template v-if="group.kind === 'rooms'">
                  <label class="relative min-w-28 flex-1">
                    <Search class="pointer-events-none absolute left-2 top-2.5 h-3.5 w-3.5 text-nanhu-ink-muted" />
                    <input
                      v-model="roomQuery"
                      type="search"
                      aria-label="按名称或编号查找包厢"
                      placeholder="包厢名或编号"
                      class="h-8 w-full rounded-lg border border-nanhu-border pl-7 pr-2 text-xs text-nanhu-ink focus:border-nanhu-jade focus:outline-none"
                    />
                  </label>
                  <button
                    type="button"
                    class="h-8 rounded-lg border border-nanhu-border bg-white px-2 text-[11px] font-medium text-nanhu-jade hover:bg-nanhu-mist"
                    :aria-expanded="!!roomFilter || showAllRooms"
                    @click="showAllRooms = !roomFilter && !showAllRooms; roomQuery = ''"
                  >
                    {{ roomFilter ? '清除' : showAllRooms ? '收起' : `展开 ${rooms.length}` }}
                  </button>
                </template>
                <span v-else class="rounded-full bg-nanhu-paper px-1.5 py-0.5 text-[10px] font-medium tabular-nums text-nanhu-ink-muted">
                  {{ group.items.length }}
                </span>
              </div>

              <p v-if="group.kind === 'dining'" class="text-[11px] leading-4 text-nanhu-ink-muted">
                机器人只带到一楼电梯通道口，随后由宾客乘梯或步行。
              </p>
              <p v-if="group.kind === 'rooms' && roomFilter && !group.items.length" role="status" class="text-xs text-nanhu-ink-muted">
                没有匹配的包厢，请核对名称或编号。
              </p>
              <p v-if="scope === 'recent' && !recentAvailable" role="status" class="text-xs leading-5 text-nanhu-gold-dark">
                最近派发记录待核实。
              </p>

              <div v-if="group.items.length" class="space-y-1.5">
                <div
                  v-for="item in group.items"
                  :key="item.id"
                  :data-testid="item.waypoint ? `goto-custom-${item.id}` : undefined"
                  @mouseenter="highlightedPoi = physicalStop(item)"
                  @mouseleave="highlightedPoi = ''"
                  @focusin="highlightedPoi = physicalStop(item)"
                  @focusout="highlightedPoi = ''"
                >
                  <DestinationCard
                    :item="item"
                    :control="control"
                    :favorite="favoriteIds.includes(item.id)"
                    :recent-time="scope === 'recent' ? recentTimes.get(item.id) : undefined"
                    @favorite="toggleFavorite"
                  />
                </div>
              </div>

              <div
                v-else-if="group.kind === 'filtered' && (scope !== 'recent' || recentAvailable)"
                role="status"
                class="rounded-xl border border-dashed border-nanhu-celadon bg-nanhu-paper/60 p-4 text-center text-xs leading-5 text-nanhu-ink-muted"
              >
                <p>{{ normalizedQuery ? '没有匹配的目的地' : scope === 'favorites' ? '点击星标即可收藏常用点位' : '暂无已确认的派发记录' }}</p>
                <button class="mt-1 font-semibold text-nanhu-jade underline" @click="selectScope('all')">查看全部</button>
              </div>
            </div>
          </template>
          <p v-else class="py-6 text-center text-xs text-nanhu-ink-muted">暂无可派发的宾客目的地</p>
        </div>
      </aside>
    </div>

    <SupplyDialog v-if="control.reroute" title="确认改带新路线" @close="control.reroute = null">
      <div class="space-y-4 leading-6">
        <p>机器人已暂停{{ control.returning ? '返航' : '带路' }}。新路线通过预检并获接收后，将替换前往「{{ control.waitDestination }}」的原路线。</p>
        <div class="rounded-xl bg-nanhu-mist px-4 py-3 text-nanhu-jade">
          <strong>新目标 · {{ control.reroute.name }}</strong>
          <p>实际停靠 · 1F {{ control.reroute.stop }}</p>
          <p v-if="control.reroute.returnAfterArrival !== undefined" data-testid="reroute-return-policy">
            {{ control.reroute.returnAfterArrival ? '到点任务完成后复检并返回迎宾点' : '到点任务完成后原地停留' }}
          </p>
        </div>
        <p v-if="!control.canDispatch || control.rerouteExpired" role="status" class="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-900">
          {{ motionBlock || mapBlock || '安全状态已刷新，原路线仍保留。请重新核对目标后再确认。' }}
        </p>
        <div class="flex flex-wrap justify-end gap-2">
          <button type="button" class="min-h-11 rounded-xl border border-nanhu-border px-4" @click="control.leaveReroute">保留原路线</button>
          <button v-if="control.rerouteExpired" type="button" data-testid="reroute-review" class="min-h-11 rounded-xl border border-nanhu-jade px-4 font-semibold text-nanhu-jade disabled:opacity-50"
            :disabled="!control.canDispatch" @click="control.reviewReroute">重新核对目标</button>
          <button v-else type="button" data-testid="reroute-confirm" class="min-h-11 rounded-xl bg-nanhu-jade px-4 font-semibold text-white disabled:opacity-50"
            :disabled="!control.canDispatch" @click="control.confirmReroute">确认改带</button>
        </div>
      </div>
    </SupplyDialog>

    <!-- Right slide drawer: Floor Access -->
    <PmsSlideDrawer
      :open="activeDrawer === 'whitelist'"
      keep-safety-controls
      title="楼层通行管理"
      testid="dispatch-drawer-whitelist"
      @close="activeDrawer = null"
    >
      <template #header-extra>
        <div class="flex flex-wrap items-center gap-2 pt-1 text-xs font-medium">
          <span class="inline-flex items-center gap-1.5 rounded-full bg-nanhu-mist px-2.5 py-1 text-nanhu-jade">
            <span class="h-1.5 w-1.5 rounded-full bg-emerald-600"></span>1F 安全锁定
          </span>
          <span class="inline-flex items-center gap-1.5 rounded-full bg-amber-50 px-2.5 py-1 text-nanhu-gold-dark">
            <span class="h-1.5 w-1.5 rounded-full bg-amber-500"></span>梯控未接入 · 门禁离线模拟
          </span>
        </div>
      </template>
      <FloorAccess />
    </PmsSlideDrawer>

    <!-- Right slide drawer: Self Check-in Companion -->
    <PmsSlideDrawer
      :open="activeDrawer === 'checkin'"
      keep-safety-controls
      title="自助入住伴随"
      subtitle="一楼自助机引导与隐私运动锁"
      testid="dispatch-drawer-checkin"
      @close="activeDrawer = null"
    >
      <CheckinCompanion :visible="activeDrawer === 'checkin'" :destination="control.waitDestination" />
    </PmsSlideDrawer>

    <!-- Sticky stop/status shortcut when scrolled past the top task bar -->
    <Teleport v-if="toolbar" to="#dispatch-toolbar">
      <div
        v-if="taskOutOfView"
        class="pointer-events-auto mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-2 rounded-xl border border-nanhu-border bg-white/95 px-3 py-1 text-xs shadow-lg backdrop-blur-sm"
        :class="stopUnconfirmed || estopActive ? 'border-nanhu-cinnabar/50 text-nanhu-cinnabar' : 'text-nanhu-ink'"
      >
        <button
          type="button"
          aria-label="查看任务与安全"
          class="inline-flex min-h-10 min-w-0 flex-1 items-center gap-1.5 font-semibold"
          @click="jumpToTask"
        >
          <ArrowUp class="h-3.5 w-3.5 shrink-0" />
          <span class="truncate">{{ shortcutLabel }}</span>
        </button>
        <button
          v-if="control.guideControl && !control.waitingGuest"
          type="button"
          :disabled="!control.canChangeGuide"
          class="inline-flex h-10 shrink-0 items-center gap-1 rounded-lg bg-nanhu-cinnabar px-3 font-semibold text-white disabled:opacity-50"
          @click="control.changeGuide"
        >
          <PauseCircle class="h-3.5 w-3.5" />{{ control.guideLabel }}
        </button>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
@media (min-width: 1024px) {
  .dispatch-map {
    top: calc(5rem + var(--dispatch-bars-height));
    height: clamp(440px, min(100dvh - 210px, 100dvh - 6rem - var(--dispatch-bars-height)), 860px);
  }
}
.destination-search::-webkit-search-cancel-button {
  display: none;
}
.scope-tabs {
  @apply grid grid-cols-3 gap-1 rounded-xl bg-nanhu-paper p-1;
}
.scope-tabs button {
  @apply inline-flex min-h-10 items-center justify-center gap-1 rounded-lg px-1.5 text-xs font-medium text-nanhu-ink-muted transition hover:text-nanhu-jade;
}
.scope-tabs button[aria-pressed="true"] {
  @apply bg-white font-semibold text-nanhu-jade shadow-sm;
}
.scope-tabs button span {
  @apply rounded-full bg-nanhu-mist px-1.5 text-[10px] leading-4;
}
</style>
