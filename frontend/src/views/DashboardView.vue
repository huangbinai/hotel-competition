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
  MessagesSquare,
  Navigation,
  PackageCheck,
  QrCode
} from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import ctripQr from '@/assets/ctrip-hotel.png'
import pagoda from '@/assets/nanhu-pagoda.svg'
import DialogueOtaChart from '@/components/DialogueOtaChart.vue'
import FirstAudioPanel from '@/components/FirstAudioPanel.vue'
import TopDemandsChart from '@/components/TopDemandsChart.vue'
import { useBotState } from '@/composables/useBotState'
import { formatHumanEvent, formatRobotMode, toPct, type HumanEventView } from '@/data/hotelCatalog'

const {
  health,
  snapshot,
  summary,
  robotTelemetry,
  batteryPct,
  activeTask,
  motionPaused,
  motionKnown,
  motionPending,
  estopActive,
  actionStopUnconfirmed,
  robotOnline,
  refreshAll
} = useBotState()

const showAllEvents = ref(false)

const robot = computed(() => summary.value?.robot)
const kpis = computed(() => summary.value?.kpis)
const dialogueStats = computed(() => summary.value?.dialogue_stats)
const topDemands = computed(() => summary.value?.top_demands ?? [])
const pmsSummary = computed(() => summary.value?.pms_summary)

const charging = computed(() => Boolean(robotTelemetry.value.charging ?? robot.value?.charging))
const floor = computed(() => String(robotTelemetry.value.pose?.floor || '楼层未确认'))

const robotStatusText = computed(() => {
  if (!health.value && !summary.value) return '连接中'
  if (estopActive.value) return '安全急停'
  if (actionStopUnconfirmed.value) return '动作停止未确认'
  if (!robotOnline.value) return '暂未连接'
  if (['GUEST_STOPPING', 'STOP_UNCONFIRMED'].includes(activeTask.value?.phase || '')) return formatRobotMode(activeTask.value?.phase)
  if (snapshot.privacy_stop_unconfirmed) return formatRobotMode('STOP_UNCONFIRMED')
  if (motionPaused.value) return '移动已暂停'
  if (!motionKnown.value) return '正在核实机器人状态'
  if (snapshot.privacy_session_id) return formatRobotMode('CHECKIN_PRIVACY')
  const task = activeTask.value
  if (task?.kind === 'nav') {
    if (task.phase === 'WAITING_GUEST' && task.paused_returning) return '返航暂停 · 等待客人'
    return formatRobotMode(task.phase || 'NAVIGATING')
  }
  if (motionPending.value) return '正在核实移动请求'
  if (activeTask.value?.kind === 'program') return '盛典演出中'
  if (activeTask.value?.kind === 'checkin') return '入住陪护中'
  return formatRobotMode(robot.value?.active_mode ?? robotTelemetry.value.active_mode ?? robotTelemetry.value.mode)
})

