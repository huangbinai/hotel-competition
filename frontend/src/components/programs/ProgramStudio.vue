<script setup lang="ts">
import { ArrowLeft, BookmarkPlus, Check, ChevronDown, Pause, Play, Plus, Redo2, Save, SkipBack, SkipForward, Undo2, Volume2, VolumeX } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { THEME_OPTIONS } from '@/data/hotelCatalog'
import { api, formatApiError, type CatalogItem, type HeadScreenAsset, type ProgramDraft, type ProgramItem, type ProgramItemType, type ProgramPlan, type ProgramRecord } from '@/services/api'
import ProgramInspector from './ProgramInspector.vue'
import ProgramRehearsal from './ProgramRehearsal.vue'
import RobotPreview from './RobotPreview.vue'
import { clockText, draftOf, newDraft, stepMeta, stepTypes } from './steps'
import ProgramTimeline from './ProgramTimeline.vue'
import { firstTrack, hasTrack, moveClip, stepNumber, timecode, type Clip, type Track } from './tracks'
import { useProgramPlayer } from './useProgramPlayer'
import { useTimeline } from './useTimeline'

const props = defineProps<{
  source: ProgramRecord | null
  templates: ProgramRecord[]
  gestures: CatalogItem[]
  dances: CatalogItem[]
  screens: HeadScreenAsset[]
  startBlocked: boolean
  asCopy?: boolean
}>()
const emit = defineEmits<{ close: []; saved: [record: ProgramRecord, play: boolean]; template: [record: ProgramRecord] }>()
const initial = props.source ? draftOf(props.source) : newDraft()
if (props.asCopy) {
  delete initial.revision
  initial.is_template = false
}
const editingId = props.asCopy ? undefined : props.source?.program_id
const isReviewed = computed(() => !!props.source?.review_state && props.source.review_state !== 'manual')
const { draft, current, index, dirty, canUndo, canRedo, patchTitle, patchStep, insert, select, move, remove, applyTemplate, undo, redo } = useTimeline(initial)
const themes = THEME_OPTIONS.filter(t => t.value !== 'vip_ceremony')
const panel = ref<'items' | 'templates'>('items')
const saving = ref(false)
const error = ref('')
const preview = ref<ProgramPlan>()
const warning = ref('')
const rehearsal = ref<ProgramPlan>()
const previewing = ref(false)
const track = ref<Track>(firstTrack(current.value))
const estimates = new WeakMap<ProgramItem, ProgramItem>()
const localPlan = computed<ProgramPlan>(() => {
  if (preview.value) return preview.value
  const items = draft.value.items.map(s => {
    const known = estimates.get(s)
    return known || { ...s, estimated_sec: s.type === 'wait' ? 0 : s.estimated_sec || 2 }
  })
  return { ...draft.value, items, duration_sec: items.reduce((sum,s) => sum + (s.estimated_sec || 0), 0),
    has_motion: items.some(s => s.gesture_id), has_wait: items.some(s => s.type === 'wait') }
})
const player = useProgramPlayer(localPlan)
const { seconds, elapsed, playing, waiting, soundSupported, localSound, speed } = player
const inspector = ref<HTMLElement>()
const summaryOpen = ref(false)
const placement = ref<'after' | 'before' | 'end'>('after')
const full = computed(() => draft.value.items.length >= 60)
const title = computed(() => initial.is_template ? '编辑模板' : editingId ? '编排工作台' : '新建节目')
let version = 0
let previewTimer = 0

async function compile(value: ProgramDraft, request: number) {
  try {
    const result = await api.previewProgram(value)
    if (request === version && result.program?.items.length === value.items.length) {
      value.items.forEach((s, i) => estimates.set(s, result.program.items[i]))
      preview.value = result.program
    }
    return result.program
  } catch (err) {
    if (request === version) warning.value = formatApiError(err)
  }
}
watch(draft, (value, previous) => {
  const request = ++version
  // Keep the ruler stable while typing, even when a step was just inserted
  // and has no estimates in the raw draft yet. Never copy old content/delays.
  if (previous && value.items.length === previous.items.length) {
    value.items.forEach((s, i) => {
      if (s === previous.items[i] || estimates.has(s)) return
      const old = estimates.get(previous.items[i])
      if (old && old.type === s.type) {
        const { estimated_sec, speech_sec, motion_sec, prompt_sec } = old
        estimates.set(s, { ...s, estimated_sec, speech_sec, motion_sec, prompt_sec })
      }
    })
  }
  preview.value = undefined
  error.value = warning.value = ''
  window.clearTimeout(previewTimer)
  previewTimer = window.setTimeout(() => void compile(value, request), 240)
}, { immediate: true, flush: 'sync' })

