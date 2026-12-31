<script setup lang="ts">
import { ArrowLeft, Camera, Check, ChevronDown, Hand, Pause, Play, Plus, Redo2, Save, SkipBack, SkipForward, Smile, Undo2, Volume2, VolumeX } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { LANG_LABELS, THEME_OPTIONS } from '@/data/hotelCatalog'
import { api, formatApiError, type CatalogItem, type HeadScreenAsset, type ProgramDraft, type ProgramPlan, type ProgramRecord } from '@/services/api'
import ProgramInspector from './ProgramInspector.vue'
import ProgramRehearsal from './ProgramRehearsal.vue'
import ProgramTimeline from './ProgramTimeline.vue'
import RobotPreview from './RobotPreview.vue'
import { hasLowerBody } from './robotMotion'
import { draftOf } from './steps'
import {
  clampClipStart, estimateSpeechSec, findNextFreeStart, fromBackendItems, insertPhotoCombo, isSyncWork,
  mapGlobalTimeToPlan, mapPlanTimeToGlobal, MAX_STUDIO_ITEMS, minScreenDuration, nextStudioId, round1,
  safePausePosition, splitScreenClip, toBackendItems, totalDuration,
  type StudioClip, type StudioDoc, type StudioPause, type StudioTrack
} from './studioModel'
import { timecode } from './tracks'
import { useProgramPlayer } from './useProgramPlayer'

const props = defineProps<{
  source: ProgramRecord | null
  gestures: CatalogItem[]
  dances: CatalogItem[]
  screens: HeadScreenAsset[]
  startBlocked: boolean
  asCopy?: boolean
  templates?: ProgramRecord[]
}>()
const emit = defineEmits<{ close: []; saved: [record: ProgramRecord, play: boolean]; template: [record: ProgramRecord] }>()

const lengths = computed(() => new Map([...props.gestures, ...props.dances].map(g => [g.id, g.duration_sec || 4])))
const danceIds = computed(() => new Set(props.dances.map(d => d.id)))

function buildInitialDoc(): StudioDoc {
  const base = props.source ? draftOf(props.source) : { name: '未命名节目', theme: 'custom', description: '', items: [] }
  if (props.asCopy) {
    delete base.revision
    base.is_template = false
  }
  const { clips, pauses } = fromBackendItems(base.items, lengths.value)
  return {
    name: base.name,
    theme: base.theme || 'custom',
    description: base.description || '',
    revision: base.revision,
    is_template: false,
    clips,
    pauses
  }
}

const initialDoc = buildInitialDoc()
const initialSnapshot = JSON.stringify(initialDoc)
const doc = shallowRef<StudioDoc>(initialDoc)
const past = shallowRef<StudioDoc[]>([])
const future = shallowRef<StudioDoc[]>([])
const dirty = computed(() => JSON.stringify(doc.value) !== initialSnapshot)
const canUndo = computed(() => past.value.length > 0)
const canRedo = computed(() => future.value.length > 0)
const editingId = props.asCopy ? undefined : props.source?.program_id
const isReviewed = computed(() => !!props.source?.review_state && props.source.review_state !== 'manual')

let lastEditKey = ''
let lastEditAt = 0
function commit(next: StudioDoc, typingKey = '') {
  if (next.clips.length + next.pauses.length > MAX_STUDIO_ITEMS) {
    inform(`已达 ${MAX_STUDIO_ITEMS} 个片段上限`)
    return
  }
  const now = Date.now()
  if (!typingKey || typingKey !== lastEditKey || now - lastEditAt > 900) {
    past.value = [...past.value.slice(-79), doc.value]
  }
  future.value = []
  lastEditKey = typingKey
  lastEditAt = now
  doc.value = next
}

function undo() {
  if (!past.value.length || saving.value) return
  future.value = [...future.value, doc.value]
  doc.value = past.value[past.value.length - 1]
  past.value = past.value.slice(0, -1)
  lastEditKey = ''
  clearOrKeepSelection()
}
function redo() {
  if (!future.value.length || saving.value) return
  past.value = [...past.value, doc.value]
  doc.value = future.value[future.value.length - 1]
  future.value = future.value.slice(0, -1)
  lastEditKey = ''
  clearOrKeepSelection()
}

