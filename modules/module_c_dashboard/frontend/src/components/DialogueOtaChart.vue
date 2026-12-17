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
    { name: '中文 (ZH)', value: by.zh || 0, itemStyle: { color: '#16312a' } },
    { name: 'English (EN)', value: by.en || 0, itemStyle: { color: '#c49a52' } },
    { name: '日本語 (JA)', value: by.ja || 0, itemStyle: { color: '#3f6d5e' } },
    { name: '한국어 (KO)', value: by.ko || 0, itemStyle: { color: '#3b6978' } }
  ]
})

const resolutionRate = computed(() => {
  if (!props.stats.total_turns) return '0.0%'
  return `${((props.stats.resolved_turns / props.stats.total_turns) * 100).toFixed(1)}%`
})

function renderChart() {
  if (!chart) return
  chart.setOption({
    tooltip: {
      trigger: 'item',
      backgroundColor: '#16312a',
      borderColor: '#c49a52',
      textStyle: { color: '#fbf9f4', fontSize: 12 }
    },
    legend: {
      bottom: 0,
      textStyle: { color: '#556660', fontSize: 11 }
    },
    graphic: [
      {
        type: 'text',
        left: 'center',
        top: '36%',
        style: {
          text: String(props.stats.total_turns || 0),
          textAlign: 'center',
          fill: '#16312a',
          fontSize: 20,
          fontWeight: 'bold'
        }
      },
      {
        type: 'text',
        left: 'center',
        top: '49%',
        style: {
          text: '总轮次',
          textAlign: 'center',
          fill: '#7d8c86',
          fontSize: 11
        }
      }
    ],
    series: [
      {
        name: '语种交互',
        type: 'pie',
        radius: ['48%', '74%'],
        center: ['50%', '43%'],
        itemStyle: { borderColor: '#fbf9f4', borderWidth: 2 },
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
  <section class="nanhu-card p-4 sm:p-5">
    <div class="flex items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
          <Languages class="h-4 w-4" />
        </span>
        <h2 class="font-serif text-sm font-bold text-nanhu-jade sm:text-base">四语交互 &amp; OTA 评价统计</h2>
      </div>
      <span class="inline-flex items-center gap-1 rounded-full border border-nanhu-gold/30 bg-nanhu-gold-wash px-2.5 py-0.5 text-[11px] font-semibold text-nanhu-gold-dark">
        <Sparkles class="h-3 w-3" />
        OTA 触发 {{ props.stats.ota_triggered_count }} 次
      </span>
    </div>

    <div class="mt-3 grid grid-cols-1 gap-4 sm:grid-cols-12">
      <div class="sm:col-span-7">
        <div ref="chartEl" class="h-52 w-full" />
      </div>
      <div class="grid grid-cols-2 gap-2.5 sm:col-span-5 sm:grid-cols-1">
        <div class="rounded-xl border border-nanhu-border bg-white p-3">
          <p class="text-[11px] text-nanhu-ink-muted">总对话轮次</p>
          <p class="mt-1 text-xl font-bold tabular-nums text-nanhu-jade">{{ props.stats.total_turns }}</p>
        </div>
        <div class="rounded-xl border border-nanhu-celadon bg-nanhu-mist p-3">
          <p class="text-[11px] text-nanhu-jade-soft">一次解决率</p>
          <p class="mt-1 text-xl font-bold tabular-nums text-emerald-700">{{ resolutionRate }}</p>
        </div>
        <div class="rounded-xl border border-nanhu-gold/30 bg-nanhu-gold-wash/75 p-3">
          <p class="text-[11px] text-nanhu-gold-dark">OTA 亮码引流</p>
          <p class="mt-1 text-xl font-bold tabular-nums text-nanhu-gold-dark">{{ props.stats.ota_triggered_count }}</p>
        </div>
        <div class="rounded-xl border border-nanhu-cinnabar/20 bg-nanhu-cinnabar-wash/70 p-3">
          <p class="text-[11px] text-nanhu-cinnabar">转人工升级</p>
          <p class="mt-1 text-xl font-bold tabular-nums text-nanhu-cinnabar">{{ props.stats.escalated_count }}</p>
        </div>
      </div>
    </div>
  </section>
</template>
