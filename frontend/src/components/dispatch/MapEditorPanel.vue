<script setup lang="ts">
import {
  Download,
  Eye,
  EyeOff,
  MapPin,
  Pencil,
  RotateCcw,
  ShieldBan,
  Trash2
} from 'lucide-vue-next'
import { computed, reactive, ref, watch } from 'vue'
import SupplyDialog from '@/components/SupplyDialog.vue'
import type { MapMode } from './LobbyMapCanvas.vue'
import type { CatalogItem, HeadScreenAsset, MapPoint, MapWaypoint, MapWaypointInput, MapWorkspace, MapZone, WaypointArrival } from '@/services/api'

const props = defineProps<{
  workspace: MapWorkspace | null
  mode: MapMode
  busy: boolean
  gestures: CatalogItem[]
  expressions: HeadScreenAsset[]
  pickedCoord: MapPoint | null
  editingWaypoint: MapWaypoint | null
  zoneDrawType: 'wall' | 'forbidden'
  draftZonePoints: MapPoint[]
}>()

const emit = defineEmits<{
  'update:zoneDrawType': [t: 'wall' | 'forbidden']
  'save-waypoint': [payload: MapWaypointInput & { id?: string }]
  'clear-selection': []
  'toggle-waypoint': [wp: MapWaypoint]
  'delete-waypoint': [wp: MapWaypoint]
  'select-waypoint': [wp: MapWaypoint]
  'locate-point': [pt: MapPoint]
  'save-zone': [payload: { name: string; zone_type: 'wall' | 'forbidden'; points: MapPoint[] }]
  'toggle-zone': [z: MapZone]
  'delete-zone': [z: MapZone]
  'cancel-zone': []
  'reset-defaults': []
  'export-topology': []
}>()

const wpForm = reactive({
  id: '' as string,
  name: '',
  x: '' as number | '',
  y: '' as number | '',
  yawDeg: 0,
  note: '',
  enabled: true
})
const zoneName = ref('')
const resetConfirmOpen = ref(false)
const remove = ref<MapWaypoint | MapZone | null>(null)
const customTask = ref(false)
const emptyTask = (): WaypointArrival => ({ speech: '', lang: 'zh', expression: '', gesture: '' })
const arrival = reactive<WaypointArrival>(emptyTask())
const canSetTask = computed(() => !wpForm.id || props.editingWaypoint?.source === 'custom')
const fixed = computed(() => ['elevator', 'restroom', 'hecheng'].includes(props.editingWaypoint?.poi_id || ''))
const readOnly = computed(() => props.editingWaypoint?.category === 'ops' || props.busy)
const canSave = computed(() => !readOnly.value && !!wpForm.name.trim() &&
  [wpForm.x, wpForm.y, wpForm.yawDeg].every(Number.isFinite))
const gesture = computed(() => props.gestures.find(item => item.id === arrival.gesture))
const clearance = computed(() => gesture.value?.arrival_clearance_m ?? gesture.value?.clearance_m)
watch(() => props.mode, () => clearForm())
function confirmRemove() {
  const item = remove.value
  if (!item || props.busy) return
  remove.value = null
  if ('zone_type' in item) emit('delete-zone', item)
  else emit('delete-waypoint', item)
}

watch(() => props.editingWaypoint, wp => {
  if (!wp) return
  wpForm.id = wp.id
  wpForm.name = wp.name
  wpForm.x = Number(wp.x.toFixed(3))
  wpForm.y = Number(wp.y.toFixed(3))
  wpForm.yawDeg = Number((Math.atan2(Math.sin(wp.yaw), Math.cos(wp.yaw)) * 180 / Math.PI).toFixed(5))
  wpForm.note = wp.note || ''
  wpForm.enabled = wp.enabled
  customTask.value = !!wp.arrival
  Object.assign(arrival, emptyTask(), wp.arrival || {})
}, { immediate: true })

watch(() => props.pickedCoord, pt => {
  if (!pt || fixed.value || readOnly.value) return
  if (!wpForm.id) {
    wpForm.name = wpForm.name || '新导航点'
  }
  wpForm.x = Number(pt.x.toFixed(3))
  wpForm.y = Number(pt.y.toFixed(3))
})

function clearForm() {
  wpForm.id = ''
  wpForm.name = ''
  wpForm.x = ''
  wpForm.y = ''
  wpForm.yawDeg = 0
  wpForm.note = ''
  wpForm.enabled = true
  customTask.value = false
  Object.assign(arrival, emptyTask())
  zoneName.value = ''
  remove.value = null
  resetConfirmOpen.value = false
}

