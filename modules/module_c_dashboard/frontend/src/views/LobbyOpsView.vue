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
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useHotelWorkspace } from '@/composables/useHotelWorkspace'
import HotelLookup from '@/components/HotelLookup.vue'
import { withBase } from '@/services/api'

defineOptions({ name: 'LobbyOpsView' })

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

const { activeSummary, refreshBase, setRefreshOverride } = useHotelWorkspace({ eventLimit: 8 })

const route = useRoute()
const router = useRouter()
const pmsFrame = ref<HTMLIFrameElement | null>(null)
const activeTab = ref<PmsTabHash>(isPmsTab(route.hash) ? route.hash : '#lobby')
const frameTab = ref(activeTab.value)
let pendingTab: PmsTabHash | null = isPmsTab(route.hash) ? route.hash : null
const frameEpoch = ref(0)
const frameLoaded = ref(false)
const frameVisible = ref(false)
const pmsLoggedIn = ref(false)

let guideObserver: MutationObserver | null = null
let revealTimer: number | undefined

function cleanupRevealWatch() {
  guideObserver?.disconnect()
  guideObserver = null
  window.clearTimeout(revealTimer)
  revealTimer = undefined
}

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
  cleanupRevealWatch()
  frameLoaded.value = false
  frameVisible.value = false
  pmsLoggedIn.value = false
  pendingTab = frameTab.value = activeTab.value
  frameEpoch.value += 1
  void refreshBase()
}

function maskLegacyGuideAndReveal(frame: HTMLIFrameElement) {
  cleanupRevealWatch()
  try {
    const doc = frame.contentDocument
    if (!doc) {
      frameVisible.value = true
      return
    }
    if (!doc.querySelector('style[data-hotel-hide-guide]') && doc.head) {
      const style = doc.createElement('style')
      style.setAttribute('data-hotel-hide-guide', '1')
      style.textContent = '#guide { display: none !important; }'
      doc.head.appendChild(style)
    }
    const hasGuide = Boolean(doc.getElementById('guide'))
    const isReady = () => {
      const lobby = doc.getElementById('lobby')
      const rooms = doc.getElementById('rooms')
      return Boolean((lobby && !lobby.hidden) || (rooms && !rooms.hidden))
    }
    if (!hasGuide || isReady()) {
      frameVisible.value = true
      return
    }
    guideObserver = new MutationObserver(() => {
      if (isReady()) {
        cleanupRevealWatch()
        frameVisible.value = true
      }
    })
    const observeTargets = [doc.getElementById('lobby'), doc.getElementById('rooms')].filter(Boolean) as HTMLElement[]
    for (const el of observeTargets) {
      guideObserver.observe(el, { attributes: true, attributeFilter: ['hidden'] })
    }
    guideObserver.observe(doc.documentElement, { childList: true, subtree: true })
    revealTimer = window.setTimeout(() => {
      cleanupRevealWatch()
      frameVisible.value = true
    }, 2000)
  } catch {
    frameVisible.value = true
  }
}

function onFrameLoad(event: Event) {
  if (!pmsFrame.value || event.target !== pmsFrame.value) return
  frameLoaded.value = true
  maskLegacyGuideAndReveal(pmsFrame.value)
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
  setRefreshOverride(reloadIframe)
})

onActivated(() => {
  setRefreshOverride(reloadIframe)
})

onDeactivated(() => {
  setRefreshOverride(null)
})

onUnmounted(() => {
  cleanupRevealWatch()
  setRefreshOverride(null)
  window.removeEventListener('message', handleWindowMessage)
})
</script>

<template>
  <div class="flex min-h-0 flex-1 flex-col overflow-hidden bg-nanhu-paper">
    <div class="shrink-0 border-b border-nanhu-border/80 bg-white/90 backdrop-blur-sm">
      <div class="shell-width flex flex-wrap items-center justify-between gap-2.5 py-2.5">
        <nav
          aria-label="PMS 业务分栏"
          class="inline-flex max-w-full items-center gap-1 overflow-x-auto rounded-xl border border-[#dfe7e4] bg-[#f4f7f6] p-1"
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
            {{ activeSummary?.pms_summary.inventory_source === 'sandbox' ? 'PMS 沙箱' : activeSummary?.pms_summary.inventory_source === 'connected' ? '已接入房源' : '房源待核实' }} · {{ pmsOnline ? '在线' : '暂未连接' }}
            <template v-if="pmsOnline && pmsBridge?.claimed_count">
              · 接单 {{ pmsBridge.claimed_count }}
            </template>
          </span>

          <span v-if="activeSummary?.pms_summary.inventory_source === 'sandbox'" class="text-nanhu-ink-muted">VIP 仅为模拟迎宾标记</span>
          <HotelLookup />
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

    <div v-if="activeSummary && !pmsOnline" class="shell-width shrink-0 pt-3">
      <div class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 bg-amber-50/90 px-4 py-2.5 text-xs text-amber-900">
        <span class="inline-flex items-center gap-2 font-medium">
          <WifiOff class="h-4 w-4 text-amber-700" />
          酒店 PMS 房态服务当前离线，请确认服务已启动后重试。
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
        v-if="!frameVisible"
        class="pointer-events-none absolute inset-x-0 top-8 z-10 flex justify-center"
      >
        <span class="inline-flex items-center gap-2 rounded-full border border-nanhu-border bg-white px-4 py-1.5 text-xs text-nanhu-ink-muted shadow-sm">
          <span class="h-2 w-2 animate-pulse rounded-full bg-nanhu-jade" />
          正在载入酒店前台与房态系统...
        </span>
      </div>

      <iframe
        :key="frameEpoch"
        ref="pmsFrame"
        :src="pmsEmbedUrl"
        title="嘉兴南湖雷迪森酒店 PMS 业务系统"
        class="block h-full w-full flex-1 border-0 bg-nanhu-paper transition-opacity duration-200"
        :class="frameVisible ? 'opacity-100' : 'opacity-0'"
        @load="onFrameLoad"
      />
    </div>
  </div>
</template>
