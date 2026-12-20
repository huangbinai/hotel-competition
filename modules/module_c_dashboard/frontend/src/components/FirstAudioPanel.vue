<script setup lang="ts">
import { computed } from 'vue'
import type { FirstAudioStats } from '@/types/api'

const props = defineProps<{ stats?: FirstAudioStats }>()
const languages = [['zh', '中文'], ['en', '英语'], ['ja', '日语'], ['ko', '韩语']] as const
const rows = computed(() => {
  const stats = props.stats
  if (!stats?.overall || languages.some(([code]) => !stats.by_lang?.[code])) return []
  return [
    { label: '总计', group: stats.overall },
    ...languages.map(([code, label]) => ({ label, group: stats.by_lang[code] }))
  ]
})

function format(value: number | null, unit: string) {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
    ? `${value.toFixed(2)}${unit}` : '—'
}
</script>

<template>
  <section class="nanhu-card min-w-0 px-4 py-4 sm:px-6" aria-label="唤醒词到首音">
    <div class="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
      <h2 class="panel-heading">唤醒词到首音</h2>
      <span class="text-xs text-nanhu-ink-muted">D 累计上报 · 可能含演练数据 · 未经现场声学核验</span>
    </div>
    <p v-if="!stats?.overall || !rows.length" class="mt-3 text-sm text-nanhu-ink-muted">唤醒首音明细暂不可用</p>
    <p v-else-if="!stats.overall.turns" class="mt-3 text-sm text-nanhu-ink-muted">暂无唤醒词上报</p>
    <template v-else>
      <p v-if="!stats.overall.samples" class="mt-3 text-sm text-amber-800">
        已上报 {{ stats.overall.turns }} 轮唤醒，暂无有效首音样本
      </p>
      <div class="mt-3 overflow-x-auto">
        <table class="w-full whitespace-nowrap text-right text-[13px] tabular-nums">
          <caption class="sr-only">按语言统计唤醒首音，分别以有效样本和全部唤醒轮次计算两秒内占比</caption>
          <thead class="text-xs text-nanhu-ink-muted">
            <tr>
              <th scope="col" class="text-left">语言</th>
              <th scope="col">有效 / 唤醒</th>
              <th scope="col">缺测或无效</th>
              <th scope="col">覆盖率</th>
              <th scope="col">均值</th>
              <th scope="col">P95</th>
              <th scope="col">≤ 2 秒</th>
              <th scope="col">占有效样本</th>
              <th scope="col">占全部唤醒</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-nanhu-border">
            <tr v-for="{ label, group } in rows" :key="label" class="first:bg-nanhu-mist first:font-semibold first:text-nanhu-jade">
              <th scope="row" class="text-left">{{ label }}</th>
              <td>{{ group.samples }} / {{ group.turns }}</td>
              <td>{{ group.missing_or_invalid }}</td>
              <td>{{ format(group.coverage_pct, '%') }}</td>
              <td>{{ format(group.mean_ms, ' ms') }}</td>
              <td>{{ format(group.p95_ms, ' ms') }}</td>
              <td>{{ group.within_2s }} 轮</td>
              <td>{{ format(group.within_2s_pct, '%') }}</td>
              <td>{{ format(group.within_2s_all_turns_pct, '%') }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </section>
</template>

<style scoped>
th, td { @apply px-2 py-2; }
th { @apply font-medium; }
</style>
