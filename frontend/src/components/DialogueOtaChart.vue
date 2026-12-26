<script setup lang="ts">
import { MessagesSquare } from 'lucide-vue-next'
import { computed } from 'vue'
import { useDashboardChart } from '@/composables/useDashboardChart'
import { toPct } from '@/data/hotelCatalog'
import type { DialogueStats } from '@/services/api'

const props = defineProps<{ stats?: DialogueStats }>()

const languages = [
  { code: 'zh', name: '中文', color: '#17675b' },
  { code: 'en', name: '英语', color: '#d7a653' },
  { code: 'ja', name: '日语', color: '#82b8a9' },
  { code: 'ko', name: '韩语', color: '#6b83a5' }
]

const breakdown = computed(() =>
  languages.map((lang) => ({
    ...lang,
    value: props.stats?.by_lang?.[lang.code] ?? 0
  }))
)

const total = computed(() => props.stats?.total_turns ?? 0)

const resolvedRate = computed(() => {
  if (!props.stats || !total.value) return '—'
  return `${((props.stats.resolved_turns / total.value) * 100).toFixed(1)}%`
})

const otaRate = computed(() => {
  if (!props.stats || !total.value) return '—'
  return `${toPct(props.stats.ota_conversion_rate, 1)}%`
})

const chartEl = useDashboardChart(() => ({
  animation: false,
  tooltip: { trigger: 'item', renderMode: 'richText', formatter: '{b}  {c} 轮 ({d}%)' },
  series: [
    {
      type: 'pie',
      radius: ['67%', '94%'],
      stillShowZeroSum: false,
      label: { show: false },
      emphasis: { scaleSize: 3 },
      itemStyle: { borderColor: '#fff', borderWidth: 2, borderRadius: 3 },
      data: breakdown.value.map(({ name, value, color }) => ({ name, value, itemStyle: { color } }))
    }
  ]
}))
</script>

<template>
  <section class="nanhu-card flex flex-col p-4 sm:p-5">
    <div class="flex items-center justify-between gap-2">
      <h2 class="panel-heading">四语接待分布与评价转化</h2>
      <span class="text-xs text-nanhu-ink-muted">中 · 英 · 日 · 韩</span>
    </div>

    <div v-if="total" class="my-2 grid flex-1 grid-cols-[40%_1fr] items-center gap-3 sm:gap-6">
      <div class="relative mx-auto aspect-square w-full max-w-[144px]">
        <div ref="chartEl" aria-hidden="true" class="absolute inset-0" />
        <div class="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
          <strong class="max-w-[64%] break-all text-center text-lg font-semibold leading-tight tabular-nums sm:text-xl">
            {{ total }}
          </strong>
          <span class="mt-0.5 text-[11px] text-nanhu-ink-muted">总轮次</span>
        </div>
      </div>

      <ul class="space-y-2 text-xs tabular-nums sm:pr-2 sm:text-[13px]">
        <li v-for="lang in breakdown" :key="lang.code" class="grid grid-cols-[auto_1fr_3.25rem] items-center gap-1 sm:gap-2.5">
          <span class="inline-flex items-center gap-1.5 sm:gap-2">
            <span class="h-2.5 w-2.5 rounded-[3px]" :style="{ backgroundColor: lang.color }" />
            {{ lang.name }}
          </span>
          <strong class="text-right font-semibold">{{ lang.value }} 轮</strong>
          <span class="text-right text-nanhu-ink-muted">{{ ((lang.value / total) * 100).toFixed(1) }}%</span>
        </li>
      </ul>
    </div>
    <div v-else class="chart-empty">
      <MessagesSquare class="h-7 w-7 text-nanhu-jade-soft" />
      暂无宾客对话记录
    </div>

    <dl class="grid grid-cols-3 border-t border-nanhu-border pt-2.5 text-center text-xs text-nanhu-ink-muted">
      <div>
        <dt>有效回复率</dt>
        <dd>{{ resolvedRate }}</dd>
      </div>
      <div>
        <dt>评价引导 / 转化</dt>
        <dd>
          {{ stats?.ota_triggered_count ?? '—' }}
          <span>次 · {{ otaRate }}</span>
        </dd>
      </div>
      <div>
        <dt>前台人工接手</dt>
        <dd>{{ stats?.escalated_count ?? '—' }} <span>次</span></dd>
      </div>
    </dl>
  </section>
</template>

<style scoped>
dd {
  @apply mt-0.5 text-base font-semibold leading-tight tabular-nums text-nanhu-ink sm:text-lg;
}
dd span {
  @apply text-xs font-normal text-nanhu-ink-muted;
}
</style>
