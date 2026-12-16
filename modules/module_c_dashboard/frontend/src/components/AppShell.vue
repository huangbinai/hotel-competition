<script setup lang="ts">
import {
  Activity,
  AlertOctagon,
  Bell,
  CalendarClock,
  LayoutDashboard,
  LogOut,
  MonitorPlay,
  RefreshCw,
  Wifi,
  WifiOff
} from 'lucide-vue-next'
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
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
  { name: '服务看板', to: '/', icon: LayoutDashboard, active: route.path === '/' },
  { name: '节目编排', to: '/programs', icon: CalendarClock, active: route.path.startsWith('/programs') },
  { name: '大堂大屏', to: '/screen', icon: MonitorPlay, active: route.path.startsWith('/screen') }
])

function handleLogout() {
  authStore.clearSession()
  router.push('/login')
}
</script>

<template>
  <div class="min-h-screen bg-slate-50 text-slate-900 lg:flex">
    <!-- PC Left Sidebar -->
    <aside class="hidden lg:flex lg:w-64 lg:shrink-0 lg:flex-col lg:bg-brand-navy lg:text-slate-100">
      <div class="flex items-center gap-3 border-b border-slate-800 px-5 py-5">
        <div
          class="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-brand-gold/20 text-brand-gold ring-1 ring-brand-gold/40"
        >
          <Activity class="h-5 w-5" />
        </div>
        <div class="min-w-0">
          <p class="truncate text-sm font-semibold tracking-wide text-white">南湖雷迪森酒店</p>
          <p class="truncate text-[11px] text-brand-gold">A3-Ultra 智能迎宾中枢</p>
        </div>
      </div>

      <nav class="flex-1 space-y-1.5 px-3 py-4">
        <RouterLink
          v-for="item in navItems"
          :key="item.to"
          :to="item.to"
          class="flex items-center gap-3 rounded-xl px-3.5 py-2.5 text-sm font-medium transition"
          :class="
            item.active
              ? 'bg-brand-gold/15 text-brand-gold ring-1 ring-brand-gold/30'
              : 'text-slate-300 hover:bg-slate-800/70 hover:text-white'
          "
        >
          <component :is="item.icon" class="h-4 w-4 shrink-0" />
          <span>{{ item.name }}</span>
          <span
            v-if="item.to === '/programs'"
            class="ml-auto rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400"
          >
            P2
          </span>
        </RouterLink>
      </nav>

      <div class="border-t border-slate-800 p-4 text-xs text-slate-400">
        <div class="flex items-center justify-between">
          <span>店长端账号</span>
          <span class="font-medium text-slate-200">{{ authStore.username.value || 'manager' }}</span>
        </div>
        <button
          type="button"
          class="mt-3 flex w-full items-center justify-center gap-2 rounded-xl border border-slate-700 bg-slate-800/60 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800"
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
      <header class="sticky top-0 z-30 border-b border-slate-200 bg-white/95 backdrop-blur">
        <div class="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-2 px-3 py-2.5 sm:px-6 sm:py-3">
          <div class="flex min-w-0 items-center gap-2.5">
            <div class="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-brand-navy text-brand-gold lg:hidden">
              <Activity class="h-4 w-4" />
            </div>
            <div class="min-w-0">
              <h1 class="truncate text-sm font-semibold text-slate-900 sm:text-base">
                {{ route.path.startsWith('/programs') ? 'P2 节目单编排（预览）' : '店长端服务与运维看板' }}
              </h1>
              <div class="flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                <span class="inline-flex items-center gap-1">
                  <component
                    :is="props.wsConnected ? Wifi : WifiOff"
                    class="h-3 w-3"
                    :class="props.wsConnected ? 'text-emerald-600' : 'text-amber-600'"
                  />
                  {{ props.wsConnected ? 'WS 实时在线' : 'WS 重连中' }}
                </span>
                <span class="hidden sm:inline">·</span>
                <span class="hidden sm:inline">
                  机器人:
                  <strong :class="props.robotOnline ? 'text-emerald-600' : 'text-slate-600'">
                    {{ props.robotOnline ? 'A3-Ultra 在线' : '离线待连' }}
                  </strong>
                </span>
                <span v-if="props.lastUpdatedAt" class="hidden md:inline tabular-nums">
                  · 更新于 {{ props.lastUpdatedAt.replace('T', ' ').slice(0, 19) }}
                </span>
              </div>
            </div>
          </div>

          <div class="flex items-center gap-2">
            <button
              type="button"
              class="hidden sm:inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
              title="立即刷新"
              @click="emit('refresh')"
            >
              <RefreshCw class="h-3.5 w-3.5" />
              <span>刷新</span>
            </button>

            <!-- Alert Bell -->
            <button
              type="button"
              aria-label="打开人工接手告警抽屉"
              class="relative inline-flex items-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-semibold transition"
              :class="
                props.unackedCount > 0
                  ? 'border-red-200 bg-red-50 text-red-700 hover:bg-red-100'
                  : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
              "
              @click="emit('openAlerts')"
            >
              <Bell class="h-4 w-4" :class="props.unackedCount > 0 ? 'animate-bounce text-red-600' : ''" />
              <span class="hidden sm:inline">人工告警</span>
              <span
                v-if="props.unackedCount > 0"
                class="inline-flex min-w-[1.25rem] items-center justify-center rounded-full bg-red-600 px-1.5 py-0.5 text-[11px] font-bold leading-none text-white tabular-nums"
              >
                {{ props.unackedCount }}
              </span>
            </button>

            <!-- Prominent E-STOP Button -->
            <button
              type="button"
              class="inline-flex items-center gap-1.5 rounded-xl bg-red-600 px-3 py-2 text-xs font-bold tracking-wide text-white shadow-sm hover:bg-red-700 active:scale-[0.98]"
              @click="emit('openEstop')"
            >
              <AlertOctagon class="h-4 w-4 shrink-0" />
              <span>软急停</span>
            </button>

            <button
              type="button"
              class="inline-flex rounded-xl border border-slate-200 p-2 text-slate-500 hover:bg-slate-100 lg:hidden"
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
      class="fixed inset-x-0 bottom-0 z-30 grid grid-cols-3 border-t border-slate-200 bg-white/95 backdrop-blur lg:hidden"
    >
      <RouterLink
        v-for="item in navItems"
        :key="item.to"
        :to="item.to"
        class="flex flex-col items-center justify-center gap-1 py-2.5 text-[11px] font-medium transition"
        :class="item.active ? 'text-brand-gold-dark' : 'text-slate-500'"
      >
        <component :is="item.icon" class="h-4 w-4" />
        <span>{{ item.name }}</span>
      </RouterLink>
    </nav>
  </div>
</template>
