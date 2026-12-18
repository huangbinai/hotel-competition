<script setup lang="ts">
import {
  AlertOctagon,
  AlertTriangle,
  BatteryCharging,
  Bell,
  CheckCircle2,
  Compass,
  Home,
  MapPin,
  Navigation,
  ShieldCheck,
  XCircle,
  Zap
} from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import EstopModal from '@/components/EstopModal.vue'
import FloorWhitelistPanel from '@/components/FloorWhitelistPanel.vue'
import { useHotelWorkspace } from '@/composables/useHotelWorkspace'
import { formatRobotMode, formatSourceModule, HOTEL_POIS } from '@/data/hotelCatalog'
import { api } from '@/services/api'
import type { WhitelistResponse } from '@/types/api'

const whitelistData = ref<WhitelistResponse | null>(null)
const rightTab = ref<'whitelist' | 'alerts'>('whitelist')
const alertFilter = ref<'pending' | 'all'>('all')
const autoReturnOrigin = ref(true)
const dispatchingPoiId = ref<string | null>(null)
const cancellingNav = ref(false)

async function loadWhitelist() {
  whitelistData.value = await api.getFloorWhitelist()
}

const {
  activeSummary,
  alerts,
  mergedEvents,
  unackedCount,
  wsConnected,
  lastUpdatedAt,
  alertDrawerOpen,
  estopModalOpen,
  estopLoading,
  ackingId,
  toastMsg,
  showToast,
  refreshBase,
  requestRefresh,
  handleAcknowledge,
  handleEstopConfirm
} = useHotelWorkspace({
  eventLimit: 12,
  onEvent: (evt) => {
    if (evt.event_type === 'elevator_task_event') {
      void loadWhitelist()
    }
  }
})

const robot = computed(() => activeSummary.value?.robot)
const isRobotReady = computed(
  () => Boolean(robot.value?.online) && !robot.value?.estop && robot.value?.active_mode !== 'FAULT'
)
const isNavigating = computed(
  () =>
    robot.value?.active_mode === 'NAVIGATING' ||
    activeSummary.value?.mutex.current?.task_kind === 'nav_guide'
)

const recentVisitedPois = computed(() => {
  const visited = new Set<string>()
  for (const evt of mergedEvents.value) {
    const p = evt.payload || {}
    for (const key of ['poi_id', 'target_poi', 'location_poi', 'poi']) {
      const val = p[key]
      if (typeof val === 'string' && val) {
        visited.add(val)
      }
    }
  }
  return visited
})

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
  dispatchingPoiId.value = poiId
  try {
    const shouldReturn = poiId !== 'welcome_origin' && poiId !== 'charging_station' && autoReturnOrigin.value
    const res = await api.dispatchGotoPoi(poiId, shouldReturn)
    showToast(true, `已派发机器人前往「${res.poi_name || poiName}」`)
    requestRefresh()
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    dispatchingPoiId.value = null
  }
}

async function handleCancelNav() {
  cancellingNav.value = true
  try {
    await api.cancelRobotNav('manager_cancel_nav')
    showToast(true, '机器人已受理取消请求，请核对带路终态')
    await refreshBase()
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    cancellingNav.value = false
  }
}

async function refreshAll() {
  await Promise.all([refreshBase(), loadWhitelist()])
}

onMounted(() => {
  void loadWhitelist()
})
</script>