const selectedId = ref<string | null>(initialDoc.clips[0]?.id ?? initialDoc.pauses[0]?.id ?? null)
const selectedKind = ref<'clip' | 'pause' | null>(initialDoc.clips[0] ? 'clip' : initialDoc.pauses[0] ? 'pause' : null)
const selectedClip = computed(() => selectedKind.value === 'clip' ? doc.value.clips.find(c => c.id === selectedId.value) ?? null : null)
const selectedPause = computed(() => selectedKind.value === 'pause' ? doc.value.pauses.find(p => p.id === selectedId.value) ?? null : null)
function clearOrKeepSelection() {
  if (selectedKind.value === 'clip' && !doc.value.clips.some(c => c.id === selectedId.value)) {
    selectedId.value = null; selectedKind.value = null
  }
  if (selectedKind.value === 'pause' && !doc.value.pauses.some(p => p.id === selectedId.value)) {
    selectedId.value = null; selectedKind.value = null
  }
}

const mediaTab = ref<StudioTrack>('screen')
const quickSpeechText = ref('欢迎各位嘉宾莅临嘉兴南湖雷迪森酒店！')
const quickSpeechLang = ref('zh')
const summaryOpen = ref(false)
const saving = ref(false)
const previewing = ref(false)
const rehearsal = ref<ProgramPlan>()
const error = ref('')
const warning = ref('')
const preview = ref<ProgramPlan>()
const notice = ref('')
let noticeTimer = 0
function inform(msg: string) {
  window.clearTimeout(noticeTimer)
  notice.value = msg
  noticeTimer = window.setTimeout(() => { notice.value = '' }, 3500)
}

const capacityFull = computed(() => doc.value.clips.length + doc.value.pauses.length >= MAX_STUDIO_ITEMS)
const usableScreens = computed(() => props.screens.filter(item => item.group !== '安全警示'))
const screenGroups = computed(() => [
  { label: '面部表情', items: usableScreens.value.filter(s => s.asset_id.startsWith('hotel_expr_')) },
  { label: '主题头屏', items: usableScreens.value.filter(s => s.asset_id.startsWith('hotel_banner_')) },
  { label: '评价码与倒计时', items: usableScreens.value.filter(s => !s.asset_id.startsWith('hotel_expr_') && !s.asset_id.startsWith('hotel_banner_')) }
].filter(g => g.items.length > 0))

const draftPayload = computed<ProgramDraft>(() => ({
  name: doc.value.name,
  theme: doc.value.theme,
  description: doc.value.description,
  revision: doc.value.revision,
  is_template: false,
  items: toBackendItems(doc.value.clips, doc.value.pauses, danceIds.value)
}))

const localPlan = computed<ProgramPlan>(() => {
  if (preview.value) return preview.value
  const items = draftPayload.value.items
  return {
    ...draftPayload.value,
    items,
    duration_sec: totalDuration(doc.value.clips, doc.value.pauses),
    has_motion: doc.value.clips.some(c => c.track === 'motion'),
    has_wait: doc.value.pauses.length > 0
  }
})

const player = useProgramPlayer(localPlan)
const { playing, waiting, soundSupported, localSound, speed } = player
const globalTime = ref(0)
const duration = computed(() => Math.max(totalDuration(doc.value.clips, doc.value.pauses), localPlan.value.duration_sec || 0))

watch([() => player.index.value, () => player.seconds.value], ([idx, sec]) => {
  if (playing.value) globalTime.value = mapPlanTimeToGlobal(localPlan.value, idx, sec)
})

function seekGlobal(sec: number) {
  const clamped = round1(Math.max(0, sec))
  globalTime.value = clamped
  const target = mapGlobalTimeToPlan(localPlan.value, clamped)
  player.seek(target.index, false, target.seconds)
}

function jumpBoundary(dir: -1 | 1) {
  const points = [0, duration.value, ...doc.value.clips.map(c => c.start), ...doc.value.pauses.map(p => p.at)]
    .map(round1)
    .sort((a, b) => a - b)
  const unique = points.filter((v, i) => i === 0 || v - points[i - 1] > 0.05)
  const cur = globalTime.value
  const target = dir < 0
    ? [...unique].reverse().find(v => v < cur - 0.05) ?? 0
    : unique.find(v => v > cur + 0.05) ?? duration.value
  seekGlobal(target)
}

let version = 0
let previewTimer = 0
async function compile(value: ProgramDraft, request: number) {
  try {
    const result = await api.previewProgram(value)
    if (request === version && result.program) {
      preview.value = result.program
      warning.value = ''
    }
    return result.program
  } catch (err) {
    if (request === version) warning.value = formatApiError(err)
  }
}

