<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import {
  ChartLine,
  ChartNoAxesCombined,
  ChevronDown,
  Download,
  FlaskConical,
  History,
  MoreHorizontal,
  PackagePlus,
  Plus,
  ScrollText,
  Search,
  SlidersHorizontal,
  Trash2,
  Upload,
  X
} from 'lucide-vue-next'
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
import { orderQty, projectSupply, remainingDemand, stockSeries } from '@/services/supplyPreview'
import PurchasePanel from './PurchasePanel.vue'
import ConsumableCatalog from './ConsumableCatalog.vue'
import InventoryTrend from './InventoryTrend.vue'
import InventoryHistory from './InventoryHistory.vue'
import ForecastValidation from './ForecastValidation.vue'
import SupplyDialog from './SupplyDialog.vue'
import PmsSlideDrawer from './PmsSlideDrawer.vue'
import './inventory.css'

const props = defineProps<{
  view: PmsOverview; disabled: boolean; horizonDays?: number; initialItem?: string; initialAnalysis?: string; initialDays?: number
}>()
const emit = defineEmits<{
  changed: []; horizonChange: [days: number]; openTasks: [item: string, id: number]
  changeSource: [simulation: boolean, item: string, analysis: string]
}>()
const manualOperations: Record<Exclude<InventoryOperation, 'checkout_deduct' | 'night_audit'>, string> = {
  receive: '到货入库',
  issue: '领用出库',
  count: '库存盘点',
  settings: '调整参数'
}
const allOperationLabels: Record<InventoryMove['operation'], string> = {
  ...manualOperations,
  checkout_deduct: '退房扣减',
  night_audit: '每日夜审核销',
  catalog_create: '新增耗材',
  catalog_update: '导入盘点',
  catalog_disable: '停用耗材',
  catalog_restore: '恢复耗材'
}
const horizonOptions = [3, 5, 7] as const
const analysisMode = ref<'stock' | 'history' | 'validation'>('stock')
const drawerOpen = ref(Boolean(
  props.initialItem
  || (props.initialAnalysis && props.initialAnalysis !== 'stock')
  || props.view.simulation
))
const moreOpen = ref(false)
const moreMenuRef = ref<HTMLElement | null>(null)
const ledgerDialogOpen = ref(false)
const catalogPanel = ref<InstanceType<typeof ConsumableCatalog> | null>(null)
const listPanel = ref<HTMLElement | null>(null)
const focus = ref(props.initialItem || '')
const search = ref('')
const scope = ref<'all' | 'short' | 'stockout' | 'incoming'>('all')
const selected = ref<ConsumableForecast | null>(null)
const saving = ref(false)
const purchaseBusy = ref(false)
const exporting = ref(false)
const simulation = computed(() => props.view.simulation)
const purchases = ref<InstanceType<typeof PurchasePanel> | null>(null)
const purchaseSupported = computed(() => !simulation.value && props.view.purchases_supported !== false && !!props.view.purchases)
const error = ref('')
const draft = reactive({
  operation: 'receive' as Exclude<InventoryOperation, 'checkout_deduct' | 'night_audit'>,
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
const locked = computed(() => props.disabled || saving.value || purchaseBusy.value)
const filters = computed(() => [
  { id: 'all', label: '全部', match: () => true },
  { id: 'short', label: '需补货', match: isShortageOrReorder },
  { id: 'stockout', label: '今日缺货', match: (f: ConsumableForecast) => f.stockout_date === props.view.business_date },
  { id: 'incoming', label: '在途与逾期', match: (f: ConsumableForecast) => Boolean(f.in_transit_qty || f.overdue_qty) }
] as const)
const totals = computed(() => filters.value.map(f => ({ ...f, count: props.view.forecast.filter(f.match).length })))
const triggeredCount = computed(() => props.view.forecast.filter(isShortageOrReorder).length)
const urgentCount = computed(() => totals.value.find(f => f.id === 'stockout')!.count)
const incomingCount = computed(() => totals.value.find(f => f.id === 'incoming')!.count)
const overdueCount = computed(() => props.view.forecast.filter(f => Boolean(f.overdue_qty)).length)
const sorted = computed(() => [...props.view.forecast].sort((a, b) =>
  Number(!!b.overdue_qty) - Number(!!a.overdue_qty) ||
  Number(isShortageOrReorder(b)) - Number(isShortageOrReorder(a)) ||
  (a.shortage_date || '9999').localeCompare(b.shortage_date || '9999')))
const rows = computed(() => {
  const filter = filters.value.find(f => f.id === scope.value)!
  const query = search.value.trim().toLowerCase()
  return sorted.value.filter(f => filter.match(f) && `${f.label_zh} ${f.item}`.toLowerCase().includes(query))
})
const items = computed(() => Object.fromEntries(props.view.forecast.map(f => [f.item, f])))

watch(() => props.initialItem, item => {
  if (item && items.value[item]) {
    focus.value = item
    drawerOpen.value = true
  }
})
watch(() => props.initialAnalysis, value => {
  if (value === 'history' && props.view.inventory_history_supported) {
    analysisMode.value = 'history'
    drawerOpen.value = true
  } else if (value === 'validation' && props.view.validation_supported) {
    analysisMode.value = 'validation'
    drawerOpen.value = true
  } else {
    analysisMode.value = 'stock'
  }
}, { immediate: true })
watch(simulation, sim => {
  if (sim) drawerOpen.value = true
})
watch(sorted, list => {
  if (!list.some(f => f.item === focus.value)) {
    focus.value = simulation.value && list.some(f => f.item === 'water') ? 'water' : list[0]?.item || ''
  }
}, { immediate: true })

const focused = computed<ConsumableForecast | undefined>(() => items.value[focus.value])

function inspect(item: string, mode?: 'stock' | 'history' | 'validation') {
  focus.value = item
  if (mode) analysisMode.value = mode
  drawerOpen.value = true
}

function stockBarInfo(f: ConsumableForecast): { pct: number; tone: 'risk' | 'warn' | 'ok' } {
  const denom = Math.max(f.par_level || 0, f.safety * 2, f.stock, 1)
  const pct = Math.max(4, Math.min(100, Math.round((Math.max(0, f.stock) / denom) * 100)))
  if (f.safety > 0 && f.stock < f.safety) return { pct, tone: 'risk' }
  if (f.stockout_date === props.view.business_date || f.shortage_date === props.view.business_date) return { pct, tone: 'risk' }
  if (isShortageOrReorder(f) || (f.reorder_point && f.stock <= f.reorder_point)) return { pct, tone: 'warn' }
  return { pct, tone: 'ok' }
}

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

function daysOfSupply(f: ConsumableForecast): number | null {
  const dailyAvg = totalDemand(f) / Math.max(1, activeHorizon.value)
  if (!Number.isFinite(dailyAvg) || dailyAvg <= 0) return null
  return Math.max(0, f.stock / dailyAvg)
}

async function removeFocusedItem() {
  const f = focused.value
  if (!f || locked.value || simulation.value) return
  const meta = ledgerItems.value[f.item]
  const isCustom = Boolean(meta && 'origin' in meta && meta.origin === '自定义')
  const msg = isCustom
    ? `确认永久删除自定义耗材「${f.label_zh}」？将同时清除其历史记录，不可恢复。`
    : `确认停用内置耗材「${f.label_zh}」？停用后将移出清单与预测，可随时在「更多操作 → 管理 / 删除耗材」恢复。`
  if (!window.confirm(msg)) return
  saving.value = true
  try {
    if (isCustom && meta && 'origin' in meta) {
      await api.deleteCatalogItem(meta, props.view.source_revision)
      showToast(`已永久删除「${f.label_zh}」`)
    } else {
      await api.setCatalogActive(
        (meta && 'origin' in meta ? meta : { ...f, active: true, origin: '内置', stayover: null, checkout_turnover: null, pre_arrival: null }) as any,
        false,
        props.view.source_revision
      )
      showToast(`已停用「${f.label_zh}」`)
    }
    drawerOpen.value = false
    emit('changed')
  } catch (err) {
    showToast(formatApiError(err), 'warn')
  } finally {
    saving.value = false
  }
}

function triggerLabel(reason?: string): string {
  switch (reason) {
    case 'below_safety':
      return '低于安全'
    case 'below_reorder_point':
      return '触及触发点'
    case 'projected_shortage':
      return '预测缺口'
    default:
      return ''
  }
}

function edit(f: ConsumableForecast, op: Exclude<InventoryOperation, 'checkout_deduct'>, unlinked = false) {
  if (simulation.value) return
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
}

async function receive(item: string) {
  const row = items.value[item]
  if (!row) return
  focus.value = item
  await nextTick()
  edit(row, 'receive')
}
defineExpose({ receive })

async function confirm() {
  const f = selected.value
  if (!f || simulation.value || saving.value || props.disabled || stale.value || settingsInvalid.value) return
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
  moreOpen.value = false
  const needed = sorted.value.filter(isShortageOrReorder)
  const table = [
    ['来源', '耗材', '单位', '现存', '补货触发点', '安全库存', '基准库存', '每日人工修正', '用量自动校准系数', '有效样本天数',
      '待收总量', '期内可抵', '逾期未收', '最近预计到货日', ...scenarioDays.value.flatMap(d => [`${d.date} 需求`, `${d.date} 预计到货`, `${d.date} 日末净库存`]),
      `${activeHorizon.value}日合计`, '首次低于安全库存', '首次无法满足需求', '最大缺口', '按原交期建议采购量',
      '建议提前量', '协调后另购量', '建议调整到货日及数量（试算）'],
    ...needed.map(f => {
      const closing = stockSeries(f)
      return [
        props.view.stats.label, f.label_zh, f.unit, f.stock, f.reorder_point ?? '', f.safety, f.par_level ?? '',
        f.daily_bias, f.ewma_enabled && (f.ewma_samples ?? 0) >= (f.ewma_min_days ?? 3) ? f.ewma_factor : 1,
        f.ewma_samples ?? 0, f.in_transit_qty ?? 0, f.incoming_qty ?? 0, f.overdue_qty ?? 0, f.next_eta,
        ...scenarioDays.value.flatMap((_, i) => [f.daily_demand?.[i], f.incoming_daily?.[i] ?? 0, closing[i]]),
        totalDemand(f), f.shortage_date, f.stockout_date, f.replenish_qty, orderQty(f),
        f.advance_plan?.advance_qty ?? 0, f.advance_plan?.order_qty ?? orderQty(f),
        f.advance_plan?.moves.map(m => `${m.from_date} → ${m.to_date} 到货 ${m.quantity}`).join(' / ')
      ]
    })
  ]
  const csv = table.map(row => row.map(cell => `"${String(cell ?? '').replaceAll('"', '""')}"`).join(',')).join('\n')
  download(new Blob(['\uFEFF', csv], { type: 'text/csv;charset=utf-8' }),
    `${props.view.stats.label}-补货清单-${props.view.business_date}-${activeHorizon.value}日.csv`)
}

async function exportSimulation() {
  if (!simulation.value || exporting.value) return
  exporting.value = true
  const { start, end } = simulation.value
  try {
    const blob = await api.exportSupplySimulation(props.view.source_revision)
    download(blob, `耗材每日模拟-${start}至${end}.csv`)
  } catch (err) { showToast(formatApiError(err), 'warn') }
  finally { exporting.value = false }
}

function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  a.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function openCatalog(mode: 'list' | 'add' | 'import') {
  moreOpen.value = false
  catalogPanel.value?.open(mode)
}

function openLedgerInfo() {
  moreOpen.value = false
  ledgerDialogOpen.value = true
}

function toggleSimulation(next: boolean) {
  moreOpen.value = false
  if (next && !simulation.value) emit('changeSource', true, focus.value, analysisMode.value === 'stock' ? 'history' : analysisMode.value)
  else if (!next && simulation.value) emit('changeSource', false, focus.value, analysisMode.value)
}

function handleDocumentClick(event: MouseEvent) {
  if (!moreOpen.value) return
  const target = event.target as Node | null
  if (moreMenuRef.value && target && !moreMenuRef.value.contains(target)) {
    moreOpen.value = false
  }
}

function handleDocumentKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && moreOpen.value) {
    moreOpen.value = false
  }
}

