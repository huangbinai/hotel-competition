<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, provide, ref } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import {
  AlertOctagon,
  AlertTriangle,
  ArrowLeft,
  Battery,
  BatteryCharging,
  Bell,
  Building2,
  CalendarClock,
  CheckCircle2,
  ChevronDown,
  LayoutDashboard,
  MapPin,
  Mic,
  MicOff,
  PauseCircle,
  PlayCircle,
  Radio,
  RefreshCw,
  RotateCcw,
  Settings,
  ShieldAlert,
  ShieldCheck,
  Terminal
} from 'lucide-vue-next'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import CheckinHelpNotice from '@/components/CheckinHelpNotice.vue'
import EstopModal from '@/components/EstopModal.vue'
import HotelBrand from '@/components/HotelBrand.vue'
import { openAlertKey, openEstopKey, useBotState } from '@/composables/useBotState'
import { api, formatApiError, type ResolutionCode } from '@/services/api'

const route = useRoute()
const {
  health,
  alerts,
  alertsNotice,
  unackedAlertsCount,
  robotTelemetry,
  batteryPct: reportedBattery,
  stateFresh,
  motionKnown,
  activeTask,
  motionBlock,
  confirmingStop: stopping,
  stopUnconfirmed,
  motionPaused,
  canReleaseLock,
  motionRevision,
  invalidateMotion,
  motionPauseReason,
  voiceMuted,
  estopActive,
  emergencyMessage,
  actionStopUnconfirmed,
  robotOnline,
  wsConnected,
  refreshing,
  lastUpdatedAt,
  toastMessage,
  toastTone,
  refreshAll,
  refreshAlerts,
  ackAlertItem,
  resolveAlertItem,
  triggerDemoReset,
  showToast
} = useBotState()

// Restrained 4-tab public executive navigation (developer debug stays under Ops menu).
const navItems = [
  { to: '/', label: '运营总览', shortLabel: '总览', icon: LayoutDashboard },
  { to: '/pms', label: '房态与业务', shortLabel: '房态', icon: Building2 },
  { to: '/dispatch', label: '带路与安全', shortLabel: '带路', icon: ShieldCheck },
  { to: '/programs', label: '节目演出', shortLabel: '演出', icon: CalendarClock }
]

const pageTitle = computed(() => {
  if (route.path === '/debug') return '开发者调试与日志'
  return navItems.find((item) => item.to === route.path)?.label ?? '运营总览'
})

const telemetryCurrent = computed(() => motionKnown.value && robotTelemetry.value.ok !== false)
const batteryPct = computed(() => telemetryCurrent.value ? reportedBattery.value : null)
const charging = computed(() => telemetryCurrent.value && robotTelemetry.value.charging === true)
const floor = computed(() => (telemetryCurrent.value && String(robotTelemetry.value.pose?.floor || '').trim()) || '楼层未知')

const statusOpen = ref(false)
const statusEl = ref<HTMLElement | null>(null)
const opsOpen = ref(false)
const checkinSound = ref(false)
const opsEl = ref<HTMLElement | null>(null)
const alertDrawerOpen = ref(false)
const selectedAlertId = ref<number | null>(null)
const alertBusyId = ref<number | null>(null)
const estopModalOpen = ref(false)
provide(openEstopKey, () => { estopModalOpen.value = true })
const estopLoading = ref(false)
const pauseLoading = ref(false)
const muteLoading = ref(false)
const unlockLoading = ref(false)
const resettingDemo = ref(false)

const envPillLabel = computed(() => {
  if (actionStopUnconfirmed.value) return '动作停止未确认'
  if (stopUnconfirmed.value) return '停车未确认'
  if (stopping.value) return '正在确认停车'
  if (estopActive.value) return '急停锁定'
  if (motionPaused.value) return '移动已暂停'
  if (!health.value) return '连接检测中'
  if (!stateFresh.value) return '状态待核实'
  if (!robotOnline.value) return '机器人离线'
  if (health.value.mock) return wsConnected.value ? '演示运行' : '连接中'
  return wsConnected.value ? '实时在线' : '重连中'
})

