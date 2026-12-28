<script setup lang="ts">
import { computed, nextTick, reactive, ref } from 'vue'
import { Download, X } from 'lucide-vue-next'
import { api, formatApiError, type ConsumableForecast, type InventoryChange, type InventoryOperation, type PmsOverview } from '@/services/api'
import { showToast } from '@/composables/useBotState'

const props = defineProps<{ view: PmsOverview; disabled: boolean }>()
const emit = defineEmits<{ changed: [] }>()
const operations: Record<InventoryOperation, string> = { receive: '到货入库', issue: '领用出库', count: '库存盘点', settings: '调整参数' }
const shortagesOnly = ref(false)
const selected = ref<ConsumableForecast | null>(null)
const editor = ref<HTMLFormElement | null>(null)
const saving = ref(false)
const error = ref('')
const draft = reactive({ operation: 'receive' as InventoryOperation, quantity: 0, safety: 0, daily_bias: 0 })
const rows = computed(() => props.view.forecast.filter(f => !shortagesOnly.value || f.replenish_qty > 0))
const items = computed(() => Object.fromEntries(props.view.forecast.map(f => [f.item, f])))
const days = computed(() => props.view.plan || [])
const stale = computed(() => {
  const row = selected.value
  if (!row) return false
  const latest = items.value[row.item]
  return !latest || latest.revision !== row.revision || latest.base_demand.some((n, i) => n !== row.base_demand[i])
})
const preview = computed(() => {
  const f = selected.value
  if (!f) return null
  const amount = Number(draft.quantity)
  const stock = { receive: f.stock + amount, issue: f.stock - amount, count: amount, settings: f.stock }[draft.operation]
  const safety = draft.operation === 'settings' ? Number(draft.safety) : f.safety
  const bias = draft.operation === 'settings' ? Number(draft.daily_bias) : f.daily_bias
  const demand = f.base_demand.reduce((total, base) => total + Math.max(0, base + bias), 0)
  return { stock, demand, needed: Math.max(0, demand + safety - stock) }
})
async function edit(f: ConsumableForecast, op: InventoryOperation) {
  error.value = ''
  selected.value = f
  Object.assign(draft, { operation: op, quantity: op === 'receive' ? f.replenish_qty || 1 : op === 'count' ? f.stock : 1,
    safety: f.safety, daily_bias: f.daily_bias })
  await nextTick()
  editor.value?.scrollIntoView?.({ block: 'nearest' })
}
async function confirm() {
  const f = selected.value
  if (!f || saving.value || props.disabled || stale.value) return
  const body: InventoryChange = { operation: draft.operation, revision: f.revision }
  if (draft.operation === 'settings') {
    body.safety = draft.safety
    body.daily_bias = draft.daily_bias
  } else body.quantity = draft.quantity
  saving.value = true
  try {
    await api.changeInventory(f.item, body, props.view.source_revision)
    showToast(`${f.label_zh}已登记${operations[draft.operation]}，补货建议已更新`)
    selected.value = null
  } catch (err) {
    error.value = formatApiError(err)
    showToast(error.value, 'warn')
  } finally {
    saving.value = false
    emit('changed')
  }
}
function exportList() {
  const needed = props.view.forecast.filter(f => f.replenish_qty > 0)
  const table = [
    ['来源', '耗材', '单位', '现存', '安全库存', ...days.value.map(d => d.date), '三日合计', '首次低于安全库存', '建议补货'],
    ...needed.map(f => [props.view.stats.label, f.label_zh, f.unit, f.stock, f.safety, ...f.daily_demand,
      f.demand_3d, f.shortage_date, f.replenish_qty])
  ]
  const csv = table.map(row => row.map(cell => `"${String(cell ?? '').replaceAll('"', '""')}"`).join(',')).join('\n')
  const url = URL.createObjectURL(new Blob(['\uFEFF', csv], { type: 'text/csv;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  a.download = `${props.view.stats.label}-补货清单-${props.view.business_date}.csv`
  a.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
</script>

<template>
  <div class="space-y-4 p-3 sm:p-5">
    <div class="grid gap-2 sm:grid-cols-3">
      <div v-for="(d, i) in days" :key="d.date" class="flex flex-wrap items-center justify-between gap-1 rounded-lg bg-nanhu-mist px-3 py-2 text-xs text-nanhu-jade">
        <b>{{ ['今天', '明天', '后天'][i] }} · {{ d.date.slice(5) }}</b>
        <span>翻房 {{ d.turnovers }} 间 · 续住 {{ d.stayovers }} 间</span>
      </div>
    </div>
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <button class="filter" :aria-pressed="!shortagesOnly" @click="shortagesOnly = false">全部 {{ view.forecast.length }} 项</button>
        <button class="filter" :aria-pressed="shortagesOnly" @click="shortagesOnly = true">需补货 {{ view.stats.shortage_items }} 项</button>
      </div>
      <button class="action" :disabled="!view.stats.shortage_items || disabled || !!view.stats.sync_error" @click="exportList"><Download />导出补货清单</button>
    </div>
    <p v-if="view.stats.read_only" class="text-xs text-nanhu-gold-dark">外部房态沿用本地独立库存账。首次使用请先盘点库存并设置安全量。</p>
    <form v-if="selected && preview" ref="editor" class="scroll-mt-20 space-y-3 rounded-xl border border-nanhu-jade/30 bg-nanhu-paper p-4" @submit.prevent="confirm">
      <div class="flex items-center justify-between">
        <b>{{ selected.label_zh }} · 现存 {{ selected.stock }} {{ selected.unit }}</b>
        <button type="button" aria-label="关闭库存操作" :disabled="saving" @click="selected = null"><X class="h-4 w-4" /></button>
      </div>
      <div class="flex flex-wrap gap-1.5">
        <button v-for="(label, op) in operations" :key="op" type="button" class="filter" :aria-pressed="draft.operation === op" :disabled="saving" @click="edit(selected, op)">{{ label }}</button>
      </div>
      <div class="flex flex-wrap items-end gap-3">
        <template v-if="draft.operation === 'settings'">
          <label>安全库存<input v-model.number="draft.safety" type="number" step="1" min="0" max="1000000" required /></label>
          <label>每日修正量（可为负）<input v-model.number="draft.daily_bias" type="number" step="1" min="-1000000" max="1000000" required /></label>
        </template>
        <label v-else>{{ draft.operation === 'count' ? '实盘库存' : draft.operation === 'receive' ? '实际到货量' : '实际领用量' }}（{{ selected.unit }}）
          <input v-model.number="draft.quantity" data-testid="stock-quantity" type="number" step="1" :min="draft.operation === 'count' ? 0 : 1" :max="draft.operation === 'issue' ? selected.stock : 1000000" required />
        </label>
        <button class="action primary" data-testid="stock-confirm" :disabled="saving || disabled || !!stale || preview.stock < 0">{{ saving ? '登记中…' : `确认${operations[draft.operation]}` }}</button>
      </div>
      <p class="text-xs leading-5 text-nanhu-ink-muted">登记后库存 <b>{{ preview.stock }}</b>，3 日需求 <b>{{ preview.demand }}</b>，仍需补货 <b>{{ preview.needed }} {{ selected.unit }}</b>。{{ draft.operation === 'receive' ? '仅在实物到货后确认。' : '' }}</p>
      <p v-if="stale || error" role="alert" class="text-xs text-nanhu-cinnabar">{{ stale ? '库存或需求已变化，请重新选择耗材后核对数量。' : error }}</p>
    </form>
    <div class="overflow-x-auto">
      <table class="w-full whitespace-nowrap text-right text-xs tabular-nums sm:text-[13px]">
        <thead><tr><th class="text-left">客房耗材</th><th>现存 / 安全</th><th v-for="d in days" :key="d.date">{{ d.date.slice(5) }}</th><th>3 日合计</th><th>首次低于安全量</th><th>建议补货</th><th>库存操作</th></tr></thead>
        <tbody>
          <tr v-for="f in rows" :key="f.item" :class="selected?.item === f.item ? 'bg-nanhu-mist' : 'hover:bg-nanhu-paper'" :data-testid="`inventory-${f.item}`">
            <td class="text-left font-semibold">{{ f.label_zh }} <span class="font-normal text-nanhu-ink-muted">/ {{ f.unit }}</span></td>
            <td>{{ f.stock }} <span class="text-nanhu-ink-muted">/ {{ f.safety }}</span></td>
            <td v-for="(n, i) in f.daily_demand" :key="i" :title="`配额 ${f.base_demand[i]}，每日修正 ${f.daily_bias}`">{{ n }}</td>
            <td class="font-semibold">{{ f.demand_3d }}</td>
            <td :class="{ 'text-nanhu-cinnabar': f.shortage_date }">{{ f.shortage_date?.slice(5) || '—' }}</td>
            <td><b v-if="f.replenish_qty" class="rounded-md bg-nanhu-cinnabar-wash px-2 py-1 text-nanhu-cinnabar">+{{ f.replenish_qty }}</b><span v-else class="text-emerald-700">充足</span></td>
            <td><button class="action" :disabled="saving || disabled" :aria-label="`管理${f.label_zh}库存`" @click="edit(f, f.replenish_qty ? 'receive' : 'issue')">{{ f.replenish_qty ? '登记到货' : '管理库存' }}</button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="!rows.length" class="chart-empty">未来 3 日库存充足，暂无补货项</p>
    <p class="text-xs leading-5 text-nanhu-ink-muted">按房型计算翻房与续住用量，同房同日只计一次。每天加上修正量，最低为零。建议补货量为 3 日合计加安全库存，再减去现存量。预测不会自动扣减库存。</p>
    <details class="rounded-xl border border-nanhu-border p-3">
      <summary class="cursor-pointer font-semibold text-nanhu-jade">最近库存流水（{{ view.inventory_moves?.length || 0 }}）</summary>
      <p v-if="!view.inventory_moves?.length" class="mt-2 text-xs text-nanhu-ink-muted">暂无库存变更</p>
      <div v-for="m in view.inventory_moves" :key="m.id" class="mt-2 flex flex-wrap gap-2 border-t border-nanhu-border pt-2 text-xs">
        <span class="text-nanhu-ink-muted">{{ m.ts.replace('T', ' ').slice(0, 19) }}</span>
        <b>{{ items[m.item]?.label_zh }}</b>{{ operations[m.operation] }}
        <span v-if="m.operation === 'settings'">安全库存 {{ m.safety_before }} → {{ m.safety_after }}，每日修正 {{ m.bias_before }} → {{ m.bias_after }}</span>
        <span v-else>{{ m.stock_before }} → {{ m.stock_after }} {{ items[m.item]?.unit }}</span>
      </div>
    </details>
  </div>
</template>
