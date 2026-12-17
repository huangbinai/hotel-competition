<script setup lang="ts">
import {
  Activity,
  BatteryCharging,
  Bot,
  CheckCircle2,
  Clock,
  Compass,
  MapPin,
  MonitorPlay,
  Radio,
  ShieldAlert
} from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import nanhuLandscape from '@/assets/nanhu-landscape.svg'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import DialogueOtaChart from '@/components/DialogueOtaChart.vue'
import EstopModal from '@/components/EstopModal.vue'
import FloorWhitelistPanel from '@/components/FloorWhitelistPanel.vue'
import PmsSummaryCard from '@/components/PmsSummaryCard.vue'
import TopDemandsChart from '@/components/TopDemandsChart.vue'
import { useDashboardSocket } from '@/composables/useDashboardSocket'
import {
  formatEventType,
  formatSourceModule,
  getTimeGreeting,
  HOTEL_POIS,
  HOTEL_PROFILE
} from '@/data/hotelCatalog'
import { api } from '@/services/api'
import type { AlertItem, DashboardSummary, HubEventItem, WhitelistResponse } from '@/types/api'

const initialSummary = ref<DashboardSummary | null>(null)
const alerts = ref<AlertItem[]>([])
const whitelistData = ref<WhitelistResponse | null>(null)
const recentEvents = ref<HubEventItem[]>([])
const alertDrawerOpen = ref(false)
const estopModalOpen = ref(false)
const estopLoading = ref(false)
const ackingId = ref<string | null>(null)
const toastMsg = ref<{ ok: boolean; text: string } | null>(null)
const nowTime = ref(new Date())
let greetingTimer: number | null = null

const {
  summary: liveSummary,
  recentEvents: liveWsEvents,
  wsConnected,
  lastUpdatedAt,
  requestRefresh
} = useDashboardSocket((evt) => {
  if (evt.event_type === 'front_desk_assist' || evt.event_type === 'robot_health_alert') {
    void loadAlerts()
  }
  if (evt.event_type === 'elevator_task_event') {
    void loadWhitelist()
  }
})

const activeSummary = computed(() => liveSummary.value || initialSummary.value)

const greetingInfo = computed(() => getTimeGreeting(nowTime.value))

const mergedEvents = computed(() => {
  const seen = new Set<string>()
  const combined: HubEventItem[] = []
  for (const evt of [...liveWsEvents.value, ...recentEvents.value]) {
    if (!seen.has(evt.event_id)) {
      seen.add(evt.event_id)
      combined.push(evt)
    }
  }
  return combined.slice(0, 12)
})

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

const batteryPct = computed(() => activeSummary.value?.robot.battery_pct ?? null)

const unackedCount = computed(() => {
  if (alerts.value.length > 0) {
    return alerts.value.filter((a) => !a.acknowledged).length
  }
  return activeSummary.value?.kpis.unacknowledged_alerts ?? 0
})

function showToast(ok: boolean, text: string) {
  toastMsg.value = { ok, text }
  window.setTimeout(() => {
    toastMsg.value = null
  }, 4000)
}

async function loadSummary() {
  initialSummary.value = await api.getDashboardSummary()
}

async function loadAlerts() {
  const res = await api.getAlerts(false, 40)
  alerts.value = res.items
}

async function loadWhitelist() {
  whitelistData.value = await api.getFloorWhitelist()
}

async function loadRecentEvents() {
  const res = await api.getEvents(12)
  recentEvents.value = res.items
}

async function refreshAll() {
  await Promise.all([loadSummary(), loadAlerts(), loadWhitelist(), loadRecentEvents()])
  requestRefresh()
}

async function handleAcknowledge(alertId: string) {
  ackingId.value = alertId
  try {
    await api.acknowledgeAlert(alertId)
    await Promise.all([loadAlerts(), loadSummary()])
    showToast(true, '已完成人工接手确认')
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    ackingId.value = null
  }
}

async function handleEstopConfirm(reason: string) {
  estopLoading.value = true
  try {
    const res = await api.triggerRobotEstop(reason)
    estopModalOpen.value = false
    await refreshAll()
    showToast(
      true,
      res.robot_notified ? '已下发机器人软急停并锁定任务' : '云端已进入急停锁定状态（机器人当前离线）'
    )
  } catch (err) {
    showToast(false, (err as Error).message)
  } finally {
    estopLoading.value = false
  }
}

onMounted(() => {
  greetingTimer = window.setInterval(() => {
    nowTime.value = new Date()
  }, 60000)
  void refreshAll()
})

onBeforeUnmount(() => {
  if (greetingTimer !== null) window.clearInterval(greetingTimer)
})
</script>

