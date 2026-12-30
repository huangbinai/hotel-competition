<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { AlertOctagon, AlertTriangle, Check, CircleStop, Maximize2, Minimize2, Pause, Play, Repeat2, RotateCcw, ShieldCheck, SkipForward } from 'lucide-vue-next'
import { openEstopKey, useBotState } from '@/composables/useBotState'
import { api, formatApiError, type ProgramLive } from '@/services/api'
import { waitRoles } from './steps'

const emit = defineEmits<{ finished: [] }>()
const { activeTask, showToast, refreshAll, programEvent, health } = useBotState()
const live = ref<ProgramLive | null>(null)
const verifiedIdle = ref(false)
const directorPanel = ref<HTMLElement>()
const error = ref('')
const pending = ref('')
const expanded = ref(false)
const openEstop = inject(openEstopKey, undefined)
function escape(event: KeyboardEvent) {
  if (event.key === 'Escape' && !document.querySelector('dialog[open]')) expanded.value = false
}
watch(() => live.value?.owner_id, () => { expanded.value = false })
let timer: number
let epoch = 0
let lastRequest = 0
let loading = false
let disposed = false
const finished = new Set<string>()
function retire(owner: string) {
  finished.add(owner)
  if (finished.size > 32) finished.delete([...finished][0])
}
// Dashboard refreshes contain the start-of-step forecast, whereas /live also
// accounts for elapsed playback. Never roll back a cue or its countdown.
function newer(next: ProgramLive, source: 'poll' | 'push') {
  const current = live.value
  if (finished.has(next.owner_id)) return false
  if (!current) return true
  if (current.owner_id !== next.owner_id) {
    return source === 'poll' || !!(next.run_id && next.run_id > (current.run_id || 0))
  }
  const version = next.version ?? 0
  const seen = current.version ?? 0
  if (version !== seen) return version > seen
  if (current.countdown_left != null && (next.countdown_left ?? Infinity) > current.countdown_left) return false
  return source === 'poll' || next.countdown_left !== current.countdown_left || next.detail !== current.detail
}
const labels: Record<string, string> = {
  starting: '准备中', running: '正在演出', waiting: '等待现场确认', paused: '已暂停', failed: '执行异常',
  blocked: '安全拦截', inventory_failed: '素材核对未通过'
}
const controls = [
  { key: 'confirm', title: '确认就绪，继续', icon: Check },
  { key: 'retry', title: '重新检测并重试', icon: RotateCcw },
  { key: 'static', title: '改为纯语音和表情', icon: ShieldCheck },
  { key: 'resume', title: '继续演出', icon: Play },
  { key: 'pause', title: '暂停', icon: Pause },
  { key: 'replay', title: '重播本步', icon: Repeat2 },
  { key: 'skip', title: '跳过本步', icon: SkipForward }
]
const required = computed(() => live.value?.status === 'waiting' && live.value?.wait_mode !== 'optional')
const options = computed(() => controls.filter(c => live.value?.controls?.includes(c.key) && !(c.key === 'skip' && required.value)))
const problem = computed(() => ['blocked', 'failed', 'inventory_failed'].includes(live.value?.status || ''))
const time = computed(() => {
  const sec = Math.ceil(live.value?.remaining_sec ?? 0)
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')}`
})
async function load() {
  if (disposed) return
  const request = ++epoch
  loading = true
  lastRequest = Date.now()
  try {
    const response = await api.getProgramLive()
    if (request !== epoch) return
    if (response.active !== null && !response.active?.owner_id) throw new Error('未收到有效的场次信息')
    verifiedIdle.value = response.active === null
    if (live.value && !response.active) {
      retire(live.value.owner_id)
      live.value = null
      emit('finished')
    } else if (response.active && newer(response.active, 'poll')) {
      live.value = response.active
    }
    error.value = ''
  } catch (err) {
    if (request === epoch) {
      verifiedIdle.value = false
      error.value = `无法确认当前状态 · ${formatApiError(err)}`
    }
  } finally {
    if (request === epoch) loading = false
  }
}
async function control(action: string) {
  const current = live.value
  if (!current || (action === 'skip' && required.value) || (pending.value && action !== 'stop') || (error.value && action !== 'stop')) return
  if (action === 'static' && !window.confirm('从当前环节起仅播放语音和画面，本场不再下发肢体动作。确认继续？')) return
  pending.value = action
  try {
    const result = action === 'stop' ? await api.stopProgram(current.owner_id) : await api.controlProgram(action, current)
    if (!result.ok) throw new Error(result.detail || result.error)
    if (action === 'stop') showToast('已请求结束演出，请现场确认停稳', 'warn')
    await load()
    void refreshAll(true)
  } catch (err) {
    showToast(formatApiError(err), 'error')
    await load()
  } finally {
    if (pending.value === action) pending.value = ''
  }
}
watch(activeTask, task => {
  if (task?.kind === 'program') {
    const next = task as ProgramLive
    if (!newer(next, 'push')) return
    verifiedIdle.value = false
    epoch++
    loading = false
    if (next.owner_id === live.value?.owner_id && next.version === live.value.version) {
      live.value = { ...live.value, detail: next.detail, countdown_left: next.countdown_left }
    } else {
      live.value = next
      // Task broadcasts omit script text and elapsed time. Refresh the new
      // cue immediately without waiting for the next polling interval.
      if (timer) void load()
    }
  } else if (live.value) void load()
}, { immediate: true })
watch(() => [live.value?.owner_id, live.value?.status], ([owner, status], old) => {
  if (!owner || (old?.[0] === owner && !['blocked', 'failed', 'inventory_failed', 'waiting'].includes(status || ''))) return
  if (old?.[0] === owner && old?.[1] === status) return
  void nextTick(() => {
    const box = directorPanel.value?.getBoundingClientRect()
    if (box && window.scrollY > 0 && (box.top < 66 || box.top > window.innerHeight - 100)) window.scrollTo({ top: 0 })
  })
})
watch(programEvent, e => {
  if (e?.name === 'run_finished') {
    if (live.value && (e.payload.owner_id === live.value.owner_id || (live.value.run_id && e.payload.run_id === live.value.run_id))) {
      retire(live.value.owner_id)
      live.value = null
    }
    emit('finished')
    void load()
  }
})
onMounted(() => {
  window.addEventListener('keydown', escape)
  void load()
  timer = window.setInterval(() => {
    if (!loading && Date.now() - lastRequest >= (live.value ? 450 : 4000)) void load()
  }, 500)
})
onBeforeUnmount(() => { disposed = true; epoch++; window.clearInterval(timer); window.removeEventListener('keydown', escape) })
defineExpose({ load, verifiedIdle })
</script>

