<script setup lang="ts">
import {
  AlertOctagon, AlertTriangle, Bell, Building2, CalendarClock,
  CheckCircle2, ChevronDown, CircleUserRound, LayoutDashboard, LogOut,
  RefreshCw, ShieldCheck
} from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import HotelBrand from '@/components/HotelBrand.vue'
import RuntimeStatus from '@/components/RuntimeStatus.vue'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{
  wsConnected: boolean
  robotOnline: boolean
  unackedCount: number
  estopNotice: string
  unlockLoading?: boolean
  lastUpdatedAt: string
  observeOnly?: boolean
  toastMsg?: { ok: boolean; text: string } | null
  fullHeight?: boolean
  bleed?: boolean
}>()

const emit = defineEmits<{
  openAlerts: []
  openEstop: []
  unlockSafety: []
  refresh: []
}>()

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const userMenuOpen = ref(false)
const userMenuEl = ref<HTMLElement | null>(null)

const navItems = [
  { name: '运营总览', shortName: '总览', to: '/', icon: LayoutDashboard },
  { name: '房态与业务', shortName: '房态', to: '/lobby', icon: Building2 },
  { name: '带路与安全', shortName: '带路', to: '/dispatch', icon: ShieldCheck },
  { name: '节目演出', shortName: '演出', to: '/programs', icon: CalendarClock }
]
const pageTitle = computed(() => navItems.find(item => item.to === route.path)?.name)

function handleLogout() {
  userMenuOpen.value = false
  authStore.clearSession()
  router.push('/login')
}

function handleDocumentClick(event: MouseEvent) {
  if (!userMenuOpen.value || !userMenuEl.value) return
  if (!userMenuEl.value.contains(event.target as Node)) userMenuOpen.value = false
}

function handleKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && userMenuOpen.value) userMenuOpen.value = false
}

onMounted(() => {
  document.addEventListener('click', handleDocumentClick)
  document.addEventListener('keydown', handleKeydown)
})

onBeforeUnmount(() => {
  document.removeEventListener('click', handleDocumentClick)
  document.removeEventListener('keydown', handleKeydown)
})
</script>

