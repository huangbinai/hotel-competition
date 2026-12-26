<script setup lang="ts">
import {
  AlertTriangle,
  BatteryCharging,
  Bell,
  CheckCircle2,
  Compass,
  CreditCard,
  Home,
  Info,
  MapPin,
  Navigation,
  ShieldAlert,
  ShieldCheck,
  XCircle,
  Zap
} from 'lucide-vue-next'
import { computed, ref } from 'vue'
import CheckinCompanionPanel from '@/components/CheckinCompanionPanel.vue'
import FloorWhitelistPanel from '@/components/FloorWhitelistPanel.vue'
import HeadScreenPanel from '@/components/HeadScreenPanel.vue'
import { useHotelWorkspace } from '@/composables/useHotelWorkspace'
import { formatAlertCode, formatAlertLocation, formatRobotMode, formatSourceModule, HOTEL_POIS } from '@/data/hotelCatalog'
import { api } from '@/services/api'
import type { WhitelistResponse } from '@/types/api'

const whitelistData = ref<WhitelistResponse | null>(null)
const rightTab = ref<'whitelist' | 'checkin' | 'alerts'>('whitelist')
const alertFilter = ref<'pending' | 'all'>('pending')
const autoReturnOrigin = ref(true)
const dispatchingPoiId = ref<string | null>(null)
const cancellingNav = ref(false)

let whitelistRequest = 0
async function loadWhitelist() {
  const request = ++whitelistRequest
  try {
    const data = await api.getFloorWhitelist()
    if (request === whitelistRequest) whitelistData.value = data
  } catch {
    if (request === whitelistRequest) showToast(false, '楼层通行权限刷新失败，请检查连接并重试。')
  }
}

const {
  activeSummary,
  alerts,
  alertNotice,
  observeOnly,
  estopPending,
  unlockLoading,
  mergedEvents,
  unackedCount,
  wsConnected,
  ackingId,
  showToast,
  refreshBase,
  requestRefresh,
  handleAcknowledge,
  handleUnlockSafety
} = useHotelWorkspace({
  eventLimit: 18,
  onRefresh: loadWhitelist,
  onEvent: (evt) => {
    if (evt.event_type === 'elevator_task_event') {
      void loadWhitelist()
    }
  }
})

function elevatorPermission(id: string) {
  const floor = id === 'restaurant' ? 13 : null
  if (!floor) return ''
  const wl = whitelistData.value?.whitelist
  if (!wl) return `${floor}F 乘梯权限待查询`
  if (!wl.guest_floors.includes(floor)) return `${floor}F 未列入宾客乘梯权限${wl.synced_to_robot ? '' : ' · 配置待同步'}`
  if (!wl.synced_to_robot) return `${floor}F 权限待机器人确认`
  return `${floor}F 已同步 · 乘梯前由机器人复核`
}