<template>
  <AppShell
    :ws-connected="wsConnected"
    :robot-online="Boolean(activeSummary?.robot.online)"
    :unacked-count="unackedCount"
    :last-updated-at="lastUpdatedAt || activeSummary?.generated_at || ''"
    @open-alerts="alertDrawerOpen = true"
    @open-estop="estopModalOpen = true"
    @refresh="refreshAll"
  >
    <div
      v-if="toastMsg"
      class="mb-4 flex items-center justify-between rounded-xl border px-4 py-2.5 text-xs font-medium shadow-sm"
      :class="
        toastMsg.ok
          ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
          : 'border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
      "
    >
      <span>{{ toastMsg.text }}</span>
    </div>

    <!-- Nanhu Hospitality Hero Strip -->
    <section class="relative mb-4 overflow-hidden rounded-2xl border border-nanhu-gold/30 bg-nanhu-jade px-5 py-4 text-nanhu-ivory shadow-md sm:px-6 sm:py-5">
      <img
        :src="nanhuLandscape"
        alt=""
        aria-hidden="true"
        class="pointer-events-none absolute inset-y-0 right-0 h-full w-2/3 object-cover object-right opacity-30 mix-blend-luminosity"
      />
      <div class="pointer-events-none absolute inset-0 bg-gradient-to-r from-nanhu-jade via-nanhu-jade/90 to-nanhu-jade-deep/65" />

      <div class="relative z-10 flex flex-wrap items-center justify-between gap-4">
        <div class="min-w-0">
          <div class="flex flex-wrap items-center gap-2.5">
            <span class="rounded border border-nanhu-cinnabar/70 bg-nanhu-cinnabar/85 px-2 py-0.5 font-brush text-xs tracking-widest text-white">
              烟雨南湖
            </span>
            <span class="text-xs font-medium tracking-wider text-nanhu-gold-light">
              {{ greetingInfo.period }} · {{ HOTEL_PROFILE.name }}
            </span>
          </div>
          <h2 class="mt-2 font-serif text-lg font-bold tracking-wide text-white sm:text-xl">
            {{ greetingInfo.greeting }}
          </h2>
          <p class="mt-1 text-xs text-nanhu-celadon/85">
            {{ greetingInfo.tip }} · 当前机器人位置：
            <strong class="text-nanhu-gold-light">{{ activeSummary?.robot.pose?.floor || '1F' }}</strong>
            （{{ activeSummary?.mutex.idle ? '大堂待命 IDLE' : activeSummary?.mutex.current?.priority_name || '任务执行中' }}）
          </p>
        </div>

        <div class="flex flex-wrap items-center gap-2.5">
          <div class="rounded-xl border border-nanhu-gold/25 bg-nanhu-jade-deep/65 px-3.5 py-2 text-right backdrop-blur-sm">
            <p class="text-[10px] text-nanhu-celadon/75">今日入住率</p>
            <p class="font-serif text-base font-bold tabular-nums text-nanhu-gold-light">
              {{ activeSummary?.pms_summary.occupancy ? `${activeSummary.pms_summary.occupancy.occupancy_rate}%` : '--' }}
            </p>
          </div>
          <RouterLink
            to="/screen"
            class="inline-flex items-center gap-1.5 rounded-xl border border-nanhu-gold/40 bg-nanhu-gold/15 px-3.5 py-2.5 text-xs font-semibold text-nanhu-gold-light transition hover:bg-nanhu-gold/25"
          >
            <MonitorPlay class="h-4 w-4" />
            <span>预览大堂大屏</span>
          </RouterLink>
        </div>
      </div>
    </section>

    <!-- Urgent Unacknowledged Alert Banner -->
    <div
      v-if="unackedCount > 0"
      class="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-nanhu-cinnabar/35 bg-nanhu-cinnabar-wash px-4 py-3 text-nanhu-cinnabar"
    >
      <div class="flex items-center gap-2.5">
        <ShieldAlert class="h-5 w-5 shrink-0 text-nanhu-cinnabar" />
        <p class="text-xs font-semibold sm:text-sm">
          当前有 {{ unackedCount }} 条待处理人工接手 / 安全告警，请前台及时确认处置！
        </p>
      </div>
      <button
        type="button"
        class="rounded-xl bg-nanhu-cinnabar px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-700"
        @click="alertDrawerOpen = true"
      >
        查看并接手
      </button>
    </div>

    <!-- Top KPI Cards -->
    <section class="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <article class="nanhu-card p-4">
        <div class="flex items-center justify-between text-xs text-nanhu-ink-muted">
          <span class="font-medium">平均语音首响延迟</span>
          <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
            <Clock class="h-4 w-4" />
          </span>
        </div>
        <p class="mt-2 font-serif text-2xl font-bold tabular-nums text-nanhu-jade">
          {{ activeSummary ? `${activeSummary.kpis.avg_response_ms} ms` : '--' }}
        </p>
        <p class="mt-1 text-[11px] text-nanhu-ink-subtle">
          累计四语迎宾交互 {{ activeSummary?.kpis.total_dialogue_turns ?? 0 }} 轮
        </p>
      </article>

      <article class="nanhu-card p-4">
        <div class="flex items-center justify-between text-xs text-nanhu-ink-muted">
          <span class="font-medium">大堂带路成功率</span>
          <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade-soft">
            <Compass class="h-4 w-4" />
          </span>
        </div>
        <p class="mt-2 font-serif text-2xl font-bold tabular-nums text-nanhu-jade">
          {{ activeSummary ? `${activeSummary.kpis.nav_success_rate}%` : '--' }}
        </p>
        <p class="mt-1 text-[11px] text-nanhu-ink-subtle">
          成功抵达 {{ activeSummary?.kpis.nav_arrived_count ?? 0 }} /
          {{ activeSummary?.kpis.nav_total_terminal ?? 0 }} 次导览
        </p>
      </article>

      <article class="nanhu-card p-4">
        <div class="flex items-center justify-between text-xs text-nanhu-ink-muted">
          <span class="font-medium">综合任务完成率</span>
          <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-emerald-50 text-emerald-700">
            <CheckCircle2 class="h-4 w-4" />
          </span>
        </div>
        <p class="mt-2 font-serif text-2xl font-bold tabular-nums text-emerald-700">
          {{ activeSummary ? `${activeSummary.kpis.task_completion_rate}%` : '--' }}
        </p>
        <p class="mt-1 text-[11px] text-nanhu-ink-subtle">
          调度锁：{{ activeSummary?.mutex.idle ? '空闲 (IDLE)' : activeSummary?.mutex.current?.priority_name || '运行中' }}
        </p>
      </article>

      <article class="nanhu-card p-4">
        <div class="flex items-center justify-between text-xs text-nanhu-ink-muted">
          <span class="font-medium">A3-Ultra 本体健康</span>
          <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
            <Bot class="h-4 w-4" />
          </span>
        </div>
        <div class="mt-2 flex items-baseline justify-between gap-2">
          <span class="inline-flex items-center gap-1.5 font-serif text-2xl font-bold tabular-nums text-nanhu-jade">
            <BatteryCharging
              class="h-5 w-5"
              :class="(batteryPct ?? 100) < 20 ? 'text-nanhu-cinnabar' : 'text-emerald-600'"
            />
            {{ batteryPct !== null ? `${batteryPct.toFixed(0)}%` : '--' }}
          </span>
          <span
            class="rounded-full px-2 py-0.5 text-[11px] font-semibold"
            :class="
              activeSummary?.robot.estop
                ? 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
                : activeSummary?.robot.online
                  ? 'bg-emerald-100 text-emerald-700'
                  : 'bg-nanhu-mist text-nanhu-ink-muted'
            "
          >
            {{
              activeSummary?.robot.estop
                ? 'ESTOP 急停'
                : activeSummary?.robot.online
                  ? activeSummary.robot.active_mode
                  : 'OFFLINE'
            }}
          </span>
        </div>
        <div class="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-nanhu-mist">
          <div
            class="h-full rounded-full transition-all duration-500"
            :class="(batteryPct ?? 100) < 20 ? 'bg-nanhu-cinnabar' : 'bg-emerald-600'"
            :style="{ width: `${Math.max(0, Math.min(100, batteryPct ?? 0))}%` }"
          />
        </div>
        <p class="mt-1 truncate text-[11px] text-nanhu-ink-subtle">
          {{ activeSummary?.robot.device_id || 'a3u-nanhu-01' }} ·
          {{ activeSummary?.robot.pose?.floor || '1F' }}
        </p>
      </article>
    </section>

    <!-- Charts Row -->
    <section class="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
      <TopDemandsChart :items="activeSummary?.top_demands ?? []" />
      <DialogueOtaChart
        :stats="
          activeSummary?.dialogue_stats ?? {
            total_turns: 0,
            resolved_turns: 0,
            ota_triggered_count: 0,
            escalated_count: 0,
            by_lang: { zh: 0, en: 0, ja: 0, ko: 0 }
          }
        "
      />
    </section>

    <!-- Module B PMS Summary + Challenge 3 Whitelist -->
    <section class="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-12">
      <div class="xl:col-span-6">
        <PmsSummaryCard v-if="activeSummary" :pms="activeSummary.pms_summary" />
      </div>
      <div class="xl:col-span-6">
        <FloorWhitelistPanel
          :whitelist="whitelistData?.whitelist ?? null"
          :elevator-events="whitelistData?.elevator_events ?? []"
          @updated="loadWhitelist"
        />
      </div>
    </section>

    <!-- Lobby 11-POI Guide + Live Event Feed -->
    <section class="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-12">
      <!-- 1F Lobby 11-Point Concierge Directory -->
      <article class="nanhu-card p-4 sm:p-5 xl:col-span-6">
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
              <MapPin class="h-4 w-4" />
            </span>
            <h2 class="font-serif text-sm font-bold text-nanhu-jade sm:text-base">1F 大堂 11 点位礼宾导览图谱</h2>
          </div>
          <span class="text-[11px] text-nanhu-ink-subtle">标准导览契约</span>
        </div>

        <div class="mt-3.5 space-y-3">
          <div v-for="group in poiGroups" :key="group.zone">
            <p class="mb-1.5 text-[11px] font-semibold tracking-wider text-nanhu-gold-dark">
              {{ group.zone }}
            </p>
            <div class="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
              <div
                v-for="poi in group.items"
                :key="poi.poi_id"
                class="flex items-start justify-between gap-2 rounded-xl border px-2.5 py-2 text-xs transition"
                :class="
                  recentVisitedPois.has(poi.poi_id)
                    ? 'border-nanhu-gold bg-nanhu-gold-wash/65'
                    : 'border-nanhu-border bg-white/85'
                "
              >
                <div class="min-w-0">
                  <div class="flex items-center gap-1.5">
                    <span
                      v-if="recentVisitedPois.has(poi.poi_id)"
                      class="h-2 w-2 shrink-0 rounded-full bg-nanhu-gold-dark animate-pulse"
                    />
                    <p class="font-semibold leading-snug text-nanhu-jade">{{ poi.name_zh }}</p>
                  </div>
                  <p class="mt-0.5 text-[10px] leading-snug text-nanhu-ink-subtle">{{ poi.note }}</p>
                </div>
                <span class="shrink-0 rounded bg-nanhu-mist px-1.5 py-0.5 text-[10px] font-medium text-nanhu-jade-soft">
                  {{ poi.floor }}
                </span>
              </div>
            </div>
          </div>
        </div>
      </article>

      <!-- Live Event Feed -->
      <article class="nanhu-card p-4 sm:p-5 xl:col-span-6">
        <div class="flex items-center justify-between">
          <div class="flex items-center gap-2">
            <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-emerald-50 text-emerald-700">
              <Radio class="h-4 w-4" />
            </span>
            <h2 class="font-serif text-sm font-bold text-nanhu-jade sm:text-base">全链路实时事件流水</h2>
          </div>
          <span class="rounded-full border border-nanhu-border bg-white px-2.5 py-0.5 text-[11px] text-nanhu-ink-subtle">
            仅展示脱敏业务字段
          </span>
        </div>

        <div
          v-if="mergedEvents.length === 0"
          class="mt-4 rounded-xl border border-dashed border-nanhu-border bg-white/60 py-10 text-center text-xs text-nanhu-ink-subtle"
        >
          暂无事件流水
        </div>

        <div v-else class="mt-3 divide-y divide-nanhu-border/70">
          <div
            v-for="evt in mergedEvents"
            :key="evt.event_id"
            class="flex flex-wrap items-center justify-between gap-2 py-2.5 text-xs"
          >
            <div class="flex min-w-0 flex-wrap items-center gap-2">
              <Activity class="h-3.5 w-3.5 shrink-0 text-nanhu-gold-dark" />
              <span class="rounded-md border border-nanhu-border bg-white px-2 py-0.5 text-[11px] font-semibold text-nanhu-jade">
                {{ formatEventType(evt.event_type) }}
              </span>
              <span class="text-[11px] text-nanhu-ink-muted">{{ formatSourceModule(evt.source_module) }}</span>
              <span
                v-if="evt.status"
                class="rounded bg-emerald-50 px-1.5 py-0.5 text-[11px] font-medium text-emerald-700"
              >
                {{ evt.status }}
              </span>
            </div>
            <span class="tabular-nums text-[11px] text-nanhu-ink-subtle">
              {{ evt.timestamp.replace('T', ' ').slice(0, 19) }}
            </span>
          </div>
        </div>
      </article>
    </section>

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
