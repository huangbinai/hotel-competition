<script setup lang="ts">
import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  Battery,
  BatteryCharging,
  BedDouble,
  Bot,
  CheckCircle2,
  Clock,
  MapPin,
  Navigation,
  PackageCheck
} from 'lucide-vue-next'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import pagoda from '@/assets/nanhu-pagoda.svg'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import DialogueOtaChart from '@/components/DialogueOtaChart.vue'
import EstopModal from '@/components/EstopModal.vue'
import FirstAudioPanel from '@/components/FirstAudioPanel.vue'
import TopDemandsChart from '@/components/TopDemandsChart.vue'
import { useDialogueTrend } from '@/composables/useDialogueTrend'
import { useHotelWorkspace } from '@/composables/useHotelWorkspace'
import {
  eventStatusClass,
  formatEventStatus,
  formatEventType,
  HOTEL_POIS,
  formatRobotMode,
  formatSourceModule
} from '@/data/hotelCatalog'
import type { HubEventItem } from '@/types/api'

const { status: trendStatus, refreshTrend, recordDialogue, trendAt } = useDialogueTrend()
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
} = useHotelWorkspace({ eventLimit: 8, onEvent: recordDialogue, onRefresh: refreshTrend })

const trend = computed(() => trendAt(activeSummary.value?.generated_at))

const robot = computed(() => activeSummary.value?.robot)
const kpis = computed(() => activeSummary.value?.kpis)
const pmsSummary = computed(() => activeSummary.value?.pms_summary)
const occupancy = computed(() => pmsSummary.value?.occupancy ?? null)

const batteryPct = computed(() => {
  const val = robot.value?.online ? robot.value.battery_pct : null
  return typeof val === 'number' && Number.isFinite(val) ? val : null
})

const robotStatus = computed(() => {
  if (!robot.value) return '连接中'
  if (robot.value.estop) return '急停锁定'
  if (!robot.value.online) return '当前离线'
  if (robot.value.alerts?.some(item => item.code === 'OBSERVE_ONLY')) return '只读联调'
  return formatRobotMode(robot.value.active_mode)
})

const robotLocation = computed(() => {
  const r = robot.value
  if (!r || !r.online || !r.localization_ok || !r.pose?.floor) return '位置未知'
  return `${r.pose.floor}`
})

