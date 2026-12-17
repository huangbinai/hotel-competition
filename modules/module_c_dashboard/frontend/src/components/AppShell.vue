<script setup lang="ts">
import {
  AlertOctagon,
  Bell,
  CalendarClock,
  LayoutDashboard,
  LogOut,
  MapPin,
  MonitorPlay,
  RefreshCw,
  Wifi,
  WifiOff
} from 'lucide-vue-next'
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import nanhuLandscape from '@/assets/nanhu-landscape.svg'
import HotelBrand from '@/components/HotelBrand.vue'
import { HOTEL_PROFILE } from '@/data/hotelCatalog'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{
  wsConnected: boolean
  robotOnline: boolean
  unackedCount: number
  lastUpdatedAt: string
}>()

const emit = defineEmits<{
  openAlerts: []
  openEstop: []
  refresh: []
}>()

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const navItems = computed(() => [
  { name: '服务与态势总览', shortName: '服务看板', to: '/', icon: LayoutDashboard, active: route.path === '/' },
  {
    name: '大堂节目编排',
    shortName: '节目编排',
    to: '/programs',
    icon: CalendarClock,
    active: route.path.startsWith('/programs'),
    badge: '盛典'
  },
  {
    name: '大堂迎宾大屏',
    shortName: '大堂大屏',
    to: '/screen',
    icon: MonitorPlay,
    active: route.path.startsWith('/screen'),
    badge: '公屏'
  }
])

function handleLogout() {
  authStore.clearSession()
  router.push('/login')
}
</script>

