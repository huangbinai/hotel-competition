<script setup lang="ts">
import { AlertTriangle, CheckCircle2, CreditCard, Play, RotateCcw, ShieldAlert, UserRound } from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import { api } from '@/services/api'
import type { CheckinSession, CheckinStart, CheckinState, ReasonCode } from '@/types/api'

const props = defineProps<{
  robotOnline?: boolean
}>()

const emit = defineEmits<{
  updated: []
}>()

const STEPS: Array<{ state: CheckinState; label: string; tip: string }> = [
  { state: 'ARRIVED', label: '抵达自助机', tip: '引导点击屏幕「有预订入住 / 团队入住」' },
  { state: 'WAIT_ID', label: '刷身份证', tip: '平放至中间蓝白背光感应区' },
  { state: 'WAIT_FACE', label: '人脸核验', tip: '摘口罩/墨镜正对上方摄像头' },
  { state: 'PAY_NOTICE', label: '扫码避让', tip: '礼貌避让，提示屏幕扫码支付' },
  { state: 'ISSUE_CARD', label: '制卡取卡', tip: '关注右侧收/发卡口亮灯取卡' },
  { state: 'DONE', label: '完成亮码', tip: '头屏切换四语 OTA 评价引导码' }
]

const NEXT_STATE_MAP: Partial<Record<CheckinState, CheckinState>> = {
  ARRIVED: 'WAIT_ID',
  WAIT_ID: 'WAIT_FACE',
  WAIT_FACE: 'PAY_NOTICE',
  PAY_NOTICE: 'ISSUE_CARD',
  ISSUE_CARD: 'DONE'
}

const lang = ref<CheckinStart['lang']>('zh')
const salutation = ref<'客人' | '贵宾'>('客人')
const activeSession = ref<CheckinSession | null>(null)
const busy = ref(false)
const feedback = ref<{ ok: boolean; text: string } | null>(null)

const currentStepIndex = computed(() => {
  if (!activeSession.value) return -1
  const st = activeSession.value.current_state
  if (st === 'ERR_RETRY' && activeSession.value.retry_from) {
    return STEPS.findIndex(s => s.state === activeSession.value!.retry_from)
  }
  return STEPS.findIndex(s => s.state === st)
})

const nextTarget = computed<CheckinState | null>(() => {
  const s = activeSession.value
  if (!s || s.lifecycle !== 'active') return null
  if (s.current_state === 'ERR_RETRY') return s.retry_from ?? 'WAIT_ID'
  return NEXT_STATE_MAP[s.current_state] ?? null
})

function reqId(prefix: string) {
  return `ui_${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`
}

async function loadLatest() {
  try {
    const res = await api.getCheckinSessions(10)
    const active = res.items.find(item => item.lifecycle === 'active')
    activeSession.value = active ?? res.items[0] ?? null
  } catch {
    // Keep silent on initial panel load when unauthorized/offline
  }
}

async function handleStart() {
  busy.value = true
  feedback.value = null
  try {
    const res = await api.startCheckin({
      start_request_id: reqId('start'),
      lang: lang.value,
      arrival_source: 'staff_manual',
      guest_salutation: salutation.value
    })
    activeSession.value = res.session
    feedback.value = { ok: true, text: '已开启忆客智能伴随引导，机器人正在提示点击屏幕。' }
    emit('updated')
  } catch (err) {
    feedback.value = { ok: false, text: (err as Error).message }
  } finally {
    busy.value = false
  }
}

async function handleTransition(target: CheckinState, reasonCode?: ReasonCode) {
  const s = activeSession.value
  if (!s || s.lifecycle !== 'active') return
  busy.value = true
  feedback.value = null
  try {
    const res = await api.transitionCheckin(s.session_id, {
      request_id: reqId(target.toLowerCase()),
      expected_version: s.version,
      target_state: target,
      proof_source: 'manual_staff_confirmed',
      ...(reasonCode ? { reason_code: reasonCode } : {})
    })
    activeSession.value = res.session
    if (res.session.current_state === 'DONE') {
      feedback.value = { ok: true, text: '取卡完成！已自动触发头屏 OTA 评价引导码。' }
    } else if (res.session.current_state === 'ERR_ESCALATE_HUMAN' || res.session.lifecycle === 'handed_over') {
      feedback.value = { ok: false, text: '已升级至前台人工接手，并推送紧急告警。' }
    } else if (target === 'ERR_RETRY') {
      feedback.value = { ok: false, text: `已播报安抚重试提示（累计失败 ${res.session.retry_count} 次，满 2 次自动转人工）。` }
    } else {
      feedback.value = { ok: true, text: `已推进至：${STEPS.find(st => st.state === res.session.current_state)?.label || res.session.current_state}` }
    }
    emit('updated')
  } catch (err) {
    feedback.value = { ok: false, text: (err as Error).message }
  } finally {
    busy.value = false
  }
}

async function handleHandoff(reasonCode: ReasonCode) {
  const s = activeSession.value
  if (!s || s.lifecycle !== 'active') return
  busy.value = true
  feedback.value = null
  try {
    const res = await api.handoffCheckin(s.session_id, {
      request_id: reqId('handoff'),
      expected_version: s.version,
      reason_code: reasonCode
    })
    activeSession.value = res.session
    feedback.value = { ok: false, text: '已转交前台人工处理并生成告警。' }
    emit('updated')
  } catch (err) {
    feedback.value = { ok: false, text: (err as Error).message }
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  void loadLatest()
})
</script>