function startNewWaypoint() {
  clearForm()
  emit('clear-selection')
}

function submitWaypoint() {
  if (!canSave.value) return
  emit('save-waypoint', {
    ...(wpForm.id ? { id: wpForm.id } : {}),
    name: wpForm.name.trim(),
    x: Number(wpForm.x),
    y: Number(wpForm.y),
    yaw: fixed.value && props.editingWaypoint
      ? props.editingWaypoint.yaw
      : Number(((Number(wpForm.yawDeg) * Math.PI) / 180).toFixed(4)),
    note: wpForm.note.trim(),
    enabled: wpForm.enabled,
    ...(canSetTask.value ? { arrival: customTask.value ? { ...arrival, speech: arrival.speech.trim() } : null } : {})
  })
}

function submitZone() {
  const minPts = props.zoneDrawType === 'wall' ? 2 : 3
  if (props.draftZonePoints.length < minPts || props.busy) return
  const fallbackName = props.zoneDrawType === 'wall' ? '自定义虚拟墙' : '自定义禁行区'
  emit('save-zone', {
    name: zoneName.value.trim() || fallbackName,
    zone_type: props.zoneDrawType,
    points: props.draftZonePoints
  })
}

defineExpose({ clearForm, submitZone })
const waypoints = computed(() => props.workspace?.waypoints ?? [])
const zones = computed(() => props.workspace?.zones ?? [])
</script>

