<script setup lang="ts">
import { Building2, ExternalLink, Package, UserCheck } from 'lucide-vue-next'
import { computed } from 'vue'
import type { PmsSummary } from '@/types/api'

const props = defineProps<{
  pms: PmsSummary
}>()

const occupancyWidth = computed(() => {
  const rate = props.pms.occupancy?.occupancy_rate ?? 0
  return `${Math.max(0, Math.min(100, rate))}%`
})

function levelStyle(level: string) {
  if (level === 'urgent') {
    return 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border-nanhu-cinnabar/35'
  }
  if (level === 'warning') {
    return 'bg-nanhu-gold-wash text-nanhu-gold-dark border-nanhu-gold/45'
  }
  return 'bg-nanhu-mist text-nanhu-ink-muted border-nanhu-border'
}

function stockPct(stock: number, safety: number) {
  if (!safety || safety <= 0) return '100%'
  return `${Math.max(8, Math.min(100, Math.round((stock / safety) * 100)))}%`
}
</script>

<template>
  <section class="nanhu-card p-4 sm:p-5">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
          <Building2 class="h-4 w-4" />
        </span>
        <h2 class="panel-heading">今日房态与耗材预警</h2>
      </div>
      <div class="flex items-center gap-2">
        <span
          class="rounded-full border px-2.5 py-0.5 text-xs font-medium"
          :class="
            props.pms.bridge.online
              ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
              : 'border-nanhu-border bg-white text-nanhu-ink-muted'
          "
        >
          {{ props.pms.bridge.online ? '房态已同步' : '房态系统离线' }}
        </span>
        <a
          v-if="props.pms.public_view_url"
          :href="props.pms.public_view_url"
          target="_blank"
          rel="noopener noreferrer"
          class="inline-flex items-center gap-1 rounded-lg border border-nanhu-border bg-white px-2.5 py-1 text-xs font-medium text-nanhu-jade transition hover:border-nanhu-gold/50 hover:bg-nanhu-gold-wash/40"
        >
          <span>进入房态系统</span>
          <ExternalLink class="h-3 w-3 text-nanhu-gold-dark" />
        </a>
      </div>
    </div>

    <!-- Occupancy Metrics -->
    <div class="mt-5 grid grid-cols-2 gap-4 sm:grid-cols-4">
      <div class="min-w-0">
        <p class="text-xs text-nanhu-ink-muted">今日入住率</p>
        <p class="mt-1 text-xl font-bold tabular-nums text-nanhu-jade">
          {{ props.pms.occupancy ? `${props.pms.occupancy.occupancy_rate}%` : '--' }}
        </p>
        <div class="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-nanhu-mist">
          <div
            class="h-full rounded-full bg-nanhu-jade-soft transition-all duration-500"
            :style="{ width: occupancyWidth }"
          />
        </div>
      </div>
      <div class="min-w-0">
        <p class="text-xs text-nanhu-ink-muted">已入住 / 总房数</p>
        <p class="mt-1 text-xl font-bold tabular-nums text-nanhu-jade">
          {{ props.pms.occupancy ? `${props.pms.occupancy.occupied} / ${props.pms.occupancy.total}` : '--' }}
        </p>
        <p class="mt-1 text-xs text-nanhu-ink-subtle">客房数（间）</p>
      </div>
      <div class="min-w-0">
        <p class="flex items-center gap-1 text-xs font-medium text-nanhu-gold-dark">
          <UserCheck class="h-3.5 w-3.5" />
          VIP 迎宾
        </p>
        <p class="mt-1 text-xl font-bold tabular-nums text-nanhu-gold-dark">
          {{ props.pms.vip_welcome_count }} 单
        </p>
        <p class="mt-1 text-xs text-nanhu-gold-dark/80">累计接待</p>
      </div>
      <div class="min-w-0">
        <p class="text-xs text-nanhu-ink-muted">已接派单</p>
        <p class="mt-1 text-xl font-bold tabular-nums text-nanhu-jade">
          {{ props.pms.bridge.claimed_count }} 次
        </p>
        <p class="mt-1 text-xs text-nanhu-ink-subtle">累计接单</p>
      </div>
    </div>

    <!-- Replenishment Warnings -->
    <div class="mt-4">
      <div class="flex items-center justify-between text-xs text-nanhu-ink-muted">
        <span class="inline-flex items-center gap-1.5 font-semibold text-nanhu-jade">
          <Package class="h-3.5 w-3.5 text-nanhu-gold-dark" />
          耗材补货预警
        </span>
        <span v-if="props.pms.replenishment_date" class="tabular-nums text-xs text-nanhu-ink-subtle">
          更新于 {{ props.pms.replenishment_date }}
        </span>
      </div>

      <div
        v-if="props.pms.replenishment_alerts.length === 0"
        class="mt-2 rounded-xl border border-dashed border-nanhu-border bg-white/60 px-3 py-4 text-center text-xs text-nanhu-ink-subtle"
      >
        {{ props.pms.replenishment_date ? '暂无耗材预警' : '尚未获取耗材数据' }}
      </div>

      <div v-else class="mt-2 space-y-2">
        <div
          v-for="item in props.pms.replenishment_alerts"
          :key="item.item"
          class="rounded-xl border border-nanhu-border bg-white px-3 py-2.5 text-xs"
        >
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-2">
              <span
                class="rounded-full border px-2 py-0.5 text-xs font-semibold"
                :class="levelStyle(item.level)"
              >
                {{ item.level_label || item.level }}
              </span>
              <span class="font-semibold text-nanhu-jade">{{ item.item_label }}</span>
              <span class="tabular-nums text-nanhu-ink-muted">
                库存 {{ item.stock }}{{ item.unit }} / 安全线 {{ item.safety }}{{ item.unit }}
              </span>
            </div>
            <div class="tabular-nums text-nanhu-ink-muted">
              建议补货 <strong class="text-nanhu-jade">{{ item.suggested }}{{ item.unit }}</strong>
              <span v-if="item.shortage_date" class="ml-2 font-medium text-nanhu-cinnabar">
                预计缺货 {{ item.shortage_date }}
              </span>
            </div>
          </div>
          <div class="mt-2 h-1 w-full overflow-hidden rounded-full bg-nanhu-mist">
            <div
              class="h-full rounded-full"
              :class="item.level === 'urgent' ? 'bg-nanhu-cinnabar' : 'bg-nanhu-gold'"
              :style="{ width: stockPct(item.stock, item.safety) }"
            />
          </div>
        </div>
      </div>
    </div>
  </section>
</template>
