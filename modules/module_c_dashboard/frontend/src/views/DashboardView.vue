<script setup lang="ts">
import {
  Activity,
  BatteryCharging,
  Bot,
  CheckCircle2,
  Clock,
  Compass,
  Radio,
  ShieldAlert
} from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import DialogueOtaChart from '@/components/DialogueOtaChart.vue'
import EstopModal from '@/components/EstopModal.vue'
import FloorWhitelistPanel from '@/components/FloorWhitelistPanel.vue'
import PmsSummaryCard from '@/components/PmsSummaryCard.vue'
import TopDemandsChart from '@/components/TopDemandsChart.vue'
import { useDashboardSocket } from '@/composables/useDashboardSocket'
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
  void refreshAll()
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
          : 'border-red-200 bg-red-50 text-red-800'
      "
    >
      <span>{{ toastMsg.text }}</span>
    </div>

    <!-- Urgent Unacknowledged Alert Banner -->
    <div
      v-if="unackedCount > 0"
      class="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-red-900"
    >
      <div class="flex items-center gap-2.5">
        <ShieldAlert class="h-5 w-5 shrink-0 text-red-600" />
        <p class="text-xs font-semibold sm:text-sm">
          当前有 {{ unackedCount }} 条待处理人工接手 / 安全告警，请前台及时确认处置！
        </p>
      </div>
      <button
        type="button"
        class="rounded-xl bg-red-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-700"
        @click="alertDrawerOpen = true"
      >
        查看并接手
      </button>
    </div>

    <!-- Top KPI Cards -->
    <section class="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <article class="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
        <div class="flex items-center justify-between text-xs text-slate-500">
          <span>平均语音首响延迟</span>
          <Clock class="h-4 w-4 text-brand-gold-dark" />
        </div>
        <p class="mt-2 text-2xl font-bold tabular-nums text-slate-900">
          {{ activeSummary ? `${activeSummary.kpis.avg_response_ms} ms` : '--' }}
        </p>
        <p class="mt-1 text-[11px] text-slate-400">
          累计多语交互 {{ activeSummary?.kpis.total_dialogue_turns ?? 0 }} 轮
        </p>
      </article>

      <article class="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
        <div class="flex items-center justify-between text-xs text-slate-500">
          <span>大堂带路成功率</span>
          <Compass class="h-4 w-4 text-sky-600" />
        </div>
        <p class="mt-2 text-2xl font-bold tabular-nums text-slate-900">
          {{ activeSummary ? `${activeSummary.kpis.nav_success_rate}%` : '--' }}
        </p>
        <p class="mt-1 text-[11px] text-slate-400">
          成功抵达 {{ activeSummary?.kpis.nav_arrived_count ?? 0 }} /
          {{ activeSummary?.kpis.nav_total_terminal ?? 0 }} 次导航
        </p>
      </article>

      <article class="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
        <div class="flex items-center justify-between text-xs text-slate-500">
          <span>综合任务完成率</span>
          <CheckCircle2 class="h-4 w-4 text-emerald-600" />
        </div>
        <p class="mt-2 text-2xl font-bold tabular-nums text-emerald-600">
          {{ activeSummary ? `${activeSummary.kpis.task_completion_rate}%` : '--' }}
        </p>
        <p class="mt-1 text-[11px] text-slate-400">
          当前互斥锁：{{ activeSummary?.mutex.idle ? '空闲 (IDLE)' : activeSummary?.mutex.current?.priority_name || '运行中' }}
        </p>
      </article>

      <article class="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
        <div class="flex items-center justify-between text-xs text-slate-500">
          <span>A3-Ultra 本体健康</span>
          <Bot class="h-4 w-4 text-slate-700" />
        </div>
        <div class="mt-2 flex items-baseline justify-between gap-2">
          <span class="inline-flex items-center gap-1.5 text-2xl font-bold tabular-nums text-slate-900">
            <BatteryCharging
              class="h-5 w-5"
              :class="
                (activeSummary?.robot.battery_pct ?? 100) < 20 ? 'text-red-600' : 'text-emerald-600'
              "
            />
            {{
              activeSummary && activeSummary.robot.battery_pct !== null
                ? `${activeSummary.robot.battery_pct.toFixed(0)}%`
                : '--'
            }}
          </span>
          <span
            class="rounded-full px-2 py-0.5 text-[11px] font-semibold"
            :class="
              activeSummary?.robot.estop
                ? 'bg-red-100 text-red-700'
                : activeSummary?.robot.online
                  ? 'bg-emerald-100 text-emerald-700'
                  : 'bg-slate-100 text-slate-600'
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
        <p class="mt-1 truncate text-[11px] text-slate-400">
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
        <PmsSummaryCard
          v-if="activeSummary"
          :pms="activeSummary.pms_summary"
        />
      </div>
      <div class="xl:col-span-6">
        <FloorWhitelistPanel
          :whitelist="whitelistData?.whitelist ?? null"
          :elevator-events="whitelistData?.elevator_events ?? []"
          @updated="loadWhitelist"
        />
      </div>
    </section>

    <!-- Live Event Feed -->
    <section class="mt-4 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5">
      <div class="flex items-center justify-between">
        <div class="flex items-center gap-2">
          <Radio class="h-4 w-4 text-emerald-600" />
          <h2 class="text-sm font-semibold text-slate-900 sm:text-base">全链路实时事件流水</h2>
        </div>
        <span class="text-xs text-slate-400">仅展示脱敏业务字段</span>
      </div>

      <div v-if="mergedEvents.length === 0" class="py-8 text-center text-xs text-slate-400">
        暂无事件流水
      </div>

      <div v-else class="mt-3 divide-y divide-slate-100">
        <div
          v-for="evt in mergedEvents"
          :key="evt.event_id"
          class="flex flex-wrap items-center justify-between gap-2 py-2.5 text-xs"
        >
          <div class="flex min-w-0 items-center gap-2">
            <Activity class="h-3.5 w-3.5 shrink-0 text-slate-400" />
            <span class="rounded bg-slate-100 px-2 py-0.5 font-mono text-[11px] font-medium text-slate-700">
              {{ evt.event_type }}
            </span>
            <span class="text-slate-500">{{ evt.source_module }}</span>
            <span v-if="evt.status" class="rounded bg-emerald-50 px-1.5 py-0.5 text-[11px] text-emerald-700">
              {{ evt.status }}
            </span>
          </div>
          <span class="tabular-nums text-[11px] text-slate-400">
            {{ evt.timestamp.replace('T', ' ').slice(0, 19) }}
          </span>
        </div>
      </div>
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
