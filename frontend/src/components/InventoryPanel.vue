<script setup lang="ts">
import { computed, nextTick, reactive, ref } from 'vue'
import { Download, X } from 'lucide-vue-next'
import {
  api,
  formatApiError,
  type ConsumableForecast,
  type InventoryChange,
  type InventoryMove,
  type InventoryOperation,
  type PmsOverview,
  type PmsTask,
  type ScenarioPlanDay
} from '@/services/api'
import { showToast } from '@/composables/useBotState'
import { projectSupply, remainingDemand } from '@/services/supplyPreview'
import PurchasePanel from './PurchasePanel.vue'
import ConsumableCatalog from './ConsumableCatalog.vue'

const props = defineProps<{ view: PmsOverview; disabled: boolean; horizonDays?: number }>()
const emit = defineEmits<{ changed: []; horizonChange: [days: number]; openTasks: [] }>()
const manualOperations: Record<Exclude<InventoryOperation, 'checkout_deduct'>, string> = {
  receive: '到货入库',
  issue: '领用出库',
  count: '库存盘点',
  settings: '调整参数'
}
const allOperationLabels: Record<InventoryMove['operation'], string> = {
  ...manualOperations,
  checkout_deduct: '退房扣减',
  catalog_create: '新增耗材',
  catalog_update: '导入盘点',
  catalog_disable: '停用耗材',
  catalog_restore: '恢复耗材'
}
const horizonOptions = [3, 5, 7] as const
const shortagesOnly = ref(false)
const selected = ref<ConsumableForecast | null>(null)
const editor = ref<HTMLFormElement | null>(null)
const saving = ref(false)
const purchaseBusy = ref(false)
const purchases = ref<InstanceType<typeof PurchasePanel> | null>(null)
const purchaseSupported = computed(() => props.view.purchases_supported !== false && !!props.view.purchases)
const error = ref('')
const draft = reactive({
  operation: 'receive' as Exclude<InventoryOperation, 'checkout_deduct'>,
  quantity: 0,
  safety: 0,
  reorder_point: 0,
  par_level: 0,
  daily_bias: 0,
  ewma_enabled: true,
  reset_ewma: false,
  day: ''
})

const activeHorizon = computed(() => props.view.horizon_days ?? props.horizonDays ?? 3)
const isShortageOrReorder = (f: ConsumableForecast) =>
  f.replenish_qty > 0 || Boolean(f.reorder_triggered) || f.status === 'shortage' || f.status === 'reorder'
const rows = computed(() => props.view.forecast.filter(f => !shortagesOnly.value || isShortageOrReorder(f)))
const triggeredCount = computed(() => props.view.forecast.filter(isShortageOrReorder).length || props.view.stats.shortage_items)
const items = computed(() => Object.fromEntries(props.view.forecast.map(f => [f.item, f])))
const ledgerItems = computed(() => Object.fromEntries((props.view.catalog ?? props.view.forecast).map(f => [f.item, f])))

const scenarioDays = computed<ScenarioPlanDay[]>(() => {
  if (props.view.scenario_plan?.length) return props.view.scenario_plan
  return (props.view.plan || []).map(d => ({
    date: d.date,
    stayovers: d.stayovers,
    checkout_turnovers: d.turnovers,
    pre_arrivals: 0
  }))
})

const linkedTaskByItem = computed(() => {
  const map: Record<string, number> = {}
  for (const f of props.view.forecast) {
    if (f.replenishment_task_id) map[f.item] = f.replenishment_task_id
  }
  for (const order of props.view.replenishment_orders ?? []) {
    if (order.task_id) map[order.item] = order.task_id
  }
  for (const t of (props.view.tasks ?? []) as PmsTask[]) {
    if (t.task_type === 'consumables_replenish' && t.item && !['completed', 'cancelled'].includes(t.status)) {
      map[t.item] = t.id
    }
  }
  return map
})

const stale = computed(() => {
  const row = selected.value
  if (!row) return false
  const latest = items.value[row.item]
  const oldBase = row.base_demand ?? []
  const newBase = latest?.base_demand ?? []
  return !latest || draft.day !== props.view.business_date || latest.revision !== row.revision ||
    newBase.length !== oldBase.length || newBase.some((n, i) => n !== oldBase[i] || latest.manual_base?.[i] !== row.manual_base?.[i])
})

