<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { BellRing, ChevronDown, ChevronUp } from 'lucide-vue-next'
import { useBotState } from '@/composables/useBotState'
import { api, formatApiError, type CheckinAttention } from '@/services/api'
import { LANG_LABELS } from '@/data/hotelCatalog'

const props = defineProps<{ sound: boolean }>()
const emit = defineEmits<{ soundUnavailable: [] }>()
const { snapshot, stateFresh, showToast, refreshAll, checkinEvent, pmsEvent } = useBotState()
const queue = computed<CheckinAttention[]>(() => Array.isArray(snapshot.checkin_attention) ? snapshot.checkin_attention : [])
const request = computed(() => queue.value.find(item => item.task_id) ?? queue.value[0])
const unsynced = computed(() => queue.value.filter(item => !item.task_id).length)
const revision = computed(() => (snapshot.pms_summary as { source_revision?: string } | undefined)?.source_revision)
const compact = ref(false)
const sending = ref(false)
const error = ref('')
const now = ref(Date.now())
const receivedAt = ref(Date.now())
const since = computed(() => {
  const elapsed = Date.parse(String(snapshot.observed_at)) - Date.parse(request.value?.requested_at || '')
  return Number.isFinite(elapsed) ? Math.max(0, Math.floor((elapsed + now.value - receivedAt.value) / 1000)) : null
})
const waitLabel = computed(() => {
  const seconds = since.value
  if (seconds === null) return '等待接手'
  const pad = (n: number) => String(n).padStart(2, '0')
  return `已等 ${pad(Math.floor(seconds / 60))}:${pad(seconds % 60)}`
})
let audio: AudioContext | undefined
let timer: number | undefined
let lastReminder = 0
function toggleCompact() {
  compact.value = !compact.value
  if (compact.value) lastReminder = Date.now()
}
async function ring() {
  if (!props.sound) return
  try {
    audio ??= new AudioContext()
    if (audio.state === 'suspended') await audio.resume()
    if (audio.state !== 'running' || !props.sound) return
    const tone = audio.createOscillator()
    const gain = audio.createGain()
    const start = audio.currentTime
    tone.frequency.value = 660
    gain.gain.setValueAtTime(0.001, start)
    gain.gain.exponentialRampToValueAtTime(0.075, start + 0.025)
    gain.gain.exponentialRampToValueAtTime(0.001, start + 0.35)
    tone.connect(gain).connect(audio.destination)
    tone.start(start)
    tone.stop(start + 0.36)
  } catch (err) {
    emit('soundUnavailable')
    showToast(`提示音不可用，请查看文字提醒。${formatApiError(err)}`, 'warn')
  }
}
watch(() => props.sound, enabled => { if (enabled) void ring() })
watch(() => snapshot.checkin_attention, () => { now.value = receivedAt.value = Date.now() }, { flush: 'sync' })
watch(() => request.value && `${request.value.alert_id}/${request.value.task_id ?? ''}`, (id) => {
  window.clearInterval(timer)
  compact.value = false
  error.value = ''
  if (!id) return
  lastReminder = Date.now()
  if (stateFresh.value) void ring()
  timer = window.setInterval(() => {
    now.value = Date.now()
    if (!stateFresh.value || now.value - lastReminder < 30000) return
    lastReminder = now.value
    compact.value = false
    void ring()
  }, 1000)
}, { immediate: true })
onBeforeUnmount(() => {
  window.clearInterval(timer)
  if (audio) void audio.close()
})
async function accept() {
  const current = request.value
  if (sending.value || !stateFresh.value || !current?.task_id || !revision.value) return
  sending.value = true
  error.value = ''
  try {
    const result = await api.startPmsTask(current.task_id, revision.value)
    if (!result.ok || result.task?.id !== current.task_id || result.task.status !== 'in_progress') {
      throw new Error('未收到接手回执')
    }
    showToast(`已接手求助 #${current.task_id}，请到一楼自助机旁协助`, 'info')
    pmsEvent.value++
    checkinEvent.value++
  } catch (err) {
    if (current.alert_id === request.value?.alert_id) error.value = `接手未确认，请核对工单。${formatApiError(err)}`
  } finally {
    await refreshAll(true)
    sending.value = false
  }
}
</script>

<template>
  <aside v-if="request" class="border-b border-nanhu-gold/50 bg-[#fff8e9] text-xs text-nanhu-ink shadow-sm"
    aria-label="自助入住求助提醒" data-testid="checkin-help-notice">
    <div class="shell-width flex flex-wrap items-center gap-x-4 gap-y-1 py-1.5">
      <div class="flex min-w-0 flex-1 items-center gap-2">
        <BellRing class="h-4 w-4 shrink-0 text-nanhu-cinnabar" />
        <div class="min-w-0">
          <p role="alert" class="font-semibold leading-5 text-nanhu-cinnabar">
            一楼自助机求助{{ request.task_id ? ` #${request.task_id}` : ' · 工单待同步' }}
            <span v-if="queue.length > 1"> · 共 {{ queue.length }} 条求助<span v-if="unsynced">，{{ unsynced }} 条待同步</span></span>
          </p>
          <p v-if="!compact" class="leading-5">{{ request.help_label }} · {{ LANG_LABELS[request.lang] || '语种待核对' }}</p>
        </div>
      </div>
      <span class="shrink-0 font-semibold tabular-nums" :class="(since ?? 0) >= 60 ? 'text-nanhu-cinnabar' : 'text-nanhu-gold-dark'">
        {{ stateFresh ? waitLabel : '状态待核实' }}
      </span>
      <button class="grid h-10 w-10 place-items-center rounded-lg hover:bg-white sm:order-last"
        :aria-expanded="!compact" :aria-label="compact ? '展开求助' : '收起求助，30 秒后再提醒'" @click="toggleCompact">
        <component :is="compact ? ChevronDown : ChevronUp" class="h-4 w-4" />
      </button>
      <div v-if="!compact" class="flex w-full flex-wrap items-center gap-2 sm:w-auto">
        <span v-if="!request.task_id" class="text-nanhu-cinnabar">请直接联系一楼前台</span>
        <span v-else-if="(since ?? 0) >= 60" class="font-semibold text-nanhu-cinnabar">请尽快现场协助</span>
        <RouterLink to="/pms?tab=tasks&origin=checkin" class="ml-auto inline-flex min-h-11 items-center px-2 font-semibold text-nanhu-jade underline">查看工单</RouterLink>
        <button v-if="request.task_id" class="min-h-11 rounded-xl bg-nanhu-jade px-4 font-semibold text-white disabled:opacity-50"
          data-testid="checkin-help-accept" :disabled="sending || !stateFresh || !revision" @click="accept">
          {{ sending ? '核对中…' : '立即接手' }}
        </button>
      </div>
      <p v-if="error" role="alert" class="w-full text-nanhu-cinnabar">{{ error }}</p>
    </div>
  </aside>
</template>
