<script setup lang="ts">
import {
  ArrowUpRight, Battery, BatteryCharging, Bot, ChevronRight, CircleCheckBig,
  Clock3, Compass, MapPin, ShieldAlert
} from 'lucide-vue-next'
import { computed } from 'vue'
import pagoda from '@/assets/nanhu-pagoda.svg'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import DialogueOtaChart from '@/components/DialogueOtaChart.vue'
import EstopModal from '@/components/EstopModal.vue'
import TopDemandsChart from '@/components/TopDemandsChart.vue'
import { useHotelWorkspace } from '@/composables/useHotelWorkspace'
import { eventStatusClass, formatEventStatus, formatEventType, formatRobotMode, formatSourceModule } from '@/data/hotelCatalog'

const {
  activeSummary, alerts, mergedEvents, unackedCount, wsConnected, lastUpdatedAt,
  alertDrawerOpen, estopModalOpen, estopLoading, ackingId, toastMsg, refreshBase,
  handleAcknowledge, handleEstopConfirm
} = useHotelWorkspace({ eventLimit: 6 })

const robot = computed(() => activeSummary.value?.robot)
const kpis = computed(() => activeSummary.value?.kpis)
const pms = computed(() => activeSummary.value?.pms_summary)
const occupancy = computed(() => pms.value?.occupancy)
const batteryPct = computed(() => robot.value?.online ? robot.value.battery_pct : null)
const robotStatus = computed(() => {
  const current = robot.value
  if (!current) return '正在连接'
  if (current.estop) return '已急停'
  if (!current.online) return '机器人离线'
  return formatRobotMode(current.active_mode)
})
const metrics = computed(() => {
  const k = kpis.value
  return [
    {
      label: '平均首响时间', icon: Clock3, unit: 'ms',
      value: k?.total_dialogue_turns && k.avg_response_ms > 0 ? k.avg_response_ms : null,
      note: k ? `累计对话 ${k.total_dialogue_turns} 轮` : '等待数据'
    },
    {
      label: '带路成功率', icon: Compass, unit: '%',
      value: k?.nav_total_terminal ? k.nav_success_rate : null,
      note: k?.nav_total_terminal ? `成功 ${k.nav_arrived_count} / ${k.nav_total_terminal} 次` : '暂无带路记录'
    },
    {
      label: '任务完成率', icon: CircleCheckBig, unit: '%',
      value: k?.task_completion_rate ?? null,
      note: '全部服务任务'
    }
  ]
})
</script>

