<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { ArrowRightLeft, BedDouble, CalendarDays, PackageCheck, RefreshCw, Search, X } from 'lucide-vue-next'
import { useBotState } from '@/composables/useBotState'
import { ROOM_STATUS_LABELS as roomLabels } from '@/data/hotelCatalog'
import { api, formatApiError, type PmsBooking, type PmsOverview, type PmsRoom } from '@/services/api'
import InventoryPanel from '@/components/InventoryPanel.vue'

const { showToast, refreshAll, pmsEvent, summary } = useBotState()
const view = ref<PmsOverview | null>(null)
const tab = ref<'rooms' | 'bookings' | 'forecast'>('rooms')
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const source = ref('')
const roomFilter = ref('')
const floor = ref('')
const search = ref('')
const selected = ref('')
const roomActions = ref<HTMLElement | null>(null)
const unavailableRoom = ref('')
const bookingSearch = ref('')
const bookingFilter = ref('')
const cancelling = ref<number | null>(null)
const form = reactive({ booking_ref: '', guest_label: '', room_no: '', check_in: '', check_out: '' })
const rooms = computed(() => view.value?.rooms ?? [])
const bookings = computed(() => view.value?.bookings ?? [])
const current = computed(() => rooms.value.find(r => r.room_no === selected.value))
const reviewCount = computed(() => rooms.value.filter(r => r.needs_review).length)
const floors = computed(() => [...new Set(rooms.value.map(r => r.floor))].sort((a, b) => a - b))
const today = computed(() => view.value?.business_date || new Date(Date.now() + 28800000).toISOString().slice(0, 10))
const bookingLabels: Record<string, string> = {
  reserved: '已预订', checked_in: '已入住', checked_out: '已退房', cancelled: '已取消'
}
const counts = computed(() => Object.fromEntries(Object.keys(roomLabels).map(s => [s, rooms.value.filter(r => r.status === s).length])))
const byFloor = computed(() => {
  const groups: Record<number, PmsRoom[]> = {}
  for (const r of rooms.value) {
    if ((floor.value && String(r.floor) !== floor.value) || (roomFilter.value && (roomFilter.value === 'review' ? !r.needs_review : r.status !== roomFilter.value))) continue
    if (search.value && !`${r.room_no} ${r.label}`.includes(search.value.trim())) continue
    ;(groups[r.floor] ??= []).push(r)
  }
  return groups
})
const filteredBookings = computed(() => bookings.value.filter(b => (!bookingFilter.value || b.status === bookingFilter.value) &&
  `${b.booking_ref} ${b.room_no} ${b.guest_label}`.toLowerCase().includes(bookingSearch.value.trim().toLowerCase())))
const reserved = computed(() => new Set(bookings.value.filter(b => b.status === 'reserved').map(b => b.room_no)))
const blocked = computed(() => new Set(bookings.value.filter(b => ['reserved', 'checked_in'].includes(b.status) &&
  (!b.check_in || !b.check_out || (b.check_in < form.check_out && b.check_out > form.check_in))).map(b => b.room_no)))