<template>
  <section class="nanhu-card p-5 sm:p-6">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
          <CreditCard class="h-4 w-4" />
        </span>
        <h2 class="panel-heading">自助入住伴随引导</h2>
      </div>
      <span
        v-if="activeSession"
        class="rounded-full border px-2.5 py-0.5 text-xs font-medium"
        :class="
          activeSession.lifecycle === 'active'
            ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
            : activeSession.lifecycle === 'handed_over'
              ? 'border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
              : 'border-nanhu-border bg-[#f4f7f6] text-nanhu-ink-muted'
        "
      >
        {{
          activeSession.lifecycle === 'active'
            ? '引导进行中'
            : activeSession.lifecycle === 'handed_over'
              ? '已转前台人工'
              : activeSession.lifecycle === 'completed'
                ? '已完成'
                : activeSession.lifecycle
        }}
      </span>
    </div>

    <p class="mt-2.5 text-xs leading-5 text-nanhu-ink-muted">
      适配大堂「忆客智能」自助机（No.1829）：机器人只做流程指引与安抚，核验、收银与发卡均由酒店设备闭环，严禁拍摄身份证/屏幕。
    </p>

    <!-- Start Controls -->
    <div v-if="!activeSession || activeSession.lifecycle !== 'active'" class="mt-4 space-y-3 rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3.5">
      <div class="grid grid-cols-2 gap-2">
        <label class="text-xs text-nanhu-ink-muted">
          语种
          <select
            v-model="lang"
            class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
          >
            <option value="zh">中文</option>
            <option value="en">English</option>
            <option value="ja">日本語</option>
            <option value="ko">한국어</option>
          </select>
        </label>
        <label class="text-xs text-nanhu-ink-muted">
          称呼（脱敏）
          <select
            v-model="salutation"
            class="mt-1 w-full rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
          >
            <option value="客人">客人</option>
            <option value="贵宾">贵宾</option>
          </select>
        </label>
      </div>
      <button
        type="button"
        class="inline-flex w-full items-center justify-center gap-1.5 rounded-xl bg-nanhu-jade px-4 py-2 text-xs font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
        :disabled="busy || props.robotOnline === false"
        @click="handleStart"
      >
        <Play class="h-3.5 w-3.5" />
        {{ busy ? '启动中...' : '开始伴随引导' }}
      </button>
    </div>

    <!-- Active Session Progress -->
    <div v-else class="mt-4 space-y-3">
      <div class="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
        <div
          v-for="(step, idx) in STEPS"
          :key="step.state"
          class="rounded-lg border px-2.5 py-2 text-xs"
          :class="
            activeSession.current_state === step.state
              ? 'border-nanhu-gold bg-nanhu-gold-wash/60 font-semibold text-nanhu-jade'
              : currentStepIndex > idx
                ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                : 'border-nanhu-border bg-white text-nanhu-ink-subtle'
          "
        >
          <p class="truncate">{{ idx + 1 }}. {{ step.label }}</p>
        </div>
      </div>

      <div class="rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3 text-xs text-nanhu-ink">
        <p class="font-semibold text-nanhu-jade">
          当前提示：{{ STEPS[Math.max(0, currentStepIndex)]?.tip }}
        </p>
        <p class="mt-1 text-[11px] text-nanhu-ink-muted">
          重试计数：{{ activeSession.retry_count }} / 2 · 语种：{{ activeSession.lang.toUpperCase() }}
        </p>
      </div>

      <div class="flex flex-wrap gap-2">
        <button
          v-if="nextTarget"
          type="button"
          class="inline-flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-nanhu-jade px-3 py-2 text-xs font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
          :disabled="busy"
          @click="handleTransition(nextTarget)"
        >
          <CheckCircle2 class="h-3.5 w-3.5" />
          {{ nextTarget === 'DONE' ? '确认取卡完成' : '下一步' }}
        </button>
        <button
          v-if="activeSession.current_state === 'WAIT_ID' || activeSession.current_state === 'WAIT_FACE'"
          type="button"
          class="inline-flex items-center gap-1 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-900 hover:bg-amber-100 disabled:opacity-50"
          :disabled="busy"
          @click="handleTransition('ERR_RETRY')"
        >
          <RotateCcw class="h-3.5 w-3.5" />
          识别失败重试
        </button>
        <button
          v-if="activeSession.current_state === 'ISSUE_CARD'"
          type="button"
          class="inline-flex items-center gap-1 rounded-xl border border-nanhu-cinnabar/35 bg-nanhu-cinnabar-wash px-3 py-2 text-xs font-medium text-nanhu-cinnabar hover:opacity-90 disabled:opacity-50"
          :disabled="busy"
          @click="handleTransition('ERR_CARD_EMPTY', 'card_empty')"
        >
          <AlertTriangle class="h-3.5 w-3.5" />
          房卡机缺卡
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded-xl border border-nanhu-border bg-white px-3 py-2 text-xs font-medium text-nanhu-cinnabar hover:bg-nanhu-cinnabar-wash/60 disabled:opacity-50"
          :disabled="busy"
          @click="handleHandoff('foreign_passport_assist')"
        >
          <ShieldAlert v-if="activeSession.current_state === 'ERR_RETRY'" class="h-3.5 w-3.5" />
          <UserRound v-else class="h-3.5 w-3.5" />
          转前台人工
        </button>
      </div>
    </div>

    <p
      v-if="feedback"
      class="mt-3 text-xs font-medium"
      :class="feedback.ok ? 'text-emerald-700' : 'text-nanhu-cinnabar'"
    >
      {{ feedback.text }}
    </p>
  </section>
</template>
