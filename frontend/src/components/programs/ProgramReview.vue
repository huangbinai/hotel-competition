<script setup lang="ts">
import { ArrowLeft, ClipboardCheck, Pencil, ShieldAlert } from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import { api, formatApiError, type ProgramItem, type ProgramRecord } from '@/services/api'
import { formatGestureName, LANG_LABELS } from '@/data/hotelCatalog'
import { clockText, screenLabel, stepMeta, waitRoles } from './steps'
import { layersOf, triggerText } from './tracks'
import ProgramDiagnostics from './ProgramDiagnostics.vue'
import ProgramRehearsal from './ProgramRehearsal.vue'

const props = defineProps<{ source: ProgramRecord }>()
const emit = defineEmits<{ close: []; edit: [program: ProgramRecord]; approved: [program: ProgramRecord] }>()
const program = ref<ProgramRecord>()
const staticItems = ref<ProgramItem[]>([])
const backup = ref(false)
const changedOnly = ref(false)
const reviewRows = computed(() => (program.value?.items || []).map((original, i) => ({
  i, cue: backup.value && staticItems.value[i] ? staticItems.value[i] : original,
  changed: !!staticItems.value[i] && JSON.stringify(original) !== JSON.stringify(staticItems.value[i])
})).filter(row => !changedOnly.value || row.changed))
const token = ref('')
const checked = ref(false)
const rehearsing = ref(false)
const busy = ref(false)
const error = ref('')
async function preview() {
  busy.value = true
  error.value = ''
  checked.value = false
  backup.value = changedOnly.value = false
  token.value = ''
  program.value = undefined
  staticItems.value = []
  try {
    const data = await api.reviewProgram(props.source)
    if (!data.ok || !data.program || !data.preview_id) throw new Error(data.detail || '预览暂不可用')
    program.value = data.program
    staticItems.value = data.static_items || data.program.static_items || []
    token.value = data.preview_id
  } catch (err) {
    error.value = formatApiError(err)
  } finally {
    busy.value = false
  }
}
async function approve() {
  if (busy.value || !program.value || !checked.value || !token.value) return
  busy.value = true
  try {
    const data = await api.approveProgram(program.value, token.value)
    if (!data.ok || data.program?.review_state !== 'approved') throw new Error(data.detail || '确认未生效，请重新预览')
    emit('approved', data.program)
  } catch (err) {
    token.value = ''
    checked.value = false
    error.value = formatApiError(err)
  } finally {
    busy.value = false
  }
}
onMounted(preview)
</script>

