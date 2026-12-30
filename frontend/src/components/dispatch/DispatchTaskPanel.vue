<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  AlertTriangle, BatteryMedium, CircleStop, Home, MapPin, Navigation, PauseCircle, PlayCircle, Route,
  PlugZap, RefreshCw, ShieldAlert, ShieldCheck, XCircle
} from 'lucide-vue-next'
import { useBotState } from '@/composables/useBotState'
import DispatchAlerts from './DispatchAlerts.vue'
import RouteProgress from './RouteProgress.vue'
import { formatPoiName, formatRobotMode } from '@/data/hotelCatalog'
import type { DispatchControl } from '@/composables/useDispatchControl'
import type { DiningVenue, MapWorkspace, PoiItem, WaypointReceipt } from '@/services/api'

const props = defineProps<{ control: DispatchControl; dining: DiningVenue[]; pois: PoiItem[]; catalogNotice: string; workspace?: MapWorkspace | null }>()
const {
  activeTask, motionBlock, motionKnown, motionPaused, motionSafety, motionPending, estopActive, robotOnline,
  robotTelemetry, snapshot, batteryPct, canReleaseLock, sendingBrake, confirmingStop, stopUnconfirmed, refreshNavigation
} = useBotState()

const nav = computed(() => props.control)
const dispatchReady = computed(() => nav.value.canDispatch && !props.catalogNotice)
const outcomes: Record<string, string> = {
  pending: '待执行', awaiting: '待回执', running: '执行中', completed: '已完成',
  shown: '已显示', deferred: '优先提示占用', disabled: '未启用', skipped: '已跳过',
  clearance_blocked: '净空不足，已跳过', clearance_unknown: '净空未知，已跳过',
  interrupted: '已中断', failed: '执行失败', timeout: '回执超时', unconfirmed: '待确认'
}
const arrival = computed(() => {
  if (!motionKnown.value) return null
  const last = snapshot.last_waypoint_arrival as WaypointReceipt | null
  const task = activeTask.value
  const receipt = task ? task.kind === 'nav' && task.arrival_task : last
  if (!receipt) return null
  const wp = !task && receipt.map_id === props.workspace?.map_id &&
    props.workspace?.waypoints.find(item => item.id === receipt.waypoint_id)
  if (!task && !wp) return null
  const time = wp && receipt.observed_at ? new Date(receipt.observed_at) : null
  return {
    label: wp ? `最近到点 · ${wp.name}` : '到点空间任务',
    time: time && Number.isFinite(time.getTime()) ? time.toLocaleTimeString('zh-CN', { hour12: false }) : '',
    channels: [['语音', receipt.speech], ['表情', receipt.expression], ['动作', receipt.gesture]].map(([label, result]) => ({
      label, text: outcomes[result] || '待核实', warn: !['shown', 'completed', 'disabled', 'pending', 'running'].includes(result)
    }))
  }
})
const phase = computed(() => nav.value.navPhase)
const isRoute = computed(() => activeTask.value?.kind === 'nav')
const venue = computed(() => props.dining.find(v => v.key === nav.value.activeDestinationId))
const guestFloor = computed(() => nav.value.returning ? 1 : activeTask.value?.dining_floor || venue.value?.floor)
const guestName = computed(() => {
  if (nav.value.returning) return formatPoiName('welcome_origin')
  if (activeTask.value?.custom_label) return String(activeTask.value.custom_label)
  return activeTask.value?.dining_name || venue.value?.name ||
    (nav.value.activePoiId ? formatPoiName(nav.value.activePoiId) : '目的地待核实')
})
const stopName = computed(() => {
  if (nav.value.returning) return formatPoiName('welcome_origin')
  if (activeTask.value?.custom_label) {
    const x = activeTask.value.target_x
    const y = activeTask.value.target_y
    return typeof x === 'number' && typeof y === 'number' ? `(${x.toFixed(2)}, ${y.toFixed(2)})` : String(activeTask.value.custom_label)
  }
  const poi = props.pois.find(p => p.poi_id === nav.value.activePoiId)
  const stop = activeTask.value?.target_poi || poi?.colocated_with || (venue.value ? 'elevator' : nav.value.activePoiId)
  if (stop === 'hecheng') return '禾城会客厅走廊入口'
  return stop ? formatPoiName(stop) : '停靠点待核实'
})
const critical = computed(() => stopUnconfirmed.value || estopActive.value)
const tone = computed(() => {
  if (critical.value) return 'danger'
  if (motionBlock.value || nav.value.mapBlock || nav.value.waitingGuest || phase.value === 'RETURN_PAUSED' ||
      (!activeTask.value && props.catalogNotice)) return 'warning'
  return activeTask.value ? 'active' : 'ready'
})
const heading = computed(() => {
  if (nav.value.stopPending) return formatRobotMode(phase.value)
  if (confirmingStop.value) return '正在确认停车'
  if (estopActive.value) return '安全急停锁定'
  if (snapshot.privacy_stop_unconfirmed) return '核验期间停车未确认'
  if (snapshot.privacy_session_id) return '入住隐私静候'
  if (motionPaused.value) return '全局暂停移动'
  if (!robotOnline.value || !motionKnown.value) return '状态待核实'
  if (isRoute.value) return nav.value.guideControl ? formatRobotMode(phase.value) : '带路状态待核实'
  if (activeTask.value?.kind === 'checkin') return '入住伴随中'
  if (activeTask.value?.kind === 'program') return '节目执行中'
  if (activeTask.value) return '其他任务执行中'
  if (motionPending.value) return '正在处理请求'
  if (motionSafety.value?.code === 'LOW_BATTERY') return '电量不足'
  if (robotTelemetry.value.charging === true) return '正在充电'
  return nav.value.canDispatch ? '大堂待命' : '暂不可派发'
})
const exception = computed(() => {
  if (phase.value === 'STOP_UNCONFIRMED') return `停车尚未确认，请立即现场核实，必要时使用硬件急停。${activeTask.value?.ending_route ? '重试停稳后将原地结束。' : '看板重试停稳后将由工作人员接管。'}`
  if (confirmingStop.value) return '尚未收到停稳确认，请保持距离。若机器人仍在移动，请立即现场核实，必要时使用硬件急停。'
  if (estopActive.value) return '请现场确认停稳，排除风险后再解除急停。解除后不会自动恢复带路。'
  if (snapshot.privacy_stop_unconfirmed) return '请保持距离，立即请现场工作人员确认停稳，必要时使用硬件急停。解除全局暂停不会解除隐私锁。'
  if (motionPaused.value) return '全局暂停已拦截运动，解除后不会自动恢复带路。'
  if (!motionKnown.value) return `${robotOnline.value ? '状态待核实' : '机器人连接待核实'}，已暂停派发与续带。请现场核实，必要时使用硬件急停。`
  if (motionSafety.value?.code === 'LOW_BATTERY' && batteryPct.value !== null &&
      Number.isFinite(motionSafety.value.battery_threshold_pct)) {
    return `最低电量 ${batteryPct.value}%，低于 ${motionSafety.value.battery_threshold_pct}% 的运动门槛。请联系现场人员补能。`
  }
  if (motionBlock.value && !motionPending.value) return motionBlock.value
  return ''
})
const reading = ref(false)
async function verify() {
  if (reading.value) return
  reading.value = true
  try {
    await refreshNavigation()
  } finally {
    reading.value = false
  }
}
const floor = computed(() => String(robotTelemetry.value.pose?.floor || '').trim().toUpperCase())
const indicators = computed(() => {
  const tel = robotTelemetry.value
  const known = motionKnown.value && tel.ok !== false
  const low = motionSafety.value?.code === 'LOW_BATTERY'
  return [
    { title: '电量', icon: BatteryMedium, bad: low,
      value: known && batteryPct.value !== null && batteryPct.value >= 0 && batteryPct.value <= 100 ? `${batteryPct.value}%` : '待核实' },
    { title: '急停', icon: CircleStop, bad: estopActive.value,
      value: estopActive.value ? '已触发' : known && tel.estop === false ? '正常' : '待核实' },
    { title: '充电', icon: PlugZap, bad: tel.charging === true,
      value: known && typeof tel.charging === 'boolean' ? tel.charging ? '充电中' : '未充电' : '待核实' },
    { title: '定位', icon: MapPin, bad: tel.localization_ok === false || floor.value !== '1F',
      value: !known ? '待核实' : tel.localization_ok === false ? '未就绪' :
        !floor.value ? '楼层未确认' : tel.localization_ok ? `${floor.value}` : '待核实' }
  ]
})
const expanded = computed(() => Boolean(isRoute.value || exception.value || nav.value.waitingGuest || snapshot.dashboard_motion_pending || activeTask.value || props.catalogNotice))
</script>

