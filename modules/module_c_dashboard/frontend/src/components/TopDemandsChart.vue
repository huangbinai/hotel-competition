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
      axisPointer: { type: 'shadow' },
      backgroundColor: '#16312a',
      borderColor: '#c49a52',
      textStyle: { color: '#fbf9f4', fontSize: 12 }
    },
    grid: {
      left: 10,
      right: 22,
      top: 12,
      bottom: 8,
      containLabel: true
    },
    xAxis: {
      type: 'value',
      minInterval: 1,
      splitLine: { lineStyle: { color: '#eae3d5' } },
      axisLabel: { color: '#7d8c86', fontSize: 11 }
    },
    yAxis: {
      type: 'category',
      data: list.map((item) => item.category),
      axisLine: { lineStyle: { color: '#e4ddd0' } },
      axisLabel: { color: '#1b2622', fontSize: 12 }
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
            { offset: 0, color: '#16312a' },
            { offset: 0.55, color: '#3f6d5e' },
            { offset: 1, color: '#c49a52' }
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
  <section class="nanhu-card p-4 sm:p-5">
    <div class="flex items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
          <BarChart3 class="h-4 w-4" />
        </span>
        <h2 class="font-serif text-sm font-bold text-nanhu-jade sm:text-base">TOP 宾客需求分布</h2>
      </div>
      <span class="rounded-full border border-nanhu-border bg-white px-2.5 py-0.5 text-[11px] font-medium text-nanhu-ink-muted">
        四语礼宾语义聚合
      </span>
    </div>

    <div
      v-if="props.items.length === 0"
      class="mt-3 flex h-60 flex-col items-center justify-center rounded-xl border border-dashed border-nanhu-border bg-white/50 text-xs text-nanhu-ink-subtle"
    >
      <p>暂无对话需求数据</p>
      <p class="mt-1">等待大堂宾客语音交互或导览上报</p>
    </div>
    <div v-show="props.items.length > 0" ref="chartEl" class="mt-3 h-60 w-full" />
  </section>
</template>
