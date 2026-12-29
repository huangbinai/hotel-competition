<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import {
  AlertTriangle,
  BedDouble,
  CalendarDays,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  ClipboardList,
  PackageCheck,
  Plus,
  RefreshCw,
  Search,
  SlidersHorizontal,
  X
} from 'lucide-vue-next'
import { useBotState } from '@/composables/useBotState'
import {
  CORE_ROOM_STATUS_LABELS as coreLabels,
  PMS_DEPARTMENT_LABELS as departments,
  PMS_TASK_TYPE_LABELS as taskTypeLabels,
  ROOM_STATUS_LABELS as roomLabels
} from '@/data/hotelCatalog'
import {
  api,
  formatApiError,
  type PmsBooking,
  type PmsException,
  type PmsOverview,
  type PmsRoom,
  type PmsTask
} from '@/services/api'
import InventoryPanel from '@/components/InventoryPanel.vue'
import PmsOpsRulesModal from '@/components/PmsOpsRulesModal.vue'
import PmsManualTaskModal from '@/components/PmsManualTaskModal.vue'

const { showToast, refreshAll, pmsEvent, summary } = useBotState()
const view = ref<PmsOverview | null>(null)
const tab = ref<'rooms' | 'bookings' | 'forecast' | 'tasks'>('rooms')
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const roomFilter = ref('')
const floor = ref('')
const search = ref('')
const selected = ref('')
const roomActions = ref<HTMLElement | null>(null)
const unavailableRoom = ref('')
const bookingSearch = ref('')
const bookingFilter = ref('')
const bookingPage = ref(1)
const bookingSize = ref(10)
const bookingFormOpen = ref(false)
const showAllExceptions = ref(false)
const cancelling = ref<number | null>(null)
const horizonDays = ref<number | undefined>(undefined)
const taskFilter = ref<'open' | 'all' | 'done'>('open')
const taskSearch = ref('')
const taskDepartment = ref('')
const taskPriority = ref('')
const taskOrigin = ref('')
const taskPageSize = ref(50)
const selectedTaskIds = ref<number[]>([])
const expandedTaskIds = ref<number[]>([])
const rulesModalOpen = ref(false)
const manualTaskOpen = ref(false)
const form = reactive({ booking_ref: '', guest_label: '', room_no: '', check_in: '', check_out: '', guest_count: '' as number | '' })
const rooms = computed(() => view.value?.rooms ?? [])
const bookings = computed(() => view.value?.bookings ?? [])
const exceptions = computed<PmsException[]>(() => view.value?.exceptions ?? [])
const tasks = computed<PmsTask[]>(() => view.value?.tasks ?? [])
const current = computed(() => rooms.value.find(r => r.room_no === selected.value))
const reviewCount = computed(() => rooms.value.filter(r => r.needs_review).length)
const floors = computed(() => [...new Set(rooms.value.map(r => r.floor))].sort((a, b) => a - b))
const today = computed(() => view.value?.business_date || new Date(Date.now() + 28800000).toISOString().slice(0, 10))
const bookingLabels: Record<string, string> = {
  reserved: '已预订', checked_in: '已入住', checked_out: '已退房', cancelled: '已取消'
}
const itemLabels = computed(() => Object.fromEntries((view.value?.catalog ?? view.value?.forecast ?? []).map(f => [f.item, `${f.label_zh}(${f.unit})`])))

function roomIsDueOut(r: PmsRoom): boolean {
  if (typeof r.is_due_out === 'boolean') return r.is_due_out
  return bookings.value.some(
    b => b.room_no === r.room_no && b.status === 'checked_in' && Boolean(b.check_out) && (b.check_out as string) <= today.value
  )
}

function roomIsExpectedArrival(r: PmsRoom): boolean {
  if (typeof r.is_expected_arrival === 'boolean') return r.is_expected_arrival
  return bookings.value.some(
    b =>
      b.room_no === r.room_no &&
      b.status === 'reserved' &&
      (!b.check_in || b.check_in <= today.value) &&
      (!b.check_out || b.check_out > today.value)
  )
}

function deriveCoreStatus(r: PmsRoom): string {
  if (r.core_status) return r.core_status
  if (roomIsDueOut(r)) return 'expected_departure'
  if (r.status === 'occupied') return 'occupied'
  if (roomIsExpectedArrival(r)) return 'expected_arrival'
  if (r.status === 'vacant_clean') return 'vacant_clean'
  return r.status
}

function coreStatusZh(r: PmsRoom): string {
  return r.core_status_zh || coreLabels[deriveCoreStatus(r)] || roomLabels[r.status] || r.status
}

const physicalCounts = computed(() =>
  Object.fromEntries(Object.keys(roomLabels).map(s => [s, rooms.value.filter(r => r.status === s).length]))
)

const coreCounts = computed(() => {
  const fromStats = view.value?.stats.core_status_counts
  if (fromStats) return fromStats
  return {
    vacant_clean: rooms.value.filter(r => deriveCoreStatus(r) === 'vacant_clean').length,
    occupied: physicalCounts.value.occupied ?? 0,
    expected_arrival: rooms.value.filter(r => roomIsExpectedArrival(r)).length,
    expected_departure: rooms.value.filter(r => roomIsDueOut(r)).length
  }
})

const overdueRooms = computed(() => {
  const set = new Set(exceptions.value.filter(e => e.type === 'overdue_checkout').map(e => e.room_no))
  for (const r of rooms.value) if (r.overdue_checkout) set.add(r.room_no)
  return set
})

const rushRooms = computed(() => {
  const set = new Set(exceptions.value.filter(e => e.type === 'rush_room').map(e => e.room_no))
  for (const r of rooms.value) if (r.rush_room) set.add(r.room_no)
  return set
})

const overdueCount = computed(() => view.value?.stats.overdue_checkout_count ?? exceptions.value.filter(e => e.type === 'overdue_checkout').length)
const rushCount = computed(() => view.value?.stats.rush_room_count ?? exceptions.value.filter(e => e.type === 'rush_room').length)
const maintExceptionCount = computed(() => exceptions.value.filter(e => e.type === 'maintenance_room').length)
const manualExceptionCount = computed(() => exceptions.value.filter(e => e.type === 'manual_exception').length)
const openTaskCount = computed(() => view.value?.stats.open_tasks_count ?? tasks.value.filter(t => !['completed', 'cancelled'].includes(t.status)).length)