const envPillTone = computed(() => {
  if (estopActive.value || stopUnconfirmed.value || actionStopUnconfirmed.value) {
    return {
      pill: 'border-nanhu-cinnabar/35 bg-nanhu-cinnabar-wash text-nanhu-cinnabar hover:bg-red-100/70',
      dot: 'bg-nanhu-cinnabar'
    }
  }
  if (motionPaused.value || stopping.value || motionBlock.value) {
    return {
      pill: 'border-nanhu-gold/50 bg-nanhu-gold-wash text-nanhu-gold-dark hover:bg-nanhu-gold-wash/80',
      dot: 'bg-amber-500'
    }
  }
  if (!health.value) {
    return {
      pill: 'border-nanhu-border bg-nanhu-paper text-nanhu-ink-muted hover:bg-[#ebf1ef]',
      dot: 'bg-[#8ea19f]'
    }
  }
  return wsConnected.value
    ? {
        pill: 'border-emerald-200/80 bg-emerald-50/80 text-emerald-900 hover:bg-emerald-100/75',
        dot: 'bg-[#159871] shadow-[0_0_0_3px_rgba(21,152,113,0.16)]'
      }
    : {
        pill: 'border-amber-200/90 bg-amber-50/90 text-amber-900 hover:bg-amber-100/80',
        dot: 'bg-amber-500'
      }
})

function openAlertDrawer(id: number | null = null) {
  selectedAlertId.value = id
  statusOpen.value = false
  opsOpen.value = false
  alertDrawerOpen.value = true
  void refreshAlerts(true)
}
provide(openAlertKey, openAlertDrawer)

async function handleAckAlert(alertId: number) {
  alertBusyId.value = alertId
  try {
    await ackAlertItem(alertId)
    showToast('已确认接手该条告警', 'info')
  } catch (err) {
    showToast(formatApiError(err), 'error')
  } finally {
    alertBusyId.value = null
  }
}

async function handleResolveAlert(payload: { alertId: number; resolutionCode: ResolutionCode }) {
  alertBusyId.value = payload.alertId
  try {
    await resolveAlertItem(payload.alertId, payload.resolutionCode)
    showToast('告警已结案归档', 'info')
  } catch (err) {
    showToast(formatApiError(err), 'error')
  } finally {
    alertBusyId.value = null
  }
}

async function toggleMotionPause() {
  if (pauseLoading.value || (motionPaused.value && !canReleaseLock.value)) return
  pauseLoading.value = true
  const next = !motionPaused.value
  try {
    const res = await api.setMotionPause(next, next ? '运维菜单暂停移动' : '', motionRevision.value)
    if (!res.ok) throw new Error(res.detail || '移动锁状态待核实')
    showToast(next ? '已开启全局暂停，请现场核实停稳' : '已解除全局暂停，不会自动恢复带路', next ? 'warn' : 'info')
  } catch (err) {
    showToast(formatApiError(err), 'error')
  } finally {
    invalidateMotion()
    await refreshAll(true)
    pauseLoading.value = false
  }
}

async function toggleMute() {
  if (muteLoading.value) return
  muteLoading.value = true
  const next = !voiceMuted.value
  try {
    await api.setVoiceMute(next)
    showToast(next ? '已静音本地问答' : '已恢复本地问答', 'info')
    await refreshAll(true)
  } catch (err) {
    showToast(formatApiError(err), 'error')
  } finally {
    muteLoading.value = false
  }
}

async function handleResetDemo() {
  if (resettingDemo.value || !health.value?.mock) return
  if (typeof window.confirm === 'function' && !window.confirm('将停止当前模拟任务，恢复全店 225 间客房的初始房态、预订、耗材和工单，并清除自定义耗材、采购记录、库存流水、校准数据、模拟对话和告警。确认重置吗？')) return
  resettingDemo.value = true
  opsOpen.value = false
  try {
    await triggerDemoReset()
    showToast('已恢复全店演示数据', 'info')
  } catch (err) {
    showToast(`重置失败：${formatApiError(err)}`, 'error')
  } finally {
    resettingDemo.value = false
  }
}

