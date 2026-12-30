<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronDown, PackageOpen } from 'lucide-vue-next'
import { api, formatApiError, type ConsumableForecast, type InventoryHistory } from '@/services/api'
import SupplyChart, { type SupplyLine } from './SupplyChart.vue'

const props = defineProps<{ row: ConsumableForecast; revision: string; today: string; simulation?: boolean; initialDays?: number }>()
const days = ref(props.simulation ? (props.initialDays ?? 30) : 14)
const retry = ref(0)
const history = ref<InventoryHistory>()
const error = ref('')
const expanded = ref(false)
watch([() => props.row.item, () => props.row.revision, () => props.revision, () => props.today, days, retry],
  async ([item, version, source, today, window], _, cleanup) => {
    let current = true
    cleanup(() => { current = false })
    history.value = undefined
    expanded.value = false
    error.value = ''
    try {
      const result = props.simulation
        ? await api.getSimulationHistory(item, window, source) : await api.getInventoryHistory(item, window, source)
      if (!current) return
      if (result.source_revision !== source || result.item !== item || result.days !== window ||
          result.revision !== version || result.daily.at(-1)?.day !== today || !!result.simulation !== !!props.simulation) {
        throw new Error('库存或营业日已变化，请刷新页面后核对')
      }
      history.value = result
    } catch (err) { if (current) error.value = formatApiError(err) }
  }, { immediate: true })
const records = computed(() => history.value?.daily.filter(d => d.stock !== null) ?? [])
const total = (field: 'received' | 'issued' | 'turnover' | 'adjustment' | 'moves' | 'occupied') =>
  records.value.reduce((sum, day) => sum + (day[field] ?? 0), 0)
const averageOccupied = computed(() => records.value.length ? (total('occupied') / records.value.length).toFixed(1) : '—')
const notes = computed(() => records.value.map(d => {
  const text = `收货 ${d.received}   领用 ${d.issued}   翻房 ${d.turnover}`
  return props.simulation ? `入住 ${d.occupied} 间\n${text}` : `${text}   调整 ${signed(d.adjustment)}`
}))
const lines = computed<SupplyLine[]>(() => [
  { name: props.simulation ? '模拟日末库存' : '账面实存', color: '#0a796a', values: records.value.map(d => d.stock), shade: true },
  { name: '当日安全库存', color: '#bb5a39', style: 'dashed', values: records.value.map(d => d.safety) }
])
const lowDays = computed(() => records.value.filter(d => d.stock! < d.safety!).length)
const signed = (n: number) => `${n > 0 ? '+' : ''}${n}`
</script>

<template>
  <section aria-label="库存回顾" class="space-y-3" data-testid="inventory-history">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <span class="text-xs text-nanhu-ink-muted">{{ simulation ? `截至 ${today} 的模拟收货、领用和翻房扣减` : '按日汇总库存流水，今天显示当前实存' }}</span>
      <div class="supply-switch" role="group" aria-label="回顾周期">
        <button v-for="n in (simulation ? [7, 14, 30, 90] : [7, 14, 30])" :key="n" :aria-pressed="days === n" @click="days = n">近 {{ n }} 天</button>
      </div>
    </div>
    <div v-if="error" role="alert" class="chart-empty text-nanhu-cinnabar">{{ error }}<button class="action" @click="retry++">重试</button></div>
    <div v-else-if="!history" class="chart-empty" role="status">正在读取历史流水…</div>
    <template v-else>
      <div class="supply-split">
        <SupplyChart v-if="records.length > 1" :lines="lines" :labels="records.map(d => d.day.slice(5).replace('-', '/'))" :unit="row.unit"
          :description="`${row.label_zh}有 ${records.length} 天实存记录，低于安全库存 ${lowDays} 天。可展开每日流水查看。`"
          :notes="notes" />
        <div v-else class="flex min-h-40 flex-col items-center justify-center gap-2 rounded-lg bg-nanhu-paper px-4 text-center">
          <PackageOpen class="h-7 w-7 text-nanhu-jade" />
          <strong>目前只有今天的库存记录</strong>
          <p class="text-xs leading-5 text-nanhu-ink-muted">首次记录前的库存未知。累计两个有据可查的营业日后显示趋势。</p>
        </div>
        <aside class="supply-aside">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="font-semibold">{{ simulation ? '昨日结存' : '当前实存' }}</h3>
            <span class="supply-badge" :class="{ warn: lowDays }">低于安全量 {{ lowDays }} 天</span>
          </div>
          <div class="text-2xl font-semibold">{{ row.stock.toLocaleString('zh-CN') }} <span class="text-sm">{{ row.unit }}</span></div>
          <div class="supply-kv"><span>到货入库</span><b>{{ total('received') }} {{ row.unit }}</b></div>
          <div class="supply-kv"><span>领用出库 / 翻房扣减</span><b>{{ total('issued') }} / {{ total('turnover') }} {{ row.unit }}</b></div>
          <div v-if="simulation" class="supply-kv"><span>日均入住</span><b>{{ averageOccupied }} 间</b></div>
          <div v-else class="supply-kv"><span>建档与盘点调整</span><b>{{ signed(total('adjustment')) }} {{ row.unit }}</b></div>
          <div class="supply-kv"><span>有记录的天数</span><b>{{ records.length }} / {{ days }} 天</b></div>
        </aside>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-nanhu-ink-muted">
        <span>{{ simulation ? '期末库存 = 期初库存 + 到货 − 常规领用 − 翻房扣减。' : '无变动日沿用上次实存和安全量。领用含翻房补发，自动扣减单列。' }}</span>
        <button class="supply-text-link" :aria-expanded="expanded" @click="expanded = !expanded">
          每日流水（{{ total('moves') }} 笔）<ChevronDown class="h-3.5 w-3.5" :class="{ 'rotate-180': expanded }" />
        </button>
      </div>
      <div v-if="expanded" class="supply-day-table">
        <table class="w-full text-right text-xs">
          <thead><tr><th class="text-left">日期</th><th v-if="simulation">入住间数</th><th>收货</th><th>领用</th><th>翻房</th><th v-if="!simulation">调整</th><th>实存 / 安全</th></tr></thead>
          <tbody><tr v-for="d in [...records].reverse()" :key="d.day">
            <td class="text-left">{{ d.day.slice(5) }}</td><td v-if="simulation">{{ d.occupied }}</td><td>{{ d.received }}</td><td>{{ d.issued }}</td>
            <td>{{ d.turnover }}</td><td v-if="!simulation">{{ signed(d.adjustment) }}</td>
            <td :class="{ 'text-nanhu-cinnabar': d.stock! < d.safety! }">{{ d.stock }} / {{ d.safety }}</td>
          </tr></tbody>
        </table>
      </div>
    </template>
  </section>
</template>