const settingsInvalid = computed(() =>
  draft.operation === 'settings' && draft.par_level > 0 && draft.reorder_point > draft.par_level
)

const preview = computed(() => {
  const f = selected.value
  if (!f) return null
  const amount = Number(draft.quantity)
  const stock = { receive: f.stock + amount, issue: f.stock - amount, count: amount, settings: f.stock }[draft.operation]
  const safety = draft.operation === 'settings' ? Number(draft.safety) : f.safety
  const bias = draft.operation === 'settings' ? Number(draft.daily_bias) : f.daily_bias
  const parLevel = draft.operation === 'settings' ? Number(draft.par_level) : (f.par_level ?? 0)
  const reorderPoint = draft.operation === 'settings' ? Number(draft.reorder_point) : (f.reorder_point ?? 0)
  const daily = remainingDemand(f, bias, draft.ewma_enabled && !draft.reset_ewma,
    draft.operation === 'issue' ? Math.max(0, amount) : 0)
  return projectSupply(f, daily, f.incoming_daily ?? [], stock, safety, parLevel, reorderPoint)
})

function calibration(f: ConsumableForecast): string {
  const n = f.ewma_samples ?? 0
  const min = f.ewma_min_days ?? 3
  if (!f.ewma_enabled) return `停用 · ${n} 天样本`
  if (n < min) return `采样 ${n}/${min} 天`
  return `×${(f.ewma_factor ?? 1).toFixed(2)} · ${n} 天样本`
}

function totalDemand(f: ConsumableForecast): number {
  return f.demand_horizon ?? f.demand_3d
}

function orderQty(f: ConsumableForecast): number {
  return f.recommended_order_qty ?? f.replenish_qty
}

function triggerLabel(reason?: string): string {
  switch (reason) {
    case 'below_safety':
      return '低于安全库存'
    case 'below_reorder_point':
      return '触及补货点'
    case 'projected_shortage':
      return '预测缺口'
    default:
      return ''
  }
}

async function edit(f: ConsumableForecast, op: Exclude<InventoryOperation, 'checkout_deduct'>, unlinked = false) {
  if (op === 'receive' && !unlinked && f.in_transit_qty && purchases.value) return purchases.value.review(f.item)
  purchases.value?.close()
  error.value = ''
  selected.value = f
  Object.assign(draft, {
    operation: op,
    quantity: op === 'receive' && !unlinked ? (orderQty(f) || 1) : op === 'count' ? f.stock : 1,
    safety: f.safety,
    reorder_point: f.reorder_point ?? 0,
    par_level: f.par_level ?? 0,
    daily_bias: f.daily_bias,
    ewma_enabled: f.ewma_enabled ?? true,
    reset_ewma: false,
    day: props.view.business_date
  })
  await nextTick()
  editor.value?.scrollIntoView?.({ block: 'nearest' })
}

function receive(item: string) {
  const row = items.value[item]
  if (row) return edit(row, 'receive')
}
defineExpose({ receive })

