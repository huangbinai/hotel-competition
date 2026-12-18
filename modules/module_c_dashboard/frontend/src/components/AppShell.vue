<script setup lang="ts">
import {
  AlertOctagon, Bell, Building2, CalendarClock, CircleUserRound, LayoutDashboard,
  LogOut, MonitorPlay, RefreshCw, ShieldCheck, ArrowUpRight
} from 'lucide-vue-next'
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import HotelBrand from '@/components/HotelBrand.vue'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{
  wsConnected: boolean
  robotOnline: boolean
  unackedCount: number
  estopNotice: string
  lastUpdatedAt: string
  fullHeight?: boolean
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
  { name: '房态与大堂', shortName: '大堂', to: '/lobby', icon: Building2 },
  { name: '梯控与安全', shortName: '安全', to: '/security', icon: ShieldCheck },
  { name: '节目编排', shortName: '编排', to: '/programs', icon: CalendarClock },
  { name: '大堂公屏', shortName: '公屏', to: '/screen', icon: MonitorPlay }
]
const pageTitle = computed(() => navItems.find(item => item.to === route.path)?.name)

function handleLogout() {
  authStore.clearSession()
  router.push('/login')
}
</script>

<template>
  <div class="workspace min-h-screen" :class="{ 'workspace-studio': props.fullHeight }">
    <header class="sticky top-0 z-30 bg-nanhu-jade text-white">
      <div class="shell-width flex h-[60px] items-center justify-between gap-2 lg:h-[72px]">
        <HotelBrand light subtitle="LANDISON · NANHU" class="min-w-0 max-lg:hidden" />
        <HotelBrand light compact subtitle="LANDISON" class="min-w-0 lg:hidden" />
        <nav aria-label="主导航" class="hidden h-full items-stretch gap-4 lg:flex xl:gap-7">
          <RouterLink
            v-for="item in navItems" :key="item.to" :to="item.to"
            :target="item.to === '/screen' ? '_blank' : undefined" rel="noopener"
            class="flex items-center gap-1.5 whitespace-nowrap border-b-[3px] border-transparent pt-[3px] text-sm font-medium text-white/80 transition-colors hover:text-white"
            exact-active-class="current-page"
          >
            <component :is="item.icon" class="h-[17px] w-[17px]" />
            {{ item.name }}
            <ArrowUpRight v-if="item.to === '/screen'" class="-ml-1 h-3.5 w-3.5" />
          </RouterLink>
        </nav>
        <div class="flex shrink-0 items-center gap-0.5 sm:gap-1.5">
          <button class="shell-action" aria-label="刷新数据" title="刷新数据" @click="emit('refresh')">
            <RefreshCw class="h-[17px] w-[17px]" />
          </button>
          <button class="shell-action relative" title="人工接手与安全告警" :aria-label="`查看告警，${props.unackedCount} 条待处理`" @click="emit('openAlerts')">
            <Bell class="h-[19px] w-[19px]" />
            <span v-if="props.unackedCount" class="absolute -top-0.5 right-0 min-w-4 rounded-full bg-red-600 px-1 text-[11px] font-semibold leading-4 text-white">
              {{ props.unackedCount > 99 ? '99+' : props.unackedCount }}
            </span>
          </button>
          <button class="mx-1 inline-flex h-9 items-center gap-1.5 whitespace-nowrap rounded-lg bg-nanhu-cinnabar px-2.5 text-[13px] font-semibold text-white hover:bg-red-700 sm:mx-2 sm:px-3.5" @click="emit('openEstop')">
            <AlertOctagon class="h-4 w-4" />软急停
          </button>
          <div class="hidden items-center gap-2 border-l border-white/20 pl-4 text-sm xl:flex">
            <CircleUserRound class="h-5 w-5 text-nanhu-gold-light" />
            <span class="max-w-24 truncate">{{ authStore.username.value || '值班店长' }}</span>
          </div>
          <button class="shell-action" aria-label="退出登录" title="退出登录" @click="handleLogout">
            <LogOut class="h-[17px] w-[17px]" />
          </button>
        </div>
      </div>
    </header>

    <div v-if="props.estopNotice" role="alert" class="sticky top-[60px] z-20 shrink-0 border-b border-red-200 bg-red-50 py-2 text-sm font-semibold text-red-900 lg:top-[72px]">
      <p class="shell-width">{{ props.estopNotice }}</p>
    </div>
    <main class="shell-width min-w-0 flex-1">
      <div class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 py-4 sm:py-5">
        <h1 class="text-xl font-semibold tracking-wide text-nanhu-jade sm:text-2xl">{{ pageTitle }}</h1>
        <div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-nanhu-ink-muted sm:text-[13px]">
          <span v-if="route.path !== '/'" class="hidden border-r border-nanhu-border pr-3 sm:block">
            A3-Ultra {{ props.robotOnline ? '在线' : '离线' }}
          </span>
          <span class="inline-flex items-center gap-1.5" role="status">
            <span class="h-2 w-2 rounded-full" :class="props.wsConnected ? 'bg-emerald-600' : 'bg-amber-600'" />
            {{ props.wsConnected ? '实时同步' : '正在重连' }}
          </span>
          <time v-if="props.lastUpdatedAt" :datetime="props.lastUpdatedAt" class="tabular-nums">
            <span class="hidden sm:inline">上次更新 </span>{{ props.lastUpdatedAt.slice(11, 19) }}
          </time>
        </div>
      </div>
      <slot />
    </main>

    <nav aria-label="移动导航" class="mobile-nav fixed inset-x-0 bottom-0 z-30 grid grid-cols-5 border-t border-nanhu-border bg-white lg:hidden">
      <RouterLink
        v-for="item in navItems" :key="item.to" :to="item.to"
        :target="item.to === '/screen' ? '_blank' : undefined" rel="noopener"
        class="relative flex flex-col items-center justify-center gap-1 py-2 text-xs text-nanhu-ink-muted"
        exact-active-class="current-page"
      >
        <component :is="item.icon" class="h-[19px] w-[19px]" />
        {{ item.shortName }}
        <span v-if="item.to === '/security' && props.unackedCount" class="absolute right-1/4 top-1.5 h-2 w-2 rounded-full bg-nanhu-cinnabar" />
      </RouterLink>
    </nav>
  </div>
</template>

<style scoped>
.workspace { padding-bottom: calc(74px + env(safe-area-inset-bottom)); }
.shell-width { @apply mx-auto w-full max-w-[1480px] px-3 sm:px-6 xl:px-10; }
.shell-action { @apply inline-flex h-10 w-9 items-center justify-center rounded-lg text-white/90 transition hover:bg-white/10 hover:text-white sm:w-10; }
header .current-page { @apply border-nanhu-gold-light font-semibold text-nanhu-gold-light; }
.mobile-nav { padding-bottom: env(safe-area-inset-bottom); }
.mobile-nav .current-page { @apply bg-nanhu-mist font-bold text-nanhu-jade; }
@media (max-width: 359px) {
  header :deep(.hotel-brand-mark) { display: none; }
  .shell-action { width: 32px; }
}
@media (min-width: 1024px) {
  .workspace { padding-bottom: 28px; }
}
@media (min-width: 1024px) and (min-height: 700px) {
  .workspace-studio { @apply flex h-screen flex-col overflow-hidden pb-5; }
  .workspace-studio main { @apply flex min-h-0 flex-col; }
}
</style>
