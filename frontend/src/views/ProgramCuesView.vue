<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { Camera, MicVocal, Radio } from 'lucide-vue-next'
import { api, type ProgramCues } from '@/services/api'
import { clockText, waitRoles } from '@/components/programs/steps'

const route = useRoute()
const photo = computed(() => route.params.role === 'photo')
const live = ref<ProgramCues | null>(null)
const state = ref<'connecting' | 'online' | 'offline'>('connecting')
const running = computed(() => live.value?.status === 'running' && !live.value.transitioning)
const number = computed(() => running.value && live.value?.step_type === 'countdown_photo' ? live.value.countdown_left : null)
const heading = computed(() => {
  const cue = live.value
  if (!cue) return ''
  if (cue.transitioning) return '正在切换环节'
  if (cue.status === 'waiting') {
    if (cue.wait_role === 'photo') return photo.value ? '请核对构图，向导演示意' : '请等待摄影师确认构图'
    if (cue.wait_role === 'host') return photo.value ? '请等待司仪示意' : '准备就绪后，请向导演示意'
    return photo.value && cue.photo_next ? '合影将至，请先就位' : '等待现场确认'
  }
  if (cue.status === 'starting') return '准备开演'
  if (!running.value) return '暂停配合，等待导演通知'
  if (!photo.value) return cue.current_line || cue.step_label
  if (number.value != null) return number.value > 0 ? `${number.value}` : '倒数结束'
  if (cue.step_type === 'countdown_photo') return '准备拍摄，等待倒数'
  if (cue.photo_next) return '合影将至，请就位'
  return cue.step_label
})
let timer = 0
let expiry = 0
let epoch = 0
function offline() {
  live.value = null
  state.value = 'offline'
}
async function read() {
  const request = ++epoch
  const start = Date.now()
  try {
    const result = await api.getProgramCues()
    if (request !== epoch) return
    const age = Date.now() - start
    const counting = result.active?.step_type === 'countdown_photo' && result.active.countdown_left != null
    if (age > (counting ? 600 : 1000) || (result.active !== null && !result.active?.status)) {
      offline()
    } else {
      live.value = result.active
      state.value = 'online'
      window.clearTimeout(expiry)
      expiry = window.setTimeout(offline, (counting ? 750 : live.value ? 1250 : 4000) - age)
    }
  } catch {
    if (request === epoch) offline()
  } finally {
    if (request === epoch) timer = window.setTimeout(read, live.value ? 250 : 1000)
  }
}
function reset() {
  epoch++
  window.clearTimeout(timer)
  window.clearTimeout(expiry)
  live.value = null
  state.value = 'connecting'
}
function visibility() {
  reset()
  if (!document.hidden) void read()
}
onMounted(() => { document.addEventListener('visibilitychange', visibility); void read() })
onBeforeUnmount(() => { document.removeEventListener('visibilitychange', visibility); reset() })
</script>

<template>
  <main class="flex min-h-dvh flex-col gap-8 bg-[#072e2b] p-[5vw] text-[#f7f8ee]" data-testid="program-cues">
    <header class="flex flex-wrap items-center justify-between gap-3">
      <h1 class="flex items-center gap-3 text-lg font-semibold"><component :is="photo ? Camera : MicVocal" />
        {{ photo ? '摄影提示屏' : '司仪提词屏' }} <small class="rounded-full border border-white/30 px-3 py-1 text-xs">只读</small>
      </h1>
      <span class="flex items-center gap-2 text-sm text-[#b8d7ce]"><Radio class="h-4 w-4" />{{ state === 'online' ? '已连接' : state === 'offline' ? '同步中断' : '正在连接' }}</span>
    </header>
    <section v-if="state === 'offline'" role="alert" class="my-auto space-y-4">
      <h2 class="text-4xl font-semibold text-[#ffcf9d]">信号中断，请听现场导演指令</h2>
      <p>已隐藏过期的提示和倒数，正在自动重连。</p>
    </section>
    <section v-else-if="!live" class="my-auto">
      <h2 class="text-4xl font-semibold">{{ state === 'online' ? '等待下一场演出' : '正在同步现场…' }}</h2>
    </section>
    <section v-else class="my-auto space-y-6 break-words">
      <p class="text-lg text-[#b8d7ce]">{{ live.mock ? '模拟演出' : '现场演出' }} · {{ live.name }} · {{ live.static_mode ? '静态版' : '正常版' }}</p>
      <p class="text-xl text-[#ebc58d]">第 {{ live.step_number || 0 }} / {{ live.total_steps }} 步 · {{ live.step_label || '准备中' }}</p>
      <h2 class="font-semibold" :class="number && photo ? 'text-center text-[min(36vh,40vw)] leading-none tabular-nums' : 'text-[clamp(2rem,5.2vw,5.4rem)] leading-snug'">{{ heading }}</h2>
      <p v-if="live.status === 'waiting' && !live.transitioning" class="text-xl text-[#ebc58d]">{{ waitRoles[live.wait_role || 'stage'] }} · 已等 {{ live.wait_elapsed_sec || 0 }} 秒，由导演确认继续</p>
      <p v-if="photo && number === 1" class="text-center text-3xl font-semibold text-[#ebc58d]">按快门</p>
      <p v-if="!photo && !live.transitioning && live.next_line && (running || live.status === 'waiting')" class="text-[clamp(1.15rem,2.4vw,2.5rem)] leading-relaxed text-[#b8d7ce]">下一句 · {{ live.next_line }}</p>
      <p v-if="running && live.handoff" class="text-lg">约 {{ Math.ceil(live.handoff.in_sec) }} 秒后 · {{ live.handoff.label }}</p>
      <div class="flex flex-wrap justify-between gap-4 border-t border-white/20 pt-5 text-lg">
        <span>下一环节 · {{ live.next_label || '演出收尾' }}</span><span class="tabular-nums">预计剩余 {{ clockText(live.remaining_sec || 0) }} · 等待另计</span>
      </div>
    </section>
    <footer class="text-sm text-[#b8d7ce]">只读提示可能受网络延迟影响。{{ photo ? '实际拍摄请以现场语音和导演信号为准。' : '请以现场导演信号为准。' }}</footer>
  </main>
</template>
