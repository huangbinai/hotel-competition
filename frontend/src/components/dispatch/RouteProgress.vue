<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Check, Clock3 } from 'lucide-vue-next'
import type { DispatchControl } from '@/composables/useDispatchControl'
import { useBotState } from '@/composables/useBotState'
import LiftGuidanceDetails from './LiftGuidanceDetails.vue'

const props = defineProps<{ control: DispatchControl }>()
const { activeTask, taskElapsed, motionKnown } = useBotState()
// A WebSocket phase change invalidates the current safety read for a moment.
// Keep only the disclosure preference, never a copy of the previous prompt.
const promptOpen = ref(false)
watch([() => activeTask.value?.owner_id, () => activeTask.value?.lift_guidance?.destination], () => {
  promptOpen.value = false
})
const lift = computed(() => {
  const task = activeTask.value
  const guide = task?.lift_guidance
  if (!guide || task.kind !== 'nav' || task.custom_label || task.mode === 'tour' || task.dining_floor === 1 ||
      task.dining_id === 'lobby_bar' || guide.destination === 'lobby_bar' || task.phase === 'GUEST_RESUMING') return null
  if (props.control.returning) return guide.arrived && task.target_poi === 'welcome_origin' ? guide : null
  if (task.target_poi !== 'elevator' || guide.destination !== (task.dining_id || task.poi_id)) return null
  return guide
})
const elapsed = computed(() => {
  const seconds = taskElapsed.value
  if (seconds === null) return ''
  const parts = [Math.floor(seconds / 60) % 60, seconds % 60]
  if (seconds >= 3600) parts.unshift(Math.floor(seconds / 3600))
  return parts.map(n => String(n).padStart(2, '0')).join(':')
})
const stopNumber = computed(() => {
  const n = activeTask.value?.tour_index
  const count = activeTask.value?.total_stops
  if (!motionKnown.value || props.control.returning || !Number.isInteger(n) || n == null || !Number.isInteger(count)
      || count == null || n < 0 || n >= count) return ''
  return `第 ${n + 1}/${count} 站`
})
const stage = computed(() => {
  if (!motionKnown.value) return null
  const phase = props.control.navPhase
  if (phase === 'STARTING') return 0
  if (phase === 'NAVIGATING' || phase === 'RETURNING_ORIGIN') return 1
  if (['ARRIVED', 'SPEAKING_ARRIVAL', 'DWELLING', 'WAITING_CONVERSATION'].includes(phase)) return 2
  // A retained route may have stopped at any point. Never advance an inferred step while held.
  return null
})
const steps = computed(() => props.control.returning ? ['发起返航', '返航中', '迎宾原点'] : ['准备出发', '带路中', '到点指引'])
</script>

<template>
  <div v-if="lift && motionKnown" data-testid="task-progress">
    <LiftGuidanceDetails v-model:prompt-open="promptOpen" :guide="lift" :phase="control.navPhase"
      :returning="control.returning" :elapsed="elapsed" />
  </div>
  <div v-else-if="stage !== null || elapsed || stopNumber" data-testid="task-progress" class="mt-3 space-y-2 border-t border-current/10 pt-2.5">
    <div v-if="elapsed || stopNumber" class="flex flex-wrap justify-between gap-1 text-xs tabular-nums">
      <span v-if="elapsed" class="inline-flex items-center gap-1"><Clock3 class="h-3.5 w-3.5" />任务用时 {{ elapsed }}</span>
      <span v-if="stopNumber">{{ stopNumber }}</span>
    </div>
    <ol v-if="stage !== null" class="flex items-center justify-between gap-1 text-xs" aria-label="任务进度">
      <li v-for="(step, index) in steps" :key="step" :aria-current="index === stage ? 'step' : undefined"
        class="flex items-center gap-1" :class="[index === stage ? 'font-semibold' : '', index > stage ? 'text-[#59706b]' : '', index > 0 ? 'grow' : '']">
        <span v-if="index" class="mx-1 h-px grow bg-current opacity-30" />
        <span class="flex h-[17px] w-[17px] shrink-0 items-center justify-center rounded-full border border-current text-[10px]"
          :class="index <= stage ? 'border-transparent bg-nanhu-jade text-white' : ''">
          <Check v-if="index < stage" class="h-3 w-3" /><template v-else>{{ index + 1 }}</template>
        </span>
        {{ step }}
      </li>
    </ol>
  </div>
</template>
