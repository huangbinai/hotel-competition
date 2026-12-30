<script setup lang="ts">
import { AlertTriangle, CalendarClock, ClipboardCheck, Copy, Hand, History, Library, Monitor, MonitorPlay, Music2, Pencil, Play, Plus, RotateCcw, ShieldAlert, Sparkles, Square, Trash2, Volume2, X } from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import ProgramDirector from '@/components/programs/ProgramDirector.vue'
import ProgramPreflight from '@/components/programs/ProgramPreflight.vue'
import ProgramComposer from '@/components/programs/ProgramComposer.vue'
import ProgramReview from '@/components/programs/ProgramReview.vue'
import ProgramSchedules from '@/components/programs/ProgramSchedules.vue'
import ProgramStudio from '@/components/programs/ProgramStudio.vue'
import RobotResourceLibrary from '@/components/programs/RobotResourceLibrary.vue'
import ProgramRehearsal from '@/components/programs/ProgramRehearsal.vue'
import { draftOf, stepMeta, stepChipLabel, waitRoles } from '@/components/programs/steps'
import ClearanceBlockedModal from '@/components/ClearanceBlockedModal.vue'
import { useBotState } from '@/composables/useBotState'
import { formatThemeLabel, setProgramResourceLabels } from '@/data/hotelCatalog'
import { api, formatApiError, type CatalogItem, type HeadScreenAsset, type ProgramRecord, type ProgramRun } from '@/services/api'

const { activeTask, motionPaused, estopActive, showToast, refreshAll, refreshNavigation, health, programEvent,
  robotStatus, robotTelemetry, actionStopUnconfirmed, emergencyMessage } = useBotState()

const activeTab = ref<'programs' | 'actions' | 'schedules' | 'resources'>('programs')

const programs = ref<ProgramRecord[]>([])
const builtins = ref<ProgramRecord[]>([])
const aiAvailable = ref(false)
const composing = ref(false)
const reviewing = ref<ProgramRecord>()
const runs = ref<ProgramRun[]>([])
const dances = ref<CatalogItem[]>([])
const gestures = ref<CatalogItem[]>([])
const programOnly = ref<CatalogItem[]>([])
const studioDances = computed(() => dances.value.concat(programOnly.value.filter(r => r.kind === 'dance')))
const studioGestures = computed(() => gestures.value.concat(programOnly.value.filter(r => r.kind === 'action')))
const loading = ref(true)
const loadError = ref('')

const startingId = ref<string | null>(null)
const preflight = ref<{ program: ProgramRecord; staticMode: boolean }>()
const director = ref<InstanceType<typeof ProgramDirector>>()
const calendar = ref<InstanceType<typeof ProgramSchedules>>()
const screens = ref<HeadScreenAsset[]>([])
const screenGroup = ref('酒店表情')
const screenGroups = computed(() => {
  const unique = [...new Set(screens.value.map(s => s.group))]
  return unique
})
const filteredScreens = computed(() => {
  if (screenGroup.value === 'ALL') return screens.value
  const matches = screens.value.filter(s => s.group === screenGroup.value)
  return matches.length ? matches : screens.value
})
const expressionAssets = computed(() => screens.value.filter(s => s.group === '酒店表情'))
const playingAsset = ref('')

// Manual TTS broadcast state
const ttsLang = ref<'zh' | 'en' | 'ja' | 'ko'>('zh')
const ttsText = ref('')
const ttsAssetId = ref('')
const ttsBusy = ref(false)
const ttsStopping = ref(false)
const ttsError = ref('')
const TTS_LANGS = [
  { key: 'zh' as const, label: '中文' },
  { key: 'en' as const, label: 'English' },
  { key: 'ja' as const, label: '日本語' },
  { key: 'ko' as const, label: '한국어' }
]
const TTS_PRESETS: Record<'zh' | 'en' | 'ja' | 'ko', Array<{ label: string; text: string }>> = {
  zh: [
    { label: '大堂迎宾', text: '各位来宾您好，欢迎光临嘉兴南湖雷迪森酒店，祝您下榻愉快！' },
    { label: '活动开场提醒', text: '各位来宾请注意，本场大堂互动活动即将在五分钟后开始，请移步舞台附近观赏。' },
    { label: '安全净空提示', text: '机器人即将开始礼仪展示，请各位来宾配合保持两米以上安全距离，谢谢！' },
    { label: '餐厅指引', text: '温馨提示：自助餐厅位于一楼电梯右侧，如需带路请轻唤我前往。' },
    { label: '礼貌送别', text: '感谢您的光临，祝您旅途平安顺遂，期待再次与您在南湖相聚！' }
  ],
  en: [
    { label: 'Welcome', text: 'Welcome to Landison Hotel Jiaxing Nanhu. We wish you a pleasant stay!' },
    { label: 'Event Soon', text: 'Dear guests, our lobby presentation will begin in five minutes. Please feel free to gather around.' },
    { label: 'Clearance', text: 'The robot is about to perform. Please kindly keep a safety distance of two meters. Thank you!' },
    { label: 'Dining', text: 'Our dining area is located near the first-floor lobby. Please let me know if you need guidance.' },
    { label: 'Farewell', text: 'Thank you for visiting us. Have a safe and wonderful journey ahead!' }
  ],
  ja: [
    { label: 'ようこそ', text: '嘉興南湖レディソンホテルへようこそ。ごゆっくりお過ごしください。' },
    { label: '開演案内', text: 'まもなくロビーイベントが始まります。ぜひお近くでご覧ください。' },
    { label: '安全距離', text: 'ロボットのパフォーマンスを行います。安全のため2メートル以上離れてご覧ください。' },
    { label: 'お見送り', text: '本日はご利用いただき誠にありがとうございました。お気をつけてお帰りください。' }
  ],
  ko: [
    { label: '환영 인사', text: '가흥 남호 래디슨 호텔에 오신 것을 환영합니다. 편안한 투숙 되세요!' },
    { label: '공연 안내', text: '잠시 후 로비 이벤트가 시작됩니다. 많은 관심 부탁드립니다.' },
    { label: '안전 거리', text: '로봇 공연이 시작됩니다. 안전을 위해 2미터 이상 거리를 유지해 주세요.' },
    { label: '배웅 인사', text: '방문해 주셔서 감사합니다. 안전하고 즐거운 여정 되시길 바랍니다.' }
  ]
}
const ttsBlockedReason = computed(() => {
  if (health.value && !health.value.robot_online) return '机器人离线，暂无法下发语音播报'
  if (activeTask.value) return '机器人正在执行演出、导览或陪护任务，请空闲后再播报'
  return ''
})
const currentTtsPresets = computed(() => TTS_PRESETS[ttsLang.value] || TTS_PRESETS.zh)

async function sendTts() {
  const clean = ttsText.value.trim()
  if (!clean || ttsBusy.value || ttsBlockedReason.value) return
  ttsBusy.value = true
  ttsError.value = ''
  try {
    const res = await api.broadcastTts({
      text: clean,
      lang: ttsLang.value,
      ...(ttsAssetId.value ? { asset_id: ttsAssetId.value } : {})
    })
    if (!res.ok) {
      ttsError.value = res.detail || res.error || '播报下发失败'
      showToast(ttsError.value, 'warn')
    } else {
      showToast('已下发即时语音播报' + (ttsAssetId.value && res.screen_ok ? '（已联动头屏）' : ''))
    }
  } catch (err) {
    ttsError.value = formatApiError(err)
    showToast(ttsError.value, 'error')
  } finally {
    ttsBusy.value = false
  }
}