const available = computed(() => rooms.value.filter(r => r.status !== 'maintenance' && !r.needs_review && !blocked.value.has(r.room_no)))
const canBook = computed(() => available.value.some(r => r.room_no === form.room_no) && form.check_in >= today.value && form.check_out > form.check_in)
const invalid = computed(() => busy.value || loading.value || Boolean(error.value))
const associated = computed(() => bookings.value.filter(b => b.room_no === selected.value && ['checked_in', 'reserved'].includes(b.status)))
function nextDay(day: string) {
  return day && !Number.isNaN(Date.parse(day)) ? new Date(Date.parse(day) + 86400000).toISOString().slice(0, 10) : ''
}
watch(() => form.check_in, start => { if (start && form.check_out <= start) form.check_out = nextDay(start) })
watch(selected, async no => {
  if (no) {
    await nextTick()
    roomActions.value?.scrollIntoView?.({ block: 'nearest' })
  }
})
watch(() => form.room_no, no => { if (no) unavailableRoom.value = '' })
watch(available, list => {
  if (form.room_no && !list.some(r => r.room_no === form.room_no)) {
    unavailableRoom.value = form.room_no
    form.room_no = ''
  }
})
function apply(data: PmsOverview) {
  const changed = !view.value || view.value.source_revision !== data.source_revision
  view.value = data
  if (changed) {
    source.value = data.stats.mode
    selected.value = floor.value = roomFilter.value = search.value = bookingSearch.value = bookingFilter.value = unavailableRoom.value = ''
    cancelling.value = null
    Object.assign(form, { booking_ref: '', guest_label: '', room_no: '', check_in: today.value, check_out: nextDay(today.value) })
  }
  error.value = ''
}
let ticket = 0
async function load() {
  const id = ++ticket
  loading.value = true
  try {
    const data = await api.getPmsOverview()
    if (ticket === id) apply(data)
  } catch (err) {
    if (ticket === id) error.value = formatApiError(err)
  } finally { if (ticket === id) loading.value = false }
}
async function switchSource(mode: string) {
  if (!view.value || busy.value) return
  const changed = mode !== view.value.stats.mode
  busy.value = true
  try {
    apply(await api.switchPmsSource(mode, view.value.source_revision))
    showToast(changed ? `已切换至${view.value.stats.label}` : '已更新外部房态')
  } catch (err) {
    showToast(formatApiError(err), 'error')
    await load()
  } finally { busy.value = false; void refreshAll(true) }
}
async function write(action: (rev: string) => Promise<string>) {
  if (invalid.value || !view.value) return
  busy.value = true
  try { showToast(await action(view.value.source_revision)) }
  catch (err) { showToast(formatApiError(err), 'warn') }
  finally {
    cancelling.value = null
    await load()
    busy.value = false
    void refreshAll(true)
  }
}
function changeRoom(r: PmsRoom, status: string) {
  void write(async rev => {
    await api.updateRoomStatus(r.room_no, status, rev)
    selected.value = ''
    return `${r.room_no} 室已转为${roomLabels[status]}`
  })
}
function createBooking() {
  if (!canBook.value || !form.guest_label.trim()) return
  void write(async rev => {
    const result = await api.createBooking({ ...form, booking_ref: form.booking_ref.trim() || `BK-${crypto.getRandomValues(new Uint32Array(1))[0].toString(36).toUpperCase()}` }, rev)
    const masked = result.booking.guest_label !== form.guest_label.trim()
    form.booking_ref = form.guest_label = form.room_no = bookingSearch.value = bookingFilter.value = ''
    return `${result.booking.room_no} 室预订成功${masked ? '，称呼已脱敏为' + result.booking.guest_label : ''}`
  })
}
function act(b: PmsBooking, action: 'checkin' | 'checkout' | 'cancel') {
  void write(async rev => {
    const res = await api.bookingAction(b.id, action, rev)
    if (!res.ok) throw new Error(res.detail || res.error || '操作未完成，请核对房态')
    return { checkin: '入住成功，已同步房态', checkout: res.room?.status === 'occupied' ? '仍有在住订单，请核对' : '退房成功，已转待洁',
      cancel: '预订已取消，已释放预订时段' }[action]
  })
}
function inStay(b: PmsBooking) {
  return (!b.check_in || b.check_in <= today.value) && (!b.check_out || b.check_out > today.value)
}
function showBookings(no: string) {
  bookingSearch.value = no
  bookingFilter.value = ''
  cancelling.value = null
  tab.value = 'bookings'
}
onMounted(load)
watch(pmsEvent, () => { if (!busy.value) void load() })
watch(() => summary.value?.pms_summary, stats => {
  if (!stats || !view.value || busy.value || loading.value) return
  if ((stats.source_revision && stats.source_revision !== view.value.source_revision) ||
      (stats.occupancy?.date && stats.occupancy.date !== view.value.business_date) ||
      (stats.sync_error ?? null) !== (view.value.stats.sync_error ?? null) ||
      (stats.synced_at ?? null) !== (view.value.stats.synced_at ?? null)) void load()
})
</script>