<template>
  <section v-if="live" ref="directorPanel" class="nanhu-card space-y-3 p-4 sm:p-5" :class="[problem ? 'border-nanhu-cinnabar/50' : 'border-nanhu-jade/30', { 'director-expanded': expanded }]" data-testid="live-director">
    <header class="flex flex-wrap items-center justify-between gap-3 bg-white">
      <div class="min-w-0">
        <p class="mb-1 text-xs font-semibold text-nanhu-gold-dark">现场导演 · {{ !health ? '正在核对运行环境' : health.mock ? '模拟机器人' : '机器人演出' }}{{ live.static_mode ? ' · 纯语音和表情' : '' }}</p>
        <h2 class="panel-heading break-words">{{ live.name }}</h2>
      </div>
      <button class="p2-btn !border-nanhu-cinnabar" :class="expanded ? '!text-nanhu-cinnabar' : '!bg-nanhu-cinnabar !text-white'" :disabled="pending === 'stop'" @click="control('stop')">
        <CircleStop />{{ pending === 'stop' ? '正在停止…' : '结束演出' }}
      </button>
      <button v-if="expanded && openEstop" type="button" class="p2-btn !border-nanhu-cinnabar !bg-nanhu-cinnabar !text-white" @click="openEstop()">
        <AlertOctagon />紧急急停
      </button>
      <button class="p2-btn" :aria-pressed="expanded" @click="expanded = !expanded">
        <component :is="expanded ? Minimize2 : Maximize2" />{{ expanded ? '退出全屏' : '全屏导演台' }}
      </button>
    </header>
    <div class="grid gap-3 rounded-xl bg-nanhu-mist/70 p-3 text-sm sm:grid-cols-[1fr_1fr_auto] sm:items-center">
      <div aria-live="polite">
        <p class="mb-1 text-xs font-medium text-nanhu-ink-muted">{{ labels[live.status] || '准备中' }} · {{ live.step_number ? `第 ${live.step_number}/${live.total_steps} 步` : `共 ${live.total_steps} 步` }}</p>
        <strong class="break-words text-nanhu-jade">{{ live.step_label || '等待就绪' }} <span v-if="!error && !live.transitioning && live.status === 'running' && live.countdown_left" class="text-xl tabular-nums text-nanhu-gold-dark">{{ live.countdown_left }}</span></strong>
      </div>
      <div><p class="mb-1 text-xs text-nanhu-ink-muted">下一环节</p><span class="break-words">{{ live.next_label || (live.status === 'starting' ? '正在检查节目' : '演出收尾') }}</span></div>
      <div><p class="mb-1 text-xs text-nanhu-ink-muted">预计剩余 · 不含等待</p><span class="text-lg font-semibold tabular-nums text-nanhu-jade">{{ time }}</span></div>
    </div>
    <div v-if="!error && !live.transitioning" class="space-y-2 break-words text-sm">
      <p v-if="live.current_line" class="director-line font-medium text-nanhu-jade"><span class="mr-2 text-xs text-nanhu-ink-muted">本步台词</span>{{ live.current_line }}</p>
      <p v-if="live.next_line" class="director-next text-nanhu-ink-muted">下一句 · {{ live.next_line }}</p>
      <p v-if="live.handoff && live.status === 'running'" class="text-xs text-nanhu-gold-dark">约 {{ Math.ceil(live.handoff.in_sec) }} 秒后 · 第 {{ live.handoff.step_number }} 步 · {{ live.handoff.label }}</p>
    </div>
    <div role="progressbar" aria-label="本场演出进度" :aria-valuenow="live.progress_pct || 0" aria-valuemin="0" aria-valuemax="100" class="h-1.5 overflow-hidden rounded-full bg-nanhu-mist">
      <div class="h-full rounded-full bg-nanhu-jade transition-all" :style="{ width: `${live.progress_pct || 0}%` }"></div>
    </div>
    <div v-if="problem || error" role="alert" class="flex items-start gap-2 rounded-xl bg-nanhu-cinnabar-wash p-3 text-sm text-nanhu-cinnabar">
      <AlertTriangle class="mt-0.5 h-4 w-4 shrink-0" />
      <div><strong>{{ error || live.detail }}</strong>
        <p v-if="error" class="mt-1 text-xs">状态可能已过期。请现场确认是否停稳，必要时使用硬件急停。连接恢复后自动刷新。</p>
        <p v-else-if="live.error === 'CLEARANCE_BLOCKED'" class="mt-1 text-xs">请引导宾客退到 2 米范围外，确认现场安全后重试，或切换静态演出。</p>
        <p v-else class="mt-1 text-xs">请先确认现场安全和设备状态，再选择恢复操作。</p>
      </div>
    </div>
    <p v-else-if="live.status === 'paused'" class="text-xs text-nanhu-ink-muted">本步已中断。确认现场停稳后继续，将从本步开头重新执行。</p>
    <p v-else-if="live.status === 'waiting'" class="director-next text-sm font-medium text-nanhu-gold-dark">{{ waitRoles[live.wait_role || 'stage'] }} · {{ required ? '必需确认，不可跳过' : '普通等待，可跳过。跳过后立即进入下一步，并记录为跳过' }} · {{ live.wait_elapsed_sec == null ? '正在同步等待时间' : `已等 ${live.wait_elapsed_sec} 秒` }}，10 分钟未操作将结束本场。</p>
    <p v-else-if="live.awaiting_completion" class="text-sm font-medium text-nanhu-gold-dark">本步已超过预计时长，正在等待设备完成回执。</p>
    <div class="flex flex-wrap gap-2">
      <button v-for="cmd in options" :key="cmd.key" class="p2-btn" :class="{ primary: ['confirm','retry','resume'].includes(cmd.key) }"
        :disabled="Boolean(error || pending || live.transitioning)" @click="control(cmd.key)"><component :is="cmd.icon" />{{ cmd.title }}</button>
    </div>
    <div class="flex flex-wrap gap-4 text-xs text-nanhu-jade">
      <a href="/programs/cues/host" target="_blank" rel="noopener" class="hover:underline">司仪提词屏 ↗</a>
      <a href="/programs/cues/photo" target="_blank" rel="noopener" class="hover:underline">摄影提示屏 ↗</a>
    </div>
  </section>
  <p v-else-if="error" class="rounded-xl bg-amber-50 p-3 text-xs text-amber-900" role="alert">{{ error }}</p>