watch(draftPayload, value => {
  const request = ++version
  preview.value = undefined
  error.value = ''
  warning.value = ''
  window.clearTimeout(previewTimer)
  if (value.items.length) previewTimer = window.setTimeout(() => void compile(value, request), 140)
  if (playing.value || player.listening.value || !value.items.length) {
    const mapped = mapGlobalTimeToPlan(localPlan.value, globalTime.value)
    player.seek(mapped.index, false, mapped.seconds)
  }
}, { immediate: true })

function selectClip(id: string) {
  selectedId.value = id
  selectedKind.value = 'clip'
  const found = doc.value.clips.find(c => c.id === id)
  if (found) seekGlobal(found.start)
}
function selectPause(id: string) {
  selectedId.value = id
  selectedKind.value = 'pause'
}

function addScreenAsset(assetId: string, at = globalTime.value) {
  if (saving.value || capacityFull.value) return
  const dur = Math.max(minScreenDuration(assetId), 3)
  const start = findNextFreeStart(doc.value.clips, doc.value.pauses, 'screen', dur, at)
  const id = nextStudioId('screen')
  const clip: StudioClip = { id, track: 'screen', start, duration: dur, asset_id: assetId, screen_end: 'timed' }
  commit({ ...doc.value, clips: [...doc.value.clips, clip] })
  selectedId.value = id; selectedKind.value = 'clip'
  seekGlobal(start)
  if (start > at + 0.06) inform(`画面轨已占用，已放到 ${timecode(start)}`)
}

function addMotionAsset(item: CatalogItem, at = globalTime.value) {
  if (saving.value || capacityFull.value) return
  const dur = item.duration_sec || lengths.value.get(item.id) || 4
  const sync = Boolean(item.package || item.id.startsWith('sync_work_'))
  const start = findNextFreeStart(doc.value.clips, doc.value.pauses, 'motion', dur, at, sync)
  const id = nextStudioId('motion')
  const clip: StudioClip = {
    id, track: 'motion', start, duration: dur, gesture_id: item.id, label: item.label,
    motion_label: item.program_only ? item.label : undefined,
    motion_sec: item.program_only ? dur : undefined
  }
  commit({ ...doc.value, clips: [...doc.value.clips, clip] })
  selectedId.value = id; selectedKind.value = 'clip'
  seekGlobal(start)
  if (start > at + 0.06) inform(`动作轨已占用，已放到 ${timecode(start)}`)
}

function addSpeechClip(text = quickSpeechText.value, lang = quickSpeechLang.value, at = globalTime.value) {
  if (saving.value || capacityFull.value) return
  const clean = text.trim() || '欢迎各位莅临嘉兴南湖雷迪森酒店！'
  const dur = estimateSpeechSec(clean, lang)
  const start = findNextFreeStart(doc.value.clips, doc.value.pauses, 'speech', dur, at)
  const id = nextStudioId('speech')
  const clip: StudioClip = { id, track: 'speech', start, duration: dur, text: clean, lang, label: '语音播报' }
  commit({ ...doc.value, clips: [...doc.value.clips, clip] })
  selectedId.value = id; selectedKind.value = 'clip'
  seekGlobal(start)
  if (start > at + 0.06) inform(`语音轨已占用，已放到 ${timecode(start)}`)
}

function addPhotoCombo(at = globalTime.value) {
  if (saving.value) return
  if (doc.value.clips.length + doc.value.pauses.length + 3 > MAX_STUDIO_ITEMS) {
    inform('剩余片段额度不足（合影组合需 3 个片段）')
    return
  }
  const res = insertPhotoCombo(doc.value.clips, doc.value.pauses, at, lengths.value)
  if (!res.addedIds.length) {
    inform('当前位置附近空间不足，请移到空白处再插入合影')
    return
  }
  commit({ ...doc.value, clips: res.clips })
  selectedId.value = res.addedIds[1]
  selectedKind.value = 'clip'
  seekGlobal(at)
  inform('已插入合影组合（引导语 + 3-2-1 倒计时 + 比心姿势），可自由调整')
}

function quickAddTrack(track: StudioTrack, at: number) {
  if (track === 'screen') addScreenAsset('hotel_expr_smile', at)
  else if (track === 'speech') addSpeechClip(quickSpeechText.value, quickSpeechLang.value, at)
  else if (props.gestures[0]) addMotionAsset(props.gestures[0], at)
}

