<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { AlertTriangle, Play, RotateCw, ShieldCheck } from 'lucide-vue-next'
import { api, formatApiError, type CheckinMode, type CheckinPreemption, type CheckinResponse, type CheckinSession, type CheckinSettings } from '@/services/api'
import CheckinSettingsPanel from './CheckinSettingsPanel.vue'
import { useBotState } from '@/composables/useBotState'
import { CHECKIN_STEP_ZH as steps, LANG_LABELS } from '@/data/hotelCatalog'

const props = defineProps<{ visible: boolean; destination: string }>()
const { activeTask, snapshot, checkinEvent, wsConnected, motionBlock, motionSafety, motionRevision, sendingMotion, invalidateMotion, refreshAll, showToast } = useBotState()
const sessions = ref<CheckinSession[]>([])
const settings = ref<CheckinSettings>()
const mode = ref<CheckinMode>()
const nowMs = ref(Date.now())
const lastRead = ref(0)
const guest = ref('宾客')
const lang = ref('zh')
const loading = ref(true)
const error = ref('')
const busy = ref(false)
const confirm = ref<CheckinPreemption | null>(null)
const cancelButton = ref<HTMLButtonElement>()
const startButton = ref<HTMLButtonElement>()
const expired = ref(false)
const active = computed(() => sessions.value.find(s => s.status === 'active'))
const privacy = computed(() => sessions.value.find(s => s.privacy_hold && s.session_id === snapshot.privacy_session_id))
const stopUnconfirmed = computed(() => !!(snapshot.privacy_stop_unconfirmed || (active.value || privacy.value)?.stop_unconfirmed))
const history = computed(() => sessions.value.filter(s => s.status !== 'active'))
const remaining = computed(() => {
  const seconds = active.value?.remaining_sec
  if (typeof seconds !== 'number') return null
  return Math.max(0, seconds - Math.floor(Math.max(0, nowMs.value - lastRead.value) / 1000))
})
const elapsed = computed(() => remaining.value === 0)
const allowShortcuts = computed(() => !!active.value && !active.value.privacy_hold &&
  !stopUnconfirmed.value && !snapshot.privacy_session_id && active.value.step !== 'elevator_offer')
const speechNotice = ref('')
const helpReason = ref('staff_request')
const pendingHelp = computed(() => sessions.value.some(s => s.status === 'handoff' && s.help_label && !['completed', 'cancelled'].includes(s.task_status || '')))
const ticketStatus: Record<string, string> = { dispatched: '待前台接手', in_progress: '前台已接手', completed: '已结单', cancelled: '已取消' }
const stepButton = computed(() => {
  if (active.value?.step === 'face_verify') return '现场确认核验已结束'
  if (active.value?.step === 'take_card') return '宾客已确认取卡'
  if (active.value?.step === 'elevator_offer') return '无需带路，原地结束'
  return active.value?.step === 'welcome_kiosk' ? '分步讲解' : '进入核验静候'
})
const route = computed(() => activeTask.value?.kind === 'nav' ? activeTask.value : null)
const canSwitch = computed(() => !!route.value?.owner_id && !route.value.ending_route &&
  ['NAVIGATING', 'RETURNING_ORIGIN', 'RETURN_PAUSED', 'ARRIVED', 'SPEAKING_ARRIVAL', 'DWELLING',
    'WAITING_CONVERSATION'].includes(route.value.phase || ''))
const refreshRequired = computed(() => !!confirm.value && confirm.value.motion_revision !== snapshot.motion_revision)
const disabledReason = computed(() => {
  if (loading.value || busy.value || error.value || active.value) return '请先核实入住伴随状态'
  if (route.value && !canSwitch.value) return '请先处理当前带路，待客或停车期间不能切换任务'
  if (activeTask.value && !route.value) return '当前任务尚未结束'
  if (motionBlock.value) return motionBlock.value
  return ''
})
const statuses: Record<string, string> = { completed: '陪护结束', handoff: '前台协助', cancelled: '已结束', timed_out: '静候结束' }
type Command = Parameters<typeof api.checkinCommand>[1]
const review = ref<{ session: CheckinSession; action: Command; revision: string } | null>(null)
const keepButton = ref<HTMLButtonElement>()
const reviewKey = computed(() => {
  const s = active.value || privacy.value
  return s ? `${s.session_id}/${s.version}/${s.status}/${s.step}` : ''
})
const guideReady = computed(() => !elapsed.value && !!active.value && active.value.step === 'elevator_offer' &&
  !!motionRevision.value && !motionBlock.value && activeTask.value?.session_id === active.value.session_id &&
  activeTask.value?.checkin_version === active.value.version)
