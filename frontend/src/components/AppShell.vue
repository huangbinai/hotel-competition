<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import {
  LayoutDashboard,
  Navigation,
  Music,
  Building2,
  Terminal,
  PauseCircle,
  PlayCircle,
  MicOff,
  Mic,
  OctagonAlert,
  ShieldCheck
} from 'lucide-vue-next'
import { api } from '@/services/api'
import { useBotState } from '@/composables/useBotState'

const route = useRoute()
const { health, snapshot, wsConnected, toastMessage, toastTone, refreshAll, showToast } = useBotState()

const navItems = [
  { to: '/', label: '总览', icon: LayoutDashboard },
  { to: '/dispatch', label: '派发与安全', icon: Navigation },
  { to: '/programs', label: '节目单与动作', icon: Music },
  { to: '/pms', label: 'PMS 前台', icon: Building2 },
  { to: '/debug', label: '调试与日志', icon: Terminal }
]

const motionPaused = computed(() => Boolean(health.value?.motion_paused ?? snapshot.motion_paused))
const voiceMuted = computed(() => Boolean(health.value?.proactive_muted ?? snapshot.proactive_muted))
const telemetry = computed(() => (snapshot.robot_telemetry as Record<string, unknown> | undefined) ?? {})
const battery = computed(() => telemetry.value.battery_pct ?? '--')
const floor = computed(() => ((telemetry.value.pose as Record<string, unknown> | undefined)?.floor as string) ?? '--')
const estopActive = computed(() => Boolean(telemetry.value.estop))

async function toggleMotionPause() {
  const next = !motionPaused.value
  try {
    await api.setMotionPause(next, next ? '顶栏手动暂停运动' : '')
    showToast(next ? '已暂停所有运动（TTS 与取消仍可用）' : '已恢复运动使能', next ? 'warn' : 'info')
    await refreshAll()
  } catch (err) {
    showToast(String(err), 'error')
  }
}

async function toggleMute() {
  const next = !voiceMuted.value
  try {
    await api.setVoiceMute(next)
    showToast(next ? '已静音主动语音对话' : '已恢复语音对话', 'info')
    await refreshAll()
  } catch (err) {
    showToast(String(err), 'error')
  }
}

async function handleEstop() {
  if (!window.confirm('确认触发机器人紧急急停？将立即停止节目单并锁定运动。')) return
  try {
    await api.estop('看板顶栏紧急急停')
    showToast('已触发紧急急停并锁定运动', 'error')
    await refreshAll()
  } catch (err) {
    showToast(String(err), 'error')
  }
}

async function handleUnlock() {
  try {
    await api.unlock('看板手动解除急停')
    showToast('已解除急停与暂停状态', 'info')
    await refreshAll()
  } catch (err) {
    showToast(String(err), 'error')
  }
}
</script>

<template>
  <div class="min-h-screen flex flex-col bg-slate-50 text-slate-900">
    <header class="sticky top-0 z-30 bg-white border-b border-slate-200 shadow-sm">
      <div class="max-w-7xl mx-auto px-4 py-3 flex flex-wrap items-center justify-between gap-3">
        <div class="flex items-center gap-3">
          <div class="h-9 w-9 rounded-lg bg-amber-600 text-white flex items-center justify-center font-bold">
            V2
          </div>
          <div>
            <h1 class="text-base font-semibold leading-tight">嘉兴南湖雷迪森酒店 · 机器人总控台</h1>
            <div class="flex items-center gap-2 text-xs text-slate-500 mt-0.5">
              <span
                class="px-1.5 py-0.5 rounded font-medium"
                :class="health?.mock ? 'bg-indigo-100 text-indigo-700' : 'bg-emerald-100 text-emerald-700'"
              >
                {{ health?.mock ? '离线 MOCK' : '真机 HDU' }}
              </span>
              <span>电量 {{ battery }}%</span>
              <span>楼层 {{ floor }}</span>
              <span :class="wsConnected ? 'text-emerald-600' : 'text-amber-600'">
                ● {{ wsConnected ? '实时在线' : '重连中' }}
              </span>
            </div>
          </div>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <button
            data-testid="toggle-motion-pause"
            @click="toggleMotionPause"
            class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm font-medium transition"
            :class="
              motionPaused
                ? 'bg-amber-500 text-white hover:bg-amber-600'
                : 'bg-slate-100 text-slate-800 hover:bg-slate-200'
            "
          >
            <PlayCircle v-if="motionPaused" class="w-4 h-4" />
            <PauseCircle v-else class="w-4 h-4" />
            {{ motionPaused ? '恢复运动' : '暂停运动' }}
          </button>

          <button
            data-testid="toggle-voice-mute"
            @click="toggleMute"
            class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm font-medium transition"
            :class="
              voiceMuted
                ? 'bg-slate-700 text-white hover:bg-slate-800'
                : 'bg-slate-100 text-slate-800 hover:bg-slate-200'
            "
          >
            <MicOff v-if="voiceMuted" class="w-4 h-4" />
            <Mic v-else class="w-4 h-4" />
            {{ voiceMuted ? '取消静音' : '语音静音' }}
          </button>

          <button
            v-if="estopActive"
            @click="handleUnlock"
            class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm font-medium bg-emerald-600 text-white hover:bg-emerald-700"
          >
            <ShieldCheck class="w-4 h-4" />
            解除急停
          </button>
          <button
            v-else
            @click="handleEstop"
            class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm font-medium bg-red-600 text-white hover:bg-red-700"
          >
            <OctagonAlert class="w-4 h-4" />
            紧急急停
          </button>
        </div>
      </div>

      <nav class="max-w-7xl mx-auto px-4 flex gap-1 overflow-x-auto border-t border-slate-100">
        <RouterLink
          v-for="item in navItems"
          :key="item.to"
          :to="item.to"
          class="inline-flex items-center gap-1.5 px-3.5 py-2.5 text-sm font-medium border-b-2 transition whitespace-nowrap"
          :class="
            route.path === item.to
              ? 'border-amber-600 text-amber-700'
              : 'border-transparent text-slate-600 hover:text-slate-900 hover:border-slate-300'
          "
        >
          <component :is="item.icon" class="w-4 h-4" />
          {{ item.label }}
        </RouterLink>
      </nav>
    </header>

    <div
      v-if="motionPaused || estopActive"
      class="bg-red-50 border-b border-red-200 px-4 py-2 text-center text-sm text-red-800 font-medium"
    >
      {{ estopActive ? '当前处于紧急急停状态，所有物理运动已被硬件/软件锁定。' : '当前已开启「暂停运动」，所有导航与动作均被拦截（语音播报与取消仍可用）。' }}
    </div>

    <div v-if="toastMessage" class="fixed bottom-4 right-4 z-50">
      <div
        class="px-4 py-2.5 rounded-lg shadow-lg text-sm font-medium text-white"
        :class="
          toastTone === 'error' ? 'bg-red-600' : toastTone === 'warn' ? 'bg-amber-600' : 'bg-slate-800'
        "
      >
        {{ toastMessage }}
      </div>
    </div>

    <main class="flex-1 max-w-7xl w-full mx-auto px-4 py-5">
      <RouterView />
    </main>
  </div>
</template>