function seekTo(i: number, offset = 0, key?: Track) {
  if (saving.value || !draft.value.items[i]) return
  track.value = key ?? (i === index.value && hasTrack(draft.value.items[i], track.value) ? track.value : firstTrack(draft.value.items[i]))
  select(i)
  player.seek(i, false, offset)
}
function retime(i: number, clip: Clip, start: number) {
  const item = draft.value.items[i]
  if (saving.value || !item || item.type === 'countdown_photo' || item.type === 'wait') return
  select(i)
  track.value = clip.track
  patchStep(moveClip(localPlan.value.items[i], clip, start))
}
function resizeScreen(i: number, patch: Partial<ProgramItem>) {
  const item = draft.value.items[i]
  if (saving.value || !item || item.type === 'countdown_photo' || !hasTrack(item, 'screen')) return
  select(i)
  track.value = 'screen'
  patchStep(patch)
}
function add(type: ProgramItemType | 'copy') {
  if (full.value) return
  const at = type === 'copy' || placement.value === 'after' ? index.value + 1 : placement.value === 'before' ? index.value : draft.value.items.length
  insert(type, at)
  seekTo(at, 0, type === 'copy' ? track.value : firstTrack(current.value))
}
function reorder(source: number, target: number) {
  move(source, target)
  seekTo(target)
}
function changeHistory(action: () => void) {
  action()
  seekTo(index.value)
}
function togglePlayer() {
  if (preview.value && !saving.value && !rehearsal.value) player.toggle()
}
watch(player.index, i => {
  if (index.value !== i && draft.value.items[i]) {
    select(i)
    track.value = firstTrack(current.value)
  }
}, { flush: 'sync' })
watch(draft, () => {
  // Invalidate playback on any edit. Keep the inspector and the playhead on
  // the edited cue even when insert/remove did not change its numeric index.
  player.seek(index.value, false)
})
watch([index, track], () => { if (inspector.value) inspector.value.scrollTop = 0 })
function useTemplate(template: ProgramRecord) {
  if (!window.confirm(`用《${template.name}》替换当前编排？可撤销，不影响原模板。`)) return
  applyTemplate(draftOf(template))
  panel.value = 'items'
  seekTo(0)
}
function canLeave() {
  return !saving.value && (!dirty.value || window.confirm('当前编排尚未保存，确认放弃修改并离开？'))
}
function close() {
  if (canLeave()) emit('close')
}
function beforeUnload(event: BeforeUnloadEvent) {
  if (dirty.value || saving.value) {
    event.preventDefault()
    event.returnValue = ''
  }
}
async function rehearse() {
  if (previewing.value || saving.value) return
  player.seek(index.value, false, seconds.value)
  window.clearTimeout(previewTimer)
  previewing.value = true
  const request = ++version
  const result = preview.value || await compile(draft.value, request)
  if (result && version === request) rehearsal.value = result
  previewing.value = false
}
async function save(mode: 'save' | 'play' | 'template' | 'copy') {
  if (saving.value || rehearsal.value || (isReviewed.value && mode !== 'save')) return
  const template = mode === 'template'
  const copy = mode === 'copy' || template
  const payload: ProgramDraft = { ...draft.value, name: draft.value.name.trim() }
  if (copy) {
    delete payload.revision
    payload.is_template = template
    if (mode === 'copy') payload.name = `${payload.name.slice(0, 74)}（副本）`
  }
  if (!payload.name) { error.value = '请输入节目名称'; return }
  player.seek(index.value, false, seconds.value)
  saving.value = true
  error.value = ''
  try {
    const result = editingId && !copy ? await api.updateProgram(editingId, payload) : await api.createProgram(payload)
    if (!result.ok || !result.program) throw new Error('节目保存失败，请检查服务连接')
    if (template) {
      emit('template', result.program)
      panel.value = 'templates'
    } else {
      emit('saved', result.program, mode === 'play')
    }
  } catch (err) {
    error.value = formatApiError(err)
  } finally {
    saving.value = false
  }
}
function shortcut(e: KeyboardEvent) {
  if (saving.value || e.isComposing || rehearsal.value || e.altKey) return
  if (!e.ctrlKey && !e.metaKey) {
    if (e.code === 'Space' && !e.repeat && !(e.target as HTMLElement)?.closest?.('input,textarea,select,button,summary,[contenteditable]')) {
      e.preventDefault()
      togglePlayer()
    }
    return
  }
  const key = e.key.toLowerCase()
  if (!['s', 'z', 'y', 'd'].includes(key)) return
  e.preventDefault()
  if (key === 's') void save('save')
  else if (key === 'd') add('copy')
  else if (key === 'y' || e.shiftKey) changeHistory(redo)
  else changeHistory(undo)
}
onMounted(() => {
  window.addEventListener('keydown', shortcut)
  window.addEventListener('beforeunload', beforeUnload)
})
onBeforeUnmount(() => {
  version++
  window.clearTimeout(previewTimer)
  window.removeEventListener('keydown', shortcut)
  window.removeEventListener('beforeunload', beforeUnload)
})
defineExpose({ canLeave })
</script>

