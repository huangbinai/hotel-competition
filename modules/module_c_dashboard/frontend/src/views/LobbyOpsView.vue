<script setup lang="ts">
import {
  BedDouble,
  ClipboardList,
  ExternalLink,
  PackageSearch,
  RefreshCw,
  SlidersHorizontal,
  Store,
  UserCheck,
  WifiOff
} from 'lucide-vue-next'
import { computed, onMounted, onUnmounted, ref } from 'vue'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import EstopModal from '@/components/EstopModal.vue'
import { useHotelWorkspace } from '@/composables/useHotelWorkspace'
import { withBase } from '@/services/api'

type PmsTabHash = '#lobby' | '#rooms' | '#tasks' | '#supplies'

const PMS_TABS: Array<{ hash: PmsTabHash; label: string; icon: typeof Store }> = [
  { hash: '#lobby', label: '前台与订单', icon: Store },
  { hash: '#rooms', label: '房态管理', icon: BedDouble },
  { hash: '#tasks', label: '派单记录', icon: ClipboardList },
  { hash: '#supplies', label: '耗材补货', icon: PackageSearch }
]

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
  refreshBase,
  handleAcknowledge,
  handleEstopConfirm
} = useHotelWorkspace({ eventLimit: 8 })

const pmsFrame = ref<HTMLIFrameElement | null>(null)
const activeTab = ref<PmsTabHash>('#lobby')
const frameEpoch = ref(0)
const frameLoaded = ref(false)
const pmsAccountText = ref('前台账号')
const pmsLoggedIn = ref(false)

const pmsBridge = computed(() => activeSummary.value?.pms_summary.bridge)
const pmsOnline = computed(() => pmsBridge.value?.online ?? false)
const standalonePmsUrl = computed(() => withBase('/pms/'))
const pmsEmbedUrl = computed(() => {
  const base = withBase('/pms/')
  const qs = frameEpoch.value > 0 ? `?embed=1&r=${frameEpoch.value}` : '?embed=1'
  return `${base}${qs}${activeTab.value}`
})
const pmsAccountLabel = computed(() => {
  const text = pmsAccountText.value.trim()
  if (!pmsLoggedIn.value) {
    if (!text || text === '前台登录' || text === '前台账号') return 'PMS 前台登录'
    return text
  }
  return text || '前台已登录'
})

function postToPms(payload: Record<string, unknown>) {
  const win = pmsFrame.value?.contentWindow
  if (!win) return
  win.postMessage(payload, window.location.origin)
}

function navigatePms(hash: PmsTabHash) {
  activeTab.value = hash
  postToPms({ type: 'pms:nav', hash })
}

function clickPmsControl(id: 'settings' | 'account' | 'nearby') {
  postToPms({ type: 'pms:click', id })
}

function reloadIframe() {
  frameLoaded.value = false
  frameEpoch.value += 1
  void refreshBase()
}

function onFrameLoad() {
  frameLoaded.value = true
  if (activeTab.value !== '#lobby') {
    postToPms({ type: 'pms:nav', hash: activeTab.value })
  }
}

function handleWindowMessage(ev: MessageEvent) {
  if (ev.origin !== window.location.origin || !ev.data || typeof ev.data !== 'object') return
  const msg = ev.data as { type?: unknown; text?: unknown; loggedIn?: unknown; hash?: unknown }
  if (msg.type !== 'pms:status') return

  if (typeof msg.text === 'string' && msg.text.trim()) {
    pmsAccountText.value = msg.text.trim()
  }
  pmsLoggedIn.value = Boolean(msg.loggedIn)
  if (
    typeof msg.hash === 'string' &&
    (msg.hash === '#lobby' || msg.hash === '#rooms' || msg.hash === '#tasks' || msg.hash === '#supplies')
  ) {
    activeTab.value = msg.hash
  }
}

onMounted(() => {
  window.addEventListener('message', handleWindowMessage)
})

onUnmounted(() => {
  window.removeEventListener('message', handleWindowMessage)
})
</script>

