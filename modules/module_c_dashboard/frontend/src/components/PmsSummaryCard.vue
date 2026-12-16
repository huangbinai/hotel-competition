<script setup lang="ts">
import { Building2, ExternalLink, Package, UserCheck } from 'lucide-vue-next'
import type { PmsSummary } from '@/types/api'

const props = defineProps<{
  pms: PmsSummary
}>()

function levelStyle(level: string) {
  if (level === 'urgent') {
    return 'bg-red-100 text-red-700 border-red-200'
  }
  if (level === 'warning') {
    return 'bg-amber-100 text-amber-800 border-amber-200'
  }
  return 'bg-slate-100 text-slate-700 border-slate-200'
}
</script>

<template>
  <section class="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <Building2 class="h-4 w-4 text-brand-gold-dark" />
        <h2 class="text-sm font-semibold text-slate-900 sm:text-base">B 模块 · 今日房态与耗材缺货预警</h2>
      </div>
      <div class="flex items-center gap-2">
        <span
          class="rounded-full px-2.5 py-0.5 text-[11px] font-medium"
          :class="props.pms.bridge.online ? 'bg-emerald-100 text-emerald-700' : 'bg-slate-100 text-slate-500'"
        >
          {{ props.pms.bridge.online ? 'PMS 已同步（只读）' : 'PMS 离线/待连' }}
        </span>
        <a
          v-if="props.pms.public_view_url"
          :href="props.pms.public_view_url"
          target="_blank"
          rel="noopener noreferrer"
          class="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <span>进入 PMS</span>
          <ExternalLink class="h-3 w-3" />
        </a>
      </div>
    </div>

    <!-- Occupancy Metrics -->
    <div class="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
      <div class="rounded-xl bg-slate-50 p-3">
        <p class="text-[11px] text-slate-500">今日入住率</p>
        <p class="mt-1 text-xl font-bold tabular-nums text-slate-900">
          {{ props.pms.occupancy ? `${props.pms.occupancy.occupancy_rate}%` : '--' }}
        </p>
      </div>
      <div class="rounded-xl bg-slate-50 p-3">
        <p class="text-[11px] text-slate-500">在住房 / 总房数</p>
        <p class="mt-1 text-xl font-bold tabular-nums text-slate-900">
          {{ props.pms.occupancy ? `${props.pms.occupancy.occupied} / ${props.pms.occupancy.total}` : '--' }}
        </p>
      </div>
      <div class="rounded-xl bg-amber-50/70 p-3">
        <p class="flex items-center gap-1 text-[11px] text-amber-800">
          <UserCheck class="h-3.5 w-3.5" />
          VIP 迎宾接待
        </p>
        <p class="mt-1 text-xl font-bold tabular-nums text-amber-700">
          {{ props.pms.vip_welcome_count }} 单
        </p>
      </div>
      <div class="rounded-xl bg-slate-50 p-3">
        <p class="text-[11px] text-slate-500">Hub 已领派单</p>
        <p class="mt-1 text-xl font-bold tabular-nums text-slate-900">
          {{ props.pms.bridge.claimed_count }} 次
        </p>
      </div>
    </div>

    <!-- Replenishment Warnings -->
    <div class="mt-4">
      <div class="flex items-center justify-between text-xs text-slate-500">
        <span class="inline-flex items-center gap-1 font-medium text-slate-700">
          <Package class="h-3.5 w-3.5 text-amber-600" />
          耗材补货预警明细
        </span>
        <span v-if="props.pms.replenishment_date">基准日: {{ props.pms.replenishment_date }}</span>
      </div>

      <div
        v-if="props.pms.replenishment_alerts.length === 0"
        class="mt-2 rounded-xl border border-dashed border-slate-200 px-3 py-4 text-center text-xs text-slate-400"
      >
        当前无紧急或警告级耗材缺货项
      </div>

      <div v-else class="mt-2 space-y-2">
        <div
          v-for="item in props.pms.replenishment_alerts"
          :key="item.item"
          class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-100 bg-slate-50/70 px-3 py-2 text-xs"
        >
          <div class="flex items-center gap-2">
            <span
              class="rounded-full border px-2 py-0.5 text-[11px] font-semibold"
              :class="levelStyle(item.level)"
            >
              {{ item.level_label || item.level }}
            </span>
            <span class="font-semibold text-slate-800">{{ item.item_label }}</span>
            <span class="text-slate-500 tabular-nums">
              库存 {{ item.stock }}{{ item.unit }} / 安全线 {{ item.safety }}{{ item.unit }}
            </span>
          </div>
          <div class="text-slate-600 tabular-nums">
            建议补货 <strong class="text-slate-900">{{ item.suggested }}{{ item.unit }}</strong>
            <span v-if="item.shortage_date" class="ml-2 text-red-600">预计缺货: {{ item.shortage_date }}</span>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>
