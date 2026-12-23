<script setup lang="ts">
import { ChevronDown, Mic } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import type { FirstAudioStats } from '@/types/api'

const props = defineProps<{ stats?: FirstAudioStats; asrTurns?: Record<string, number> }>()
const detailsOpen = ref(false)
const languages = [
  ['zh', '中文'],
  ['en', '英语'],
  ['ja', '日语'],
  ['ko', '韩语']
] as const

const rows = computed(() => {
  const stats = props.stats
  if (!stats?.overall || languages.some(([code]) => !stats.by_lang?.[code])) return []
  return [
    { label: '总计', group: stats.overall },
    ...languages.map(([code, label]) => ({ label, group: stats.by_lang[code] }))
  ]
})

const langCards = computed(() => {
  const stats = props.stats
  if (!stats?.by_lang) return []
  return languages.map(([code, label]) => ({ code, label, group: stats.by_lang[code] }))
})

function format(value: number | null, unit: string) {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
    ? `${value.toFixed(2)}${unit}`
    : '—'
}
</script>

<template>
  <section class="nanhu-card min-w-0 px-5 py-4 sm:px-6 sm:py-5" aria-label="四语语音响应">
    <div class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
      <div class="flex flex-wrap items-center gap-2.5">
        <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
          <Mic class="h-4 w-4" />
        </span>
        <h2 class="panel-heading">四语语音响应</h2>
        <span class="text-xs text-nanhu-ink-muted">累计上报统计 · 含演练记录 · 未经现场声学核验</span>
      </div>

      <button
        v-if="stats?.overall && rows.length && stats.overall.turns > 0"
        type="button"
        :aria-expanded="detailsOpen"
        class="inline-flex items-center gap-1 rounded-lg border border-nanhu-border bg-white px-3 py-1.5 text-xs font-medium text-nanhu-jade transition hover:border-nanhu-jade/40 hover:bg-nanhu-mist/60"
        @click="detailsOpen = !detailsOpen"
      >
        <span>{{ detailsOpen ? '收起四语明细' : '展开四语完整明细' }}</span>
        <ChevronDown class="h-3.5 w-3.5 transition-transform" :class="detailsOpen ? 'rotate-180' : ''" />
      </button>
    </div>

    <p v-if="asrTurns" class="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-nanhu-ink-muted">
      <strong>灵心 ASR 对话 {{ Object.values(asrTurns).reduce((a, b) => a + b, 0) }} 轮</strong>
      <span v-for="[code, label] in languages" :key="code">{{ label }} {{ asrTurns[code] ?? 0 }}</span>
      <span>首音仅统计唤醒词触发</span>
    </p>
    <div
      v-if="!stats?.overall || !rows.length"
      class="mt-3 flex items-center justify-between rounded-xl border border-dashed border-nanhu-border bg-[#f8faf9] px-4 py-3 text-xs text-nanhu-ink-muted"
    >
      <span>语音响应统计暂不可用</span>
    </div>

    <div
      v-else-if="!stats.overall.turns"
      class="mt-3 flex items-center justify-between rounded-xl border border-dashed border-nanhu-border bg-[#f8faf9] px-4 py-3 text-xs text-nanhu-ink-muted"
    >
      <span>暂无语音唤醒记录</span><span>可核验首音 —</span>
    </div>

    <template v-else>
      <p
        v-if="!stats.overall.samples"
        class="mt-3 rounded-xl border border-amber-200/80 bg-amber-50/80 px-3.5 py-2 text-xs font-medium text-amber-900"
      >
        已记录 {{ stats.overall.turns }} 轮唤醒，暂无有效首响样本
      </p>

      <div class="mt-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div class="rounded-xl border border-nanhu-border bg-[#f8faf9] px-4 py-3">
          <p class="text-xs text-nanhu-ink-muted">有效样本覆盖</p>
          <p class="mt-1 text-xl font-semibold tabular-nums text-nanhu-ink">
            {{ stats.overall.samples }} / {{ stats.overall.turns }}
          </p>
          <p class="mt-0.5 text-[11px] tabular-nums text-nanhu-ink-muted">
            覆盖率 {{ format(stats.overall.coverage_pct, '%') }}
          </p>
        </div>

        <div class="rounded-xl border border-nanhu-border bg-[#f8faf9] px-4 py-3">
          <p class="text-xs text-nanhu-ink-muted">平均首响耗时</p>
          <p class="mt-1 text-xl font-semibold tabular-nums text-nanhu-ink">
            {{ format(stats.overall.mean_ms, ' ms') }}
          </p>
          <p class="mt-0.5 text-[11px] tabular-nums text-nanhu-ink-muted">
            缺测或无效 {{ stats.overall.missing_or_invalid }} 轮
          </p>
        </div>

        <div class="rounded-xl border border-nanhu-border bg-[#f8faf9] px-4 py-3">
          <p class="text-xs text-nanhu-ink-muted">P95 响应耗时</p>
          <p class="mt-1 text-xl font-semibold tabular-nums text-nanhu-ink">
            {{ format(stats.overall.p95_ms, ' ms') }}
          </p>
          <p class="mt-0.5 text-[11px] text-nanhu-ink-muted">长尾响应分位</p>
        </div>

        <div class="rounded-xl border border-nanhu-jade/20 bg-nanhu-mist/60 px-4 py-3">
          <p class="text-xs text-nanhu-jade">2 秒内达标率</p>
          <p class="mt-1 text-xl font-semibold tabular-nums text-nanhu-jade">
            {{ format(stats.overall.within_2s_pct, '%') }}
          </p>
          <p class="mt-0.5 text-[11px] tabular-nums text-[#3f645e]">
            占全部唤醒 {{ format(stats.overall.within_2s_all_turns_pct, '%') }}
          </p>
        </div>
      </div>

      <div class="mt-3 flex flex-wrap gap-2">
        <div
          v-for="item in langCards"
          :key="item.code"
          class="inline-flex items-center gap-2 rounded-full border border-nanhu-border bg-white px-3 py-1 text-xs tabular-nums"
        >
          <span class="font-medium text-nanhu-ink">{{ item.label }}</span>
          <span class="text-nanhu-ink-muted">{{ item.group.samples }}/{{ item.group.turns }}</span>
          <span class="font-semibold text-nanhu-jade">
            {{ item.group.samples ? format(item.group.within_2s_pct, '%') : '—' }}
          </span>
        </div>
      </div>

      <div v-if="detailsOpen" class="mt-4 overflow-x-auto rounded-xl border border-nanhu-border">
        <table class="w-full whitespace-nowrap text-right text-[13px] tabular-nums">
          <caption class="sr-only">按语言统计四语语音首响，分别以有效样本和全部唤醒轮次计算两秒内占比</caption>
          <thead class="bg-[#f4f7f6] text-xs text-nanhu-ink-muted">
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
          <tbody class="divide-y divide-nanhu-border bg-white">
            <tr
              v-for="{ label, group } in rows"
              :key="label"
              class="transition-colors hover:bg-[#f8faf9] first:bg-nanhu-mist/60 first:font-semibold first:text-nanhu-jade"
            >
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
th, td { @apply px-3 py-2.5; }
th { @apply font-medium; }
</style>