async function stopTts() {
  if (ttsStopping.value) return
  ttsStopping.value = true
  try {
    const res = await api.stopTts()
    if (res.ok) showToast(res.stopped ? '已停止当前语音播报' : (res.detail || '当前无手动播报'))
    else showToast(res.detail || '停止播报未确认', 'warn')
  } catch (err) {
    showToast(formatApiError(err), 'error')
  } finally {
    ttsStopping.value = false
  }
}

async function resetHeadScreen() {
  if (playingAsset.value || startBlocked.value || activeTask.value) return
  playingAsset.value = 'hotel_expr_neutral'
  try {
    const result = await api.playHeadScreen('hotel_expr_neutral')
    if (result.ok) showToast('机器人头屏已恢复待机守候')
    else showToast(result.detail || '头屏未确认恢复', 'error')
  } catch (err) { showToast(formatApiError(err), 'error') }
  finally { playingAsset.value = '' }
}

async function playExpression(asset: HeadScreenAsset) {
  if (playingAsset.value || startBlocked.value || activeTask.value) return
  playingAsset.value = asset.asset_id
  try {
    const result = await api.playHeadScreen(asset.asset_id)
    if (result.ok) showToast(`机器人头屏已切换为「${asset.label_zh}」`)
    else showToast(result.detail || '头屏未确认播放', 'error')
  } catch (err) { showToast(formatApiError(err), 'error') }
  finally { playingAsset.value = '' }
}

const imminentSchedule = computed(() => calendar.value?.imminentSchedule ?? null)
function formatCountdown(ms: number) {
  const sec = Math.max(0, Math.floor(ms / 1000))
  const m = Math.floor(sec / 60)
  const s = sec % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}
const studio = ref<InstanceType<typeof ProgramStudio>>()
const editing = ref<ProgramRecord | null>()
const asCopy = ref(false)
const rehearsal = ref<ProgramRecord>()
const templates = computed(() => [...programs.value.filter(p => p.is_template), ...builtins.value])
const editable = computed(() => editing.value !== undefined)
const browsing = computed(() => !editable.value && !rehearsal.value && !composing.value && !reviewing.value)
const recentId = ref('')
const libraryGroup = ref<'saved' | 'builtin' | 'pending'>('saved')
const theme = ref('')
const groups = computed(() => [
  { id: 'saved', label: '我的节目', count: programs.value.length },
  { id: 'builtin', label: '内置预设', count: builtins.value.length },
  { id: 'pending', label: '待审核', count: programs.value.filter(p => p.review_state === 'pending').length }
] as const)
const collection = computed(() => libraryGroup.value === 'builtin' ? builtins.value :
  libraryGroup.value === 'pending' ? programs.value.filter(p => p.review_state === 'pending') : programs.value)
const themes = computed(() => [...new Set(collection.value.map(p => p.theme))])
function savedGroup() {
  libraryGroup.value = 'saved'
  theme.value = ''
}
function cover(p: ProgramRecord) {
  const banner = p.items.flatMap(s => s.layers || [s]).find(s => /^hotel_banner_(wedding|gala|welcome|festival)$/.test(s.asset_id || ''))
  return banner ? `/program-covers/${banner.asset_id}.webp` : ''
}
function runSummary(r: ProgramRun) {
  const rows = r.steps || []
  const last = rows[rows.length - 1]
  if (last?.run_elapsed_sec == null) return ''
  const wait = rows.reduce((sum, s) => sum + (s.step_type === 'wait' ? s.elapsed_sec : 0), 0)
  const replay = rows.filter(s => s.status === 'replayed').length
  const omitted = rows.filter(s => s.channels?.motion === 'omitted' && s.status === 'static').length
  const version = last.revision ? `版本 ${last.revision} · ` : ''
  return `${version}${last.mock ? '模拟用时' : '累计用时'} ${last.run_total_sec ?? last.run_elapsed_sec} 秒 · 现场等待 ${+wait.toFixed(2)} 秒 · 重播 ${replay} 次 · 省略动作 ${omitted} 步`
}
const visiblePrograms = computed(() => {
  const list = collection.value.filter(p => !theme.value || p.theme === theme.value)
  const recent = list.find(p => p.program_id === recentId.value)
  return recent ? [recent, ...list.filter(p => p !== recent)] : list
})
const saving = ref(false)
const triggeringActionId = ref<string | null>(null)
const pendingAction = ref<{ cmd: string; label: string; interrupted?: boolean; timedOut?: boolean }>()
let receiptTimer: number | undefined
let receiptRead: number | undefined
const deviceBusy = computed(() => !!robotStatus.value.health?.active_action_cmd_id ||
  robotTelemetry.value.is_dancing === true || robotTelemetry.value.motion_running === true ||
  robotTelemetry.value.motion_paused === true)
function finishActionNotice(message: string, success = false) {
  window.clearTimeout(receiptTimer)
  window.clearTimeout(receiptRead)
  pendingAction.value = undefined
  showToast(message, success ? 'info' : 'warn')
}
function acceptReceipt(cmd: unknown, status: unknown) {
  const pending = pendingAction.value
  if (!pending) return
  // An interrupt can arrive before the telemetry snapshot carrying the lock.
  // Keep the shortcut blocked while reconciling the original command.
  if (actionStopUnconfirmed.value || estopActive.value || (cmd === pending.cmd && status === 'STOP_UNCONFIRMED')) {
    pending.interrupted = true
  }
  if (cmd !== pending.cmd || actionStopUnconfirmed.value || deviceBusy.value) return
  if (pending.interrupted && (robotTelemetry.value.motion_free !== true || robotTelemetry.value.stationary !== true)) return
  if (status === 'COMPLETED' && !pending.interrupted) {
    finishActionNotice(`已收到「${pending.label}」完成回执`, true)
  } else if (status === 'FAILED' || status === 'ABORTED' || status === 'COMPLETED') {
    finishActionNotice(`「${pending.label}」未正常完成，请核实现场并确认停稳`)
  }
}
watch([pendingAction, () => robotTelemetry.value.action_receipt, estopActive, actionStopUnconfirmed, deviceBusy,
  () => robotTelemetry.value.stationary, () => robotTelemetry.value.motion_free],
  ([, receipt]) => acceptReceipt(receipt?.cmd_id, receipt?.status))
// Some firmware actions report their terminal state only when queried. Never
// repeat the original POST or treat the end of the timer as a successful stop.
function readActionReceipt(cmd: string) {
  receiptRead = window.setTimeout(async () => {
    if (pendingAction.value?.cmd !== cmd) return
    try {
      const receipt = await api.getActionReceipt(cmd)
      if (pendingAction.value?.cmd !== cmd) return
      if (receipt.error === 'STOP_UNCONFIRMED' && receipt.cmd_id === cmd) {
        pendingAction.value.interrupted = true
        void refreshNavigation()
      } else if (receipt.ok && receipt.cmd_id === cmd && receipt.status !== 'STARTED' && receipt.status !== 'PENDING') {
        const fresh = await refreshNavigation()
        if (fresh && pendingAction.value?.cmd === cmd) acceptReceipt(cmd, receipt.status)
      }
    } catch {
      if (pendingAction.value?.cmd === cmd) {
        showToast('动作回执暂时不可用，请现场核实，勿重复下发', 'warn')
        void refreshNavigation()
      }
    }
    if (pendingAction.value?.cmd === cmd && !pendingAction.value.timedOut) readActionReceipt(cmd)
  }, 1250)
}
function recheckActionReceipt() {
  const pending = pendingAction.value
  if (!pending?.timedOut) return
  window.clearTimeout(receiptRead)
  readActionReceipt(pending.cmd)
}
const runsDrawerOpen = ref(false)

