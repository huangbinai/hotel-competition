<script setup lang="ts">
import {
  AlertOctagon,
  AlertTriangle,
  Bell,
  CheckCircle2,
  MapPin,
  ShieldCheck
} from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import EstopModal from '@/components/EstopModal.vue'
import FloorWhitelistPanel from '@/components/FloorWhitelistPanel.vue'
import { useHotelWorkspace } from '@/composables/useHotelWorkspace'
import { formatAlertCode, formatAlertLocation, formatRobotMode, formatSourceModule } from '@/data/hotelCatalog'
import { api } from '@/services/api'
import type { WhitelistResponse } from '@/types/api'

const whitelistData = ref<WhitelistResponse | null>(null)
const alertFilter = ref<'pending' | 'all'>('pending')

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
  estopNotice,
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
  handleAcknowledge,
  handleEstopConfirm
} = useHotelWorkspace({
  eventLimit: 10,
  onEvent: (evt) => {
    if (evt.event_type === 'elevator_task_event') {
      void loadWhitelist()
    }
  }
})

const filteredAlerts = computed(() => {
  if (alertFilter.value === 'pending') {
    return alerts.value.filter((a) => !a.acknowledged)
  }
  return alerts.value
})

async function refreshAll() {
  await Promise.all([refreshBase(), loadWhitelist()])
}

onMounted(() => {
  void loadWhitelist()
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

    <div class="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <!-- Left 7 cols: Floor Whitelist Panel -->
      <div class="lg:col-span-7">
        <FloorWhitelistPanel
          :whitelist="whitelistData?.whitelist ?? null"
          :elevator-events="whitelistData?.elevator_events ?? []"
          @updated="loadWhitelist"
        />
      </div>

      <!-- Right 5 cols: Robot Safety Card + Front Desk Alerts -->
      <aside class="space-y-4 lg:col-span-5">
        <!-- Robot Safety Overview -->
        <section class="nanhu-card p-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
                <ShieldCheck class="h-4 w-4" />
              </span>
              <h2 class="panel-heading">机器人状态</h2>
            </div>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded-lg bg-nanhu-cinnabar px-2.5 py-1.5 text-xs font-bold text-white hover:bg-red-700"
              @click="estopModalOpen = true"
            >
              <AlertOctagon class="h-3.5 w-3.5" />
              <span>触发软急停</span>
            </button>
          </div>

          <div class="mt-3 grid grid-cols-2 gap-2.5 text-xs">
            <div class="rounded-xl border border-nanhu-border bg-white px-3 py-2.5">
              <p class="text-xs text-nanhu-ink-muted">在线与执勤模式</p>
              <p class="mt-1 font-semibold text-nanhu-jade">
                {{
                  activeSummary?.robot.online && activeSummary.robot.estop
                    ? '安全急停中'
                    : activeSummary?.robot.online
                      ? formatRobotMode(activeSummary.robot.active_mode)
                      : '离线待连'
                }}
              </p>
            </div>
            <div class="rounded-xl border border-nanhu-border bg-white px-3 py-2.5">
              <p class="text-xs text-nanhu-ink-muted">定位与当前楼层</p>
              <p class="mt-1 font-semibold text-nanhu-jade">
                {{ activeSummary?.robot.online && activeSummary.robot.localization_ok && activeSummary.robot.pose?.floor
                  ? `${activeSummary.robot.pose.floor} · 定位正常` : '位置未知' }}
              </p>
            </div>
          </div>
        </section>

        <!-- Front Desk Alerts Center -->
        <section class="nanhu-card p-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-cinnabar-wash text-nanhu-cinnabar">
                <Bell class="h-4 w-4" />
              </span>
              <h2 class="panel-heading">接手与安全告警</h2>
            </div>

            <div class="flex items-center gap-1 rounded-lg border border-nanhu-border bg-white p-0.5 text-xs">
              <button
                type="button"
                class="rounded-md px-2 py-1 font-medium transition"
                :class="alertFilter === 'all' ? 'bg-nanhu-jade text-nanhu-gold-light' : 'text-nanhu-ink-muted'"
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
            class="mt-3 flex flex-col items-center justify-center rounded-xl border border-dashed border-nanhu-border bg-white/60 py-10 text-center"
          >
            <CheckCircle2 class="h-8 w-8 text-emerald-600" />
            <p class="mt-2 text-xs font-semibold text-nanhu-jade">当前无待处置安全告警</p>
            <p class="mt-0.5 text-xs text-nanhu-ink-subtle">有新告警时会在这里显示</p>
          </div>

          <div v-else class="mt-3 max-h-[25rem] space-y-2.5 overflow-y-auto pr-1">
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
              <div class="flex flex-wrap items-center justify-between gap-2">
                <span class="inline-flex break-all items-center gap-1 font-semibold text-nanhu-cinnabar">
                  <AlertTriangle class="h-3.5 w-3.5" />
                  {{ formatAlertCode(alert.code) }}
                </span>
                <span class="tabular-nums text-xs text-nanhu-ink-subtle">
                  {{ alert.created_at.replace('T', ' ').slice(0, 19) }}
                </span>
              </div>
              <p class="mt-1.5 font-medium leading-snug text-nanhu-ink">{{ alert.message }}</p>
              <div class="mt-2 flex flex-wrap items-center justify-between gap-2">
                <div class="flex items-center gap-2 text-xs text-nanhu-ink-muted">
                  <span>{{ formatSourceModule(alert.source_module) }}</span>
                  <span v-if="alert.location_poi" class="inline-flex items-center gap-0.5">
                    <MapPin class="h-3 w-3 text-nanhu-gold-dark" />
                    {{ formatAlertLocation(alert.location_poi) }}
                  </span>
                </div>
                <span
                  v-if="alert.acknowledged"
                  class="inline-flex items-center gap-1 rounded-md bg-emerald-100 px-2 py-0.5 text-xs font-medium text-emerald-800"
                >
                  <CheckCircle2 class="h-3 w-3" />
                  {{ alert.acknowledged_by || 'manager' }} 已接手
                </span>
                <button
                  v-else
                  type="button"
                  class="inline-flex items-center gap-1 rounded-lg bg-nanhu-jade px-2.5 py-1 text-xs font-semibold text-nanhu-gold-light hover:bg-nanhu-jade-mid disabled:opacity-50"
                  :disabled="ackingId !== null"
                  @click="handleAcknowledge(alert.alert_id)"
                >
                  <CheckCircle2 class="h-3 w-3" />
                  {{ ackingId === alert.alert_id ? '处理中…' : '确认接手' }}
                </button>
              </div>
            </article>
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
