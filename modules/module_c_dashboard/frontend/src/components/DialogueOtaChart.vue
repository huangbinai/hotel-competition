<script setup lang="ts">
import { MessagesSquare } from 'lucide-vue-next'
import { computed } from 'vue'
import { useDashboardChart } from '@/composables/useDashboardChart'
import type { DialogueStats } from '@/types/api'

const props = defineProps<{ stats?: DialogueStats }>()
const languages = [
  { code: 'zh', name: '中文', color: '#17675b' },
  { code: 'en', name: '英语', color: '#d7a653' },
  { code: 'ja', name: '日语', color: '#82b8a9' },
  { code: 'ko', name: '韩语', color: '#6b83a5' }
]
const breakdown = computed(() => languages.map(lang => ({
  ...lang, value: props.stats?.by_lang[lang.code] ?? 0
})))
const total = computed(() => props.stats?.total_turns ?? 0)
const chartEl = useDashboardChart(() => ({
  animation: false,
  tooltip: { trigger: 'item', renderMode: 'richText', formatter: '{b}  {c} 轮 ({d}%)' },
  series: [{
    type: 'pie', radius: ['67%', '94%'], stillShowZeroSum: false,
    label: { show: false }, emphasis: { scaleSize: 3 },
    itemStyle: { borderColor: '#fff', borderWidth: 2, borderRadius: 3 },
    data: breakdown.value.map(({ name, value, color }) => ({ name, value, itemStyle: { color } }))
  }]
}))
</script>

<template>
  <section class="nanhu-card flex flex-col p-4 sm:p-6">
    <h2 class="panel-heading">多语种对话与评价</h2>
    <div v-if="total" class="my-3 grid flex-1 grid-cols-[42%_1fr] items-center gap-3 sm:gap-8">
      <div class="relative mx-auto aspect-square w-full max-w-[166px]">
        <div ref="chartEl" aria-hidden="true" class="absolute inset-0" />
        <div class="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
          <strong class="max-w-[64%] break-all text-center text-lg font-semibold leading-tight tabular-nums sm:text-2xl">{{ total }}</strong>
          <span class="mt-0.5 text-xs text-nanhu-ink-muted">总轮次</span>
        </div>
      </div>
      <ul class="space-y-3 text-xs tabular-nums sm:pr-4 sm:text-sm">
        <li v-for="lang in breakdown" :key="lang.code" class="grid grid-cols-[auto_1fr_3rem] items-center gap-1 sm:gap-3">
          <span class="inline-flex items-center gap-1.5 sm:gap-2.5">
            <span class="h-2.5 w-2.5 rounded-[3px]" :style="{ backgroundColor: lang.color }" />{{ lang.name }}
          </span>
          <strong class="text-right font-semibold">{{ lang.value }} 轮</strong>
          <span class="text-right text-nanhu-ink-muted">{{ ((lang.value / total) * 100).toFixed(1) }}%</span>
        </li>
      </ul>
    </div>
    <div v-else class="chart-empty"><MessagesSquare class="h-7 w-7 text-nanhu-jade-soft" />暂无对话记录</div>
    <dl class="grid grid-cols-3 border-t border-nanhu-border pt-3 text-center text-xs text-nanhu-ink-muted sm:text-[13px]">
      <div>
        <dt>有效回复率</dt>
        <dd>{{ stats && total ? `${((stats.resolved_turns / total) * 100).toFixed(1)}%` : '—' }}</dd>
      </div>
      <div><dt>OTA 评价引导</dt><dd>{{ stats?.ota_triggered_count ?? '—' }} <span>次</span></dd></div>
      <div><dt>转人工</dt><dd>{{ stats?.escalated_count ?? '—' }} <span>次</span></dd></div>
    </dl>
    <p class="mt-2 text-center text-xs text-nanhu-ink-muted">有效回复指成功输出正文，答案正确率需人工核验。</p>
  </section>
</template>

<style scoped>
dd { @apply mt-1 text-lg font-semibold leading-tight tabular-nums text-nanhu-ink sm:text-xl; }
dd span { @apply text-xs font-normal text-nanhu-ink-muted; }
</style>