<template>
  <AppShell
    :estop-notice="estopNotice"
    bleed
    full-height
    :ws-connected="wsConnected"
    :robot-online="activeSummary?.robot.online ?? false"
    :unacked-count="unackedCount"
    :last-updated-at="lastUpdatedAt"
    @open-alerts="alertDrawerOpen = true"
    @open-estop="estopModalOpen = true"
    @refresh="reloadIframe"
  >
    <div class="flex h-[calc(100dvh-125px)] flex-col overflow-hidden bg-nanhu-paper lg:h-full">
      <div class="shrink-0">
        <div class="shell-width flex flex-wrap items-center justify-between gap-3 pt-4 pb-3">
          <nav
            aria-label="PMS 业务分栏"
            class="inline-flex max-w-full items-center gap-1 overflow-x-auto rounded-xl border border-[#dfe7e4] bg-white p-1 shadow-[0_1px_2px_rgba(12,65,62,0.04)]"
          >
            <button
              v-for="tab in PMS_TABS"
              :key="tab.hash"
              type="button"
              class="inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg px-3.5 py-1.5 text-[13px] transition"
              :class="
                activeTab === tab.hash
                  ? 'bg-nanhu-jade font-semibold text-white shadow-xs'
                  : 'font-medium text-[#556b69] hover:bg-[#f2f7f5] hover:text-nanhu-jade'
              "
              @click="navigatePms(tab.hash)"
            >
              <component :is="tab.icon" class="h-3.5 w-3.5 shrink-0" />
              {{ tab.label }}
            </button>
          </nav>

          <div class="flex flex-wrap items-center gap-2 text-xs">
            <span
              class="inline-flex items-center gap-1.5 px-2 py-1 font-medium"
              :class="pmsOnline ? 'text-[#4a6661]' : 'text-nanhu-cinnabar'"
            >
              <span
                class="h-2 w-2 rounded-full"
                :class="pmsOnline ? 'bg-[#159871]' : 'bg-nanhu-cinnabar'"
              />
              {{ pmsOnline ? 'PMS 实时直连' : 'PMS 暂未连接' }}
              <template v-if="pmsOnline && pmsBridge?.claimed_count">
                · 接单 {{ pmsBridge.claimed_count }}
              </template>
            </span>

            <button
              type="button"
              class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#d9e2df] bg-white px-3 font-medium text-nanhu-ink transition hover:border-nanhu-jade/40 hover:text-nanhu-jade"
              @click="clickPmsControl('settings')"
            >
              <SlidersHorizontal class="h-3.5 w-3.5 text-nanhu-jade" />
              活动与节假日
            </button>

            <button
              type="button"
              class="inline-flex h-8 items-center gap-1.5 rounded-lg border px-3 font-medium transition"
              :class="
                pmsLoggedIn
                  ? 'border-nanhu-jade/30 bg-nanhu-mist text-nanhu-jade'
                  : 'border-[#d9e2df] bg-white text-nanhu-ink hover:border-nanhu-jade/40 hover:text-nanhu-jade'
              "
              @click="clickPmsControl('account')"
            >
              <UserCheck class="h-3.5 w-3.5" />
              {{ pmsAccountLabel }}
            </button>

            <a
              :href="standalonePmsUrl"
              target="_blank"
              rel="noopener noreferrer"
              title="在新窗口打开独立 PMS 系统"
              aria-label="在新窗口打开独立 PMS 系统"
              class="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-[#d9e2df] bg-white text-nanhu-ink-muted transition hover:border-nanhu-jade/40 hover:text-nanhu-jade"
            >
              <ExternalLink class="h-3.5 w-3.5" />
            </a>
          </div>
        </div>
      </div>

      <div v-if="activeSummary && !pmsOnline" class="shell-width shrink-0 pb-3">
        <div class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 bg-amber-50/90 px-4 py-2.5 text-xs text-amber-900">
          <span class="inline-flex items-center gap-2 font-medium">
            <WifiOff class="h-4 w-4 text-amber-700" />
            酒店 PMS 房态服务当前离线（{{ pmsBridge?.base_url }}），请确认 PMS 进程已启动。
          </span>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-lg bg-nanhu-jade px-3 py-1 font-medium text-white hover:bg-nanhu-jade-mid"
            @click="reloadIframe"
          >
            <RefreshCw class="h-3.5 w-3.5" />
            重新连接
          </button>
        </div>
      </div>

      <div class="relative flex min-h-0 flex-1 flex-col">
        <div
          v-if="!frameLoaded"
          class="pointer-events-none absolute inset-x-0 top-6 z-10 flex justify-center"
        >
          <span class="rounded-full border border-nanhu-border bg-white px-4 py-1.5 text-xs text-nanhu-ink-muted shadow-sm">
            正在载入酒店前台与房态系统...
          </span>
        </div>

        <iframe
          ref="pmsFrame"
          :src="pmsEmbedUrl"
          title="嘉兴南湖雷迪森酒店 PMS 业务系统"
          class="block h-full w-full flex-1 border-0 bg-nanhu-paper transition-opacity duration-150"
          :class="frameLoaded ? 'opacity-100' : 'opacity-0'"
          @load="onFrameLoad"
        />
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