function addPauseAt(at = globalTime.value) {
  if (saving.value || capacityFull.value) return
  const safeAt = safePausePosition(doc.value.clips, at)
  const id = nextStudioId('pause')
  const pause: StudioPause = { id, at: safeAt, label: '请现场确认就绪', wait_role: 'host', wait_mode: 'required' }
  commit({ ...doc.value, pauses: [...doc.value.pauses, pause].sort((a, b) => a.at - b.at) })
  selectedId.value = id
  selectedKind.value = 'pause'
  if (safeAt > at + 0.05) inform(`已避开进行中的语音/动作，暂停点放在 ${timecode(safeAt)}`)
}

function patchClip(patch: Partial<StudioClip>, typingKey = '') {
  const cur = selectedClip.value
  if (!cur || saving.value) return
  let nextClip: StudioClip = { ...cur, ...patch }
  if (patch.start !== undefined) {
    nextClip.start = clampClipStart(doc.value.clips, doc.value.pauses, nextClip, patch.start)
  }
  if (nextClip.track === 'screen' && patch.duration !== undefined) {
    nextClip.duration = round1(Math.max(minScreenDuration(nextClip.asset_id), Math.min(600, patch.duration)))
  }
  commit({ ...doc.value, clips: doc.value.clips.map(c => c.id === cur.id ? nextClip : c) }, typingKey && `${cur.id}-${typingKey}`)
}

function patchPause(patch: Partial<StudioPause>, typingKey = '') {
  const cur = selectedPause.value
  if (!cur || saving.value) return
  const at = patch.at !== undefined ? safePausePosition(doc.value.clips, patch.at) : cur.at
  const nextPause: StudioPause = { ...cur, ...patch, at }
  commit({
    ...doc.value,
    pauses: doc.value.pauses.map(p => p.id === cur.id ? nextPause : p).sort((a, b) => a.at - b.at)
  }, typingKey && `${cur.id}-${typingKey}`)
}

function moveClip(id: string, start: number) {
  const cur = doc.value.clips.find(c => c.id === id)
  if (!cur || saving.value) return
  const safe = clampClipStart(doc.value.clips, doc.value.pauses, cur, start)
  commit({ ...doc.value, clips: doc.value.clips.map(c => c.id === id ? { ...c, start: safe } : c) })
  selectedId.value = id; selectedKind.value = 'clip'
}

function resizeScreen(id: string, start: number, dur: number) {
  const cur = doc.value.clips.find(c => c.id === id)
  if (!cur || cur.track !== 'screen' || saving.value) return
  const minDur = minScreenDuration(cur.asset_id)
  const nextDur = round1(Math.max(minDur, Math.min(600, dur)))
  commit({
    ...doc.value,
    clips: doc.value.clips.map(c => c.id === id ? { ...c, start: round1(start), duration: nextDur, screen_end: 'timed' } : c)
  })
}

function movePause(id: string, at: number) {
  if (saving.value) return
  const safe = safePausePosition(doc.value.clips, at)
  commit({ ...doc.value, pauses: doc.value.pauses.map(p => p.id === id ? { ...p, at: safe } : p).sort((a, b) => a.at - b.at) })
}

function duplicateSelected() {
  const cur = selectedClip.value
  if (!cur || saving.value || capacityFull.value) return
  const start = findNextFreeStart(doc.value.clips, doc.value.pauses, cur.track, cur.duration, cur.start + cur.duration, isSyncWork(cur))
  const id = nextStudioId(cur.track)
  commit({ ...doc.value, clips: [...doc.value.clips, { ...cur, id, start }] })
  selectedId.value = id; selectedKind.value = 'clip'
  seekGlobal(start)
  inform('已复制片段')
}

const canSplitSelected = computed(() => {
  const cur = selectedClip.value
  if (!cur || cur.track !== 'screen') return false
  const minDur = minScreenDuration(cur.asset_id)
  return globalTime.value - cur.start >= minDur && cur.start + cur.duration - globalTime.value >= minDur
})

function splitSelected() {
  if (!canSplitSelected.value || !selectedClip.value || saving.value || capacityFull.value) return
  const res = splitScreenClip(doc.value.clips, selectedClip.value.id, globalTime.value)
  if (!res.newId) return
  commit({ ...doc.value, clips: res.clips })
  selectedId.value = res.newId; selectedKind.value = 'clip'
  inform('已分割画面 · Ctrl+Z 撤销')
}