const firstResponseText = computed(() => {
  const ms = kpis.value?.avg_response_ms
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) return '—'
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)}`
  return `${Math.round(ms)}`
})

const firstResponseUnit = computed(() => {
  const ms = kpis.value?.avg_response_ms
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) return ''
  return ms >= 1000 ? 's' : 'ms'
})

const occupancy = computed(() => pmsSummary.value?.occupancy ?? null)
const occupancyPctValue = computed(() => {
  const rate = occupancy.value?.occupancy_rate
  if (typeof rate !== 'number' || !Number.isFinite(rate)) return 0
  return rate <= 1 ? rate * 100 : rate
})
const replenishmentAlerts = computed(() => pmsSummary.value?.replenishment_alerts ?? [])
const shortageCount = computed(() => pmsSummary.value?.shortage_items ?? 0)
const coreCounts = computed(() => pmsSummary.value?.core_status_counts ?? null)
const pmsExceptions = computed(() => pmsSummary.value?.exceptions ?? null)
const overdueCount = computed(() => pmsExceptions.value?.overdue_checkout_count ?? 0)
const rushCount = computed(() => pmsExceptions.value?.rush_room_count ?? 0)

const hourlyTrend = computed(() => {
  const raw = dialogueStats.value?.hourly_today
  if (!Array.isArray(raw) || raw.length === 0) return null
  const hours = Array.from({ length: 24 }, (_, idx) => Number(raw[idx] ?? 0))
  const peak = Math.max(1, ...hours)
  const today = dialogueStats.value?.today_total ?? hours.reduce((a, b) => a + b, 0)
  const yesterday = dialogueStats.value?.yesterday_total ?? 0
  return { hours, peak, today, yesterday }
})

const allHumanEvents = computed<HumanEventView[]>(() => {
  const rawList = summary.value?.recent_events ?? (snapshot.recent_events as Array<Record<string, unknown>> | undefined) ?? []
  const items: HumanEventView[] = []
  for (const ev of rawList) {
    const formatted = formatHumanEvent(ev)
    if (formatted) items.push(formatted)
    if (items.length >= 16) break
  }
  return items
})

const visibleEvents = computed(() => (showAllEvents.value ? allHumanEvents.value : allHumanEvents.value.slice(0, 6)))

onMounted(() => {
  void refreshAll(true)
})
</script>

<template>
  <div class="space-y-3.5">
    <!-- Compact V1 Executive 4-Column Jade Hero Banner -->
    <section
      aria-label="核心运行指标"
      class="nanhu-hero-banner relative isolate overflow-hidden rounded-[18px] px-5 py-4 text-white sm:px-7"
    >
      <img
        :src="pagoda"
        alt=""
        class="pointer-events-none absolute bottom-0 right-2 -z-10 h-[92%] max-w-none select-none opacity-60 sm:right-6"
      />
      <div
        class="pointer-events-none absolute inset-0 -z-10 bg-gradient-to-r from-nanhu-jade-deep/80 via-nanhu-jade-deep/35 to-nanhu-jade-deep/50"
      />

      <div class="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4 lg:gap-0 lg:divide-x lg:divide-white/15">
        <RouterLink
          to="/dispatch"
          class="group flex flex-col justify-between gap-1.5 transition hover:opacity-95 lg:pr-6"
        >
          <div class="flex items-center justify-between text-xs text-white/80">
            <span class="inline-flex items-center gap-1.5">
              <Bot class="h-3.5 w-3.5 text-nanhu-gold-light" />
              A3-Ultra 礼宾状态
            </span>
            <ArrowUpRight class="h-3.5 w-3.5 text-white/70 transition group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
          </div>
          <div class="flex items-center gap-2 text-[22px] font-semibold leading-tight tracking-tight sm:text-[24px]">
            <span
              class="h-2.5 w-2.5 shrink-0 rounded-full"
              :class="
                estopActive || actionStopUnconfirmed || snapshot.privacy_stop_unconfirmed
                  ? 'bg-red-400'
                  : !robotOnline || motionPaused || snapshot.privacy_session_id
                    ? 'bg-amber-300'
                    : 'bg-emerald-300'
              "
            />
            {{ robotStatusText }}
          </div>
          <div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-white/80">
            <span class="inline-flex items-center gap-1 tabular-nums">
              <component
                :is="charging ? BatteryCharging : Battery"
                class="h-3.5 w-3.5"
                :class="batteryPct !== null && batteryPct < 20 ? 'text-red-300' : 'text-emerald-200'"
              />
              {{ batteryPct !== null ? `${charging ? '充电中' : '电量'} ${batteryPct}%` : '电量待报' }}
            </span>
            <span class="inline-flex items-center gap-1">
              <MapPin class="h-3.5 w-3.5 text-white/75" />
              {{ floor }}
            </span>
          </div>
        </RouterLink>

        <div class="flex flex-col justify-between gap-1.5 lg:px-6">
          <div class="flex items-center gap-1.5 text-xs text-white/80">
            <Clock class="h-3.5 w-3.5 text-white/75" />
            平均对话首响时间
          </div>
          <div class="flex items-baseline gap-1.5 text-[25px] font-semibold leading-tight tabular-nums sm:text-[27px]">
            <span>{{ firstResponseText }}</span>
            <span v-if="firstResponseUnit" class="text-sm font-normal text-white/80">{{ firstResponseUnit }}</span>
          </div>
          <div class="text-xs text-white/80 tabular-nums">
            累计接待 {{ kpis?.total_dialogue_turns ?? 0 }} 轮 · 评价引导 {{ kpis?.ota_triggered_count ?? 0 }} 次
          </div>
        </div>

        <RouterLink
          to="/dispatch"
          class="group flex flex-col justify-between gap-1.5 transition hover:opacity-95 lg:px-6"
        >
          <div class="flex items-center justify-between text-xs text-white/80">
            <span class="inline-flex items-center gap-1.5">
              <Navigation class="h-3.5 w-3.5 text-white/75" />
              带路与任务履约
            </span>
            <ArrowUpRight class="h-3.5 w-3.5 text-white/70 transition group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
          </div>
          <div class="flex items-baseline gap-1 text-[25px] font-semibold leading-tight tabular-nums sm:text-[27px]">
            <span>{{ kpis ? toPct(kpis.task_completion_rate, 1) : '—' }}</span>
            <span v-if="kpis" class="text-sm font-normal text-white/80">%</span>
          </div>
          <div class="text-xs text-white/80 tabular-nums">
            带路成功率 {{ kpis ? `${toPct(kpis.nav_success_rate, 1)}%` : '—' }} · 到位
            {{ kpis?.nav_arrived_count ?? 0 }}/{{ kpis?.nav_total_terminal ?? 0 }}
          </div>
        </RouterLink>

        <RouterLink
          to="/pms"
          class="group flex flex-col justify-between gap-1.5 transition hover:opacity-95 lg:pl-6"
        >
          <div class="flex items-center justify-between text-xs text-white/80">
            <span class="inline-flex items-center gap-1.5">
              <BedDouble class="h-3.5 w-3.5 text-nanhu-gold-light" />
              今日客房入住率<span v-if="pmsSummary?.source_label"> · {{ pmsSummary.source_label }}</span>
            </span>
            <ArrowUpRight class="h-3.5 w-3.5 text-white/70 transition group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
          </div>
          <div class="flex items-baseline gap-1 text-[25px] font-semibold leading-tight tabular-nums sm:text-[27px]">
            <span>{{ occupancy ? occupancyPctValue.toFixed(1) : '—' }}</span>
            <span v-if="occupancy" class="text-sm font-normal text-white/80">%</span>
          </div>
          <div class="text-xs text-white/80 tabular-nums">
            {{ occupancy ? `在住 ${occupancy.occupied}/${occupancy.total} 间` : '等待房态同步' }} · 建议补货 {{ shortageCount }} 项
          </div>
        </RouterLink>
      </div>
    </section>

    <!-- Row 2: Compact ECharts Analytics + Sleek Single-Bar FirstAudioPanel -->
    <div class="grid grid-cols-1 gap-3.5 lg:grid-cols-12">
      <TopDemandsChart class="lg:col-span-6" :items="topDemands" />
      <DialogueOtaChart class="lg:col-span-6" :stats="dialogueStats" />
      <FirstAudioPanel class="lg:col-span-12" :stats="dialogueStats?.first_audio" />
    </div>

    <!-- Row 3: Matched-Height Human Service Feed + Compact Trend / PMS / QR Column -->
    <div class="grid grid-cols-1 gap-3.5 lg:grid-cols-12">
      <section class="nanhu-card flex flex-col p-4 sm:p-5 lg:col-span-7">
        <div class="mb-2.5 flex items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
              <Activity class="h-3.5 w-3.5" />
            </span>
            <h2 class="panel-heading">大堂服务动态</h2>
          </div>
          <div class="flex items-center gap-3">
            <button
              v-if="allHumanEvents.length > 6"
              type="button"
              class="text-xs font-medium text-nanhu-ink-muted transition hover:text-nanhu-jade"
              @click="showAllEvents = !showAllEvents"
            >
              {{ showAllEvents ? '收起' : `查看全部 (${allHumanEvents.length})` }}
            </button>
            <RouterLink to="/dispatch" class="panel-link">
              带路调度
              <ArrowUpRight class="h-3.5 w-3.5" />
            </RouterLink>
          </div>
        </div>

        <div class="mb-2 flex flex-wrap gap-x-4 gap-y-1 rounded-lg bg-nanhu-paper px-3 py-1.5 text-xs text-nanhu-ink-muted">
          <span>累计四语宾客接待 {{ kpis?.total_dialogue_turns ?? 0 }} 轮</span>
          <span>大堂带路到位 {{ kpis?.nav_arrived_count ?? 0 }} 次</span>
          <span>评价引导 {{ kpis?.ota_triggered_count ?? 0 }} 次</span>
        </div>

        <div
          v-if="!visibleEvents.length"
          class="flex flex-1 flex-col items-center justify-center rounded-xl border border-dashed border-nanhu-border bg-[#f8faf9] px-4 py-8 text-center"
        >
          <Activity class="h-6 w-6 text-nanhu-jade/45" />
          <p class="mt-1.5 text-xs font-medium text-nanhu-ink">暂无实时服务动态</p>
        </div>

        <ul v-else class="divide-y divide-nanhu-border">
          <li
            v-for="evt in visibleEvents"
            :key="evt.id"
            class="flex flex-wrap items-center justify-between gap-2 py-2 text-[13px]"
          >
            <div class="flex min-w-0 flex-wrap items-center gap-2">
              <span class="shrink-0 font-mono text-xs tabular-nums text-nanhu-ink-muted">
                {{ evt.time }}
              </span>
              <span class="shrink-0 rounded-md bg-nanhu-mist px-1.5 py-0.5 text-[11px] font-medium text-nanhu-jade">
                {{ evt.moduleLabel }}
              </span>
              <span class="shrink-0 font-medium text-nanhu-ink">
                {{ evt.title }}
              </span>
              <span v-if="evt.summary" class="truncate text-xs text-nanhu-ink-muted">
                · {{ evt.summary }}
              </span>
            </div>
            <span
              v-if="evt.statusLabel"
              class="shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium"
              :class="evt.statusClass"
            >
              {{ evt.statusLabel }}
            </span>
          </li>
        </ul>
      </section>

      <div class="flex flex-col gap-3.5 lg:col-span-5">
        <!-- Compact 24h Trend + PMS & Consumables Unified Right Stack -->
        <section class="nanhu-card p-4" aria-label="今日 24 小时对话趋势">
          <div class="flex items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
                <MessagesSquare class="h-3.5 w-3.5" />
              </span>
              <h2 class="text-sm font-semibold text-nanhu-ink">今日 24 小时接待趋势</h2>
            </div>
            <div v-if="hourlyTrend" class="flex items-center gap-2 text-xs tabular-nums">
              <span v-if="hourlyTrend.yesterday > 0" class="text-nanhu-ink-muted">昨日 {{ hourlyTrend.yesterday }} 轮</span>
              <strong class="text-sm font-semibold text-nanhu-jade">今日 {{ hourlyTrend.today }} 轮</strong>
            </div>
          </div>

          <figure v-if="hourlyTrend" class="mt-2.5" aria-label="今日各小时对话轮次">
            <div class="flex h-12 items-end gap-1 rounded-xl bg-[#f8faf9] px-2 pb-1 pt-2">
              <div
                v-for="(count, h) in hourlyTrend.hours"
                :key="h"
                class="flex h-full flex-1 items-end border-b border-nanhu-border"
                :title="`${String(h).padStart(2, '0')} 时 · ${count} 轮`"
              >
                <span
                  class="w-full rounded-t-sm bg-nanhu-jade/80 transition-all"
                  :style="{ height: count ? `max(3px, ${(count / hourlyTrend.peak) * 100}%)` : '0' }"
                />
                <span class="sr-only">{{ h }} 时 {{ count }} 轮</span>
              </div>
            </div>
            <figcaption class="mt-1 flex justify-between px-1 text-[10px] tabular-nums text-nanhu-ink-muted">
              <span v-for="h in ['00', '06', '12', '18', '24']" :key="h">{{ h }}时</span>
            </figcaption>
          </figure>
        </section>

        <!-- Compact PMS & Consumables + Brand QR Footer -->
        <section class="nanhu-card flex flex-1 flex-col justify-between p-4">
          <div class="space-y-2.5">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-2">
                <span class="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
                  <BedDouble class="h-3.5 w-3.5" />
                </span>
                <h2 class="text-sm font-semibold text-nanhu-ink">房态与未来 {{ pmsSummary?.horizon_days ?? 3 }} 日耗材预警</h2>
              </div>
              <RouterLink to="/pms" class="panel-link">
                房态工作台
                <ArrowUpRight class="h-3.5 w-3.5" />
              </RouterLink>
            </div>

            <div class="rounded-xl border border-nanhu-border bg-[#f8faf9] px-3 py-2">
              <div class="flex items-center justify-between text-xs tabular-nums text-nanhu-ink-muted">
                <span>在住 {{ occupancy ? `${occupancy.occupied}/${occupancy.total} 间` : '—' }} · 待洁 {{ occupancy?.dirty ?? '—' }} 间</span>
                <span class="font-semibold text-nanhu-jade">{{ occupancy ? `${occupancyPctValue.toFixed(1)}%` : '—' }}</span>
              </div>
              <div class="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-nanhu-celadon/60">
                <div
                  class="h-full rounded-full bg-nanhu-jade transition-all duration-500"
                  :style="{ width: `${Math.min(100, Math.max(0, occupancyPctValue))}%` }"
                />
              </div>
              <div v-if="coreCounts" class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] tabular-nums text-nanhu-ink-muted" data-testid="dashboard-core-status">
                <span>空净 <b class="text-nanhu-ink">{{ coreCounts.vacant_clean }}</b></span>
                <span>在住 <b class="text-nanhu-ink">{{ coreCounts.occupied }}</b></span>
                <span>预抵 <b class="text-nanhu-ink">{{ coreCounts.expected_arrival }}</b></span>
                <span>预离 <b class="text-nanhu-ink">{{ coreCounts.expected_departure }}</b></span>
              </div>
            </div>

            <div v-if="overdueCount > 0 || rushCount > 0" class="flex flex-wrap items-center gap-1.5" data-testid="dashboard-pms-exceptions">
              <RouterLink
                v-if="overdueCount > 0"
                to="/pms"
                class="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-rose-50 px-2 py-1 text-[11px] font-medium text-rose-800 hover:bg-rose-100"
              >
                <AlertTriangle class="h-3 w-3 shrink-0 text-nanhu-cinnabar" />
                超时未退 {{ overdueCount }} 间
              </RouterLink>
              <RouterLink
                v-if="rushCount > 0"
                to="/pms"
                class="inline-flex items-center gap-1 rounded-lg border border-amber-200 bg-amber-50 px-2 py-1 text-[11px] font-medium text-amber-800 hover:bg-amber-100"
              >
                <AlertTriangle class="h-3 w-3 shrink-0 text-amber-600" />
                抢房风险 {{ rushCount }} 间
              </RouterLink>
            </div>

            <RouterLink v-if="pmsSummary?.overdue_purchases" to="/pms?tab=forecast" class="block rounded-lg bg-nanhu-cinnabar-wash px-3 py-1.5 text-xs text-nanhu-cinnabar">
              {{ pmsSummary.overdue_purchases }} 单采购逾期，请核对到货或改期
            </RouterLink>
            <div v-if="!replenishmentAlerts.length" class="flex items-center gap-2 rounded-lg bg-emerald-50/70 px-3 py-1.5 text-xs text-emerald-800">
              <CheckCircle2 class="h-3.5 w-3.5 shrink-0 text-emerald-600" />
              未来 {{ pmsSummary?.horizon_days ?? 3 }} 日暂无新增补货需求
            </div>
            <div v-else class="flex flex-wrap gap-1.5">
              <RouterLink
                v-for="item in replenishmentAlerts.slice(0, 3)"
                :key="item.item"
                :to="{ path: '/pms', query: { tab: 'forecast', item: item.item } }"
                class="inline-flex items-center gap-1 rounded-lg border border-nanhu-border bg-white px-2 py-1 text-[11px] tabular-nums hover:border-nanhu-jade"
              >
                <AlertTriangle
                  class="h-3 w-3 shrink-0"
                  :class="item.level === 'urgent' ? 'text-nanhu-cinnabar' : 'text-amber-600'"
                />
                <span class="font-medium text-nanhu-ink">{{ item.label_zh }}</span>
                <strong v-if="item.advance_qty" class="text-amber-800">提前 {{ item.advance_qty }} · 另购 {{ item.after_advance_qty }}{{ item.unit }}</strong>
                <strong v-else class="text-nanhu-cinnabar">+{{ item.suggested }}{{ item.unit }}</strong>
                <span v-if="item.incoming_qty && !item.advance_qty" class="text-nanhu-ink-muted">已计在途 {{ item.incoming_qty }}</span>
              </RouterLink>
              <RouterLink v-if="shortageCount > 3" to="/pms?tab=forecast" class="inline-flex items-center gap-1 rounded-lg bg-nanhu-paper px-2 py-1 text-[11px] text-nanhu-ink-muted">
                <PackageCheck class="h-3 w-3 text-nanhu-jade" />
                共 {{ shortageCount }} 项
              </RouterLink>
            </div>
          </div>

          <div class="mt-3 flex items-center justify-between gap-3 border-t border-nanhu-border pt-2.5">
            <div class="min-w-0">
              <div class="flex items-baseline gap-2">
                <p class="font-brush text-[20px] leading-none tracking-[0.12em] text-nanhu-jade-deep">烟雨南湖</p>
                <p class="truncate font-serif text-[11px] font-semibold tracking-[0.12em] text-nanhu-gold-dark">
                  嘉兴南湖雷迪森酒店
                </p>
              </div>
              <p class="mt-1 inline-flex items-center gap-1 text-[11px] text-nanhu-ink-muted">
                <QrCode class="h-3 w-3 text-nanhu-jade" />
                携程入住点评与酒店详情引导码
              </p>
            </div>
            <img
              :src="ctripQr"
              alt="嘉兴南湖雷迪森酒店评价引导二维码"
              class="h-12 w-12 shrink-0 rounded-lg border border-nanhu-border bg-white p-0.5 shadow-xs"
            />
          </div>
        </section>
      </div>
    </div>
  </div>
</template>
