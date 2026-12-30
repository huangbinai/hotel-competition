<script setup lang="ts">
import { computed, inject, nextTick, ref, watch } from 'vue'
import { routeLocationKey, routerKey } from 'vue-router'
import { api, formatApiError, type PmsOverview } from '@/services/api'
import InventoryPanel from './InventoryPanel.vue'

const props = defineProps<{
  view: PmsOverview; disabled: boolean; horizonDays?: number; initialItem?: string; initialAnalysis?: string
}>()
const emit = defineEmits<{ changed: []; horizonChange: [days: number]; openTasks: [item: string, id: number] }>()
const route = inject(routeLocationKey, null)
const router = inject(routerKey, null)
const panel = ref<InstanceType<typeof InventoryPanel>>()
const requested = ref(false)
const simulated = computed(() => !!props.view.simulation_supported && requested.value)
const sample = ref<PmsOverview>()
const active = computed(() => simulated.value ? sample.value : props.view)
const item = ref(props.initialItem)
const analysis = ref(props.initialAnalysis)
const horizon = ref(3)
const initialDays = computed(() => {
  const n = Number(route?.query.days)
  return [7, 14, 30, 90].includes(n) ? n : 30
})
const loading = ref(false)
const error = ref('')
const retry = ref(0)

watch(() => [route?.query.simulation, props.initialItem, props.initialAnalysis, route?.query.horizon] as const,
  ([source, selected, mode, days]) => {
    requested.value = source === '1'
    item.value = selected
    analysis.value = mode ?? (requested.value ? 'history' : undefined)
    horizon.value = [3, 5, 7].includes(Number(days)) ? Number(days) : 3
  }, { immediate: true })

watch([simulated, horizon, () => props.view, retry], async ([enabled, days], _, cleanup) => {
  let current = true
  cleanup(() => { current = false })
  error.value = ''
  loading.value = enabled
  if (!enabled) {
    sample.value = undefined
    return
  }
  try {
    const data = await api.getSupplySimulation(days)
    if (!current) return
    if (!data.simulation || data.horizon_days !== days || data.business_date !== props.view.business_date) {
      throw new Error('模拟日期或周期已变化，请刷新后重试')
    }
    sample.value = data
  } catch (err) {
    if (current) error.value = formatApiError(err)
  } finally { if (current) loading.value = false }
}, { immediate: true })

async function switchSource(simulation: boolean, selected?: string, mode?: string) {
  if (simulation && !props.view.simulation_supported) return
  const target = mode ?? (simulation ? 'history' : undefined)
  const days = simulation ? horizon.value : props.horizonDays
  if (router) {
    await router.replace({ query: { tab: 'forecast', simulation: simulation ? '1' : undefined,
      item: selected, analysis: target, horizon: days } })
  } else {
    item.value = selected
    analysis.value = target
    requested.value = simulation
  }
}
function changeHorizon(days: number) {
  if (simulated.value) horizon.value = days
  else emit('horizonChange', days)
}
async function receive(key: string) {
  if (simulated.value) await switchSource(false, key)
  await nextTick()
  if (!simulated.value) panel.value?.receive(key)
}
defineExpose({ receive })
</script>

<template>
  <div v-if="simulated && error" role="alert" class="chart-empty flex-wrap gap-3">
    每日模拟暂时不可用。{{ error }}
    <button class="action" @click="retry++; emit('changed')">重试</button>
    <button class="action" @click="switchSource(false)">返回当前账本</button>
  </div>
  <InventoryPanel v-else-if="active" ref="panel" :key="active.source_revision"
    :view="active" :disabled="disabled || loading" :horizon-days="active.horizon_days ?? horizonDays"
    :initial-item="item" :initial-analysis="analysis" :initial-days="initialDays" @change-source="switchSource"
    @changed="emit('changed')" @horizon-change="changeHorizon" @open-tasks="(label, id) => emit('openTasks', label, id)" />
  <div v-else role="status" class="chart-empty">正在准备每日模拟数据…</div>
</template>