watch([reviewKey, stopUnconfirmed, () => props.visible, error], () => { review.value = null }, { flush: 'sync' })
watch([motionRevision, guideReady], () => {
  if (review.value?.action === 'guide') review.value = null
}, { flush: 'sync' })
let readId = 0
async function load(silent = false) {
  const id = ++readId
  if (!silent) loading.value = true
  if (!silent) error.value = ''
  try {
    const data = await api.getCheckinSessions()
    if (!Array.isArray(data.sessions)) throw new Error('会话数据不完整')
    if (id === readId) {
      sessions.value = data.sessions
      if (data.settings && (!settings.value || data.settings.revision >= settings.value.revision)) {
        settings.value = data.settings
      }
      nowMs.value = lastRead.value = Date.now()
      error.value = ''
    }
  } catch (err) {
    if (id === readId) error.value = formatApiError(err)
  } finally {
    if (id === readId) loading.value = false
  }
}
let poll: number
let countdown: number
onMounted(() => {
  void load()
  countdown = window.setInterval(() => {
    if (props.visible && active.value) nowMs.value = Date.now()
  }, 1000)
  poll = window.setInterval(() => {
    if (props.visible && !busy.value && !loading.value && (!wsConnected.value || elapsed.value)) void load(true)
  }, 5000)
})
onUnmounted(() => { ++readId; window.clearInterval(poll); window.clearInterval(countdown) })
watch(elapsed, done => {
  if (!done) return
  review.value = null
  if (!busy.value && !loading.value) void load(true)
})
watch(() => active.value?.session_id, () => { helpReason.value = 'staff_request' })
watch([checkinEvent, wsConnected, () => activeTask.value?.session_id, () => activeTask.value?.checkin_version, () => snapshot.privacy_session_id, () => props.visible], () => {
  if (!busy.value) void load(true)
})
watch([() => props.visible, () => props.destination, () => route.value?.owner_id, () => route.value?.phase,
  () => route.value?.task_id, () => route.value?.hold_id, () => route.value?.ending_route,
  () => snapshot.privacy_session_id, () => snapshot.motion_paused, () => motionSafety.value?.code,
  error, guest, lang, mode, () => settings.value?.revision], () => {
  if (confirm.value) expired.value = props.visible
  confirm.value = null
}, { flush: 'sync' })
function reviewSwitch() {
  if (disabledReason.value || !refreshRequired.value || !confirm.value ||
      !canSwitch.value || confirm.value.owner_id !== route.value?.owner_id || !motionRevision.value) return
  confirm.value = { ...confirm.value, motion_revision: motionRevision.value }
}
function cancelSwitch() {
  confirm.value = null
  void nextTick(() => startButton.value?.focus())
}
function start() {
  if (disabledReason.value || !guest.value.trim() || confirm.value) return
  expired.value = false
  if (route.value?.owner_id) {
    confirm.value = { confirm_preempt: true, owner_id: route.value.owner_id, motion_revision: motionRevision.value }
    void nextTick(() => {
      const cancel = cancelButton.value
      cancel?.closest('[role="alertdialog"]')?.scrollIntoView?.({ block: 'center' })
      cancel?.focus({ preventScroll: true })
    })
    return
  }
  void perform(() => api.startCheckin(guest.value.trim(), lang.value, undefined, mode.value), '')
}
function switchTask() {
  const token = confirm.value
  if (!token || disabledReason.value || token.owner_id !== route.value?.owner_id ||
      token.motion_revision !== motionRevision.value || !canSwitch.value) return
  confirm.value = null
  void perform(() => api.startCheckin(guest.value.trim(), lang.value, token, mode.value), '已停稳并启动入住伴随', true)
}
function command(session: CheckinSession, action: Command) {
  if (busy.value || review.value || !Number.isInteger(session.version) || session.version < 1) return
  if (action === 'guide' && !guideReady.value) return
  if (action === 'guide' || action === 'card_taken' || action === 'release-privacy' || (action === 'step' && session.step === 'face_verify')) {
    review.value = { session, action, revision: motionRevision.value }
    void nextTick(() => {
      keepButton.value?.closest('[role="alertdialog"]')?.scrollIntoView?.({ block: 'center' })
      keepButton.value?.focus({ preventScroll: true })
    })
    return
  }
  sendCommand(session, action)
}
function approve() {
  const pending = review.value
  review.value = null
  if (!pending || busy.value || !props.visible || error.value) return
  if (pending.action === 'guide' && (!guideReady.value || pending.revision !== motionRevision.value)) return
  const current = pending.action === 'release-privacy' ? privacy.value : active.value
  if (!current || pending.session.session_id !== current.session_id || pending.session.version !== current.version) return
  sendCommand(current, pending.action)
}
function sendCommand(session: CheckinSession, action: Command) {
  const options = action === 'guide' ? { confirmed: true, motion_revision: motionRevision.value }
    : action === 'handoff' ? { reason: helpReason.value }
    : action === 'release-privacy' || action === 'card_taken' || (action === 'step' && session.step === 'face_verify')
      ? { confirmed: true } : {}
  const messages = { step: '', repeat: '已重播指引', handoff: '已登记求助，等待前台接手', cancel: '已结束会话',
    'release-privacy': '已结束隐私静候', guide: '已启动前往 1F 电梯通道口的带路',
    quick: '本次已切换快速引导', stay: '本次已切换按需陪护', card_taken: '', face_start: '' }
  void perform(() => api.checkinCommand(session, action, options), messages[action], action === 'guide')
}
async function perform(send: () => Promise<CheckinResponse>, message: string, switching = false) {
  if (busy.value) return
  busy.value = true
  speechNotice.value = ''
  if (switching) sendingMotion.value = true
  try {
    const data = await send()
    if (data.ok && data.session?.status === 'active') mode.value = undefined
    if (data.ok && data.session?.status === 'handoff' && !data.session.task_id) showToast('工单待同步，请直接联系一楼前台', 'warn')
    else if (data.ok && data.spoken === false) {
      if (data.session?.status !== 'active') speechNotice.value = '进度已更新，语音未确认播完。请现场说明。'
    }
    else if (!data.ok) showToast(data.detail || '操作未确认，请核实当前任务', 'warn')
    else if (message) showToast(message, 'info')
  } catch (err) {
    showToast(`操作未确认，请先核实当前状态。${formatApiError(err)}`, 'error')
  } finally {
    invalidateMotion()
    await Promise.all([load(true), refreshAll(true)])
    if (switching) sendingMotion.value = false
    busy.value = false
  }
}
</script>

