<script setup lang="ts">
import {
  AlertTriangle,
  BatteryCharging,
  CheckCircle2,
  Compass,
  CreditCard,
  Home,
  Info,
  MonitorPlay,
  Navigation,
  PauseCircle,
  Play,
  PlayCircle,
  ShieldAlert,
  ShieldCheck,
  UserRound,
  XCircle
} from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import { useBotState } from '@/composables/useBotState'
import { formatHeadScreenName, formatPoiName, formatRobotMode, POI_META_MAP } from '@/data/hotelCatalog'
import { api, formatApiError, type ActionResponse, type CheckinSession, type HeadScreenAsset, type PoiItem } from '@/services/api'

const {
  robotTelemetry,
  batteryPct,
  activeTask,
  motionPaused,
  motionPending,
  motionKnown,
  motionRevision,
  canReleaseLock,
  sendingMotion,
  sendingBrake,
  voiceRemaining,
  invalidateMotion,
  refreshNavigation,
  snapshot,
  estopActive,
  robotOnline,
  showToast,
  refreshAll
} = useBotState()

const rightTab = ref<'whitelist' | 'checkin' | 'headscreen'>('whitelist')

const pois = ref<PoiItem[]>([])
const assets = ref<HeadScreenAsset[]>([])
const lastAsset = ref('')
const checkinSessions = ref<CheckinSession[]>([])
const guestLabel = ref('宾客')
const guestLang = ref('zh')
const guestFloorsInput = ref('1F')
const staffFloorsInput = ref('1F,2F,12F,13F,14F,18F')
const checkFloorTarget = ref('13F')
const checkRole = ref<'guest' | 'staff'>('guest')
const floorCheckResult = ref<{ ok: boolean; text: string } | null>(null)

const loading = ref(true)
const loadError = ref('')
const dispatchingPoiId = ref<string | null>(null)
const dispatchingTour = ref(false)
const cancelling = ref(false)
const changingGuide = ref<'resume' | 'stop' | null>(null)
const togglingPause = ref(false)
const playingAssetId = ref<string | null>(null)
const checkinBusy = ref(false)
const savingWhitelist = ref(false)
const checkingFloor = ref(false)

const STANDARD_LOBBY_TOUR_POIS = ['front_desk', 'self_checkin', 'ballroom', 'elevator', 'restroom'] as const
const selectedTourPois = ref<string[]>([...STANDARD_LOBBY_TOUR_POIS])

const CHECKIN_STEP_META: Array<{ key: string; label: string }> = [
  { key: 'welcome_kiosk', label: '1. 抵达自助机' },
  { key: 'scan_id', label: '2. 刷身份证' },
  { key: 'face_verify', label: '3. 隐私核验' },
  { key: 'take_card', label: '4. 制卡取卡' },
  { key: 'completed', label: '5. 陪护完成' }
]

const floor = computed(() => String(robotTelemetry.value.pose?.floor || '楼层未确认'))
const activePoiId = computed(() => ['nav', 'vip_welcome'].includes(activeTask.value?.kind || '')
  ? String(activeTask.value?.poi_id || activeTask.value?.target_poi || '') : '')
const navPhase = computed(() => ['nav', 'vip_welcome'].includes(activeTask.value?.kind || '') ? activeTask.value?.phase || '' : '')
const waitingGuest = computed(() => navPhase.value === 'WAITING_GUEST')
const stopPending = computed(() => ['GUEST_STOPPING', 'STOP_UNCONFIRMED'].includes(navPhase.value))
const returning = computed(() => activeTask.value?.paused_returning ||
  ['RETURNING_ORIGIN', 'RETURN_PAUSED'].includes(navPhase.value))
const canMove = computed(() => {
  const tel = robotTelemetry.value
  return motionKnown.value && !!motionRevision.value && !motionPending.value && !motionPaused.value
    && tel.estop === false && tel.charging === false && tel.localization_ok === true && floor.value === '1F'
    && !togglingPause.value
})
const canDispatch = computed(() => canMove.value && !activeTask.value)
const canReturn = computed(() => canMove.value && !!activeTask.value?.owner_id && navPhase.value === 'NAVIGATING' && !returning.value)
const guideControl = computed(() => ['STARTING', 'NAVIGATING', 'RETURNING_ORIGIN', 'RETURN_PAUSED', 'WAITING_GUEST',
  'STOP_UNCONFIRMED', 'GUEST_RESUMING', 'ARRIVED', 'SPEAKING_ARRIVAL', 'DWELLING', 'WAITING_CONVERSATION'].includes(navPhase.value))
const voiceWaitExpired = computed(() => activeTask.value?.resume_authority === 'expired' ||
  (activeTask.value?.resume_authority === 'voice' && !voiceRemaining.value))
const canChangeGuide = computed(() => waitingGuest.value
  ? canMove.value && !!activeTask.value?.hold_id && !activeTask.value.ending_route && !voiceWaitExpired.value
  : !sendingBrake.value && !!activeTask.value?.owner_id)