const robot = computed(() => activeSummary.value?.robot)
const observing = computed(() => observeOnly.value)
const isRobotReady = computed(
  () => wsConnected.value && robot.value?.online && robot.value.estop === false && !estopPending.value && !observing.value
    && robot.value.active_mode === 'IDLE' && robot.value.localization_ok && activeSummary.value?.mutex.idle
)
const dispatchHint = computed(() => {
  if (isRobotReady.value) return null
  if (robot.value?.estop || estopPending.value) {
    if (robot.value?.online && robot.value.estop === false && robot.value.active_mode === 'FAULT') {
      return { tone: 'danger' as const, title: '安全锁定中（链路或保护）', desc: '未检测到硬件急停；现场确认安全后可直接点击右侧“解除安全锁定”。' }
    }
    return { tone: 'danger' as const, title: '安全急停锁定中', desc: '请先现场确认机器人停稳并解除安全锁定后再派发带路任务。' }
  }
  if (observing.value) {
    return robot.value?.online
      ? { tone: 'warn' as const, title: '安全只读观察模式', desc: '当前仅同步设备状态，带路派发暂未开放；管理员仍可编辑楼层权限并处理告警。' }
      : { tone: 'warn' as const, title: '安全保护锁定（机器人离线）', desc: '设备尚未上线，暂未开放带路派发；管理员仍可编辑楼层权限并处理告警。' }
  }
  if (!wsConnected.value) {
    return { tone: 'neutral' as const, title: '正在建立实时连接', desc: '连接恢复并确认机器人状态后即可派发大堂带路任务。' }
  }
  if (!robot.value?.online) {
    return { tone: 'neutral' as const, title: '机器人当前离线', desc: '待 A3-Ultra 上线且定位就绪后，方可点击下方点位发起引领。' }
  }
  if (isNavigating.value) {
    return { tone: 'info' as const, title: '正在执行带路任务', desc: '机器人完成当前引领或取消任务后，即可接受新的派发指令。' }
  }
  if (!robot.value.localization_ok) {
    return { tone: 'warn' as const, title: '定位状态待确认', desc: '需等待机器人完成定位校准后开放自动带路派发。' }
  }
  return { tone: 'neutral' as const, title: '机器人暂不可派发', desc: '请确认设备处于大堂待命状态且无占用中的任务。' }
})
const isNavigating = computed(
  () =>
    robot.value?.active_mode === 'NAVIGATING' ||
    activeSummary.value?.mutex.current?.task_kind === 'nav_guide'
)

const navigation = computed(() => mergedEvents.value.filter(evt =>
  evt.event_type === 'nav_task_event' && evt.source_module === 'module_a'
))
const recentVisitedPois = computed(() => new Set(navigation.value
  .filter(evt => evt.payload.nav_status === 'ARRIVED')
  .map(evt => evt.payload.poi_id)
))
const destination = computed(() => {
  const current = robot.value
  if (!wsConnected.value || !current?.online || current.estop || current.active_mode !== 'NAVIGATING' || !current.current_task_id) return
  const latest = navigation.value.find(evt => evt.task_id === current.current_task_id)?.payload
  if (!latest) return
  if (latest.nav_status === 'RETURNING_ORIGIN') return 'welcome_origin'
  if (latest.nav_status === 'STARTED' || latest.nav_status === 'AVOIDING_OBSTACLE') return latest.poi_id
})

function poiName(id: unknown) {
  return HOTEL_POIS.find(poi => poi.poi_id === id)?.name_zh
}

const poiGroups = computed(() => {
  const zones: Array<'礼宾接待' | '餐饮会宴' | '交通与运维'> = ['礼宾接待', '餐饮会宴', '交通与运维']
  return zones.map((zone) => ({
    zone,
    items: HOTEL_POIS.filter((poi) => poi.zone === zone)
  }))
})

const filteredAlerts = computed(() => {
  if (alertFilter.value === 'pending') {
    return alerts.value.filter((a) => !a.acknowledged)
  }
  return alerts.value
})

async function handleDispatchPoi(poiId: string, poiName: string) {
  if (!isRobotReady.value || dispatchingPoiId.value !== null) return
  dispatchingPoiId.value = poiId
  try {
    const shouldReturn = poiId !== 'welcome_origin' && poiId !== 'charging_station' && autoReturnOrigin.value
    const res = await api.dispatchGotoPoi(poiId, shouldReturn)
    if (!res.ok || res.ack?.accepted !== true) throw new Error('带路指令未获机器人受理')
    showToast(true, `已派发机器人前往「${poiId === 'restaurant' ? '1F 餐厅乘梯指引点' : res.poi_name || poiName}」`)
    requestRefresh()
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    dispatchingPoiId.value = null
  }
}

async function handleCancelNav(returnOrigin: boolean) {
  cancellingNav.value = true
  try {
    const reason = returnOrigin ? 'manager_cancel_and_return' : 'manager_stop_hold'
    const result = await api.cancelRobotNav(reason, returnOrigin)
    if (!result.ok || !result.robot_notified) throw new Error('取消请求未获机器人确认，请现场核实')
    showToast(
      true,
      returnOrigin
        ? '已受理取消带路，机器人停稳播报后将返回迎宾原点'
        : '机器人已受理原地停稳请求，请核对带路终态'
    )
    await refreshBase()
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    cancellingNav.value = false
  }
}
</script>