const filterButtons = computed(() => {
  const list: Array<{ key: string; title: string; count: number; dotClass?: string }> = [
    { key: '', title: '全部', count: rooms.value.length },
    { key: 'vacant_clean', title: '空净', count: coreCounts.value.vacant_clean, dotClass: 'vacant_clean' },
    { key: 'occupied', title: '在住', count: coreCounts.value.occupied, dotClass: 'occupied' },
    { key: 'expected_arrival', title: '预抵', count: coreCounts.value.expected_arrival, dotClass: 'expected_arrival' },
    { key: 'expected_departure', title: '预离', count: coreCounts.value.expected_departure, dotClass: 'expected_departure' },
    { key: 'dirty', title: '待洁', count: physicalCounts.value.dirty ?? 0, dotClass: 'dirty' },
    { key: 'maintenance', title: '维修', count: physicalCounts.value.maintenance ?? 0, dotClass: 'maintenance' }
  ]
  if (overdueCount.value > 0) {
    list.push({ key: 'overdue_checkout', title: '超时未退', count: overdueCount.value, dotClass: 'review' })
  }
  if (rushCount.value > 0) {
    list.push({ key: 'rush_room', title: '抢房风险', count: rushCount.value, dotClass: 'dirty' })
  }
  if (reviewCount.value > 0) {
    list.push({ key: 'review', title: '待核对', count: reviewCount.value, dotClass: 'review' })
  }
  return list
})

const matchesByFloor = computed(() => {
  const groups: Record<number, PmsRoom[]> = {}
  for (const r of rooms.value) {
    if (roomFilter.value) {
      if (roomFilter.value === 'review' && !r.needs_review) continue
      else if (roomFilter.value === 'overdue_checkout' && !overdueRooms.value.has(r.room_no)) continue
      else if (roomFilter.value === 'rush_room' && !rushRooms.value.has(r.room_no)) continue
      else if (roomFilter.value === 'expected_arrival' && !roomIsExpectedArrival(r)) continue
      else if (roomFilter.value === 'expected_departure' && !roomIsDueOut(r)) continue
      else if (roomFilter.value === 'vacant_clean' && deriveCoreStatus(r) !== 'vacant_clean') continue
      else if (roomFilter.value === 'occupied' && r.status !== 'occupied') continue
      else if (['dirty', 'maintenance'].includes(roomFilter.value) && r.status !== roomFilter.value) continue
    }
    if (search.value && !`${r.room_no} ${r.label}`.toLowerCase().includes(search.value.trim().toLowerCase())) continue
    ;(groups[r.floor] ??= []).push(r)
  }
  return groups
})

const floorRooms = computed(() => matchesByFloor.value[Number(floor.value)] ?? [])
watch(matchesByFloor, groups => {
  if (!floorRooms.value.length) {
    const first = floors.value.find(f => groups[f]?.length)
    if (first !== undefined) floor.value = String(first)
    else if (!floors.value.includes(Number(floor.value))) floor.value = String(floors.value[0] ?? '')
  }
  if (!floorRooms.value.some(room => room.room_no === selected.value)) selected.value = ''
})
function selectFloor(f: number) {
  floor.value = String(f)
  selected.value = ''
}
const quickFilters = [
  { key: '', label: '全部' }, { key: 'arrival', label: '今日预抵' },
  { key: 'departure', label: '今日预离' }, { key: 'checked_in', label: '在住' }
]
function matchesBooking(b: PmsBooking, key: string) {
  if (key === 'arrival') return b.status === 'reserved' && b.check_in === today.value
  if (key === 'departure') return b.status === 'checked_in' && b.check_out === today.value
  return !key || b.status === key
}
const searchedBookings = computed(() => bookings.value.filter(b =>
  `${b.booking_ref} ${b.room_no} ${b.guest_label}`.toLowerCase().includes(bookingSearch.value.trim().toLowerCase())))
const filteredBookings = computed(() => searchedBookings.value.filter(b => matchesBooking(b, bookingFilter.value)))
const bookingPages = computed(() => Math.max(1, Math.ceil(filteredBookings.value.length / bookingSize.value)))
const visibleBookings = computed(() => filteredBookings.value.slice(
  (bookingPage.value - 1) * bookingSize.value, bookingPage.value * bookingSize.value))
watch([bookingSearch, bookingFilter, bookingSize], () => { bookingPage.value = 1; cancelling.value = null })
watch(bookingPages, pages => { bookingPage.value = Math.min(bookingPage.value, pages) })
watch(bookingPage, () => { cancelling.value = null })