const waitDestination = computed(() => {
  const task = activeTask.value
  const stop = formatPoiName(returning.value ? 'welcome_origin' : activePoiId.value)
  return !returning.value && task?.dining_name ? `${stop}（${task.dining_name}指引）` : stop
})
const authorityLabel = computed(() => {
  if (!motionKnown.value) return '续带权限待核实'
  const task = activeTask.value
  if (task?.resume_authority === 'staff_takeover') return '已由工作人员接管，仅可通过看板继续'
  if (task?.resume_authority === 'dashboard' || task?.pause_reason === 'dashboard') return '本次由看板暂停，仅可通过看板继续'
  if (voiceWaitExpired.value) return '语音续带已过期，正在核实原地结束状态，不会自动返航'
  if (task?.resume_authority === 'voice') return `原会话语音续带剩余 ${voiceRemaining.value} 秒，超时原地结束，不返航`
  return '续带权限待核实'
})
const guideLabel = computed(() => {
  if (waitingGuest.value) return activeTask.value?.paused_returning ? '继续返航' : '继续带路'
  if (navPhase.value === 'STOP_UNCONFIRMED') return '重试停车'
  return returning.value ? '暂停返航' : '暂停带路'
})
const activeTourProgress = computed(() => {
  if (activeTask.value?.kind !== 'nav' || activeTask.value?.mode !== 'tour') return ''
  const phase = String(activeTask.value.phase || '').toUpperCase()
  if (stopPending.value) return formatRobotMode(phase)
  if (waitingGuest.value && activeTask.value.paused_returning) return '返航暂停 · 等待客人'
  if (phase === 'RETURNING_ORIGIN') return '导览结束 · 正在返回迎宾点'
  if (phase === 'RETURN_PAUSED') return '返航停候 · 优先响应对话'
  const idx = typeof activeTask.value.tour_index === 'number' ? activeTask.value.tour_index + 1 : 1
  const total = typeof activeTask.value.total_stops === 'number' ? activeTask.value.total_stops : 1
  return `${waitingGuest.value ? '等待客人' : '导览中'} · 第 ${idx}/${total} 站`
})
const tourCandidatePois = computed(() =>
  pois.value.filter((p) => p.poi_id !== 'charging_station' && p.poi_id !== 'welcome_origin')
)

const groupedPois = computed(() => {
  const zones: Array<{ zone: string; categories: string[] }> = [
    { zone: '礼宾接待', categories: ['origin', 'service'] },
    { zone: '餐饮会宴与公共设施', categories: ['dining', 'event', 'facility'] },
    { zone: '交通与运维', categories: ['transit', 'ops'] }
  ]
  const matched = new Set<string>()
  const groups = zones
    .map((z) => {
      const items = pois.value.filter((p) => {
        const hit = z.categories.includes(p.category)
        if (hit) matched.add(p.poi_id)
        return hit
      })
      return { zone: z.zone, items }
    })
    .filter((g) => g.items.length > 0)
  const rest = pois.value.filter((p) => !matched.has(p.poi_id))
  if (rest.length) groups.push({ zone: '其他点位', items: rest })
  return groups
})

const groupedAssets = computed(() => {
  const map: Record<string, HeadScreenAsset[]> = {}
  for (const a of assets.value) {
    ;(map[a.group] ??= []).push(a)
  }
  return map
})

const guestFloorTags = computed(() =>
  guestFloorsInput.value
    .split(',')
    .map((x) => x.trim().toUpperCase())
    .filter(Boolean)
)

const staffFloorTags = computed(() =>
  staffFloorsInput.value
    .split(',')
    .map((x) => x.trim().toUpperCase())
    .filter(Boolean)
)

const activeCheckin = computed(() => checkinSessions.value.find((s) => s.status === 'active') ?? null)

function poiNote(poi: PoiItem): string {
  const task = activeTask.value
  if (poi.poi_id === 'elevator' && task?.target_poi === 'elevator' && task.dining_name && task.dining_floor) {
    if (task.dining_floor === 1) return `同层步行指引 · ${task.dining_name}`
    return `乘梯指引 · ${task.dining_floor}楼${task.dining_name}`
  }
  return POI_META_MAP[poi.poi_id]?.note || poi.guide_name_zh || '一楼大堂礼宾导览点位'
}

function stepLabel(stepKey: string): string {
  return CHECKIN_STEP_META.find((s) => s.key === stepKey)?.label || '流程引导中'
}

function stepIndex(step: string): number {
  return CHECKIN_STEP_META.findIndex((s) => s.key === step)
}

function checkinStatusLabel(status: string): string {
  if (status === 'active') return '陪护进行中'
  if (status === 'completed') return '已完成'
  if (status === 'handoff') return '已转前台人工'
  if (status === 'cancelled') return '已结束'
  return '已更新'
}

async function loadAll() {
  loading.value = true
  loadError.value = ''
  try {
    const [cat, wl, chk, hs] = await Promise.all([
      api.getCatalog(),
      api.getWhitelist(),
      api.getCheckinSessions(),
      api.getHeadScreenAssets()
    ])
    pois.value = cat.pois
    assets.value = cat.head_screen
    lastAsset.value = hs.last_asset_id
    guestFloorsInput.value = wl.guest_floors.join(',')
    staffFloorsInput.value = wl.staff_floors.join(',')
    checkinSessions.value = chk.sessions
  } catch (err) {
    loadError.value = formatApiError(err)
    showToast(`加载带路与安全数据失败：${loadError.value}`, 'error')
  } finally {
    loading.value = false
  }
}

async function toggleMotionPauseLocal() {
  if (togglingPause.value || (motionPaused.value && !canReleaseLock.value)) return
  togglingPause.value = true
  const next = !motionPaused.value
  try {
    const res = await api.setMotionPause(next, next ? '带路与安全页手动暂停移动' : '', motionRevision.value)
    if (!res.ok) throw new Error(res.detail || '移动锁状态待核实')
    showToast(next ? '已开启全局暂停，请现场核实停稳' : '已解除全局暂停，不会自动恢复带路', next ? 'warn' : 'info')
  } catch (err) {
    showToast(formatApiError(err), 'error')
  } finally {
    invalidateMotion()
    await refreshNavigation()
    togglingPause.value = false
  }
}

