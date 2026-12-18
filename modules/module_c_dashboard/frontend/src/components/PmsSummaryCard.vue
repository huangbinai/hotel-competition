<script setup lang="ts">
import { Building2, ExternalLink, Package, UserCheck } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import type { PmsSummary, ReplenishmentAlertItem } from '@/types/api'

const props = defineProps<{
  pms: PmsSummary
}>()

const stockFilter = ref<'all' | 'need' | 'normal'>('all')

const occupancyWidth = computed(() => {
  const rate = props.pms.occupancy?.occupancy_rate ?? 0
  return `${Math.max(0, Math.min(100, rate))}%`
})

const allSupplies = computed<ReplenishmentAlertItem[]>(() => {
  if (props.pms.replenishment_items && props.pms.replenishment_items.length > 0) {
    return props.pms.replenishment_items
  }
  return props.pms.replenishment_alerts || []
})

const supplyStats = computed(() => {
  let urgent = 0
  let watch = 0
  let normal = 0
  for (const item of allSupplies.value) {
    if (item.level === 'urgent') urgent += 1
    else if (item.level === 'watch' || item.level === 'warning') watch += 1
    else normal += 1
  }
  return { urgent, watch, normal, total: allSupplies.value.length }
})

const filteredSupplies = computed(() => {
  if (stockFilter.value === 'need') {
    return allSupplies.value.filter((i) => i.level === 'urgent' || i.level === 'watch' || i.level === 'warning')
  }
  if (stockFilter.value === 'normal') {
    return allSupplies.value.filter((i) => i.level !== 'urgent' && i.level !== 'watch' && i.level !== 'warning')
  }
  return allSupplies.value
})

function levelStyle(level: string) {
  if (level === 'urgent') {
    return 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border-nanhu-cinnabar/35'
  }
  if (level === 'watch' || level === 'warning') {
    return 'bg-nanhu-gold-wash text-nanhu-gold-dark border-nanhu-gold/45'
  }
  return 'bg-emerald-50 text-emerald-700 border-emerald-200'
}

function stockPct(stock: number, safety: number, needed: number) {
  const baseline = Math.max(1, safety + needed)
  return `${Math.max(6, Math.min(100, Math.round((stock / baseline) * 100)))}%`
}
</script>

