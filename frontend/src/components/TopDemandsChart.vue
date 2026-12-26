<script setup lang="ts">
import { ChartNoAxesColumn } from 'lucide-vue-next'
import { useDashboardChart } from '@/composables/useDashboardChart'
import type { TopDemandItem } from '@/services/api'

const props = defineProps<{ items: TopDemandItem[] }>()

const chartEl = useDashboardChart(() => ({
  animation: false,
  tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, renderMode: 'richText' },
  grid: { top: 4, bottom: 4, left: 6, right: 44, containLabel: true },
  xAxis: { type: 'value', show: false, max: 'dataMax' },
  yAxis: {
    type: 'category',
    inverse: true,
    data: props.items.map((item) => item.category),
    axisTick: { show: false },
    axisLine: { show: false },
    axisLabel: { color: '#405b54', fontSize: 13, interval: 0, margin: 12 }
  },
  series: [
    {
      name: '咨询次数',
      type: 'bar',
      barMaxWidth: 12,
      showBackground: true,
      backgroundStyle: { color: '#f0f4f2', borderRadius: 3 },
      label: { show: true, position: 'right', distance: 8, color: '#25453c', fontSize: 13 },
      itemStyle: { borderRadius: 3 },
      data: props.items.map((item, index) => ({
        value: item.count,
        itemStyle: { color: index === 0 ? '#17675b' : '#73a99a' }
      }))
    }
  ]
}))
</script>

<template>
  <section class="nanhu-card flex flex-col p-4 sm:p-5">
    <div class="flex items-center justify-between gap-2">
      <h2 class="panel-heading">宾客高频咨询需求排行</h2>
      <span class="text-xs text-nanhu-ink-muted">累计咨询次数</span>
    </div>
    <div
      v-if="items.length"
      ref="chartEl"
      class="mt-2 min-h-[190px] w-full flex-1"
      role="img"
      :aria-label="items.map((item) => `${item.category} ${item.count} 次`).join('，')"
    />
    <div v-else class="chart-empty">
      <ChartNoAxesColumn class="h-7 w-7 text-nanhu-jade-soft" />
      暂无宾客咨询记录
    </div>
  </section>
</template>
