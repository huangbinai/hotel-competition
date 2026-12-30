<script setup lang="ts">
import { ArrowLeft, BookmarkPlus, Check, ChevronDown, Pause, Play, Plus, Redo2, Save, SkipBack, SkipForward, Undo2, Volume2, VolumeX } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { THEME_OPTIONS } from '@/data/hotelCatalog'
import { api, formatApiError, type CatalogItem, type HeadScreenAsset, type ProgramDraft, type ProgramItem, type ProgramItemType, type ProgramPlan, type ProgramRecord } from '@/services/api'
import ProgramInspector from './ProgramInspector.vue'
import ProgramDiagnostics from './ProgramDiagnostics.vue'
import ProgramRehearsal from './ProgramRehearsal.vue'
import RobotPreview from './RobotPreview.vue'
import { clockText, draftOf, newDraft, newStep, stepMeta, stepTypes } from './steps'
import ProgramTimeline from './ProgramTimeline.vue'
import { canLayer, clipsFor, firstTrack, groupOf, hasTrack, itemCount, layerAt, layersOf, moveClip, stepNumber,
  timecode, trackStart, type Clip, type Track } from './tracks'
import { collision, isolatedClip, nextFree, project, shiftPart, splitScreen, withoutClip } from './editing'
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
const { draft, current, index, dirty, canUndo, canRedo, patchTitle, replaceItems, insert, select, move, remove, applyTemplate, undo, redo } = useTimeline(initial)
const panel = ref<'items' | 'templates'>('items')
const saving = ref(false)
const error = ref('')
const preview = ref<ProgramPlan>()
const warning = ref('')
const rehearsal = ref<ProgramPlan>()
const previewing = ref(false)
const track = ref<Track>(firstTrack(current.value))
const layer = ref(0)
const clipSelected = ref(false)
const transition = ref(false)
const part = computed(() => current.value && layerAt(current.value, layer.value))
const lengths = computed(() => new Map([...props.gestures, ...props.dances].map(g => [g.id, g.duration_sec || 4])))
const estimates = new WeakMap<ProgramItem, ProgramItem>()
const localPlan = computed<ProgramPlan>(() => {
  if (preview.value) return preview.value
  const items = draft.value.items.map(s => {
    const known = estimates.get(s)
    return known || project(s, lengths.value)
  })
  return { ...draft.value, items, duration_sec: items.reduce((sum,s) => sum + (s.estimated_sec || 0), 0),
    has_motion: items.some(s => hasTrack(s, 'motion')), has_wait: items.some(s => s.type === 'wait') }
})
const player = useProgramPlayer(localPlan)
const { seconds, elapsed, playing, waiting, soundSupported, localSound, speed } = player
const inspector = ref<HTMLElement>()
const summaryOpen = ref(false)
const placement = ref<'parallel' | 'after' | 'before' | 'end'>('parallel')
const estimate = computed(() => current.value && layerAt(localPlan.value.items[index.value], layer.value))
const inspectorStep = computed(() => current.value?.layers && !clipSelected.value
  ? { ...part.value, label: current.value.label } : part.value)
const selection = computed(() => {
  const cue = localPlan.value.items[index.value]
  return cue && clipsFor(cue, cue.estimated_sec || 0).find(c => c.track === track.value && (c.layer ?? 0) === layer.value &&
    !!c.transition === transition.value)
})
const split = computed(() => clipSelected.value && selection.value && !full.value
  ? splitScreen(localPlan.value.items[index.value], selection.value, seconds.value) : undefined)
const notice = ref('')
let noticeTimer = 0
function inform(message: string) {
  window.clearTimeout(noticeTimer)
  notice.value = message
  noticeTimer = window.setTimeout(() => { notice.value = '' }, 3800)
}
const full = computed(() => itemCount(draft.value.items) >= 60)
const title = computed(() => initial.is_template ? '编辑预设' : editingId ? '编排工作台' : '新建节目')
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
watch(draft, value => {
  const request = ++version
  preview.value = undefined
  error.value = warning.value = notice.value = ''
  window.clearTimeout(previewTimer)
  if (value.items.length) previewTimer = window.setTimeout(() => void compile(value, request), 140)
  if (playing.value || player.listening.value || !value.items.length) player.seek(index.value, false, seconds.value)
}, { immediate: true, flush: 'sync' })

