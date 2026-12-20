<script setup lang="ts">
import {
  AlertOctagon, ArrowUpRight, Bell, Building2, CalendarClock, CircleUserRound,
  LayoutDashboard, LogOut, MonitorPlay, RefreshCw, ShieldCheck
} from 'lucide-vue-next'
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import HotelBrand from '@/components/HotelBrand.vue'
import RuntimeStatus from '@/components/RuntimeStatus.vue'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{
  wsConnected: boolean
  robotOnline: boolean
  unackedCount: number
  estopNotice: string
  lastUpdatedAt: string
  fullHeight?: boolean
  bleed?: boolean
}>()

const emit = defineEmits<{
  openAlerts: []
  openEstop: []
  refresh: []
}>()

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const navItems = [
  { name: '运营总览', shortName: '总览', to: '/', icon: LayoutDashboard },
  { name: '房态与业务', shortName: '房态', to: '/lobby', icon: Building2 },
  { name: '带路与安全', shortName: '带路', to: '/dispatch', icon: ShieldCheck },
  { name: '节目演出', shortName: '演出', to: '/programs', icon: CalendarClock }
]
const pageTitle = computed(() => navItems.find(item => item.to === route.path)?.name)

function handleLogout() {
  authStore.clearSession()
  router.push('/login')
}
</script>