// Keep stop available during a slow dispatch/resume. The backend also consumes
// the page revision, including when the reply is lost or another tab races us.
let commandSequence = 0
async function runCommand(brake: boolean, send: (revision: string) => Promise<ActionResponse>,
  describe: (result: ActionResponse) => string) {
  const busy = brake ? sendingBrake : sendingMotion
  if (busy.value || (!brake && !canMove.value)) return
  busy.value = true
  const sequence = ++commandSequence
  const revision = motionRevision.value
  try {
    const res = await send(revision)
    if (sequence !== commandSequence) return
    if (res.ok) showToast(describe(res), 'info')
    else {
      const notes: Record<string, string> = {
        preflight: '安全预检未通过，未发车，原路线已保留',
        rejected: '底盘未接受请求，原路线已保留',
        taken_over: '回执未确认，已停车并由工作人员接管',
        unconfirmed: '停车未确认，请立即现场核实，必要时使用硬件急停',
        changed: '原任务已变更，请核对当前任务',
        ended: '原路线已结束，需要重新发起带路'
      }
      showToast([notes[res.resume_stage || ''], res.detail || res.error].filter(Boolean).join('。') || '未获确认，请现场核实',
        res.stop_unconfirmed ? 'error' : 'warn')
    }
  } catch (err) {
    if (sequence === commandSequence) showToast(`操作未确认，请现场核实。${formatApiError(err)}`, 'error')
  } finally {
    invalidateMotion()
    await refreshNavigation()
    busy.value = false
  }
}

async function gotoPoi(poi: PoiItem) {
  if (!canDispatch.value || dispatchingPoiId.value) return
  dispatchingPoiId.value = poi.poi_id
  try {
    await runCommand(false, revision => api.gotoPoi(poi.poi_id, revision), () => `已派发机器人前往「${poi.name_zh}」`)
  } finally {
    dispatchingPoiId.value = null
  }
}

function toggleTourPoi(poiId: string) {
  const idx = selectedTourPois.value.indexOf(poiId)
  if (idx >= 0) {
    selectedTourPois.value = selectedTourPois.value.filter((id) => id !== poiId)
    return
  }
  if (selectedTourPois.value.length >= 6) {
    showToast('单次联动导览最多选择 6 个点位', 'warn')
    return
  }
  selectedTourPois.value = [...selectedTourPois.value, poiId]
}

async function launchTour(stops: string[]) {
  if (!canDispatch.value || dispatchingTour.value || !stops.length) {
    if (!stops.length) showToast('请至少选择 1 个大堂导览点位', 'warn')
    return
  }
  dispatchingTour.value = true
  try {
    const names = stops.map((id) => formatPoiName(id)).join(' → ')
    await runCommand(false, revision => api.startTour(stops, revision), () => `已启动大堂多点位联动导览：${names}`)
  } finally {
    dispatchingTour.value = false
  }
}

async function changeGuide() {
  const task = activeTask.value
  const resume = waitingGuest.value
  const id = resume ? task?.hold_id : task?.owner_id
  if (!id || !canChangeGuide.value) return
  const operation = resume ? 'resume' : 'stop'
  changingGuide.value = operation
  try {
    await runCommand(!resume, revision => resume ? api.resumeNav(id, revision) : api.pauseNav(id, task?.hold_id),
      res => resume ? (task?.paused_returning ? '已继续返航' : '已继续原路线') :
        res.phase === 'ENDED' || task?.ending_route ? '已停稳，原路线已结束' : '已停稳，等待客人')
  } finally {
    if (changingGuide.value === operation) changingGuide.value = null
  }
}

async function cancelNav(returnOrigin: boolean) {
  const task = activeTask.value
  const owner = task?.owner_id
  if (!owner || (returnOrigin ? !canReturn.value : sendingBrake.value)) return
  cancelling.value = true
  try {
    await runCommand(!returnOrigin, revision => api.cancelNav(owner, returnOrigin, revision, task.hold_id),
      res => res.returning_origin ? '已结束带路，正在返回迎宾点' : '已结束带路，未启动返航')
  } finally {
    cancelling.value = false
  }
}

async function playAsset(asset: HeadScreenAsset) {
  if (playingAssetId.value) return
  playingAssetId.value = asset.asset_id
  try {
    const res = await api.playHeadScreen(asset.asset_id)
    if (res.ok) {
      lastAsset.value = asset.asset_id
      showToast(`曲面头屏已切换：${asset.label_zh}`, 'info')
    } else {
      showToast(`头屏切换失败：${res.detail || '未获确认'}`, 'error')
    }
  } catch (err) {
    showToast(`头屏请求失败：${formatApiError(err)}`, 'error')
  } finally {
    playingAssetId.value = null
  }
}

async function startCheckin() {
  const cleanLabel = guestLabel.value.trim()
  if (!cleanLabel) {
    showToast('请填写脱敏称呼（例如：宾客 / 陈先生）', 'warn')
    return
  }
  checkinBusy.value = true
  try {
    const res = await api.startCheckin(cleanLabel, guestLang.value)
    if (res.ok) {
      showToast(`已启动入住伴随：${res.prompt || '正在引导前往自助机'}`, 'info')
      checkinSessions.value = (await api.getCheckinSessions()).sessions
      await refreshAll(true)
    } else {
      showToast(`启动失败：${res.detail || '当前无法启动'}`, 'warn')
    }
  } catch (err) {
    showToast(`启动伴随失败：${formatApiError(err)}`, 'error')
  } finally {
    checkinBusy.value = false
  }
}

async function stepCheckin(id: string) {
  checkinBusy.value = true
  try {
    const res = await api.stepCheckin(id)
    if (res.ok) {
      showToast(`已推进至下一环节：${res.prompt || '请继续配合自助机操作'}`, 'info')
    } else {
      showToast(`推进失败：${res.detail || ''}`, 'warn')
    }
    checkinSessions.value = (await api.getCheckinSessions()).sessions
    await refreshAll(true)
  } catch (err) {
    showToast(`推进失败：${formatApiError(err)}`, 'error')
  } finally {
    checkinBusy.value = false
  }
}

