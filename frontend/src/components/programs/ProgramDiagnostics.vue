<script setup lang="ts">
import { computed } from 'vue'
import type { ProgramPlan, ProgramItem } from '@/services/api'
import { formatGestureName, LANG_LABELS } from '@/data/hotelCatalog'
import { cueLine, screenLabel, stepChipLabel, timingDelta } from './steps'

const props = defineProps<{ plan: ProgramPlan; target?: number; previous?: ProgramPlan; selectable?: boolean }>()
defineEmits<{ select: [index: number] }>()
const changes = computed(() => {
  if (!props.previous) return []
  const before = props.previous.items
  const after = props.plan.items
  return Array.from({ length: Math.max(before.length, after.length) }, (_, i) => ({
    number: i + 1, before: before[i], after: after[i]
  })).filter(row => JSON.stringify(row.before) !== JSON.stringify(row.after))
})
function describe(item: ProgramItem | undefined) {
  if (!item) return '无此环节'
  return [item.label || stepChipLabel(item), ...(item.layers || [item]).flatMap(s => [
    s.lang && LANG_LABELS[s.lang], cueLine(s), s.gesture_id && formatGestureName(s.gesture_id), screenLabel(s),
    s.static_text && `备用词「${s.static_text}」`, s.handoff_role && '交还司仪',
    s.expression_delay_sec && `${s.expression_delay_sec} 秒后切换表情`,
    s.screen_end === 'timed' && `显示 ${s.duration_sec} 秒后收起`,
    s.type === 'wait' && `${stepChipLabel(s)} · ${s.wait_mode === 'optional' ? '可跳过' : '必需确认'}`,
    ...(['speech', 'motion', 'screen'] as const).map((lane, i) => {
      const start = s[`${lane}_delay_sec`]
      const trigger = s[`${lane}_trigger`]
      const links: Record<string, string> = { motion_end: '动作结束', speech_start: '开口', speech_end: '说完' }
      return start || trigger ? `${['语音', '动作', '画面'][i]}跟随${links[String(trigger)] || '环节开始'} +${start || 0} 秒` : ''
    })
  ]), `${item.estimated_sec || 0} 秒`].filter(Boolean).join(' · ')
}
</script>

<template>
  <div class="space-y-1.5 text-xs leading-5 text-nanhu-ink-muted" data-testid="program-diagnostics">
    <p v-if="plan.static_items?.length" class="text-nanhu-jade">正常 {{ plan.duration_sec }} 秒 · 静态 {{ plan.static_duration_sec }} 秒 · 静态版结束{{ timingDelta((plan.static_duration_sec || 0) - plan.duration_sec) }}</p>
    <p v-if="target && Math.abs(plan.duration_sec - target) >= 1">目标 {{ target }} 秒，预计{{ plan.duration_sec > target ? '超出' : '还差' }} {{ +Math.abs(plan.duration_sec - target).toFixed(2) }} 秒，等待另计。</p>
    <details v-if="plan.diagnostics?.length" class="rounded-lg bg-nanhu-gold-wash/50 px-3 py-2">
      <summary class="cursor-pointer font-semibold text-nanhu-gold-dark">编排建议 · {{ plan.diagnostics.length }} 项</summary>
      <ul class="mt-1 space-y-1">
        <li v-for="item in plan.diagnostics" :key="`${item.step_number}-${item.code}`" class="break-words">
          <button v-if="selectable" type="button" class="font-semibold text-nanhu-jade underline" @click="$emit('select', item.step_number - 1)">第 {{ item.step_number }} 步</button>
          <span v-else>第 {{ item.step_number }} 步</span> · {{ item.message }}
        </li>
      </ul>
    </details>
    <details v-if="previous" open class="rounded-lg border border-nanhu-border px-3 py-2">
      <summary class="cursor-pointer font-semibold text-nanhu-jade">本次微调 · {{ changes.length }} 处环节变化 · {{ previous.duration_sec }} → {{ plan.duration_sec }} 秒</summary>
      <div class="max-h-52 divide-y divide-nanhu-border overflow-y-auto">
        <div v-for="row in changes" :key="row.number" class="break-words py-2">
          <p>第 {{ row.number }} 步 · 原 {{ describe(row.before) }}</p>
          <p class="text-nanhu-jade">改为 {{ describe(row.after) }}</p>
        </div>
      </div>
    </details>
  </div>
</template>