<template>
  <ProgramRehearsal v-if="rehearsal" :plan="rehearsal" @close="rehearsal = undefined" />
  <section v-else data-testid="program-editor-drawer" aria-label="节目编排工作台" class="p2-studio nanhu-card overflow-hidden">
    <header class="flex flex-wrap items-center justify-between gap-2 border-b border-nanhu-border p-3">
      <div class="flex min-w-0 flex-1 items-center gap-2">
        <button type="button" class="p2-icon" :disabled="saving" title="返回节目库" aria-label="返回节目库" @click="close"><ArrowLeft /></button>
        <div class="min-w-0">
          <div class="flex items-center gap-2 text-[11px] font-semibold text-nanhu-gold-dark">
            {{ title }}<span v-if="dirty" class="text-nanhu-ink-muted">· 未保存</span>
          </div>
          <input :value="draft.name" class="w-full min-w-32 rounded-md bg-transparent text-base font-semibold text-nanhu-jade"
            aria-label="节目名称" placeholder="输入节目名称" :disabled="saving" maxlength="80" @input="patchTitle('name', ($event.target as HTMLInputElement).value)" />
        </div>
        <button class="p2-icon" aria-label="节目设置" :aria-expanded="summaryOpen" title="编辑节目简介与场景" @click="summaryOpen = !summaryOpen">
          <ChevronDown :class="{ 'rotate-180': summaryOpen }" />
        </button>
      </div>
      <div class="flex flex-wrap items-center gap-1.5">
        <button class="p2-icon" title="撤销 (Ctrl+Z)" aria-label="撤销" :disabled="!canUndo || saving" @click="changeHistory(undo)"><Undo2 /></button>
        <button class="p2-icon" title="重做 (Ctrl+Y)" aria-label="重做" :disabled="!canRedo || saving" @click="changeHistory(redo)"><Redo2 /></button>
        <span class="mx-1 hidden h-5 w-px bg-nanhu-border sm:block"></span>
        <button v-if="!initial.is_template && !isReviewed" class="p2-btn" :disabled="saving" @click="save('template')"><BookmarkPlus />另存为模板</button>
        <button class="p2-btn" :disabled="saving || previewing" @click="rehearse"><Play />模拟彩排</button>
        <button class="p2-btn primary" data-testid="studio-save" :disabled="saving" @click="save('save')">
          <Save />{{ saving ? '保存中…' : initial.is_template ? '保存模板' : isReviewed ? '保存并预览确认' : '保存节目' }}
        </button>
      </div>
    </header>
    <fieldset v-if="summaryOpen" class="grid gap-3 border-b border-nanhu-border bg-nanhu-mist/50 p-3 sm:grid-cols-[15rem_1fr]" :disabled="saving">
      <label class="p2-field">适用场景<select :value="draft.theme" @change="patchTitle('theme', ($event.target as HTMLSelectElement).value)">
        <option v-for="t in themes" :key="t.value" :value="t.value">{{ t.label }}</option>
      </select></label>
      <label class="p2-field">节目简介<input :value="draft.description" maxlength="400" @input="patchTitle('description', ($event.target as HTMLInputElement).value)" /></label>
    </fieldset>
    <div v-if="error || warning" role="alert" class="flex flex-wrap items-center gap-2 border-b border-red-200 bg-nanhu-cinnabar-wash px-4 py-2 text-sm text-nanhu-cinnabar">
      {{ error || warning }}
      <button v-if="error && editingId && !isReviewed" class="p2-btn" :disabled="saving" @click="save('copy')">保存为新副本</button>
    </div>
    <fieldset :disabled="saving" class="p2-columns min-w-0">
      <aside class="p2-library min-w-0 space-y-2.5 p-3">
        <div class="flex gap-1 rounded-lg bg-nanhu-mist p-1">
          <button v-for="key in (['items','templates'] as const)" :key="key" class="flex-1 rounded-md py-1.5 text-xs font-semibold"
            :class="panel === key ? 'bg-white text-nanhu-jade shadow-sm' : 'text-nanhu-ink-muted'" :aria-pressed="panel === key" @click="panel = key">
            {{ key === 'items' ? '环节库' : '模板' }}
          </button>
        </div>
        <template v-if="panel === 'items'">
          <select v-model="placement" aria-label="插入位置" class="w-full rounded-lg border border-nanhu-border bg-white px-2 py-2 text-xs text-nanhu-ink-muted">
            <option value="after">插入当前环节之后</option><option value="before">插入当前环节之前</option><option value="end">添加到节目末尾</option>
          </select>
          <div class="p2-palette">
            <button v-for="key in stepTypes" :key="key" class="group relative flex flex-col items-center justify-center gap-1 rounded-lg border border-nanhu-border/70 bg-nanhu-paper/60 px-1 py-1.5 text-xs font-medium hover:border-nanhu-jade/40 hover:bg-nanhu-mist disabled:opacity-40"
              :disabled="full" :aria-label="`插入${stepMeta(key).name}`" @click="add(key)">
              <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border" :class="stepMeta(key).badge">
                <component :is="stepMeta(key).icon" class="h-4 w-4" />
              </span>
              {{ stepMeta(key).name }}<Plus class="absolute right-1 top-1 h-3 w-3 text-nanhu-ink-subtle group-hover:text-nanhu-jade" />
            </button>
          </div>
          <p v-if="full" class="text-xs text-amber-800">已达 60 个环节上限</p>
        </template>
        <template v-else>
          <p v-if="!templates.length" class="text-xs leading-5 text-nanhu-ink-muted">把编排另存为模板，即可在这里复用。</p>
          <button v-for="t in templates" :key="t.program_id" class="block w-full rounded-xl border border-nanhu-border p-3 text-left text-xs hover:bg-nanhu-mist" @click="useTemplate(t)">
            <strong class="block break-words text-nanhu-jade">{{ t.name }}</strong>
            <span class="mt-1 block tabular-nums text-nanhu-ink-muted">{{ t.items.length }} 步 · {{ clockText(t.duration_sec) }}</span>
          </button>
        </template>
      </aside>
      <section class="studio-preview" aria-label="本机预览">
        <RobotPreview :player="player" :validated="!!preview && !saving" />
        <div class="preview-transport">
          <span class="time-readout">{{ timecode(elapsed) }} <span>/ {{ timecode(localPlan.duration_sec) }}</span></span>
          <div class="flex items-center justify-center gap-1.5">
            <button type="button" title="上一环节" aria-label="上一环节" :disabled="!index" @click="seekTo(index-1)"><SkipBack /></button>
            <button type="button" class="preview-play" data-testid="timeline-play" :title="waiting ? '确认并继续预览' : '播放或暂停（空格）'"
              :aria-label="waiting ? '确认并继续预览' : playing ? '暂停预览' : '播放预览'" :disabled="!preview" @click="togglePlayer">
              <component :is="waiting ? Check : playing ? Pause : Play" :fill="waiting ? 'none' : 'currentColor'" />
            </button>
            <button type="button" title="下一环节" aria-label="下一环节" :disabled="index >= draft.items.length-1" @click="seekTo(index+1)"><SkipForward /></button>
          </div>
          <div class="flex items-center justify-end gap-1">
            <button type="button" :aria-pressed="localSound" aria-label="本机试听" :disabled="!soundSupported" :title="soundSupported ? '随时间轴用本机音色朗读' : '浏览器不支持离线试听'" @click="localSound = !localSound">
              <component :is="localSound ? Volume2 : VolumeX" />
            </button>
            <select v-model.number="speed" aria-label="预览倍速"><option v-for="n in [0.5,1,2,4,8]" :key="n" :value="n">{{ n }}×</option></select>
          </div>
        </div>
      </section>
      <aside ref="inspector" class="p2-inspector min-w-0 space-y-2 p-3">
        <ProgramInspector :key="index" :number="stepNumber(index)" :step="current" :estimate="localPlan.items[index]" :track="track" :gestures="gestures" :dances="dances" :screens="screens"
          @track="seekTo(index,seconds,$event)" @patch="patchStep" />
      </aside>
      <ProgramTimeline :items="localPlan.items" :index="index" :track="track" :seconds="seconds" :playing="playing" :disabled="saving"
        @seek="seekTo" @retime="retime" @resize="resizeScreen" @reorder="reorder" @copy="add('copy')" @remove="changeHistory(remove)" />
    </fieldset>
    <footer class="flex flex-wrap items-center justify-between gap-2 border-t border-nanhu-border px-4 py-2.5 text-xs text-nanhu-ink-muted">
      <div class="flex flex-wrap items-center gap-2">
        <strong class="text-nanhu-jade">{{ draft.items.length }} 个环节</strong>
        <span v-if="preview" class="tabular-nums">约 {{ timecode(preview.duration_sec) }}{{ preview.has_wait ? ' + 人工等待' : '' }}</span>
        <span v-else-if="!warning">正在校验时间轴…</span>
        <span v-if="preview && !warning" class="inline-flex items-center gap-1 text-nanhu-jade"><Check class="h-4 w-4" />编排校验通过</span>
      </div>
      <span v-if="isReviewed">AI 编排修改后需重新预览确认</span>
      <button v-else-if="!initial.is_template" class="p2-btn" :disabled="saving || startBlocked || !!warning" @click="save('play')"><Play />保存并演出</button>
    </footer>
  </section>
</template>