async function handoffCheckin(id: string) {
  checkinBusy.value = true
  try {
    const res = await api.handoffCheckin(id, '现场申请前台人工接手')
    if (res.ok) {
      showToast('已转交前台人工协助并推送告警提醒', 'warn')
    } else {
      showToast(`转人工失败：${res.detail || ''}`, 'error')
    }
    checkinSessions.value = (await api.getCheckinSessions()).sessions
    await refreshAll(true)
  } catch (err) {
    showToast(`转人工失败：${formatApiError(err)}`, 'error')
  } finally {
    checkinBusy.value = false
  }
}

async function cancelCheckin(id: string) {
  checkinBusy.value = true
  try {
    const res = await api.cancelCheckin(id)
    if (res.ok) {
      showToast('已结束本次入住伴随会话', 'info')
    } else {
      showToast(`结束失败：${res.detail || ''}`, 'warn')
    }
    checkinSessions.value = (await api.getCheckinSessions()).sessions
    await refreshAll(true)
  } catch (err) {
    showToast(`结束会话失败：${formatApiError(err)}`, 'error')
  } finally {
    checkinBusy.value = false
  }
}

async function saveWhitelist() {
  const parse = (s: string) =>
    Array.from(
      new Set(
        s
          .split(/[,，\s]+/)
          .map((x) => x.trim().toUpperCase())
          .filter(Boolean)
      )
    )
  const g = parse(guestFloorsInput.value)
  const st = parse(staffFloorsInput.value)
  if (!g.length || !st.length) {
    showToast('宾客与员工授权楼层均不能为空（1F 常驻放行）', 'warn')
    return
  }
  savingWhitelist.value = true
  try {
    const res = await api.updateWhitelist(g, st)
    if (res.ok) {
      guestFloorsInput.value = res.guest_floors.join(',')
      staffFloorsInput.value = res.staff_floors.join(',')
      showToast('楼层通行权限白名单已保存生效', 'info')
    } else {
      showToast(`保存失败：${res.detail || ''}`, 'error')
    }
  } catch (err) {
    showToast(`保存白名单失败：${formatApiError(err)}`, 'error')
  } finally {
    savingWhitelist.value = false
  }
}

async function runFloorCheck() {
  const target = checkFloorTarget.value.trim().toUpperCase()
  if (!target) {
    showToast('请输入待核验楼层（如 13F）', 'warn')
    return
  }
  checkFloorTarget.value = target
  checkingFloor.value = true
  try {
    const res = await api.checkFloor(checkRole.value, target)
    const roleName = checkRole.value === 'staff' ? '员工' : '宾客'
    floorCheckResult.value = res.ok
      ? { ok: true, text: `放行：${roleName}允许乘梯前往 ${target}（授权楼层：${res.allowed.join('、')}）` }
      : { ok: false, text: `权限拦截：${roleName}不可乘梯前往 ${target}，当前授权楼层为 ${res.allowed.join('、')}` }
  } catch (err) {
    floorCheckResult.value = { ok: false, text: `核验异常：${formatApiError(err)}` }
  } finally {
    checkingFloor.value = false
  }
}

onMounted(() => void loadAll())
</script>