</template>

<style scoped>
.director-expanded {
  position: fixed; inset: 0; z-index: 40; overflow: auto; overscroll-behavior: contain;
  padding: clamp(1rem, 4vw, 5rem); border-radius: 0; background: white;
}
.director-expanded header { position: sticky; top: 0; z-index: 1; padding-block: .75rem; }
.director-expanded header > div { flex: 1 1 15rem; }
.director-expanded .panel-heading, .director-expanded strong { font-size: clamp(1.4rem, 2.6vw, 2.6rem); line-height: 1.35; }
.director-expanded .director-line { font-size: clamp(1.7rem, 3.7vw, 4rem); line-height: 1.5; margin-block: 1.25rem; }
.director-expanded .director-next { font-size: clamp(1rem, 2vw, 1.75rem); line-height: 1.5; }
.director-expanded .p2-btn { min-height: 3.25rem; padding-inline: 1.2rem; font-size: 1rem; }
.director-expanded .grid > div { min-width: 0; }
.director-expanded .grid span { font-size: clamp(1.1rem, 2vw, 1.8rem); line-height: 1.4; }
@media (max-width: 640px) {
  .director-expanded header { gap: .4rem; }
  .director-expanded header > div { flex-basis: 100%; }
  .director-expanded header .p2-btn { font-size: .85rem; min-height: 2.8rem; padding-inline: .55rem; }
}
</style>