// Clearance blocked modal state
const clearanceModal = ref<{
  open: boolean
  programId: string | null
  actionId: string | null
  programName: string
  minObstacleM: number | null
  reason: string
}>({
  open: false,
  programId: null,
  actionId: null,
  programName: '',
  minObstacleM: null,
  reason: ''
})

let followUpTimer: number | undefined
let loadEpoch = 0
let runsEpoch = 0

const isProgramRunning = computed(() => activeTask.value?.kind === 'program')
const runningProgramId = computed(() => (isProgramRunning.value ? String(activeTask.value?.program_id || '') : ''))
const editingDisabled = computed(() => saving.value || Boolean(startingId.value))
const startBlocked = computed(() => estopActive.value || actionStopUnconfirmed.value || deviceBusy.value ||
  !!pendingAction.value || !!triggeringActionId.value || motionPaused.value || isProgramRunning.value ||
  health.value?.robot_online !== true || director.value?.verifiedIdle !== true)
const channelNames: Record<string, string> = { speech: '语音', screen: '头屏', motion: '动作', inventory: '素材核对' }
const channelOutcomes: Record<string, string> = {
  completed: '完成', started: '已下发', accepted: '已接收', omitted: '已省略', failed: '失败', interrupted: '中断', blocked: '拦截'
}

function schedule(prog: ProgramRecord) {
  activeTab.value = 'schedules'
  calendar.value?.open(prog.program_id)
}

watch(isProgramRunning, (running, wasRunning) => {
  if (running) preflight.value = undefined
  if (wasRunning && !running) {
    void loadRunsOnly()
  }
})
watch(programEvent, event => {
  if (event && ['program_generated', 'program_approved', 'program_created', 'program_deleted', 'program_updated'].includes(event.name)) void loadAll()
  if (event?.name === 'schedule_triggered' || (runsDrawerOpen.value && event?.name === 'step_finished')) void loadRunsOnly()
})

