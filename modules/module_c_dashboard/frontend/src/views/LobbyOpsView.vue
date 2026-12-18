<script setup lang="ts">
import { Activity, MapPin, Radio } from 'lucide-vue-next'
import { computed } from 'vue'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import EstopModal from '@/components/EstopModal.vue'
import PmsSummaryCard from '@/components/PmsSummaryCard.vue'
import { useHotelWorkspace } from '@/composables/useHotelWorkspace'
import {
  eventStatusClass,
  formatEventStatus,
  formatEventType,
  formatSourceModule,
  HOTEL_POIS
} from '@/data/hotelCatalog'

const {
  activeSummary,
  alerts,
  alertNotice,
  estopNotice,
  mergedEvents,
  unackedCount,
  wsConnected,
  lastUpdatedAt,
  alertDrawerOpen,
  estopModalOpen,
  estopLoading,
  ackingId,
  toastMsg,
  refreshBase,
  handleAcknowledge,
  handleEstopConfirm
} = useHotelWorkspace({ eventLimit: 18 })

const robot = computed(() => activeSummary.value?.robot)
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
</script>

<template>
  <AppShell
    :estop-notice="estopNotice"
    :ws-connected="wsConnected"
    :robot-online="Boolean(activeSummary?.robot.online)"
    :unacked-count="unackedCount"
    :last-updated-at="activeSummary?.generated_at || lastUpdatedAt"
    @open-alerts="alertDrawerOpen = true"
    @open-estop="estopModalOpen = true"
    @refresh="refreshBase"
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

    <div class="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <!-- Left 7 cols: PMS Summary + Lobby Live Event Feed -->
      <div class="space-y-4 lg:col-span-7">
        <PmsSummaryCard v-if="activeSummary" :pms="activeSummary.pms_summary" />
        <div v-else class="nanhu-card grid h-80 place-items-center text-sm text-nanhu-ink-muted sm:h-60" role="status">
          正在获取房态
        </div>

        <section id="activity" class="nanhu-card scroll-mt-20 p-4 sm:p-5">
          <div class="flex items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-emerald-50 text-emerald-700">
                <Radio class="h-4 w-4" />
              </span>
              <h2 class="panel-heading">最近服务动态</h2>
            </div>
            <span class="rounded-full border border-nanhu-border bg-white px-2.5 py-0.5 text-xs text-nanhu-ink-subtle">
              最近 {{ mergedEvents.length }} 条
            </span>
          </div>

          <div
            v-if="mergedEvents.length === 0"
            class="mt-3 rounded-xl border border-dashed border-nanhu-border bg-white/60 py-8 text-center text-xs text-nanhu-ink-subtle"
          >
            暂无实时业务动态
          </div>

          <div v-else class="mt-3 max-h-96 divide-y divide-nanhu-border/70 overflow-y-auto pr-1">
            <div
              v-for="evt in mergedEvents"
              :key="evt.event_id"
              class="flex flex-wrap items-center justify-between gap-2 py-3 text-[13px]"
            >
              <div class="flex min-w-0 flex-wrap items-center gap-2">
                <Activity class="h-3.5 w-3.5 shrink-0 text-nanhu-gold-dark" />
                <span class="font-medium text-nanhu-ink">
                  {{ formatEventType(evt.event_type) }}
                  <template v-if="evt.event_type === 'nav_task_event' && poiName(evt.payload.poi_id)">
                    · {{ poiName(evt.payload.poi_id) }}
                  </template>
                </span>
                <span class="text-xs text-nanhu-ink-muted">{{ formatSourceModule(evt.source_module) }}</span>
                <span
                  v-if="evt.status"
                  class="rounded-md px-2 py-0.5 text-xs font-medium"
                  :class="eventStatusClass(evt.status)"
                >
                  {{ formatEventStatus(evt.status) }}
                </span>
              </div>
              <span class="tabular-nums text-xs text-nanhu-ink-subtle">
                {{ evt.timestamp.replace('T', ' ').slice(0, 19) }}
              </span>
            </div>
          </div>
        </section>
      </div>

      <!-- Right 5 cols: 1F Lobby 11-Point Concierge Directory -->
      <aside class="lg:col-span-5">
        <section class="nanhu-card h-full p-4 sm:p-5">
          <div class="flex items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
                <MapPin class="h-4 w-4" />
              </span>
              <h2 class="panel-heading">大堂导览</h2>
            </div>
            <span class="text-xs text-nanhu-ink-subtle">{{ HOTEL_POIS.length }} 个服务点</span>
          </div>

          <div class="mt-3 flex flex-wrap justify-between gap-2 rounded-xl bg-nanhu-mist px-3 py-2 text-xs text-nanhu-jade">
            <span>机器人楼层 · {{ wsConnected && robot?.online && robot.localization_ok && robot.pose?.floor || '未知' }}</span>
            <span v-if="poiName(destination)">正在前往 · {{ poiName(destination) }}</span>
          </div>
          <div class="mt-4 space-y-3.5">
            <div v-for="group in poiGroups" :key="group.zone">
              <p class="mb-1.5 text-xs font-semibold tracking-wider text-nanhu-gold-dark">
                {{ group.zone }}
              </p>
              <div class="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-2">
                <div
                  v-for="poi in group.items"
                  :key="poi.poi_id"
                  class="flex flex-col-reverse items-start justify-end gap-1.5 rounded-xl border px-3 py-3 text-[13px] transition xl:flex-row xl:justify-between"
                  :class="
                    destination === poi.poi_id ? 'border-nanhu-jade bg-nanhu-mist'
                      : recentVisitedPois.has(poi.poi_id) ? 'border-nanhu-gold bg-nanhu-gold-wash/65'
                        : 'border-nanhu-border bg-white/90'
                  "
                >
                  <div class="min-w-0">
                    <div class="flex items-center gap-1.5">
                      <p class="font-semibold leading-snug text-nanhu-jade">{{ poi.name_zh }}</p>
                    </div>
                    <p class="mt-0.5 text-xs leading-relaxed text-nanhu-ink-subtle">{{ poi.note }}</p>
                    <p v-if="destination === poi.poi_id" class="mt-1 text-xs font-medium text-nanhu-jade">当前目的地</p>
                    <p v-else-if="recentVisitedPois.has(poi.poi_id)" class="mt-1 text-xs font-medium text-nanhu-gold-dark">近期已到达</p>
                  </div>
                  <span class="shrink-0 rounded bg-nanhu-mist px-1.5 py-0.5 text-[11px] font-medium text-nanhu-jade-soft">
                    {{ poi.floor }}
                  </span>
                </div>
              </div>
            </div>
          </div>
        </section>
      </aside>
    </div>

    <AlertBellDrawer
      :notice="alertNotice"
      :unacked-count="unackedCount"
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
