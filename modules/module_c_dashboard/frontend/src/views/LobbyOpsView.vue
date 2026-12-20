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
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import EstopModal from '@/components/EstopModal.vue'
import { useHotelWorkspace } from '@/composables/useHotelWorkspace'
import { withBase } from '@/services/api'

type PmsTabHash = '#lobby' | '#rooms' | '#tasks' | '#supplies'
type PmsControl = 'settings' | 'account' | 'nearby'

const PMS_TABS: Array<{ hash: PmsTabHash; label: string; icon: typeof Store }> = [
  { hash: '#lobby', label: '前台与订单', icon: Store },
  { hash: '#rooms', label: '房态管理', icon: BedDouble },
  { hash: '#tasks', label: '派单记录', icon: ClipboardList },
  { hash: '#supplies', label: '耗材补货', icon: PackageSearch }
]

function isPmsTab(hash: unknown): hash is PmsTabHash {
  return PMS_TABS.some(tab => tab.hash === hash)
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
  refreshBase,
  handleAcknowledge,
  handleEstopConfirm
} = useHotelWorkspace({ eventLimit: 8 })

const route = useRoute()
const router = useRouter()
const pmsFrame = ref<HTMLIFrameElement | null>(null)
const activeTab = ref<PmsTabHash>(isPmsTab(route.hash) ? route.hash : '#lobby')
const frameTab = ref(activeTab.value)
let pendingTab: PmsTabHash | null = isPmsTab(route.hash) ? route.hash : null
const frameEpoch = ref(0)
const frameLoaded = ref(false)
const pmsLoggedIn = ref(false)

const pmsBridge = computed(() => activeSummary.value?.pms_summary.bridge)
const pmsOnline = computed(() => pmsBridge.value?.online ?? false)
const standalonePmsUrl = computed(() => withBase('/pms/'))
const pmsEmbedUrl = computed(() => {
  const base = withBase('/pms/')
  const qs = frameEpoch.value > 0 ? `?embed=1&r=${frameEpoch.value}` : '?embed=1'
  return `${base}${qs}${frameTab.value}`
})

function postToPms(payload: { type: 'pms:nav'; hash: PmsTabHash } | { type: 'pms:click'; id: PmsControl }) {
  const win = pmsFrame.value?.contentWindow
  if (!win) return
  win.postMessage(payload, window.location.origin)
}

function requestTab(hash: PmsTabHash) {
  pendingTab = hash
  activeTab.value = hash
  // After load the child owns its hash. Assigning src as well races the
  // navigation message and can replace the document holding the PMS form.
  if (frameLoaded.value) postToPms({ type: 'pms:nav', hash })
  else frameTab.value = hash
}

function rememberTab(hash: PmsTabHash) {
  void router.replace({ path: route.path, query: route.query, hash })
}

function navigatePms(hash: PmsTabHash) {
  requestTab(hash)
  rememberTab(hash)
}

watch(() => route.hash, hash => {
  if (route.path !== '/lobby') return
  const target = isPmsTab(hash) ? hash : '#lobby'
  if (target !== activeTab.value) requestTab(target)
})

function clickPmsControl(id: PmsControl) {
  postToPms({ type: 'pms:click', id })
}

function reloadIframe() {
  frameLoaded.value = false
  pmsLoggedIn.value = false
  pendingTab = frameTab.value = activeTab.value
  frameEpoch.value += 1
  void refreshBase()
}

function onFrameLoad(event: Event) {
  if (event.target !== pmsFrame.value) return
  frameLoaded.value = true
  postToPms({ type: 'pms:nav', hash: activeTab.value })
}

function handleWindowMessage(ev: MessageEvent) {
  const child = pmsFrame.value?.contentWindow
  if (!child || ev.source !== child || ev.origin !== window.location.origin) return
  const msg = ev.data
  if (!msg || typeof msg !== 'object' || Array.isArray(msg) || Object.keys(msg).length !== 3 ||
      !Object.hasOwn(msg, 'type') || !Object.hasOwn(msg, 'hash') || !Object.hasOwn(msg, 'loggedIn') ||
      msg.type !== 'pms:status' || !isPmsTab(msg.hash) || typeof msg.loggedIn !== 'boolean') return

  // A previous tab can still send its status while the latest request is in flight.
  if (pendingTab !== null && pendingTab !== msg.hash) return
  pendingTab = null
  pmsLoggedIn.value = msg.loggedIn
  if (activeTab.value !== msg.hash) {
    activeTab.value = msg.hash
    rememberTab(msg.hash)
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
              :aria-current="activeTab === tab.hash ? 'page' : undefined"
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
              :disabled="!frameLoaded"
              class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#d9e2df] bg-white px-3 font-medium text-nanhu-ink transition hover:border-nanhu-jade/40 hover:text-nanhu-jade"
              @click="clickPmsControl('settings')"
            >
              <SlidersHorizontal class="h-3.5 w-3.5 text-nanhu-jade" />
              活动与节假日
            </button>

            <button
              type="button"
              :disabled="!frameLoaded"
              class="inline-flex h-8 items-center gap-1.5 rounded-lg border px-3 font-medium transition"
              :class="
                pmsLoggedIn
                  ? 'border-nanhu-jade/30 bg-nanhu-mist text-nanhu-jade'
                  : 'border-[#d9e2df] bg-white text-nanhu-ink hover:border-nanhu-jade/40 hover:text-nanhu-jade'
              "
              @click="clickPmsControl('account')"
            >
              <UserCheck class="h-3.5 w-3.5" />
              {{ pmsLoggedIn ? '前台已登录' : 'PMS 前台登录' }}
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
          :key="frameEpoch"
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
