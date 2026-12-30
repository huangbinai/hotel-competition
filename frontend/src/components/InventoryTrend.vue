<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronDown, Info, PackagePlus, SlidersHorizontal, Truck } from 'lucide-vue-next'
import type { ConsumableForecast, ScenarioPlanDay } from '@/services/api'
import { orderQty, stockSeries } from '@/services/supplyPreview'
import SupplyChart, { type SupplyLine } from './SupplyChart.vue'

const props = defineProps<{
  row: ConsumableForecast
  days: ScenarioPlanDay[]
  horizon: number
  taskHorizon?: number
  canPurchase: boolean
  readOnly?: boolean
  locked: boolean
}>()
defineEmits<{ order: []; settings: []; review: [] }>()
const expanded = ref(false)
const simulate = ref(true)
const preferAdvance = ref(true)
watch(() => props.row.item, () => { preferAdvance.value = true; simulate.value = true; expanded.value = false })
const count = (n: number) => n.toLocaleString('zh-CN')
const shortDate = (date: string) => date.slice(5).replace('-', '/')
const plan = computed(() => props.row.advance_plan)
const advancing = computed(() => !!plan.value && preferAdvance.value)
const quantity = computed(() => orderQty(props.row))
const extra = computed(() => advancing.value ? plan.value!.order_qty : quantity.value)
const daily = computed(() => {
  const f = props.row
  const closing = stockSeries(f)
  return props.days.map((day, i) => ({
    ...day, label: shortDate(day.date), demand: f.daily_demand?.[i] ?? 0,
    delivery: f.incoming_daily?.[i] ?? 0, balance: closing[i], gap: Math.max(0, f.safety - closing[i]),
    base: f.base_demand?.[i], calibration: f.ewma_applied?.[i] ?? 0
  }))
})
const simulatedStock = computed(() => advancing.value
  ? plan.value!.projected_daily_stock : daily.value.map(d => d.balance + quantity.value))
const lines = computed<SupplyLine[]>(() => {
  const closing = daily.value.map(d => d.balance)
  const out: SupplyLine[] = [
    { name: '预计净库存', color: '#0a796a', values: [props.row.stock, ...closing], shade: true,
      highlight: minimum.value < props.row.safety ? closing.indexOf(minimum.value) + 1 : undefined },
    { name: '安全库存', color: '#c4553e', style: 'dashed', values: Array(closing.length + 1).fill(props.row.safety) }
  ]
  if (simulate.value && quantity.value > 0) {
    out.push({ name: advancing.value ? '协调到货后' : '今日补货后', color: '#346ac2', style: 'dotted',
      values: [props.row.stock, ...simulatedStock.value] })
  }
  return out
})
const firstGap = computed(() => daily.value.find(d => d.gap > 0))
const firstStockout = computed(() => daily.value.find(d => d.balance < 0))
const minimum = computed(() => props.row.minimum_stock ?? Math.min(...daily.value.map(d => d.balance)))
const description = computed(() => [
  `${props.row.label_zh}现存 ${props.row.stock} ${props.row.unit}，安全库存 ${props.row.safety}。`,
  ...daily.value.map(d => `${d.date} 需求 ${d.demand}，到货 ${d.delivery}，日末净库存 ${d.balance}。`)
].join(''))
</script>