<template>
  <AppShell
    :ws-connected="wsConnected"
    :robot-online="Boolean(activeSummary?.robot.online)"
    :unacked-count="unackedCount"
    :last-updated-at="activeSummary?.generated_at || lastUpdatedAt"
    @open-alerts="alertDrawerOpen = true"
    @open-estop="estopModalOpen = true"
    @refresh="refreshAll"
  >
    <div
      v-if="toastMsg"
      class="mb-3 rounded-xl border px-4 py-2 text-xs font-medium shadow-sm"
      :class="
        toastMsg.ok
          ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
          : 'border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
      "
    >
      {{ toastMsg.text }}
    </div>

    <div class="grid grid-cols-1 gap-5 lg:grid-cols-12">
      <!-- Left 7 cols: Interactive 11-Point Lobby Navigation Dispatch -->
      <div class="space-y-4 lg:col-span-7">
        <section class="nanhu-card p-4 sm:p-5">
          <!-- Top Robot Status & Quick Actions -->
          <div class="flex flex-wrap items-center justify-between gap-3 border-b border-nanhu-border pb-4">
            <div>
              <div class="flex items-center gap-2">
                <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
                  <Compass class="h-4 w-4" />
                </span>
                <h2 class="panel-heading">大堂 11 点位带路调度台</h2>
              </div>
              <div class="mt-1.5 flex flex-wrap items-center gap-2.5 text-xs text-nanhu-ink-muted">
                <span class="inline-flex items-center gap-1.5 font-medium text-nanhu-jade">
                  <span
                    class="h-2 w-2 rounded-full"
                    :class="isRobotReady ? 'bg-emerald-500' : 'bg-nanhu-cinnabar'"
                  />
                  {{
                    robot?.estop
                      ? '安全急停中'
                      : robot?.online
                        ? formatRobotMode(robot.active_mode)
                        : '机器人离线'
                  }}
                </span>
                <span>· {{ robot?.pose?.floor || '1F' }}</span>
                <span class="inline-flex items-center gap-1 tabular-nums">
                  <BatteryCharging class="h-3.5 w-3.5 text-emerald-600" />
                  {{ robot?.battery_pct != null ? `${robot.battery_pct.toFixed(0)}%` : '--' }}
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
              <button
                v-if="isNavigating"
                type="button"
                class="inline-flex items-center gap-1 rounded-xl bg-nanhu-cinnabar px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-700 disabled:opacity-50"
                :disabled="cancellingNav"
                @click="handleCancelNav"
              >
                <XCircle class="h-3.5 w-3.5" />
                <span>{{ cancellingNav ? '取消中...' : '取消带路' }}</span>
              </button>
            </div>
          </div>

          <div class="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-nanhu-ink-muted">
            <span>点击任一大堂服务点位，立即派发 A3-Ultra 前往引领宾客</span>
            <label class="inline-flex items-center gap-1.5 font-medium text-nanhu-jade">
              <input v-model="autoReturnOrigin" type="checkbox" class="rounded text-nanhu-jade" />
              到达后自动返回迎宾原点
            </label>
          </div>

          <!-- 3-Zone 11 POI Grid -->
          <div class="mt-4 space-y-4">
            <div v-for="group in poiGroups" :key="group.zone">
              <p class="mb-2 text-xs font-semibold tracking-wider text-nanhu-gold-dark">
                {{ group.zone }}
              </p>
              <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                <div
                  v-for="poi in group.items"
                  :key="poi.poi_id"
                  class="flex items-center justify-between gap-3 rounded-xl border p-3 transition"
                  :class="
                    recentVisitedPois.has(poi.poi_id)
                      ? 'border-nanhu-gold bg-nanhu-gold-wash/55'
                      : 'border-nanhu-border bg-nanhu-paper/45 hover:border-nanhu-gold/55'
                  "
                >
                  <div class="min-w-0">
                    <div class="flex items-center gap-1.5">
                      <span
                        v-if="recentVisitedPois.has(poi.poi_id)"
                        class="h-2 w-2 shrink-0 rounded-full bg-nanhu-gold-dark animate-pulse"
                      />
                      <p class="font-semibold leading-snug text-nanhu-jade">{{ poi.name_zh }}</p>
                      <span class="rounded bg-nanhu-mist px-1.5 py-0.5 text-[10px] font-medium text-nanhu-jade-soft">
                        {{ poi.floor }}
                      </span>
                    </div>
                    <p class="mt-1 text-xs leading-snug text-nanhu-ink-muted">{{ poi.note }}</p>
                  </div>

                  <button
                    type="button"
                    class="inline-flex shrink-0 items-center gap-1 rounded-lg bg-nanhu-jade px-2.5 py-1.5 text-xs font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:cursor-not-allowed disabled:opacity-45"
                    :disabled="!isRobotReady || dispatchingPoiId !== null"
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
        <!-- Safety Status Strip + Tab Switcher -->
        <section class="nanhu-card p-3.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="grid flex-1 grid-cols-2 gap-1 rounded-xl border border-nanhu-border bg-nanhu-paper p-1 text-xs">
              <button
                type="button"
                class="inline-flex items-center justify-center gap-1.5 rounded-lg py-1.5 font-semibold transition"
                :class="rightTab === 'whitelist' ? 'bg-nanhu-jade text-white' : 'text-nanhu-ink-muted'"
                @click="rightTab = 'whitelist'"
              >
                <ShieldCheck class="h-3.5 w-3.5" />
                <span>梯控权限白名单</span>
              </button>
              <button
                type="button"
                class="inline-flex items-center justify-center gap-1.5 rounded-lg py-1.5 font-semibold transition"
                :class="rightTab === 'alerts' ? 'bg-nanhu-jade text-white' : 'text-nanhu-ink-muted'"
                @click="rightTab = 'alerts'"
              >
                <Bell class="h-3.5 w-3.5" />
                <span>人工接手告警</span>
                <span
                  v-if="unackedCount > 0"
                  class="rounded-full bg-nanhu-cinnabar px-1.5 py-0.2 text-[10px] font-bold text-white"
                >
                  {{ unackedCount }}
                </span>
              </button>
            </div>

            <button
              type="button"
              class="inline-flex items-center gap-1 rounded-xl bg-nanhu-cinnabar px-3 py-2 text-xs font-bold text-white hover:bg-red-700"
              @click="estopModalOpen = true"
            >
              <AlertOctagon class="h-3.5 w-3.5" />
              <span>软急停</span>
            </button>
          </div>
        </section>

        <!-- Tab 1: Elevator Floor Whitelist -->
        <FloorWhitelistPanel
          v-if="rightTab === 'whitelist'"
          :whitelist="whitelistData?.whitelist ?? null"
          :elevator-events="whitelistData?.elevator_events ?? []"
          @updated="loadWhitelist"
        />

        <!-- Tab 2: Front Desk Alerts -->
        <section v-else class="nanhu-card p-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h2 class="panel-heading">前台接手与安全告警</h2>
            <div class="flex items-center gap-1 rounded-lg border border-nanhu-border bg-nanhu-paper p-0.5 text-[11px]">
              <button
                type="button"
                class="rounded-md px-2 py-1 font-medium transition"
                :class="alertFilter === 'all' ? 'bg-nanhu-jade text-white' : 'text-nanhu-ink-muted'"
                @click="alertFilter = 'all'"
              >
                全部 ({{ alerts.length }})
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

          <div
            v-if="filteredAlerts.length === 0"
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
                  {{ alert.code }}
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
                    {{ alert.location_poi }}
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
                  :disabled="ackingId === alert.alert_id"
                  @click="handleAcknowledge(alert.alert_id)"
                >
                  <CheckCircle2 class="h-3 w-3" />
                  {{ ackingId === alert.alert_id ? '处理中...' : '已接手确认' }}
                </button>
              </div>
            </article>
          </div>
        </section>
      </aside>
    </div>

    <AlertBellDrawer
      :open="alertDrawerOpen"
      :alerts="alerts"
      :acking-id="ackingId"
      @close="alertDrawerOpen = false"
      @acknowledge="handleAcknowledge"
    />

    <EstopModal
      :open="estopModalOpen"
      :loading="estopLoading"
      @close="estopModalOpen = false"
      @confirm="handleEstopConfirm"
    />
  </AppShell>
</template>