async function confirmEstop(reason: string) {
  estopLoading.value = true
  try {
    const res = await api.estop(reason)
    if (res.ok) {
      showToast('已触发紧急急停并锁定全部运动', 'error')
      estopModalOpen.value = false
    } else {
      showToast(`急停返回异常：${res.detail || res.error || '请现场核实'}`, 'error')
    }
  } catch (err) {
    showToast(formatApiError(err), 'error')
  } finally {
    invalidateMotion()
    await refreshAll(true)
    estopLoading.value = false
  }
}

async function handleUnlock() {
  if (unlockLoading.value || !canReleaseLock.value) return
  unlockLoading.value = true
  try {
    const res = await api.unlock(motionRevision.value, '看板手动解除急停')
    if (res.ok) {
      showToast('已解除急停与安全暂停锁定', 'info')
    } else {
      showToast(`解除急停失败：${res.detail || res.error || '请核实现场急停开关'}`, 'error')
    }
  } catch (err) {
    showToast(formatApiError(err), 'error')
  } finally {
    invalidateMotion()
    await refreshAll(true)
    unlockLoading.value = false
  }
}

function handleDocClick(ev: MouseEvent) {
  const target = ev.target as Node
  if (statusOpen.value && statusEl.value && !statusEl.value.contains(target)) {
    statusOpen.value = false
  }
  if (opsOpen.value && opsEl.value && !opsEl.value.contains(target)) {
    opsOpen.value = false
  }
}

function handleKeydown(ev: KeyboardEvent) {
  if (ev.key === 'Escape') {
    statusOpen.value = false
    opsOpen.value = false
  }
}

onMounted(() => {
  document.addEventListener('click', handleDocClick)
  document.addEventListener('keydown', handleKeydown)
})

onBeforeUnmount(() => {
  document.removeEventListener('click', handleDocClick)
  document.removeEventListener('keydown', handleKeydown)
})
</script>