<template>
  <div class="space-y-3 text-xs leading-5 text-nanhu-ink-muted">
    <h3 :class="active || privacy ? 'sr-only' : 'text-sm font-semibold text-nanhu-jade'">忆客自助入住伴随引导</h3>
    <p v-if="loading" role="status">正在读取伴随会话…</p>
    <div v-else-if="error" role="alert" class="rounded-xl bg-nanhu-cinnabar-wash p-3 text-nanhu-cinnabar">
      入住伴随暂不可用。{{ error }}
      <button class="inline-flex min-h-11 items-center gap-1 px-2 font-semibold underline" @click="load()">
        <RotateCw class="h-4 w-4" />重新读取会话
      </button>
    </div>
    <template v-else>
      <p v-if="!active && !privacy">正式带路到点后会询问是否需要陪护，宾客谢绝或无回应时会尝试返回迎宾点。手动启动后在原地结束。请勿输入姓名或证件号。</p>
      <p v-else-if="active">以自助机屏幕为准。宾客无需逐步报进度，请按需讲解或协助。</p>
      <p v-if="stopUnconfirmed" role="alert" class="rounded-lg bg-nanhu-cinnabar-wash p-2 font-semibold text-nanhu-cinnabar">
        停车未确认。请保持距离，立即现场核实，必要时使用硬件急停。
      </p>
      <p v-if="active?.prompt_unconfirmed" role="status" class="text-nanhu-gold-dark">语音未确认播完。请现场说明，必要时重播。</p>
      <p v-else-if="speechNotice" role="status" class="text-nanhu-gold-dark">{{ speechNotice }}</p>
      <div v-if="privacy && !active" class="rounded-xl bg-nanhu-gold-wash p-3 text-nanhu-gold-dark">
        <p class="font-semibold">陪护已结束，隐私运动锁仍然开启。</p>
        <p>请现场核实宾客已结束核验并离开核验区域。结单不会自动解锁。</p>
        <div v-if="!review" class="mt-2 flex flex-wrap gap-2">
          <button class="action bg-white" data-testid="checkin-release" :disabled="busy" @click="command(privacy, 'release-privacy')">现场确认核验已结束</button>
          <button v-if="['timed_out', 'cancelled'].includes(privacy.status)" class="action border border-nanhu-gold/60"
            data-testid="checkin-held-help" :disabled="busy" @click="command(privacy, 'handoff')">请求前台协助</button>
        </div>
      </div>
      <template v-else-if="!active">
        <div v-if="settings" class="grid grid-cols-2 gap-2" role="group" aria-label="本次陪护模式">
          <button v-for="kind in (['quick', 'assisted'] as const)" :key="kind" type="button" :disabled="busy"
            :aria-pressed="(mode ?? settings.default_mode) === kind" :data-testid="`checkin-mode-${kind}`"
            class="rounded-xl border p-3 text-left transition-colors"
            :class="(mode ?? settings.default_mode) === kind ? 'border-nanhu-jade bg-nanhu-mist text-nanhu-jade' : 'border-nanhu-border text-nanhu-ink-muted'"
            @click="mode = kind">
            <span class="block font-semibold">{{ kind === 'quick' ? '快速引导' : '按需陪护' }} · {{ kind === 'quick' ? settings.quick_sec : settings.assisted_sec }} 秒</span>
            <span>{{ kind === 'quick' ? '简短询问后等候回应' : '讲解或多等一会儿' }}</span>
          </button>
        </div>
        <div class="flex flex-wrap gap-2">
          <input v-model="guest" aria-label="脱敏称呼" maxlength="24" placeholder="脱敏称呼" class="field w-24 flex-1" :disabled="busy" />
          <select v-model="lang" aria-label="伴随语种" class="field" :disabled="busy">
            <option value="zh">中文</option><option value="en">English</option>
            <option value="ja">日本語</option><option value="ko">한국어</option>
          </select>
          <button ref="startButton" data-testid="checkin-start" class="action primary" :disabled="!!disabledReason || !guest.trim() || !!confirm" @click="start">
            <Play class="h-3.5 w-3.5" />{{ busy ? '核实中…' : '启动伴随' }}
          </button>
        </div>
        <div v-if="confirm" role="alertdialog" aria-labelledby="switch-title" aria-describedby="switch-detail"
          class="rounded-xl border border-nanhu-gold/60 bg-nanhu-gold-wash p-3 text-nanhu-ink" @keydown.esc.stop="cancelSwitch">
          <h4 id="switch-title" class="flex items-center gap-1 font-semibold"><AlertTriangle class="h-4 w-4" />停止当前带路，切换到入住伴随？</h4>
          <p id="switch-detail" class="my-2">将结束前往「{{ destination }}」的路线，不自动返航。确认停稳后才会启动伴随，原路线不能续带。</p>
          <p v-if="refreshRequired || disabledReason" role="status" class="mb-2 text-nanhu-gold-dark">
            {{ disabledReason || '安全状态已刷新，请重新核对当前路线后再确认停车。' }}
          </p>
          <div class="flex flex-wrap gap-2">
            <button ref="cancelButton" class="action border border-nanhu-border bg-white" data-testid="checkin-keep" @click="cancelSwitch">保留当前路线</button>
            <button v-if="refreshRequired" class="action border border-nanhu-jade bg-white text-nanhu-jade" data-testid="checkin-review-route"
              :disabled="!!disabledReason" @click="reviewSwitch">重新核对当前路线</button>
            <button v-else class="action bg-nanhu-cinnabar text-white" data-testid="checkin-confirm"
              :disabled="!!disabledReason" @click="switchTask">确认停车并切换</button>
          </div>
        </div>
        <p v-else-if="expired" role="status" class="text-nanhu-gold-dark">任务或确认信息已更新，请重新核实后再启动。</p>
        <p v-else-if="disabledReason && !busy" class="text-nanhu-gold-dark">{{ disabledReason }}</p>
        <p v-else-if="route" class="text-nanhu-gold-dark">当前路线前往「{{ destination }}」。切换至入住伴随会结束当前带路，需再次确认。</p>
      </template>
      <div v-else class="rounded-xl bg-nanhu-mist p-3">
        <div class="flex flex-wrap items-center justify-between gap-1 font-semibold text-nanhu-jade">
          <p aria-live="polite">{{ steps[active.step] || '进度待核实' }}</p>
          <span>{{ LANG_LABELS[active.lang] || '语种待核实' }} · {{ active.mode === 'assisted' ? '按需陪护' : '快速引导' }}</span>
        </div>
        <div v-if="active.quiet_hold" class="my-2 rounded-lg bg-white px-3 py-2">
          <div class="flex flex-wrap items-center justify-between gap-1 text-nanhu-jade">
            <span class="inline-flex items-center gap-1 font-semibold"><ShieldCheck class="h-4 w-4" />静候保护中</span>
            <span class="tabular-nums" role="timer" data-testid="checkin-countdown">
              {{ remaining === null ? '讲解中' : elapsed ? '正在核对状态' : `剩余 ${remaining} 秒` }}
            </span>
          </div>
          <div v-if="active.idle_sec && remaining !== null" aria-hidden="true" class="my-2 h-1 overflow-hidden rounded-full bg-nanhu-mist">
            <div class="h-full rounded-full bg-nanhu-jade" :style="{ width: `${Math.min(100, remaining / active.idle_sec * 100)}%` }"></div>
          </div>
          <p v-if="active.privacy_hold || snapshot.privacy_session_id">当前禁止运动，超时后仍留在原地。</p>
          <p v-else-if="active.remaining_sec === null">正在等待播报回执，确认后显示本次等候安排。</p>
          <p v-else-if="active.prompt_unconfirmed">未确认播报完成，本次超时不自动返航。</p>
          <p v-else-if="active.return_on_end" data-testid="checkin-return-policy">
            {{ elapsed ? '正在核对返航条件，请留意当前任务。' : '宾客谢绝或无回应时，安全复检通过后返回迎宾点。' }}
          </p>
          <p v-else>无交互时静默结束，原地待命。</p>
        </div>
        <p v-if="active.privacy_hold" class="my-2 rounded-lg bg-nanhu-gold-wash p-2 font-semibold text-nanhu-gold-dark">隐私运动锁已开启。结束、超时或转人工后继续锁定。</p>
        <p v-if="active.prompt" :lang="active.lang" class="mt-1 text-nanhu-ink">{{ active.prompt }}</p>
        <p v-if="active.step === 'elevator_offer' && motionBlock" class="text-nanhu-cinnabar">{{ motionBlock }}</p>
        <div v-if="!review" class="mt-2 flex flex-wrap gap-2">
          <button v-if="active.step === 'elevator_offer'" class="action primary" data-testid="checkin-guide"
            :disabled="busy || !guideReady"
            @click="command(active, 'guide')">带路至一楼电梯口</button>
          <button v-else data-testid="checkin-step" class="action primary" :disabled="busy || elapsed"
            @click="command(active, active.step === 'take_card' ? 'card_taken' : 'step')">{{ stepButton }}</button>
          <button v-if="allowShortcuts && active.step !== 'scan_id'" class="action bg-white" data-testid="checkin-face" :disabled="busy"
            @click="command(active, 'face_start')">进入核验静候</button>
          <button v-if="allowShortcuts && active.step !== 'take_card'" class="action bg-white" data-testid="checkin-pickup" :disabled="busy || elapsed"
            @click="command(active, 'card_taken')">已取卡，询问带路</button>
          <button v-if="allowShortcuts" class="action bg-white" data-testid="checkin-mode-switch" :disabled="busy || elapsed || active.remaining_sec === null"
            @click="command(active, active.mode === 'assisted' ? 'quick' : 'stay')">{{ active.mode === 'assisted' ? '切回快速引导' : '延长为按需陪护' }}</button>
          <button class="action bg-white" data-testid="checkin-repeat" :disabled="busy || elapsed" @click="command(active, 'repeat')">重播指引</button>
          <button class="action bg-white" data-testid="checkin-cancel" :disabled="busy" @click="command(active, 'cancel')">{{ active.step === 'elevator_offer' ? stepButton : '结束陪护，留在原地' }}</button>
        </div>
        <div v-if="!review" class="mt-3 flex flex-wrap gap-2 border-t border-nanhu-border pt-3">
          <select v-model="helpReason" class="field flex-1" aria-label="求助原因" :disabled="busy">
            <option value="staff_request">现场协助</option><option value="id_read">证件读取困难</option>
            <option value="verification">核验困难</option><option value="booking">未找到预订</option>
            <option value="payment">支付遇到困难</option>
            <option value="card">未取到房卡</option><option value="kiosk">自助机无法操作</option>
          </select>
          <button class="action bg-nanhu-gold-wash text-nanhu-gold-dark" data-testid="checkin-handoff" :disabled="busy" @click="command(active, 'handoff')">请求前台协助</button>
        </div>
      </div>
      <div v-if="review" role="alertdialog" aria-labelledby="checkin-review-title" aria-describedby="checkin-review-detail"
        class="rounded-xl border border-nanhu-gold/60 bg-nanhu-gold-wash p-3 text-nanhu-ink" @keydown.esc.stop="review = null">
        <h4 id="checkin-review-title" class="font-semibold">{{ review.action === 'guide' ? '宾客已同意现在出发吗？' : review.action === 'card_taken' ? '宾客已实际拿到房卡吗？' : '现场确认核验已经结束吗？' }}</h4>
        <p id="checkin-review-detail" class="my-2">{{ review.action === 'guide'
          ? '请确认宾客已收好证件和房卡，且前方通道安全。确认后机器人将前往一楼电梯口。'
          : review.action === 'card_taken' ? '请向宾客确认已取走房卡。此操作只询问是否需要带路，不会发车。'
          : '请先现场确认机器人已停稳、核验已结束且区域安全。此操作仅解除隐私运动锁，不会启动带路或解除其他安全锁。' }}</p>
        <div class="flex flex-wrap gap-2">
          <button ref="keepButton" class="action bg-white" data-testid="checkin-keep-still" @click="review = null">继续静候</button>
          <button class="action primary" data-testid="checkin-approve" :disabled="busy" @click="approve">
            {{ review.action === 'guide' ? '宾客已同意，确认出发' : review.action === 'card_taken' ? '已取到房卡，询问带路' : '核验已结束，解除隐私锁' }}
          </button>
        </div>
      </div>
      <RouterLink v-if="pendingHelp" to="/pms?tab=tasks&origin=checkin" class="inline-flex min-h-11 items-center font-semibold text-nanhu-jade underline">查看待处理的入住求助工单</RouterLink>
      <CheckinSettingsPanel v-if="settings && !review && !confirm" :settings="settings" @refresh="load(true)" />
      <p v-if="!sessions.length" class="border-t border-nanhu-border pt-3">暂无入住伴随会话记录</p>
      <div v-else-if="history.length" class="max-h-48 divide-y divide-nanhu-border overflow-y-auto">
        <div v-for="s in history" :key="s.session_id" class="flex flex-wrap justify-between gap-2 py-2">
          <span>{{ s.guest_label }} · {{ LANG_LABELS[s.lang] || '语种待核实' }}<template v-if="s.step !== 'completed'"> · {{ steps[s.step] || '进度待核实' }}</template></span>
          <span>{{ statuses[s.status] || '状态待核实' }}</span>
          <p v-if="s.help_label" class="w-full text-nanhu-ink">{{ s.help_label }} ·
            <template v-if="s.task_id">工单 #{{ s.task_id }} · {{ ticketStatus[s.task_status || ''] || '待核实' }}</template>
            <span v-else class="text-nanhu-cinnabar">工单待同步，请直接联系前台</span>
          </p>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.field { @apply min-h-11 min-w-0 rounded-xl border border-nanhu-border bg-white px-2.5 text-[13px] text-nanhu-ink; }
.action { @apply inline-flex min-h-11 items-center justify-center gap-1 rounded-xl px-3 font-semibold disabled:opacity-50; }
.primary { @apply bg-nanhu-jade text-white hover:bg-nanhu-jade-mid; }
</style>