function runStatusBadge(status: string): { label: string; cls: string } {
  const key = status.toLowerCase()
  if (key === 'completed' || key === 'succeeded') {
    return { label: '圆满完成', cls: 'bg-emerald-50 text-emerald-800 border-emerald-200' }
  }
  if (['missed','partial','interrupted','degraded'].includes(key)) {
    return { label: resultLabel(key), cls: 'bg-amber-50 text-amber-900' }
  }
  if (key === 'blocked') {
    return { label: '净空拦截', cls: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border-nanhu-cinnabar/30' }
  }
  if (key === 'stopped') {
    return { label: '已中止', cls: 'bg-nanhu-gold-wash text-nanhu-gold-dark border-nanhu-gold/40' }
  }
  if (key === 'failed') {
    return { label: '执行异常', cls: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border-nanhu-cinnabar/30' }
  }
  return { label: '进行中', cls: 'bg-nanhu-mist text-nanhu-jade border-nanhu-celadon' }
}

function resultLabel(key: string) {
  const names: Record<string, string> = { completed: '完成', paused: '暂停', stopped: '中止', failed: '异常', blocked: '拦截',
    static: '静态完成', skipped: '跳过', replayed: '重播', missed: '错过开场', partial: '含跳过环节', interrupted: '服务中断', degraded: '静态完成' }
  return names[key] || key
}

async function loadRunsOnly() {
  const request = ++runsEpoch
  try {
    const result = await api.getProgramRuns()
    if (request === runsEpoch) runs.value = result.runs
  } catch {
    if (request === runsEpoch) showToast('演出记录暂时无法更新', 'warn')
  }
}

async function loadAll() {
  const request = ++loadEpoch
  const runRequest = ++runsEpoch
  loading.value = true
  loadError.value = ''
  try {
    const [p, r, cat] = await Promise.all([api.getPrograms(), api.getProgramRuns(), api.getCatalog()])
    if (request !== loadEpoch) return
    programs.value = p.programs
    builtins.value = p.templates || []
    aiAvailable.value = !!p.ai_available
    if (runRequest === runsEpoch) runs.value = r.runs
    dances.value = cat.dances
    gestures.value = cat.gestures
    programOnly.value = cat.program_only || []
    setProgramResourceLabels(programOnly.value)
    screens.value = cat.head_screen || []
  } catch (err) {
    if (request !== loadEpoch) return
    loadError.value = formatApiError(err)
    showToast(`加载节目库失败：${loadError.value}`, 'error')
  } finally {
    if (request === loadEpoch) loading.value = false
  }
}

function openEditor(source: ProgramRecord | null, copy = false) {
  reviewing.value = undefined
  asCopy.value = copy || !!source?.builtin
  editing.value = source
  showTop()
}
function generated(record: ProgramRecord) {
  composing.value = false
  activeTab.value = 'programs'
  editing.value = undefined
  review(record)
  showToast('草稿已保存，请完成人工预览并确认入库。')
  void loadAll()
}
function review(record: ProgramRecord) {
  reviewing.value = record
  showTop()
}
function closeReview(record?: ProgramRecord) {
  reviewing.value = undefined
  if (record) {
    savedGroup()
    recentId.value = record.program_id
    showToast(`《${record.name}》已确认，可手动开演或排期`)
  }
  void loadAll()
  showTop()
}
function showTop() {
  void nextTick(() => {
    if (window.scrollY > 0) window.scrollTo({ top: 0 })
  })
}
function saved(record: ProgramRecord, play: boolean) {
  savedGroup()
  editing.value = undefined
  recentId.value = record.program_id
  activeTab.value = 'programs'
  showTop()
  showToast(`已保存《${record.name}》`)
  void loadAll()
  if (record.review_state === 'pending') review(record)
  else if (play) void startProgram(record)
}
function templateSaved(record: ProgramRecord) {
  savedGroup()
  recentId.value = record.program_id
  showToast(`已另存为预设《${record.name}》`)
  void loadAll()
}
function rehearse(program: ProgramRecord) {
  rehearsal.value = program
  showTop()
}
onBeforeRouteLeave(() => studio.value?.canLeave() ?? true)

async function cloneProgram(prog: ProgramRecord) {
  if (editingDisabled.value) return
  saving.value = true
  try {
    const res = await api.createProgram({
      name: `${prog.name.slice(0, 60)}（副本）`,
      theme: prog.theme === 'vip_ceremony' ? 'lobby_activity' : prog.theme || 'custom',
      description: prog.description || '',
      items: draftOf(prog).items
    })
    if (res.ok) {
      recentId.value = res.program.program_id
      showToast(`已复制节目《${res.program.name}》`, 'info')
      await loadAll()
      showTop()
    }
  } catch (err) {
    showToast(`复制节目失败：${formatApiError(err)}`, 'error')
  } finally {
    saving.value = false
  }
}

async function deleteProgram(prog: ProgramRecord) {
  if (editingDisabled.value) return
  if (typeof window.confirm === 'function' && !window.confirm(`确定删除节目《${prog.name}》吗？删除后无法恢复。`)) return
  saving.value = true
  try {
    const res = await api.deleteProgram(prog.program_id, prog.revision)
    if (res.ok) {
      showToast(`已移除节目《${prog.name}》`, 'info')
      await loadAll()
    } else {
      showToast(`删除失败：${res.detail || res.error || ''}`, 'warn')
    }
  } catch (err) {
    showToast(`删除失败：${formatApiError(err)}`, 'error')
  } finally {
    saving.value = false
  }
}

function startProgram(prog: ProgramRecord, staticMode = false) {
  if (startingId.value || startBlocked.value || prog.is_template || prog.invalid || prog.review_state === 'pending') return
  preflight.value = { program: prog, staticMode }
}
async function confirmStart(staticMode: boolean, supervised: boolean) {
  const prog = preflight.value?.program
  if (!prog || startingId.value || startBlocked.value) return
  startingId.value = prog.program_id
  try {
    const res = await api.startProgram(prog.program_id, prog.revision, supervised, staticMode)
    if (res.ok) {
      preflight.value = undefined
      clearanceModal.value.open = false
      void director.value?.load()
      showTop()
      showToast(`已启动《${prog.name}》· 请关注现场导演`, 'info')
    } else if (res.error === 'CLEARANCE_BLOCKED') {
      clearanceModal.value = {
        open: true,
        programId: prog.program_id,
        actionId: null,
        programName: prog.name,
        minObstacleM: typeof res.min_obstacle_m === 'number' ? res.min_obstacle_m : null,
        reason: res.detail || '周围 2 米安全净空未通过检测'
      }
    } else {
      showToast(`演出未启动：${res.detail || res.error || '当前不满足安全条件'}`, 'warn')
    }
    await refreshAll(true)
    window.clearTimeout(followUpTimer)
    followUpTimer = window.setTimeout(() => {
      void loadRunsOnly()
      void refreshAll(true)
    }, 1500)
  } catch (err) {
    preflight.value = undefined
    void director.value?.load()
    showToast(`未确认开演结果，请先核对导演台和现场状态。${formatApiError(err)}`, 'error')
  } finally {
    preflight.value = undefined
    startingId.value = null
  }
}

async function triggerItem(item: CatalogItem) {
  if (triggeringActionId.value || startBlocked.value) return
  const supervised = health.value?.mock === false
  if (supervised && !window.confirm(`执行「${item.label}」前，请确认在一楼、周围 2 米净空，已安排全程监护且可随时硬件急停。确认执行？`)) return
  triggeringActionId.value = item.id
  try {
    const res = await api.performAction(item.id, 'zh', supervised)
    if (res.ok) {
      clearanceModal.value.open = false
      if (res.status === 'COMPLETED') {
        showToast(`已收到「${item.label}」完成回执`, 'info')
      } else if (typeof res.cmd_id === 'string' && res.cmd_id) {
        const cmd = res.cmd_id
        pendingAction.value = { cmd, label: item.label }
        readActionReceipt(cmd)
        receiptTimer = window.setTimeout(() => {
          if (pendingAction.value?.cmd !== cmd) return
          pendingAction.value.timedOut = true
          window.clearTimeout(receiptRead)
          showToast(`未收到「${item.label}」完成回执，请核实现场，勿重复下发`, 'warn')
        }, 76000)
      } else {
        showToast('未取得动作编号，请核实现场，勿重复下发', 'warn')
      }
    } else if (res.error === 'CLEARANCE_BLOCKED') {
      clearanceModal.value = {
        open: true,
        programId: null,
        actionId: item.id,
        programName: item.label,
        minObstacleM: typeof res.min_obstacle_m === 'number' ? res.min_obstacle_m : null,
        reason: res.detail || `净空不足（要求 ≥ ${item.clearance_m.toFixed(1)} m）`
      }
    } else {
      showToast(`安全拦截：${res.detail || res.error || '当前不满足安全条件'}`, 'warn')
    }
    await refreshAll(true)
  } catch (err) {
    showToast(`动作结果未确认，请核实现场，勿重复下发。${formatApiError(err)}`, 'error')
    void refreshAll(true)
  } finally {
    triggeringActionId.value = null
  }
}

async function retryClearance() {
  const { programId, actionId } = clearanceModal.value
  clearanceModal.value.open = false
  if (programId) {
    const prog = programs.value.find((p) => p.program_id === programId)
    if (prog) await startProgram(prog)
  } else if (actionId) {
    const item = [...dances.value, ...gestures.value].find((x) => x.id === actionId)
    if (item) await triggerItem(item)
  }
}

onMounted(() => void loadAll())
onBeforeUnmount(() => {
  loadEpoch++
  runsEpoch++
  pendingAction.value = undefined
  window.clearTimeout(followUpTimer)
  window.clearTimeout(receiptTimer)
  window.clearTimeout(receiptRead)
})
</script>

<template>
  <div class="space-y-3.5">
    <div
      v-if="loadError"
      class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash px-4 py-2.5 text-xs text-nanhu-cinnabar"
    >
      <span class="inline-flex items-center gap-1.5 font-medium">
        <AlertTriangle class="h-4 w-4 shrink-0" />
        节目库载入失败：{{ loadError }}
      </span>
      <button
        type="button"
        class="rounded-lg bg-nanhu-jade px-3 py-1 font-semibold text-white hover:bg-nanhu-jade-mid"
        @click="loadAll"
      >
        重新载入
      </button>
    </div>

    <ProgramDirector ref="director" @finished="loadRunsOnly" />
    <ProgramPreflight v-if="preflight" :program="preflight.program" :initial-static="preflight.staticMode"
      :blocked="startBlocked" :starting="!!startingId" @close="preflight = undefined" @start="confirmStart" />
    <section
      v-if="imminentSchedule"
      data-testid="preshow-reminder-banner"
      role="status"
      class="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-nanhu-gold/50 bg-nanhu-gold-wash/75 px-4 py-3 text-xs text-nanhu-ink"
    >
      <div class="flex flex-wrap items-center gap-2">
        <CalendarClock class="h-4 w-4 shrink-0 text-nanhu-gold-dark" />
        <span class="font-semibold text-nanhu-jade">即将开演：《{{ imminentSchedule.row.program_name }}》</span>
        <span class="rounded-full bg-white px-2 py-0.5 font-mono font-semibold tabular-nums text-nanhu-gold-dark">
          倒计时 {{ formatCountdown(imminentSchedule.remainingMs) }}
        </span>
        <span v-if="imminentSchedule.row.fallback_static" class="rounded-full bg-emerald-50 px-2 py-0.5 font-medium text-emerald-800">
          未监护自动降级静态
        </span>
        <span v-if="imminentSchedule.row.waiting_for_idle" class="rounded-full bg-amber-100 px-2 py-0.5 font-medium text-amber-900">
          等待空闲顺延中
        </span>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <button
          v-if="imminentSchedule.row.needs_supervision && !imminentSchedule.row.supervised"
          type="button"
          class="p2-btn primary !min-h-8 !py-1"
          @click="calendar?.armSchedule(imminentSchedule.row)"
        >
          确认本场监护
        </button>
        <span v-else-if="imminentSchedule.row.supervised" class="rounded-full bg-emerald-100 px-2.5 py-1 font-semibold text-emerald-800">
          本场已确认监护
        </span>
        <button type="button" class="p2-btn !min-h-8 !py-1" @click="activeTab = 'schedules'">查看排期</button>
      </div>
    </section>
    <p v-if="health && !health.robot_online" role="alert" class="rounded-xl bg-amber-50 px-4 py-3 text-sm text-amber-900">
      机器人离线，已暂停开演和快捷动作。仍可编辑节目和模拟彩排。
    </p>
    <div v-if="!browsing" class="pb-5">
      <ProgramStudio v-if="editable" ref="studio" :source="editing || null" :as-copy="asCopy" :templates="templates.filter(t => !t.invalid && t.review_state !== 'pending')"
        :gestures="studioGestures" :dances="studioDances" :screens="screens" :start-blocked="startBlocked"
        @close="editing = undefined" @saved="saved" @template="templateSaved" />
      <ProgramRehearsal v-else-if="rehearsal" :plan="rehearsal" @close="rehearsal = undefined" />
      <ProgramComposer v-else-if="composing" :available="aiAvailable" @close="composing = false; loadAll()" @generated="generated" @edit="composing = false; openEditor($event)" />
      <ProgramReview v-else-if="reviewing" :source="reviewing" @close="closeReview()" @edit="openEditor" @approved="closeReview" />
    </div>
    <section v-show="browsing" class="nanhu-card flex flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-5">
      <div class="flex flex-wrap items-center gap-3">
        <div role="tablist" aria-label="节目演出视图" class="inline-flex flex-wrap rounded-xl bg-[#e7efec] p-1 text-xs">
          <button
            type="button"
            role="tab"
            data-testid="programs-tab-list"
            :aria-selected="activeTab === 'programs'"
            class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-semibold transition"
            :class="activeTab === 'programs' ? 'bg-white text-nanhu-jade shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
            @click="activeTab = 'programs'"
          >
            <CalendarClock class="h-3.5 w-3.5" />
            节目库 ({{ programs.length }})
          </button>
          <button
            type="button"
            role="tab"
            data-testid="programs-tab-actions"
            :aria-selected="activeTab === 'actions'"
            class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-semibold transition"
            :class="activeTab === 'actions' ? 'bg-white text-nanhu-jade shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
            @click="activeTab = 'actions'"
          >
            <Music2 class="h-3.5 w-3.5" />
            现场快捷操控
          </button>
          <button type="button" role="tab" data-testid="programs-tab-resources" :aria-selected="activeTab === 'resources'"
            class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-semibold transition"
            :class="activeTab === 'resources' ? 'bg-white text-nanhu-jade shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
            @click="activeTab = 'resources'">
            <Library class="h-3.5 w-3.5" />机器人资源库
          </button>
          <button role="tab" data-testid="programs-tab-schedules" :aria-selected="activeTab === 'schedules'"
            class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-semibold"
            :class="activeTab === 'schedules' ? 'bg-white text-nanhu-jade shadow-sm' : 'text-[#526e68]'" @click="activeTab = 'schedules'">
            定时演出 ({{ calendar?.count || 0 }})<span v-if="calendar?.missed" class="text-nanhu-cinnabar">{{ calendar.missed }} 场错过</span>
          </button>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-xl border border-nanhu-border bg-white px-3 py-1.5 text-xs font-semibold text-nanhu-jade transition hover:bg-nanhu-mist"
          @click="runsDrawerOpen = true; loadRunsOnly()"
        >
          <History class="h-3.5 w-3.5 text-nanhu-gold-dark" />
          <span>演出记录 ({{ runs.length }})</span>
        </button>
        <button type="button" class="p2-btn !min-h-8 !py-1.5" :disabled="editingDisabled" @click="composing = true; showTop()">
          <Sparkles class="text-nanhu-gold-dark" />AI 编排
        </button>

        <button
          type="button"
          data-testid="create-program-btn"
          :disabled="editingDisabled"
          class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-jade px-3.5 py-1.5 text-xs font-semibold text-white shadow-xs transition hover:bg-nanhu-jade-mid disabled:opacity-50"
          @click="openEditor(null)"
        >
          <Plus class="h-3.5 w-3.5" />
          <span>新建节目</span>
        </button>
      </div>
    </section>

    <ProgramSchedules v-show="browsing && activeTab === 'schedules'" ref="calendar" :programs="programs" />
    <RobotResourceLibrary v-if="browsing && activeTab === 'resources'" @changed="loadAll" />
    <p v-if="estopActive || actionStopUnconfirmed || motionPaused" role="alert" class="rounded-xl bg-nanhu-cinnabar-wash p-3 text-sm text-nanhu-cinnabar">
      {{ estopActive || actionStopUnconfirmed ? emergencyMessage : '运动已暂停，已锁定演出与快捷动作。' }}
    </p>
    <p v-else-if="pendingAction?.interrupted || pendingAction?.timedOut" role="alert" class="rounded-xl bg-nanhu-cinnabar-wash p-3 text-sm text-nanhu-cinnabar">
      {{ pendingAction.interrupted ? '动作停止尚未确认' : '未收到动作完成回执' }}。请保持距离，必要时立即使用硬件急停，勿重复下发。
      <button v-if="pendingAction.timedOut" type="button" class="ml-2 underline" @click="recheckActionReceipt">仅查询原动作回执</button>
    </p>
    <p v-else-if="pendingAction" role="status" class="rounded-xl bg-amber-50 p-3 text-sm text-amber-900">
      已接收「{{ pendingAction.label }}」指令，正在等待完成回执。请保持距离，勿重复下发。
    </p>

    <section v-if="browsing && activeTab === 'programs'" class="pb-4">
      <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div role="group" aria-label="节目分类" class="flex flex-wrap gap-1.5">
          <button v-for="g in groups" :key="g.id" :aria-pressed="libraryGroup === g.id" class="rounded-lg border px-3 py-1.5 text-xs font-semibold"
            :class="libraryGroup === g.id ? 'border-nanhu-jade bg-nanhu-jade text-white' : 'border-nanhu-border bg-white text-nanhu-jade'"
            @click="libraryGroup = g.id; theme = ''">{{ g.label }} {{ g.count }}</button>
        </div>
        <div class="flex flex-wrap items-center gap-3 text-xs text-nanhu-jade">
          <a href="/programs/cues/host" target="_blank" rel="noopener" class="hover:underline">司仪提词屏</a>
          <a href="/programs/cues/photo" target="_blank" rel="noopener" class="hover:underline">摄影提示屏</a>
          <select v-model="theme" aria-label="按节目场景筛选" class="rounded-lg border border-nanhu-border bg-white px-2 py-1.5">
            <option value="">全部场景</option><option v-for="t in themes" :key="t" :value="t">{{ formatThemeLabel(t) }}</option>
          </select>
        </div>
      </div>
      <p v-if="libraryGroup === 'builtin'" class="mb-3 text-xs text-nanhu-ink-muted">内置预设可直接彩排，选择“用作新节目”即可编辑并保存副本。比赛示范包含正常版和静态版。</p>
      <div v-if="loading && !programs.length" class="nanhu-card py-10 text-center text-xs text-nanhu-ink-muted">
        正在载入酒店节目库…
      </div>

      <p v-else-if="!visiblePrograms.length" class="nanhu-card p-10 text-center text-sm text-nanhu-ink-muted">
        {{ libraryGroup === 'pending' ? '暂无待审核草稿。' : theme ? '当前场景暂无节目。' : '暂无节目，可新建节目或从内置预设开始。' }}
      </p>
      <div v-else class="grid grid-cols-1 gap-4 md:grid-cols-2">
        <article
          v-for="p in visiblePrograms"
          :key="p.program_id"
          class="nanhu-card flex flex-col justify-between p-4 transition duration-150 hover:border-nanhu-jade/35 sm:p-5"
          :class="runningProgramId === p.program_id ? 'ring-2 ring-emerald-500/50' : recentId === p.program_id ? 'ring-1 ring-nanhu-gold/50' : ''"
        >
          <div>
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span class="rounded-full border border-nanhu-gold/35 bg-nanhu-gold-wash px-2.5 py-0.5 text-[11px] font-semibold text-nanhu-gold-dark">
                {{ formatThemeLabel(p.theme) }}
              </span>
              <span class="rounded-full bg-nanhu-mist px-2.5 py-0.5 text-[11px] font-medium tabular-nums text-nanhu-jade">
                {{ p.items.length }} 步 · 约 {{ Math.ceil(p.duration_sec || 0) }} 秒{{ p.has_wait ? ' + 人工等待' : '' }}
              </span>
            </div>

            <div class="mt-3 flex items-center gap-3">
            <img v-if="cover(p)" :src="cover(p)" alt="" class="hidden w-28 shrink-0 rounded-lg sm:block" loading="lazy" />
            <div class="min-w-0">
            <h4 class="break-words font-serif text-[17px] font-bold text-nanhu-jade">{{ p.name }}
              <span v-if="p.builtin" class="ml-1 text-xs font-medium text-nanhu-gold-dark">{{ p.program_id === 'preset_nanhu_wedding' ? '比赛示范' : '内置预设' }}</span>
              <span v-else-if="p.is_template" class="ml-1 text-xs font-medium text-nanhu-ink-muted">自存预设</span>
              <span v-else-if="p.review_state === 'pending'" class="ml-1 text-xs font-semibold text-nanhu-gold-dark">AI 草稿 · 待确认</span>
              <span v-else-if="p.review_state === 'approved'" class="ml-1 text-xs font-medium">AI 编排 · 已确认</span>
            </h4>
            <p class="mt-1 line-clamp-2 text-xs leading-relaxed text-nanhu-ink-muted">
              {{ p.description || '大堂智能迎宾与仪式互动流程' }}
            </p>
            </div></div>
            <p v-if="p.has_motion" class="mt-2 text-xs text-nanhu-ink-muted">动作需 2 米净空 · 全程监护<span v-if="p.static_duration_sec != null"> · 静态版 {{ p.static_duration_sec }} 秒</span></p>

            <p v-if="p.invalid" role="alert" class="mt-2 text-xs text-nanhu-cinnabar">{{ p.invalid }}</p>
            <!-- Sleek Single-Line Horizontal Flow Summary Strip -->
            <div class="mt-3 flex flex-wrap items-center gap-1 rounded-xl border border-nanhu-border bg-nanhu-paper/65 px-2.5 py-2 text-[11px]">
              <template v-for="(step, idx) in p.items.slice(0, 7)" :key="idx">
                <span
                  class="inline-flex items-center rounded-md border px-1.5 py-0.5 font-medium"
                  :class="stepMeta(step.type).badge"
                  :title="step.label || undefined"
                >
                  {{ stepChipLabel(step) }}
                </span>
                <span v-if="idx < Math.min(p.items.length,7) - 1" class="text-nanhu-ink-subtle" aria-hidden="true">→</span>
              </template>
              <span v-if="p.items.length > 7" class="px-1 text-nanhu-ink-muted">另 {{ p.items.length - 7 }} 步</span>
            </div>
          </div>

          <div class="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-nanhu-border pt-3">
            <div class="flex flex-wrap items-center gap-2">
              <button v-if="p.review_state === 'pending'" class="p2-btn primary" :disabled="!!p.invalid || editingDisabled" @click="review(p)"><ClipboardCheck />预览确认</button>
              <button v-else-if="p.is_template" class="p2-btn primary" :disabled="!!p.invalid || editingDisabled" @click="openEditor(p,true)"><Plus />用作新节目</button>
              <button
                v-else
                type="button"
                :disabled="startingId !== null || startBlocked || !!p.invalid"
                class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-jade px-3.5 py-1.5 text-xs font-semibold text-white shadow-xs transition hover:bg-nanhu-jade-mid disabled:opacity-50"
                @click="startProgram(p)"
              >
                <Play class="h-3.5 w-3.5" />
                <span>{{ startingId === p.program_id ? '启动中…' : '准备开演' }}</span>
              </button>
              <button
                v-if="!p.builtin"
                type="button"
                data-testid="edit-program-btn"
                :disabled="editingDisabled || !!p.invalid"
                class="inline-flex items-center gap-1 rounded-xl border border-nanhu-border bg-white px-3 py-1.5 text-xs font-semibold text-nanhu-jade transition hover:bg-nanhu-mist disabled:opacity-50"
                @click="openEditor(p)"
              >
                <Pencil class="h-3.5 w-3.5 text-nanhu-gold-dark" />
                <span>编辑流程</span>
              </button>
              <button class="p2-btn !min-h-8 !py-1.5" :disabled="!!p.invalid" @click="rehearse(p)"><MonitorPlay />本机彩排</button>
              <button v-if="!p.is_template && p.review_state !== 'pending'" class="p2-btn !min-h-8 !py-1.5" :disabled="!!p.invalid" @click="schedule(p)"><CalendarClock />排期</button>
            </div>

            <div v-if="!p.builtin" class="flex items-center gap-1">
              <button
                type="button"
                v-if="!p.is_template && (!p.review_state || p.review_state === 'manual')"
                title="复制此节目"
                aria-label="复制此节目"
                :disabled="editingDisabled || !!p.invalid"
                class="rounded-lg p-1.5 text-nanhu-ink-subtle transition hover:bg-nanhu-mist hover:text-nanhu-jade disabled:opacity-40"
                @click="cloneProgram(p)"
              >
                <Copy class="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                title="删除此节目"
                aria-label="删除此节目"
                :disabled="editingDisabled || runningProgramId === p.program_id"
                class="rounded-lg p-1.5 text-nanhu-ink-subtle transition hover:bg-nanhu-cinnabar-wash hover:text-nanhu-cinnabar disabled:opacity-40"
                @click="deleteProgram(p)"
              >
                <Trash2 class="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        </article>
      </div>
    </section>

    <!-- Tab 2: Unified Quick Control Console (TTS + Head Screen + 5 Dances + 11 Gestures) -->
    <div v-if="browsing && activeTab === 'actions'" class="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <!-- Card 1: Instant TTS Broadcast -->
      <section data-testid="tts-broadcast-card" class="nanhu-card flex flex-col justify-between p-4 sm:p-5 lg:col-span-6">
        <div>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
                <Volume2 class="h-4 w-4" />
              </span>
              <h2 class="panel-heading">即时语音播报（TTS）</h2>
            </div>
            <span class="rounded-full bg-nanhu-mist px-2.5 py-0.5 text-[11px] font-semibold text-nanhu-jade">
              支持四语种
            </span>
          </div>

          <div class="mt-3 flex flex-wrap items-center gap-1.5" role="group" aria-label="播报语种">
            <button
              v-for="l in TTS_LANGS"
              :key="l.key"
              type="button"
              class="rounded-lg border px-2.5 py-1 text-xs font-medium transition"
              :class="ttsLang === l.key ? 'border-nanhu-jade bg-nanhu-jade text-white' : 'border-nanhu-border bg-white text-nanhu-ink-muted hover:border-nanhu-jade/50 hover:text-nanhu-jade'"
              @click="ttsLang = l.key"
            >
              {{ l.label }}
            </button>
            <span class="ml-auto text-[11px] tabular-nums text-nanhu-ink-muted">{{ ttsText.length }} / 300</span>
          </div>

          <div class="mt-2.5 flex flex-wrap gap-1.5">
            <button
              v-for="preset in currentTtsPresets"
              :key="preset.label"
              type="button"
              class="rounded-lg border border-nanhu-border bg-nanhu-paper px-2.5 py-1 text-[11px] font-medium text-nanhu-jade transition hover:border-nanhu-gold hover:bg-nanhu-gold-wash/40"
              @click="ttsText = preset.text; ttsError = ''"
            >
              {{ preset.label }}
            </button>
          </div>

          <textarea
            v-model="ttsText"
            maxlength="300"
            rows="3"
            aria-label="播报内容"
            placeholder="输入需要机器人播报的内容（请勿包含宾客姓名、手机号或身份证号）"
            class="mt-2.5 w-full rounded-xl border border-nanhu-border bg-[#fbfcfc] px-3 py-2 text-xs leading-relaxed text-nanhu-ink focus:border-nanhu-jade focus:outline-none"
          ></textarea>

          <p v-if="ttsBlockedReason" class="mt-2 rounded-lg bg-amber-50 px-3 py-1.5 text-[11px] text-amber-900">
            {{ ttsBlockedReason }}
          </p>
          <p v-if="ttsError" role="alert" class="mt-2 rounded-lg bg-nanhu-cinnabar-wash px-3 py-1.5 text-[11px] text-nanhu-cinnabar">
            {{ ttsError }}
          </p>
        </div>

        <div class="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-nanhu-border pt-3">
          <label class="flex items-center gap-1.5 text-xs text-nanhu-ink-muted">
            <span>联动表情</span>
            <select
              v-model="ttsAssetId"
              aria-label="联动头屏表情"
              class="h-8 rounded-lg border border-nanhu-border bg-white px-2 text-xs text-nanhu-ink focus:border-nanhu-jade"
            >
              <option value="">不切换头屏</option>
              <option v-for="asset in expressionAssets" :key="asset.asset_id" :value="asset.asset_id">
                {{ asset.label_zh }}
              </option>
            </select>
          </label>
          <div class="flex items-center gap-2">
            <button
              type="button"
              data-testid="tts-stop-btn"
              :disabled="ttsStopping"
              class="inline-flex items-center gap-1 rounded-xl border border-nanhu-border bg-white px-3 py-1.5 text-xs font-semibold text-nanhu-ink transition hover:border-nanhu-cinnabar/50 hover:text-nanhu-cinnabar disabled:opacity-50"
              @click="stopTts"
            >
              <Square class="h-3 w-3" />
              <span>停止播报</span>
            </button>
            <button
              type="button"
              data-testid="tts-send-btn"
              :disabled="ttsBusy || !!ttsBlockedReason || !ttsText.trim()"
              class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-jade px-3.5 py-1.5 text-xs font-semibold text-white shadow-xs transition hover:bg-nanhu-jade-mid disabled:opacity-50"
              @click="sendTts"
            >
              <Volume2 class="h-3.5 w-3.5" />
              <span>{{ ttsBusy ? '播报中…' : '立即播报' }}</span>
            </button>
          </div>
        </div>
      </section>

      <!-- Card 2: Unified Head Screen Preview -->
      <section data-testid="head-screen-card" class="nanhu-card flex flex-col p-4 sm:p-5 lg:col-span-6">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
              <Monitor class="h-4 w-4" />
            </span>
            <h2 class="panel-heading">机器人头屏试播</h2>
          </div>
          <div class="flex items-center gap-2">
            <button
              type="button"
              data-testid="head-screen-reset-btn"
              :disabled="!!playingAsset || startBlocked || !!activeTask"
              class="inline-flex items-center gap-1 rounded-lg border border-nanhu-border bg-white px-2.5 py-1 text-[11px] font-medium text-nanhu-jade transition hover:bg-nanhu-mist disabled:opacity-50"
              @click="resetHeadScreen"
            >
              <RotateCcw class="h-3 w-3" />
              <span>恢复待机屏</span>
            </button>
            <span class="rounded-full bg-nanhu-gold-wash px-2.5 py-0.5 text-[11px] font-semibold text-nanhu-gold-dark">
              {{ screens.length }} 套
            </span>
          </div>
        </div>

        <p class="mt-2 text-xs text-nanhu-ink-muted">
          点击后会立即切换机器人面部屏幕；请在机器人空闲时试播，安全警示保留更高优先级。
        </p>

        <div class="mt-3 flex flex-wrap gap-1 rounded-xl bg-nanhu-mist/80 p-1 text-[11px]" role="tablist" aria-label="头屏素材分组">
          <button
            v-for="grp in screenGroups"
            :key="grp"
            type="button"
            role="tab"
            :aria-selected="screenGroup === grp"
            class="rounded-lg px-2.5 py-1 font-semibold transition"
            :class="screenGroup === grp ? 'bg-white text-nanhu-jade shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
            @click="screenGroup = grp"
          >
            {{ grp }} ({{ screens.filter(s => s.group === grp).length }})
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="screenGroup === 'ALL'"
            class="rounded-lg px-2.5 py-1 font-semibold transition"
            :class="screenGroup === 'ALL' ? 'bg-white text-nanhu-jade shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
            @click="screenGroup = 'ALL'"
          >
            全部
          </button>
        </div>

        <div v-if="screens.length" class="mt-3 flex flex-wrap gap-2">
          <button
            v-for="asset in filteredScreens"
            :key="asset.asset_id"
            type="button"
            :disabled="!!playingAsset || startBlocked || !!activeTask"
            class="inline-flex items-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-medium transition disabled:opacity-50"
            :class="playingAsset === asset.asset_id ? 'border-nanhu-jade bg-nanhu-jade text-white' : 'border-nanhu-border bg-[#fbfcfc] text-nanhu-ink hover:border-nanhu-jade/50 hover:bg-nanhu-mist/60 hover:text-nanhu-jade'"
            @click="playExpression(asset)"
          >
            <span>{{ playingAsset === asset.asset_id ? '切换中…' : asset.label_zh }}</span>
          </button>
        </div>
        <p v-else class="mt-4 rounded-xl border border-dashed border-nanhu-border py-6 text-center text-xs text-nanhu-ink-muted">
          暂未加载头屏素材清单
        </p>
      </section>
      <section class="nanhu-card p-4 sm:p-5 lg:col-span-6">
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
              <Music2 class="h-4 w-4" />
            </span>
            <h2 class="panel-heading">快捷迎宾舞蹈（强制 ≥ 2.0m 净空）</h2>
          </div>
          <span class="rounded-full bg-nanhu-gold-wash px-2.5 py-0.5 text-[11px] font-semibold text-nanhu-gold-dark">
            {{ dances.length }} 支
          </span>
        </div>

        <p class="mt-2.5 inline-flex items-start gap-2 rounded-xl border border-amber-200/90 bg-amber-50/85 px-3 py-2 text-xs text-amber-900">
          <ShieldAlert class="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" />
          <span>现场起舞需有值班人员监护，并确保周围 2 米范围无宾客或障碍物。</span>
        </p>

        <div class="mt-3.5 grid grid-cols-1 gap-2 sm:grid-cols-2">
          <button
            v-for="d in dances"
            :key="d.id"
            type="button"
            :disabled="triggeringActionId !== null || startBlocked"
            class="flex items-center justify-between gap-2 rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3 text-left transition hover:border-nanhu-gold hover:bg-nanhu-gold-wash/35 disabled:opacity-50"
            @click="triggerItem(d)"
          >
            <div class="min-w-0">
              <div class="truncate text-sm font-semibold text-nanhu-jade">{{ d.label }}</div>
              <div class="mt-0.5 text-[11px] tabular-nums text-nanhu-ink-muted">
                约 {{ d.duration_sec }} 秒 · 净空 ≥ {{ d.clearance_m.toFixed(1) }}m
              </div>
            </div>
            <span class="shrink-0 rounded-lg bg-nanhu-jade px-2.5 py-1 text-[11px] font-semibold text-white">
              {{ triggeringActionId === d.id ? '触发中' : '起舞' }}
            </span>
          </button>
        </div>
      </section>

      <section class="nanhu-card p-4 sm:p-5 lg:col-span-6">
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
              <Hand class="h-4 w-4" />
            </span>
            <h2 class="panel-heading">快捷礼仪与指引手势</h2>
          </div>
          <span class="rounded-full bg-nanhu-mist px-2.5 py-0.5 text-[11px] font-semibold text-nanhu-jade">
            {{ gestures.length }} 项
          </span>
        </div>
        <p class="mt-2 text-xs text-nanhu-ink-muted">
          快捷动作和节目内的指引手势均须保持 2 米净空。仅导览到点的自动指引手势适用 0.5 米。
        </p>

        <div class="mt-3.5 flex flex-wrap gap-2">
          <button
            v-for="g in gestures"
            :key="g.id"
            type="button"
            :disabled="triggeringActionId !== null || startBlocked"
            class="inline-flex items-center gap-1.5 rounded-xl border border-nanhu-border bg-white px-3 py-2 text-xs font-medium text-nanhu-ink transition hover:border-nanhu-jade/50 hover:bg-nanhu-mist/60 hover:text-nanhu-jade disabled:opacity-50"
            @click="triggerItem(g)"
          >
            <span>{{ triggeringActionId === g.id ? '执行中…' : g.label }}</span>
            <span
              class="rounded px-1.5 py-0.5 text-[10px] font-semibold tabular-nums"
              :class="g.clearance_m <= 0.5 ? 'bg-nanhu-mist text-nanhu-jade' : 'bg-nanhu-gold-wash text-nanhu-gold-dark'"
            >
              ≥{{ g.clearance_m }}m
            </span>
          </button>
        </div>
      </section>
    </div>

    <!-- Program Runs History Drawer -->
    <Teleport to="body">
      <div
        v-if="runsDrawerOpen"
        class="fixed inset-0 z-50 flex justify-end bg-nanhu-jade-deep/55 backdrop-blur-[2px]"
        @click.self="runsDrawerOpen = false"
      >
        <aside class="flex h-full w-full max-w-md flex-col border-l border-nanhu-border bg-white shadow-2xl">
          <header class="flex items-center justify-between border-b border-nanhu-border px-5 py-4">
            <div class="flex items-center gap-2">
              <History class="h-4 w-4 text-nanhu-gold-dark" />
              <h2 class="panel-heading">近期演出执行记录</h2>
            </div>
            <button
              type="button"
              aria-label="关闭演出记录"
              class="rounded-lg p-1.5 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade"
              @click="runsDrawerOpen = false"
            >
              <X class="h-5 w-5" />
            </button>
          </header>

          <div class="flex-1 overflow-y-auto p-4">
            <div
              v-if="!runs.length"
              class="rounded-xl border border-dashed border-nanhu-border bg-[#f8faf9] py-12 text-center text-xs text-nanhu-ink-muted"
            >
              暂无演出执行记录
            </div>
            <ul v-else class="space-y-2.5 text-xs">
              <li
                v-for="r in runs"
                :key="r.id"
                class="rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3.5"
              >
                <div class="flex items-center justify-between gap-2">
                  <span class="font-semibold text-nanhu-ink">{{ r.name }}</span>
                  <span class="rounded-full border px-2 py-0.5 text-[10px] font-medium" :class="runStatusBadge(r.status).cls">
                    {{ runStatusBadge(r.status).label }}
                  </span>
                </div>
                <p v-if="r.detail" class="mt-1.5 text-nanhu-ink-muted">{{ r.detail }}</p>
                <p v-if="runSummary(r)" class="mt-1.5 leading-5 text-nanhu-ink-muted">{{ runSummary(r) }}</p>
                <details v-if="r.steps?.length" class="mt-2 text-nanhu-ink-muted">
                  <summary class="cursor-pointer text-nanhu-jade">查看 {{ r.steps.length }} 条环节记录</summary>
                  <ol class="mt-2 divide-y divide-nanhu-border">
                    <li v-for="(step, i) in r.steps" :key="i" class="py-2">
                      <div class="flex justify-between gap-2"><strong>{{ step.step_number }} · {{ step.label }}</strong><span class="shrink-0">{{ step.status === 'degraded' ? '转为静态' : resultLabel(step.status) }} · {{ step.elapsed_sec }} 秒</span></div>
                      <p v-if="step.detail" class="mt-1 text-nanhu-cinnabar">{{ step.detail }}</p>
                      <p v-if="step.step_type === 'wait'" class="mt-1 text-[11px]">{{ step.wait_role ? `${waitRoles[step.wait_role]} · ` : '' }}{{ step.wait_mode === 'optional' ? '普通等待' : step.wait_mode === 'required' ? '必需确认' : '人工等待' }} · 不计入计划时长</p>
                      <p v-else-if="step.planned_sec || step.static_mode" class="mt-1 text-[11px]">
                        {{ step.static_mode ? '静态版 · ' : '' }}计划 {{ step.planned_sec ?? '—' }} 秒
                        <span v-if="step.delta_sec != null"> · 偏差 {{ step.delta_sec > 0 ? '+' : '' }}{{ step.delta_sec }} 秒</span>
                      </p>
                      <div v-if="step.channels" class="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[11px]">
                        <span v-for="(outcome,key) in step.channels" :key="key">{{ channelNames[key] || key }} · {{ channelOutcomes[outcome] || outcome }}</span>
                      </div>
                    </li>
                  </ol>
                </details>
                <p class="mt-1 font-mono text-[10px] tabular-nums text-nanhu-ink-subtle">{{ r.ts }}</p>
              </li>
            </ul>
          </div>
        </aside>
      </div>
    </Teleport>

    <ClearanceBlockedModal
      :open="clearanceModal.open"
      :program-name="clearanceModal.programName"
      :min-obstacle-m="clearanceModal.minObstacleM"
      :reason="clearanceModal.reason"
      :retrying="Boolean(startingId || triggeringActionId)"
      @close="clearanceModal.open = false"
      @retry="retryClearance"
    />
  </div>
</template>