<template>
  <div class="workspace min-h-screen flex flex-col bg-nanhu-paper text-nanhu-ink">
    <header class="sticky top-0 z-30 shrink-0 border-b border-nanhu-border/90 bg-white/95 text-nanhu-ink backdrop-blur-md">
      <div class="shell-width flex h-[64px] items-center justify-between gap-1.5 sm:gap-2.5 lg:h-[68px]">
        <RouterLink to="/" class="min-w-0 shrink focus-visible:rounded-xl">
          <HotelBrand subtitle="" class="min-w-0 max-lg:hidden" />
          <HotelBrand compact subtitle="" class="min-w-0 lg:hidden" />
        </RouterLink>

        <!-- 4 pure business tabs -->
        <nav aria-label="主导航" class="hidden h-full items-stretch gap-5 lg:flex xl:gap-8">
          <RouterLink
            v-for="item in navItems"
            :key="item.to"
            :to="item.to"
            class="relative flex items-center gap-1.5 whitespace-nowrap border-b-[3px] border-transparent pt-[3px] text-[14px] font-medium text-[#5e7170] transition-colors hover:text-nanhu-jade"
            exact-active-class="current-page"
          >
            <component :is="item.icon" class="h-[16px] w-[16px]" />
            {{ item.label }}
            <span
              v-if="item.to === '/dispatch' && unackedAlertsCount"
              class="ml-0.5 inline-flex min-w-4 items-center justify-center rounded-full bg-nanhu-cinnabar px-1 text-[10px] font-semibold leading-4 text-white"
            >
              {{ unackedAlertsCount > 99 ? '99+' : unackedAlertsCount }}
            </span>
          </RouterLink>
        </nav>

        <!-- Calm & restrained executive header controls -->
        <div class="flex shrink-0 items-center gap-1 sm:gap-1.5">
          <!-- Runtime status popover pill -->
          <div ref="statusEl" class="shrink-0 sm:relative" aria-label="运行状态">
            <button
              type="button"
              :aria-expanded="statusOpen"
              aria-haspopup="true"
              class="inline-flex h-10 items-center gap-1 whitespace-nowrap rounded-full border px-2 text-xs font-medium transition sm:h-8 sm:gap-1.5 sm:px-3"
              :class="envPillTone.pill"
              :title="`查看服务状态：${envPillLabel}`"
              @click="statusOpen = !statusOpen; opsOpen = false"
            >
              <span class="h-2 w-2 shrink-0 rounded-full" :class="envPillTone.dot" />
              <span class="hidden sm:inline">{{ envPillLabel }}</span>
              <ChevronDown
                class="h-3.5 w-3.5 shrink-0 opacity-70 transition-transform"
                :class="statusOpen ? 'rotate-180' : ''"
              />
            </button>

            <Transition
              enter-active-class="transition duration-150 ease-out"
              enter-from-class="translate-y-1 opacity-0"
              enter-to-class="translate-y-0 opacity-100"
              leave-active-class="transition duration-100 ease-in"
              leave-from-class="translate-y-0 opacity-100"
              leave-to-class="translate-y-1 opacity-0"
            >
              <div
                v-if="statusOpen"
                class="absolute inset-x-3 top-[calc(100%+8px)] z-50 rounded-2xl border border-nanhu-border bg-white p-4 text-left shadow-[0_14px_38px_-12px_rgba(12,65,62,0.22)] sm:left-auto sm:right-0 sm:w-72"
              >
                <div class="flex items-center justify-between border-b border-nanhu-border pb-2.5">
                  <p class="text-[13px] font-semibold text-nanhu-ink">礼宾智控运行状态</p>
                  <span class="rounded-full bg-nanhu-mist px-2 py-0.5 text-[10px] font-semibold text-nanhu-jade">
                    {{ !health ? '环境待核实' : health.mock ? '演示模式' : '礼宾值守' }}
                  </span>
                </div>

                <dl class="mt-3 space-y-2.5 text-xs">
                  <div class="flex items-center justify-between gap-3">
                    <dt class="inline-flex items-center gap-1.5 text-nanhu-ink-muted">
                      <component :is="motionBlock ? ShieldAlert : ShieldCheck" class="h-3.5 w-3.5 text-nanhu-jade" />
                      安全护航状态
                    </dt>
                    <dd class="font-semibold text-nanhu-ink">
                      {{ motionBlock || '基础检查通过' }}
                    </dd>
                  </div>

                  <div class="flex items-center justify-between gap-3">
                    <dt class="inline-flex items-center gap-1.5 text-nanhu-ink-muted">
                      <Radio class="h-3.5 w-3.5 text-nanhu-jade" />
                      实时连接
                    </dt>
                    <dd class="font-semibold" :class="wsConnected ? 'text-emerald-700' : 'text-amber-800'">
                      {{ wsConnected ? '实时同步中' : '重连中' }}
                    </dd>
                  </div>

                  <div class="flex items-center justify-between gap-3">
                    <dt class="inline-flex items-center gap-1.5 text-nanhu-ink-muted">
                      <component :is="charging ? BatteryCharging : Battery" class="h-3.5 w-3.5 text-nanhu-jade" />
                      电量与楼层
                    </dt>
                    <dd class="font-semibold tabular-nums text-nanhu-ink">
                      {{ batteryPct !== null ? `${batteryPct}%` : '--' }} · {{ floor }}
                    </dd>
                  </div>

                  <div class="flex items-center justify-between gap-3">
                    <dt class="inline-flex items-center gap-1.5 text-nanhu-ink-muted">
                      <Building2 class="h-3.5 w-3.5 text-nanhu-jade" />
                      数据与房态服务
                    </dt>
                    <dd class="font-semibold" :class="health?.db_ok ? 'text-emerald-700' : 'text-nanhu-cinnabar'">
                      {{ health?.db_ok ? '正常在线' : '待检查' }}
                    </dd>
                  </div>
                </dl>
              </div>
            </Transition>
          </div>

          <button
            type="button"
            class="shell-action"
            aria-label="刷新数据"
            title="刷新数据"
            @click="refreshAll(false)"
          >
            <RefreshCw class="h-[15px] w-[15px]" :class="refreshing ? 'animate-spin' : ''" />
          </button>

          <button
            type="button"
            data-testid="open-alerts"
            class="shell-action relative"
            title="人工接手与安全告警"
            :aria-label="`查看告警，${unackedAlertsCount} 条待接手`"
            @click="openAlertDrawer()"
          >
            <Bell class="h-[16px] w-[16px]" />
            <span
              v-if="unackedAlertsCount"
              class="absolute right-0.5 top-0.5 min-w-4 rounded-full bg-nanhu-cinnabar px-1 text-[10px] font-semibold leading-4 text-white"
            >
              {{ unackedAlertsCount > 99 ? '99+' : unackedAlertsCount }}
            </span>
          </button>

          <button
            v-if="estopActive"
            type="button"
            :disabled="unlockLoading || !canReleaseLock"
            aria-label="解除急停"
            class="inline-flex h-11 items-center gap-1 whitespace-nowrap rounded-lg bg-emerald-700 px-2 text-xs font-semibold text-white shadow-sm transition hover:bg-emerald-800 disabled:opacity-60 sm:gap-1.5 sm:px-3"
            @click="handleUnlock"
          >
            <ShieldCheck class="h-3.5 w-3.5 shrink-0" />
            <span class="sm:hidden">{{ unlockLoading ? '解除中' : '解除' }}</span>
            <span class="hidden sm:inline">{{ unlockLoading ? '解除中…' : '解除急停' }}</span>
          </button>
          <button
            v-else
            type="button"
            aria-label="紧急急停"
            class="inline-flex h-11 items-center gap-1 whitespace-nowrap rounded-lg bg-nanhu-cinnabar px-2 text-xs font-semibold text-white shadow-[0_1px_2px_rgba(184,70,56,0.22)] transition hover:bg-red-700 sm:gap-1.5 sm:px-3"
            @click="estopModalOpen = true"
          >
            <AlertOctagon class="h-3.5 w-3.5 shrink-0" />
            <span class="sm:hidden">急停</span>
            <span class="hidden sm:inline">紧急急停</span>
          </button>

          <!-- Subtle Ops Settings Popover -->
          <div ref="opsEl" class="relative shrink-0">
            <button
              type="button"
              data-testid="ops-menu-trigger"
              :aria-expanded="opsOpen"
              aria-haspopup="menu"
              aria-label="运维设置"
              title="运维设置"
              class="shell-action relative border border-[#d9e2df] bg-white"
              :class="motionPaused || voiceMuted ? 'border-nanhu-gold text-nanhu-gold-dark' : ''"
              @click="opsOpen = !opsOpen; statusOpen = false"
            >
              <Settings class="h-[15px] w-[15px]" />
              <span
                v-if="motionPaused || voiceMuted"
                class="absolute right-1 top-1 h-1.5 w-1.5 rounded-full bg-nanhu-gold-dark"
              />
            </button>

            <Transition
              enter-active-class="transition duration-150 ease-out"
              enter-from-class="translate-y-1 opacity-0"
              enter-to-class="translate-y-0 opacity-100"
              leave-active-class="transition duration-100 ease-in"
              leave-from-class="translate-y-0 opacity-100"
              leave-to-class="translate-y-1 opacity-0"
            >
              <div
                v-if="opsOpen"
                role="menu"
                class="absolute right-0 top-[calc(100%+8px)] z-50 w-56 rounded-2xl border border-nanhu-border bg-white p-2 shadow-[0_14px_38px_-12px_rgba(12,65,62,0.22)]"
              >
                <div class="border-b border-nanhu-border px-3 py-2">
                  <p class="text-xs font-semibold text-nanhu-ink">运维与现场控制</p>
                  <p class="mt-0.5 text-[11px] text-nanhu-ink-muted">礼宾安全开关与工程入口</p>
                </div>

                <div class="mt-1 space-y-0.5">
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="toggle-motion-pause"
                    :disabled="pauseLoading || (motionPaused && !canReleaseLock)"
                    class="flex w-full items-center justify-between gap-2 rounded-xl px-3 py-2 text-xs font-medium transition hover:bg-nanhu-mist disabled:opacity-50"
                    :class="motionPaused ? 'bg-nanhu-gold-wash/70 text-nanhu-gold-dark' : 'text-nanhu-ink'"
                    @click="toggleMotionPause"
                  >
                    <span class="inline-flex items-center gap-2">
                      <PlayCircle v-if="motionPaused" class="h-3.5 w-3.5" />
                      <PauseCircle v-else class="h-3.5 w-3.5 text-nanhu-jade" />
                      {{ motionPaused ? '解除全局暂停' : '全局暂停移动' }}
                    </span>
                    <span class="text-[10px]" :class="motionPaused ? 'font-semibold' : 'text-nanhu-ink-subtle'">
                      {{ motionPaused ? '已暂停' : '正常' }}
                    </span>
                  </button>

                  <button
                    type="button"
                    role="menuitem"
                    data-testid="toggle-voice-mute"
                    title="控制本地语音问答与陪护播报，灵心陌生人迎宾由平台独立控制"
                    :disabled="muteLoading"
                    class="flex w-full items-center justify-between gap-2 rounded-xl px-3 py-2 text-xs font-medium transition hover:bg-nanhu-mist disabled:opacity-50"
                    :class="voiceMuted ? 'bg-nanhu-mist text-nanhu-jade' : 'text-nanhu-ink'"
                    @click="toggleMute"
                  >
                    <span class="inline-flex items-center gap-2">
                      <MicOff v-if="voiceMuted" class="h-3.5 w-3.5 text-nanhu-gold-dark" />
                      <Mic v-else class="h-3.5 w-3.5 text-nanhu-jade" />
                      {{ voiceMuted ? '恢复本地问答' : '静音本地问答' }}
                    </span>
                    <span class="text-[10px]" :class="voiceMuted ? 'font-semibold text-nanhu-gold-dark' : 'text-nanhu-ink-subtle'">
                      {{ voiceMuted ? '已静音' : '开启' }}
                    </span>
                  </button>

                  <button type="button" role="menuitemcheckbox" :aria-checked="checkinSound"
                    data-testid="checkin-notice-sound" title="仅本页生效，开启时短响一次。刷新后需重新开启。"
                    class="flex min-h-11 w-full items-center justify-between gap-2 rounded-xl px-3 py-2 text-xs font-medium text-nanhu-ink hover:bg-nanhu-mist"
                    @click="checkinSound = !checkinSound">
                    <span class="inline-flex items-center gap-2"><Bell class="h-3.5 w-3.5" />入住求助提示音</span>
                    <span class="text-[10px] text-nanhu-jade">{{ checkinSound ? '本页已开' : '本页已关' }}</span>
                  </button>

                  <div class="my-1 border-t border-nanhu-border" />

                  <RouterLink
                    to="/debug"
                    role="menuitem"
                    class="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-xs font-medium text-nanhu-ink-muted transition hover:bg-nanhu-mist hover:text-nanhu-jade"
                    @click="opsOpen = false"
                  >
                    <Terminal class="h-3.5 w-3.5" />
                    开发者调试与日志
                  </RouterLink>

                  <button
                    v-if="health?.mock"
                    type="button"
                    role="menuitem"
                    data-testid="reset-demo-data"
                    :disabled="resettingDemo"
                    class="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-xs font-medium text-nanhu-gold-dark transition hover:bg-nanhu-gold-wash/60 disabled:opacity-50"
                    @click="handleResetDemo"
                  >
                    <RotateCcw class="h-3.5 w-3.5" :class="resettingDemo ? 'animate-spin' : ''" />
                    {{ resettingDemo ? '重置中…' : '重置演示数据' }}
                  </button>
                </div>
              </div>
            </Transition>
          </div>
        </div>
      </div>
    </header>

    <!-- Keep the dispatch shortcut below any safety notice and away from the mobile navigation. -->
    <div class="sticky top-[64px] z-20 shrink-0 lg:top-[68px]">
      <div
      v-if="estopActive || motionPaused || actionStopUnconfirmed"
        role="alert"
        class="border-b py-2.5 text-xs font-semibold shadow-sm backdrop-blur-sm sm:text-sm"
        :class="
          estopActive || stopUnconfirmed || actionStopUnconfirmed
            ? 'border-red-200 bg-nanhu-cinnabar-wash/95 text-nanhu-cinnabar'
            : 'border-nanhu-gold/45 bg-nanhu-gold-wash/95 text-nanhu-gold-dark'
        "
      >
        <div class="shell-width flex flex-wrap items-center justify-between gap-3">
          <p class="flex items-center gap-2">
            <AlertOctagon v-if="estopActive || stopUnconfirmed || actionStopUnconfirmed" class="h-4 w-4 shrink-0 text-nanhu-cinnabar" />
            <ShieldAlert v-else class="h-4 w-4 shrink-0 text-nanhu-gold-dark" />
            <span>
              {{
                estopActive || actionStopUnconfirmed
                  ? emergencyMessage
                  : `当前已开启「暂停运动」${motionPauseReason ? `（${motionPauseReason}）` : ''}，请现场确认停稳。解除后不会自动恢复带路。`
              }}
            </span>
          </p>
          <button
            v-if="estopActive"
            type="button"
            :disabled="unlockLoading || !canReleaseLock"
            class="min-h-11 shrink-0 rounded-lg border border-nanhu-cinnabar/40 bg-white px-3 py-1 text-xs font-semibold text-nanhu-cinnabar shadow-sm transition hover:bg-red-50 disabled:opacity-50"
            @click="handleUnlock"
          >
            {{ unlockLoading ? '解除中…' : '解除安全锁定' }}
          </button>
          <button
            v-else-if="motionPaused"
            type="button"
            :disabled="pauseLoading || !canReleaseLock"
            class="min-h-11 shrink-0 rounded-lg border border-nanhu-gold/50 bg-white px-3 py-1 text-xs font-semibold text-nanhu-gold-dark shadow-sm transition hover:bg-amber-50 disabled:opacity-50"
            @click="toggleMotionPause"
          >
            解除全局暂停
          </button>
        </div>
      </div>
      <CheckinHelpNotice :sound="checkinSound" @sound-unavailable="checkinSound = false" />
      <!-- Keep the shortcut fixed during focus/scroll-into-view. Its static
           vertical position follows the notices in this sticky container. -->
      <div id="dispatch-toolbar" class="fixed inset-x-0"></div>
    </div>

    <main class="shell-width min-w-0 flex-1">
      <div class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 py-3 sm:py-3.5">
        <div class="flex flex-wrap items-center gap-2.5">
          <h1 class="text-lg font-semibold tracking-wide text-nanhu-ink sm:text-[21px]">{{ pageTitle }}</h1>
          <RouterLink
            v-if="route.path === '/debug'"
            to="/"
            class="inline-flex items-center gap-1 rounded-lg border border-nanhu-border bg-white px-2.5 py-1 text-xs font-medium text-nanhu-jade transition hover:bg-nanhu-mist"
          >
            <ArrowLeft class="h-3.5 w-3.5" />
            返回运营总览
          </RouterLink>
          <span
            v-if="voiceMuted"
            class="inline-flex items-center gap-1 rounded-full border border-nanhu-border bg-white px-2.5 py-0.5 text-[11px] font-medium text-nanhu-ink-muted"
          >
            <MicOff class="h-3 w-3 text-nanhu-gold-dark" />
            本地问答已静音
          </span>
        </div>

        <div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-nanhu-ink-muted sm:text-[13px]">
          <span class="inline-flex items-center gap-1.5 border-r border-nanhu-border pr-3">
            <span class="h-2 w-2 rounded-full" :class="!robotOnline || stopUnconfirmed || actionStopUnconfirmed || estopActive ? 'bg-nanhu-cinnabar' : motionBlock ? 'bg-amber-500' : 'bg-emerald-500'" />
            A3-Ultra {{ !stateFresh ? '状态待核实' : robotOnline ? '在线' : '离线' }}
          </span>
          <span class="hidden items-center gap-1 border-r border-nanhu-border pr-3 tabular-nums sm:inline-flex">
            <component :is="charging ? BatteryCharging : Battery" class="h-3.5 w-3.5" />
            最低 {{ batteryPct !== null ? `${batteryPct}%` : '--' }}
          </span>
          <span class="hidden items-center gap-1 border-r border-nanhu-border pr-3 sm:inline-flex">
            <MapPin class="h-3.5 w-3.5 text-nanhu-gold-dark" />
            {{ floor }}
          </span>
          <time v-if="stateFresh && lastUpdatedAt" class="tabular-nums">更新于 {{ lastUpdatedAt }}</time>
        </div>
      </div>

      <RouterView />
    </main>

    <!-- Toast Notification -->
    <Transition
      enter-active-class="transition duration-200 ease-out"
      enter-from-class="translate-y-2 opacity-0"
      enter-to-class="translate-y-0 opacity-100"
      leave-active-class="transition duration-150 ease-in"
      leave-from-class="translate-y-0 opacity-100"
      leave-to-class="translate-y-1 opacity-0"
    >
      <div
        v-if="toastMessage"
        role="status"
        class="pointer-events-none fixed bottom-20 right-4 z-50 flex max-w-[calc(100vw-2rem)] items-center gap-2 rounded-xl border px-4 py-2.5 text-xs font-medium shadow-[0_12px_28px_-10px_rgba(12,65,62,0.22)] lg:bottom-6"
        :class="
          [route.path === '/dispatch' && activeTask?.kind === 'checkin' ? 'lg:left-6 lg:right-auto' : 'lg:right-6',
          toastTone === 'error'
            ? 'border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
            : toastTone === 'warn'
              ? 'border-nanhu-gold/45 bg-nanhu-gold-wash text-nanhu-gold-dark'
              : 'border-nanhu-jade/25 bg-white text-nanhu-jade']
        "
      >
        <component :is="toastTone === 'info' ? CheckCircle2 : AlertTriangle" class="h-4 w-4 shrink-0" />
        <span>{{ toastMessage }}</span>
      </div>
    </Transition>

    <!-- Mobile 4-Tab Bottom Nav -->
    <nav
      aria-label="移动导航"
      class="mobile-nav fixed inset-x-0 bottom-0 z-30 grid grid-cols-4 border-t border-nanhu-border bg-white/95 backdrop-blur-md lg:hidden"
    >
      <RouterLink
        v-for="item in navItems"
        :key="item.to"
        :to="item.to"
        class="relative flex flex-col items-center justify-center gap-1 py-2 text-xs text-nanhu-ink-muted"
        exact-active-class="current-page"
      >
        <component :is="item.icon" class="h-[19px] w-[19px]" />
        {{ item.shortLabel }}
        <span
          v-if="item.to === '/dispatch' && unackedAlertsCount"
          class="absolute right-1/4 top-1.5 h-2 w-2 rounded-full bg-nanhu-cinnabar"
        />
      </RouterLink>
    </nav>

    <AlertBellDrawer
      :open="alertDrawerOpen"
      :selected-id="selectedAlertId"
      :alerts="alerts"
      :busy-id="alertBusyId"
      :notice="alertsNotice"
      :unacked-count="unackedAlertsCount"
      @close="alertDrawerOpen = false"
      @acknowledge="handleAckAlert"
      @resolve="handleResolveAlert"
    />

    <EstopModal
      :open="estopModalOpen"
      :loading="estopLoading"
      @close="estopModalOpen = false"
      @confirm="confirmEstop"
    />
  </div>
</template>

<style scoped>
.workspace {
  padding-bottom: calc(74px + env(safe-area-inset-bottom));
}
.shell-action {
  @apply inline-flex h-10 w-9 items-center justify-center rounded-lg text-[#45645e] transition hover:bg-[#edf5f2] hover:text-nanhu-jade sm:h-8 sm:w-8;
}
header .current-page {
  @apply border-nanhu-jade font-semibold text-nanhu-jade;
}
.mobile-nav {
  padding-bottom: env(safe-area-inset-bottom);
}
.mobile-nav .current-page {
  @apply bg-nanhu-mist font-semibold text-nanhu-jade;
}
@media (max-width: 383px) {
  header :deep(.hotel-brand-badge) {
    display: none;
  }
}
@media (max-width: 359px) {
  .shell-action {
    width: 30px;
  }
}
@media (min-width: 1024px) {
  .workspace {
    padding-bottom: 32px;
  }
}
</style>