<template>
  <div class="nanhu-card flex flex-col overflow-hidden" data-testid="map-editor-panel">
    <div class="border-b border-nanhu-border bg-[#fbfcfc] px-4 py-3">
      <h2 class="flex items-center gap-2 text-sm font-semibold text-nanhu-jade">
        <component :is="mode === 'waypoint' ? MapPin : ShieldBan" class="h-4 w-4" />
        <span>{{ mode === 'waypoint' ? '导航点管理' : '虚拟墙与禁行区' }}</span>
      </h2>
      <p class="mt-1 text-xs leading-5 text-nanhu-ink-muted">
        {{ mode === 'waypoint' ? '在地图上选点或输入坐标，保存到当前所选地图。' : '点击地图连续加点。网页围挡仅用于预检，未同步到底盘时将拦截真机派发。' }}
      </p>
    </div>

    <div class="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 text-xs">
      <!-- Waypoint editor -->
      <template v-if="mode === 'waypoint'">
        <form class="space-y-2.5 rounded-xl border border-nanhu-border bg-nanhu-paper/70 p-3" data-testid="waypoint-form" @submit.prevent="submitWaypoint">
          <div class="flex items-center justify-between">
            <b class="text-nanhu-ink">{{ wpForm.id ? '编辑导航点' : '新增自定义点位' }}</b>
            <button v-if="wpForm.id" type="button" :disabled="busy" class="min-h-8 text-xs text-nanhu-jade hover:underline" @click="startNewWaypoint">改为新增</button>
          </div>
          <p v-if="editingWaypoint?.category === 'ops'" class="text-nanhu-gold-dark">运维点位仅可查看。</p>
          <p v-else-if="fixed" class="text-nanhu-gold-dark">指引站位已经现场标定，坐标和朝向已锁定。</p>
          <fieldset :disabled="readOnly" class="min-w-0 space-y-2.5">
          <label class="block space-y-1">
            <span class="text-[11px] text-nanhu-ink-muted">名称 *</span>
            <input v-model="wpForm.name" required maxlength="48" placeholder="如：茶歇区接待点" class="field" />
          </label>
          <div class="grid grid-cols-2 gap-2">
            <label class="block space-y-1">
              <span class="text-[11px] text-nanhu-ink-muted">X (m)</span>
              <input v-model.number="wpForm.x" type="number" step="any" :readonly="fixed" required placeholder="地图选点或输入" class="field tabular-nums" />
            </label>
            <label class="block space-y-1">
              <span class="text-[11px] text-nanhu-ink-muted">Y (m)</span>
              <input v-model.number="wpForm.y" type="number" step="any" :readonly="fixed" required placeholder="地图选点或输入" class="field tabular-nums" />
            </label>
          </div>
          <div class="grid grid-cols-2 items-end gap-2">
            <label class="block space-y-1">
              <span class="text-[11px] text-nanhu-ink-muted">朝向 (°)</span>
              <input v-model.number="wpForm.yawDeg" type="number" min="-180" max="180" step="any" :readonly="fixed" required class="field tabular-nums" />
            </label>
            <label class="flex h-9 cursor-pointer items-center gap-1.5 text-[11px] text-nanhu-ink">
              <input v-model="wpForm.enabled" type="checkbox" class="accent-nanhu-jade" />启用此点位
            </label>
          </div>
          <label class="block space-y-1">
            <span class="text-nanhu-ink-muted">备注</span>
            <input v-model="wpForm.note" maxlength="120" placeholder="如：宴会厅西侧入口" class="field" />
          </label>
          <div v-if="canSetTask" class="space-y-2 border-t border-nanhu-border pt-2">
            <label class="flex min-h-8 cursor-pointer items-center gap-2 font-semibold text-nanhu-jade">
              <input v-model="customTask" type="checkbox" data-testid="enable-waypoint-task" class="h-4 w-4 accent-nanhu-jade" />
              自定义到点空间任务
            </label>
            <p v-if="!customTask" class="leading-5 text-nanhu-ink-muted">默认停稳后播报到达提示并显示欢迎表情。</p>
            <template v-else>
              <div class="flex items-center justify-between gap-2">
                <label for="wp-speech" class="font-medium">到点播报 · TTS</label>
                <select v-model="arrival.lang" aria-label="播报语言" class="field !w-auto">
                  <option value="zh">中文</option><option value="en">英语</option>
                  <option value="ja">日语</option><option value="ko">韩语</option>
                </select>
              </div>
              <textarea id="wp-speech" v-model="arrival.speech" rows="2" maxlength="160" class="field !h-auto resize-y py-2 leading-5"
                placeholder="例如，茶歇区到了，请慢用。留空不播报。" />
              <p class="flex justify-between gap-2 text-[11px] text-nanhu-ink-muted"><span>仅限公共用语，请勿填写个人信息。</span><span>{{ arrival.speech.length }}/160</span></p>
              <div class="grid min-w-0 grid-cols-2 gap-2">
                <label class="min-w-0 space-y-1">头屏表情
                  <select v-model="arrival.expression" aria-label="头屏表情" class="field" data-testid="arrival-expression">
                    <option value="">不显示</option>
                    <option v-for="item in expressions" :key="item.asset_id" :value="item.asset_id">{{ item.label_zh }}</option>
                  </select>
                </label>
                <label class="min-w-0 space-y-1">到点动作
                  <select v-model="arrival.gesture" aria-label="到点动作" class="field" data-testid="arrival-gesture">
                    <option value="">不执行</option>
                    <option v-for="item in gestures" :key="item.id" :value="item.id">{{ item.label }}</option>
                  </select>
                </label>
              </div>
              <p v-if="!arrival.speech.trim() && !arrival.expression && !arrival.gesture" class="text-nanhu-gold-dark">未选任何内容，将静默到点。</p>
              <p v-else class="leading-5 text-nanhu-ink-muted">确认停稳后并行启动，安全提示优先。<template v-if="clearance">动作要求净空 ≥ {{ clearance.toFixed(1) }} 米，不足或未知时跳过。</template></p>
            </template>
          </div>
          <p v-else class="leading-5 text-nanhu-ink-muted">原图点位沿用酒店业务到点流程。</p>
          <button
            type="submit"
            data-testid="save-waypoint-btn"
            :disabled="!canSave"
            class="h-11 w-full rounded-lg bg-nanhu-jade font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
          >
            {{ wpForm.id ? '保存修改' : '添加导航点' }}
          </button>
          </fieldset>
        </form>

        <div class="space-y-1.5">
          <h3 class="text-[11px] font-semibold text-nanhu-ink-muted">全部导航点（{{ waypoints.length }}）</h3>
          <p v-if="!waypoints.length" class="py-4 text-center text-nanhu-ink-muted">暂无导航点</p>
          <div
            v-for="wp in waypoints"
            :key="wp.id"
            class="flex items-center justify-between gap-2 rounded-xl border border-nanhu-border bg-white px-3 py-2"
            :class="{ 'opacity-60': !wp.enabled }"
          >
            <button type="button" :disabled="busy" class="min-w-0 flex-1 text-left" @click="emit('locate-point', { x: wp.x, y: wp.y }); emit('select-waypoint', wp)">
              <div class="flex items-center gap-1.5">
                <b class="truncate text-nanhu-ink">{{ wp.name }}</b>
                <span class="shrink-0 rounded px-1 py-0.5 text-[10px]" :class="wp.source === 'builtin' ? 'bg-nanhu-mist text-nanhu-jade' : 'bg-amber-50 text-amber-800'">
                  {{ wp.source === 'builtin' ? '底图' : '自定义' }}
                </span>
              </div>
              <div class="font-mono text-[10px] text-nanhu-ink-muted">({{ wp.x.toFixed(2) }}, {{ wp.y.toFixed(2) }})</div>
            </button>
            <span v-if="wp.category === 'ops'" class="text-nanhu-ink-muted">运维只读</span>
            <fieldset v-else :disabled="busy" class="flex shrink-0 items-center gap-1">
              <button type="button" class="icon-btn" :title="wp.enabled ? '停用' : '启用'" @click="emit('toggle-waypoint', wp)">
                <Eye v-if="wp.enabled" class="h-3.5 w-3.5" />
                <EyeOff v-else class="h-3.5 w-3.5" />
              </button>
              <button type="button" class="icon-btn" title="编辑" @click="emit('select-waypoint', wp)"><Pencil class="h-3.5 w-3.5" /></button>
              <button type="button" class="icon-btn hover:!text-nanhu-cinnabar" title="删除" @click="remove = wp"><Trash2 class="h-3.5 w-3.5" /></button>
            </fieldset>
          </div>
        </div>
      </template>

      <!-- Virtual wall & forbidden zone editor -->
      <template v-else>
        <fieldset :disabled="busy" class="min-w-0 space-y-2.5 rounded-xl border border-nanhu-border bg-nanhu-paper/70 p-3">
          <div class="grid grid-cols-2 gap-1 rounded-lg bg-white p-1">
            <button
              type="button"
              class="rounded-md py-1.5 text-xs font-semibold transition"
              :class="zoneDrawType === 'wall' ? 'bg-nanhu-jade text-white' : 'text-nanhu-ink-muted'"
              @click="emit('update:zoneDrawType', 'wall')"
            >
              折线虚拟墙
            </button>
            <button
              type="button"
              class="rounded-md py-1.5 text-xs font-semibold transition"
              :class="zoneDrawType === 'forbidden' ? 'bg-nanhu-jade text-white' : 'text-nanhu-ink-muted'"
              @click="emit('update:zoneDrawType', 'forbidden')"
            >
              多边形禁行区
            </button>
          </div>
          <label class="block space-y-1">
            <span class="text-[11px] text-nanhu-ink-muted">区域名称</span>
            <input v-model="zoneName" maxlength="48" placeholder="如：临时施工围挡" class="field" />
          </label>
          <p class="text-[11px] text-nanhu-ink-muted">
            已选 <b>{{ draftZonePoints.length }}</b> 个顶点（至少 {{ zoneDrawType === 'wall' ? 2 : 3 }} 个）
          </p>
          <div class="flex gap-2">
            <button
              type="button"
              class="h-8 flex-1 rounded-lg border border-nanhu-border bg-white font-medium text-nanhu-ink"
              :disabled="busy || !draftZonePoints.length"
              @click="emit('cancel-zone')"
            >
              清空
            </button>
            <button
              type="button"
              data-testid="save-zone-btn"
              class="h-8 flex-1 rounded-lg bg-nanhu-jade font-semibold text-white disabled:opacity-50"
              :disabled="busy || draftZonePoints.length < (zoneDrawType === 'wall' ? 2 : 3)"
              @click="submitZone"
            >
              保存区域
            </button>
          </div>
        </fieldset>

        <div class="space-y-1.5">
          <h3 class="text-[11px] font-semibold text-nanhu-ink-muted">现有虚拟墙与禁行区（{{ zones.length }}）</h3>
          <p v-if="!zones.length" class="py-4 text-center text-nanhu-ink-muted">暂无虚拟墙或禁行区</p>
          <div
            v-for="z in zones"
            :key="z.id"
            class="flex items-center justify-between gap-2 rounded-xl border border-nanhu-border bg-white px-3 py-2"
            :class="{ 'opacity-60': !z.enabled }"
          >
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-1.5">
                <b class="truncate text-nanhu-ink">{{ z.name }}</b>
                <span class="shrink-0 rounded px-1 py-0.5 text-[10px]" :class="z.zone_type === 'wall' ? 'bg-rose-50 text-nanhu-cinnabar' : 'bg-orange-50 text-orange-800'">
                  {{ z.zone_type === 'wall' ? '虚拟墙' : '禁行区' }}
                </span>
              </div>
              <div class="text-[10px] text-nanhu-ink-muted">{{ z.source === 'builtin' ? '底图固有' : '自定义' }} · {{ z.points.length }} 个顶点</div>
            </div>
            <span v-if="z.source === 'builtin'" class="text-nanhu-ink-muted">原图只读</span>
            <fieldset v-else :disabled="busy" class="flex shrink-0 items-center gap-1">
              <button type="button" class="icon-btn" :title="z.enabled ? '停用' : '启用'" @click="emit('toggle-zone', z)">
                <Eye v-if="z.enabled" class="h-3.5 w-3.5" />
                <EyeOff v-else class="h-3.5 w-3.5" />
              </button>
              <button type="button" class="icon-btn hover:!text-nanhu-cinnabar" title="删除" @click="remove = z"><Trash2 class="h-3.5 w-3.5" /></button>
            </fieldset>
          </div>
        </div>
      </template>
    </div>

    <footer class="flex flex-wrap items-center gap-2 border-t border-nanhu-border bg-nanhu-paper/70 px-4 py-3 text-xs">
      <button
        type="button"
        data-testid="map-export-topology"
        class="inline-flex min-h-10 flex-1 items-center justify-center gap-1 rounded-lg border border-nanhu-border bg-white px-2 font-medium text-nanhu-jade hover:border-nanhu-jade"
        :disabled="busy"
        @click="emit('export-topology')"
      >
        <Download class="h-3.5 w-3.5" />导出拓扑 JSON
      </button>
      <button
        type="button"
        data-testid="map-reset-defaults"
        class="inline-flex min-h-10 items-center justify-center gap-1 rounded-lg border border-nanhu-border bg-white px-2.5 font-medium text-nanhu-cinnabar hover:border-nanhu-cinnabar disabled:opacity-50"
        :disabled="busy"
        @click="resetConfirmOpen = true"
      >
        <RotateCcw class="h-3.5 w-3.5" />恢复底图默认
      </button>
    </footer>

    <SupplyDialog v-if="remove" title="确认移除" :busy="busy" @close="remove = null">
      <p class="leading-6">从「{{ workspace?.map_name }}」移除「{{ remove.name }}」？相关路线可能停止，机器人原图不变。</p>
      <div class="mt-4 flex justify-end gap-2">
        <button type="button" class="h-11 rounded-xl border border-nanhu-border px-4" @click="remove = null">取消</button>
        <button type="button" class="h-11 rounded-xl bg-nanhu-cinnabar px-4 font-semibold text-white" @click="confirmRemove">确认移除</button>
      </div>
    </SupplyDialog>
    <SupplyDialog v-if="resetConfirmOpen" title="恢复底图默认设置" :busy="busy" @close="resetConfirmOpen = false">
      <div class="space-y-4 text-xs">
        <p class="leading-5 text-nanhu-ink">
          确认清空「{{ workspace?.map_name }}」上的自定义导航点、空间任务和围挡，并恢复原图点位设置吗？其他地图不受影响。
        </p>
        <div class="flex justify-end gap-2 border-t border-nanhu-border pt-3">
          <button type="button" class="min-h-10 rounded-lg border border-nanhu-border bg-white px-3 py-1.5 font-medium" @click="resetConfirmOpen = false">取消</button>
          <button
            type="button"
            data-testid="map-reset-confirm"
            class="min-h-10 rounded-lg bg-nanhu-cinnabar px-3 py-1.5 font-semibold text-white"
            @click="resetConfirmOpen = false; emit('reset-defaults')"
          >
            确认恢复
          </button>
        </div>
      </div>
    </SupplyDialog>
  </div>
</template>

<style scoped>
.field {
  @apply h-10 w-full min-w-0 rounded-lg border border-nanhu-border bg-white px-2.5 text-[13px] text-nanhu-ink focus:border-nanhu-jade focus:outline-none read-only:disabled:opacity-60;
}
.icon-btn {
  @apply grid h-10 w-10 place-items-center rounded-lg text-nanhu-ink-muted transition hover:bg-nanhu-mist hover:text-nanhu-jade;
}
</style>
