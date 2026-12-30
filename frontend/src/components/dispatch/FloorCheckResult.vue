<script setup lang="ts">
import { computed } from 'vue'
import { CheckCircle2, CircleAlert, CircleMinus, CircleX, Info, ShieldCheck } from 'lucide-vue-next'
import { decisions, policyLabels, stageLabels, stepLabels } from '@/data/floorAccess'
import type { FloorRecord } from '@/services/api'

const props = defineProps<{ record: FloorRecord }>()
const icons = { allowed: CheckCircle2, blocked: CircleX, guide: Info, handoff: CircleAlert }
const stepIcons = { passed: CheckCircle2, blocked: CircleX, timeout: CircleAlert, skipped: CircleMinus, info: Info }
const stepColors = {
  passed: 'text-nanhu-jade', blocked: 'text-nanhu-cinnabar', timeout: 'text-nanhu-gold-dark',
  skipped: 'text-nanhu-ink-muted', info: 'text-nanhu-gold-dark'
}
const identity = computed(() => {
  const { scenario, role, authorized } = props.record
  if (scenario !== 'manual') return authorized ? '模拟员工任务已授权' : '模拟员工任务未授权'
  return `${role === 'guest' ? '宾客' : '员工'}${authorized ? '在' : '不在'}该层白名单内`
})
</script>

<template>
  <div class="space-y-2.5 text-[13px] leading-5 text-nanhu-ink">
    <div class="flex items-start gap-2 rounded-xl px-3 py-2.5 font-semibold" :class="decisions[record.decision].color">
      <component :is="icons[record.decision]" class="mt-0.5 h-4 w-4 shrink-0" />{{ record.reason }}
    </div>
    <div class="flex flex-wrap justify-between gap-1 text-xs text-nanhu-ink-muted">
      <span>目标 · {{ record.floor ? `${record.floor} ${record.zone}` : `${record.zone}（示例）` }}</span>
      <span v-if="record.policy !== 'authorized'"
        :class="{ 'text-nanhu-cinnabar': ['no_stop', 'deny'].includes(record.policy) }">{{ policyLabels[record.policy] }}</span>
      <span v-else-if="record.steps">设备回执均为模拟</span>
      <span v-else>仅核验楼层策略</span>
    </div>
    <ol v-if="record.steps" aria-label="离线核验步骤" class="divide-y divide-nanhu-border/60">
      <li v-for="step in record.steps" :key="step.stage" :data-testid="`floor-step-${step.stage}`" :data-status="step.status"
        class="grid grid-cols-[1rem_auto_minmax(0,1fr)] items-start gap-x-2 py-1.5">
        <component :is="stepIcons[step.status]" class="mt-0.5 h-4 w-4" :class="stepColors[step.status]" aria-hidden="true" />
        <span class="font-medium" :class="stepColors[step.status]">{{ stageLabels[step.stage] }}<span class="sr-only"> · {{ stepLabels[step.status] }}</span></span>
        <span class="text-right text-xs leading-5 text-nanhu-ink-muted">{{ step.detail }}</span>
      </li>
    </ol>
    <p v-else class="text-xs text-nanhu-ink-muted">旧版策略核验，未记录设备应答步骤。</p>
    <p v-if="record.scenario === 'manual' || !record.steps" class="text-xs text-nanhu-ink-muted">人员权限 · {{ identity }}</p>
    <p class="flex items-center gap-1.5 text-xs text-nanhu-ink-muted">
      <ShieldCheck class="h-3.5 w-3.5 shrink-0" />离线模拟 · 本次未发送任何硬件控制指令
    </p>
  </div>
</template>