const taskPage = ref(1)
const pageTasks = ref<PmsTask[]>([])
const pageTotal = ref<number | null>(null)
const tasksLoading = ref(false)
const taskError = ref('')
const hasActiveTaskFilters = computed(() => Boolean(taskSearch.value.trim() || taskDepartment.value || taskPriority.value || taskOrigin.value))
const taskCount = computed(() => view.value?.stats.task_count ?? tasks.value.length)
const effectiveTaskTotal = computed(() => {
  if (pageTotal.value !== null && (hasActiveTaskFilters.value || taskCount.value > tasks.value.length)) {
    return pageTotal.value
  }
  return { open: openTaskCount.value, all: taskCount.value, done: Math.max(0, taskCount.value - openTaskCount.value) }[taskFilter.value]
})
const taskPages = computed(() => Math.max(1, Math.ceil(effectiveTaskTotal.value / taskPageSize.value)))
watch([taskFilter, taskSearch, taskDepartment, taskPriority, taskOrigin, taskPageSize], () => {
  taskPage.value = 1
  selectedTaskIds.value = []
})
watch([tab, taskFilter, taskPage, taskSearch, taskDepartment, taskPriority, taskOrigin, taskPageSize, view], async (_, __, onCleanup) => {
  const revision = view.value?.source_revision
  let current = true
  onCleanup(() => { current = false })
  tasksLoading.value = false
  taskError.value = ''
  pageTasks.value = []
  pageTotal.value = null
  const needRemote = hasActiveTaskFilters.value || taskCount.value > tasks.value.length || taskPageSize.value < 50
  if (tab.value !== 'tasks' || !revision || !needRemote) return
  if (taskPage.value > taskPages.value) { taskPage.value = taskPages.value; return }
  tasksLoading.value = true
  try {
    const result = await api.getPmsTasks(
      taskFilter.value,
      (taskPage.value - 1) * taskPageSize.value,
      taskPageSize.value,
      {
        priority: taskPriority.value || undefined,
        assignee_type: taskDepartment.value || undefined,
        origin: taskOrigin.value || undefined,
        q: taskSearch.value.trim() || undefined
      }
    )
    if (!current) return
    if (result.source_revision !== revision) { await load(); return }
    pageTasks.value = result.tasks
    pageTotal.value = typeof result.total === 'number' ? result.total : null
  } catch (err) {
    if (current) taskError.value = formatApiError(err)
  } finally { if (current) tasksLoading.value = false }
})
const filteredTasks = computed(() => {
  if (hasActiveTaskFilters.value || taskCount.value > tasks.value.length || taskPageSize.value < 50) return pageTasks.value
  if (taskFilter.value === 'open') return tasks.value.filter(t => !['completed', 'cancelled'].includes(t.status))
  if (taskFilter.value === 'done') return tasks.value.filter(t => ['completed', 'cancelled'].includes(t.status))
  return tasks.value
})
function toggleTaskExpanded(id: number) {
  expandedTaskIds.value = expandedTaskIds.value.includes(id)
    ? expandedTaskIds.value.filter(x => x !== id)
    : [...expandedTaskIds.value, id]
}
function toggleTaskSelected(id: number) {
  selectedTaskIds.value = selectedTaskIds.value.includes(id)
    ? selectedTaskIds.value.filter(x => x !== id)
    : [...selectedTaskIds.value, id]
}
const selectableOpenIds = computed(() => filteredTasks.value.filter(t => !['completed', 'cancelled'].includes(t.status)).map(t => t.id))
const allVisibleSelected = computed(() => selectableOpenIds.value.length > 0 && selectableOpenIds.value.every(id => selectedTaskIds.value.includes(id)))
function toggleSelectAll() {
  selectedTaskIds.value = allVisibleSelected.value ? [] : [...selectableOpenIds.value]
}
async function runBatchTasks(action: 'start' | 'complete') {
  if (!selectedTaskIds.value.length) return
  await write(async rev => {
    const res = await api.batchPmsTasks({ task_ids: [...selectedTaskIds.value], action }, rev)
    selectedTaskIds.value = []
    const okCount = res.updated_ids.length
    const skipCount = res.skipped.length
    const verb = action === 'start' ? '开始处理' : '标记完成'
    return skipCount ? `已批量${verb} ${okCount} 项，跳过 ${skipCount} 项（如补货单需先登记到货）` : `已批量${verb} ${okCount} 项任务`
  })
}
function clearTaskFilters() {
  taskSearch.value = taskDepartment.value = taskPriority.value = taskOrigin.value = ''
}
function completeManualException(taskId: number) {
  void write(async rev => {
    await api.completePmsTask(taskId, rev, false)
    return '异常任务已处理完成'
  })
}
function onRulesSaved() {
  showToast('规则已生效，异常与工单已重新同步')
  void load()
  void refreshAll(true)
}
function onManualTaskCreated() {
  showToast('已创建人工运维任务')
  tab.value = 'tasks'
  void load()
  void refreshAll(true)
}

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
    taskPage.value = 1
    taskFilter.value = 'open'
    if (data.staff_tasks_supported === false && tab.value === 'tasks') tab.value = 'rooms'
    selected.value = floor.value = roomFilter.value = search.value = bookingSearch.value = bookingFilter.value = unavailableRoom.value = ''
    bookingPage.value = 1
    bookingFormOpen.value = showAllExceptions.value = false
    cancelling.value = null
    Object.assign(form, { booking_ref: '', guest_label: '', room_no: '', guest_count: '', check_in: today.value, check_out: nextDay(today.value) })
  }
  error.value = ''
}
let ticket = 0
async function load() {
  const id = ++ticket
  loading.value = true
  try {
    const data = await api.getPmsOverview(horizonDays.value)
    if (ticket === id) apply(data)
  } catch (err) {
    if (ticket === id) error.value = formatApiError(err)
  } finally { if (ticket === id) loading.value = false }
}
function handleHorizonChange(days: number) {
  horizonDays.value = days
  void load()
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
    const result = await api.createBooking({
      ...form, guest_count: form.guest_count === '' ? undefined : form.guest_count,
      booking_ref: form.booking_ref.trim() || `BK-${crypto.getRandomValues(new Uint32Array(1))[0].toString(36).toUpperCase()}`
    }, rev)
    const masked = result.booking.guest_label !== form.guest_label.trim()
    form.booking_ref = form.guest_label = form.room_no = bookingSearch.value = bookingFilter.value = ''
    form.guest_count = ''
    bookingFormOpen.value = false
    bookingPage.value = 1
    return `${result.booking.room_no} 室预订成功${masked ? '，称呼已脱敏为' + result.booking.guest_label : ''}`
  })
}
function act(b: PmsBooking, action: 'checkin' | 'checkout' | 'cancel') {
  void write(async rev => {
    const res = await api.bookingAction(b.id, action, rev)
    if (!res.ok) throw new Error(res.detail || res.error || '操作未完成，请核对房态')
    return { checkin: '入住成功，已同步房态', checkout: res.room?.status === 'occupied' ? '仍有在住订单，请核对' : '退房成功，已登记耗材并生成清洁工单',
      cancel: '预订已取消，已释放预订时段' }[action]
  })
}
function checkoutById(bookingId: number) {
  void write(async rev => {
    const res = await api.bookingAction(bookingId, 'checkout', rev)
    if (!res.ok) throw new Error(res.detail || res.error || '退房操作未完成')
    return res.room?.status === 'occupied' ? '仍有在住订单，请核对' : '退房成功，已登记耗材并生成清洁工单'
  })
}
const inventoryPanel = ref<InstanceType<typeof InventoryPanel> | null>(null)
async function receiveForTask(t: PmsTask) {
  tab.value = 'forecast'
  await nextTick()
  if (t.item) await inventoryPanel.value?.receive(t.item)
}
function startTask(t: PmsTask) {
  void write(async rev => {
    await api.startPmsTask(t.id, rev)
    return '工单已转为处理中'
  })
}
function completeTask(t: PmsTask, completeCleaning = false) {
  void write(async rev => {
    await api.completePmsTask(t.id, rev, completeCleaning)
    return completeCleaning ? `已完成任务并将 ${t.room_no || ''} 室转为空净` : '任务已标记完成'
  })
}
function parseTaskBom(t: PmsTask): Array<{ label: string; qty: number }> {
  let payload: Record<string, unknown> | undefined = t.payload
  if (!payload && t.payload_json) {
    try {
      payload = JSON.parse(t.payload_json) as Record<string, unknown>
    } catch {
      payload = undefined
    }
  }
  const rawBom = payload?.bom_items ?? payload?.bom ?? payload?.items
  if (!rawBom || typeof rawBom !== 'object') return []
  if (Array.isArray(rawBom)) {
    return rawBom
      .map(entry => {
        if (!entry || typeof entry !== 'object') return null
        const rec = entry as Record<string, unknown>
        const key = String(rec.item || '')
        const qty = Number(rec.qty ?? rec.quantity ?? 0)
        if (!key || !qty) return null
        return { label: itemLabels.value[key] || String(rec.label_zh || key), qty }
      })
      .filter((x): x is { label: string; qty: number } => x !== null)
  }
  return Object.entries(rawBom as Record<string, unknown>)
    .filter(([, qty]) => typeof qty === 'number' && qty > 0)
    .map(([item, qty]) => ({ label: itemLabels.value[item] || item, qty: Number(qty) }))
}
function taskPriorityLabel(p: string): string {
  return p === 'urgent' ? '加急' : p === 'high' ? '优先' : '常规'
}
function taskStatusLabel(s: string): string {
  return ({ pending: '待处理', dispatched: '已派单', in_progress: '处理中', completed: '已完成', cancelled: '已取消' })[s] || s
}
function inStay(b: PmsBooking) {
  return (!b.check_in || b.check_in <= today.value) && (!b.check_out || b.check_out > today.value)
}
function showBookings(no: string) {
  bookingFormOpen.value = false
  bookingPage.value = 1
  bookingSearch.value = no
  bookingFilter.value = ''
  cancelling.value = null
  tab.value = 'bookings'
}
function inspectRoom(no: string) {
  tab.value = 'rooms'
  roomFilter.value = search.value = ''
  floor.value = String(rooms.value.find(r => r.room_no === no)?.floor ?? '')
  selected.value = no
}
function filterExceptionRooms(type: 'overdue_checkout' | 'rush_room') {
  tab.value = 'rooms'
  roomFilter.value = type
  search.value = ''
  selected.value = ''
}
onMounted(load)
watch(pmsEvent, () => { if (!busy.value) void load() })
watch(() => summary.value?.pms_summary, stats => {
  if (!stats || !view.value || busy.value || loading.value) return
  if ((stats.source_revision && stats.source_revision !== view.value.source_revision) ||
      (stats.occupancy?.date && stats.occupancy.date !== view.value.business_date) ||
      (stats.exceptions && stats.exceptions.overdue_checkout_count !== overdueCount.value) ||
      (stats.open_tasks_count !== undefined && stats.open_tasks_count !== openTaskCount.value)) void load()
})
</script>