<template>
  <ProgramRehearsal v-if="rehearsing && program" :plan="program" @close="rehearsing = false" />
  <section v-else class="nanhu-card mx-auto max-w-4xl space-y-4 px-4 py-5 sm:px-6" aria-label="人工预览确认">
    <header class="flex flex-wrap items-center gap-2">
      <button class="p2-icon" aria-label="返回节目库" :disabled="busy" @click="emit('close')"><ArrowLeft /></button>
      <div class="min-w-0 flex-1">
        <p class="text-xs text-nanhu-gold-dark">AI 草稿 · 人工预览 · 版本 {{ source.revision }}</p>
        <h2 class="panel-heading break-words">{{ source.name }}</h2>
      </div>
      <button v-if="program" class="p2-btn" :disabled="busy" @click="emit('edit',program)"><Pencil />返回编辑</button>
      <button v-if="program" class="p2-btn" :disabled="busy" @click="rehearsing = true">模拟彩排</button>
    </header>
    <p v-if="!program && busy" role="status" class="py-4 text-center text-sm text-nanhu-ink-muted">正在读取当前版本…</p>
    <template v-if="program">
      <ProgramDiagnostics :plan="program" />
      <p class="text-sm leading-6 text-nanhu-ink-muted">{{ program.description }} · {{ program.items.length }} 步 · 约 {{ clockText(backup ? program.static_duration_sec ?? program.duration_sec : program.duration_sec) }}{{ program.has_wait ? ' + 人工等待' : '' }}</p>
      <p v-if="program.has_motion" class="flex items-start gap-2 rounded-xl bg-amber-50 p-3 text-sm text-amber-900">
        <ShieldAlert class="mt-0.5 h-4 w-4 shrink-0" />包含肢体动作。真机开演前需另行确认一楼定位、两米净空、现场监护与硬件急停。
      </p>
      <div v-if="staticItems.length" class="flex flex-wrap items-center gap-2" role="group" aria-label="审核版本">
        <button v-for="mode in [false,true]" :key="String(mode)" class="p2-btn" :aria-pressed="backup === mode"
          :class="backup === mode && '!border-nanhu-jade !bg-nanhu-mist !text-nanhu-jade'" @click="backup = mode">
          {{ mode ? '静态版' : '正常版' }}
        </button>
        <label class="flex items-center gap-2 text-sm text-nanhu-jade">
          <input v-model="changedOnly" type="checkbox" class="accent-nanhu-jade" />仅看两版有差异的环节
        </label>
      </div>
      <ol class="divide-y divide-nanhu-border border-y border-nanhu-border">
        <li v-for="{cue, i, changed} in reviewRows" :key="i" class="flex gap-3 py-4">
          <span class="w-6 shrink-0 text-sm font-semibold tabular-nums text-nanhu-gold-dark">{{ String(i+1).padStart(2,'0') }}</span>
          <div class="min-w-0 flex-1 space-y-2 break-words">
            <strong v-if="cue.layers" class="text-sm text-nanhu-jade">{{ cue.label }} · {{ cue.layers.length }} 个片段并行 · {{ clockText(cue.estimated_sec || 0) }}</strong>
            <div v-for="(step, k) in layersOf(cue)" :key="k" class="space-y-1.5" :class="{ 'border-l-2 border-nanhu-celadon pl-3': cue.layers }">
              <div class="flex flex-wrap items-baseline justify-between gap-2">
                <h3 class="text-sm font-semibold text-nanhu-jade">{{ step.label }}</h3>
                <span class="text-xs text-nanhu-ink-muted">{{ stepMeta(step.type).name }} · {{ step.type === 'wait' ? `${waitRoles[step.wait_role || 'stage']} · ${step.wait_mode === 'optional' ? '普通等待' : '必需确认'}` : clockText(step.estimated_sec || 0) }}</span>
              </div>
              <p v-if="step.handoff_role" class="text-xs font-semibold text-nanhu-gold-dark">本环节开始时交还司仪</p>
              <p v-if="step.text || step.prompt_text" class="text-sm leading-6"><span class="mr-2 text-xs text-nanhu-ink-muted">{{ LANG_LABELS[step.lang || 'zh'] }}{{ triggerText(step,'speech') ? ` · ${triggerText(step,'speech')}` : '' }}</span>{{ step.text || step.prompt_text }}</p>
              <p v-if="step.static_text" class="text-sm leading-6"><span class="mr-2 text-xs text-nanhu-ink-muted">静态演出 · {{ LANG_LABELS[step.lang || 'zh'] }}</span>{{ step.static_text }}</p>
              <p v-if="screenLabel(step)" class="text-xs text-nanhu-ink-muted">头屏 · {{ screenLabel(step) }}{{ step.expression_delay_sec ? `（${step.expression_delay_sec} 秒后切换）` : '' }}{{ triggerText(step,'screen') ? ` · ${triggerText(step,'screen')}` : '' }}{{ step.screen_end === 'timed' ? ` · 显示 ${step.duration_sec} 秒` : '' }}</p>
              <p v-if="step.gesture_id" class="text-xs font-semibold text-nanhu-gold-dark">动作 · {{ formatGestureName(step.gesture_id) }}{{ triggerText(step,'motion') ? `（${triggerText(step,'motion')}）` : '' }} · 净空 ≥ 2 米</p>
              <p v-if="!backup && !cue.layers && step.gesture_id && staticItems[i]" class="text-xs text-nanhu-ink-muted">
                静态替代 · 省略动作{{ screenLabel(staticItems[i]) ? `，显示${screenLabel(staticItems[i])}` : '' }} · 约 {{ clockText(staticItems[i].estimated_sec || 0) }}
              </p>
            </div>
            <p v-if="backup && changed" class="text-xs font-medium text-nanhu-jade">静态替代 · {{ layersOf(program.items[i]).some(p => p.gesture_id) ? '省略动作' : '替换台词' }}</p>
            <div v-if="!backup && cue.layers && changed" class="text-xs leading-5 text-nanhu-ink-muted">
              静态替代 · {{ cue.layers.some(p => p.gesture_id) ? '省略动作' : '替换台词' }} · {{ clockText(staticItems[i].estimated_sec || 0) }}
              <p v-for="(part,k) in layersOf(staticItems[i])" :key="k">{{ part.label }} {{ screenLabel(part) }} {{ part.text }} {{ triggerText(part,'speech') }} {{ triggerText(part,'screen') }}</p>
            </div>
          </div>
        </li>
      </ol>
      <label class="flex cursor-pointer items-start gap-2 text-sm leading-6 text-nanhu-jade">
        <input v-model="checked" type="checkbox" :disabled="busy || !token" class="mt-1 h-4 w-4 shrink-0 accent-nanhu-jade" />
        我已逐步核对台词、素材、动作及现场配合，确认内容符合活动安排且不含宾客个人信息。
      </label>
    </template>
    <p v-if="error" role="alert" class="text-sm text-nanhu-cinnabar">{{ error }}</p>
    <footer class="flex flex-wrap items-center justify-between gap-3">
      <span class="text-xs text-nanhu-ink-muted">预览 15 分钟内有效。确认仅解锁此版本，不会自动开演。</span>
      <button v-if="error" class="p2-btn" :disabled="busy" @click="preview">重新预览</button>
      <button v-else class="p2-btn primary" :disabled="!checked || !token || busy" @click="approve"><ClipboardCheck />确认并返回节目库</button>
    </footer>
  </section>
</template>