<template>
  <section id="dispatch-task" tabindex="-1" class="nanhu-card min-w-0 overflow-hidden" aria-label="实时任务与安全" data-testid="task-panel">
    <div :data-tone="tone" data-testid="task-status">
    <!-- Compact single-row status strip -->
    <div class="task-bar flex flex-wrap items-center justify-between gap-x-3 gap-y-2 px-4 py-2.5" :data-tone="tone">
      <div class="flex flex-wrap items-center gap-2.5">
        <div class="flex items-center gap-2" role="status">
          <span class="status-dot"></span>
          <strong class="text-sm font-semibold">{{ heading }}</strong>
        </div>
        <span class="inline-flex items-center gap-1 rounded-full bg-white/80 px-2 py-0.5 text-[11px] font-semibold">
          <component :is="critical ? ShieldAlert : dispatchReady ? ShieldCheck : Navigation" class="h-3 w-3" />
          {{ nav.choosingRoute && dispatchReady ? '选择新路线' : dispatchReady ? '可派发' : activeTask && !motionBlock ? '占用中' : '暂停派发' }}
        </span>
        <div class="hidden items-center gap-1.5 sm:flex">
          <span
            v-for="item in indicators"
            :key="item.title"
            class="inline-flex items-center gap-1 rounded-md bg-white/75 px-2 py-0.5 text-[11px] tabular-nums"
            :class="item.bad ? 'font-semibold text-nanhu-cinnabar' : item.value === '待核实' ? 'text-nanhu-gold-dark' : 'text-nanhu-ink'"
          >
            <component :is="item.icon" class="h-3 w-3 opacity-75" />
            <span class="text-nanhu-ink-muted">{{ item.title }}</span>
            <b>{{ item.value }}</b>
          </span>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="nav-refresh"
          class="inline-flex min-h-10 items-center gap-1 rounded-lg border border-black/10 bg-white/80 px-2.5 text-xs font-medium text-nanhu-jade transition hover:bg-white disabled:opacity-50"
          :disabled="reading"
          @click="verify"
        >
          <RefreshCw class="h-3.5 w-3.5" :class="{ 'animate-spin': reading }" />{{ reading ? '核实中…' : '核实状态' }}
        </button>
        <button
          type="button"
          data-testid="global-motion-lock"
          class="inline-flex min-h-10 items-center gap-1 rounded-lg border border-nanhu-gold/50 bg-nanhu-gold-wash/90 px-2.5 text-xs font-semibold text-nanhu-gold-dark transition hover:bg-nanhu-gold-wash disabled:cursor-not-allowed disabled:opacity-50"
          :disabled="nav.togglingPause || (motionPaused && (!canReleaseLock || estopActive))"
          @click="nav.toggleMotionPauseLocal"
        >
          <component :is="motionPaused ? PlayCircle : PauseCircle" class="h-3.5 w-3.5" />
          {{ nav.togglingPause ? '处理中…' : motionPaused ? '解除全局暂停' : '全局暂停移动' }}
        </button>
      </div>
    </div>

    <!-- Mobile compact indicators -->
    <dl class="grid grid-cols-4 divide-x divide-nanhu-border border-t border-nanhu-border/60 bg-nanhu-paper/50 py-1.5 text-[11px] sm:hidden">
      <div v-for="item in indicators" :key="item.title" class="flex flex-col items-center">
        <dt class="text-nanhu-ink-muted">{{ item.title }}</dt>
        <dd class="font-semibold tabular-nums" :class="item.bad ? 'text-nanhu-cinnabar' : item.value === '待核实' ? 'text-nanhu-gold-dark' : 'text-nanhu-ink'">{{ item.value }}</dd>
      </div>
    </dl>

    <!-- Expandable active route / exception drawer strip -->
    <div v-if="expanded" class="space-y-2.5 border-t border-nanhu-border/70 bg-white px-4 py-3 text-xs">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div v-if="isRoute" data-testid="nav-target" class="flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px]">
          <span class="font-semibold text-nanhu-ink">
            {{ nav.returning ? '返航' : '宾客目标' }} · {{ guestName }}
            <span v-if="guestFloor && !activeTask?.custom_label" class="ml-1 rounded bg-nanhu-mist px-1.5 py-0.5 text-[11px] text-nanhu-jade">{{ guestFloor }}F</span>
          </span>
          <span v-if="!nav.returning" data-testid="nav-stop" class="text-xs text-nanhu-ink-muted">实际停靠 · {{ activeTask?.custom_label ? stopName : `1F ${stopName}` }}</span>
          <span v-if="activeTask?.custom_label && !nav.returning && !activeTask.ending_route && typeof activeTask.auto_return === 'boolean'"
            class="text-xs text-nanhu-ink-muted" data-testid="route-return-policy">
            {{ activeTask.auto_return ? '到点任务完成后复检并返航' : '到点任务完成后原地停留' }}
          </span>
          <span v-if="guestFloor && !nav.returning && !activeTask?.custom_label" class="text-xs text-nanhu-ink-muted">
            {{ guestFloor === 1 ? `同层步行指引 · ${guestName}` : `到点后宾客自行乘梯至 ${guestFloor} 楼` }}
          </span>
        </div>
        <span v-else-if="activeTask?.kind === 'checkin'" class="text-nanhu-ink-muted">当前正在进行自助入住伴随，可在右上角「自助入住」抽屉操作。</span>
        <span v-else-if="activeTask?.kind === 'program'" class="text-nanhu-ink-muted">{{ activeTask.name || '节目演出执行中，可前往「节目演出」查看。' }}</span>
        <span v-else-if="nav.canDispatch || props.catalogNotice" class="text-nanhu-ink-muted">{{ props.catalogNotice }}</span>

        <div v-if="isRoute && phase" class="flex flex-wrap items-center gap-2" data-testid="route-actions">
          <button
            v-if="nav.guideControl"
            :key="nav.guideLabel"
            type="button"
            data-testid="guide-wait-toggle"
            :disabled="!nav.canChangeGuide"
            class="action text-white"
            :class="nav.stopPending ? 'bg-nanhu-cinnabar' : 'bg-nanhu-jade hover:bg-nanhu-jade-mid'"
            @click="nav.changeGuide"
          >
            <component :is="nav.waitingGuest ? PlayCircle : PauseCircle" class="h-3.5 w-3.5" />
            {{ nav.changingGuide === (nav.waitingGuest ? 'resume' : 'stop') ? '确认中…' : nav.guideLabel }}
          </button>
          <button v-if="nav.waitingGuest && !activeTask?.ending_route" type="button" data-testid="nav-reroute"
            class="action border border-nanhu-jade/30 bg-nanhu-mist text-nanhu-jade" :disabled="!nav.choosingRoute && !nav.canChooseRoute"
            @click="nav.choosingRoute ? nav.leaveReroute() : nav.chooseRoute()">
            <Route class="h-4 w-4" />{{ nav.choosingRoute ? '退出改道' : '改带新路线' }}
          </button>
          <button
            v-if="!nav.returning && !nav.stopPending"
            type="button"
            data-testid="nav-return"
            :disabled="nav.cancelling || !nav.canReturn"
            class="action border border-nanhu-gold/50 bg-nanhu-gold-wash/60 text-nanhu-gold-dark"
            @click="nav.cancelNav(true)"
          >
            <Home class="h-3.5 w-3.5" />取消并返航
          </button>
          <button
            v-if="!activeTask?.ending_route"
            type="button"
            data-testid="nav-end"
            :disabled="sendingBrake || !activeTask?.owner_id"
            class="action border border-nanhu-border bg-white text-nanhu-ink hover:border-nanhu-cinnabar/50 hover:text-nanhu-cinnabar"
            @click="nav.cancelNav(false)"
          >
            <XCircle class="h-3.5 w-3.5" />原地结束，不返航
          </button>
        </div>
      </div>

      <RouteProgress v-if="isRoute && !confirmingStop && !critical" :control="nav" />
      <p v-if="['NAVIGATING', 'RETURNING_ORIGIN'].includes(phase) && !motionBlock" class="text-xs text-nanhu-ink-muted">如需改带新路线，请先暂停，确认停稳后再选择新目标。</p>

      <p v-if="exception" :role="critical ? 'alert' : 'status'" class="flex items-start gap-1.5 rounded-lg bg-rose-50/70 px-3 py-2 text-xs leading-5 text-nanhu-cinnabar">
        <AlertTriangle class="mt-0.5 h-3.5 w-3.5 shrink-0" />{{ exception }}
      </p>
      <p v-if="snapshot.dashboard_motion_pending" role="status" class="text-xs text-nanhu-gold-dark">
        后台仍在处理移动请求，请勿重复操作。停车和急停仍可用。
      </p>
      <div v-if="nav.waitingGuest && !confirmingStop && motionKnown && !critical && !motionPaused" role="status" class="rounded-lg bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-900">
        <strong>{{ nav.returning ? '返航暂停' : '去程暂停' }} · 等待客人。</strong>
        <template v-if="!nav.voiceWaitExpired">原路线已保留，等待期间不会自动出发。请确认客人已跟上、通道安全后再继续。</template>
        <span data-testid="nav-authority" class="ml-2 font-semibold tabular-nums">{{ nav.authorityLabel }}</span>
      </div>
      <p v-else-if="!confirmingStop && phase === 'GUEST_RESUMING'" class="text-xs text-nanhu-ink-muted">正在复检并确认{{ nav.returning ? '返航' : '续带' }}，请勿重复派发。</p>
      <p v-else-if="!confirmingStop && phase === 'RETURN_PAUSED'" class="text-xs text-nanhu-ink-muted">对话结束后将复检并尝试返航。如需持续等待，请暂停返航。</p>
    </div>
    </div>

    <section v-if="arrival" aria-live="polite" data-testid="waypoint-receipt" class="mx-3 my-2 rounded-xl bg-nanhu-paper px-3 py-2 text-xs">
      <div class="flex flex-wrap justify-between gap-2 font-semibold text-nanhu-jade"><span>{{ arrival.label }}</span><span class="tabular-nums">{{ arrival.time }}</span></div>
      <dl class="mt-2 flex flex-wrap gap-x-4 gap-y-2">
        <div v-for="item in arrival.channels" :key="item.label" class="flex gap-1.5">
          <dt class="text-nanhu-ink-muted">{{ item.label }}</dt>
          <dd class="font-medium" :class="item.warn ? 'text-nanhu-gold-dark' : 'text-nanhu-ink'">{{ item.text }}</dd>
        </div>
      </dl>
    </section>
    <div id="route-controls-start" aria-hidden="true" class="h-px"></div>
    <DispatchAlerts class="px-4 pb-2 empty:hidden" />
  </section>
</template>

<style scoped>
.task-bar[data-tone="ready"], .task-bar[data-tone="active"] {
  @apply text-nanhu-jade-deep;
  background: linear-gradient(100deg, #ebf6f2, #f5faf8);
}
.task-bar[data-tone="warning"] {
  @apply bg-[#fdf6e6] text-[#805416];
}
.task-bar[data-tone="danger"] {
  @apply bg-nanhu-cinnabar-wash text-[#a33428];
}
.status-dot {
  @apply h-2 w-2 shrink-0 rounded-full bg-current;
  box-shadow: 0 0 0 3px rgb(8 104 92 / 12%);
}
[data-tone="danger"] .status-dot { box-shadow: 0 0 0 3px rgb(184 70 56 / 16%); }
[data-tone="warning"] .status-dot { box-shadow: 0 0 0 3px rgb(196 154 82 / 20%); }
.action {
  @apply inline-flex min-h-10 items-center justify-center gap-1 rounded-lg px-2.5 py-1 text-xs font-semibold transition disabled:cursor-not-allowed disabled:opacity-50;
}
</style>
