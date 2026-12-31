<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { Truck, X } from 'lucide-vue-next'
import SupplyDialog from './SupplyDialog.vue'
import { api, formatApiError, type ConsumableForecast, type PmsOverview, type PurchaseOrder } from '@/services/api'
import { projectSupply } from '@/services/supplyPreview'
import { showToast } from '@/composables/useBotState'

const props = defineProps<{ view: PmsOverview; disabled: boolean }>()
const emit = defineEmits<{ changed: []; opening: []; busy: [value: boolean] }>()
const actions = { create: '登记在途', receive: '确认收货', reschedule: '修改到货日', cancel: '取消余量' }
type Action = keyof typeof actions
const rows = computed(() => Object.fromEntries(props.view.forecast.map(f => [f.item, f])))
const catalogLabels = computed(() =>
  Object.fromEntries((props.view.catalog ?? props.view.forecast).map(item => [item.item, item.label_zh]))
)
const openOrders = computed(() => props.view.purchases?.filter(p => p.status === 'open') ?? [])
const closed = computed(() => props.view.purchases?.filter(p => p.status !== 'open') ?? [])
const overdue = computed(() => openOrders.value.filter(p => p.overdue).length)
const expanded = ref(false)
const filter = ref('')
const shown = computed(() => openOrders.value.filter(p => !filter.value || p.item === filter.value))
const panel = ref<HTMLElement | null>(null)
const draft = ref<{
  action: Action; row: ConsumableForecast; order?: PurchaseOrder; day: string; quantity: number | ''; eta: string
} | null>(null)
const saving = ref(false)
const error = ref('')
const stale = computed(() => {
  const d = draft.value
  if (!d) return false
  const latest = rows.value[d.row.item]
  return !latest || d.day !== props.view.business_date || latest.revision !== d.row.revision ||
    latest.daily_demand.length !== d.row.daily_demand.length || latest.daily_demand.some((n, i) => n !== d.row.daily_demand[i]) ||
    (d.order && !openOrders.value.some(p => p.id === d.order?.id && p.revision === d.order.revision))
})
const preview = computed(() => {
  const d = draft.value
  if (!d) return null
  const days = props.view.plan.map(p => p.date)
  const incoming = days.map((_, i) => d.row.incoming_daily?.[i] ?? 0)
  const adjust = (eta: string, delta: number) => {
    const index = days.indexOf(eta)
    if (index >= 0) incoming[index] += delta
  }
  const qty = Number(d.quantity)
  if (d.order) adjust(d.order.eta, d.action === 'receive' ? -qty : -d.order.remaining)
  if (d.action === 'create' || d.action === 'reschedule') adjust(d.eta, d.order?.remaining ?? qty)
  const stock = d.row.stock + (d.action === 'receive' ? qty : 0)
  const result = projectSupply(d.row, d.row.daily_demand, incoming, stock)
  return { ...result, gapDate: days[result.firstGap], outside: d.eta && !days.includes(d.eta) }
})

function close() {
  draft.value = null
  error.value = ''
  expanded.value = false
  filter.value = ''
}
function review(item: string) {
  emit('opening')
  close()
  expanded.value = true
  filter.value = item
}
async function edit(action: Action, row: ConsumableForecast, order?: PurchaseOrder) {
  if (props.disabled || saving.value) return
  review(row.item)
  draft.value = {
    action, row, order, day: props.view.business_date,
    quantity: order?.remaining ?? ((row.advance_plan?.order_qty ?? row.recommended_order_qty) || ''),
    eta: order && !order.overdue ? order.eta : props.view.business_date
  }
  await nextTick()
  panel.value?.querySelector<HTMLInputElement>('form input')?.focus()
}
defineExpose({ close, review, register: (row: ConsumableForecast) => edit('create', row) })

async function save() {
  const d = draft.value
  if (!d || saving.value || props.disabled || stale.value) return
  saving.value = true
  emit('busy', true)
  try {
    const source = props.view.source_revision
    const quantity = Number(d.quantity)
    if (d.action === 'create') {
      await api.createPurchase({ item: d.row.item, revision: d.row.revision, quantity, eta: d.eta }, source)
    } else if (d.order) {
      const revision = d.order.revision
      await api.updatePurchase(d.order.id, d.action === 'receive' ? { operation: 'receive', revision, quantity }
        : d.action === 'reschedule' ? { operation: 'reschedule', revision, eta: d.eta }
          : { operation: 'cancel', revision }, source)
    }
    showToast(`${d.row.label_zh} · ${actions[d.action]}成功，已更新补货建议`)
    close()
    filter.value = ''
  } catch (err) {
    error.value = formatApiError(err)
  } finally {
    saving.value = false
    emit('busy', false)
    emit('changed')
  }
}
</script>

