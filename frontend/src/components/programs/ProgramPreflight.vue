<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { CircleCheck, CircleMinus, CircleAlert, Play, RefreshCw, X } from 'lucide-vue-next'
import { api, formatApiError, type ProgramPreflight, type ProgramRecord } from '@/services/api'

const props = defineProps<{ program: ProgramRecord; initialStatic: boolean; blocked: boolean; starting: boolean }>()
const emit = defineEmits<{ close: []; start: [staticMode: boolean, supervised: boolean] }>()
const dialog = ref<HTMLDialogElement>()
const isStatic = ref(props.initialStatic)
const report = ref<ProgramPreflight>()
const confirmed = ref(false)
const loading = ref(false)
const error = ref('')
const expired = ref(false)
let expiry = 0
let checkedAt = 0
let generation = 0
const ready = computed(() => !props.blocked && !props.starting && !loading.value && !expired.value &&
  report.value?.ready && (!report.value.needs_supervision || confirmed.value))
async function check(mode: boolean) {
  const id = ++generation
  window.clearTimeout(expiry)
  isStatic.value = mode
  confirmed.value = expired.value = false
  loading.value = true
  report.value = undefined
  error.value = ''
  try {
    const result = await api.getProgramPreflight(props.program, mode)
    if (id !== generation) return
    if (!result.ok || result.revision !== props.program.revision || result.static_mode !== mode ||
        !result.checks?.length) throw new Error(result.detail || '未取得当前版本的检查结果')
    report.value = result
    checkedAt = Date.now()
    expiry = window.setTimeout(() => { expired.value = true; confirmed.value = false }, 30000)
  } catch (err) {
    if (id === generation) error.value = formatApiError(err)
  } finally {
    if (id === generation) loading.value = false
  }
}
function start() {
  if (Date.now() - checkedAt >= 30000) {
    expired.value = true
    confirmed.value = false
    return
  }
  if (ready.value) emit('start', isStatic.value, !!report.value?.needs_supervision && confirmed.value)
}
onMounted(() => { dialog.value?.showModal?.(); void check(isStatic.value) })
onBeforeUnmount(() => { generation++; window.clearTimeout(expiry); dialog.value?.close?.() })
</script>

<template>
  <dialog ref="dialog" class="m-auto max-h-[92dvh] w-[min(94vw,34rem)] overflow-y-auto rounded-2xl bg-white p-0 text-nanhu-ink shadow-xl backdrop:bg-black/40"
    aria-labelledby="preflight-title" @cancel.prevent="!starting && emit('close')">
    <div class="space-y-4 p-5">
      <header class="flex items-start justify-between gap-3">
        <div>
          <p class="text-xs font-semibold text-nanhu-gold-dark">开演检查 · 版本 {{ program.revision }}{{ report ? report.mock ? ' · 模拟机器人' : ' · 真机' : '' }}</p>
          <h2 id="preflight-title" class="panel-heading mt-1 break-words">{{ program.name }}</h2>
        </div>
        <button class="p2-icon" :disabled="starting" aria-label="关闭开演检查" @click="emit('close')"><X /></button>
      </header>
      <div v-if="program.has_motion || program.static_items?.length" class="flex flex-wrap gap-2" role="group" aria-label="开演版本">
        <button v-for="mode in [false, true]" :key="String(mode)" class="p2-btn" :class="{primary: mode === isStatic}"
          :aria-pressed="mode === isStatic" :disabled="starting" @click="check(mode)">
          {{ mode ? '静态版' : '正常版' }} · {{ mode ? program.static_duration_sec : program.duration_sec }} 秒
        </button>
      </div>
      <p v-if="isStatic" class="rounded-lg bg-nanhu-mist p-3 text-sm text-nanhu-jade">本场省略全部肢体动作，仍会向设备下发语音和头屏内容。</p>
      <p v-if="loading" role="status" class="py-8 text-center text-sm">正在读取设备与素材状态…</p>
      <ul v-if="report" class="divide-y divide-nanhu-border text-sm">
        <li v-for="row in report.checks" :key="row.key" class="flex items-center gap-2 py-2">
          <component :is="row.ok ? CircleCheck : row.required ? CircleAlert : CircleMinus"
            class="h-4 w-4 shrink-0" :class="row.ok ? 'text-nanhu-jade' : row.required ? 'text-nanhu-cinnabar' : 'text-nanhu-ink-muted'" />
          <span class="shrink-0">{{ row.title }}</span>
          <span class="ml-auto break-words text-right text-xs" :class="!row.ok && row.required ? 'text-nanhu-cinnabar' : 'text-nanhu-ink-muted'">
            {{ row.detail }}{{ !row.required ? ' · 仅供参考' : '' }}
          </span>
        </li>
      </ul>
      <p v-if="report?.mock" class="text-xs text-nanhu-gold-dark">模拟数据仅用于验证流程，不能证明现场安全。</p>
      <label v-if="report?.needs_supervision" class="flex items-start gap-2 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
        <input v-model="confirmed" class="mt-1 shrink-0 accent-nanhu-jade" type="checkbox" :disabled="!report.ready || expired || starting" />
        我已在一楼现场确认两米净空，已安排全程监护，可随时使用硬件急停。
      </label>
      <p v-if="error || expired || blocked || (report && !report.ready)" role="alert" class="text-sm text-nanhu-cinnabar">
        {{ error || (expired ? '检查已超过 30 秒，请重新检查。' : blocked ? '当前无法开演，请核对设备状态和任务占用。' : '检查未通过，请处理后重新检查。') }}
      </p>
      <p class="text-xs leading-5 text-nanhu-ink-muted">仅反映本次读取。每次动作前都会重新检查安全条件，人工等待另计。</p>
      <footer class="flex flex-wrap justify-between gap-2">
        <button class="p2-btn" :disabled="loading || starting" @click="check(isStatic)"><RefreshCw />重新检查</button>
        <button class="p2-btn primary" :disabled="!ready" @click="start"><Play />{{ starting ? '启动中…' : report?.mock ? '开始模拟演出' : isStatic ? '确认静态开演' : '确认开演' }}</button>
      </footer>
    </div>
  </dialog>
</template>
