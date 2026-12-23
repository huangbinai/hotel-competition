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
  PackageCheck
} from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import pagoda from '@/assets/nanhu-pagoda.svg'
import DialogueOtaChart from '@/components/DialogueOtaChart.vue'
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
  requestRefresh,
  observeOnly,
  mergedEvents
} = useHotelWorkspace({ eventLimit: 8, onEvent: recordDialogue, onRefresh: refreshTrend })

const trend = computed(() => trendAt(activeSummary.value?.generated_at))

const robot = computed(() => activeSummary.value?.robot)
const kpis = computed(() => activeSummary.value?.kpis)
const pmsSummary = computed(() => activeSummary.value?.pms_summary)
// The bridge can change even when there are no navigation or dialogue events.
const expired = ref(false)
let receivedAt = Date.now()
watch(activeSummary, () => {
  receivedAt = Date.now()
  expired.value = false
})
let refreshTimer: number | undefined
onMounted(() => {
  refreshTimer = window.setInterval(() => {
    expired.value = Date.now() - receivedAt > 35000
    requestRefresh()
  }, 10000)
})
onBeforeUnmount(() => window.clearInterval(refreshTimer))
const occupancy = computed(() => !expired.value && pmsSummary.value?.occupancy_state === 'current' ? pmsSummary.value.occupancy : null)
const sourceLabel = computed(() => {
  const source = pmsSummary.value?.inventory_source
  return source === 'sandbox' ? '沙箱房源' : source === 'connected' ? '已接入房源' : '房源待核实'
})
const stockCurrent = computed(() => !expired.value && pmsSummary.value?.replenishment_state === 'current')
const stale = computed(() => expired.value || pmsSummary.value?.occupancy_state === 'stale' || pmsSummary.value?.replenishment_state === 'stale')
const lastSync = computed(() => {
  const raw = pmsSummary.value?.bridge.last_sync_at
  if (!raw || !Number.isFinite(Date.parse(raw))) return '尚未成功同步'
  return '上次同步 ' + new Date(raw).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
})
const guides = computed(() => activeSummary.value?.guide_stats)
const suggestedCount = computed(() => pmsSummary.value?.replenishment_items?.filter(r => r.suggested > 0).length ?? 0)

const batteryPct = computed(() => {
  const val = robot.value?.online ? robot.value.battery_pct : null
  return typeof val === 'number' && Number.isFinite(val) ? val : null
})