<template>
  <section class="nanhu-card p-4 sm:p-5">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
          <Building2 class="h-4 w-4" />
        </span>
        <h2 class="panel-heading">今日房态与耗材补货预测</h2>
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
          {{ props.pms.bridge.online ? 'PMS 房态已同步' : '房态系统离线' }}
        </span>
        <a
          v-if="props.pms.public_view_url"
          :href="props.pms.public_view_url"
          target="_blank"
          rel="noopener noreferrer"
          class="inline-flex items-center gap-1 rounded-lg bg-nanhu-jade px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-nanhu-jade-mid"
        >
          <span>打开 PMS 房态系统</span>
          <ExternalLink class="h-3 w-3" />
        </a>
      </div>
    </div>

    <!-- Occupancy Metrics -->
    <div class="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
      <div class="rounded-xl border border-nanhu-border bg-nanhu-paper/45 p-3">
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
      <div class="rounded-xl border border-nanhu-border bg-nanhu-paper/45 p-3">
        <p class="text-xs text-nanhu-ink-muted">在住房 / 总房数</p>
        <p class="mt-1 text-xl font-bold tabular-nums text-nanhu-jade">
          {{ props.pms.occupancy ? `${props.pms.occupancy.occupied} / ${props.pms.occupancy.total}` : '--' }}
        </p>
        <p class="mt-1 text-[11px] text-nanhu-ink-subtle">
          {{
            props.pms.occupancy
              ? `续住 ${props.pms.occupancy.stayovers} · 退房 ${props.pms.occupancy.checked_out}`
              : '客房总览'
          }}
        </p>
      </div>
      <div class="rounded-xl border border-nanhu-gold/30 bg-nanhu-gold-wash/60 p-3">
        <p class="flex items-center gap-1 text-xs font-medium text-nanhu-gold-dark">
          <UserCheck class="h-3.5 w-3.5" />
          VIP 迎宾
        </p>
        <p class="mt-1 text-xl font-bold tabular-nums text-nanhu-gold-dark">
          {{ props.pms.vip_welcome_count }} 单
        </p>
        <p class="mt-1 text-[11px] text-nanhu-gold-dark/80">尊称脱敏迎宾</p>
      </div>
      <div class="rounded-xl border border-nanhu-border bg-nanhu-paper/45 p-3">
        <p class="text-xs text-nanhu-ink-muted">联动派单</p>
        <p class="mt-1 text-xl font-bold tabular-nums text-nanhu-jade">
          {{ props.pms.bridge.claimed_count }} 次
        </p>
        <p class="mt-1 text-[11px] text-nanhu-ink-subtle">已承接接待单</p>
      </div>
    </div>

    <!-- Decision Summary Banner -->
    <div class="mt-4 rounded-xl border border-nanhu-celadon bg-nanhu-mist/70 px-3.5 py-2.5 text-xs">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-2">
          <Package class="h-4 w-4 text-nanhu-jade" />
          <span class="font-semibold text-nanhu-jade">明日补货决策摘要</span>
          <span v-if="supplyStats.total > 0" class="flex items-center gap-1.5 tabular-nums">
            <span class="rounded bg-nanhu-cinnabar-wash px-1.5 py-0.5 font-semibold text-nanhu-cinnabar">
              紧急 {{ supplyStats.urgent }}
            </span>
            <span class="rounded bg-nanhu-gold-wash px-1.5 py-0.5 font-semibold text-nanhu-gold-dark">
              关注 {{ supplyStats.watch }}
            </span>
            <span class="rounded bg-emerald-50 px-1.5 py-0.5 font-semibold text-emerald-700">
              充足 {{ supplyStats.normal }}
            </span>
          </span>
        </div>
        <span v-if="props.pms.replenishment_date" class="tabular-nums text-[11px] text-nanhu-ink-muted">
          预测基准日：{{ props.pms.replenishment_date }}
        </span>
      </div>
      <p class="mt-1.5 text-[11px] text-nanhu-ink-muted">
        预测依据：结合未来 3 日订单翻房与续住定额 × 近 7 日实耗偏差系数 × 节假日客流系数精确核算，避免主观估算误差。
      </p>
    </div>

    <!-- Filter + Full Supply Forecast List -->
    <div class="mt-4">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h3 class="text-xs font-semibold text-nanhu-jade">
          客房耗材库存与预测明细 ({{ filteredSupplies.length }} / {{ supplyStats.total }})
        </h3>
        <div class="flex items-center gap-1 rounded-lg border border-nanhu-border bg-nanhu-paper p-0.5 text-[11px]">
          <button
            type="button"
            class="rounded-md px-2 py-0.5 font-medium transition"
            :class="stockFilter === 'all' ? 'bg-nanhu-jade text-white' : 'text-nanhu-ink-muted'"
            @click="stockFilter = 'all'"
          >
            全部 ({{ supplyStats.total }})
          </button>
          <button
            type="button"
            class="rounded-md px-2 py-0.5 font-medium transition"
            :class="stockFilter === 'need' ? 'bg-nanhu-cinnabar text-white' : 'text-nanhu-ink-muted'"
            @click="stockFilter = 'need'"
          >
            需补货 ({{ supplyStats.urgent + supplyStats.watch }})
          </button>
          <button
            type="button"
            class="rounded-md px-2 py-0.5 font-medium transition"
            :class="stockFilter === 'normal' ? 'bg-emerald-700 text-white' : 'text-nanhu-ink-muted'"
            @click="stockFilter = 'normal'"
          >
            充足 ({{ supplyStats.normal }})
          </button>
        </div>
      </div>

      <div
        v-if="filteredSupplies.length === 0"
        class="mt-2.5 rounded-xl border border-dashed border-nanhu-border bg-white/60 px-3 py-6 text-center text-xs text-nanhu-ink-subtle"
      >
        {{ props.pms.replenishment_date ? '当前筛选分类下暂无耗材条目' : '等待与 PMS 房态系统同步耗材数据' }}
      </div>

      <div v-else class="mt-2.5 max-h-[24rem] space-y-2 overflow-y-auto pr-1">
        <div
          v-for="item in filteredSupplies"
          :key="item.item"
          class="rounded-xl border border-nanhu-border bg-white px-3 py-2.5 text-xs"
        >
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-2">
              <span
                class="rounded-full border px-2 py-0.5 text-[11px] font-semibold"
                :class="levelStyle(item.level)"
              >
                {{ item.level_label || item.level }}
              </span>
              <span class="font-semibold text-nanhu-jade">{{ item.item_label }}</span>
              <span class="tabular-nums text-nanhu-ink-muted">
                现存 {{ item.stock }}{{ item.unit }} · 安全线 {{ item.safety }}{{ item.unit }} · 明日需 {{ item.needed }}{{ item.unit }}
              </span>
            </div>
            <div class="tabular-nums text-nanhu-ink-muted">
              <template v-if="item.suggested > 0">
                建议补货 <strong class="text-nanhu-jade">{{ item.suggested }}{{ item.unit }}</strong>
              </template>
              <span v-else class="text-emerald-700 font-medium">库存充足</span>
              <span v-if="item.shortage_date" class="ml-2 font-medium text-nanhu-cinnabar">
                缺货日 {{ item.shortage_date }}
              </span>
            </div>
          </div>
          <div class="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-nanhu-mist">
            <div
              class="h-full rounded-full transition-all"
              :class="
                item.level === 'urgent'
                  ? 'bg-nanhu-cinnabar'
                  : item.level === 'watch' || item.level === 'warning'
                    ? 'bg-nanhu-gold'
                    : 'bg-emerald-600'
              "
              :style="{ width: stockPct(item.stock, item.safety, item.needed) }"
            />
          </div>
        </div>
      </div>
    </div>
  </section>
</template>