<template>
  <section class="text-xs" aria-label="在途采购">
    <button class="action" :aria-expanded="expanded" :disabled="saving" data-testid="purchase-toggle" @click="review('')">
      <Truck />在途采购 {{ openOrders.length }}
      <b v-if="overdue" class="text-nanhu-cinnabar">逾期 {{ overdue }} 单</b>
    </button>
    <SupplyDialog v-if="expanded" :wide="!!shown.length" :busy="saving" :title="`在途采购 · ${openOrders.length} 单`" @close="close">
    <div ref="panel" class="space-y-3">
      <div class="flex flex-wrap items-center gap-2 text-xs text-nanhu-ink-muted">
        <span>预计到货当日抵扣需求，实际收货后入库。</span>
        <button v-if="filter" class="ml-auto text-nanhu-jade hover:underline" @click="filter = ''">查看全部采购</button>
      </div>
      <form v-if="draft && preview" class="space-y-3 rounded-lg bg-nanhu-paper p-4" data-testid="purchase-editor" @submit.prevent="save">
        <div class="flex items-center justify-between">
          <b>{{ draft.row.label_zh }} · {{ actions[draft.action] }} <template v-if="draft.order">#{{ draft.order.id }}</template></b>
          <button type="button" aria-label="关闭采购编辑" :disabled="saving" @click="draft = null; error = ''"><X class="h-4 w-4" /></button>
        </div>
        <p v-if="draft.action === 'create'">仅记录已下单的采购，不会向供应商发送订单。已有 {{ draft.row.in_transit_qty ?? 0 }} {{ draft.row.unit }} 待收，请先核对。</p>
        <p v-if="draft.row.advance_plan && draft.action === 'create'" class="leading-5 text-amber-800">若原单可提前 {{ draft.row.advance_plan.advance_qty }} {{ draft.row.unit }}，只需另购 {{ draft.row.advance_plan.order_qty }} {{ draft.row.unit }}。请先核对交期，避免重复采购。</p>
        <p v-if="draft.action === 'cancel'" class="text-nanhu-cinnabar">确认取消剩余 {{ draft.order?.remaining }} {{ draft.row.unit }}？已收货部分保留。</p>
        <div class="purchase-fields flex flex-wrap items-end gap-3">
          <label v-if="draft.action === 'create' || draft.action === 'receive'">{{ draft.order ? '本次实收量' : '在途数量' }}（{{ draft.row.unit }}）
            <input v-model.number="draft.quantity" data-testid="purchase-quantity" type="number" min="1" step="1" :max="draft.order?.remaining ?? 1000000" required />
          </label>
          <label v-if="draft.action === 'create' || draft.action === 'reschedule'">预计到货日（ETA）
            <input v-model="draft.eta" type="date" data-testid="purchase-eta" :min="view.business_date" required />
          </label>
          <button class="action primary" data-testid="purchase-save" :disabled="disabled || saving || !!stale">{{ saving ? '保存中…' : actions[draft.action] }}</button>
        </div>
        <p class="leading-5 text-nanhu-ink-muted">
          提交后现存 <b>{{ preview.stock }}</b>，仍建议采购 <b>{{ preview.recommended }} {{ draft.row.unit }}</b>。
          <span v-if="preview.gapDate" class="text-nanhu-cinnabar">{{ preview.gapDate }} 首次低于安全量。</span>
          <span v-if="preview.outside && ['create','reschedule'].includes(draft.action)">到货日在预测期外，本期不抵扣。</span>
        </p>
        <p v-if="stale || error" role="alert" class="text-nanhu-cinnabar">{{ stale ? '采购、库存或需求已变化，请重新选择后核对。' : error }}</p>
      </form>
      <div v-if="!draft && filter && rows[filter]?.advance_plan" class="space-y-1 rounded-lg bg-nanhu-mist p-3 text-[13px] leading-5" data-testid="purchase-advance">
        <b>先核对供应商可提前的数量</b>
        <p v-for="m in rows[filter].advance_plan!.moves" :key="m.from_date + m.to_date">{{ m.from_date }} 原定到货中，建议提前 {{ m.quantity }} {{ rows[filter].unit }} 至 {{ m.to_date }}。</p>
        <p class="text-xs text-nanhu-ink-muted">「改期」会调整整笔未收余量。拆批交付时，按实际到货量分次登记收货。</p>
      </div>
      <div v-for="p in shown" :key="p.id" :data-testid="`purchase-${p.id}`" class="flex flex-wrap items-center gap-2 border-t border-nanhu-border pt-2">
        <b>#{{ p.id }} · {{ rows[p.item]?.label_zh }}</b>
        <span :class="p.overdue ? 'font-semibold text-nanhu-cinnabar' : 'text-nanhu-ink-muted'">{{ p.overdue ? '已逾期' : '预计' }} {{ p.eta }}</span>
        <span>已收 {{ p.received }} / {{ p.quantity }}，待收 {{ p.remaining }} {{ rows[p.item]?.unit }}</span>
        <div class="ml-auto flex flex-wrap gap-1">
          <button class="action" :disabled="saving || disabled" @click="edit('reschedule', rows[p.item], p)">改期</button>
          <button class="action" :disabled="saving || disabled" @click="edit('cancel', rows[p.item], p)">取消余量</button>
          <button class="action primary" :disabled="saving || disabled" @click="edit('receive', rows[p.item], p)">登记收货</button>
        </div>
      </div>
      <p v-if="!shown.length && !draft" class="text-nanhu-ink-muted">暂无待收采购。已向供应商下单后，可在下方耗材行登记在途。</p>
      <details v-if="closed.length">
        <summary class="cursor-pointer text-nanhu-jade">最近结束的采购（{{ closed.length }}）</summary>
        <p v-for="p in closed" :key="p.id" class="mt-2 text-nanhu-ink-muted">
          #{{ p.id }} · {{ catalogLabels[p.item] ?? rows[p.item]?.label_zh ?? p.item }} · 原定 {{ p.eta }} · 已收 {{ p.received }} / {{ p.quantity }}
          · {{ p.status === 'received' ? '收货完成' : `已取消余量 ${p.quantity - p.received}` }}
        </p>
      </details>
    </div>
    </SupplyDialog>
  </section>
</template>

<style scoped>
.purchase-fields label { flex:1 1 130px; }
.purchase-fields input { width:100%; }
</style>