async function confirm() {
  const f = selected.value
  if (!f || saving.value || props.disabled || stale.value || settingsInvalid.value) return
  const body: InventoryChange = { operation: draft.operation, revision: f.revision }
  if (draft.operation === 'settings') {
    body.safety = draft.safety
    body.daily_bias = draft.daily_bias
    body.reorder_point = draft.reorder_point
    body.par_level = draft.par_level
    if (f.ewma_enabled !== undefined) body.ewma_enabled = draft.ewma_enabled
    if (draft.reset_ewma) body.reset_ewma = true
  } else {
    body.quantity = draft.quantity
    if (draft.operation === 'receive' && f.in_transit_qty) body.unlinked_receipt = true
  }
  saving.value = true
  try {
    await api.changeInventory(f.item, body, props.view.source_revision)
    showToast(`${f.label_zh}已登记${manualOperations[draft.operation]}，补货建议已更新`)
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
  const needed = props.view.forecast.filter(isShortageOrReorder)
  const table = [
    ['来源', '耗材', '单位', '现存', '补货触发点', '安全库存', '基准库存', '每日人工修正', 'EWMA 应用系数', '有效样本天数',
      '待收总量', '期内可抵', '逾期未收', '最近预计到货日', ...scenarioDays.value.flatMap(d => [`${d.date} 需求`, `${d.date} 预计到货`]),
      `${activeHorizon.value}日合计`, '首次低于安全库存', '最大缺口', '建议采购量'],
    ...needed.map(f => [
      props.view.stats.label,
      f.label_zh,
      f.unit,
      f.stock,
      f.reorder_point ?? '',
      f.safety,
      f.par_level ?? '',
      f.daily_bias,
      f.ewma_enabled && (f.ewma_samples ?? 0) >= (f.ewma_min_days ?? 3) ? f.ewma_factor : 1,
      f.ewma_samples ?? 0,
      f.in_transit_qty ?? 0,
      f.incoming_qty ?? 0,
      f.overdue_qty ?? 0,
      f.next_eta,
      ...scenarioDays.value.flatMap((_, i) => [f.daily_demand?.[i], f.incoming_daily?.[i] ?? 0]),
      totalDemand(f),
      f.shortage_date,
      f.replenish_qty,
      orderQty(f)
    ])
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
    <ConsumableCatalog v-if="view.catalog_supported && view.catalog && view.catalog_columns"
      :items="view.catalog" :columns="view.catalog_columns" :revision="view.source_revision"
      :disabled="disabled || saving || purchaseBusy" @changed="selected = null; emit('changed')" />
    <div v-if="scenarioDays.length" class="grid gap-2 sm:grid-cols-3 lg:grid-cols-4">
      <div v-for="(d, i) in scenarioDays" :key="d.date" class="flex flex-col gap-1 rounded-lg bg-nanhu-mist px-3 py-2 text-xs text-nanhu-jade">
        <div class="flex items-center justify-between font-semibold">
          <span>{{ ['今天', '明天', '后天'][i] || `第 ${i + 1} 天` }} · {{ d.date.slice(5) }}</span>
        </div>
        <div class="flex flex-wrap gap-x-2 gap-y-0.5 text-[11px] text-nanhu-ink-muted">
          <span>续住 <b class="text-nanhu-ink">{{ d.stayovers }}</b></span>
          <span>翻房 <b class="text-nanhu-ink">{{ d.checkout_turnovers }}</b></span>
          <span>预抵 <b class="text-nanhu-ink">{{ d.pre_arrivals }}</b></span>
        </div>
      </div>
    </div>

    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex flex-wrap items-center gap-2">
        <button class="filter" :aria-pressed="!shortagesOnly" @click="shortagesOnly = false">全部 {{ view.forecast.length }} 项</button>
        <button class="filter" :aria-pressed="shortagesOnly" @click="shortagesOnly = true">需补货 {{ triggeredCount }} 项</button>
        <div class="flex items-center gap-1 rounded-lg border border-nanhu-border bg-nanhu-paper px-2 py-1 text-xs" data-testid="horizon-selector">
          <span class="text-nanhu-ink-muted">预测周期</span>
          <button
            v-for="h in horizonOptions"
            :key="h"
            type="button"
            class="rounded px-2 py-0.5 text-xs font-medium transition"
            :class="activeHorizon === h ? 'bg-nanhu-jade text-white' : 'text-nanhu-ink-muted hover:text-nanhu-jade'"
            :data-testid="`horizon-${h}`"
            :aria-pressed="activeHorizon === h"
            :disabled="disabled"
            @click="emit('horizonChange', h)"
          >
            {{ h }} 天
          </button>
        </div>
      </div>
      <button class="action" :disabled="!triggeredCount || disabled || !!view.stats.sync_error" @click="exportList"><Download />导出补货清单</button>
    </div>


    <PurchasePanel v-if="purchaseSupported" ref="purchases" :view="view" :disabled="disabled || saving"
      @opening="selected = null" @busy="purchaseBusy = $event" @changed="emit('changed')" />

    <form v-if="selected && preview" ref="editor" class="scroll-mt-20 space-y-3 rounded-xl border border-nanhu-jade/30 bg-nanhu-paper p-4" @submit.prevent="confirm">
      <div class="flex items-center justify-between">
        <b>{{ selected.label_zh }} · 现存 {{ selected.stock }} {{ selected.unit }}</b>
        <button type="button" aria-label="关闭库存操作" :disabled="saving" @click="selected = null"><X class="h-4 w-4" /></button>
      </div>
      <div class="flex flex-wrap gap-1.5">
        <button v-for="(label, op) in manualOperations" :key="op" type="button" class="filter" :aria-pressed="draft.operation === op" :disabled="saving" @click="edit(selected, op)">{{ op === 'receive' && selected.in_transit_qty ? '按采购单收货' : label }}</button>
        <button v-if="purchaseSupported" type="button" class="filter" :disabled="saving || disabled || stale" @click="purchases?.register(selected)">登记在途</button>
        <button v-if="selected.in_transit_qty" type="button" class="filter" :aria-pressed="draft.operation === 'receive'"
          :disabled="saving || disabled || stale" @click="edit(selected, 'receive', true)">单外到货</button>
      </div>
      <div class="flex flex-wrap items-end gap-3">
        <template v-if="draft.operation === 'settings'">
          <label>安全库存<input v-model.number="draft.safety" data-testid="settings-safety" type="number" step="1" min="0" max="1000000" required /></label>
          <label>补货触发点<input v-model.number="draft.reorder_point" data-testid="settings-reorder" type="number" step="1" min="0" max="1000000" required /></label>
          <label>基准库存<input v-model.number="draft.par_level" data-testid="settings-par" type="number" step="1" min="0" max="1000000" required /></label>
          <label>每日修正量（可为负）<input v-model.number="draft.daily_bias" data-testid="settings-bias" type="number" step="1" min="-1000000" max="1000000" required /></label>
        </template>
        <label v-else>{{ draft.operation === 'count' ? '实盘库存' : draft.operation === 'receive' ? '实际到货量' : '实际领用量' }}（{{ selected.unit }}）
          <input v-model.number="draft.quantity" data-testid="stock-quantity" type="number" step="1" :min="draft.operation === 'count' ? 0 : 1" :max="draft.operation === 'issue' ? selected.stock : 1000000" required />
        </label>
        <button class="action primary" data-testid="stock-confirm" :disabled="saving || disabled || !!stale || preview.stock < 0 || settingsInvalid">{{ saving ? '登记中…' : draft.operation === 'receive' && selected.in_transit_qty ? '确认单外到货' : `确认${manualOperations[draft.operation]}` }}</button>
      </div>
      <p v-if="draft.operation === 'receive' && selected.in_transit_qty" class="text-xs text-nanhu-cinnabar">
        此次入库不冲减待收的 {{ selected.in_transit_qty }} {{ selected.unit }}。属于已登记采购的货物请点「按采购单收货」。
      </p>
      <div v-if="draft.operation === 'settings' && selected.ewma_enabled !== undefined" class="space-y-1.5 rounded-lg bg-white p-3 text-xs">
        <div class="flex flex-wrap items-center gap-3">
          <label class="!flex-row items-center"><input v-model="draft.ewma_enabled" type="checkbox" class="!h-4 !w-4" data-testid="ewma-enabled" />应用 EWMA 自适应校准</label>
          <span>{{ calibration(selected) }}<template v-if="selected.ewma_last_day"> · 最近样本 {{ selected.ewma_last_day }}</template></span>
          <label v-if="selected.ewma_samples" class="!flex-row items-center"><input v-model="draft.reset_ewma" type="checkbox" class="!h-4 !w-4" data-testid="ewma-reset" />保存时重置学习结果</label>
        </div>
        <p class="leading-5 text-nanhu-ink-muted">
          根据续住和预抵领用量逐日更新，满 {{ selected.ewma_min_days }} 个有效营业日后生效，最近一天权重 {{ Math.round((selected.ewma_alpha ?? 0.3) * 100) }}%。
          系数范围 0.5–1.5，人工修正另计。停用后继续采样。退房自动扣减、补发和盘点不参与。
        </p>
        <p v-if="selected.ewma_last_day">最近有效日定额 {{ selected.ewma_last_plan }}，实际领用 {{ selected.ewma_last_issued }} {{ selected.unit }}。</p>
        <p v-if="selected.issued_today">今日可比定额 {{ selected.ewma_today_plan }}，已领用 {{ selected.issued_today }} {{ selected.unit }}。{{ selected.ewma_today_excluded ? '本日样本已排除。' : '次日对账时更新系数。' }}</p>
        <p v-if="draft.reset_ewma" class="text-nanhu-cinnabar">将清除累计系数和样本数，保留原库存流水，从下一个有效营业日重新学习。</p>
      </div>
      <p class="text-xs leading-5 text-nanhu-ink-muted">
        登记后库存 <b>{{ preview.stock }}</b>，{{ activeHorizon }} 日需求 <b>{{ preview.demand }}</b>，仍需补货 <b>{{ preview.needed }} {{ selected.unit }}</b><template v-if="preview.recommended > preview.needed">（建议采购 {{ preview.recommended }} {{ selected.unit }}）</template>。{{ draft.operation === 'receive' ? '仅在实物到货后确认。' : '' }}
      </p>
      <p v-if="settingsInvalid" role="alert" class="text-xs text-nanhu-cinnabar">基准库存大于 0 时，补货触发点不可高于基准库存。</p>
      <p v-if="stale || error" role="alert" class="text-xs text-nanhu-cinnabar">{{ stale ? '库存或需求已变化，请重新选择耗材后核对数量。' : error }}</p>
    </form>

    <div class="overflow-x-auto">
      <table class="w-full whitespace-nowrap text-right text-xs tabular-nums sm:text-[13px]">
        <thead>
          <tr>
            <th class="text-left">客房耗材</th>
            <th>现存 / 触发 / 安全 / 基准</th>
            <th v-for="d in scenarioDays" :key="d.date">{{ d.date.slice(5) }}</th>
            <th>{{ activeHorizon }} 日合计</th>
            <th>期内到货 / 待收</th>
            <th>首次低于安全量</th>
            <th>建议补货</th>
            <th>关联补货单</th>
            <th>库存操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="f in rows" :key="f.item" :class="selected?.item === f.item ? 'bg-nanhu-mist' : 'hover:bg-nanhu-paper'" :data-testid="`inventory-${f.item}`">
            <td class="text-left">
              <div class="font-semibold">{{ f.label_zh }} <span class="font-normal text-nanhu-ink-muted">/ {{ f.unit }}</span></div>
              <div v-if="f.pending_issue" class="text-xs text-nanhu-cinnabar">翻房待补发 {{ f.pending_issue }} {{ f.unit }}</div>
              <div v-if="f.scenario_demand" class="text-[11px] font-normal text-nanhu-ink-muted">
                续住 {{ f.scenario_demand.stayover }} · 翻房 {{ f.scenario_demand.checkout_turnover }} · 预抵 {{ f.scenario_demand.pre_arrival }}
              </div>
              <button v-if="f.ewma_enabled !== undefined" class="text-[11px] text-nanhu-jade hover:underline" :disabled="disabled || saving || purchaseBusy"
                :data-testid="`ewma-${f.item}`" @click="edit(f, 'settings')">EWMA {{ calibration(f) }}</button>
            </td>
            <td>
              <span>{{ f.stock }}</span>
              <span class="text-nanhu-ink-muted"> / {{ f.reorder_point ?? '—' }} / {{ f.safety }} / {{ f.par_level ?? '—' }}</span>
            </td>
            <td v-for="(n, i) in (f.daily_demand ?? [])" :key="i" :title="`配额 ${f.base_demand?.[i] ?? n}，人工修正 ${f.daily_bias}，自适应 ${f.ewma_applied?.[i] ?? 0}${i === 0 ? `，今日常规领用 ${f.issued_today ?? 0}` : ''}`">
              {{ n }}<div v-if="f.incoming_daily?.[i]" class="text-[11px] text-nanhu-jade">到 {{ f.incoming_daily[i] }}</div>
            </td>
            <td class="font-semibold">{{ totalDemand(f) }}</td>
            <td>
              <button v-if="f.in_transit_qty" class="text-nanhu-jade hover:underline" :disabled="disabled || saving || purchaseBusy" @click="purchases?.review(f.item)">
                {{ f.incoming_qty }} / {{ f.in_transit_qty }}
                <span v-if="f.next_eta" class="block text-[11px]">预计 {{ f.next_eta.slice(5) }}</span>
                <span v-if="f.overdue_qty" class="block text-[11px] text-nanhu-cinnabar">逾期 {{ f.overdue_qty }}</span>
              </button>
              <span v-else class="text-nanhu-ink-muted">—</span>
            </td>
            <td :class="{ 'text-nanhu-cinnabar': f.shortage_date }">{{ f.shortage_date?.slice(5) || '—' }}</td>
            <td>
              <template v-if="orderQty(f) > 0 || isShortageOrReorder(f)">
                <b class="rounded-md bg-nanhu-cinnabar-wash px-2 py-1 text-nanhu-cinnabar">+{{ orderQty(f) }}</b>
                <div v-if="f.trigger_reason && f.trigger_reason !== 'ok'" class="mt-0.5 text-[10px] text-nanhu-ink-muted">
                  {{ triggerLabel(f.trigger_reason) }}<template v-if="f.replenish_qty > 0 && f.recommended_order_qty && f.recommended_order_qty !== f.replenish_qty"> · 缺口 +{{ f.replenish_qty }}</template>
                </div>
              </template>
              <span v-else class="text-emerald-700">{{ f.in_transit_qty ? '待收货' : '充足' }}</span>
            </td>
            <td>
              <button
                v-if="view.staff_tasks_supported !== false && linkedTaskByItem[f.item]"
                type="button"
                class="rounded-md bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-800 hover:underline"
                @click="emit('openTasks')"
              >
                补货单 #{{ linkedTaskByItem[f.item] }}
              </button>
              <span v-else class="text-nanhu-ink-muted">—</span>
            </td>
            <td>
              <div class="flex items-center justify-end gap-1">
                <button v-if="purchaseSupported" class="action" :data-testid="`order-${f.item}`" :disabled="saving || purchaseBusy || disabled" @click="purchases?.register(f)">登记在途</button>
                <button class="action" :disabled="saving || purchaseBusy || disabled" :aria-label="`管理${f.label_zh}库存`" @click="edit(f, orderQty(f) && !f.in_transit_qty ? 'receive' : 'issue')">{{ orderQty(f) && !f.in_transit_qty ? '登记到货' : '管理库存' }}</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="!view.forecast.length && view.catalog_supported" class="chart-empty">暂无启用的耗材。可从目录恢复品种，或新增耗材。</p>
    <p v-else-if="!rows.length" class="chart-empty">未来 {{ activeHorizon }} 日暂无新增补货需求</p>
    <p class="text-xs leading-5 text-nanhu-ink-muted">同房同日优先计算翻房用量，预抵只补差额。今日需求已扣除对应领用，翻房待补发优先核销。点击 EWMA 查看校准参数。已下单请登记在途，收货时选择原单。逾期或预测期外的到货不抵扣本期缺口。</p>
    <details class="rounded-xl border border-nanhu-border p-3">
      <summary class="cursor-pointer font-semibold text-nanhu-jade">最近库存流水（{{ view.inventory_moves?.length || 0 }}）</summary>
      <p v-if="!view.inventory_moves?.length" class="mt-2 text-xs text-nanhu-ink-muted">暂无库存变更</p>
      <div v-for="m in view.inventory_moves" :key="m.id" class="mt-2 flex flex-wrap gap-2 border-t border-nanhu-border pt-2 text-xs">
        <span class="text-nanhu-ink-muted">{{ m.ts.replace('T', ' ').slice(0, 19) }}</span>
        <b>{{ ledgerItems[m.item]?.label_zh || m.item }}</b>{{ allOperationLabels[m.operation] || m.operation }}
        <span v-if="m.purchase_id">采购单 #{{ m.purchase_id }}</span>
        <span v-if="m.operation === 'settings'">
          安全库存 {{ m.safety_before }} → {{ m.safety_after }}，每日修正 {{ m.bias_before }} → {{ m.bias_after }}
          <template v-if="m.reorder_before !== undefined && m.reorder_after !== undefined">，触发点 {{ m.reorder_before }} → {{ m.reorder_after }}</template>
          <template v-if="m.par_before !== undefined && m.par_after !== undefined">，基准 {{ m.par_before }} → {{ m.par_after }}</template>
        </span>
        <span v-else>{{ m.stock_before }} → {{ m.stock_after }} {{ ledgerItems[m.item]?.unit || '' }}</span>
      </div>
    </details>
  </div>
</template>