function removeSelected() {
  if (!selectedId.value || saving.value) return
  if (selectedKind.value === 'pause') {
    commit({ ...doc.value, pauses: doc.value.pauses.filter(p => p.id !== selectedId.value) })
    selectedId.value = null; selectedKind.value = null
    inform('已删除暂停点 · Ctrl+Z 撤销')
  } else {
    commit({ ...doc.value, clips: doc.value.clips.filter(c => c.id !== selectedId.value) })
    selectedId.value = null; selectedKind.value = null
    inform('已删除片段 · Ctrl+Z 撤销')
  }
}

function startPaletteDrag(e: DragEvent, payload: { track: StudioTrack; asset_id?: string; gesture_id?: string; speech?: boolean }) {
  if (!e.dataTransfer) return
  e.dataTransfer.effectAllowed = 'copy'
  e.dataTransfer.setData('application/x-hotel-asset', JSON.stringify(payload))
}

function onTimelineDrop(e: DragEvent, _track: StudioTrack, at: number) {
  const raw = e.dataTransfer?.getData('application/x-hotel-asset')
  if (!raw) return
  try {
    const payload = JSON.parse(raw) as { track: StudioTrack; asset_id?: string; gesture_id?: string; speech?: boolean }
    if (payload.track === 'screen' && payload.asset_id) addScreenAsset(payload.asset_id, at)
    else if (payload.track === 'motion' && payload.gesture_id) {
      const item = [...props.gestures, ...props.dances].find(g => g.id === payload.gesture_id)
      if (item) addMotionAsset(item, at)
    } else if (payload.track === 'speech') {
      addSpeechClip(quickSpeechText.value, quickSpeechLang.value, at)
    }
  } catch { /* ignore invalid drop data */ }
}

function togglePlay() {
  if (!preview.value || saving.value || rehearsal.value) return
  if (!playing.value && !waiting.value) {
    const target = mapGlobalTimeToPlan(localPlan.value, globalTime.value)
    player.seek(target.index, true, target.seconds)
    return
  }
  player.toggle()
}

async function rehearse() {
  if (!doc.value.clips.length || previewing.value || saving.value) return
  player.seek(player.index.value, false, player.seconds.value)
  window.clearTimeout(previewTimer)
  previewing.value = true
  const request = ++version
  const result = preview.value || await compile(draftPayload.value, request)
  if (result && version === request) rehearsal.value = result
  previewing.value = false
}

async function save(mode: 'save' | 'play' | 'copy') {
  if (!draftPayload.value.items.length || saving.value || rehearsal.value) return
  const payload: ProgramDraft = { ...draftPayload.value, name: doc.value.name.trim() }
  if (mode === 'copy') {
    delete payload.revision
    payload.name = `${payload.name.slice(0, 74)}（副本）`
  }
  if (!payload.name) { error.value = '请输入节目名称'; return }
  player.seek(player.index.value, false, player.seconds.value)
  saving.value = true
  error.value = ''
  try {
    const result = editingId && mode !== 'copy'
      ? await api.updateProgram(editingId, payload)
      : await api.createProgram(payload)
    if (!result.ok || !result.program) throw new Error('节目保存失败，请检查服务连接')
    emit('saved', result.program, mode === 'play')
  } catch (err) {
    error.value = formatApiError(err)
  } finally {
    saving.value = false
  }
}

function canLeave() {
  return !saving.value && (!dirty.value || window.confirm('当前编排尚未保存，确认放弃修改并离开？'))
}
function close() { if (canLeave()) emit('close') }
function beforeUnload(e: BeforeUnloadEvent) {
  if (dirty.value || saving.value) { e.preventDefault(); e.returnValue = '' }
}

