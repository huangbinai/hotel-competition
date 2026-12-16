<script setup lang="ts">
import * as echarts from 'echarts'
import { BarChart3 } from 'lucide-vue-next'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { TopDemandItem } from '@/types/api'

const props = defineProps<{
  items: TopDemandItem[]
}>()

const chartEl = ref<HTMLDivElement | null>(null)
let chart: echarts.ECharts | null = null
let resizeObserver: ResizeObserver | null = null

function renderChart() {
  if (!chart) return
  const list = props.items.length > 0 ? [...props.items].reverse() : []
  chart.setOption({
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' }
    },
    grid: {
      left: 10,
      right: 20,
      top: 10,
      bottom: 10,
      containLabel: true
    },
    xAxis: {
      type: 'value',
      minInterval: 1,
      splitLine: { lineStyle: { color: '#f1f5f9' } },
      axisLabel: { color: '#64748b', fontSize: 11 }
    },
    yAxis: {
      type: 'category',
      data: list.map((item) => item.category),
      axisLine: { lineStyle: { color: '#e2e8f0' } },
      axisLabel: { color: '#334155', fontSize: 12 }
    },
    series: [
      {
        name: '咨询次数',
        type: 'bar',
        barWidth: 16,
        data: list.map((item) => item.count),
        itemStyle: {
          borderRadius: [0, 6, 6, 0],
          color: new echarts.graphic.LinearGradient(0, 0, 1, 0, [
            { offset: 0, color: '#1e293b' },
            { offset: 1, color: '#c89d54' }
          ])
        }
      }
    ]
  })
}

onMounted(() => {
  if (!chartEl.value) return
  chart = echarts.init(chartEl.value)
  renderChart()
  resizeObserver = new ResizeObserver(() => chart?.resize())
  resizeObserver.observe(chartEl.value)
})

watch(() => props.items, renderChart, { deep: true })

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  chart?.dispose()
  chart = null
})
</script>

<template>
  <section class="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5">
    <div class="flex items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <BarChart3 class="h-4 w-4 text-brand-gold-dark" />
        <h2 class="text-sm font-semibold text-slate-900 sm:text-base">TOP 宾客需求分布</h2>
      </div>
      <span class="text-xs text-slate-400">Module D 语义聚合</span>
    </div>

    <div v-if="props.items.length === 0" class="flex h-60 items-center justify-center text-xs text-slate-400">
      暂无对话需求数据，等待宾客交互上报
    </div>
    <div v-show="props.items.length > 0" ref="chartEl" class="mt-3 h-60 w-full" />
  </section>
</template>