<template>
  <section class="space-y-3" aria-label="库存趋势" data-testid="stock-trend">
    <div class="supply-split">
      <div class="trend-chart min-w-0">
        <div v-if="plan" class="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div class="supply-switch" role="group" aria-label="比较到货方案">
            <button :aria-pressed="preferAdvance" @click="preferAdvance = simulate = true">协调提前到货</button>
            <button :aria-pressed="!preferAdvance" @click="preferAdvance = false; simulate = true">保持原到货日</button>
          </div>
          <span class="text-xs text-nanhu-ink-muted">仅试算，未修改采购单</span>
        </div>
        <SupplyChart :lines="lines" :labels="['现存', ...daily.map(d => d.label)]" :unit="row.unit"
          :description="description" :notes="['', ...daily.map(d => `需求 ${d.demand}   到货 ${d.delivery}`)]" />
        <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-nanhu-ink-muted">
          <label v-if="quantity" class="inline-flex cursor-pointer items-center gap-1.5">
            <input v-model="simulate" data-testid="simulate-order" type="checkbox" class="!h-3.5 !w-3.5 accent-nanhu-jade" />
            {{ advancing ? '显示协调后的净库存' : '假设建议量今天到货' }}
          </label>
          <span v-else>按每日预计到货和需求计算</span>
          <button :aria-expanded="expanded" class="supply-text-link" data-testid="show-daily" @click="expanded = !expanded">
            {{ expanded ? '收起逐日明细' : '逐日明细' }}<ChevronDown class="h-3.5 w-3.5" :class="{ 'rotate-180': expanded }" />
          </button>
        </div>
      </div>
      <aside class="supply-aside" data-testid="supply-advice">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="text-[13px] font-medium text-nanhu-ink-muted">{{ advancing ? '建议提前到货' : `${horizon} 日建议采购` }}</div>
          <span v-if="firstGap" class="supply-badge risk">{{ firstGap.label }} 领用前需补足</span>
          <span v-else class="supply-badge" :class="{ warn: quantity || row.overdue_qty }">
            {{ quantity ? '触及补货点' : row.overdue_qty ? '到货逾期' : row.in_transit_qty ? '待收货' : '库存充足' }}
          </span>
        </div>
        <div class="supply-amount"><strong>{{ count(advancing ? plan!.advance_qty : quantity) }}</strong> {{ row.unit }}
          <span v-if="advancing" class="ml-2 text-[13px] font-medium text-nanhu-jade">{{ extra ? `另购 ${count(extra)} ${row.unit}` : '无需加购' }}</span>
        </div>
        <p v-if="plan" class="text-xs leading-5 text-nanhu-ink-muted">
          <template v-if="advancing">需供应商同意提前或拆批交付。{{ extra ? '另购部分按今日到货计算。' : '' }}无法提前时需加购 {{ count(quantity) }} {{ row.unit }}。</template>
          <template v-else>如能提前 {{ count(plan.advance_qty) }} {{ row.unit }}，新增采购可降至 {{ count(plan.order_qty) }} {{ row.unit }}。</template>
        </p>
        <div class="supply-kv"><span>现存 / 安全库存</span><b>{{ count(row.stock) }} / {{ count(row.safety) }} {{ row.unit }}</b></div>
        <div class="supply-kv"><span>预计需求 / 期内到货</span><b>{{ count(row.demand_horizon ?? row.demand_3d) }} / {{ count(row.incoming_qty ?? 0) }} {{ row.unit }}</b></div>
        <div class="supply-kv"><span>原计划最低 / 期末净库存</span><b :class="{ 'text-nanhu-cinnabar': minimum < 0 }">{{ daily.length ? count(minimum) : '—' }} / {{ daily.at(-1)?.balance?.toLocaleString('zh-CN') ?? '—' }} {{ row.unit }}</b></div>
        <div v-if="!readOnly" class="flex flex-wrap gap-2 pt-1">
          <button v-if="canPurchase && row.in_transit_qty" class="action primary flex-1" :disabled="locked" @click="$emit('review')">核对在途 {{ row.in_transit_qty }} {{ row.unit }}</button>
          <button v-else-if="canPurchase && quantity" class="action primary flex-1" :disabled="locked" @click="$emit('order')"><PackagePlus />登记在途</button>
          <button class="action flex-1" :disabled="locked" @click="$emit('settings')"><SlidersHorizontal />库存参数</button>
        </div>
      </aside>
    </div>
    <div v-if="plan && advancing" class="advance-batches" data-testid="advance-plan">
      <span class="inline-flex items-center gap-1.5 font-semibold"><Truck class="h-4 w-4" />建议到货安排</span>
      <span v-for="m in plan.moves" :key="m.from_date + m.to_date">{{ shortDate(m.from_date) }} → {{ shortDate(m.to_date) }} 到货 <b>{{ count(m.quantity) }} {{ row.unit }}</b></span>
    </div>
    <div class="trend-foot">
      <Info class="mt-0.5 h-3.5 w-3.5 shrink-0" />
      <p>
        <template v-if="row.overdue_qty">逾期 {{ row.overdue_qty }} {{ row.unit }} 未计入到货，请先核对供应商交期。</template>
        <template v-if="firstStockout">预计 {{ firstStockout.label }} 首次无法满足需求，负数表示累计欠量。</template>
        <template v-else-if="firstGap">库存仍可满足预计需求，需补足安全库存。</template>
        <template v-else>预计到货在当日领用前计入，逾期和期外到货不抵扣。</template>
        <template v-if="row.replenish_qty > 0">按原计划，最大安全库存缺口 {{ row.replenish_qty }} {{ row.unit }}。</template>
        <template v-if="quantity > row.replenish_qty">建议量同时考虑基准库存 {{ row.par_level }} 和补货触发点 {{ row.reorder_point }}。</template>
        <template v-if="taskHorizon && taskHorizon !== horizon">工单按 {{ taskHorizon }} 天执行，当前 {{ horizon }} 天为试算。</template>
      </p>
    </div>
    <div v-if="expanded" class="supply-day-table" data-testid="daily-balances">
      <table class="w-full text-right text-xs">
        <thead><tr><th class="text-left">日期</th><th>需求</th><th>预计到货</th><th>日末净库存</th><th>安全量缺口</th></tr></thead>
        <tbody v-for="(d, i) in daily" :key="d.date">
          <tr>
            <td class="text-left font-medium">{{ d.label }}</td><td>{{ d.demand }}</td><td>{{ d.delivery }}</td>
            <td :class="{ 'text-nanhu-cinnabar': d.gap }">{{ d.balance }}</td><td>{{ d.gap }}</td>
          </tr>
          <tr><td colspan="5" class="text-left text-nanhu-ink-muted">
            续住 {{ d.stayovers }} · 翻房 {{ d.checkout_turnovers }} · 预抵 {{ d.pre_arrivals }} 间
            <span class="ml-2 inline-block">配额 {{ d.base ?? '—' }} · EWMA {{ d.calibration }} · 人工修正 {{ row.daily_bias }}</span>
            <span v-if="simulate && quantity" class="ml-2 inline-block font-medium text-nanhu-jade">
              试算到货 {{ (advancing ? plan!.incoming_daily[i] : d.delivery) + (i === 0 ? extra : 0) }} · 试算净库存 {{ simulatedStock[i] }}
            </span>
          </td></tr>
        </tbody>
      </table>
      <p class="pt-3 text-xs leading-5 text-nanhu-ink-muted">今日常规已领 {{ row.issued_today ?? 0 }} {{ row.unit }}，最多冲减当日校准后的常规配额。翻房待补发 {{ row.pending_issue ?? 0 }} {{ row.unit }}，已计入首日。表内主行按原交期计算。</p>
    </div>
  </section>
</template>

<style scoped>
.supply-amount { font-size:14px; color:#506764; line-height:1.1; }
.supply-amount strong { margin-right:3px; font-size:33px; font-weight:650; letter-spacing:-.035em; color:#103e39; }
.trend-foot { display:flex; gap:6px; color:#586e6c; font-size:12px; line-height:1.65; }
.advance-batches { display:flex; flex-wrap:wrap; align-items:center; gap:6px 20px; padding:10px 14px;
  color:#165f57; background:#edf7f4; border-radius:8px; font-size:13px; }
.trend-chart { display:flex; flex-direction:column; justify-content:space-between; gap:5px; }
@container (max-width:715px) { .supply-aside { order:-1; } }
.supply-day-table tbody tr:first-child td { border-bottom:0; padding-bottom:1px; }
.supply-day-table tbody tr:last-child td { padding-top:4px; line-height:1.75; }
</style>