function shortcut(e: KeyboardEvent) {
  if (saving.value || e.isComposing || rehearsal.value || e.altKey) return
  if (document.querySelector('dialog[open]')) return
  const key = e.key.toLowerCase()
  const mod = e.ctrlKey || e.metaKey
  const target = e.target as HTMLElement
  if (target?.closest?.('input,textarea,select,canvas,[contenteditable]') && !(mod && key === 's')) return
  if (!mod) {
    if (e.code === 'Space' && !e.repeat && !target?.closest?.('button:not(.track-clip)')) {
      e.preventDefault(); togglePlay()
    } else if (['delete', 'backspace'].includes(key) && selectedId.value) {
      e.preventDefault(); if (!e.repeat) removeSelected()
    } else if (selectedClip.value && ['arrowleft', 'arrowright'].includes(key)) {
      e.preventDefault()
      moveClip(selectedClip.value.id, selectedClip.value.start + (key === 'arrowleft' ? -1 : 1) * (e.shiftKey ? 1 : 0.1))
    }
    return
  }
  if (!['s', 'z', 'y', 'd', 'b'].includes(key)) return
  e.preventDefault()
  if (key === 's') void save('save')
  else if (key === 'b') splitSelected()
  else if (key === 'd') duplicateSelected()
  else if (key === 'y' || e.shiftKey) redo()
  else undo()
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
    <header class="flex flex-wrap items-center justify-between gap-2 border-b border-nanhu-border px-3 py-2">
      <div class="flex min-w-0 flex-1 items-center gap-2">
        <button type="button" class="p2-icon" :disabled="saving" title="返回节目库" aria-label="返回节目库" @click="close"><ArrowLeft /></button>
        <input :value="doc.name" class="min-w-28 max-w-xs flex-1 rounded-md bg-transparent px-1 py-0.5 text-sm font-semibold text-nanhu-jade hover:bg-nanhu-mist/50 focus:bg-white focus:outline-none"
          aria-label="节目名称" placeholder="输入节目名称" :disabled="saving" maxlength="80"
          @input="commit({ ...doc, name: ($event.target as HTMLInputElement).value }, 'name')" />
        <button type="button" class="p2-icon" aria-label="节目设置" :aria-expanded="summaryOpen" title="适用场景与简介"
          @click="summaryOpen = !summaryOpen"><ChevronDown :class="{ 'rotate-180': summaryOpen }" /></button>
        <span v-if="dirty" class="shrink-0 text-[11px] font-medium text-nanhu-gold-dark">未保存</span>
      </div>

      <div class="flex flex-wrap items-center gap-1.5">
        <span class="hidden items-center gap-1.5 pr-2 text-xs text-nanhu-ink-muted md:inline-flex">
          <span class="font-mono tabular-nums text-nanhu-jade">{{ timecode(duration) }}</span>
          <span v-if="doc.pauses.length" class="text-[11px]">含 {{ doc.pauses.length }} 个暂停点</span>
          <span v-if="preview && !warning" class="inline-flex items-center gap-0.5 text-nanhu-jade"><Check class="h-3.5 w-3.5" />已校验</span>
          <span v-else-if="draftPayload.items.length && !warning" class="text-[11px]">校验中…</span>
        </span>
        <button type="button" class="p2-icon" title="撤销 (Ctrl+Z)" aria-label="撤销" :disabled="!canUndo || saving" @click="undo"><Undo2 /></button>
        <button type="button" class="p2-icon" title="重做 (Ctrl+Y)" aria-label="重做" :disabled="!canRedo || saving" @click="redo"><Redo2 /></button>
        <span class="mx-0.5 hidden h-5 w-px bg-nanhu-border sm:block"></span>
        <button type="button" class="p2-btn !min-h-8 !py-1" data-testid="studio-save" :disabled="saving || !draftPayload.items.length" @click="save('save')">
          <Save />{{ saving ? '保存中…' : isReviewed ? '保存并预览确认' : '保存节目' }}
        </button>
        <button v-if="!isReviewed" type="button" class="p2-btn primary !min-h-8 !py-1"
          :disabled="saving || startBlocked || !!warning || !draftPayload.items.length" @click="save('play')">
          <Play />保存并演出
        </button>
      </div>
    </header>

    <fieldset v-if="summaryOpen" class="grid gap-3 border-b border-nanhu-border bg-nanhu-mist/50 p-3 sm:grid-cols-[15rem_1fr]" :disabled="saving">
      <label class="p2-field">适用场景
        <select :value="doc.theme" @change="commit({ ...doc, theme: ($event.target as HTMLSelectElement).value })">
          <option v-for="t in THEME_OPTIONS" :key="t.value" :value="t.value">{{ t.label }}</option>
        </select>
      </label>
      <label class="p2-field">节目简介
        <input :value="doc.description" maxlength="400" placeholder="可选，简要说明演出用途"
          @input="commit({ ...doc, description: ($event.target as HTMLInputElement).value }, 'desc')" />
      </label>
    </fieldset>

    <div v-if="error || warning" role="alert" class="flex flex-wrap items-center gap-2 border-b border-nanhu-cinnabar/25 bg-nanhu-cinnabar-wash px-4 py-1.5 text-xs text-nanhu-cinnabar">
      {{ error || warning }}
      <button v-if="error && editingId && !isReviewed" type="button" class="p2-btn !min-h-7 !py-0.5" :disabled="saving" @click="save('copy')">保存为新副本</button>
    </div>

    <fieldset :disabled="saving" class="p2-columns min-w-0">
      <aside class="p2-library min-w-0 p-2.5">
        <div class="mb-2.5 flex gap-1 rounded-lg bg-nanhu-mist p-1">
          <button v-for="tab in ([['screen','画面'],['motion','动作'],['speech','语音']] as const)" :key="tab[0]"
            type="button" class="flex-1 rounded-md py-1 text-xs font-semibold transition"
            :class="mediaTab === tab[0] ? 'bg-white text-nanhu-jade shadow-sm' : 'text-nanhu-ink-muted hover:text-nanhu-ink'"
            :aria-pressed="mediaTab === tab[0]" @click="mediaTab = tab[0]">
            {{ tab[1] }}
          </button>
        </div>

        <div v-if="mediaTab === 'screen'" class="space-y-3">
          <div v-for="group in screenGroups" :key="group.label" class="space-y-1.5">
            <h3 class="px-0.5 text-[11px] font-semibold text-nanhu-ink-muted">{{ group.label }}</h3>
            <div class="grid grid-cols-2 gap-1.5">
              <button v-for="asset in group.items" :key="asset.asset_id" type="button"
                class="media-card p2-screen" draggable="true" :disabled="capacityFull"
                @dragstart="startPaletteDrag($event, { track: 'screen', asset_id: asset.asset_id })"
                @click="addScreenAsset(asset.asset_id)">
                <Smile class="h-3.5 w-3.5 shrink-0 opacity-75" />
                <span class="min-w-0 flex-1 truncate">{{ asset.label_zh }}</span>
                <Plus class="add-ico h-3 w-3 shrink-0" />
              </button>
            </div>
          </div>
        </div>

        <div v-else-if="mediaTab === 'motion'" class="space-y-3">
          <div class="space-y-1.5">
            <h3 class="px-0.5 text-[11px] font-semibold text-nanhu-ink-muted">礼仪与指引</h3>
            <div class="grid grid-cols-1 gap-1.5">
              <button v-for="item in gestures" :key="item.id" type="button"
                class="media-card p2-motion" draggable="true" :disabled="capacityFull"
                @dragstart="startPaletteDrag($event, { track: 'motion', gesture_id: item.id })"
                @click="addMotionAsset(item)">
                <Hand class="h-3.5 w-3.5 shrink-0 opacity-75" />
                <span class="min-w-0 flex-1 truncate">{{ item.label }}</span>
                <span class="shrink-0 text-[10px] opacity-75">{{ item.duration_sec || 4 }}s</span>
                <Plus class="add-ico h-3 w-3 shrink-0" />
              </button>
            </div>
          </div>
          <div v-if="dances.length" class="space-y-1.5">
            <h3 class="px-0.5 text-[11px] font-semibold text-nanhu-ink-muted">迎宾舞蹈</h3>
            <div class="grid grid-cols-1 gap-1.5">
              <button v-for="item in dances" :key="item.id" type="button"
                class="media-card p2-motion" draggable="true" :disabled="capacityFull"
                @dragstart="startPaletteDrag($event, { track: 'motion', gesture_id: item.id })"
                @click="addMotionAsset(item)">
                <Hand class="h-3.5 w-3.5 shrink-0 opacity-75" />
                <span class="min-w-0 flex-1 truncate">{{ item.label }}</span>
                <span class="shrink-0 text-[10px] opacity-75">{{ item.package ? '整包' : hasLowerBody(item.id) ? '全身' : '上身' }} · {{ item.duration_sec }}s</span>
                <Plus class="add-ico h-3 w-3 shrink-0" />
              </button>
            </div>
          </div>
        </div>

        <div v-else class="space-y-3">
          <div class="space-y-2 rounded-xl border border-nanhu-border bg-nanhu-paper/60 p-2.5">
            <label class="p2-field">快速语音播报
              <textarea v-model="quickSpeechText" rows="3" maxlength="500" placeholder="输入播报台词，不填个人信息" />
            </label>
            <div class="flex items-center gap-1.5">
              <select v-model="quickSpeechLang" aria-label="快捷语音语种" class="h-8 rounded-lg border border-nanhu-border bg-white px-2 text-xs">
                <option v-for="(name, lang) in LANG_LABELS" :key="lang" :value="lang">{{ name }}</option>
              </select>
              <button type="button" class="p2-btn primary !min-h-8 flex-1 !py-1" :disabled="capacityFull"
                draggable="true" @dragstart="startPaletteDrag($event, { track: 'speech', speech: true })"
                @click="addSpeechClip()">
                <Plus />添加到播放头
              </button>
            </div>
          </div>

          <div class="space-y-1.5 border-t border-nanhu-border pt-2.5">
            <h3 class="px-0.5 text-[11px] font-semibold text-nanhu-ink-muted">快捷组合</h3>
            <button type="button" class="flex w-full items-center gap-2 rounded-xl border border-nanhu-celadon bg-nanhu-mist/50 p-2.5 text-left text-xs transition hover:border-nanhu-jade hover:bg-nanhu-mist"
              :disabled="capacityFull" @click="addPhotoCombo()">
              <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-white text-nanhu-jade shadow-sm">
                <Camera class="h-4 w-4" />
              </span>
              <span class="min-w-0 flex-1">
                <strong class="block text-nanhu-jade">一键插入合影组合</strong>
                <span class="block text-[10px] text-nanhu-ink-muted">引导语 + 3-2-1 倒计时 + 比心姿势</span>
              </span>
            </button>
          </div>
        </div>
      </aside>

      <section class="studio-preview" aria-label="本机预览">
        <RobotPreview :player="player" :validated="!!preview && !saving" expandable @expand="rehearse" />
        <div class="preview-transport">
          <span class="time-readout">{{ timecode(globalTime) }} <span>/ {{ timecode(duration) }}</span></span>
          <div class="flex items-center justify-center gap-1.5">
            <button type="button" title="上一节点" aria-label="上一节点" :disabled="globalTime <= 0.05" @click="jumpBoundary(-1)"><SkipBack /></button>
            <button type="button" class="preview-play" data-testid="timeline-play"
              :title="waiting ? '确认并继续预览' : '播放或暂停（空格）'"
              :aria-label="waiting ? '确认并继续预览' : playing ? '暂停预览' : '播放预览'"
              :disabled="!preview" @click="togglePlay">
              <component :is="waiting ? Check : playing ? Pause : Play" :fill="waiting ? 'none' : 'currentColor'" />
            </button>
            <button type="button" title="下一节点" aria-label="下一节点" :disabled="globalTime >= duration - 0.05" @click="jumpBoundary(1)"><SkipForward /></button>
          </div>
          <div class="flex items-center justify-end gap-1">
            <button type="button" :aria-pressed="localSound" aria-label="本机试听" :disabled="!soundSupported"
              :title="soundSupported ? '随时间轴用本机音色朗读' : '浏览器不支持离线试听'" @click="localSound = !localSound">
              <component :is="localSound ? Volume2 : VolumeX" />
            </button>
            <select v-model.number="speed" aria-label="预览倍速">
              <option v-for="n in [0.5, 1, 2, 4, 8]" :key="n" :value="n">{{ n }}×</option>
            </select>
          </div>
        </div>
      </section>

      <aside class="p2-inspector min-w-0 p-3">
        <ProgramInspector :clip="selectedClip" :pause="selectedPause"
          :gestures="gestures" :dances="dances" :screens="screens"
          @patch-clip="patchClip" @patch-pause="patchPause" />
      </aside>

      <ProgramTimeline
        :clips="doc.clips" :pauses="doc.pauses" :playhead-sec="globalTime"
        :selected-id="selectedId" :selected-kind="selectedKind"
        :playing="playing" :disabled="saving" :can-split="canSplitSelected"
        :capacity-full="capacityFull" :notice="notice"
        @seek="seekGlobal" @select-clip="selectClip" @select-pause="selectPause"
        @move-clip="moveClip" @resize-screen="resizeScreen" @move-pause="movePause"
        @copy="duplicateSelected" @split="splitSelected" @remove="removeSelected"
        @add-pause="addPauseAt()" @quick-add="quickAddTrack" @drop-asset="onTimelineDrop" />
    </fieldset>
  </section>
</template>