<template>
  <div class="grid grid-cols-1 gap-5 lg:grid-cols-12">
      <!-- Left 7 cols: Interactive 11-Point Lobby Navigation Dispatch -->
      <div class="space-y-4 lg:col-span-7">
        <section class="nanhu-card p-5 sm:p-6">
          <!-- Top Robot Status & Quick Actions -->
          <div class="flex flex-wrap items-center justify-between gap-3 border-b border-nanhu-border pb-4">
            <div>
              <div class="flex items-center gap-2">
                <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
                  <Compass class="h-4 w-4" />
                </span>
                <h2 class="panel-heading">大堂礼宾带路调度</h2>
              </div>
              <div class="mt-1.5 flex flex-wrap items-center gap-2.5 text-xs text-nanhu-ink-muted">
                <span class="inline-flex items-center gap-1.5 font-medium text-nanhu-jade">
                  <span
                    class="h-2 w-2 rounded-full"
                    :class="isRobotReady ? 'bg-emerald-500' : observing ? 'bg-amber-500' : 'bg-nanhu-cinnabar'"
                  />
                  {{
                    !wsConnected ? '等待实时状态' : robot?.estop
                      ? '安全急停中'
                      : robot?.online
                          ? (observing ? '只读观察' : formatRobotMode(robot.active_mode))
                        : '机器人离线'
                  }}
                </span>
                <span>· {{ wsConnected && robot?.online && robot.localization_ok && robot.pose?.floor || '楼层未知' }}</span>
                <span class="inline-flex items-center gap-1 tabular-nums">
                  <BatteryCharging class="h-3.5 w-3.5 text-emerald-600" />
                  {{ wsConnected && robot?.online && robot.battery_pct != null ? `${robot.battery_pct.toFixed(0)}%` : '--' }}
                </span>
              </div>
            </div>

            <div class="flex flex-wrap items-center gap-2">
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-xl border border-nanhu-border bg-white px-3 py-1.5 text-xs font-semibold text-nanhu-jade hover:border-nanhu-gold hover:bg-nanhu-gold-wash/40 disabled:opacity-50"
                :disabled="!isRobotReady || dispatchingPoiId !== null"
                @click="handleDispatchPoi('welcome_origin', '迎宾原点')"
              >
                <Home class="h-3.5 w-3.5 text-nanhu-gold-dark" />
                <span>回迎宾原点</span>
              </button>
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-xl border border-nanhu-border bg-white px-3 py-1.5 text-xs font-semibold text-nanhu-jade hover:border-nanhu-gold hover:bg-nanhu-gold-wash/40 disabled:opacity-50"
                :disabled="!isRobotReady || dispatchingPoiId !== null"
                @click="handleDispatchPoi('charging_station', '机器人充电桩')"
              >
                <Zap class="h-3.5 w-3.5 text-emerald-600" />
                <span>去充电桩</span>
              </button>
              <template v-if="isNavigating">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded-xl bg-nanhu-cinnabar px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-700 disabled:opacity-50"
                  :disabled="cancellingNav"
                  @click="handleCancelNav(true)"
                >
                  <Home class="h-3.5 w-3.5" />
                  <span>{{ cancellingNav ? '处理中...' : '取消并返航' }}</span>
                </button>
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded-xl border border-red-300 bg-red-50 px-3 py-1.5 text-xs font-semibold text-red-700 hover:bg-red-100 disabled:opacity-50"
                  :disabled="cancellingNav"
                  @click="handleCancelNav(false)"
                >
                  <XCircle class="h-3.5 w-3.5" />
                  <span>{{ cancellingNav ? '处理中...' : '仅原地停住' }}</span>
                </button>
              </template>
            </div>
          </div>

          <div
            v-if="dispatchHint"
            class="mt-4 flex items-start gap-2.5 rounded-xl border px-3.5 py-2.5 text-xs"
            :class="
              dispatchHint.tone === 'danger'
                ? 'border-red-200 bg-red-50/85 text-red-900'
                : dispatchHint.tone === 'warn'
                  ? 'border-amber-200/90 bg-amber-50/85 text-amber-900'
                  : dispatchHint.tone === 'info'
                    ? 'border-nanhu-jade/20 bg-nanhu-mist/70 text-nanhu-jade'
                    : 'border-nanhu-border bg-[#f8faf9] text-nanhu-ink-muted'
            "
          >
            <component
              :is="dispatchHint.tone === 'warn' || dispatchHint.tone === 'danger' ? ShieldAlert : Info"
              class="mt-0.5 h-4 w-4 shrink-0"
            />
            <div class="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-2 leading-relaxed">
              <div>
                <strong class="font-semibold">{{ dispatchHint.title }}：</strong>
                <span>{{ dispatchHint.desc }}</span>
              </div>
              <button
                v-if="dispatchHint.tone === 'danger'"
                type="button"
                :disabled="unlockLoading"
                class="shrink-0 rounded-lg border border-red-300 bg-white px-2.5 py-1 text-xs font-semibold text-red-700 shadow-sm transition hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-50"
                @click="handleUnlockSafety"
              >
                {{ unlockLoading ? '解锁中…' : '解除安全锁定' }}
              </button>
            </div>
          </div>

          <div class="mt-3.5 flex flex-wrap items-center justify-between gap-2 text-xs text-nanhu-ink-muted">
            <span>点击任一大堂服务点位，派发 A3-Ultra 前往引领宾客</span>
            <label class="inline-flex cursor-pointer items-center gap-1.5 font-medium text-nanhu-jade">
              <input v-model="autoReturnOrigin" type="checkbox" class="rounded text-nanhu-jade" />
              到达后自动返回迎宾原点
            </label>
          </div>

          <p v-if="poiName(destination)" class="mt-3 inline-flex items-center gap-2 rounded-lg bg-nanhu-mist px-3 py-1.5 text-xs font-semibold text-nanhu-jade">
            <span class="h-2 w-2 animate-pulse rounded-full bg-nanhu-jade" />
            正在前往 · {{ poiName(destination) }}
          </p>
          <!-- 3-Zone 11 POI Grid -->
          <div class="mt-4 space-y-5">
            <div v-for="group in poiGroups" :key="group.zone">
              <div class="mb-2.5 flex items-center gap-2">
                <p class="text-xs font-semibold tracking-wider text-nanhu-gold-dark">{{ group.zone }}</p>
                <span class="rounded-full bg-[#f4f7f6] px-2 py-0.5 text-[10px] font-medium tabular-nums text-nanhu-ink-muted">
                  {{ group.items.length }} 点位
                </span>
              </div>
              <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                <div
                  v-for="poi in group.items"
                  :key="poi.poi_id"
                  class="flex items-center justify-between gap-3 rounded-xl border p-3.5 transition"
                  :class="
                    destination === poi.poi_id
                      ? 'border-nanhu-jade bg-nanhu-mist shadow-sm'
                      : recentVisitedPois.has(poi.poi_id)
                        ? 'border-nanhu-gold/70 bg-nanhu-gold-wash/40'
                        : 'border-nanhu-border bg-[#fbfcfc] hover:border-nanhu-jade/35 hover:bg-white'
                  "
                >
                  <div class="min-w-0">
                    <div class="flex items-center gap-1.5">
                      <p class="font-semibold leading-snug text-nanhu-jade">{{ poi.name_zh }}</p>
                      <span class="rounded bg-nanhu-mist px-1.5 py-0.5 text-[10px] font-medium text-nanhu-jade-soft">
                        {{ poi.floor }}
                      </span>
                    </div>
                    <p class="mt-1 text-xs leading-snug text-nanhu-ink-muted">{{ poi.note }}</p>
                    <p v-if="elevatorPermission(poi.poi_id)" class="mt-1 text-xs text-nanhu-gold-dark">{{ elevatorPermission(poi.poi_id) }}</p>
                    <p v-if="destination === poi.poi_id" class="mt-1 text-xs font-medium text-nanhu-jade">当前目的地</p>
                    <p v-else-if="recentVisitedPois.has(poi.poi_id)" class="mt-1 text-xs font-medium text-nanhu-gold-dark">近期已到达</p>
                  </div>

                  <button
                    type="button"
                    class="inline-flex shrink-0 items-center gap-1 rounded-lg bg-nanhu-jade px-2.5 py-1.5 text-xs font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:cursor-not-allowed disabled:opacity-45"
                    :disabled="!isRobotReady || dispatchingPoiId !== null"
                    :aria-label="`派往${poi.name_zh} · ${poi.floor}`"
                    @click="handleDispatchPoi(poi.poi_id, poi.name_zh)"
                  >
                    <Navigation class="h-3 w-3" />
                    <span>{{ dispatchingPoiId === poi.poi_id ? '派发中' : '派往' }}</span>
                  </button>
                </div>
              </div>
            </div>
          </div>
        </section>
      </div>

      <!-- Right 5 cols: Elevator Whitelist & Front Desk Alerts -->
      <aside class="space-y-4 lg:col-span-5">
        <!-- Tab Switcher -->
        <section class="nanhu-card p-2">
          <div class="grid grid-cols-3 gap-1 rounded-xl bg-[#f4f7f6] p-1 text-xs">
            <button
              type="button"
              class="inline-flex items-center justify-center gap-1 rounded-lg py-2 font-semibold transition"
              :class="rightTab === 'whitelist' ? 'bg-nanhu-jade text-white shadow-sm' : 'text-nanhu-ink-muted hover:text-nanhu-jade'"
              @click="rightTab = 'whitelist'"
            >
              <ShieldCheck class="h-3.5 w-3.5" />
              <span>梯控白名单</span>
            </button>
            <button
              type="button"
              class="inline-flex items-center justify-center gap-1 rounded-lg py-2 font-semibold transition"
              :class="rightTab === 'checkin' ? 'bg-nanhu-jade text-white shadow-sm' : 'text-nanhu-ink-muted hover:text-nanhu-jade'"
              @click="rightTab = 'checkin'"
            >
              <CreditCard class="h-3.5 w-3.5" />
              <span>自助入住</span>
            </button>
            <button
              type="button"
              class="inline-flex items-center justify-center gap-1 rounded-lg py-2 font-semibold transition"
              :class="rightTab === 'alerts' ? 'bg-nanhu-jade text-white shadow-sm' : 'text-nanhu-ink-muted hover:text-nanhu-jade'"
              @click="rightTab = 'alerts'"
            >
              <Bell class="h-3.5 w-3.5" />
              <span>告警</span>
              <span
                v-if="unackedCount > 0"
                class="rounded-full bg-nanhu-cinnabar px-1.5 py-0.5 text-[10px] font-bold leading-none text-white"
              >
                {{ unackedCount }}
              </span>
            </button>
          </div>
        </section>

        <!-- Tab 1: Elevator Floor Whitelist -->
        <FloorWhitelistPanel
          v-show="rightTab === 'whitelist'"
          :whitelist="whitelistData?.whitelist ?? null"
          :elevator-events="whitelistData?.elevator_events ?? []"
          :robot-online="Boolean(robot?.online)"
          @updated="loadWhitelist"
        />

        <!-- Tab 2: Check-in Kiosk Companion Panel -->
        <CheckinCompanionPanel
          v-show="rightTab === 'checkin'"
          :robot-online="Boolean(robot?.online)"
          @updated="refreshBase"
        />

        <!-- Tab 3: Front Desk Alerts -->
        <section v-if="rightTab === 'alerts'" class="nanhu-card p-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h2 class="panel-heading">前台接手与安全告警</h2>
            <div class="flex items-center gap-1 rounded-lg border border-nanhu-border bg-nanhu-paper p-0.5 text-[11px]">
              <button
                type="button"
                class="rounded-md px-2 py-1 font-medium transition"
                :class="alertFilter === 'all' ? 'bg-nanhu-jade text-white' : 'text-nanhu-ink-muted'"
                @click="alertFilter = 'all'"
              >
                含近期记录 ({{ alerts.length }})
              </button>
              <button
                type="button"
                class="rounded-md px-2 py-1 font-medium transition"
                :class="alertFilter === 'pending' ? 'bg-nanhu-cinnabar text-white' : 'text-nanhu-ink-muted'"
                @click="alertFilter = 'pending'"
              >
                待接手 ({{ unackedCount }})
              </button>
            </div>
          </div>

          <p v-if="alertNotice" role="status" class="mt-3 text-sm text-amber-900">{{ alertNotice }}</p>
          <div
            v-if="!alertNotice && filteredAlerts.length === 0"
            class="mt-3 flex flex-col items-center justify-center rounded-xl border border-dashed border-nanhu-border bg-white/60 py-12 text-center"
          >
            <CheckCircle2 class="h-8 w-8 text-emerald-600" />
            <p class="mt-2 text-xs font-semibold text-nanhu-jade">当前无待处置安全告警</p>
            <p class="mt-0.5 text-[11px] text-nanhu-ink-subtle">大堂礼宾与电梯限权门控平稳运行中</p>
          </div>

          <div v-else class="mt-3 max-h-[28rem] space-y-2.5 overflow-y-auto pr-1">
            <article
              v-for="alert in filteredAlerts"
              :key="alert.alert_id"
              class="rounded-xl border p-3 text-xs transition"
              :class="
                alert.acknowledged
                  ? 'border-nanhu-border bg-white/75 opacity-80'
                  : 'border-nanhu-cinnabar/35 bg-nanhu-cinnabar-wash/60 shadow-sm'
              "
            >
              <div class="flex items-center justify-between gap-2">
                <span class="inline-flex items-center gap-1 font-semibold text-nanhu-cinnabar">
                  <AlertTriangle class="h-3.5 w-3.5" />
                  {{ formatAlertCode(alert.code) }}
                </span>
                <span class="tabular-nums text-[10px] text-nanhu-ink-subtle">
                  {{ alert.created_at.replace('T', ' ').slice(0, 19) }}
                </span>
              </div>
              <p class="mt-1.5 font-medium leading-snug text-nanhu-ink">{{ alert.message }}</p>
              <div class="mt-2 flex flex-wrap items-center justify-between gap-2">
                <div class="flex items-center gap-2 text-[11px] text-nanhu-ink-muted">
                  <span>{{ formatSourceModule(alert.source_module) }}</span>
                  <span v-if="alert.location_poi" class="inline-flex items-center gap-0.5">
                    <MapPin class="h-3 w-3 text-nanhu-gold-dark" />
                    {{ formatAlertLocation(alert.location_poi) }}
                  </span>
                </div>
                <span
                  v-if="alert.acknowledged"
                  class="inline-flex items-center gap-1 rounded-md bg-emerald-100 px-2 py-0.5 text-[11px] font-medium text-emerald-800"
                >
                  <CheckCircle2 class="h-3 w-3" />
                  {{ alert.acknowledged_by || 'manager' }} 已接手
                </span>
                <button
                  v-else
                  type="button"
                  class="inline-flex items-center gap-1 rounded-lg bg-nanhu-jade px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
                  :disabled="ackingId !== null"
                  @click="handleAcknowledge(alert.alert_id)"
                >
                  <CheckCircle2 class="h-3 w-3" />
                  {{ ackingId === alert.alert_id ? '处理中...' : '确认接手' }}
                </button>
              </div>
            </article>
          </div>
        </section>

        <HeadScreenPanel :robot-online="Boolean(robot?.online)" />
      </aside>
    </div>
</template>