<template>
  <div class="space-y-3.5">
    <div
      v-if="loadError"
      class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash px-4 py-2.5 text-xs text-nanhu-cinnabar"
    >
      <span class="inline-flex items-center gap-1.5 font-medium">
        <AlertTriangle class="h-4 w-4 shrink-0" />
        部分调度数据载入失败：{{ loadError }}
      </span>
      <button
        type="button"
        class="rounded-lg bg-nanhu-jade px-3 py-1 font-semibold text-white hover:bg-nanhu-jade-mid"
        @click="loadAll"
      >
        重新载入
      </button>
    </div>

    <div class="grid grid-cols-1 items-start gap-4 lg:grid-cols-12">
      <!-- Left 7 cols: Compact 9-POI Lobby Dispatch -->
      <section class="nanhu-card p-4 sm:p-5 lg:col-span-7">
        <div class="flex flex-wrap items-center justify-between gap-2.5 border-b border-nanhu-border pb-3">
          <div>
            <div class="flex items-center gap-2">
              <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
                <Compass class="h-4 w-4" />
              </span>
              <h2 class="panel-heading">大堂礼宾带路调度（1F 9 点位）</h2>
            </div>
            <div class="mt-1 flex flex-wrap items-center gap-2 text-xs text-nanhu-ink-muted">
              <span class="inline-flex items-center gap-1.5 font-medium text-nanhu-jade">
                <span
                  class="h-2 w-2 rounded-full"
                  :class="estopActive ? 'bg-nanhu-cinnabar' : motionPaused ? 'bg-amber-500' : robotOnline ? 'bg-emerald-500' : 'bg-nanhu-cinnabar'"
                />
                {{ estopActive ? '安全急停锁定' : stopPending ? formatRobotMode(navPhase) : motionPaused ? '全局暂停移动' : !robotOnline ? '机器人暂未连接' : !motionKnown ? '正在核实导航状态' : navPhase ? formatRobotMode(navPhase) : canDispatch ? '大堂待命可派发' : '暂不可派发' }}
              </span>
              <span v-if="activePoiId" data-testid="nav-target">· {{ activeTask?.kind === 'vip_welcome' ? '贵宾迎宾' : returning ? '返航' : '目标' }} · {{ waitDestination }}</span>
              <span>· {{ floor }}</span>
              <span class="inline-flex items-center gap-1 tabular-nums">
                <BatteryCharging class="h-3.5 w-3.5 text-emerald-600" />
                {{ batteryPct !== null ? `${batteryPct}%` : '--' }}
              </span>
            </div>
          </div>

          <div class="flex flex-wrap items-center gap-1.5">
            <button
              v-if="guideControl"
              type="button"
              data-testid="guide-wait-toggle"
              :disabled="!canChangeGuide"
              class="inline-flex items-center gap-1 rounded-lg bg-nanhu-jade px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
              @click="changeGuide"
            >
              <PlayCircle v-if="waitingGuest" class="h-3.5 w-3.5" />
              <PauseCircle v-else class="h-3.5 w-3.5" />
              {{ changingGuide === (waitingGuest ? 'resume' : 'stop') ? '确认中…' : guideLabel }}
            </button>
            <button
              type="button"
              :disabled="togglingPause || (motionPaused && !canReleaseLock)"
              class="inline-flex items-center gap-1 rounded-lg border px-2.5 py-1.5 text-xs font-semibold transition disabled:opacity-50"
              :class="
                motionPaused
                  ? 'border-nanhu-gold bg-nanhu-gold text-white hover:bg-nanhu-gold-dark'
                  : 'border-nanhu-border bg-white text-nanhu-jade hover:border-nanhu-jade/40 hover:bg-nanhu-mist'
              "
              @click="toggleMotionPauseLocal"
            >
              <PlayCircle v-if="motionPaused" class="h-3.5 w-3.5" />
              <PauseCircle v-else class="h-3.5 w-3.5" />
              {{ motionPaused ? '恢复移动' : '暂停移动' }}
            </button>
            <button
              type="button"
              data-testid="nav-return"
              :disabled="cancelling || !canReturn"
              class="inline-flex items-center gap-1 rounded-lg border border-nanhu-gold/45 bg-nanhu-gold-wash/60 px-2.5 py-1.5 text-xs font-semibold text-nanhu-gold-dark transition hover:bg-nanhu-gold-wash disabled:opacity-50"
              @click="cancelNav(true)"
            >
              <Home class="h-3.5 w-3.5" />
              取消并返航
            </button>
            <button
              type="button"
              data-testid="nav-end"
              :disabled="sendingBrake || !activeTask?.owner_id || !navPhase || !!activeTask.ending_route"
              class="inline-flex items-center gap-1 rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs font-semibold text-nanhu-ink-muted transition hover:border-nanhu-cinnabar/40 hover:bg-nanhu-cinnabar-wash hover:text-nanhu-cinnabar disabled:opacity-50"
              @click="cancelNav(false)"
            >
              <XCircle class="h-3.5 w-3.5" />
              结束带路不返航
            </button>
          </div>
        </div>

        <div v-if="!motionKnown || snapshot.dashboard_motion_pending" role="status"
          class="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl bg-amber-50 px-3 py-2 text-xs text-amber-900">
          <span>{{ !motionKnown ? '状态待核实，已暂停派发与续带。' : '后台仍在处理移动请求，请勿重复操作。' }}停车和急停仍可用。</span>
          <button data-testid="nav-refresh" type="button" class="font-semibold underline" @click="refreshNavigation()">核实状态</button>
        </div>
        <div v-if="waitingGuest || stopPending || ['GUEST_RESUMING', 'RETURN_PAUSED'].includes(navPhase)" role="status" class="mt-3 rounded-xl px-3 py-2 text-xs"
          :class="stopPending ? 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar' : 'bg-nanhu-mist text-nanhu-jade'">
          <template v-if="navPhase === 'GUEST_STOPPING'">{{ returning ? '返航中' : '带路中' }}正在确认停车，请保持距离。若机器人仍在移动，请立即现场核实，必要时使用硬件急停。</template>
          <template v-else-if="stopPending">停车尚未确认，请立即现场核实，必要时使用硬件急停。{{ activeTask?.ending_route ? '重试停稳后将原地结束。' : '看板重试停稳后将由工作人员接管。' }}</template>
          <template v-else-if="navPhase === 'GUEST_RESUMING'">正在复检并确认{{ returning ? '返航' : '续带' }}，请勿重复派发。仍可随时停车。</template>
          <template v-else-if="navPhase === 'RETURN_PAUSED'">返航途中停候对话。对话结束后将复检并尝试返航。如需持续等待，请暂停返航。</template>
          <template v-else>
            <strong>{{ returning ? '返航暂停' : '去程暂停' }} · 等待客人</strong>
            <template v-if="!voiceWaitExpired">已保留前往{{ waitDestination }}的路线。等待期间不会自动出发。请确认客人已跟上、通道安全后再继续。</template>
            <span data-testid="nav-authority" class="mt-1 block font-semibold tabular-nums">{{ authorityLabel }}</span>
          </template>
        </div>
        <div
          v-if="estopActive || motionPaused"
          class="mt-3 flex items-center gap-2 rounded-xl border px-3 py-2 text-xs"
          :class="
            estopActive
              ? 'border-red-200 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
              : 'border-amber-200/90 bg-amber-50/85 text-amber-900'
          "
        >
          <ShieldAlert class="h-4 w-4 shrink-0" />
          <span>
            {{
              estopActive
                ? '安全急停锁定中，请现场核实，解除后不会自动恢复带路。'
                : '全局暂停移动，已拦截带路派发。解除后不会自动恢复带路。'
            }}
          </span>
        </div>

        <div v-if="loading && !pois.length" class="py-10 text-center text-xs text-nanhu-ink-muted">
          正在载入一楼大堂导览点位…
        </div>

        <div v-else class="mt-3.5 space-y-3.5">
          <!-- Compact Multi-Point Lobby Tour Launcher -->
          <div class="rounded-xl border border-nanhu-gold/35 bg-nanhu-gold-wash/25 p-3">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex items-center gap-2">
                <p class="text-xs font-semibold text-nanhu-jade">大堂多点位联动导览</p>
                <span
                  v-if="activeTourProgress"
                  class="rounded-full bg-nanhu-jade px-2 py-0.5 text-[10px] font-semibold text-white"
                >
                  {{ activeTourProgress }}
                </span>
              </div>
              <div class="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  data-testid="tour-preset-btn"
                  :disabled="dispatchingTour || !canDispatch"
                  class="inline-flex items-center gap-1 rounded-lg border border-nanhu-gold/50 bg-white px-2.5 py-1 text-[11px] font-semibold text-nanhu-gold-dark transition hover:bg-nanhu-gold-wash disabled:opacity-50"
                  @click="launchTour([...STANDARD_LOBBY_TOUR_POIS])"
                >
                  <Compass class="h-3 w-3" />
                  一键标准导览（5点位）
                </button>
                <button
                  type="button"
                  data-testid="tour-start-btn"
                  :disabled="dispatchingTour || !canDispatch || selectedTourPois.length === 0"
                  class="inline-flex items-center gap-1 rounded-lg bg-nanhu-jade px-2.5 py-1 text-[11px] font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:opacity-45"
                  @click="launchTour(selectedTourPois)"
                >
                  <Navigation class="h-3 w-3" />
                  {{ dispatchingTour ? '启动中…' : `启动所选路线 (${selectedTourPois.length})` }}
                </button>
              </div>
            </div>

            <div class="mt-2 flex flex-wrap gap-1.5">
              <button
                v-for="poi in tourCandidatePois"
                :key="`tour-${poi.poi_id}`"
                type="button"
                :data-testid="`tour-stop-${poi.poi_id}`"
                class="inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition"
                :class="
                  selectedTourPois.includes(poi.poi_id)
                    ? 'border-nanhu-jade bg-nanhu-jade text-white'
                    : 'border-nanhu-border bg-white text-nanhu-ink-muted hover:border-nanhu-jade/40 hover:text-nanhu-jade'
                "
                @click="toggleTourPoi(poi.poi_id)"
              >
                <span
                  v-if="selectedTourPois.includes(poi.poi_id)"
                  class="inline-flex h-3.5 w-3.5 items-center justify-center rounded-full bg-white/20 text-[10px] font-bold tabular-nums"
                >
                  {{ selectedTourPois.indexOf(poi.poi_id) + 1 }}
                </span>
                <span>{{ poi.name_zh }}</span>
              </button>
            </div>
          </div>

          <div v-for="group in groupedPois" :key="group.zone">
            <div class="mb-2 flex items-center gap-2">
              <p class="text-xs font-semibold tracking-wider text-nanhu-gold-dark">{{ group.zone }}</p>
              <span class="rounded-full bg-nanhu-paper px-2 py-0.5 text-[10px] font-medium tabular-nums text-nanhu-ink-muted">
                {{ group.items.length }} 点位
              </span>
            </div>
            <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <div
                v-for="poi in group.items"
                :key="poi.poi_id"
                class="flex items-center justify-between gap-2.5 rounded-xl border px-3 py-2.5 transition"
                :class="
                  activePoiId === poi.poi_id
                    ? 'border-nanhu-jade bg-nanhu-mist shadow-xs'
                    : 'border-nanhu-border bg-[#fbfcfc] hover:border-nanhu-jade/35 hover:bg-white'
                "
              >
                <div class="min-w-0">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <p class="text-[13px] font-semibold leading-snug text-nanhu-jade">{{ poi.name_zh }}</p>
                    <span class="rounded bg-nanhu-mist px-1.5 py-0.5 text-[10px] font-medium text-nanhu-jade-soft">
                      {{ poi.floor }}
                    </span>
                    <span
                      v-if="poi.colocated_with"
                      class="rounded bg-nanhu-gold-wash/80 px-1.5 py-0.5 text-[10px] font-medium text-nanhu-gold-dark"
                    >
                      共位 · {{ formatPoiName(poi.colocated_with) }}
                    </span>
                  </div>
                  <p class="mt-0.5 truncate text-[11px] text-nanhu-ink-muted">{{ poiNote(poi) }}</p>
                </div>

                <button
                  type="button"
                  :data-testid="`goto-${poi.poi_id}`"
                  :disabled="dispatchingPoiId !== null || !canDispatch"
                  class="inline-flex shrink-0 items-center gap-1 rounded-lg bg-nanhu-jade px-2.5 py-1.5 text-xs font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:opacity-45"
                  @click="gotoPoi(poi)"
                >
                  <Navigation class="h-3 w-3" />
                  <span>{{ dispatchingPoiId === poi.poi_id ? '派发中' : '派往' }}</span>
                </button>
              </div>
            </div>
          </div>
        </div>
      </section>

      <!-- Right 5 cols: Unified 3-Sub-Tab Safety & Companion Card -->
      <aside class="nanhu-card overflow-hidden lg:col-span-5">
        <div class="border-b border-nanhu-border bg-[#fbfcfc] p-2.5">
          <div role="tablist" aria-label="安全与伴随控制" class="grid grid-cols-3 gap-1 rounded-xl bg-[#e7efec] p-1 text-xs">
            <button
              type="button"
              role="tab"
              data-testid="dispatch-tab-whitelist"
              :aria-selected="rightTab === 'whitelist'"
              class="inline-flex items-center justify-center gap-1 rounded-lg py-1.5 font-semibold transition"
              :class="rightTab === 'whitelist' ? 'bg-nanhu-jade text-white shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
              @click="rightTab = 'whitelist'"
            >
              <ShieldCheck class="h-3.5 w-3.5" />
              <span>楼层限权</span>
            </button>
            <button
              type="button"
              role="tab"
              data-testid="dispatch-tab-checkin"
              :aria-selected="rightTab === 'checkin'"
              class="inline-flex items-center justify-center gap-1 rounded-lg py-1.5 font-semibold transition"
              :class="rightTab === 'checkin' ? 'bg-nanhu-jade text-white shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
              @click="rightTab = 'checkin'"
            >
              <CreditCard class="h-3.5 w-3.5" />
              <span>自助入住</span>
            </button>
            <button
              type="button"
              role="tab"
              data-testid="dispatch-tab-headscreen"
              :aria-selected="rightTab === 'headscreen'"
              class="inline-flex items-center justify-center gap-1 rounded-lg py-1.5 font-semibold transition"
              :class="rightTab === 'headscreen' ? 'bg-nanhu-jade text-white shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
              @click="rightTab = 'headscreen'"
            >
              <MonitorPlay class="h-3.5 w-3.5" />
              <span>曲面头屏 ({{ assets.length || 21 }})</span>
            </button>
          </div>
        </div>

        <!-- Tab 1: Floor Whitelist -->
        <div v-show="rightTab === 'whitelist'" class="p-4 sm:p-5">
          <p class="text-xs leading-5 text-nanhu-ink-muted">
            乘梯前自动校验宾客与员工楼层权限，1F 大堂常驻放行；零运动核验仅检测规则，不触发任何底盘或梯控动作。
          </p>

          <div class="mt-3.5 space-y-3">
            <div class="rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3">
              <label class="block text-xs font-semibold text-nanhu-jade">
                宾客授权楼层（逗号分隔，1F 常驻放行）
                <input
                  v-model="guestFloorsInput"
                  class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-white px-3 py-1.5 text-xs font-normal text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
                />
              </label>
              <div v-if="guestFloorTags.length" class="mt-2 flex flex-wrap gap-1">
                <span
                  v-for="fl in guestFloorTags"
                  :key="`g-${fl}`"
                  class="rounded-md border border-nanhu-celadon bg-nanhu-mist px-2 py-0.5 text-[11px] font-semibold tabular-nums text-nanhu-jade"
                >
                  {{ fl }}
                </span>
              </div>
            </div>

            <div class="rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3">
              <label class="block text-xs font-semibold text-nanhu-jade">
                员工授权楼层（逗号分隔）
                <input
                  v-model="staffFloorsInput"
                  class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-white px-3 py-1.5 text-xs font-normal text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
                />
              </label>
              <div v-if="staffFloorTags.length" class="mt-2 flex flex-wrap gap-1">
                <span
                  v-for="fl in staffFloorTags"
                  :key="`s-${fl}`"
                  class="rounded-md border border-nanhu-gold/40 bg-nanhu-gold-wash/60 px-2 py-0.5 text-[11px] font-semibold tabular-nums text-nanhu-gold-dark"
                >
                  {{ fl }}
                </span>
              </div>
            </div>

            <button
              type="button"
              :disabled="savingWhitelist"
              class="inline-flex w-full items-center justify-center gap-1.5 rounded-xl bg-nanhu-jade px-4 py-2 text-xs font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:opacity-50"
              @click="saveWhitelist"
            >
              <ShieldCheck class="h-3.5 w-3.5" />
              {{ savingWhitelist ? '保存中…' : '保存楼层白名单' }}
            </button>
          </div>

          <div class="mt-4 border-t border-nanhu-border pt-3.5">
            <p class="mb-2 flex items-center gap-1.5 text-xs font-semibold text-nanhu-jade">
              <Info class="h-3.5 w-3.5 text-nanhu-gold-dark" />
              零运动权限模拟核验
            </p>
            <div class="flex flex-wrap items-center gap-2">
              <select
                v-model="checkRole"
                aria-label="核验角色"
                class="rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
              >
                <option value="guest">宾客</option>
                <option value="staff">员工</option>
              </select>
              <input
                v-model="checkFloorTarget"
                aria-label="目标楼层"
                class="w-20 rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs uppercase text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
                placeholder="13F"
                @keyup.enter="runFloorCheck"
              />
              <button
                type="button"
                :disabled="checkingFloor"
                class="rounded-lg border border-nanhu-gold/45 bg-nanhu-gold-wash/70 px-3 py-1.5 text-xs font-semibold text-nanhu-gold-dark transition hover:bg-nanhu-gold-wash disabled:opacity-50"
                @click="runFloorCheck"
              >
                {{ checkingFloor ? '核验中…' : '零运动核验' }}
              </button>
            </div>

            <div
              v-if="floorCheckResult"
              class="mt-2.5 flex items-start gap-2 rounded-xl border px-3 py-2 text-xs font-medium"
              :class="
                floorCheckResult.ok
                  ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                  : 'border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
              "
            >
              <component :is="floorCheckResult.ok ? CheckCircle2 : ShieldAlert" class="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>{{ floorCheckResult.text }}</span>
            </div>
          </div>
        </div>

        <!-- Tab 2: Yike Self Check-in Companion -->
        <div v-show="rightTab === 'checkin'" class="p-4 sm:p-5">
          <div class="flex items-center justify-between gap-2">
            <p class="text-xs font-semibold text-nanhu-jade">忆客自助入住伴随引导</p>
            <span
              v-if="activeCheckin"
              class="rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700"
            >
              伴随进行中
            </span>
          </div>
          <p class="mt-1.5 text-xs leading-5 text-nanhu-ink-muted">
            机器人仅负责四语流程伴随与隐私避让安抚，刷证、核验与发卡由自助机闭环完成，严禁录入完整姓名或证件号。
          </p>

          <div v-if="activeCheckin" class="mt-3 grid grid-cols-2 gap-1.5 sm:grid-cols-3">
            <div
              v-for="(st, idx) in CHECKIN_STEP_META"
              :key="st.key"
              class="rounded-lg border px-2 py-1 text-[11px]"
              :class="
                activeCheckin.step === st.key
                  ? 'border-nanhu-gold bg-nanhu-gold-wash/60 font-semibold text-nanhu-jade'
                  : stepIndex(activeCheckin.step) > idx
                    ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                    : 'border-nanhu-border bg-white text-nanhu-ink-subtle'
              "
            >
              {{ st.label }}
            </div>
          </div>

          <div class="mt-3 rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3">
            <div class="flex flex-wrap gap-2">
              <input
                v-model="guestLabel"
                maxlength="24"
                class="min-w-0 flex-1 rounded-lg border border-nanhu-border bg-white px-3 py-1.5 text-xs text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
                placeholder="脱敏称呼（如：宾客 / 陈先生）"
              />
              <select
                v-model="guestLang"
                aria-label="伴随语种"
                class="rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
              >
                <option value="zh">中文</option>
                <option value="en">English</option>
                <option value="ja">日本語</option>
                <option value="ko">한국어</option>
              </select>
              <button
                type="button"
                :disabled="checkinBusy"
                class="inline-flex items-center gap-1 rounded-lg bg-nanhu-jade px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:opacity-50"
                @click="startCheckin"
              >
                <Play class="h-3.5 w-3.5" />
                启动伴随
              </button>
            </div>
          </div>

          <div
            v-if="!checkinSessions.length"
            class="mt-3 rounded-xl border border-dashed border-nanhu-border bg-[#f8faf9] py-6 text-center text-xs text-nanhu-ink-muted"
          >
            暂无入住伴随会话记录
          </div>

          <div v-else class="mt-3 max-h-60 space-y-2 overflow-y-auto pr-1">
            <div
              v-for="s in checkinSessions"
              :key="s.session_id"
              class="flex flex-wrap items-center justify-between gap-2 rounded-xl border p-2.5 text-xs"
              :class="s.status === 'active' ? 'border-nanhu-jade/30 bg-nanhu-mist/45' : 'border-nanhu-border bg-white'"
            >
              <div class="min-w-0">
                <div class="flex items-center gap-1.5">
                  <span class="font-semibold text-nanhu-ink">{{ s.guest_label }}</span>
                  <span class="rounded bg-nanhu-paper px-1.5 py-0.5 text-[10px] font-medium uppercase text-nanhu-ink-muted">
                    {{ s.lang }}
                  </span>
                  <span
                    class="rounded-full px-2 py-0.5 text-[10px] font-semibold"
                    :class="
                      s.status === 'active'
                        ? 'bg-emerald-100 text-emerald-800'
                        : s.status === 'handoff'
                          ? 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
                          : 'bg-nanhu-paper text-nanhu-ink-muted'
                    "
                  >
                    {{ checkinStatusLabel(s.status) }}
                  </span>
                </div>
                <p class="mt-0.5 text-[11px] text-nanhu-ink-muted">当前环节：{{ stepLabel(s.step) }}</p>
              </div>
              <div v-if="s.status === 'active'" class="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  :disabled="checkinBusy"
                  class="inline-flex items-center gap-1 rounded-lg bg-nanhu-jade px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
                  @click="stepCheckin(s.session_id)"
                >
                  <CheckCircle2 class="h-3 w-3" />
                  下一步
                </button>
                <button
                  type="button"
                  :disabled="checkinBusy"
                  class="inline-flex items-center gap-1 rounded-lg border border-nanhu-gold/50 bg-nanhu-gold-wash px-2.5 py-1 text-[11px] font-semibold text-nanhu-gold-dark hover:bg-nanhu-gold/25 disabled:opacity-50"
                  @click="handoffCheckin(s.session_id)"
                >
                  <UserRound class="h-3 w-3" />
                  转人工
                </button>
                <button
                  type="button"
                  :disabled="checkinBusy"
                  class="rounded-lg border border-nanhu-border bg-white px-2.5 py-1 text-[11px] font-medium text-nanhu-ink-muted hover:bg-nanhu-paper disabled:opacity-50"
                  @click="cancelCheckin(s.session_id)"
                >
                  结束
                </button>
              </div>
            </div>
          </div>
        </div>

        <!-- Tab 3: 21 Head-Screen Preview -->
        <div v-show="rightTab === 'headscreen'" class="p-4 sm:p-5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <p class="text-xs text-nanhu-ink-muted">零底盘移动风险，随时手动试播曲面头屏画面</p>
            <span class="rounded-full border border-nanhu-border bg-nanhu-paper px-2.5 py-0.5 text-[11px] font-medium text-nanhu-jade">
              当前：{{ formatHeadScreenName(lastAsset) }}
            </span>
          </div>

          <div class="mt-3 max-h-[26rem] space-y-3 overflow-y-auto pr-1">
            <div v-for="(items, group) in groupedAssets" :key="group">
              <div class="mb-1.5 flex items-center gap-1.5">
                <span class="text-xs font-semibold text-nanhu-gold-dark">{{ group }}</span>
                <span class="rounded-full bg-nanhu-paper px-1.5 py-0.5 text-[10px] tabular-nums text-nanhu-ink-muted">
                  {{ items.length }}
                </span>
              </div>
              <div class="flex flex-wrap gap-1.5">
                <button
                  v-for="a in items"
                  :key="a.asset_id"
                  type="button"
                  :disabled="playingAssetId !== null"
                  class="rounded-lg border px-2.5 py-1 text-xs font-medium transition disabled:opacity-50"
                  :class="
                    lastAsset === a.asset_id
                      ? 'border-nanhu-jade bg-nanhu-jade text-white shadow-xs'
                      : 'border-nanhu-border bg-white text-nanhu-ink hover:border-nanhu-gold hover:bg-nanhu-gold-wash/35 hover:text-nanhu-jade'
                  "
                  @click="playAsset(a)"
                >
                  {{ playingAssetId === a.asset_id ? '切换中…' : a.label_zh }}
                </button>
              </div>
            </div>
          </div>
        </div>
      </aside>
    </div>
  </div>
</template>