<template>
  <div class="workspace min-h-screen" :class="{ 'workspace-studio': props.fullHeight, 'workspace-bleed': props.bleed }">
    <!-- Clean White Header aligned with Hotel PMS style -->
    <header class="sticky top-0 z-30 shrink-0 border-b border-nanhu-border bg-white text-nanhu-ink">
      <div class="shell-width flex h-[64px] items-center justify-between gap-3 lg:h-[70px]">
        <HotelBrand subtitle="" class="min-w-0 max-lg:hidden" />
        <HotelBrand compact subtitle="" class="min-w-0 lg:hidden" />

        <nav aria-label="主导航" class="hidden h-full items-stretch gap-5 lg:flex xl:gap-8">
          <RouterLink
            v-for="item in navItems" :key="item.to" :to="item.to"
            class="relative flex items-center gap-1.5 whitespace-nowrap border-b-[3px] border-transparent pt-[3px] text-[14px] font-medium text-[#627372] transition-colors hover:text-nanhu-jade"
            exact-active-class="current-page"
          >
            <component :is="item.icon" class="h-[16px] w-[16px]" />
            {{ item.name }}
            <span
              v-if="item.to === '/dispatch' && props.unackedCount"
              class="ml-0.5 inline-flex min-w-4 items-center justify-center rounded-full bg-nanhu-cinnabar px-1 text-[10px] font-semibold leading-4 text-white"
            >
              {{ props.unackedCount > 99 ? '99+' : props.unackedCount }}
            </span>
          </RouterLink>
        </nav>

        <div class="flex shrink-0 items-center gap-1 sm:gap-2">
          <span
            class="hidden items-center gap-1.5 text-xs font-medium xl:inline-flex"
            :class="props.wsConnected ? 'text-nanhu-jade' : 'text-amber-700'"
            role="status"
          >
            <span
              class="h-2 w-2 rounded-full"
              :class="props.wsConnected ? 'bg-[#159871] shadow-[0_0_0_3px_#ecf8f1]' : 'bg-amber-500'"
            />
            {{ props.wsConnected ? '系统在线' : '重连中' }}
          </span>

          <RouterLink
            to="/screen" target="_blank" rel="noopener"
            class="inline-flex h-9 items-center gap-1 whitespace-nowrap rounded-lg border border-[#d9e2df] bg-white px-2.5 text-xs font-medium text-nanhu-ink transition hover:border-[#88b5ab] hover:bg-[#f8fbfa]"
            title="新窗口打开大堂迎宾公屏"
          >
            <MonitorPlay class="h-3.5 w-3.5 text-nanhu-jade" />
            <span class="hidden sm:inline">大堂公屏</span>
            <ArrowUpRight class="h-3.5 w-3.5 text-nanhu-ink-muted" />
          </RouterLink>

          <button class="shell-action" aria-label="刷新数据" title="刷新数据" @click="emit('refresh')">
            <RefreshCw class="h-[17px] w-[17px]" />
          </button>

          <button class="shell-action relative" title="人工接手与安全告警" :aria-label="`查看告警，${props.unackedCount} 条待处理`" @click="emit('openAlerts')">
            <Bell class="h-[18px] w-[18px]" />
            <span v-if="props.unackedCount" class="absolute right-0.5 top-0.5 min-w-4 rounded-full bg-nanhu-cinnabar px-1 text-[10px] font-semibold leading-4 text-white">
              {{ props.unackedCount > 99 ? '99+' : props.unackedCount }}
            </span>
          </button>

          <button class="mx-0.5 inline-flex h-9 items-center gap-1.5 whitespace-nowrap rounded-lg bg-nanhu-cinnabar px-2.5 text-[13px] font-semibold text-white transition hover:bg-red-700 sm:px-3" @click="emit('openEstop')">
            <AlertOctagon class="h-4 w-4" />软急停
          </button>

          <div class="hidden items-center gap-1.5 rounded-lg border border-[#d9e2df] bg-white px-2.5 py-1.5 text-xs font-medium text-nanhu-jade xl:flex">
            <CircleUserRound class="h-4 w-4" />
            <span class="max-w-20 truncate">{{ authStore.username.value || '值班店长' }}</span>
          </div>

          <button class="shell-action" aria-label="退出登录" title="退出登录" @click="handleLogout">
            <LogOut class="h-[17px] w-[17px]" />
          </button>
        </div>
      </div>
    </header>
    <RuntimeStatus :connected="props.wsConnected" />

    <div v-if="props.estopNotice" role="alert" class="sticky top-[65px] z-20 shrink-0 border-b border-red-200 bg-red-50 py-2 text-sm font-semibold text-red-900 lg:top-[71px]">
      <p class="shell-width">{{ props.estopNotice }}</p>
    </div>
    <main :class="props.bleed ? 'w-full min-w-0 flex-1' : 'shell-width min-w-0 flex-1'">
      <div v-if="!props.bleed" class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 py-4 sm:py-5">
        <h1 class="text-xl font-semibold tracking-wide text-nanhu-ink sm:text-[24px]">{{ pageTitle }}</h1>
        <div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-nanhu-ink-muted sm:text-[13px]">
          <span v-if="route.path !== '/'" class="hidden border-r border-nanhu-border pr-3 sm:block">
            A3-Ultra {{ props.robotOnline ? '在线' : '离线' }}
          </span>
          <time v-if="props.lastUpdatedAt" :datetime="props.lastUpdatedAt" class="tabular-nums">
            北京时间 {{ props.lastUpdatedAt.replace('T', ' ').slice(0, 19) }}
          </time>
        </div>
      </div>
      <slot />
    </main>

    <nav aria-label="移动导航" class="mobile-nav fixed inset-x-0 bottom-0 z-30 grid grid-cols-4 border-t border-nanhu-border bg-white lg:hidden">
      <RouterLink
        v-for="item in navItems" :key="item.to" :to="item.to"
        class="relative flex flex-col items-center justify-center gap-1 py-2 text-xs text-nanhu-ink-muted"
        exact-active-class="current-page"
      >
        <component :is="item.icon" class="h-[19px] w-[19px]" />
        {{ item.shortName }}
        <span v-if="item.to === '/dispatch' && props.unackedCount" class="absolute right-1/4 top-1.5 h-2 w-2 rounded-full bg-nanhu-cinnabar" />
      </RouterLink>
    </nav>
  </div>
</template>

<style scoped>
.workspace { padding-bottom: calc(74px + env(safe-area-inset-bottom)); }
.shell-action { @apply inline-flex h-9 w-9 items-center justify-center rounded-lg text-[#45645e] transition hover:bg-[#edf5f2] hover:text-nanhu-jade; }
header .current-page { @apply border-nanhu-jade font-bold text-nanhu-jade; }
.mobile-nav { padding-bottom: env(safe-area-inset-bottom); }
.mobile-nav .current-page { @apply bg-nanhu-mist font-bold text-nanhu-jade; }
@media (max-width: 359px) {
  header :deep(.hotel-brand-badge) { display: none; }
  .shell-action { width: 32px; }
}
@media (min-width: 1024px) {
  .workspace { padding-bottom: 24px; }
  .workspace-studio { @apply flex h-screen flex-col overflow-hidden pb-4; }
  .workspace-studio.workspace-bleed { @apply pb-0; }
  .workspace-studio main { @apply flex min-h-0 flex-1 flex-col; }
}
</style>