const robotStatus = computed(() => {
  if (!robot.value) return '连接中'
  if (robot.value.estop) return '急停锁定'
  if (!robot.value.online) return '当前离线'
  if (observeOnly.value) return '只读观察'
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

function eventLabel(evt: HubEventItem) {
  if (evt.payload?.reason === 'intent_only') return '位置咨询'
  if (evt.payload?.reason === 'guide_accepted') return '带路已受理'
  if (evt.source_module === 'module_d' && evt.payload?.dispatch_requested === true) {
    return evt.task_id ? '带路申请' : '带路申请未派发'
  }
  return formatEventType(evt.event_type)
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
  <div class="space-y-4 sm:space-y-5">
      <section
        aria-label="核心运行指标"
        class="nanhu-hero-banner relative isolate overflow-hidden rounded-[20px] px-6 py-5 text-white sm:px-8 sm:py-6"
      >
        <img
          :src="pagoda"
          alt=""
          class="pointer-events-none absolute bottom-0 right-2 -z-10 h-[92%] max-w-none select-none opacity-60 sm:right-6"
        />
        <div
          class="pointer-events-none absolute inset-0 -z-10 bg-gradient-to-r from-nanhu-jade-deep/80 via-nanhu-jade-deep/35 to-nanhu-jade-deep/50"
        />

        <div class="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-4 lg:gap-0 lg:divide-x lg:divide-white/15">
          <RouterLink
            to="/dispatch"
            class="group flex flex-col justify-between gap-2.5 transition hover:opacity-95 lg:pr-7"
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
                class="h-2.5 w-2.5 shrink-0 rounded-full"
                :class="
                  robot?.estop || robot?.active_mode === 'FAULT'
                    ? 'bg-red-400'
                    : !robot?.online || observeOnly
                      ? 'bg-amber-300'
                      : 'bg-emerald-300'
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

          <div class="flex flex-col justify-between gap-2.5 lg:px-7">
            <div class="flex items-center gap-1.5 text-[13px] text-white/80">
              <Clock class="h-4 w-4 text-white/75" />
              平均对话首响时间
            </div>
            <div class="flex items-baseline gap-1.5 text-[28px] font-semibold leading-tight tabular-nums sm:text-[30px]">
              <span>{{ firstResponseText }}</span>
              <span v-if="firstResponseUnit" class="text-sm font-normal text-white/80">{{ firstResponseUnit }}</span>
            </div>
            <div class="text-xs text-white/80 tabular-nums">
              累计接待 {{ kpis?.total_dialogue_turns ?? 0 }} 轮 · 评价引导 {{ kpis?.ota_triggered_count ?? 0 }} 次
            </div>
          </div>

          <div class="flex flex-col justify-between gap-2.5 lg:px-7">
            <div class="flex items-center gap-1.5 text-[13px] text-white/80">
              <Navigation class="h-4 w-4 text-white/75" />
              带路与任务履约
            </div>
            <div class="flex items-baseline gap-1 text-[28px] font-semibold leading-tight tabular-nums sm:text-[30px]">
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
            class="group flex flex-col justify-between gap-2.5 transition hover:opacity-95 lg:pl-7"
          >
            <div class="flex items-center justify-between text-[13px] text-white/80">
              <span class="inline-flex items-center gap-1.5">
                <BedDouble class="h-4 w-4 text-nanhu-gold-light" />
                今日客房入住率 · {{ sourceLabel }}
              </span>
              <ArrowUpRight class="h-4 w-4 text-white/70 transition group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
            </div>
            <div class="flex items-baseline gap-1 text-[28px] font-semibold leading-tight tabular-nums sm:text-[30px]">
              <span>{{ occupancy ? occupancy.occupancy_rate.toFixed(1) : '—' }}</span>
              <span v-if="occupancy" class="text-sm font-normal text-white/80">%</span>
            </div>
            <div class="text-xs text-white/80 tabular-nums">
              {{ occupancy ? `在住 ${occupancy.occupied}/${occupancy.total} 间` : '等待房态同步' }} · 建议补货 {{ stockCurrent ? `${suggestedCount} 项` : '—' }}
            </div>
          </RouterLink>
        </div>
      </section>

      <div class="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <TopDemandsChart class="lg:col-span-6" :items="activeSummary?.top_demands ?? []" />
        <DialogueOtaChart class="lg:col-span-6" :stats="activeSummary?.dialogue_stats" />
        <FirstAudioPanel class="lg:col-span-12" :stats="activeSummary?.dialogue_stats?.first_audio" :asr-turns="activeSummary?.dialogue_stats?.asr2llm_by_lang" />
      </div>

      <div class="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <section class="nanhu-card flex flex-col p-5 sm:p-6 lg:col-span-7">
          <div class="mb-3 flex items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
                <Activity class="h-4 w-4" />
              </span>
              <h2 class="panel-heading">大堂服务动态</h2>
            </div>
            <RouterLink to="/dispatch" class="panel-link">
              带路调度
              <ArrowUpRight class="h-3.5 w-3.5" />
            </RouterLink>
          </div>
          <div class="mb-3 flex flex-wrap gap-x-4 gap-y-1 rounded-lg bg-nanhu-paper px-3 py-2.5 text-xs leading-5 text-nanhu-ink-muted">
            <span>累计指定迎宾任务 {{ pmsSummary?.vip_welcome_count ?? '—' }} 笔</span>
            <span v-if="guides">语音带路 · 申请 {{ guides.requested }} / 受理 {{ guides.accepted }} / 到达 {{ guides.arrived }} / 失败或取消 {{ guides.failed }}</span>
          </div>

          <div
            v-if="mergedEvents.length === 0"
            class="flex flex-1 flex-col items-center justify-center rounded-xl border border-dashed border-nanhu-border bg-[#f8faf9] px-4 py-12 text-center"
          >
            <Activity class="h-7 w-7 text-nanhu-jade/45" />
            <p class="mt-2 text-xs font-medium text-nanhu-ink">暂无实时服务动态</p>
            <p class="mt-1 text-[11px] text-nanhu-ink-muted">A3-Ultra 接待或执行带路任务后将自动同步</p>
          </div>

          <ul v-else class="divide-y divide-nanhu-border">
            <li
              v-for="evt in mergedEvents.slice(0, 8)"
              :key="evt.event_id"
              class="flex flex-wrap items-center justify-between gap-2 py-3 text-[13px]"
            >
              <div class="flex min-w-0 items-center gap-2.5">
                <span class="shrink-0 font-mono text-xs text-nanhu-ink-muted tabular-nums">
                  {{ formatTime(evt.timestamp) }}
                </span>
                <span class="shrink-0 rounded-md bg-nanhu-mist px-2 py-0.5 text-[11px] font-medium text-nanhu-jade">
                  {{ formatSourceModule(evt.source_module) }}
                </span>
                <span class="shrink-0 font-medium text-nanhu-ink">
                  {{ eventLabel(evt) }}
                </span>
                <span class="truncate text-xs text-nanhu-ink-muted">
                  {{ summarizeEvent(evt) }}
                </span>
              </div>
              <span
                v-if="evt.status && !(evt.event_type === 'nav_task_event' && evt.source_module === 'module_d')"
                class="shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium"
                :class="eventStatusClass(evt.status)"
              >
                {{ formatEventStatus(evt.status) }}
              </span>
            </li>
          </ul>
        </section>

        <div class="flex flex-col gap-4 lg:col-span-5">
          <section class="nanhu-card p-5 sm:p-6" aria-label="今日对话趋势">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-2">
                <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
                  <MessagesSquare class="h-4 w-4" />
                </span>
                <h2 class="panel-heading">今日接待趋势</h2>
              </div>
              <strong v-if="trend" class="text-lg font-semibold tabular-nums text-nanhu-jade">
                {{ trend.todayPartial ? '至少 ' : '' }}{{ trend.today }} 轮
              </strong>
            </div>

            <template v-if="trend">
              <p class="mt-2 text-xs text-nanhu-ink-muted">
                <template v-if="trend.comparable">
                  昨日同期 {{ trend.yesterday }} 轮
                  <span class="ml-1.5 rounded-full bg-nanhu-mist px-2 py-0.5 font-medium text-nanhu-jade">
                    {{ trend.today === trend.yesterday ? '持平' : `${trend.today > trend.yesterday ? '增加' : '减少'} ${Math.abs(trend.today - trend.yesterday)} 轮` }}
                  </span>
                </template>
                <span v-else-if="trend.partial">仅统计最近 500 轮，昨日同期数据不完整</span>
                <span v-else>暂无昨日对话记录可供对比</span>
              </p>

              <figure v-if="!trend.todayPartial && trend.today" class="mt-4" aria-label="今日各小时对话轮次">
                <div class="flex h-16 items-end gap-1 rounded-xl bg-[#f8faf9] px-2 pt-3 pb-1">
                  <div
                    v-for="(count, h) in trend.hours"
                    :key="h"
                    class="flex h-full flex-1 items-end border-b border-nanhu-border"
                    :title="`${h} 时 · ${count} 轮`"
                  >
                    <span
                      class="w-full rounded-t-sm bg-nanhu-jade/80 transition-all"
                      :style="{ height: count ? `max(3px, ${count / trend.peak * 100}%)` : '0' }"
                    />
                    <span class="sr-only">{{ h }} 时 {{ count }} 轮</span>
                  </div>
                </div>
                <figcaption class="mt-1.5 flex justify-between px-1 text-[11px] tabular-nums text-nanhu-ink-muted">
                  <span v-for="h in ['00', '06', '12', '18', '24']" :key="h">{{ h }} 时</span>
                </figcaption>
              </figure>
            </template>
            <p v-else class="mt-3 text-xs text-nanhu-ink-muted">
              {{ trendStatus === 'loading' ? '正在加载对话记录…' : '对话趋势暂不可用，请刷新重试' }}
            </p>
          </section>

          <section class="nanhu-card flex flex-1 flex-col justify-between p-5 sm:p-6">
            <div class="space-y-4">
              <div class="flex items-center justify-between gap-2">
                <div class="flex items-center gap-2">
                  <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
                    <BedDouble class="h-4 w-4" />
                  </span>
                  <h2 class="panel-heading">客房与耗材摘要</h2>
                </div>
                <span
                  class="rounded-full px-2 py-0.5 text-[11px] font-medium"
                  :class="
                    !expired && pmsSummary?.bridge.online
                      ? 'bg-emerald-50 text-emerald-700'
                      : 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
                  "
                >
                  {{ !expired && pmsSummary?.bridge.online ? '已连接' : '离线' }}
                </span>
              </div>

              <p class="text-xs leading-5" :class="stale ? 'text-amber-800' : 'text-nanhu-ink-muted'">
                {{ sourceLabel }} · {{ lastSync }}{{ stale ? ' · 缓存已过期，等待更新' : '' }}
              </p>
              <div class="rounded-xl border border-nanhu-border bg-[#f8faf9] p-3.5">
                <div class="flex items-baseline justify-between text-xs text-nanhu-ink-muted">
                  <span>今日房态（{{ occupancy?.date ?? '待同步' }}）</span>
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
                  <span>续住 {{ occupancy?.stayovers ?? '—' }} 间</span>
                  <span>退房 {{ occupancy?.checked_out ?? '—' }} 间</span>
                </div>
              </div>

              <div class="space-y-2">
                <div class="flex items-center justify-between text-xs font-medium text-nanhu-ink">
                  <span class="inline-flex items-center gap-1.5">
                    <PackageCheck class="h-3.5 w-3.5 text-nanhu-jade" />
                    未来 3 日耗材预警
                  </span>
                  <span class="text-nanhu-ink-muted tabular-nums">{{ stockCurrent ? `预警 ${replenishmentAlerts.length} 项 · 建议补货 ${suggestedCount} 项` : '—' }}</span>
                </div>

                <div
                  v-if="!stockCurrent"
                  class="rounded-xl border border-dashed border-nanhu-border bg-nanhu-paper px-3 py-3 text-xs text-nanhu-ink-muted"
                >
                  {{ expired || pmsSummary?.replenishment_state === 'stale' ? '耗材预测已过期，等待重新同步。' : '暂无完整耗材数据，等待 PMS 同步。' }}
                </div>
                <div
                  v-else-if="replenishmentAlerts.length === 0"
                  class="flex items-center gap-2 rounded-xl border border-emerald-200/70 bg-emerald-50/50 px-3 py-2.5 text-xs text-emerald-800"
                >
                  <CheckCircle2 class="h-4 w-4 shrink-0 text-emerald-600" />
                  未来 3 日暂无耗材预警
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
                      余 {{ item.stock }}{{ item.unit }} · {{ item.suggested > 0 ? `建议补 ${item.suggested}${item.unit}` : '关注库存' }}
                    </span>
                  </li>
                </ul>
              </div>
            </div>

            <RouterLink
              to="/lobby"
              class="mt-4 inline-flex w-full items-center justify-center gap-1.5 rounded-xl bg-nanhu-jade px-4 py-2.5 text-xs font-semibold text-white transition hover:bg-nanhu-jade-mid"
            >
              进入房态与业务工作台
              <ArrowUpRight class="h-4 w-4" />
            </RouterLink>
          </section>
        </div>
      </div>
    </div>
</template>