<template>
  <div class="pms space-y-3.5 text-[13px]">
    <div v-if="error" role="alert" class="nanhu-card flex items-center justify-between p-4 text-nanhu-cinnabar">
      无法更新房态，操作已暂停。{{ error }} <button class="action" @click="load">重新加载</button>
    </div>
    <div v-if="loading && !view" class="nanhu-card p-10 text-center">正在读取房态与库存…</div>
    <template v-if="view">
      <section class="nanhu-card flex flex-wrap items-center justify-between gap-3 px-4 py-3">
        <div>
          <div class="flex flex-wrap items-center gap-2">
            <h1 class="panel-heading">房态与预订</h1>
            <span class="rounded-md bg-nanhu-mist px-2 py-1 text-xs font-semibold text-nanhu-jade">{{ view.stats.label }} · {{ view.stats.total_rooms }} 间</span>
          </div>
          <p class="mt-1 text-xs text-nanhu-ink-muted">
            <template v-if="view.stats.read_only">外部房态只读，库存独立登记 · 上次同步 {{ view.stats.synced_at?.replace('T', ' ').slice(0, 19) }}</template>
            <template v-else-if="view.stats.mode === 'demo_225'">酒店资料记载 14–22 层共 225 间。每层 25 间、房号、各层房型分布和订单均为模拟。</template>
            <template v-else>当前显示本地样本。酒店资料记载 14–22 层共 225 间，样本房号和楼层分配仅供演示。</template>
          </p>
          <p v-if="view.stats.sync_error" class="mt-1 text-xs text-nanhu-cinnabar" role="alert">{{ view.stats.sync_error }}，当前显示上次成功同步的数据。</p>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <template v-if="view.sources?.length > 1">
            <select v-model="source" aria-label="房态数据源" :disabled="busy || loading">
              <option v-for="s in view.sources" :key="s.mode" :value="s.mode">{{ s.label }}{{ s.mode === 'demo_225' ? ' · 225 间' : '' }}</option>
            </select>
            <button v-if="source !== view.stats.mode" class="action primary" :disabled="busy || loading" @click="switchSource(source)"><ArrowRightLeft />切换全部看板</button>
          </template>
          <button class="action" :disabled="loading || busy" @click="view.stats.read_only ? switchSource(view.stats.mode) : load()"><RefreshCw :class="{ 'animate-spin': loading }" />{{ view.stats.read_only ? '同步房态' : '刷新' }}</button>
        </div>
      </section>
      <section class="grid grid-cols-2 gap-2.5 md:grid-cols-4">
        <div class="metric"><span>当前入住率</span><strong>{{ (view.stats.occupancy_rate * 100).toFixed(1) }}%</strong><small>在住 {{ counts.occupied }} / {{ rooms.length }} 间</small></div>
        <div class="metric"><span>空净房</span><strong>{{ counts.vacant_clean }} 间</strong><small>待洁 {{ counts.dirty }} · 维修 {{ counts.maintenance }}</small></div>
        <div class="metric"><span>待入住预订</span><strong>{{ bookings.filter(b => b.status === 'reserved').length }} 笔</strong><small>今日预抵 {{ bookings.filter(b => b.status === 'reserved' && b.check_in === today).length }} 笔</small></div>
        <button class="metric text-left hover:border-nanhu-jade" @click="tab = 'forecast'"><span>未来 3 日补货</span><strong :class="{ '!text-nanhu-cinnabar': view.stats.shortage_items }">{{ view.stats.shortage_items }} 项</strong><small>查看耗材与库存 →</small></button>
      </section>
      <section class="nanhu-card overflow-hidden">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-nanhu-border p-3 sm:px-5">
          <div role="tablist" aria-label="房态与业务" class="flex flex-wrap gap-1 rounded-xl bg-nanhu-mist p-1">
            <button role="tab" data-testid="pms-tab-rooms" :aria-selected="tab === 'rooms'" @click="tab = 'rooms'"><BedDouble />实时房态</button>
            <button role="tab" data-testid="pms-tab-bookings" :aria-selected="tab === 'bookings'" @click="tab = 'bookings'"><CalendarDays />预订与入住</button>
            <button role="tab" data-testid="pms-tab-forecast" :aria-selected="tab === 'forecast'" @click="tab = 'forecast'"><PackageCheck />耗材预测</button>
          </div>
          <span class="text-xs tabular-nums text-nanhu-ink-muted">酒店营业日 {{ today }} · 北京时间</span>
        </div>
        <div v-if="tab === 'rooms'" class="space-y-3 p-3 sm:p-5">
          <div class="flex flex-wrap items-center gap-2">
            <label class="relative"><Search class="absolute left-2 top-2.5 h-3.5 w-3.5"/><input v-model="search" aria-label="搜索房号或房型" class="w-36 !pl-7" placeholder="房号或房型" /></label>
            <select v-model="floor" aria-label="楼层"><option value="">全部楼层</option><option v-for="f in floors" :key="f" :value="String(f)">{{ f }}F</option></select>
            <button v-for="(title, key) in { '': '全部', ...roomLabels, ...(reviewCount ? { review: '待核对' } : {}) }" :key="key" class="filter" :aria-pressed="roomFilter === key" @click="roomFilter = key; selected = ''">
              <i v-if="key" :class="`dot ${key}`" />{{ title }} {{ key ? key === 'review' ? reviewCount : counts[key] : rooms.length }}
            </button>
          </div>
          <div v-if="current" ref="roomActions" class="flex scroll-mt-20 flex-wrap items-center gap-2 rounded-xl border border-nanhu-border bg-nanhu-paper p-3" data-testid="room-actions">
            <b>{{ current.room_no }} · {{ current.label }} · {{ roomLabels[current.status] }}</b>
            <span v-if="current.needs_review" class="text-nanhu-cinnabar">房态与订单不符，请核对</span>
            <button v-if="associated.length" class="action" @click="showBookings(current.room_no)">查看关联订单 {{ associated.length }}</button>
            <template v-if="!view.stats.read_only && !current.active_booking_ids?.length && !associated.some(b => b.status === 'checked_in')">
              <button v-if="current.status === 'dirty'" class="action primary" :disabled="invalid" @click="changeRoom(current, 'vacant_clean')">确认已清洁</button>
              <button v-if="current.status !== 'dirty'" class="action" :disabled="invalid" @click="changeRoom(current, 'dirty')">{{ current.status === 'maintenance' ? '维修完成，转待洁' : current.status === 'occupied' ? '核对无在住订单，转待洁' : '标记待洁' }}</button>
              <button v-if="!['occupied', 'maintenance'].includes(current.status) && !associated.length" class="action" :disabled="invalid" @click="changeRoom(current, 'maintenance')">转维修</button>
              <button v-if="available.includes(current)" class="action" @click="form.room_no = current.room_no; tab = 'bookings'">预订此房</button>
            </template>
            <span v-else-if="!view.stats.read_only" class="text-xs text-nanhu-ink-muted">请在订单中办理退房</span>
            <button class="ml-auto p-1" aria-label="关闭房间详情" @click="selected = ''"><X class="h-4 w-4" /></button>
          </div>
          <p v-if="!Object.keys(byFloor).length" class="chart-empty">没有符合条件的客房</p>
          <div v-for="(items, f) in byFloor" :key="f" class="flex flex-col gap-2 border-t border-nanhu-border/60 pt-3 sm:flex-row">
            <div class="w-12 shrink-0 font-semibold tabular-nums text-nanhu-jade sm:pt-2">{{ f }}F</div>
            <div class="grid min-w-0 flex-1 grid-cols-3 gap-1.5 sm:grid-cols-5 lg:grid-cols-8 xl:grid-cols-10">
              <button v-for="r in items" :key="r.room_no" :class="['tile', r.status]" :aria-pressed="selected === r.room_no" :data-testid="`room-${r.room_no}`" @click="selected = selected === r.room_no ? '' : r.room_no">
                <b class="text-sm">{{ r.room_no }}</b><span class="max-w-full truncate text-[11px] text-nanhu-ink-muted">{{ r.label }}</span>
                <span class="text-[11px] font-semibold">{{ roomLabels[r.status] }}{{ r.needs_review ? ' · 待核对' : reserved.has(r.room_no) ? ' · 有预订' : '' }}</span>
              </button>
            </div>
          </div>
        </div>
        <div v-else-if="tab === 'bookings'" class="space-y-4 p-3 sm:p-5">
          <form v-if="!view.stats.read_only" class="rounded-xl border border-nanhu-border bg-nanhu-paper p-3" @submit.prevent="createBooking">
            <div class="grid grid-cols-1 items-end gap-2 sm:grid-cols-2 xl:grid-cols-[1fr_1fr_145px_145px_1.6fr_auto]">
              <label>预订单号<input v-model.trim="form.booking_ref" maxlength="40" placeholder="单号（选填）" /></label>
              <label>宾客称呼<input v-model.trim="form.guest_label" required maxlength="24" autocomplete="off" placeholder="脱敏称呼（如：陈先生）" /></label>
              <label>入住日<input v-model="form.check_in" type="date" required :min="today" /></label>
              <label>离店日<input v-model="form.check_out" type="date" required :min="nextDay(form.check_in)" /></label>
              <label>可订客房<select v-model="form.room_no" required aria-label="选择房号"><option value="" disabled>{{ available.length ? '请选择房号' : '该时段无房' }}</option><option v-for="r in available" :key="r.room_no" :value="r.room_no">{{ r.room_no }} · {{ r.label }}（{{ roomLabels[r.status] }}）</option></select></label>
              <button class="action primary" type="submit" :disabled="invalid || !canBook">新建预订</button>
            </div>
            <p v-if="unavailableRoom" class="mt-2 text-xs text-nanhu-cinnabar" role="alert">{{ unavailableRoom }} 室在所选时段不可订，请重新选房。</p>
            <p class="mt-2 text-xs text-nanhu-ink-muted">仅填写脱敏称呼，疑似姓名将自动隐藏。已排除维修及日期冲突的客房，待洁房须清洁后入住。</p>
          </form>
          <div class="flex flex-wrap items-center gap-2"><input v-model="bookingSearch" aria-label="搜索订单" placeholder="单号、房号或称呼" class="w-40" />
            <select v-model="bookingFilter" aria-label="订单状态"><option value="">全部状态</option><option v-for="(label, key) in bookingLabels" :key="key" :value="key">{{ label }}</option></select>
            <span class="text-xs text-nanhu-ink-muted">{{ filteredBookings.length }} 笔 · 保留全部活跃订单与最近 500 笔记录</span>
          </div>
          <p v-if="!filteredBookings.length" class="chart-empty">暂无符合条件的订单</p>
          <div v-else class="overflow-x-auto">
            <table class="w-full whitespace-nowrap text-left text-xs sm:text-[13px]">
              <thead><tr><th>单号</th><th>称呼</th><th>房号</th><th>入住日 → 离店日</th><th>状态</th><th v-if="!view.stats.read_only" class="text-right">前台操作</th></tr></thead>
              <tbody><tr v-for="b in filteredBookings" :key="b.id" :data-testid="`booking-${b.id}`">
                <td class="font-mono text-xs">{{ b.booking_ref }}</td><td>{{ b.guest_label }}</td><td class="font-semibold">{{ b.room_no }}</td>
                <td>{{ b.check_in || '待核对' }} → {{ b.check_out || '待核对' }}</td><td><span :class="['tag', b.status]">{{ bookingLabels[b.status] }}</span></td>
                <td v-if="!view.stats.read_only" class="text-right">
                  <div v-if="cancelling === b.id" class="flex items-center justify-end gap-2"><span>释放 {{ b.room_no }} 的预订时段？</span><button class="action !text-nanhu-cinnabar" :disabled="invalid" @click="act(b, 'cancel')">确认取消</button><button class="action" @click="cancelling = null">保留</button></div>
                  <div v-else class="flex justify-end gap-2">
                    <template v-if="b.status === 'reserved'">
                      <button class="action primary" :disabled="invalid || !inStay(b)" :title="inStay(b) ? '办理入住' : '当前日期不在入住期间'" @click="act(b, 'checkin')">入住</button>
                      <button class="action" :disabled="invalid" @click="cancelling = b.id">取消预订</button>
                    </template>
                    <button v-if="b.status === 'checked_in'" class="action" :disabled="invalid" @click="act(b, 'checkout')">退房</button>
                  </div>
                </td>
              </tr></tbody>
            </table>
          </div>
        </div>
        <InventoryPanel v-else :key="view.source_revision" :view="view" :disabled="invalid" @changed="load(); refreshAll(true)" />
      </section>
    </template>
  </div>
