<script setup lang="ts">
import { useDashboardChart } from '@/composables/useDashboardChart'

export interface SupplyLine {
  name: string
  color: string
  values: (number | null)[]
  style?: 'dashed' | 'dotted'
  shade?: boolean
  highlight?: number
}
const props = defineProps<{
  labels: string[]
  lines: SupplyLine[]
  description: string
  unit: string
  notes?: string[]
}>()
const chart = useDashboardChart(() => {
  // Capture all reactive inputs so a change of item also updates the tooltip.
  const { labels, lines, unit, notes } = props
  return {
    animation: false,
    grid: { left: 9, right: 17, top: 14, bottom: 8, containLabel: true },
    tooltip: {
      trigger: 'axis', renderMode: 'richText', confine: true, backgroundColor: '#fff', borderColor: '#d9e3e0',
      textStyle: { color: '#254441', fontSize: 12 }, axisPointer: { lineStyle: { color: '#9aafac' } },
      formatter: (points: { dataIndex: number }[]) => {
        const index = points[0]?.dataIndex
        if (index === undefined) return ''
        const rows = lines.map(line => `${line.name}    ${line.values[index] ?? '—'} ${unit}`)
        return [labels[index], ...rows, notes?.[index]].filter(Boolean).join('\n')
      }
    },
    xAxis: {
      type: 'category', data: labels, boundaryGap: labels.length > 1 ? false : true,
      axisTick: { show: false }, axisLine: { show: false },
      axisLabel: { margin: 11, color: '#596f71', hideOverlap: true, showMinLabel: true, showMaxLabel: true, fontSize: 11 }
    },
    yAxis: {
      type: 'value', splitNumber: 4, minInterval: 1, scale: true,
      axisLabel: { color: '#596f71', fontSize: 11, margin: 10 },
      splitLine: { lineStyle: { color: '#e5eceb', type: 'dashed' } }
    },
    series: lines.map(line => ({
      type: 'line', name: line.name, connectNulls: false,
      data: line.values.map((value, index) => index !== line.highlight ? value : {
        value, symbolSize: 10,
        itemStyle: { color: '#b1402d' },
        label: {
          show: true, position: index === labels.length - 1 ? 'insideBottomRight' : 'top',
          formatter: `最低 ${value}`, color: '#993d2a', backgroundColor: '#fff0ea',
          padding: [4, 6], borderRadius: 4, fontSize: 11, fontWeight: 600
        }
      }),
      symbol: line.style === 'dashed' && line.name.includes('安全库存') ? 'none' : 'circle',
      showSymbol: labels.length <= 45,
      showAllSymbol: true, symbolSize: labels.length > 14 ? 5 : 8,
      itemStyle: { color: line.color, borderWidth: 1.5, borderColor: '#fff' },
      lineStyle: { color: line.color, width: labels.length > 45 ? 1.5 : line.style ? 1.8 : 2.6, type: line.style ?? 'solid' },
      areaStyle: line.shade ? {
        origin: 'start', color: { type: 'linear', x: 0, y: 0, x2: 0, y2: 1, colorStops: [
          { offset: 0, color: '#0d8f802f' }, { offset: 1, color: '#0d8f8002' }
        ] }
      } : undefined
    }))
  }
})
</script>

<template>
  <figure class="supply-plot">
    <figcaption class="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-nanhu-ink-muted">
      <span v-for="line in lines" :key="line.name" class="inline-flex items-center gap-1.5">
        <i :style="{ borderColor: line.color, borderTopStyle: line.style || 'solid' }" aria-hidden="true" />{{ line.name }}
      </span>
      <span class="ml-auto">单位 · {{ unit }}</span>
    </figcaption>
    <div ref="chart" role="img" :aria-label="description" class="supply-canvas" />
  </figure>
</template>

<style scoped>
.supply-plot { min-width:0; }
figcaption i { width:18px; border-top-width:2.5px; }
.supply-canvas { width:100%; height:188px; margin-top:5px; }
@media (max-width:640px) { .supply-canvas { height:168px; } }
</style>