const firstResponseText = computed(() => {
  const ms = kpis.value?.avg_response_ms
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) return '--'
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)}`
  return `${Math.round(ms)}`
})

const firstResponseUnit = computed(() => {
  const ms = kpis.value?.avg_response_ms
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) return ''
  return ms >= 1000 ? 's' : 'ms'
})

const replenishmentAlerts = computed(() => pmsSummary.value?.replenishment_alerts ?? [])

function formatTime(iso: string) {
  if (!iso) return ''
  return iso.replace('T', ' ').slice(11, 19)
}

function summarizeEvent(evt: HubEventItem): string {
  const p = evt.payload || {}
  const parts: string[] = []
  const poi = HOTEL_POIS.find(item => item.poi_id === p.poi_id)
  if (poi) parts.push(poi.name_zh)
  if (typeof p.target_poi === 'string' && p.target_poi) parts.push(`点位 ${p.target_poi}`)
  if (typeof p.poi === 'string' && p.poi) parts.push(`点位 ${p.poi}`)
  if (typeof p.demand_category === 'string' && p.demand_category) parts.push(p.demand_category)
  if (typeof p.message === 'string' && p.message) parts.push(p.message)
  if (typeof p.program_name === 'string' && p.program_name) parts.push(p.program_name)
  if (parts.length > 0) return parts.join(' · ')
  if (evt.task_id) return `任务 ${evt.task_id}`
  return '状态已同步'
}
</script>

<template>
  <AppShell
    :estop-notice="estopNotice"
    :ws-connected="wsConnected"
    :robot-online="robot?.online ?? false"
    :unacked-count="unackedCount"
    :last-updated-at="lastUpdatedAt"
    @open-alerts="alertDrawerOpen = true"
    @open-estop="estopModalOpen = true"
    @refresh="refreshBase"
  >
    <div class="space-y-4 sm:space-y-5">
      <section
        aria-label="核心运行指标"
        class="nanhu-hero-banner relative isolate overflow-hidden rounded-[18px] px-6 py-5 text-white shadow-sm sm:px-7 sm:py-6"
      >
        <img
          :src="pagoda"
          alt=""
          class="pointer-events-none absolute bottom-0 right-2 -z-10 h-[92%] max-w-none select-none opacity-65 sm:right-6"
        />
        <div
          class="pointer-events-none absolute inset-0 -z-10 bg-gradient-to-r from-nanhu-jade-deep/75 via-nanhu-jade-deep/30 to-nanhu-jade-deep/45"
        />

        <div class="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-4 lg:gap-0 lg:divide-x lg:divide-white/15">
          <RouterLink
            to="/dispatch"
            class="group flex flex-col justify-between gap-2 transition hover:opacity-95 lg:pr-6"
          >
            <div class="flex items-center justify-between text-[13px] text-white/80">
              <span class="inline-flex items-center gap-1.5">
                <Bot class="h-4 w-4 text-nanhu-gold-light" />
                A3-Ultra 礼宾状态
              </span>
              <ArrowUpRight class="h-4 w-4 text-white/70 transition group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
            </div>
            <div class="flex items-center gap-2.5 text-[24px] font-semibold leading-tight tracking-tight sm:text-[26px]">
              <span
                class="h-2.5 w-2.5 rounded-full"
                :class="
                  robot?.estop || robot?.active_mode === 'FAULT'
                    ? 'bg-red-400'
                    : robot?.online
                      ? 'bg-emerald-300'
                      : 'bg-amber-300'
                "
              />
              {{ robotStatus }}
            </div>
            <div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-white/80">
              <span class="inline-flex items-center gap-1 tabular-nums">
                <component
                  :is="robot?.charging ? BatteryCharging : Battery"
                  class="h-3.5 w-3.5"
                  :class="batteryPct != null && batteryPct < 20 ? 'text-red-300' : 'text-emerald-200'"
                />
                {{ batteryPct != null ? `${robot?.charging ? '充电中' : '电量'} ${batteryPct.toFixed(0)}%` : '电量未知' }}
              </span>
              <span class="inline-flex items-center gap-1">
                <MapPin class="h-3.5 w-3.5 text-white/75" />
                {{ robotLocation }}
              </span>
            </div>
          </RouterLink>

          <div class="flex flex-col justify-between gap-2 lg:px-6">
            <div class="flex items-center gap-1.5 text-[13px] text-white/80">
              <Clock class="h-4 w-4 text-white/75" />
              平均对话首响时间
            </div>
            <div class="flex items-baseline gap-1.5 text-[26px] font-semibold leading-tight tabular-nums sm:text-[28px]">
              <span>{{ firstResponseText }}</span>
              <span v-if="firstResponseUnit" class="text-sm font-normal text-white/80">{{ firstResponseUnit }}</span>
            </div>
            <div class="text-xs text-white/80 tabular-nums">
              累计接待 {{ kpis?.total_dialogue_turns ?? 0 }} 轮 · OTA 引导 {{ kpis?.ota_triggered_count ?? 0 }} 次
            </div>
          </div>

          <div class="flex flex-col justify-between gap-2 lg:px-6">
            <div class="flex items-center gap-1.5 text-[13px] text-white/80">
              <Navigation class="h-4 w-4 text-white/75" />
              带路与任务履约
            </div>
            <div class="flex items-baseline gap-1 text-[26px] font-semibold leading-tight tabular-nums sm:text-[28px]">
              <span>{{ kpis ? kpis.task_completion_rate.toFixed(1) : '--' }}</span>
              <span v-if="kpis" class="text-sm font-normal text-white/80">%</span>
            </div>
            <div class="text-xs text-white/80 tabular-nums">
              带路成功率 {{ kpis ? `${kpis.nav_success_rate.toFixed(1)}%` : '--' }} · 到位
              {{ kpis?.nav_arrived_count ?? 0 }}/{{ kpis?.nav_total_terminal ?? 0 }}
            </div>
          </div>

          <RouterLink
            to="/lobby"
            class="group flex flex-col justify-between gap-2 transition hover:opacity-95 lg:pl-6"
          >
            <div class="flex items-center justify-between text-[13px] text-white/80">
              <span class="inline-flex items-center gap-1.5">
                <BedDouble class="h-4 w-4 text-nanhu-gold-light" />
                今日客房入住率
              </span>
              <ArrowUpRight class="h-4 w-4 text-white/70 transition group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
            </div>
            <div class="flex items-baseline gap-1 text-[26px] font-semibold leading-tight tabular-nums sm:text-[28px]">
              <span>{{ occupancy ? occupancy.occupancy_rate.toFixed(1) : '--' }}</span>
              <span v-if="occupancy" class="text-sm font-normal text-white/80">%</span>
            </div>
            <div class="text-xs text-white/80 tabular-nums">
              {{ occupancy ? `在住 ${occupancy.occupied}/${occupancy.total} 间` : '等待 PMS 同步' }} · 待补货
              {{ replenishmentAlerts.length }} 项
            </div>
          </RouterLink>
        </div>
      </section>

      <div class="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <section class="nanhu-card flex flex-wrap items-center gap-x-6 gap-y-3 px-4 py-4 sm:px-6 lg:col-span-12" aria-label="今日对话趋势">
          <h2 class="panel-heading">今日对话</h2>
          <template v-if="trend">
            <strong class="text-xl tabular-nums text-nanhu-jade">{{ trend.todayPartial ? '至少 ' : '' }}{{ trend.today }} 轮</strong>
            <div class="text-sm text-nanhu-ink-muted">
              <template v-if="trend.comparable">
                昨日同期 {{ trend.yesterday }} 轮
                <span class="ml-2 font-medium text-nanhu-jade">
                  {{ trend.today === trend.yesterday ? '持平' : `${trend.today > trend.yesterday ? '增加' : '减少'} ${Math.abs(trend.today - trend.yesterday)} 轮` }}
                </span>
              </template>
              <span v-else-if="trend.partial">仅统计最近 500 轮，昨日同期数据不完整</span>
              <span v-else>暂无昨日对话记录可供对比</span>
            </div>
            <figure v-if="!trend.todayPartial && trend.today" class="min-w-[12rem] flex-1 sm:ml-auto sm:max-w-md" aria-label="今日各小时对话轮次">
              <div class="flex h-8 items-end gap-1">
                <div v-for="(count, h) in trend.hours" :key="h" class="flex h-full flex-1 items-end border-b border-nanhu-border"
                  :title="`${h} 时 · ${count} 轮`">
                  <span class="w-full rounded-t-sm bg-nanhu-jade-soft" :style="{ height: count ? `max(2px, ${count / trend.peak * 100}%)` : '0' }" />
                  <span class="sr-only">{{ h }} 时 {{ count }} 轮</span>
                </div>
              </div>
              <figcaption class="mt-1 flex justify-between text-[11px] tabular-nums text-nanhu-ink-muted">
                <span v-for="h in ['00', '06', '12', '18', '24']" :key="h">{{ h }} 时</span>
              </figcaption>
            </figure>
          </template>
          <p v-else class="text-sm text-nanhu-ink-muted">{{ trendStatus === 'loading' ? '正在加载对话记录…' : '对话趋势暂不可用，请刷新重试' }}</p>
        </section>

        <TopDemandsChart class="lg:col-span-6" :items="activeSummary?.top_demands ?? []" />
        <DialogueOtaChart class="lg:col-span-6" :stats="activeSummary?.dialogue_stats" />
        <FirstAudioPanel class="lg:col-span-12" :stats="activeSummary?.dialogue_stats?.first_audio" />
      </div>

      <div class="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <section class="nanhu-card p-5 lg:col-span-8">
          <div class="mb-3 flex items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <Activity class="h-4 w-4 text-nanhu-jade" />
              <h2 class="text-base font-semibold text-nanhu-ink">最近联调与服务动态</h2>
            </div>
            <RouterLink
              to="/dispatch"
              class="inline-flex items-center gap-1 text-xs font-medium text-nanhu-jade hover:underline"
            >
              前往带路调度台
              <ArrowUpRight class="h-3.5 w-3.5" />
            </RouterLink>
          </div>

          <div v-if="mergedEvents.length === 0" class="rounded-xl border border-dashed border-nanhu-border py-10 text-center text-xs text-nanhu-ink-muted">
            暂无实时服务动态，A3-Ultra 调度或对话交互后将自动刷新
          </div>

          <ul v-else class="divide-y divide-nanhu-border">
            <li
              v-for="evt in mergedEvents.slice(0, 6)"
              :key="evt.event_id"
              class="flex flex-wrap items-center justify-between gap-2 py-2.5 text-[13px]"
            >
              <div class="flex min-w-0 items-center gap-2.5">
                <span class="shrink-0 font-mono text-xs text-nanhu-ink-muted tabular-nums">
                  {{ formatTime(evt.timestamp) }}
                </span>
                <span class="shrink-0 rounded-md bg-nanhu-mist px-2 py-0.5 text-[11px] font-medium text-nanhu-jade">
                  {{ formatSourceModule(evt.source_module) }}
                </span>
                <span class="shrink-0 font-medium text-nanhu-ink">
                  {{ formatEventType(evt.event_type) }}
                </span>
                <span class="truncate text-xs text-nanhu-ink-muted">
                  {{ summarizeEvent(evt) }}
                </span>
              </div>
              <span
                v-if="evt.status"
                class="shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium"
                :class="eventStatusClass(evt.status)"
              >
                {{ formatEventStatus(evt.status) }}
              </span>
            </li>
          </ul>
        </section>

        <section class="nanhu-card flex flex-col justify-between p-5 lg:col-span-4">
          <div class="space-y-4">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-2">
                <BedDouble class="h-4 w-4 text-nanhu-jade" />
                <h2 class="text-base font-semibold text-nanhu-ink">PMS 业务与补货摘要</h2>
              </div>
              <span
                class="rounded-full px-2 py-0.5 text-[11px] font-medium"
                :class="
                  pmsSummary?.bridge.online
                    ? 'bg-emerald-50 text-emerald-700'
                    : 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
                "
              >
                {{ pmsSummary?.bridge.online ? '直连在线' : '离线' }}
              </span>
            </div>

            <div class="rounded-xl border border-nanhu-border bg-nanhu-paper/70 p-3.5">
              <div class="flex items-baseline justify-between text-xs text-nanhu-ink-muted">
                <span>今日实时房态（{{ occupancy?.date ?? '--' }}）</span>
                <span class="font-semibold text-nanhu-ink tabular-nums">
                  {{ occupancy ? `${occupancy.occupied} / ${occupancy.total} 间` : '--' }}
                </span>
              </div>
              <div class="mt-2 h-2 w-full overflow-hidden rounded-full bg-nanhu-celadon/60">
                <div
                  class="h-full rounded-full bg-nanhu-jade transition-all duration-500"
                  :style="{ width: `${Math.min(100, Math.max(0, occupancy?.occupancy_rate ?? 0))}%` }"
                />
              </div>
              <div class="mt-2.5 flex items-center justify-between text-xs text-nanhu-ink-muted tabular-nums">
                <span>续住 {{ occupancy?.stayovers ?? 0 }} 间</span>
                <span>今日退房 {{ occupancy?.checked_out ?? 0 }} 间</span>
                <span>VIP 迎宾 {{ pmsSummary?.vip_welcome_count ?? 0 }} 组</span>
              </div>
            </div>

            <div class="space-y-2">
              <div class="flex items-center justify-between text-xs font-medium text-nanhu-ink">
                <span class="inline-flex items-center gap-1.5">
                  <PackageCheck class="h-3.5 w-3.5 text-nanhu-jade" />
                  耗材预测预警
                </span>
                <span class="text-nanhu-ink-muted tabular-nums">共 {{ replenishmentAlerts.length }} 项</span>
              </div>

              <div
                v-if="replenishmentAlerts.length === 0"
                class="flex items-center gap-2 rounded-xl border border-nanhu-border bg-emerald-50/40 px-3 py-2.5 text-xs text-emerald-800"
              >
                <CheckCircle2 class="h-4 w-4 shrink-0 text-emerald-600" />
                未来 3 日客房耗材储备充足，暂无补货预警
              </div>

              <ul v-else class="space-y-1.5">
                <li
                  v-for="item in replenishmentAlerts.slice(0, 3)"
                  :key="item.item"
                  class="flex items-center justify-between rounded-lg border border-nanhu-border px-3 py-2 text-xs"
                >
                  <span class="inline-flex items-center gap-1.5 font-medium text-nanhu-ink">
                    <AlertTriangle
                      class="h-3.5 w-3.5 shrink-0"
                      :class="item.level === 'urgent' ? 'text-nanhu-cinnabar' : 'text-amber-600'"
                    />
                    {{ item.item_label }}
                  </span>
                  <span class="text-nanhu-ink-muted tabular-nums">
                    余 {{ item.stock }}{{ item.unit }} · 建议补 {{ item.suggested }}
                  </span>
                </li>
              </ul>
            </div>
          </div>

          <RouterLink
            to="/lobby"
            class="mt-4 inline-flex w-full items-center justify-center gap-1.5 rounded-xl bg-nanhu-jade px-4 py-2.5 text-xs font-semibold text-white transition hover:bg-nanhu-jade-mid"
          >
            进入房态与前台业务工作台
            <ArrowUpRight class="h-4 w-4" />
          </RouterLink>
        </section>
      </div>
    </div>

    <div
      v-if="toastMsg"
      class="fixed bottom-16 right-4 z-50 rounded-xl border px-4 py-2.5 text-xs font-medium shadow-lg lg:bottom-5"
      :class="
        toastMsg.ok
          ? 'border-nanhu-jade/30 bg-white text-nanhu-jade'
          : 'border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
      "
    >
      {{ toastMsg.text }}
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