<template>
  <AppShell
    :ws-connected="wsConnected" :robot-online="Boolean(robot?.online)" :unacked-count="unackedCount"
    :last-updated-at="activeSummary?.generated_at || lastUpdatedAt"
    @open-alerts="alertDrawerOpen = true" @open-estop="estopModalOpen = true" @refresh="refreshBase"
  >
    <div v-if="toastMsg" role="status" class="mb-4 rounded-xl border px-4 py-3 text-sm"
      :class="toastMsg.ok ? 'border-emerald-200 bg-emerald-50 text-emerald-800' : 'border-red-200 bg-red-50 text-red-800'">
      {{ toastMsg.text }}
    </div>
    <div v-if="unackedCount" role="alert" class="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-red-200 bg-nanhu-cinnabar-wash px-4 py-2.5 text-sm font-medium text-red-800">
      <span class="inline-flex items-center gap-2"><ShieldAlert class="h-5 w-5" />{{ unackedCount }} 条告警待处理</span>
      <button class="rounded-lg bg-nanhu-cinnabar px-3 py-2 text-white hover:bg-red-700" @click="alertDrawerOpen = true">查看并接手</button>
    </div>

    <div class="grid grid-cols-1 gap-3 sm:gap-4 lg:grid-cols-12 xl:gap-5">
      <RouterLink to="/security" class="relative isolate flex min-h-[122px] flex-col justify-between gap-3 overflow-hidden rounded-2xl bg-nanhu-jade px-5 py-4 text-white sm:p-6 lg:col-span-4">
        <img :src="pagoda" alt="" class="pointer-events-none absolute bottom-0 right-0 -z-10 h-[84%] max-w-none opacity-90" />
        <div class="absolute inset-0 -z-10 bg-gradient-to-r from-nanhu-jade via-nanhu-jade/60 to-transparent" />
        <div class="flex items-center justify-between text-sm text-nanhu-gold-light">
          <span class="inline-flex items-center gap-2"><Bot class="h-5 w-5" />A3-Ultra 礼宾机器人</span>
          <ArrowUpRight class="h-[18px] w-[18px]" />
        </div>
        <div class="flex items-center gap-2.5 text-[23px] font-semibold leading-tight sm:text-[26px]">
          <span class="h-2.5 w-2.5 rounded-full" :class="robot?.estop || robot?.active_mode === 'FAULT' ? 'bg-red-400' : robot?.online ? 'bg-emerald-300' : 'bg-amber-300'" />
          {{ robotStatus }}
        </div>
        <div class="flex flex-wrap items-center gap-x-5 gap-y-1 text-[13px] text-white/95">
          <span class="inline-flex items-center gap-1.5">
            <component :is="robot?.charging ? BatteryCharging : Battery" class="h-5 w-5" :class="batteryPct != null && batteryPct < 20 ? 'text-red-300' : ''" />
            {{ batteryPct != null ? `${robot?.charging ? '充电中' : '电量'} ${batteryPct.toFixed(0)}%` : '电量未知' }}
          </span>
          <span class="inline-flex items-center gap-1"><MapPin class="h-4 w-4" />{{ robot?.online && robot.localization_ok && robot.pose?.floor || '位置未知' }}</span>
        </div>
      </RouterLink>

      <section aria-label="累计服务指标" class="nanhu-card grid grid-cols-3 items-center divide-x divide-nanhu-border py-5 lg:col-span-8">
        <article v-for="metric in metrics" :key="metric.label" class="min-w-0 px-1 text-center sm:px-5 sm:text-left xl:px-8">
          <h2 class="flex items-center justify-center gap-2 whitespace-nowrap text-xs font-medium text-nanhu-ink-muted sm:justify-start sm:text-sm">
            <component :is="metric.icon" class="hidden h-[18px] w-[18px] text-nanhu-jade-soft sm:block" />
            {{ metric.label }}
          </h2>
          <p class="my-2 whitespace-nowrap text-[clamp(1rem,5vw,1.5rem)] font-semibold leading-tight tabular-nums sm:text-[30px] xl:text-[34px]">
            {{ metric.value ?? '—' }}<span v-if="metric.value != null" class="ml-0.5 text-[11px] font-medium text-nanhu-ink-muted sm:ml-1 sm:text-lg">{{ metric.unit }}</span>
          </p>
          <p class="text-[11px] text-nanhu-ink-muted sm:text-[13px]">{{ metric.note }}</p>
        </article>
      </section>

      <TopDemandsChart class="lg:col-span-6" :items="activeSummary?.top_demands ?? []" />
      <DialogueOtaChart class="lg:col-span-6" :stats="activeSummary?.dialogue_stats" />

      <section class="nanhu-card px-4 py-5 sm:px-6 lg:col-span-8">
        <div class="mb-2.5 flex items-center justify-between">
          <h2 class="panel-heading">最近服务动态</h2>
          <RouterLink to="/lobby#activity" class="panel-link">更多动态<ChevronRight class="h-4 w-4" /></RouterLink>
        </div>
        <p v-if="!mergedEvents.length" class="py-10 text-center text-sm text-nanhu-ink-muted">暂无服务记录</p>
        <ul v-else class="divide-y divide-nanhu-border/75">
          <li v-for="event in mergedEvents.slice(0,4)" :key="event.event_id" class="grid grid-cols-[1fr_auto_auto] items-center gap-3 py-2.5 text-[13px] sm:grid-cols-[1.1fr_1fr_6rem_5rem] sm:text-sm">
            <span class="font-medium">{{ formatEventType(event.event_type) }}</span>
            <span class="hidden text-nanhu-ink-muted sm:block">{{ formatSourceModule(event.source_module) }}</span>
            <span class="justify-self-start rounded-md px-2 py-0.5 text-xs font-medium" :class="eventStatusClass(event.status || '')">
              {{ formatEventStatus(event.status) || '已记录' }}
            </span>
            <time :datetime="event.timestamp" class="text-right text-xs tabular-nums text-nanhu-ink-muted sm:text-[13px]">{{ event.timestamp.slice(11, 19) }}</time>
          </li>
        </ul>
      </section>

      <section class="nanhu-card flex flex-col px-4 py-5 sm:px-6 lg:col-span-4">
        <div class="flex items-center justify-between gap-2">
          <h2 class="panel-heading">今日房态</h2>
          <RouterLink to="/lobby" class="panel-link">房态详情<ChevronRight class="h-4 w-4" /></RouterLink>
        </div>
        <div class="my-5 flex items-baseline justify-between gap-2">
          <span class="text-sm text-nanhu-ink-muted">入住率</span>
          <strong class="text-[28px] font-semibold leading-none tabular-nums">{{ occupancy ? `${occupancy.occupancy_rate}%` : '—' }}</strong>
        </div>
        <div v-if="occupancy" class="h-2 overflow-hidden rounded-full bg-nanhu-mist">
          <div class="h-full rounded-full bg-nanhu-jade-soft" :style="{ width: `${Math.min(100,Math.max(0,occupancy.occupancy_rate))}%` }" />
        </div>
        <p class="mt-3 text-[13px] text-nanhu-ink-muted">
          {{ occupancy ? `已入住 ${occupancy.occupied} 间，共 ${occupancy.total} 间` : '尚未获取房态数据' }}
          <span v-if="pms && !pms.bridge.online" class="text-amber-800"> · 房态系统离线</span>
        </p>
        <div class="mt-auto flex flex-wrap justify-between gap-2 pt-5 text-[13px] text-nanhu-ink-muted">
          <span>VIP 迎宾 <strong class="ml-1 text-base text-nanhu-ink">{{ pms?.vip_welcome_count ?? '—' }}</strong> 单</span>
          <span>耗材预警 <strong class="ml-1 text-base" :class="pms?.replenishment_alerts.length ? 'text-red-700' : 'text-nanhu-ink'">{{ pms?.replenishment_date ? pms.replenishment_alerts.length : '—' }}</strong> 项</span>
        </div>
      </section>
    </div>

    <AlertBellDrawer :open="alertDrawerOpen" :alerts="alerts" :acking-id="ackingId" @close="alertDrawerOpen = false" @acknowledge="handleAcknowledge" />
    <EstopModal :open="estopModalOpen" :loading="estopLoading" @close="estopModalOpen = false" @confirm="handleEstopConfirm" />
  </AppShell>
</template>