watch(moreOpen, isOpen => {
  if (typeof window === 'undefined') return
  if (isOpen) {
    window.addEventListener('click', handleDocumentClick, true)
    window.addEventListener('keydown', handleDocumentKeydown)
  } else {
    window.removeEventListener('click', handleDocumentClick, true)
    window.removeEventListener('keydown', handleDocumentKeydown)
  }
})

onBeforeUnmount(() => {
  if (typeof window === 'undefined') return
  window.removeEventListener('click', handleDocumentClick, true)
  window.removeEventListener('keydown', handleDocumentKeydown)
})
</script>

<template>
  <div class="supply-workspace tabular-nums">
    <!-- Simulation banner -->
    <div v-if="simulation" class="supply-simulation-note" role="note">
      <div class="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span class="inline-flex items-center gap-1.5 font-semibold"><FlaskConical class="h-3.5 w-3.5" />每日模拟</span>
        <span>{{ simulation.start }} 至 {{ simulation.end }} · {{ simulation.days }} 天</span>
        <span>今日预计入住 {{ simulation.occupied }} / {{ view.stats.total_rooms }} 间</span>
        <span class="text-[#527091]">不影响当前账本</span>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <button class="action !min-h-7 !py-1" :disabled="locked || exporting" data-testid="simulation-export" @click="exportSimulation">
          <Download />{{ exporting ? '正在导出…' : `导出 ${simulation.days} 天模拟数据` }}
        </button>
        <div class="inline-flex" aria-label="耗材数据来源" role="group">
          <button class="action !min-h-7 !py-1" :disabled="locked" @click="toggleSimulation(false)">返回当前账本</button>
        </div>
      </div>
    </div>

    <!-- 4 Supply KPI Cards (also act as scope filters) -->
    <section class="grid grid-cols-2 gap-2.5 lg:grid-cols-4" aria-label="耗材核心统计">
      <button type="button" data-testid="scope-all" :aria-pressed="scope === 'all'" class="supply-kpi" :class="{ active: scope === 'all' }" @click="scope = 'all'">
        <span>启用耗材</span>
        <strong>{{ view.forecast.length }} 项</strong>
        <small>未来 {{ activeHorizon }} 天预测</small>
      </button>
      <button type="button" data-testid="scope-short" :aria-pressed="scope === 'short'" class="supply-kpi" :class="{ active: scope === 'short' }" @click="scope = 'short'">
        <span>需补货</span>
        <strong :class="{ '!text-amber-700': triggeredCount > 0 }">{{ triggeredCount }} 项</strong>
        <small>{{ triggeredCount ? '待采购或调拨' : '库存良好' }}</small>
      </button>
      <button type="button" data-testid="scope-stockout" :aria-pressed="scope === 'stockout'" class="supply-kpi" :class="{ active: scope === 'stockout' }" @click="scope = 'stockout'">
        <span>今日缺货</span>
        <strong :class="{ '!text-nanhu-cinnabar': urgentCount > 0 }">{{ urgentCount }} 项</strong>
        <small>{{ urgentCount ? '需立即协调' : '今日充足' }}</small>
      </button>
      <button type="button" data-testid="scope-incoming" :aria-pressed="scope === 'incoming'" class="supply-kpi" :class="{ active: scope === 'incoming' }" @click="scope = 'incoming'">
        <span>在途与逾期</span>
        <strong :class="{ '!text-nanhu-cinnabar': overdueCount > 0 }">{{ incomingCount }} 项</strong>
        <small><template v-if="overdueCount">含逾期 {{ overdueCount }} 项</template><template v-else>按到货日抵扣</template></small>
      </button>
    </section>

    <!-- Single-row compact toolbar -->
    <div class="supply-toolbar">
      <div class="flex flex-wrap items-center gap-2">
        <div class="supply-switch" role="group" aria-label="预测周期" data-testid="horizon-selector">
          <button v-for="h in horizonOptions" :key="h" type="button" :data-testid="`horizon-${h}`" :aria-pressed="activeHorizon === h"
            :disabled="locked" @click="emit('horizonChange', h)">{{ h }} 天</button>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <div class="relative max-w-full">
          <Search class="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-nanhu-ink-muted" />
          <input v-model="search" type="search" aria-label="搜索补货清单" class="h-9 w-56 rounded-lg border border-nanhu-border bg-white !pl-8 text-xs sm:w-60" :class="search ? '!pr-7' : '!pr-3'" placeholder="搜索耗材名称或编码" />
          <button v-if="search" aria-label="清空耗材搜索" class="absolute right-1 top-1.5 p-1 text-nanhu-ink-muted hover:text-nanhu-ink" @click="search = ''"><X class="h-3.5 w-3.5" /></button>
        </div>

        <PurchasePanel v-if="purchaseSupported" ref="purchases" :view="view" :disabled="disabled || saving"
          @opening="selected = null" @busy="purchaseBusy = $event" @changed="emit('changed')" />

        <div ref="moreMenuRef" class="relative">
          <button
            type="button"
            class="action h-9"
            data-testid="supply-more-menu"
            :aria-expanded="moreOpen"
            aria-haspopup="menu"
            @click="moreOpen = !moreOpen"
          >
            <MoreHorizontal class="h-4 w-4" />更多操作<ChevronDown class="h-3.5 w-3.5 transition" :class="{ 'rotate-180': moreOpen }" />
          </button>
          <div
            v-if="moreOpen"
            role="menu"
            class="supply-menu"
          >
            <template v-if="!simulation && view.catalog_supported && view.catalog && view.catalog_columns">
              <button type="button" role="menuitem" data-testid="catalog-add" :disabled="locked" @click="openCatalog('add')">
                <Plus class="h-3.5 w-3.5" />新增耗材
              </button>
              <button type="button" role="menuitem" data-testid="catalog-manage" :disabled="locked" @click="openCatalog('list')">
                <Trash2 class="h-3.5 w-3.5" />管理 / 删除耗材
              </button>
              <button type="button" role="menuitem" data-testid="catalog-import" :disabled="locked" @click="openCatalog('import')">
                <Upload class="h-3.5 w-3.5" />导入 CSV
              </button>
              <hr class="my-1 border-nanhu-border" />
            </template>
            <button type="button" role="menuitem" :disabled="!triggeredCount || locked || !!view.stats.sync_error" @click="exportList">
              <Download class="h-3.5 w-3.5" />导出补货清单
            </button>
            <button type="button" role="menuitem" @click="openLedgerInfo">
              <ScrollText class="h-3.5 w-3.5" />最近库存流水（{{ view.inventory_moves?.length || 0 }}）
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- Hidden-trigger catalog dialogs -->
    <ConsumableCatalog
      v-if="!simulation && view.catalog_supported && view.catalog && view.catalog_columns"
      ref="catalogPanel"
      hide-triggers
      :items="view.catalog"
      :columns="view.catalog_columns"
      :revision="view.source_revision"
      :disabled="locked"
      @changed="selected = null; emit('changed')"
    />

    <!-- Lean 6-column commercial supply table -->
    <section ref="listPanel" class="supply-list" aria-label="补货清单">
      <div v-if="rows.length" class="overflow-x-auto rounded-xl border border-nanhu-border bg-white">
        <table class="supply-table" aria-label="耗材库存和补货建议">
          <thead>
            <tr>
              <th>耗材名称</th>
              <th>现存 / 安全量</th>
              <th>未来 {{ activeHorizon }} 日需求</th>
              <th>在途 / 预计到货</th>
              <th>补货建议</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="f in rows"
              :key="f.item"
              :data-testid="`inventory-${f.item}`"
              :class="{ 'supply-current': drawerOpen && focus === f.item }"
              class="cursor-pointer transition"
              @click="inspect(f.item)"
            >
              <td class="supply-name">
                <button
                  type="button"
                  :aria-pressed="drawerOpen && focus === f.item"
                  :aria-label="`分析${f.label_zh}`"
                  @click.stop="inspect(f.item)"
                >
                  {{ f.label_zh }} <span>/ {{ f.unit }}</span>
                </button>
                <span v-if="f.pending_issue" class="ml-1.5 inline-flex items-center rounded bg-rose-50 px-1.5 py-0.5 text-[10px] font-semibold text-nanhu-cinnabar">
                  待补发 {{ f.pending_issue }}
                </span>
              </td>
              <td data-label="现存 / 安全量">
                <div class="inline-flex flex-col items-end gap-0.5 max-[820px]:items-start">
                  <span><b>{{ f.stock }}</b> <span class="text-nanhu-ink-muted">/ {{ f.safety }}</span></span>
                  <span class="supply-bar" aria-hidden="true">
                    <i :class="stockBarInfo(f).tone" :style="{ width: `${stockBarInfo(f).pct}%` }"></i>
                  </span>
                  <span v-if="daysOfSupply(f) !== null" class="text-[10px]" :class="(daysOfSupply(f) ?? 99) < 3 ? 'font-semibold text-nanhu-cinnabar' : 'text-nanhu-ink-muted'">
                    约撑 {{ daysOfSupply(f)!.toFixed(1) }} 天
                  </span>
                </div>
              </td>
              <td :data-label="`未来 ${activeHorizon} 日需求`">
                <b>{{ totalDemand(f) }}</b>
              </td>
              <td data-label="在途 / 预计到货">
                <button
                  v-if="f.in_transit_qty && !simulation"
                  type="button"
                  class="text-right font-medium text-nanhu-jade hover:underline max-[820px]:text-left"
                  :disabled="locked"
                  @click.stop="purchases?.review(f.item)"
                >
                  待收 {{ f.in_transit_qty }}
                  <small v-if="f.overdue_qty" class="!text-nanhu-cinnabar">逾期 {{ f.overdue_qty }}</small>
                  <small v-else-if="f.next_eta">预计 {{ f.next_eta.slice(5) }}</small>
                </button>
                <span v-else-if="f.in_transit_qty">
                  待收 {{ f.in_transit_qty }}
                  <small v-if="f.overdue_qty" class="!text-nanhu-cinnabar">逾期 {{ f.overdue_qty }}</small>
                  <small v-else-if="f.next_eta">预计 {{ f.next_eta.slice(5) }}</small>
                </span>
                <span v-else class="text-nanhu-ink-muted">—</span>
              </td>
              <td class="supply-qty" data-label="补货建议">
                <template v-if="f.advance_plan">
                  <span class="font-semibold text-nanhu-jade">可提前 {{ f.advance_plan.advance_qty }}</span>
                  <small>另购 {{ f.advance_plan.order_qty }}</small>
                </template>
                <template v-else-if="orderQty(f) > 0">
                  <b class="text-[14px] text-nanhu-cinnabar">+{{ orderQty(f) }} {{ f.unit }}</b>
                  <small>{{ triggerLabel(f.trigger_reason) }}</small>
                </template>
                <span v-else class="supply-badge">{{ f.in_transit_qty ? '待收货' : '充足' }}</span>
              </td>
              <td class="supply-actions">
                <button
                  type="button"
                  class="action !min-h-7 !px-2.5 !py-1 !text-xs"
                  :data-testid="`inspect-${f.item}`"
                  @click.stop="inspect(f.item)"
                >
                  查看与处理
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else-if="!view.forecast.length" class="chart-empty">暂无启用的耗材，可在「更多操作 → 新增耗材」中添加。</p>
      <p v-else class="chart-empty">没有符合条件的耗材 <button type="button" class="action" @click="search = ''; scope = 'all'">清除筛选</button></p>
    </section>

    <!-- Right-side Detail Analysis & Action Drawer -->
    <PmsSlideDrawer
      :open="drawerOpen && Boolean(focused)"
      wide
      :title="focused ? `${focused.label_zh}（${focused.unit}）` : '耗材分析'"
      :subtitle="focused ? `现存 ${focused.stock} / 安全 ${focused.safety} ${focused.unit} · 未来 ${activeHorizon} 日需求 ${totalDemand(focused)} ${focused.unit}` : ''"
      testid="supply-detail-drawer"
      @close="drawerOpen = false"
    >
      <template v-if="focused" #header-extra>
        <div class="flex flex-wrap items-center gap-2 pt-1.5 text-xs">
          <select v-model="focus" aria-label="分析耗材" class="supply-item-select" data-testid="supply-item">
            <option v-for="f in view.forecast" :key="f.item" :value="f.item">{{ f.label_zh }}（{{ f.unit }}）</option>
          </select>
          <span v-if="focused.scenario_demand" class="rounded-md bg-nanhu-paper px-2 py-1 text-[11px] text-nanhu-ink-muted">
            续住 {{ focused.scenario_demand.stayover }} · 翻房 {{ focused.scenario_demand.checkout_turnover }} · 预抵 {{ focused.scenario_demand.pre_arrival }}
          </span>
          <button
            v-if="!simulation && focused.ewma_enabled !== undefined"
            type="button"
            class="rounded-md border border-nanhu-border bg-white px-2 py-1 text-[11px] font-medium text-nanhu-jade hover:border-nanhu-jade"
            :disabled="locked"
            :data-testid="`ewma-${focused.item}`"
            @click="edit(focused, 'settings')"
          >
            自动校准 · {{ calibration(focused) }}
          </button>
          <button
            v-if="!simulation && view.staff_tasks_supported !== false && linkedTaskByItem[focused.item]"
            type="button"
            class="rounded-md bg-nanhu-mist px-2 py-1 text-[11px] font-semibold text-nanhu-jade hover:underline"
            @click="emit('openTasks', focused.label_zh, linkedTaskByItem[focused.item])"
          >
            补货单 #{{ linkedTaskByItem[focused.item] }}
          </button>
        </div>
      </template>

      <div v-if="focused" class="supply-drawer-body space-y-4">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-nanhu-border pb-0">
          <div class="supply-navigation" role="group" aria-label="分析视图">
            <button :aria-pressed="analysisMode === 'stock'" data-testid="view-trend" @click="analysisMode = 'stock'"><ChartLine />库存趋势</button>
            <button v-if="view.inventory_history_supported" :aria-pressed="analysisMode === 'history'" data-testid="view-history"
              @click="analysisMode = 'history'"><History />库存回顾</button>
            <button v-if="view.validation_supported" :aria-pressed="analysisMode === 'validation'" data-testid="view-validation"
              @click="analysisMode = 'validation'"><ChartNoAxesCombined />预测效果验证</button>
          </div>
          <div v-if="analysisMode === 'stock'" class="supply-switch mb-2" role="group" aria-label="预测周期切换">
            <button v-for="h in horizonOptions" :key="h" type="button" :aria-pressed="activeHorizon === h"
              :disabled="locked" @click="emit('horizonChange', h)">{{ h }} 天</button>
          </div>
        </div>

        <InventoryTrend v-if="analysisMode === 'stock'" :row="focused" :days="scenarioDays" :horizon="activeHorizon"
          :task-horizon="view.task_horizon_days" :can-purchase="purchaseSupported" :locked="locked" :read-only="!!simulation"
          @settings="edit(focused, 'settings')" @order="purchases?.register(focused)" @review="purchases?.review(focused.item)" />
        <InventoryHistory v-else-if="analysisMode === 'history'" :row="focused" :today="simulation?.end ?? view.business_date"
          :revision="view.source_revision" :simulation="!!simulation" :initial-days="initialDays" />
        <ForecastValidation v-else :row="focused" :today="view.business_date" :revision="view.source_revision"
          :simulation="!!simulation" :initial-days="initialDays" :allow-example="!!view.validation_example && !simulation"
          :has-daily-simulation="!!view.simulation_supported" />
      </div>

      <template v-if="focused && !simulation" #footer>
        <div class="flex flex-wrap items-center justify-between gap-2">
          <button
            v-if="view.catalog_supported"
            type="button"
            class="action !border-rose-200 !text-nanhu-cinnabar hover:!bg-rose-50"
            :disabled="locked"
            :data-testid="`remove-${focused.item}`"
            @click="removeFocusedItem"
          >
            <Trash2 />{{ (ledgerItems[focused.item] && 'origin' in ledgerItems[focused.item] && (ledgerItems[focused.item] as any).origin === '自定义') ? '删除耗材' : '停用耗材' }}
          </button>
          <span v-else />
          <div class="flex flex-wrap items-center gap-2">
            <button
              v-if="purchaseSupported"
              type="button"
              class="action"
              :data-testid="`order-${focused.item}`"
              :disabled="locked"
              @click="purchases?.register(focused)"
            >
              <PackagePlus />登记在途
            </button>
            <button
              type="button"
              class="action"
              :disabled="locked"
              @click="edit(focused, 'settings')"
            >
              <SlidersHorizontal />调整参数
            </button>
            <button
              type="button"
              class="action primary"
              :disabled="locked"
              :aria-label="`管理${focused.label_zh}库存`"
              @click="edit(focused, orderQty(focused) && !focused.in_transit_qty ? 'receive' : 'issue')"
            >
              管理库存
            </button>
          </div>
        </div>
      </template>
    </PmsSlideDrawer>

    <!-- Inventory operation dialog (floats above drawer) -->
    <SupplyDialog v-if="selected && preview" :title="`${selected.label_zh} · 库存管理`" :busy="saving" @close="selected = null">
      <form class="supply-editor space-y-4" @submit.prevent="confirm">
        <b>{{ selected.label_zh }} · 现存 {{ selected.stock }} {{ selected.unit }}</b>
        <div class="flex flex-wrap gap-1.5">
          <button v-for="(label, op) in manualOperations" :key="op" type="button" class="filter" :aria-pressed="draft.operation === op" :disabled="saving" @click="edit(selected, op)">{{ op === 'receive' && selected.in_transit_qty ? '按采购单收货' : label }}</button>
          <button v-if="purchaseSupported" type="button" class="filter" :disabled="saving || disabled || stale" @click="purchases?.register(selected)">登记在途</button>
          <button v-if="selected.in_transit_qty" type="button" class="filter" :aria-pressed="draft.operation === 'receive'"
            :disabled="saving || disabled || stale" @click="edit(selected, 'receive', true)">单外到货</button>
        </div>
        <div class="supply-fields">
          <template v-if="draft.operation === 'settings'">
            <label>安全库存<input v-model.number="draft.safety" data-testid="settings-safety" type="number" step="1" min="0" max="1000000" required /></label>
            <label>补货触发点<input v-model.number="draft.reorder_point" data-testid="settings-reorder" type="number" step="1" min="0" max="1000000" required /></label>
            <label>基准库存<input v-model.number="draft.par_level" data-testid="settings-par" type="number" step="1" min="0" max="1000000" required /></label>
            <label>每日修正量（可为负）<input v-model.number="draft.daily_bias" data-testid="settings-bias" type="number" step="1" min="-1000000" max="1000000" required /></label>
          </template>
          <label v-else>{{ draft.operation === 'count' ? '实盘库存' : draft.operation === 'receive' ? '实际到货量' : '实际领用量' }}（{{ selected.unit }}）
            <input v-model.number="draft.quantity" data-testid="stock-quantity" type="number" step="1" :min="draft.operation === 'count' ? 0 : 1" :max="draft.operation === 'issue' ? selected.stock : 1000000" required />
          </label>
        </div>
        <p v-if="draft.operation === 'receive' && selected.in_transit_qty" class="text-xs text-nanhu-cinnabar">
          此次入库不冲减待收的 {{ selected.in_transit_qty }} {{ selected.unit }}。属于已登记采购的货物请点「按采购单收货」。
        </p>
        <div v-if="draft.operation === 'settings' && selected.ewma_enabled !== undefined" class="space-y-1.5 rounded-lg bg-white p-3 text-xs">
          <div class="flex flex-wrap items-center gap-3">
            <label class="!flex-row items-center"><input v-model="draft.ewma_enabled" type="checkbox" class="!h-4 !w-4" data-testid="ewma-enabled" />启用用量自动校准</label>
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
          登记后库存 <b>{{ preview.stock }}</b>，{{ activeHorizon }} 日需求 <b>{{ preview.demand }}</b>，按原交期仍需补货 <b>{{ preview.needed }} {{ selected.unit }}</b><template v-if="preview.recommended > preview.needed">（建议采购 {{ preview.recommended }} {{ selected.unit }}）</template>。{{ draft.operation === 'receive' ? '仅在实物到货后确认。' : '' }}
        </p>
        <p v-if="settingsInvalid" role="alert" class="text-xs text-nanhu-cinnabar">基准库存大于 0 时，补货触发点不可高于基准库存。</p>
        <p v-if="stale || error" role="alert" class="text-xs text-nanhu-cinnabar">{{ stale ? '库存或需求已变化，请重新选择耗材后核对数量。' : error }}</p>
        <div class="flex justify-end gap-2 border-t border-nanhu-border pt-3">
          <button type="button" class="action" :disabled="saving" @click="selected = null">取消</button>
          <button class="action primary" data-testid="stock-confirm" :disabled="saving || disabled || !!stale || preview.stock < 0 || settingsInvalid">{{ saving ? '登记中…' : draft.operation === 'receive' && selected.in_transit_qty ? '确认单外到货' : `确认${manualOperations[draft.operation]}` }}</button>
        </div>
      </form>
    </SupplyDialog>

    <!-- Inventory ledger dialog -->
    <SupplyDialog v-if="ledgerDialogOpen" wide title="最近库存流水" @close="ledgerDialogOpen = false">
      <div class="space-y-2 text-xs" data-testid="inventory-ledger-dialog">
        <p v-if="!view.inventory_moves?.length" class="py-4 text-center text-nanhu-ink-muted">暂无库存变更记录</p>
        <div v-else class="max-h-96 overflow-auto rounded-lg border border-nanhu-border">
          <table class="w-full text-left text-xs">
            <thead class="sticky top-0 bg-nanhu-paper">
              <tr>
                <th class="px-3 py-2">时间</th>
                <th class="px-3 py-2">耗材</th>
                <th class="px-3 py-2">操作</th>
                <th class="px-3 py-2 text-right">变更详情</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-nanhu-border">
              <tr v-for="m in view.inventory_moves" :key="m.id">
                <td class="whitespace-nowrap px-3 py-2 tabular-nums text-nanhu-ink-muted">{{ m.ts.replace('T', ' ').slice(0, 19) }}</td>
                <td class="px-3 py-2 font-medium">{{ ledgerItems[m.item]?.label_zh || m.item }}</td>
                <td class="px-3 py-2">
                  {{ allOperationLabels[m.operation] || m.operation }}
                  <span v-if="m.purchase_id" class="ml-1 text-nanhu-ink-muted">#{{ m.purchase_id }}</span>
                </td>
                <td class="px-3 py-2 text-right tabular-nums">
                  <span v-if="m.operation === 'settings'">
                    安全 {{ m.safety_before }} → {{ m.safety_after }}，修正 {{ m.bias_before }} → {{ m.bias_after }}
                    <template v-if="m.reorder_before !== undefined && m.reorder_after !== undefined">，触发 {{ m.reorder_before }} → {{ m.reorder_after }}</template>
                    <template v-if="m.par_before !== undefined && m.par_after !== undefined">，基准 {{ m.par_before }} → {{ m.par_after }}</template>
                  </span>
                  <span v-else>{{ m.stock_before }} → {{ m.stock_after }} {{ ledgerItems[m.item]?.unit || '' }}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </SupplyDialog>
  </div>
</template>
