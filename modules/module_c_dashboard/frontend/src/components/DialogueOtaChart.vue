<script setup lang="ts">
import * as echarts from 'echarts'
import { Languages, Sparkles } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { DialogueStats } from '@/types/api'

const props = defineProps<{
  stats: DialogueStats
}>()

const chartEl = ref<HTMLDivElement | null>(null)
let chart: echarts.ECharts | null = null
let resizeObserver: ResizeObserver | null = null

const langSeries = computed(() => {
  const by = props.stats.by_lang || {}
  return [
    { name: '中文 (ZH)', value: by.zh || 0, itemStyle: { color: '#0f172a' } },
    { name: 'English (EN)', value: by.en || 0, itemStyle: { color: '#c89d54' } },
    { name: '日本語 (JA)', value: by.ja || 0, itemStyle: { color: '#0284c7' } },
    { name: '한국어 (KO)', value: by.ko || 0, itemStyle: { color: '#059669' } }
  ]
})

const resolutionRate = computed(() => {
  if (!props.stats.total_turns) return '0.0%'
  return `${((props.stats.resolved_turns / props.stats.total_turns) * 100).toFixed(1)}%`
})

function renderChart() {
  if (!chart) return
  chart.setOption({
    tooltip: { trigger: 'item' },
    legend: {
      bottom: 0,
      textStyle: { color: '#475569', fontSize: 11 }
    },
    series: [
      {
        name: '语种交互',
        type: 'pie',
        radius: ['46%', '72%'],
        center: ['50%', '43%'],
        label: { show: false },
        data: langSeries.value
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

watch(() => props.stats, renderChart, { deep: true })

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
        <Languages class="h-4 w-4 text-brand-gold-dark" />
        <h2 class="text-sm font-semibold text-slate-900 sm:text-base">四语交互 &amp; OTA 评价统计</h2>
      </div>
      <span class="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2.5 py-0.5 text-[11px] font-medium text-amber-700">
        <Sparkles class="h-3 w-3" />
        OTA 触发 {{ props.stats.ota_triggered_count }} 次
      </span>
    </div>

    <div class="mt-3 grid grid-cols-1 gap-4 sm:grid-cols-12">
      <div class="sm:col-span-7">
        <div ref="chartEl" class="h-52 w-full" />
      </div>
      <div class="grid grid-cols-2 gap-2.5 sm:col-span-5 sm:grid-cols-1">
        <div class="rounded-xl bg-slate-50 p-3">
          <p class="text-[11px] text-slate-500">总对话轮次</p>
          <p class="mt-1 text-xl font-bold tabular-nums text-slate-900">{{ props.stats.total_turns }}</p>
        </div>
        <div class="rounded-xl bg-slate-50 p-3">
          <p class="text-[11px] text-slate-500">一次解决率</p>
          <p class="mt-1 text-xl font-bold tabular-nums text-emerald-600">{{ resolutionRate }}</p>
        </div>
        <div class="rounded-xl bg-amber-50/70 p-3">
          <p class="text-[11px] text-amber-800">OTA 亮码引流</p>
          <p class="mt-1 text-xl font-bold tabular-nums text-amber-700">{{ props.stats.ota_triggered_count }}</p>
        </div>
        <div class="rounded-xl bg-rose-50/70 p-3">
          <p class="text-[11px] text-rose-800">转人工升级</p>
          <p class="mt-1 text-xl font-bold tabular-nums text-rose-700">{{ props.stats.escalated_count }}</p>
        </div>
      </div>
    </div>
  </section>
</template>