</template>

<style>
.pms .metric { @apply flex min-w-0 flex-col gap-1 rounded-2xl border border-nanhu-border bg-white px-4 py-3 text-xs text-nanhu-ink-muted; }
.pms .metric strong { @apply text-xl font-bold tabular-nums text-nanhu-jade; }
.pms .metric small { @apply text-xs; }
.pms input, .pms select { @apply h-9 min-w-0 max-w-full rounded-lg border border-nanhu-border bg-white px-2 text-xs text-nanhu-ink focus:border-nanhu-jade; }
.pms form label { @apply flex min-w-0 flex-col gap-1 text-xs font-medium text-nanhu-ink-muted; }
.pms .action, .pms [role=tab], .pms .filter { @apply inline-flex min-h-8 items-center justify-center gap-1.5 whitespace-nowrap rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs font-medium text-nanhu-jade transition hover:border-nanhu-jade disabled:cursor-not-allowed disabled:opacity-50; }
.pms .action svg, .pms [role=tab] svg { @apply h-3.5 w-3.5; }
.pms .primary { @apply border-nanhu-jade bg-nanhu-jade text-white hover:bg-nanhu-ink; }
.pms form .action { @apply h-9; }
.pms [role=tab] { @apply border-transparent bg-transparent px-2 text-nanhu-ink-muted sm:px-3; }
.pms [role=tab][aria-selected=true] { @apply border-white bg-white font-semibold text-nanhu-jade shadow-sm; }
.pms .filter { @apply border-transparent text-nanhu-ink-muted; }
.pms .filter[aria-pressed=true] { @apply border-nanhu-jade bg-nanhu-mist text-nanhu-jade; }
.pms .dot { @apply h-2 w-2 rounded-full !bg-current; }
.pms .tile { @apply flex min-w-0 flex-col items-center rounded-lg border px-1 py-2 leading-4 hover:brightness-95; }
.pms .tile[aria-pressed=true] { @apply ring-2 ring-nanhu-jade ring-offset-1; }
.pms .vacant_clean, .pms .checked_in { @apply border-emerald-200 bg-emerald-50 text-emerald-800; }
.pms .occupied { @apply border-blue-200 bg-blue-50 text-blue-800; }
.pms .dirty, .pms .reserved { @apply border-amber-200 bg-amber-50 text-amber-800; }
.pms .maintenance, .pms .review { @apply border-rose-200 bg-rose-50 text-rose-800; }
.pms th, .pms td { @apply border-b border-nanhu-border/70 py-2.5 pr-3 tabular-nums last:pr-0; }
.pms th { @apply text-xs font-medium text-nanhu-ink-muted; }
.pms .tag { @apply inline-block rounded-md border px-2 py-1 text-xs; }
</style>