<template>
  <div class="pms space-y-3.5 text-[13px]">
    <div v-if="error" role="alert" class="nanhu-card flex items-center justify-between p-4 text-nanhu-cinnabar">
      无法更新房态，操作已暂停。{{ error }} <button class="action" @click="load">重新加载</button>
    </div>
    <div v-if="loading && !view" class="nanhu-card p-10 text-center">正在读取房态与库存…</div>
    <template v-if="view">
      <section class="nanhu-card grid grid-cols-[1fr_auto] items-center gap-x-2 gap-y-1 px-4 py-3">
        <div class="flex flex-wrap items-center gap-2">
          <h1 class="panel-heading">房态与预订</h1>
          <span class="rounded-md bg-nanhu-mist px-2 py-1 text-xs font-semibold text-nanhu-jade">{{ view.stats.label }} · {{ view.stats.total_rooms }} 间</span>
        </div>
        <div class="flex items-center gap-2 sm:row-span-2">
          <button v-if="view.staff_tasks_supported !== false" type="button" data-testid="header-ops-rules" class="action" :disabled="invalid" @click="rulesModalOpen = true">
            <SlidersHorizontal />规则设置
          </button>
          <button class="action" :disabled="loading || busy" @click="load">
            <RefreshCw :class="{ 'animate-spin': loading }" />刷新
          </button>
        </div>
        <p class="col-span-2 text-xs leading-5 text-nanhu-ink-muted sm:col-span-1">客房位于 14–22 层。演示按每层 25 间排布，房号、房型分布和订单均为模拟。</p>
      </section>

      <!-- Compact High-Priority Operational Exception Banner (default collapsed) -->
      <section
        v-if="exceptions.length"
        data-testid="pms-exceptions-banner"
        role="region"
        aria-label="高优先级房态异常告警"
        class="rounded-2xl border border-rose-200 bg-rose-50/80 px-3.5 py-2.5 text-xs"
      >
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex flex-wrap items-center gap-2">
            <span class="inline-flex items-center gap-1.5 font-semibold text-nanhu-cinnabar">
              <AlertTriangle class="h-4 w-4" />
              高优先级运营异常（{{ exceptions.length }}）
            </span>
            <button v-if="overdueCount" type="button" class="rounded-md bg-rose-100 px-2 py-0.5 font-semibold text-rose-800 hover:bg-rose-200" @click="filterExceptionRooms('overdue_checkout')">
              超时未退 {{ overdueCount }} 间
            </button>
            <button v-if="rushCount" type="button" class="rounded-md bg-amber-100 px-2 py-0.5 font-semibold text-amber-800 hover:bg-amber-200" @click="filterExceptionRooms('rush_room')">
              抢房风险 {{ rushCount }} 间
            </button>
            <span v-if="maintExceptionCount" class="rounded-md bg-orange-100 px-2 py-0.5 font-semibold text-orange-800">
              维修告警 {{ maintExceptionCount }} 间
            </span>
            <span v-if="manualExceptionCount" class="rounded-md bg-purple-100 px-2 py-0.5 font-semibold text-purple-800">
              人工异常 {{ manualExceptionCount }} 项
            </span>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <button
              type="button"
              data-testid="toggle-exceptions-detail"
              class="inline-flex items-center gap-1 rounded-md border border-rose-200 bg-white px-2.5 py-1 font-semibold text-nanhu-cinnabar hover:bg-rose-100/60"
              :aria-expanded="showAllExceptions"
              @click="showAllExceptions = !showAllExceptions"
            >
              <span>{{ showAllExceptions ? '收起明细' : '展开明细' }}</span>
              <ChevronUp v-if="showAllExceptions" class="h-3.5 w-3.5" />
              <ChevronDown v-else class="h-3.5 w-3.5" />
            </button>
            <button v-if="view.staff_tasks_supported !== false" type="button" class="text-nanhu-jade hover:underline" @click="tab = 'tasks'">查看员工工单 ({{ openTaskCount }}) →</button>
          </div>
        </div>
        <div v-if="showAllExceptions" class="mt-2.5 grid gap-2 md:grid-cols-2">
          <div
            v-for="ex in exceptions"
            :key="ex.id"
            class="flex flex-wrap items-center justify-between gap-2 rounded-xl border bg-white px-3 py-2"
            :class="ex.type === 'overdue_checkout' ? 'border-rose-200' : ex.type === 'manual_exception' ? 'border-purple-200' : 'border-amber-200'"
            :data-testid="`exception-${ex.type}-${ex.room_no || ex.task_id || ex.id}`"
          >
            <div class="min-w-0 space-y-0.5">
              <div class="flex flex-wrap items-center gap-1.5">
                <span
                  class="rounded px-1.5 py-0.5 text-[11px] font-semibold"
                  :class="ex.type === 'overdue_checkout' ? 'bg-rose-100 text-rose-800' : ex.type === 'manual_exception' ? 'bg-purple-100 text-purple-800' : 'bg-amber-100 text-amber-800'"
                >
                  {{ ex.label_zh }}
                </span>
                <b v-if="ex.room_no" class="text-nanhu-ink">{{ ex.room_no }} 室</b>
                <b v-else-if="ex.title" class="text-nanhu-ink">{{ ex.title }}</b>
                <span v-if="ex.guest_label" class="text-nanhu-ink-muted">{{ ex.guest_label }}</span>
                <span v-if="ex.booking_ref" class="font-mono text-[11px] text-nanhu-ink-muted">{{ ex.booking_ref }}</span>
              </div>
              <p class="text-nanhu-ink-muted">{{ ex.message }}</p>
            </div>
            <div class="flex flex-wrap items-center gap-1.5">
              <button v-if="ex.room_no" class="action" @click="inspectRoom(ex.room_no)">查看房态</button>
              <button v-if="ex.room_no && ex.booking_id" class="action" @click="showBookings(ex.room_no)">关联订单</button>
              <button
                v-if="!view.stats.read_only && ex.type === 'overdue_checkout' && ex.booking_id"
                class="action primary"
                :disabled="invalid"
                @click="checkoutById(ex.booking_id)"
              >
                立即退房
              </button>
              <button
                v-if="!view.stats.read_only && ex.type === 'rush_room' && ex.room_status === 'dirty'"
                class="action primary"
                :disabled="invalid"
                @click="changeRoom({ room_no: ex.room_no, floor: 0, room_type: '', label: '', status: 'dirty', guest_label: '' }, 'vacant_clean')"
              >
                确认已清洁
              </button>
              <button
                v-if="ex.type === 'manual_exception' && ex.task_id"
                class="action primary"
                :disabled="invalid"
                @click="completeManualException(ex.task_id)"
              >
                标记完成
              </button>
            </div>
          </div>
        </div>
      </section>

      <!-- 4 Core Operational Room Statuses -->
      <section class="grid grid-cols-2 gap-2.5 md:grid-cols-4" aria-label="核心房态统计">
        <button class="metric text-left hover:border-nanhu-jade" @click="tab = 'rooms'; roomFilter = 'vacant_clean'">
          <span>空净</span>
          <strong>{{ coreCounts.vacant_clean }} 间</strong>
          <small>待洁 {{ physicalCounts.dirty }} · 维修 {{ physicalCounts.maintenance }}</small>
        </button>
        <button class="metric text-left hover:border-nanhu-jade" @click="tab = 'rooms'; roomFilter = 'occupied'">
          <span>在住</span>
          <strong>{{ coreCounts.occupied }} 间</strong>
          <small>入住率 {{ (view.stats.occupancy_rate * 100).toFixed(1) }}%<template v-if="coreCounts.expected_departure"> · 含预离 {{ coreCounts.expected_departure }} 间</template></small>
        </button>
        <button class="metric text-left hover:border-nanhu-jade" @click="tab = 'rooms'; roomFilter = 'expected_arrival'">
          <span>预抵</span>
          <strong>{{ coreCounts.expected_arrival }} 间</strong>
          <small>待入住 {{ bookings.filter(b => b.status === 'reserved').length }} 笔<template v-if="rushCount"> · 抢房风险 {{ rushCount }}</template></small>
        </button>
        <button class="metric text-left hover:border-nanhu-jade" @click="tab = 'rooms'; roomFilter = 'expected_departure'">
          <span>预离</span>
          <strong :class="{ '!text-nanhu-cinnabar': overdueCount > 0 }">{{ coreCounts.expected_departure }} 间</strong>
          <small><template v-if="overdueCount">超时未退 {{ overdueCount }} 间 · </template>补货 {{ view.stats.shortage_items }} 项</small>
        </button>
      </section>

      <section class="nanhu-card overflow-hidden">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-nanhu-border p-3 sm:px-5">
          <div role="tablist" aria-label="房态与业务" class="flex flex-wrap gap-1 rounded-xl bg-nanhu-mist p-1">
            <button role="tab" data-testid="pms-tab-rooms" :aria-selected="tab === 'rooms'" @click="tab = 'rooms'"><BedDouble />实时房态</button>
            <button role="tab" data-testid="pms-tab-bookings" :aria-selected="tab === 'bookings'" @click="tab = 'bookings'"><CalendarDays />预订与入住</button>
            <button role="tab" data-testid="pms-tab-forecast" :aria-selected="tab === 'forecast'" @click="tab = 'forecast'"><PackageCheck />耗材预测</button>
            <button v-if="view.staff_tasks_supported !== false" role="tab" data-testid="pms-tab-tasks" :aria-selected="tab === 'tasks'" @click="tab = 'tasks'">
              <ClipboardList />运维任务
              <span v-if="openTaskCount" class="rounded-full bg-nanhu-jade px-1.5 py-0.5 text-[10px] leading-none text-white">{{ openTaskCount }}</span>
            </button>
          </div>
          <span class="text-xs tabular-nums text-nanhu-ink-muted">酒店营业日 {{ today }} · 北京时间</span>
        </div>

        <div v-if="tab === 'rooms'" class="space-y-3 p-3 sm:p-5">
          <div class="flex flex-wrap items-center gap-2">
            <label class="relative"><Search class="absolute left-2 top-2.5 h-3.5 w-3.5"/><input v-model="search" aria-label="搜索房号或房型" class="w-36 !pl-7" placeholder="房号或房型" /></label>
            <button v-for="fBtn in filterButtons" :key="fBtn.key" class="filter" :aria-pressed="roomFilter === fBtn.key" @click="roomFilter = fBtn.key; selected = ''">
              <i v-if="fBtn.dotClass" :class="`dot ${fBtn.dotClass}`" />{{ fBtn.title }} {{ fBtn.count }}
            </button>
          </div>
          <nav aria-label="选择楼层" class="flex flex-wrap gap-1.5 border-y border-nanhu-border/70 py-2.5">
            <button v-for="f in floors" :key="f" class="floor-choice" :data-testid="`floor-${f}`"
              :aria-pressed="floor === String(f)" :disabled="!matchesByFloor[f]?.length" @click="selectFloor(f)">
              {{ f }}F <span>{{ matchesByFloor[f]?.length ?? 0 }} 间</span>
            </button>
          </nav>
          <div v-if="current" ref="roomActions" class="flex scroll-mt-20 flex-wrap items-center gap-2 rounded-xl border border-nanhu-border bg-nanhu-paper p-3" data-testid="room-actions">
            <b>{{ current.room_no }} · {{ current.label }} · {{ coreStatusZh(current) }}</b>
            <span class="text-xs text-nanhu-ink-muted">物理房态：{{ roomLabels[current.status] }}</span>
            <span v-if="overdueRooms.has(current.room_no)" class="rounded bg-rose-100 px-1.5 py-0.5 text-xs font-semibold text-rose-800">超时未退</span>
            <span v-if="rushRooms.has(current.room_no)" class="rounded bg-amber-100 px-1.5 py-0.5 text-xs font-semibold text-amber-800">抢房风险</span>
            <span v-if="current.needs_review" class="text-nanhu-cinnabar">房态与订单不符，请核对</span>
            <button v-if="associated.length" class="action" @click="showBookings(current.room_no)">查看关联订单 {{ associated.length }}</button>
            <template v-if="!view.stats.read_only && !current.active_booking_ids?.length && !associated.some(b => b.status === 'checked_in')">
              <button v-if="current.status === 'dirty'" class="action primary" :disabled="invalid" @click="changeRoom(current, 'vacant_clean')">确认已清洁</button>
              <button v-if="current.status !== 'dirty'" class="action" :disabled="invalid" @click="changeRoom(current, 'dirty')">{{ current.status === 'maintenance' ? '维修完成，转待洁' : current.status === 'occupied' ? '核对无在住订单，转待洁' : '标记待洁' }}</button>
              <button v-if="!['occupied', 'maintenance'].includes(current.status) && !associated.length" class="action" :disabled="invalid" @click="changeRoom(current, 'maintenance')">转维修</button>
              <button v-if="available.includes(current)" class="action" @click="form.room_no = current.room_no; bookingFormOpen = true; tab = 'bookings'">预订此房</button>
            </template>
            <span v-else-if="!view.stats.read_only" class="text-xs text-nanhu-ink-muted">请在订单中办理退房</span>
            <button class="ml-auto p-1" aria-label="关闭房间详情" @click="selected = ''"><X class="h-4 w-4" /></button>
          </div>
          <p v-if="!floorRooms.length" class="chart-empty">没有符合条件的客房 <button class="action" @click="search = roomFilter = ''">清除筛选</button></p>
          <div v-else class="grid min-w-0 grid-cols-3 gap-2 sm:grid-cols-5 xl:grid-cols-10">
              <button
                v-for="r in floorRooms"
                :key="r.room_no"
                :class="['tile', deriveCoreStatus(r), { 'ring-1 ring-rose-400': overdueRooms.has(r.room_no), 'ring-1 ring-amber-400': !overdueRooms.has(r.room_no) && rushRooms.has(r.room_no) }]"
                :aria-pressed="selected === r.room_no"
                :data-testid="`room-${r.room_no}`"
                @click="selected = selected === r.room_no ? '' : r.room_no"
              >
                <b class="text-sm">{{ r.room_no }}</b>
                <span class="max-w-full truncate text-[11px] text-nanhu-ink-muted">{{ r.label }}</span>
                <span class="text-[11px] font-semibold">
                  {{ coreStatusZh(r) }}{{ overdueRooms.has(r.room_no) ? ' · 超时' : rushRooms.has(r.room_no) ? ' · 抢房' : r.needs_review ? ' · 待核对' : reserved.has(r.room_no) && deriveCoreStatus(r) !== 'expected_arrival' ? ' · 有预订' : '' }}
                </span>
              </button>
          </div>
        </div>

        <div v-else-if="tab === 'bookings'" class="space-y-4 p-3 sm:p-5">
          <div class="flex flex-wrap items-center gap-2">
            <input v-model="bookingSearch" aria-label="搜索订单" placeholder="单号、房号或称呼" class="w-40" />
            <select v-model="bookingFilter" aria-label="订单状态">
              <option value="">全部状态</option><option value="arrival">今日预抵</option><option value="departure">今日预离</option>
              <option v-for="(label, key) in bookingLabels" :key="key" :value="key">{{ label }}</option>
            </select>
            <button v-if="!view.stats.read_only" class="action primary ml-auto" data-testid="toggle-booking-form" :aria-expanded="bookingFormOpen" @click="bookingFormOpen = !bookingFormOpen">{{ bookingFormOpen ? '收起表单' : '新建预订' }}</button>
          </div>
          <form v-if="!view.stats.read_only" v-show="bookingFormOpen" class="rounded-xl border border-nanhu-border bg-nanhu-paper p-3" @submit.prevent="createBooking">
            <div class="grid grid-cols-1 items-end gap-2 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-[1fr_1fr_100px_145px_145px_1.6fr_auto]">
              <label>预订单号<input v-model.trim="form.booking_ref" maxlength="40" placeholder="单号（选填）" /></label>
              <label>宾客称呼<input v-model.trim="form.guest_label" required maxlength="24" autocomplete="off" placeholder="脱敏称呼（如：陈先生）" /></label>
              <label>同住总人数<input v-model.number="form.guest_count" type="number" min="1" max="8" step="1" data-testid="guest-count" placeholder="按房型" /></label>
              <label>入住日<input v-model="form.check_in" type="date" required :min="today" /></label>
              <label>离店日<input v-model="form.check_out" type="date" required :min="nextDay(form.check_in)" /></label>
              <label>可订客房<select v-model="form.room_no" required aria-label="选择房号"><option value="" disabled>{{ available.length ? '请选择房号' : '该时段无房' }}</option><option v-for="r in available" :key="r.room_no" :value="r.room_no">{{ r.room_no }} · {{ r.label }}（{{ roomLabels[r.status] }}）</option></select></label>
              <button class="action primary" type="submit" :disabled="invalid || !canBook">确认预订</button>
            </div>
            <p v-if="unavailableRoom" class="mt-2 text-xs text-nanhu-cinnabar" role="alert">{{ unavailableRoom }} 室在所选时段不可订，请重新选房。</p>
            <p class="mt-2 text-xs text-nanhu-ink-muted">仅填写脱敏称呼。人数含主住人，留空按房型定额，填写后调整饮用水、牙具和拖鞋。已排除维修及日期冲突的客房，待洁房须清洁后入住。</p>
          </form>
          <div class="flex flex-wrap items-center gap-1">
            <button v-for="f in quickFilters" :key="f.key" class="filter" :aria-pressed="bookingFilter === f.key" @click="bookingFilter = f.key">
              {{ f.label }} {{ searchedBookings.filter(b => matchesBooking(b, f.key)).length }}
            </button>
            <span class="ml-auto text-xs text-nanhu-ink-muted">{{ filteredBookings.length }} 笔</span>
          </div>
          <p v-if="!filteredBookings.length" class="chart-empty">暂无符合条件的订单</p>
          <div v-else class="overflow-x-auto">
            <table class="booking-table w-full text-left text-xs sm:text-[13px]">
              <thead><tr><th>房号</th><th>宾客 / 单号</th><th>入住日 → 离店日</th><th>状态</th><th v-if="!view.stats.read_only" class="text-right">前台操作</th></tr></thead>
              <tbody><tr v-for="b in visibleBookings" :key="b.id" :data-testid="`booking-${b.id}`">
                <td class="font-semibold text-nanhu-jade">{{ b.room_no }}</td>
                <td>{{ b.guest_label }} <span class="text-xs text-nanhu-ink-muted">· {{ b.guest_count ? `${b.guest_count} 人` : '按房型' }}</span>
                  <div class="max-w-52 truncate font-mono text-[11px] text-nanhu-ink-muted" :title="b.booking_ref">{{ b.booking_ref }}</div></td>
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
          <div class="flex flex-wrap items-center gap-2 text-xs text-nanhu-ink-muted">
            <span v-if="!view.stats.read_only" class="mr-auto">含全部活跃订单和最近 500 笔记录</span>
            <select v-model.number="bookingSize" aria-label="每页订单数"><option v-for="n in [10, 20, 50]" :key="n" :value="n">每页 {{ n }} 笔</option></select>
            <button class="action" :disabled="bookingPage <= 1" @click="bookingPage--">上一页</button>
            <span class="tabular-nums">{{ bookingPage }} / {{ bookingPages }}</span>
            <button class="action" :disabled="bookingPage >= bookingPages" @click="bookingPage++">下一页</button>
          </div>
        </div>

        <InventoryPanel
          v-else-if="tab === 'forecast'"
          ref="inventoryPanel"
          :key="`${view.source_revision}-${horizonDays ?? view.horizon_days ?? 3}`"
          :view="view"
          :disabled="invalid"
          :horizon-days="view.horizon_days ?? horizonDays"
          @changed="load(); refreshAll(true)"
          @horizon-change="handleHorizonChange"
          @open-tasks="taskFilter = 'open'; taskPage = 1; tab = 'tasks'"
        />

        <!-- Compact High-Volume Operational Task Queue Panel -->
        <div v-else class="space-y-3 p-3 sm:p-5" data-testid="pms-tasks-panel">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-1.5">
              <button class="filter" :aria-pressed="taskFilter === 'open'" @click="taskFilter = 'open'">待处理 ({{ openTaskCount }})</button>
              <button class="filter" :aria-pressed="taskFilter === 'all'" @click="taskFilter = 'all'">全部 ({{ taskCount }})</button>
              <button class="filter" :aria-pressed="taskFilter === 'done'" @click="taskFilter = 'done'">已完结 ({{ Math.max(0, taskCount - openTaskCount) }})</button>
            </div>
            <div class="flex flex-wrap items-center gap-2">
              <button type="button" data-testid="open-ops-rules" class="action" :disabled="invalid" @click="rulesModalOpen = true">
                <SlidersHorizontal />规则设置
              </button>
              <button type="button" data-testid="open-manual-task" class="action primary" :disabled="invalid" @click="manualTaskOpen = true">
                <Plus />新建任务
              </button>
            </div>
          </div>

          <!-- Multi-dimensional Filter Bar -->
          <div class="flex flex-wrap items-center gap-2 rounded-xl border border-nanhu-border bg-nanhu-paper/70 px-3 py-2 text-xs">
            <label class="relative">
              <Search class="absolute left-2 top-2.5 h-3.5 w-3.5 text-nanhu-ink-muted" />
              <input v-model="taskSearch" aria-label="搜索任务" class="w-40 !pl-7" placeholder="房号、标题或耗材" />
            </label>
            <select v-model="taskDepartment" aria-label="负责部门">
              <option value="">全部部门</option>
              <option v-for="(label, key) in departments" :key="key" :value="key">{{ label }}</option>
            </select>
            <select v-model="taskPriority" aria-label="优先级">
              <option value="">全部优先级</option>
              <option value="urgent">加急</option>
              <option value="high">优先</option>
              <option value="normal">常规</option>
            </select>
            <select v-model="taskOrigin" aria-label="任务来源">
              <option value="">全部来源</option>
              <option value="auto">自动规则</option>
              <option value="manual">人工创建</option>
            </select>
            <select v-model.number="taskPageSize" aria-label="每页任务数">
              <option :value="10">每页 10 条</option>
              <option :value="20">每页 20 条</option>
              <option :value="50">每页 50 条</option>
            </select>
            <button v-if="hasActiveTaskFilters" type="button" class="action" @click="clearTaskFilters">清除筛选</button>
          </div>

          <!-- Batch Action Bar -->
          <div v-if="selectedTaskIds.length" data-testid="pms-batch-bar" class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-nanhu-jade/35 bg-nanhu-mist px-3 py-2 text-xs">
            <span class="font-semibold text-nanhu-jade">已选中 {{ selectedTaskIds.length }} 项待处理任务</span>
            <div class="flex flex-wrap items-center gap-2">
              <button type="button" class="action" :disabled="invalid" @click="runBatchTasks('start')">批量开始</button>
              <button type="button" class="action primary" :disabled="invalid" @click="runBatchTasks('complete')">批量完成</button>
              <button type="button" class="action" @click="selectedTaskIds = []">取消选择</button>
            </div>
          </div>

          <p v-if="taskError" role="alert" class="text-nanhu-cinnabar">{{ taskError }}</p>
          <p v-else-if="tasksLoading" class="chart-empty">正在读取工单…</p>
          <p v-else-if="!filteredTasks.length" class="chart-empty">暂无匹配的运维任务</p>
          <div v-else class="overflow-hidden rounded-xl border border-nanhu-border bg-white">
            <div v-if="selectableOpenIds.length" class="flex items-center justify-between border-b border-nanhu-border bg-nanhu-paper/80 px-3 py-2 text-[11px] text-nanhu-ink-muted">
              <label class="inline-flex cursor-pointer items-center gap-2">
                <input type="checkbox" class="accent-nanhu-jade" :checked="allVisibleSelected" @change="toggleSelectAll" />
                <span>全选本页待处理（{{ selectableOpenIds.length }}）</span>
              </label>
              <span>点击单行「详情」查看耗材清单与更多操作</span>
            </div>
            <ul class="divide-y divide-nanhu-border">
              <li v-for="t in filteredTasks" :key="t.id" :data-testid="`pms-task-${t.id}`" class="transition hover:bg-nanhu-paper/60">
                <div class="flex flex-wrap items-center gap-2 px-3 py-2">
                  <input
                    v-if="!['completed', 'cancelled'].includes(t.status)"
                    type="checkbox"
                    class="accent-nanhu-jade"
                    :checked="selectedTaskIds.includes(t.id)"
                    :aria-label="`选择任务 ${t.title}`"
                    @change="toggleTaskSelected(t.id)"
                  />
                  <span v-else class="inline-block w-3.5" aria-hidden="true"></span>
                  <span
                    class="shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold"
                    :class="t.priority === 'urgent' ? 'bg-rose-100 text-rose-800' : t.priority === 'high' ? 'bg-amber-100 text-amber-800' : 'bg-nanhu-mist text-nanhu-jade'"
                  >
                    {{ taskPriorityLabel(t.priority) }}
                  </span>
                  <span class="shrink-0 rounded border border-nanhu-border bg-nanhu-paper px-1.5 py-0.5 text-[10px] font-medium text-nanhu-ink-muted">
                    {{ taskTypeLabels[t.task_type] || t.task_type }}
                  </span>
                  <span v-if="t.origin === 'manual'" class="shrink-0 rounded bg-purple-100 px-1.5 py-0.5 text-[10px] font-semibold text-purple-800">
                    人工
                  </span>
                  <span v-if="t.room_no" class="shrink-0 font-semibold text-nanhu-jade">{{ t.room_no }} 室</span>
                  <b class="min-w-[120px] flex-1 truncate text-nanhu-ink" :title="t.title">{{ t.title }}</b>
                  <span class="shrink-0 text-[11px] text-nanhu-ink-muted">{{ departments[t.assignee_type ?? ''] ?? '值班员工' }}</span>
                  <span class="shrink-0 rounded bg-nanhu-paper px-1.5 py-0.5 text-[11px] font-medium text-nanhu-ink">
                    {{ taskStatusLabel(t.status) }}
                  </span>
                  <button
                    type="button"
                    :data-testid="`expand-task-${t.id}`"
                    class="action !min-h-7 !px-2 !py-1 !text-[11px]"
                    @click="toggleTaskExpanded(t.id)"
                  >
                    {{ expandedTaskIds.includes(t.id) ? '收起' : '详情' }}
                  </button>
                  <button
                    v-if="['pending', 'dispatched'].includes(t.status)"
                    class="action !min-h-7 !px-2 !py-1 !text-[11px]"
                    :disabled="invalid"
                    :data-testid="`start-task-${t.id}`"
                    @click="startTask(t)"
                  >开始处理</button>
                  <button
                    v-if="t.task_type === 'consumables_replenish' && !['completed', 'cancelled'].includes(t.status)"
                    class="action primary !min-h-7 !px-2.5 !py-1 !text-[11px]"
                    :disabled="invalid"
                    :data-testid="`receive-task-${t.id}`"
                    @click="receiveForTask(t)"
                  >
                    {{ t.payload?.in_transit_qty ? '核对在途' : '登记到货' }}
                  </button>
                  <button
                    v-else-if="!['completed', 'cancelled'].includes(t.status)"
                    class="action primary !min-h-7 !px-2.5 !py-1 !text-[11px]"
                    :data-testid="`complete-task-${t.id}`"
                    :disabled="invalid"
                    @click="completeTask(t, false)"
                  >
                    <CheckCircle2 />完成任务
                  </button>
                </div>

                <!-- Expanded detail drawer row -->
                <div v-if="expandedTaskIds.includes(t.id)" class="space-y-2 border-t border-dashed border-nanhu-border bg-nanhu-paper/75 px-9 py-2.5 text-xs">
                  <p v-if="t.detail" class="text-nanhu-ink-muted">{{ t.detail }}</p>
                  <p v-if="t.payload?.pending && Object.keys(t.payload.pending).length" class="text-nanhu-cinnabar">
                    仍有耗材待补发，请在库存页核对领用。
                  </p>
                  <div v-if="parseTaskBom(t).length" class="flex flex-wrap gap-1.5">
                    <span
                      v-for="bom in parseTaskBom(t)"
                      :key="bom.label"
                      class="rounded border border-nanhu-border bg-white px-2 py-0.5 text-[11px] text-nanhu-ink-muted"
                    >
                      {{ bom.label }} ×{{ bom.qty }}
                    </span>
                  </div>
                  <div class="flex flex-wrap items-center justify-between gap-2 pt-0.5 text-[11px] text-nanhu-ink-muted">
                    <span>来源：{{ t.origin === 'manual' ? '人工创建' : '系统规则自动派发' }}<template v-if="t.is_exception"> · 已置顶告警</template></span>
                    <button
                      v-if="!view.stats.read_only && !['completed', 'cancelled'].includes(t.status) && ['turnover_clean', 'rush_turnover'].includes(t.task_type) && rooms.some(r => r.room_no === t.room_no && r.status === 'dirty')"
                      class="action"
                      :disabled="invalid"
                      @click="completeTask(t, true)"
                    >
                      完成并转空净
                    </button>
                  </div>
                </div>
              </li>
            </ul>
          </div>

          <div v-if="taskPages > 1" class="flex items-center justify-end gap-3 text-xs">
            <button class="action" :disabled="tasksLoading || taskPage === 1" @click="taskPage--">上一页</button>
            <span class="tabular-nums">第 {{ taskPage }} / {{ taskPages }} 页</span>
            <button class="action" :disabled="tasksLoading || taskPage === taskPages" @click="taskPage++">下一页</button>
          </div>
        </div>
      </section>

      <PmsOpsRulesModal
        :open="rulesModalOpen"
        :rules="view.ops_rules || null"
        :revision="view.source_revision || ''"
        @close="rulesModalOpen = false"
        @saved="onRulesSaved"
      />
      <PmsManualTaskModal
        :open="manualTaskOpen"
        :rooms="rooms"
        :revision="view.source_revision || ''"
        @close="manualTaskOpen = false"
        @created="onManualTaskCreated"
      />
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
.pms .floor-choice { @apply flex min-w-16 flex-1 items-baseline justify-center gap-1.5 whitespace-nowrap rounded-lg bg-nanhu-paper px-2 py-2 text-sm font-semibold tabular-nums text-nanhu-jade hover:bg-nanhu-mist disabled:cursor-not-allowed disabled:opacity-40; }
.pms .floor-choice[aria-pressed=true] { @apply bg-nanhu-jade text-white; }
.pms .floor-choice span { @apply text-[11px] font-normal opacity-80; }
.pms .booking-table tr:hover { @apply bg-nanhu-paper; }
@media (max-width: 720px) {
  .pms .booking-table, .pms .booking-table tbody { display: block; }
  .pms .booking-table thead { display: none; }
  .pms .booking-table tr { @apply grid grid-cols-[auto_1fr_auto] items-center gap-x-2 gap-y-1 border-b border-nanhu-border py-3; }
  .pms .booking-table td { @apply min-w-0 border-0 p-0; }
  .pms .booking-table td:nth-child(3) { grid-area: 2 / 1 / 3 / -1; }
  .pms .booking-table td:last-child:nth-child(5) { grid-column: 1 / -1; }
}
.pms .dot { @apply h-2 w-2 rounded-full !bg-current; }
.pms .tile { @apply flex min-w-0 flex-col items-center rounded-lg border px-1 py-2 leading-4 hover:brightness-95; }
.pms .tile[aria-pressed=true] { @apply ring-2 ring-nanhu-jade ring-offset-1; }
.pms .vacant_clean, .pms .checked_in { @apply border-emerald-200 bg-emerald-50 text-emerald-800; }
.pms .occupied { @apply border-blue-200 bg-blue-50 text-blue-800; }
.pms .expected_arrival { @apply border-teal-200 bg-teal-50 text-teal-800; }
.pms .expected_departure { @apply border-orange-200 bg-orange-50 text-orange-800; }
.pms .dirty, .pms .reserved { @apply border-amber-200 bg-amber-50 text-amber-800; }
.pms .maintenance, .pms .review { @apply border-rose-200 bg-rose-50 text-rose-800; }
.pms th, .pms td { @apply border-b border-nanhu-border/70 py-2.5 pr-3 tabular-nums last:pr-0; }
.pms th { @apply text-xs font-medium text-nanhu-ink-muted; }
.pms .tag { @apply inline-block rounded-md border px-2 py-1 text-xs; }
</style>