<template>
  <div class="min-h-screen bg-nanhu-paper text-nanhu-ink lg:flex">
    <!-- PC Left Sidebar -->
    <aside class="nanhu-lattice-dark relative hidden overflow-hidden lg:flex lg:w-64 lg:shrink-0 lg:flex-col lg:bg-nanhu-jade lg:text-nanhu-ivory">
      <img
        :src="nanhuLandscape"
        alt=""
        aria-hidden="true"
        class="pointer-events-none absolute inset-x-0 bottom-0 h-52 w-full object-cover object-bottom opacity-20 mix-blend-luminosity"
      />
      <div class="pointer-events-none absolute inset-x-0 bottom-0 h-60 bg-gradient-to-t from-nanhu-jade-deep via-nanhu-jade/85 to-transparent" />

      <div class="relative z-10 border-b border-nanhu-gold/20 px-5 py-5">
        <HotelBrand light subtitle="LANDISON · NANHU" />
        <div class="mt-3 h-px w-full bg-gradient-to-r from-nanhu-gold/50 via-nanhu-gold/15 to-transparent" />
      </div>

      <nav class="relative z-10 flex-1 space-y-1.5 px-3 py-4">
        <RouterLink
          v-for="item in navItems"
          :key="item.to"
          :to="item.to"
          class="group relative flex items-center gap-3 rounded-xl px-3.5 py-2.5 text-sm font-medium transition"
          :class="
            item.active
              ? 'bg-nanhu-gold/15 text-nanhu-gold-light ring-1 ring-nanhu-gold/35 shadow-sm'
              : 'text-nanhu-celadon/85 hover:bg-nanhu-jade-mid/70 hover:text-white'
          "
        >
          <span
            v-if="item.active"
            class="absolute left-0 top-2 bottom-2 w-1 rounded-r-full bg-nanhu-gold-light"
          />
          <component :is="item.icon" class="h-4 w-4 shrink-0" />
          <span class="truncate">{{ item.name }}</span>
          <span
            v-if="item.badge"
            class="ml-auto rounded border border-nanhu-gold/25 bg-nanhu-jade-deep/60 px-1.5 py-0.5 text-[10px] font-medium text-nanhu-gold-light/90"
          >
            {{ item.badge }}
          </span>
        </RouterLink>
      </nav>

      <!-- Hotel Location & Duty Micro Card -->
      <div class="relative z-10 mx-3 mb-3 rounded-xl border border-nanhu-gold/20 bg-nanhu-jade-deep/70 p-3 text-[11px] backdrop-blur-sm">
        <div class="flex items-center justify-between gap-2">
          <span class="text-nanhu-celadon/80">A3-Ultra 礼宾执勤</span>
          <span class="inline-flex items-center gap-1.5 font-semibold" :class="props.robotOnline ? 'text-emerald-300' : 'text-nanhu-gold-light'">
            <span
              class="h-2 w-2 rounded-full"
              :class="props.robotOnline ? 'bg-emerald-400 animate-pulse' : 'bg-nanhu-gold/60'"
            />
            {{ props.robotOnline ? '在线值守' : '待连待命' }}
          </span>
        </div>
        <p class="mt-2 flex items-start gap-1.5 text-[11px] leading-snug text-nanhu-celadon/75">
          <MapPin class="mt-0.5 h-3 w-3 shrink-0 text-nanhu-gold-light" />
          <span>{{ HOTEL_PROFILE.address }}</span>
        </p>
      </div>

      <div class="relative z-10 border-t border-nanhu-gold/20 p-4 text-xs text-nanhu-celadon/80">
        <div class="flex items-center justify-between">
          <span>值班店长</span>
          <span class="font-semibold text-nanhu-gold-light">{{ authStore.username.value || 'manager' }}</span>
        </div>
        <button
          type="button"
          class="mt-3 flex w-full items-center justify-center gap-2 rounded-xl border border-nanhu-gold/25 bg-nanhu-jade-mid/60 px-3 py-2 text-xs font-medium text-nanhu-ivory transition hover:bg-nanhu-jade-mid"
          @click="handleLogout"
        >
          <LogOut class="h-3.5 w-3.5" />
          退出登录
        </button>
      </div>
    </aside>

    <!-- Main Column -->
    <div class="flex min-w-0 flex-1 flex-col pb-20 lg:pb-0">
      <!-- Sticky Top Bar -->
      <header class="sticky top-0 z-30 border-b border-nanhu-border bg-nanhu-ivory/95 backdrop-blur">
        <div class="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-2 px-3 py-2.5 sm:px-6 sm:py-3">
          <div class="flex min-w-0 items-center gap-3">
            <HotelBrand compact subtitle="LANDISON · NANHU" class="lg:hidden" />
            <div class="min-w-0">
              <h1 class="hidden truncate font-serif text-base font-bold tracking-wide text-nanhu-jade lg:block">
                {{ route.path.startsWith('/programs') ? '大堂盛典与迎宾节目单编排' : '嘉兴南湖雷迪森酒店 · 店长端服务与运维看板' }}
              </h1>
              <div class="flex flex-wrap items-center gap-2 text-[11px] text-nanhu-ink-muted">
                <span class="inline-flex items-center gap-1 rounded-full border border-nanhu-border bg-white px-2 py-0.5">
                  <component
                    :is="props.wsConnected ? Wifi : WifiOff"
                    class="h-3 w-3"
                    :class="props.wsConnected ? 'text-emerald-600' : 'text-nanhu-gold-dark'"
                  />
                  {{ props.wsConnected ? '中枢实时在线' : '连接重连中' }}
                </span>
                <span class="hidden sm:inline-flex items-center gap-1 rounded-full border border-nanhu-border bg-white px-2 py-0.5">
                  <span
                    class="h-1.5 w-1.5 rounded-full"
                    :class="props.robotOnline ? 'bg-emerald-500' : 'bg-nanhu-ink-subtle'"
                  />
                  <strong class="font-medium" :class="props.robotOnline ? 'text-emerald-700' : 'text-nanhu-ink-muted'">
                    {{ props.robotOnline ? 'A3-Ultra 在岗' : 'A3-Ultra 离线待连' }}
                  </strong>
                </span>
                <span v-if="props.lastUpdatedAt" class="hidden md:inline tabular-nums text-nanhu-ink-subtle">
                  同步于 {{ props.lastUpdatedAt.replace('T', ' ').slice(0, 19) }}
                </span>
              </div>
            </div>
          </div>

          <div class="flex items-center gap-2">
            <button
              type="button"
              class="hidden sm:inline-flex items-center gap-1.5 rounded-xl border border-nanhu-border bg-white px-3 py-2 text-xs font-medium text-nanhu-jade transition hover:border-nanhu-gold/50 hover:bg-nanhu-gold-wash/40"
              title="立即刷新"
              @click="emit('refresh')"
            >
              <RefreshCw class="h-3.5 w-3.5 text-nanhu-gold-dark" />
              <span>刷新</span>
            </button>

            <!-- Alert Bell -->
            <button
              type="button"
              aria-label="打开人工接手告警抽屉"
              class="relative inline-flex items-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-semibold transition"
              :class="
                props.unackedCount > 0
                  ? 'border-nanhu-cinnabar/40 bg-nanhu-cinnabar-wash text-nanhu-cinnabar hover:bg-red-100/80'
                  : 'border-nanhu-border bg-white text-nanhu-jade hover:border-nanhu-gold/50 hover:bg-nanhu-gold-wash/40'
              "
              @click="emit('openAlerts')"
            >
              <Bell class="h-4 w-4" :class="props.unackedCount > 0 ? 'animate-bounce text-nanhu-cinnabar' : 'text-nanhu-gold-dark'" />
              <span class="hidden sm:inline">人工告警</span>
              <span
                v-if="props.unackedCount > 0"
                class="inline-flex min-w-[1.25rem] items-center justify-center rounded-full bg-nanhu-cinnabar px-1.5 py-0.5 text-[11px] font-bold leading-none text-white tabular-nums"
              >
                {{ props.unackedCount }}
              </span>
            </button>

            <!-- Prominent E-STOP Button -->
            <button
              type="button"
              class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-cinnabar px-3 py-2 text-xs font-bold tracking-wide text-white shadow-sm transition hover:bg-red-700 active:scale-[0.98]"
              @click="emit('openEstop')"
            >
              <AlertOctagon class="h-4 w-4 shrink-0" />
              <span>软急停</span>
            </button>

            <button
              type="button"
              class="inline-flex rounded-xl border border-nanhu-border bg-white p-2 text-nanhu-ink-muted hover:bg-nanhu-mist lg:hidden"
              title="退出登录"
              @click="handleLogout"
            >
              <LogOut class="h-4 w-4" />
            </button>
          </div>
        </div>
      </header>

      <!-- Page Slot -->
      <main class="mx-auto w-full max-w-7xl flex-1 px-3 py-4 sm:px-6 sm:py-6">
        <slot />
      </main>
    </div>

    <!-- Mobile Bottom Navigation -->
    <nav
      class="fixed inset-x-0 bottom-0 z-30 grid grid-cols-3 border-t border-nanhu-border bg-nanhu-ivory/95 backdrop-blur lg:hidden"
    >
      <RouterLink
        v-for="item in navItems"
        :key="item.to"
        :to="item.to"
        class="flex flex-col items-center justify-center gap-1 py-2.5 text-[11px] font-medium transition"
        :class="item.active ? 'text-nanhu-jade font-semibold' : 'text-nanhu-ink-muted'"
      >
        <component :is="item.icon" class="h-4 w-4" :class="item.active ? 'text-nanhu-gold-dark' : ''" />
        <span>{{ item.shortName }}</span>
      </RouterLink>
    </nav>
  </div>
</template>
