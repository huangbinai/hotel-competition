<script setup lang="ts">
import { computed } from 'vue'
import { ChevronDown, Clock3, Hand, Home, MapPin, Signpost, Volume2 } from 'lucide-vue-next'
import type { GuidanceReceipt, LiftGuidance } from '@/services/api'

const props = defineProps<{ guide: LiftGuidance; phase: string; returning: boolean; elapsed: string }>()
const promptOpen = defineModel<boolean>('promptOpen', { required: true })
const languages = { zh: '中文', en: '英语', ja: '日语', ko: '韩语' }
const receipts: Record<GuidanceReceipt, string> = {
  pending: '待执行', awaiting: '已下发，待确认', running: '执行中', completed: '已完成',
  interrupted: '已中断', failed: '执行失败', disabled: '未启用', skipped: '已跳过',
  clearance_blocked: '净空不足，已跳过', clearance_unknown: '净空未知，已跳过',
  timeout: '回执超时', unconfirmed: '结果待确认'
}
const warning = (value: GuidanceReceipt) => !['pending', 'running', 'completed', 'disabled'].includes(value)
const direct = computed(() => props.guide.destination === 'elevator')
const stages = computed(() => {
  const { guide, phase, returning } = props
  const paused = phase === 'WAITING_GUEST' || phase === 'RETURN_PAUSED'
  const arrival = guide.arrived ? '已到达' : paused ? '带路暂停' : phase === 'NAVIGATING' ? '带路中' : '待确认'
  const home = returning ? (paused ? '返航暂停' : phase === 'RETURNING_ORIGIN' ? '返航中' : '待确认')
    : guide.auto_return ? '待返航' : '不自动返航'
  return [
    { key: 'arrival', name: '1F 通道口', icon: MapPin, text: arrival, done: guide.arrived, warn: paused && !returning },
    { key: 'speech', name: '语音', icon: Volume2, text: guide.speech === 'running' ? '播报中' : receipts[guide.speech],
      done: guide.speech === 'completed', warn: warning(guide.speech) },
    { key: 'gesture', name: '指引手势', icon: Hand, text: receipts[guide.gesture],
      done: guide.gesture === 'completed', warn: warning(guide.gesture) },
    { key: 'return', name: '迎宾点', icon: Home, text: home, done: false, warn: paused && returning }
  ]
})
</script>

<template>
  <section class="rounded-xl border border-nanhu-border/80 bg-nanhu-paper/50 px-3 py-2.5"
    data-testid="lift-guidance" aria-labelledby="lift-guidance-title">
    <div class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
      <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
        <h3 id="lift-guidance-title" class="inline-flex items-center gap-1.5 text-[13px] font-semibold text-nanhu-jade-deep">
          <Signpost class="h-4 w-4" />{{ direct ? '电梯口方向指引' : '乘梯服务详情' }}
        </h3>
        <span v-if="returning && !direct && guide.name && guide.floor" class="font-medium text-nanhu-ink">{{ guide.name }} · {{ guide.floor }}F</span>
        <span class="text-nanhu-ink-muted">{{ languages[guide.lang] || '语言待确认' }} · 仅限 1F · 梯控未接入</span>
      </div>
      <span v-if="elapsed" class="inline-flex items-center gap-1 tabular-nums text-nanhu-ink-muted">
        <Clock3 class="h-3.5 w-3.5" />任务用时 {{ elapsed }}
      </span>
    </div>
    <dl class="my-2 grid grid-cols-2 gap-x-3 gap-y-2 border-y border-nanhu-border/70 py-2 md:grid-cols-4" aria-live="polite">
      <div v-for="stage in stages" :key="stage.key" class="flex flex-wrap items-center gap-x-1.5 gap-y-0.5"
        :data-testid="`lift-${stage.key}`">
        <dt class="inline-flex items-center gap-1 text-nanhu-ink-muted">
          <component :is="stage.icon" class="h-3.5 w-3.5" aria-hidden="true" />{{ stage.name }}
        </dt>
        <dd class="font-semibold" :class="stage.warn ? 'text-nanhu-gold-dark' : stage.done ? 'text-nanhu-jade' : 'text-nanhu-ink'">
          {{ stage.text || '结果待确认' }}
        </dd>
      </div>
    </dl>
    <div v-if="guide.prompt">
      <button type="button" class="flex min-h-8 items-center gap-1 font-medium text-nanhu-jade"
        aria-controls="lift-prompt" :aria-expanded="promptOpen" @click="promptOpen = !promptOpen">
        {{ promptOpen ? '收起' : '查看' }}标准指引话术
        <ChevronDown class="h-3.5 w-3.5 transition-transform" :class="{ 'rotate-180': promptOpen }" />
      </button>
      <p v-show="promptOpen" id="lift-prompt" class="break-words text-[13px] leading-5 text-nanhu-ink" :lang="guide.lang">{{ guide.prompt }}</p>
    </div>
    <p v-else class="text-nanhu-ink-muted">标准指引话术待核实</p>
  </section>
</template>