<template>
  <div class="workspace min-h-screen" :class="{ 'workspace-studio': props.fullHeight, 'workspace-bleed': props.bleed }">
    <header class="sticky top-0 z-30 shrink-0 border-b border-nanhu-border/90 bg-white/95 text-nanhu-ink backdrop-blur-md">
      <div class="shell-width flex h-[64px] items-center justify-between gap-2.5 lg:h-[68px]">
        <HotelBrand subtitle="" class="min-w-0 max-lg:hidden" />
        <HotelBrand compact subtitle="" class="min-w-0 lg:hidden" />

        <nav aria-label="主导航" class="hidden h-full items-stretch gap-5 lg:flex xl:gap-8">
          <RouterLink
            v-for="item in navItems" :key="item.to" :to="item.to"
            class="relative flex items-center gap-1.5 whitespace-nowrap border-b-[3px] border-transparent pt-[3px] text-[14px] font-medium text-[#5e7170] transition-colors hover:text-nanhu-jade"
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

        <div class="flex shrink-0 items-center gap-1 sm:gap-1.5">
          <RuntimeStatus :connected="props.wsConnected" :observe-only="props.observeOnly" />

          <span class="mx-1 hidden h-5 w-px bg-nanhu-border xl:block" aria-hidden="true" />

          <button class="shell-action" aria-label="刷新数据" title="刷新数据" @click="emit('refresh')">
            <RefreshCw class="h-[16px] w-[16px]" />
          </button>

          <button
            class="shell-action relative"
            title="人工接手与安全告警"
            :aria-label="`查看告警，${props.unackedCount} 条待处理`"
            @click="emit('openAlerts')"
          >
            <Bell class="h-[17px] w-[17px]" />
            <span
              v-if="props.unackedCount"
              class="absolute right-0.5 top-0.5 min-w-4 rounded-full bg-nanhu-cinnabar px-1 text-[10px] font-semibold leading-4 text-white"
            >
              {{ props.unackedCount > 99 ? '99+' : props.unackedCount }}
            </span>
          </button>

          <button
            class="mx-0.5 inline-flex h-8 items-center gap-1.5 whitespace-nowrap rounded-lg bg-nanhu-cinnabar px-2.5 text-xs font-semibold text-white shadow-[0_1px_2px_rgba(184,70,56,0.22)] transition hover:bg-red-700 sm:px-3"
            @click="emit('openEstop')"
          >
            <AlertOctagon class="h-3.5 w-3.5" />软急停
          </button>

          <div ref="userMenuEl" class="relative ml-0.5">
            <button
              type="button"
              :aria-expanded="userMenuOpen"
              aria-haspopup="menu"
              aria-label="账号菜单"
              class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#d9e2df] bg-white px-2 text-xs font-medium text-nanhu-jade transition hover:border-nanhu-jade/40 hover:bg-[#f6faf8] xl:px-2.5"
              @click="userMenuOpen = !userMenuOpen"
            >
              <CircleUserRound class="h-4 w-4 shrink-0" />
              <span class="hidden max-w-20 truncate xl:inline">{{ authStore.username.value || '值班店长' }}</span>
              <ChevronDown class="hidden h-3 w-3 opacity-65 transition-transform xl:inline" :class="userMenuOpen ? 'rotate-180' : ''" />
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
                v-if="userMenuOpen"
                role="menu"
                class="absolute right-0 top-[calc(100%+8px)] z-50 w-52 rounded-2xl border border-nanhu-border bg-white p-2 shadow-[0_14px_38px_-12px_rgba(12,65,62,0.22)]"
              >
                <div class="border-b border-nanhu-border px-3 py-2">
                  <p class="truncate text-xs font-semibold text-nanhu-ink">{{ authStore.username.value || '值班店长' }}</p>
                  <p class="mt-0.5 text-[11px] text-nanhu-ink-muted">酒店运营管理端</p>
                </div>
                <button
                  type="button"
                  role="menuitem"
                  aria-label="退出登录"
                  class="mt-1 flex w-full items-center gap-2 rounded-xl px-3 py-2 text-xs font-medium text-nanhu-cinnabar transition hover:bg-nanhu-cinnabar-wash"
                  @click="handleLogout"
                >
                  <LogOut class="h-3.5 w-3.5" />
                  退出登录
                </button>
              </div>
            </Transition>
          </div>
        </div>
      </div>
    </header>

    <div
      v-if="props.estopNotice"
      role="alert"
      class="sticky top-[64px] z-20 shrink-0 border-b border-red-200 bg-red-50/95 py-2.5 text-sm font-semibold text-red-900 shadow-sm backdrop-blur-sm lg:top-[68px]"
    >
      <div class="shell-width flex flex-wrap items-center justify-between gap-3">
        <p class="flex items-center gap-2">
          <AlertOctagon class="h-4 w-4 shrink-0 text-red-600" />
          <span>{{ props.estopNotice }}</span>
        </p>
        <button
          type="button"
          :disabled="props.unlockLoading"
          class="shrink-0 rounded-lg border border-red-300 bg-white px-3 py-1 text-xs font-semibold text-red-700 shadow-sm transition hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-50"
          @click="emit('unlockSafety')"
        >
          {{ props.unlockLoading ? '解锁中…' : '解除安全锁定' }}
        </button>
      </div>
    </div>

    <main :class="props.bleed ? 'flex w-full min-w-0 flex-1 flex-col' : 'shell-width min-w-0 flex-1'">
      <div v-if="!props.bleed" class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 py-4 sm:py-5">
        <h1 class="text-xl font-semibold tracking-wide text-nanhu-ink sm:text-[23px]">{{ pageTitle }}</h1>
        <div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-nanhu-ink-muted sm:text-[13px]">
          <span v-if="route.path !== '/'" class="hidden border-r border-nanhu-border pr-3 sm:block">
            A3-Ultra {{ props.robotOnline ? '在线' : '离线' }}
          </span>
          <time v-if="props.lastUpdatedAt" :datetime="props.lastUpdatedAt" class="tabular-nums">
            更新于 {{ props.lastUpdatedAt.replace('T', ' ').slice(0, 19) }}
          </time>
        </div>
      </div>
      <slot />
    </main>

    <Transition
      enter-active-class="transition duration-200 ease-out"
      enter-from-class="translate-y-2 opacity-0"
      enter-to-class="translate-y-0 opacity-100"
      leave-active-class="transition duration-150 ease-in"
      leave-from-class="translate-y-0 opacity-100"
      leave-to-class="translate-y-1 opacity-0"
    >
      <div
        v-if="props.toastMsg"
        role="status"
        class="fixed bottom-20 right-4 z-50 flex max-w-[calc(100vw-2rem)] items-center gap-2 rounded-xl border px-4 py-2.5 text-xs font-medium shadow-[0_12px_28px_-10px_rgba(12,65,62,0.22)] lg:bottom-6 lg:right-6"
        :class="
          props.toastMsg.ok
            ? 'border-nanhu-jade/25 bg-white text-nanhu-jade'
            : 'border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
        "
      >
        <component :is="props.toastMsg.ok ? CheckCircle2 : AlertTriangle" class="h-4 w-4 shrink-0" />
        <span>{{ props.toastMsg.text }}</span>
      </div>
    </Transition>

    <nav aria-label="移动导航" class="mobile-nav fixed inset-x-0 bottom-0 z-30 grid grid-cols-4 border-t border-nanhu-border bg-white/95 backdrop-blur-md lg:hidden">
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
.workspace-studio {
  @apply flex h-dvh flex-col overflow-hidden;
  padding-bottom: calc(58px + env(safe-area-inset-bottom));
}
.workspace-studio main { @apply flex min-h-0 flex-1 flex-col; }
.shell-action { @apply inline-flex h-8 w-8 items-center justify-center rounded-lg text-[#45645e] transition hover:bg-[#edf5f2] hover:text-nanhu-jade; }
header .current-page { @apply border-nanhu-jade font-semibold text-nanhu-jade; }
.mobile-nav { padding-bottom: env(safe-area-inset-bottom); }
.mobile-nav .current-page { @apply bg-nanhu-mist font-semibold text-nanhu-jade; }
@media (max-width: 359px) {
  header :deep(.hotel-brand-badge) { display: none; }
  .shell-action { width: 30px; }
}
@media (min-width: 1024px) {
  .workspace { padding-bottom: 28px; }
  .workspace-studio { @apply pb-4; }
  .workspace-studio.workspace-bleed { @apply pb-0; }
}
</style>
