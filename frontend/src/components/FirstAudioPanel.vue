<script setup lang="ts">
import { ChevronDown, Mic } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import type { FirstAudioGroup, FirstAudioStats } from '@/services/api'

const props = defineProps<{ stats?: FirstAudioStats }>()
const detailsOpen = ref(false)

const languages = [
  ['zh', '中文'],
  ['en', '英语'],
  ['ja', '日语'],
  ['ko', '韩语']
] as const

function within2sPct(group?: FirstAudioGroup | null): number | null {
  if (!group || !group.samples) return null
  if (typeof group.within_2s_pct === 'number' && Number.isFinite(group.within_2s_pct)) {
    return group.within_2s_pct
  }
  if (typeof group.under_2s_rate === 'number' && Number.isFinite(group.under_2s_rate)) {
    return group.under_2s_rate <= 1 ? group.under_2s_rate * 100 : group.under_2s_rate
  }
  return null
}

function meanMs(group?: FirstAudioGroup | null): number | null {
  if (!group) return null
  const val = group.mean_ms ?? group.avg_ms
  return typeof val === 'number' && Number.isFinite(val) ? val : null
}

function formatNum(value: number | null | undefined, unit: string, digits = 1): string {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
    ? `${value.toFixed(digits)}${unit}`
    : '—'
}

const rows = computed(() => {
  const stats = props.stats
  if (!stats?.overall) return []
  const list: Array<{ label: string; group: FirstAudioGroup }> = [{ label: '总计', group: stats.overall }]
  for (const [code, label] of languages) {
    const g = stats.by_lang?.[code]
    if (g) list.push({ label, group: g })
  }
  return list
})

const langCards = computed(() => {
  const stats = props.stats
  if (!stats?.by_lang) return []
  return languages
    .filter(([code]) => Boolean(stats.by_lang[code]))
    .map(([code, label]) => ({ code, label, group: stats.by_lang[code] }))
})
</script>

<template>
  <section class="nanhu-card min-w-0 px-4 py-3 sm:px-5" aria-label="四语语音首响达标表现">
    <div class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
      <div class="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div class="flex items-center gap-2">
          <span class="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
            <Mic class="h-3.5 w-3.5" />
          </span>
          <h2 class="text-sm font-semibold text-nanhu-ink">四语语音首响达标</h2>
        </div>

        <template v-if="stats?.overall && stats.overall.turns > 0">
          <div class="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs tabular-nums">
            <span class="inline-flex items-center gap-1.5 rounded-full border border-nanhu-jade/25 bg-nanhu-mist/70 px-2.5 py-0.5 font-semibold text-nanhu-jade">
              ≤2s 达标 {{ formatNum(within2sPct(stats.overall), '%', 1) }}
              <span class="font-normal text-[#3f645e]">({{ stats.overall.under_2s_count }}/{{ stats.overall.samples }})</span>
            </span>
            <span class="text-nanhu-ink-muted">
              平均首响 <strong class="font-semibold text-nanhu-ink">{{ formatNum(meanMs(stats.overall), ' ms', 0) }}</strong>
            </span>
            <span class="text-nanhu-ink-muted">
              P95 <strong class="font-semibold text-nanhu-ink">{{ formatNum(stats.overall.p95_ms, ' ms', 0) }}</strong>
            </span>
            <span class="hidden items-center gap-2 text-nanhu-ink-muted xl:inline-flex">
              <span
                v-for="item in langCards"
                :key="item.code"
                class="rounded-md bg-nanhu-paper px-1.5 py-0.5 text-[11px]"
              >
                {{ item.label }} {{ item.group.samples }}轮
              </span>
            </span>
          </div>
        </template>

        <span v-else class="text-xs text-nanhu-ink-muted">暂无四语接待首响记录</span>
      </div>

      <button
        v-if="stats?.overall && stats.overall.turns > 0"
        type="button"
        :aria-expanded="detailsOpen"
        class="inline-flex shrink-0 items-center gap-1 rounded-lg border border-nanhu-border bg-white px-2.5 py-1 text-xs font-medium text-nanhu-jade transition hover:border-nanhu-jade/40 hover:bg-nanhu-mist/60"
        @click="detailsOpen = !detailsOpen"
      >
        <span>{{ detailsOpen ? '收起四语明细' : '四语明细' }}</span>
        <ChevronDown class="h-3.5 w-3.5 transition-transform" :class="detailsOpen ? 'rotate-180' : ''" />
      </button>
    </div>

    <div v-if="detailsOpen && rows.length" class="mt-3 overflow-x-auto rounded-xl border border-nanhu-border">
      <table class="w-full whitespace-nowrap text-right text-xs tabular-nums">
        <caption class="sr-only">四语语音首响达标明细</caption>
        <thead class="bg-[#f4f7f6] text-[11px] text-nanhu-ink-muted">
          <tr>
            <th scope="col" class="text-left">语种</th>
            <th scope="col">接待轮次</th>
            <th scope="col">平均首响</th>
            <th scope="col">P95 耗时</th>
            <th scope="col">≤ 2 秒轮次</th>
            <th scope="col">≤ 2 秒达标率</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-nanhu-border bg-white">
          <tr
            v-for="{ label, group } in rows"
            :key="label"
            class="transition-colors hover:bg-[#f8faf9] first:bg-nanhu-mist/60 first:font-semibold first:text-nanhu-jade"
          >
            <th scope="row" class="text-left">{{ label }}</th>
            <td>{{ group.samples }} 轮</td>
            <td>{{ formatNum(meanMs(group), ' ms', 0) }}</td>
            <td>{{ formatNum(group.p95_ms, ' ms', 0) }}</td>
            <td>{{ group.under_2s_count }} 轮</td>
            <td>{{ formatNum(within2sPct(group), '%', 1) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<style scoped>
th,
td {
  @apply px-3 py-2;
}
th {
  @apply font-medium;
}
</style>