function seekTo(i: number, offset = 0, key?: Track, n?: number, scrub = false, cut = false) {
  const cue = localPlan.value.items[i]
  if (saving.value || !cue) return
  const parts = layersOf(cue)
  const prior = i === index.value && parts[layer.value] ? layer.value : 0
  if (n === undefined && key) {
    const clips = clipsFor(cue, cue.estimated_sec || 0).filter(c => c.track === key)
    const match = clips.find(c => c.start <= offset && c.start + c.length > offset) ?? clips[0]
    n = match?.layer
    cut = !!match?.transition
  }
  const target = n ?? (scrub || key ? prior : 0)
  const actual = parts[target] || cue
  layer.value = target
  track.value = key ?? (scrub && hasTrack(actual, track.value) ? track.value : firstTrack(actual))
  if (!scrub || i !== index.value) {
    clipSelected.value = !!key && canLayer(cue) && hasTrack(actual, key)
    transition.value = cut
  }
  select(i)
  player.seek(i, false, offset)
}
function pickLayer(n: number) {
  const p = layerAt(localPlan.value.items[index.value], n)
  const key = firstTrack(p)
  seekTo(index.value, trackStart(p, key), key, n)
}
function patchPart(patch: Partial<ProgramItem>, typingKey = '', strict = false) {
  if (!part.value || saving.value) return false
  if ('label' in patch && current.value.layers && !clipSelected.value) {
    const items = [...draft.value.items]
    items[index.value] = { ...current.value, label: patch.label }
    replaceItems(items, index.value, `${index.value}-group-name`)
    return true
  }
  const updated = { ...part.value, ...patch }
  if ('gesture_id' in patch) {
    delete updated.motion_sec
    delete updated.motion_label
  }
  if ('text' in patch || 'lang' in patch) delete updated.speech_sec
  if ('prompt_text' in patch || 'lang' in patch) delete updated.prompt_sec
  const items = [...draft.value.items]
  const parts = [...layersOf(current.value)]
  parts[layer.value] = updated
  const cue = groupOf(parts, current.value.label)
  const problem = strict && collision(project(cue, lengths.value))
  if (problem) { inform(problem); return false }
  if (!updated.asset_id || !updated.expression_id) transition.value = false
  items[index.value] = cue
  replaceItems(items, index.value, typingKey && `${index.value}-${layer.value}-${typingKey}`)
  return true
}
function retime(i: number, clip: Clip, start: number) {
  const item = localPlan.value.items[i]
  if (saving.value || !canLayer(item)) return
  const p = layerAt(item, clip.layer)
  const patch = moveClip(p, clip, start)
  const updated = { ...p, ...patch }
  const at = trackStart(updated, clip.track) + (clip.transition ? updated.expression_delay_sec || 0 : 0)
  seekTo(i, clip.start, clip.track, clip.layer ?? 0, false, clip.transition)
  if (Math.abs(at - clip.start) > .0001 && patchPart(patch, '', true)) seekTo(i, at, clip.track, clip.layer ?? 0, false, clip.transition)
}
function resizeScreen(i: number, patch: Partial<ProgramItem>, n = 0) {
  if (!canLayer(draft.value.items[i])) return
  seekTo(i, i === index.value ? seconds.value : 0, 'screen', n)
  if (patchPart(patch, '', true)) player.seek(i, false, trackStart(estimate.value, 'screen'))
}
function appendLayer(i: number, addition: ProgramItem, at: number) {
  const cue = localPlan.value.items[i]
  if (!canLayer(cue) || saving.value) return
  if (full.value) { inform('已达 60 个片段上限'); return }
  const start = nextFree(cue, project(addition, lengths.value), at)
  if (start > 600) { inform('当前位置没有可用空隙，请新建顺序环节。'); return }
  const items = [...draft.value.items]
  const parts = [...layersOf(items[i]), shiftPart(addition, start)]
  items[i] = groupOf(parts, items[i].label)
  replaceItems(items, i)
  seekTo(i, start, firstTrack(addition), parts.length - 1)
  if (start > at + .06) inform(`同轨已占用，已接在 ${+start.toFixed(1)} 秒处`)
}
function add(type: ProgramItemType | 'copy', target = index.value, offset = seconds.value, dropped = false) {
  if (full.value || saving.value) return
  const items = draft.value.items
  if (type !== 'copy' && (dropped || placement.value === 'parallel') && items[target]?.gesture_id?.startsWith('sync_work_')) {
    inform('灵创作品自带动作和音频，请在作品前后添加独立环节。')
    return
  }
  if (type !== 'copy' && (dropped || placement.value === 'parallel') && canLayer(items[target]) && canLayer(newStep(type))) {
    appendLayer(target, newStep(type), offset)
    return
  }
  if (type === 'copy' && current.value && itemCount(items) + layersOf(current.value).length > 60) {
    inform('复制后将超过 60 个片段上限'); return
  }
  const at = !items.length ? 0 : type === 'copy' || dropped || placement.value === 'after' || placement.value === 'parallel'
    ? target + 1 : placement.value === 'before' ? target : items.length
  insert(type, at)
  seekTo(at)
}
function addTrackAt(i: number, key: Track, at: number) {
  appendLayer(i, newStep(key === 'screen' ? 'expression' : key === 'speech' ? 'speech' : 'gesture'), at)
}
function duplicate(asClip = clipSelected.value) {
  if (!asClip || !selection.value || !canLayer(current.value)) return add('copy')
  const c = selection.value
  const copy = isolatedClip(current.value, layer.value, c.track, 0)
  if (c.track === 'screen' && copy.type === 'scene' && copy.asset_id && copy.expression_id) {
    if (c.transition) delete copy.asset_id
    else delete copy.expression_id
    delete copy.expression_delay_sec
    copy.duration_sec = Math.max(.5, Math.min(600, c.length))
  }
  appendLayer(index.value, copy, c.start + c.length)
}
function divide() {
  if (!split.value || saving.value) return
  const items = [...draft.value.items]
  items[index.value] = split.value
  replaceItems(items, index.value)
  seekTo(index.value, +seconds.value.toFixed(1), 'screen', layer.value + 1)
}
function selectAfterDelete() {
  // A second Delete should still operate on one visible clip, never silently
  // expand the selection to every surviving layer in the cue.
  const cue = localPlan.value.items[index.value]
  if (!canLayer(cue)) return seekTo(index.value)
  const at = Math.min(seconds.value, cue.estimated_sec || 0)
  const clips = clipsFor(cue, cue.estimated_sec || 0)
  const distance = (c: Clip) => Math.max(c.start - at, at - c.start - c.length, 0)
  const nearest = clips.sort((a,b) => Number(b.track === track.value) - Number(a.track === track.value) ||
    distance(a) - distance(b))[0]
  seekTo(index.value, at, nearest?.track, nearest?.layer ?? 0, false, nearest?.transition)
}
function deleteSelection(asClip = clipSelected.value, wholeTrack = false) {
  if (!current.value || saving.value) return
  if (asClip && canLayer(current.value)) {
    // Detach linked followers using their last projected start, including
    // fresh speech estimates that may not be stored on the raw draft.
    const cue = localPlan.value.items[index.value]
    const next = withoutClip(cue, layer.value, track.value, wholeTrack ? undefined : transition.value)
    if (next === cue) return
    if (next) {
      const items = [...draft.value.items]
      items[index.value] = next
      replaceItems(items, index.value)
      selectAfterDelete()
      inform('已删除片段 · Ctrl+Z 撤销')
      return
    }
  }
  remove()
  if (asClip && current.value) selectAfterDelete()
  else seekTo(index.value)
  inform('已删除环节 · Ctrl+Z 撤销')
}
function combine() {
  const i = index.value
  const items = [...draft.value.items]
  if (!canLayer(items[i - 1]) || !canLayer(items[i])) return
  const previous = layersOf(items[i - 1])
  const grouped = groupOf([...previous, ...layersOf(items[i])], items[i - 1].label)
  const problem = collision(project(grouped, lengths.value))
  if (problem) { inform(problem); return }
  items.splice(i - 1, 2, grouped)
  replaceItems(items, i - 1)
  pickLayer(previous.length)
}
function ungroup() {
  const i = index.value
  if (!current.value?.layers) return
  const items = [...draft.value.items]
  items.splice(i, 1, ...current.value.layers)
  replaceItems(items, i + layer.value)
  seekTo(index.value)
}
function transfer(from: number, clip: Clip, to: number, offset: number) {
  if (from === to || saving.value || clip.transition) return
  const items = [...draft.value.items]
  if (items.slice(Math.min(from, to), Math.max(from, to) + 1).some(s => !canLayer(s))) {
    inform('不能跨过人工确认、联动合影或灵创整包。'); return
  }
  const addition = isolatedClip(items[from], clip.layer ?? 0, clip.track, offset)
  if (clip.track === 'screen' && addition.type === 'scene' && addition.asset_id && addition.expression_id) {
    addition.duration_sec = addition.expression_delay_sec ?? 1.5
    addition.screen_end = 'timed'
    delete addition.expression_id
    delete addition.expression_delay_sec
  }
  const parts = [...layersOf(items[to]), addition]
  const target = groupOf(parts, items[to].label)
  const problem = collision(project(target, lengths.value))
  if (problem) { inform(problem); return }
  const rest = withoutClip(localPlan.value.items[from], clip.layer ?? 0, clip.track, false)
  items[to] = target
  if (rest) items[from] = rest
  else { items.splice(from, 1); if (from < to) to-- }
  if (itemCount(items) > 60) { inform('移动后将超过 60 个片段上限'); return }
  replaceItems(items, to)
  seekTo(to, trackStart(addition, clip.track), clip.track, parts.length - 1)
  inform('已移入并行组，按落点时间触发 · Ctrl+Z 撤销')
}
function paletteDrag(e: DragEvent, key: ProgramItemType) {
  if (!e.dataTransfer) return
  e.dataTransfer.effectAllowed = 'copy'
  e.dataTransfer.setData('application/x-hotel-clip', key)
}
function paletteDrop(e: DragEvent, i = 0, offset = 0) {
  const key = e.dataTransfer?.getData('application/x-hotel-clip') as ProgramItemType
  if (stepTypes.includes(key)) add(key, i, offset, true)
}
function reorder(source: number, target: number) {
  move(source, target)
  seekTo(target)
}
function changeHistory(action: () => void) {
  const prior = layer.value
  action()
  if (current.value) seekTo(index.value, 0, undefined, prior < layersOf(current.value).length ? prior : 0)
}
function togglePlayer() {
  if (preview.value && !saving.value && !rehearsal.value) player.toggle()
}
watch(player.index, i => {
  if (index.value !== i && draft.value.items[i]) {
    select(i)
    layer.value = 0
    transition.value = false
    clipSelected.value = false
    track.value = firstTrack(current.value)
  }
}, { flush: 'sync' })
watch([index, track, layer], () => { if (inspector.value) inspector.value.scrollTop = 0 })
watch(player.step, step => {
  if (!playing.value && seconds.value > (step.estimated_sec ?? 0)) seconds.value = step.estimated_sec || 0
})
function useTemplate(template: ProgramRecord) {
  if (current.value && !window.confirm(`用《${template.name}》替换当前编排？可撤销，不影响原预设。`)) return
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
  if (!current.value || previewing.value || saving.value) return
  player.seek(index.value, false, seconds.value)
  window.clearTimeout(previewTimer)
  previewing.value = true
  const request = ++version
  const result = preview.value || await compile(draft.value, request)
  if (result && version === request) rehearsal.value = result
  previewing.value = false
}
async function save(mode: 'save' | 'play' | 'template' | 'copy') {
  if (!current.value || saving.value || rehearsal.value || (isReviewed.value && mode !== 'save')) return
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
  const key = e.key.toLowerCase()
  const modifier = e.ctrlKey || e.metaKey
  const target = e.target as HTMLElement
  if (target?.closest?.('input,textarea,select,canvas,[contenteditable]') && !(modifier && key === 's')) return
  if (!modifier) {
    if (e.code === 'Space' && !e.repeat && !target?.closest?.('button:not(.track-clip,.cue-name),summary')) {
      e.preventDefault()
      togglePlayer()
    } else if (['delete','backspace'].includes(key) && current.value) {
      e.preventDefault()
      if (!e.repeat) deleteSelection(!e.shiftKey && clipSelected.value)
    } else if (selection.value && clipSelected.value && ['arrowleft','arrowright'].includes(key) && !e.defaultPrevented) {
      e.preventDefault()
      retime(index.value, selection.value, selection.value.start + (key === 'arrowleft' ? -1 : 1) * (e.shiftKey ? 1 : .1))
    }
    return
  }
  if (!['s', 'z', 'y', 'd', 'b'].includes(key)) return
  e.preventDefault()
  if (key === 's') void save('save')
  else if (key === 'b') divide()
  else if (key === 'd') duplicate()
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
  window.clearTimeout(noticeTimer)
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
        <button v-if="!initial.is_template && !isReviewed" class="p2-btn" :disabled="saving || !current" @click="save('template')"><BookmarkPlus />另存为预设</button>
        <button class="p2-btn" :disabled="saving || previewing || !current" @click="rehearse"><Play />模拟彩排</button>
        <button class="p2-btn primary" data-testid="studio-save" :disabled="saving || !current" @click="save('save')">
          <Save />{{ saving ? '保存中…' : initial.is_template ? '保存预设' : isReviewed ? '保存并预览确认' : '保存节目' }}
        </button>
      </div>
    </header>
    <fieldset v-if="summaryOpen" class="grid gap-3 border-b border-nanhu-border bg-nanhu-mist/50 p-3 sm:grid-cols-[15rem_1fr]" :disabled="saving">
      <label class="p2-field">适用场景<select :value="draft.theme" @change="patchTitle('theme', ($event.target as HTMLSelectElement).value)">
        <option v-for="t in THEME_OPTIONS" :key="t.value" :value="t.value">{{ t.label }}</option>
      </select></label>
      <label class="p2-field">节目简介<input :value="draft.description" maxlength="400" @input="patchTitle('description', ($event.target as HTMLInputElement).value)" /></label>
    </fieldset>
    <div v-if="error || warning" role="alert" class="flex flex-wrap items-center gap-2 border-b border-nanhu-cinnabar/25 bg-nanhu-cinnabar-wash px-4 py-2 text-sm text-nanhu-cinnabar">
      {{ error || warning }}
      <button v-if="error && editingId && !isReviewed" class="p2-btn" :disabled="saving" @click="save('copy')">保存为新副本</button>
    </div>
    <ProgramDiagnostics v-if="preview && (preview.diagnostics?.length || preview.static_items?.length)" :plan="preview"
      class="border-b border-nanhu-border px-3 py-2" selectable @select="seekTo($event)" />
    <fieldset :disabled="saving" class="p2-columns min-w-0">
      <aside class="p2-library min-w-0 space-y-2.5 p-3">
        <div class="flex gap-1 rounded-lg bg-nanhu-mist p-1">
          <button v-for="key in (['items','templates'] as const)" :key="key" class="flex-1 rounded-md py-1.5 text-xs font-semibold"
            :class="panel === key ? 'bg-white text-nanhu-jade shadow-sm' : 'text-nanhu-ink-muted'" :aria-pressed="panel === key" @click="panel = key">
            {{ key === 'items' ? '环节库' : '预设' }}
          </button>
        </div>
        <template v-if="panel === 'items'">
          <select v-model="placement" aria-label="插入位置" class="w-full rounded-lg border border-nanhu-border bg-white px-2 py-2 text-xs text-nanhu-ink-muted">
            <option value="parallel">并行 · 添加到播放头</option>
            <option value="after">顺序 · 当前环节之后</option><option value="before">顺序 · 当前环节之前</option><option value="end">顺序 · 节目末尾</option>
          </select>
          <div class="p2-palette">
            <button v-for="key in stepTypes" :key="key" class="group relative flex flex-col items-center justify-center gap-1 rounded-lg border border-nanhu-border bg-white px-1 py-1.5 text-xs font-medium text-nanhu-ink transition-colors hover:border-nanhu-jade/40 hover:bg-nanhu-mist/60 disabled:opacity-40"
              :disabled="full" :aria-label="`插入${stepMeta(key).name}`" draggable="true"
              :title="canLayer({type:key}) ? '点击添加，或拖到时间轴上的目标位置' : '独立环节，按顺序执行'"
              @dragstart="paletteDrag($event,key)" @click="add(key)">
              <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border" :class="stepMeta(key).badge">
                <component :is="stepMeta(key).icon" class="h-4 w-4" />
              </span>
              {{ stepMeta(key).name }}<Plus class="absolute right-1 top-1 h-3 w-3 text-nanhu-ink-subtle group-hover:text-nanhu-jade" />
            </button>
          </div>
          <p v-if="full" class="text-xs text-nanhu-gold-dark">已达 60 个片段上限</p>
          <p v-else class="text-[11px] leading-5 text-nanhu-ink-muted">可拖到时间轴上。合影和人工确认单独执行。</p>
        </template>
        <template v-else>
          <p v-if="!templates.length" class="text-xs leading-5 text-nanhu-ink-muted">把编排另存为预设，即可在这里复用。</p>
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
        <label v-if="current?.layers" class="p2-field">并行组 · {{ current.layers.length }} 个片段
          <select aria-label="选择并行片段" :value="layer" @change="pickLayer(Number(($event.target as HTMLSelectElement).value))">
            <option v-for="(p,n) in localPlan.items[index].layers" :key="n" :value="n">{{ n + 1 }} · {{ timecode(trackStart(p,firstTrack(p))) }} · {{ p.text || p.label || stepMeta(p.type).name }}</option>
          </select>
        </label>
        <ProgramInspector v-if="inspectorStep && estimate" :key="`${index}-${layer}`" :number="stepNumber(index)" :step="inspectorStep" :group="current"
          :estimate="estimate" :track="track" :gestures="gestures" :dances="dances" :screens="screens"
          @track="seekTo(index,seconds,$event,part && hasTrack(part,$event) ? layer : undefined)" @patch="patchPart" @remove="deleteSelection(true,true)" />
        <div v-else class="flex h-full flex-col items-center justify-center gap-2 p-4 text-center text-xs leading-5 text-nanhu-ink-muted">
          <strong class="text-sm text-nanhu-jade">片段属性</strong>
          <p>选中片段后，在这里编辑内容、起点和触发方式。</p>
        </div>
      </aside>
      <ProgramTimeline v-if="current" :items="localPlan.items" :index="index" :track="track" :layer="layer" :selected-clip="clipSelected"
        :seconds="seconds" :playing="playing" :disabled="saving" :notice="notice" :transition="transition" :can-split="!!split"
        @seek="seekTo" @retime="retime" @resize="resizeScreen" @reorder="reorder" @copy="duplicate" @remove="deleteSelection"
        @combine="combine" @ungroup="ungroup" @transfer="transfer" @insert="addTrackAt" @palette="paletteDrop" @split="divide" />
      <section v-else class="timeline empty-timeline" aria-label="空时间轴" @dragover.prevent @drop.prevent="paletteDrop($event)">
        <strong>把第一个环节拖到这里</strong>
        <span>也可以点击环节库里的素材，或从预设开始。</span>
        <button v-if="canUndo" @click="changeHistory(undo)"><Undo2 class="h-4 w-4" />撤销删除</button>
        <button v-else-if="templates.length" @click="panel='templates'">浏览预设</button>
      </section>
    </fieldset>
    <footer class="flex flex-wrap items-center justify-between gap-2 border-t border-nanhu-border px-4 py-2.5 text-xs text-nanhu-ink-muted">
      <div class="flex flex-wrap items-center gap-2">
        <strong class="text-nanhu-jade">{{ draft.items.length }} 个环节</strong>
        <span v-if="preview" class="tabular-nums">约 {{ timecode(preview.duration_sec) }}{{ preview.has_wait ? ' + 人工等待' : '' }}</span>
        <span v-else-if="current && !warning">正在校验时间轴…</span>
        <span v-if="preview && !warning" class="inline-flex items-center gap-1 text-nanhu-jade"><Check class="h-4 w-4" />编排校验通过</span>
      </div>
      <span v-if="isReviewed">AI 编排修改后需重新预览确认</span>
      <button v-else-if="!initial.is_template" class="p2-btn" :disabled="saving || startBlocked || !!warning || !current" @click="save('play')"><Play />保存并演出</button>
    </footer>
  </section>
</template>
