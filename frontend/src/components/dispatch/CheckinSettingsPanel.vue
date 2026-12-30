<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronDown, Timer } from 'lucide-vue-next'
import { api, formatApiError, type CheckinSettings } from '@/services/api'

const props = defineProps<{ settings: CheckinSettings }>()
const emit = defineEmits<{ refresh: [] }>()
const draft = ref({ ...props.settings })
const saving = ref(false)
const notice = ref('')
const changed = computed(() => draft.value.default_mode !== props.settings.default_mode ||
  draft.value.quick_sec !== props.settings.quick_sec || draft.value.assisted_sec !== props.settings.assisted_sec)
const stale = computed(() => draft.value.revision !== props.settings.revision)
const valid = computed(() => {
  const { quick_sec: quick, assisted_sec: assisted } = draft.value
  return Number.isInteger(quick) && quick >= 15 && quick <= 60 &&
    Number.isInteger(assisted) && assisted >= 45 && assisted <= 120 && assisted > quick
})
watch(() => props.settings, (next, old) => {
  if (next.revision <= draft.value.revision || saving.value) return
  const untouched = old.revision === draft.value.revision && old.default_mode === draft.value.default_mode &&
    old.quick_sec === draft.value.quick_sec && old.assisted_sec === draft.value.assisted_sec
  if (untouched) reset()
})
function reset() {
  draft.value = { ...props.settings }
  notice.value = ''
}
async function save() {
  if (saving.value || stale.value || !changed.value || !valid.value) return
  saving.value = true
  notice.value = ''
  try {
    const result = await api.saveCheckinSettings(draft.value)
    if (result.ok) draft.value = { ...result.settings }
    notice.value = result.ok ? '已保存，下次启动时生效。' : result.detail || '未能保存，请重新核对。'
  } catch (err) {
    notice.value = `保存未确认，请核对最新设置。${formatApiError(err)}`
  } finally {
    saving.value = false
    emit('refresh')
  }
}
</script>

<template>
  <details class="group rounded-xl border border-nanhu-border bg-white" data-testid="checkin-settings">
    <summary class="flex min-h-11 cursor-pointer list-none items-center gap-2 px-3 font-semibold text-nanhu-ink">
      <Timer class="h-4 w-4 text-nanhu-jade" />默认模式与时长
      <span class="ml-auto text-nanhu-jade">
        {{ settings.default_mode === 'quick' ? `快速 ${settings.quick_sec}` : `按需 ${settings.assisted_sec}` }} 秒
      </span>
      <ChevronDown class="h-4 w-4 group-open:rotate-180" />
    </summary>
    <form class="space-y-3 border-t border-nanhu-border p-3" @submit.prevent="save" @input="notice = ''">
      <p>这里设置等待宾客回应的时间。到点讲解后开始计时，宾客要求等候或讲解时转为按需陪护。修改仅影响新会话。</p>
      <p>正式带路到点后，宾客谢绝或无回应时会复检并尝试返回迎宾点。手动启动、请求前台协助或核验锁定时不自动返航。</p>
      <fieldset :disabled="saving" class="grid min-w-0 grid-cols-2 gap-3">
        <legend class="sr-only">默认陪护模式和无交互时长</legend>
        <div v-for="mode in (['quick', 'assisted'] as const)" :key="mode" class="min-w-0">
          <label class="flex min-h-10 cursor-pointer items-center gap-2 font-semibold text-nanhu-ink">
            <input v-model="draft.default_mode" name="default-checkin-mode" type="radio" :value="mode" class="accent-nanhu-jade" />
            {{ mode === 'quick' ? '快速引导' : '按需陪护' }}
          </label>
          <label class="flex items-center gap-1.5">
            <input v-model.number="draft[mode === 'quick' ? 'quick_sec' : 'assisted_sec']" type="number" step="1" required
              :min="mode === 'quick' ? 15 : 45" :max="mode === 'quick' ? 60 : 120"
              :aria-label="mode === 'quick' ? '快速引导秒数' : '按需陪护秒数'"
              class="min-h-11 w-full min-w-0 rounded-lg border border-nanhu-border px-2.5 text-sm tabular-nums text-nanhu-ink" />秒
          </label>
          <p class="mt-1">{{ mode === 'quick' ? '15–60 秒' : '45–120 秒' }}</p>
        </div>
      </fieldset>
      <p v-if="stale" role="alert" class="text-nanhu-cinnabar">其他看板已更新设置。请先载入最新值，再重新调整。</p>
      <p v-else-if="!valid" role="alert" class="text-nanhu-cinnabar">请在范围内输入整数，按需陪护须长于快速引导。</p>
      <p v-else-if="notice" role="status">{{ notice }}</p>
      <div class="flex flex-wrap items-center justify-end gap-2">
        <button v-if="changed || stale" type="button" class="min-h-11 px-3 font-semibold text-nanhu-jade" :disabled="saving" @click="reset">
          {{ stale ? '载入最新值' : '撤销修改' }}
        </button>
        <button class="min-h-11 rounded-xl bg-nanhu-jade px-4 font-semibold text-white disabled:opacity-50"
          :disabled="saving || stale || !valid || !changed" data-testid="checkin-settings-save">{{ saving ? '保存中…' : '保存默认设置' }}</button>
      </div>
    </form>
  </details>
</template>
