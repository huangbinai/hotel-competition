<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { routeLocationKey, routerKey } from 'vue-router'
import {
  AlertTriangle,
  BedDouble,
  CalendarDays,
  CheckCircle2,
  ClipboardList,
  CreditCard,
  Filter,
  PackageCheck,
  Plus,
  Search,
  SlidersHorizontal
} from 'lucide-vue-next'
import { useBotState } from '@/composables/useBotState'
import {
  CORE_ROOM_STATUS_LABELS as coreLabels,
  formatPoiName,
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
import SupplyWorkspace from '@/components/SupplyWorkspace.vue'
import SupplyDialog from '@/components/SupplyDialog.vue'
import CheckinCompanion from '@/components/dispatch/CheckinCompanion.vue'
import PmsSlideDrawer from '@/components/PmsSlideDrawer.vue'
import PmsBookingModal from '@/components/PmsBookingModal.vue'
import PmsOpsRulesModal from '@/components/PmsOpsRulesModal.vue'
import PmsManualTaskModal from '@/components/PmsManualTaskModal.vue'

const { showToast, refreshAll, pmsEvent, summary, activeTask: robotActiveTask, snapshot } = useBotState()
const view = ref<PmsOverview | null>(null)
const route = inject(routeLocationKey, null)
const router = inject(routerKey, null)
const supplyItem = computed(() => typeof route?.query.item === 'string' ? route.query.item : undefined)
const tab = ref<'rooms' | 'bookings' | 'checkin' | 'forecast' | 'tasks'>('rooms')
const checkinAttention = computed(() => Boolean(robotActiveTask.value?.kind === 'checkin' || snapshot.privacy_session_id))
const checkinDestination = computed(() => {
  const t = robotActiveTask.value
  if (!t) return '一楼自助入住机'
  return String(t.custom_label || '').trim() || formatPoiName(String(t.target_poi || t.poi_id || '')) || '当前路线'
})
let followingCompanion = false
watch([() => robotActiveTask.value?.kind, () => snapshot.privacy_session_id], ([kind, privacy]) => {
  if (kind === 'checkin' || privacy) {
    followingCompanion = true
    if (route?.query.tab !== 'tasks' && route?.query.tab !== 'forecast') {
      tab.value = 'checkin'
    }
  } else if (kind && followingCompanion) {
    followingCompanion = false
    if (kind === 'nav' && router) void router.push('/dispatch')
  }
})
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const roomFilter = ref('')
const floor = ref('')
const search = ref('')
const selected = ref('')
const unavailableRoom = ref('')
const bookingSearch = ref('')
const bookingFilter = ref('')
const bookingPage = ref(1)
const bookingSize = ref(10)
const bookingFormOpen = ref(false)
const cancelTarget = ref<PmsBooking | null>(null)
const exceptionsDrawerOpen = ref(false)
const requestedHorizon = Number(route?.query.horizon)
const horizonDays = ref<number | undefined>([3, 5, 7].includes(requestedHorizon) ? requestedHorizon : undefined)
const taskFilter = ref<'open' | 'all' | 'done'>('open')
const taskSearch = ref('')
const taskDepartment = ref('')
const taskPriority = ref('')
const taskOrigin = ref('')
const taskFilterPopoverOpen = ref(false)
const taskFilterRef = ref<HTMLElement | null>(null)
const taskDrawerId = ref<number | null>(null)

watch(() => route?.fullPath, () => {
  if (route?.query.tab === 'forecast') {
    tab.value = 'forecast'
    return
  }
  if (route?.query.tab === 'checkin') {
    tab.value = 'checkin'
    if (router) {
      const rest = { ...route.query }
      delete rest.tab
      void router.replace({ query: rest })
    }
    return
  }
  if (route?.query.tab !== 'tasks') return
  tab.value = 'tasks'
  taskFilter.value = 'open'
  taskOrigin.value = route.query.origin === 'checkin' ? 'checkin' : ''
  taskSearch.value = taskDepartment.value = taskPriority.value = ''
  if (router && (route.query.tab || route.query.origin)) {
    const rest = { ...route.query }
    delete rest.tab
    delete rest.origin
    void router.replace({ query: rest })
  }
}, { immediate: true })

const taskPageSize = ref(50)
const selectedTaskIds = ref<number[]>([])
const rulesModalOpen = ref(false)
const manualTaskOpen = ref(false)
const form = reactive({ booking_ref: '', guest_label: '', room_no: '', check_in: '', check_out: '' })
const rooms = computed(() => view.value?.rooms ?? [])
const roomMap = computed(() => Object.fromEntries(rooms.value.map(r => [r.room_no, r])))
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
const urgentTaskCount = computed(() => tasks.value.filter(t => !['completed', 'cancelled'].includes(t.status) && (t.priority === 'urgent' || t.is_exception)).length)
const inProgressTaskCount = computed(() => tasks.value.filter(t => t.status === 'in_progress').length)

const filterButtons = computed(() => {
  const list: Array<{ key: string; title: string; count: number; dotClass?: string }> = [
    { key: '', title: '全部', count: rooms.value.length },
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

const bookingStatusChips = [
  { key: '', label: '全部' },
  { key: 'checked_out', label: '已退房' },
  { key: 'cancelled', label: '已取消' }
]

function matchesBooking(b: PmsBooking, key: string) {
  if (key === 'arrival') return b.status === 'reserved' && b.check_in === today.value
  if (key === 'departure') return b.status === 'checked_in' && b.check_out === today.value
  return !key || b.status === key
}

function nightsBetween(checkIn?: string | null, checkOut?: string | null): number | null {
  if (!checkIn || !checkOut) return null
  const start = Date.parse(checkIn)
  const end = Date.parse(checkOut)
  if (Number.isNaN(start) || Number.isNaN(end) || end <= start) return null
  return Math.round((end - start) / 86400000)
}

const bookingCounts = computed(() => ({
  arrival: bookings.value.filter(b => matchesBooking(b, 'arrival')).length,
  departure: bookings.value.filter(b => matchesBooking(b, 'departure')).length,
  checked_in: bookings.value.filter(b => b.status === 'checked_in').length,
  reserved: bookings.value.filter(b => b.status === 'reserved').length
}))

const searchedBookings = computed(() => bookings.value.filter(b =>
  `${b.booking_ref} ${b.room_no} ${roomMap.value[b.room_no]?.label || ''} ${b.guest_label}`.toLowerCase().includes(bookingSearch.value.trim().toLowerCase())))
const filteredBookings = computed(() => searchedBookings.value.filter(b => matchesBooking(b, bookingFilter.value)))
const bookingPages = computed(() => Math.max(1, Math.ceil(filteredBookings.value.length / bookingSize.value)))
const visibleBookings = computed(() => filteredBookings.value.slice(
  (bookingPage.value - 1) * bookingSize.value, bookingPage.value * bookingSize.value))
watch([bookingSearch, bookingFilter, bookingSize], () => { bookingPage.value = 1; cancelTarget.value = null })
watch(bookingPages, pages => { bookingPage.value = Math.min(bookingPage.value, pages) })
watch(bookingPage, () => { cancelTarget.value = null })

const taskPage = ref(1)
const pageTasks = ref<PmsTask[]>([])
const pageTotal = ref<number | null>(null)
const tasksLoading = ref(false)
const taskError = ref('')
const activeTaskFilterCount = computed(() =>
  Number(Boolean(taskDepartment.value)) + Number(Boolean(taskPriority.value)) + Number(Boolean(taskOrigin.value))
)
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
  pageTotal.value = null
  selectedTaskIds.value = []
})
watch(taskPages, pages => {
  if (taskPage.value > pages) taskPage.value = pages
})
watch(taskPage, () => {
  selectedTaskIds.value = []
})
watch([tab, taskFilter, taskPage, taskSearch, taskDepartment, taskPriority, taskOrigin, taskPageSize, view], async (_, __, onCleanup) => {
  const revision = view.value?.source_revision
  let isCurrent = true
  onCleanup(() => { isCurrent = false })
  tasksLoading.value = false
  taskError.value = ''
  const needRemote = hasActiveTaskFilters.value || taskCount.value > tasks.value.length || taskPageSize.value < 50
  if (tab.value !== 'tasks' || !revision || !needRemote) {
    pageTasks.value = []
    pageTotal.value = null
    return
  }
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
    if (!isCurrent) return
    if (result.source_revision !== revision) { await load(); return }
    const nextTotal = typeof result.total === 'number' ? result.total : null
    pageTasks.value = result.tasks
    pageTotal.value = nextTotal
    if (nextTotal !== null) {
      const nextPages = Math.max(1, Math.ceil(nextTotal / taskPageSize.value))
      if (taskPage.value > nextPages) taskPage.value = nextPages
    }
  } catch (err) {
    if (isCurrent) taskError.value = formatApiError(err)
  } finally { if (isCurrent) tasksLoading.value = false }
})

const filteredTasks = computed(() => {
  if (hasActiveTaskFilters.value || taskCount.value > tasks.value.length || taskPageSize.value < 50) return pageTasks.value
  if (taskFilter.value === 'open') return tasks.value.filter(t => !['completed', 'cancelled'].includes(t.status))
  if (taskFilter.value === 'done') return tasks.value.filter(t => ['completed', 'cancelled'].includes(t.status))
  return tasks.value
})

const activeTask = computed<PmsTask | null>(() => {
  if (taskDrawerId.value === null) return null
  return filteredTasks.value.find(t => t.id === taskDrawerId.value)
    ?? tasks.value.find(t => t.id === taskDrawerId.value)
    ?? null
})

function openTaskDrawer(id: number) {
  taskDrawerId.value = id
}

function toggleTaskSelected(id: number) {
  selectedTaskIds.value = selectedTaskIds.value.includes(id)
    ? selectedTaskIds.value.filter(x => x !== id)
    : [...selectedTaskIds.value, id]
}

const selectableOpenIds = computed(() => filteredTasks.value.filter(t => !['completed', 'cancelled'].includes(t.status)).map(t => t.id))
watch(selectableOpenIds, ids => {
  if (!selectedTaskIds.value.length) return
  const allowed = new Set(ids)
  const pruned = selectedTaskIds.value.filter(id => allowed.has(id))
  if (pruned.length !== selectedTaskIds.value.length) selectedTaskIds.value = pruned
})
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
    return skipCount ? `已批量${verb} ${okCount} 项，跳过 ${skipCount} 项（${res.skipped[0].detail}）` : `已批量${verb} ${okCount} 项任务`
  })
}

function clearTaskFilters() {
  taskSearch.value = taskDepartment.value = taskPriority.value = taskOrigin.value = ''
  taskFilterPopoverOpen.value = false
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
    selectedTaskIds.value = []
    if (data.staff_tasks_supported === false && tab.value === 'tasks') tab.value = 'rooms'
    selected.value = floor.value = roomFilter.value = search.value = bookingSearch.value = bookingFilter.value = unavailableRoom.value = ''
    bookingPage.value = 1
    bookingFormOpen.value = false
    cancelTarget.value = null
    taskDrawerId.value = null
    exceptionsDrawerOpen.value = false
    Object.assign(form, { booking_ref: '', guest_label: '', room_no: '', check_in: today.value, check_out: nextDay(today.value) })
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
    cancelTarget.value = null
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
      ...form,
      booking_ref: form.booking_ref.trim() || `BK-${crypto.getRandomValues(new Uint32Array(1))[0].toString(36).toUpperCase()}`
    }, rev)
    const masked = result.booking.guest_label !== form.guest_label.trim()
    form.booking_ref = form.guest_label = form.room_no = bookingSearch.value = bookingFilter.value = ''
    bookingFormOpen.value = false
    bookingPage.value = 1
    return `${result.booking.room_no} 室预订成功${masked ? '，称呼已脱敏为' + result.booking.guest_label : ''}`
  })
}

function act(b: PmsBooking, action: 'checkin' | 'checkout' | 'cancel') {
  void write(async rev => {
    const res = await api.bookingAction(b.id, action, rev)
    if (!res.ok) throw new Error(res.detail || res.error || '操作未完成，请核对房态')
    return {
      checkin: '入住成功，已同步房态',
      checkout: res.room?.status === 'occupied' ? '仍有在住订单，请核对' : '退房成功，已登记耗材并生成清洁工单',
      cancel: '预订已取消，已释放预订时段'
    }[action]
  })
}

function checkoutById(bookingId: number) {
  void write(async rev => {
    const res = await api.bookingAction(bookingId, 'checkout', rev)
    if (!res.ok) throw new Error(res.detail || res.error || '退房操作未完成')
    return res.room?.status === 'occupied' ? '仍有在住订单，请核对' : '退房成功，已登记耗材并生成清洁工单'
  })
}

const inventoryPanel = ref<InstanceType<typeof SupplyWorkspace> | null>(null)
function openSupplyTask(label: string, id: number) {
  taskFilter.value = 'open'
  taskPage.value = 1
  taskSearch.value = label
  taskPriority.value = taskDepartment.value = taskOrigin.value = ''
  taskDrawerId.value = id
  tab.value = 'tasks'
}

async function receiveForTask(t: PmsTask) {
  taskDrawerId.value = null
  tab.value = 'forecast'
  await nextTick()
  if (t.item) await inventoryPanel.value?.receive(t.item)
}

function startTask(t: PmsTask) {
  void write(async rev => {
    await api.startPmsTask(t.id, rev)
    if (t.task_type === 'checkin_help') return '已接手入住求助，请到一楼自助入住机旁协助'
    return '工单已转为处理中'
  })
}

function completeTask(t: PmsTask, completeCleaning = false) {
  void write(async rev => {
    await api.completePmsTask(t.id, rev, completeCleaning)
    if (t.task_type === 'checkin_help') return '求助工单已结单，隐私运动锁需另行现场确认'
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

function taskOriginLabel(origin?: string): string {
  return origin === 'checkin' ? '入住陪护求助' : origin === 'manual' ? '人工创建' : '系统规则自动派发'
}

function inStay(b: PmsBooking) {
  return (!b.check_in || b.check_in <= today.value) && (!b.check_out || b.check_out > today.value)
}

function showBookings(no: string) {
  bookingFormOpen.value = false
  exceptionsDrawerOpen.value = false
  bookingPage.value = 1
  bookingSearch.value = no
  bookingFilter.value = ''
  cancelTarget.value = null
  selected.value = ''
  tab.value = 'bookings'
}

function inspectRoom(no: string) {
  exceptionsDrawerOpen.value = false
  taskDrawerId.value = null
  tab.value = 'rooms'
  roomFilter.value = search.value = ''
  floor.value = String(rooms.value.find(r => r.room_no === no)?.floor ?? '')
  selected.value = no
}

function filterExceptionRooms(type: 'overdue_checkout' | 'rush_room') {
  exceptionsDrawerOpen.value = false
  tab.value = 'rooms'
  roomFilter.value = type
  search.value = ''
  selected.value = ''
}

function openBookingFromRoom(roomNo: string) {
  selected.value = ''
  form.room_no = roomNo
  bookingFormOpen.value = true
  tab.value = 'bookings'
}

function handleDocumentClick(event: MouseEvent) {
  if (!taskFilterPopoverOpen.value) return
  const target = event.target as Node | null
  if (taskFilterRef.value && target && !taskFilterRef.value.contains(target)) {
    taskFilterPopoverOpen.value = false
  }
}

watch(taskFilterPopoverOpen, isOpen => {
  if (typeof window === 'undefined') return
  if (isOpen) window.addEventListener('click', handleDocumentClick, true)
  else window.removeEventListener('click', handleDocumentClick, true)
})

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') window.removeEventListener('click', handleDocumentClick, true)
})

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
    <div v-if="loading && !view" class="nanhu-card p-10 text-center text-nanhu-ink-muted">正在读取房态与库存…</div>

    <template v-if="view">
      <!-- Unified compact top header (stays consistent across all 4 tabs) -->
      <header class="nanhu-card flex flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-5">
        <div class="flex flex-wrap items-center gap-2.5">
          <h1 class="panel-heading">房态与业务</h1>
          <span class="rounded-md bg-nanhu-mist px-2 py-0.5 text-xs font-semibold text-nanhu-jade">
            {{ view.stats.total_rooms }} 间客房
          </span>
          <span class="hidden text-xs tabular-nums text-nanhu-ink-muted sm:inline">
            营业日 {{ today }}
          </span>
        </div>
        <div v-if="exceptions.length" class="flex flex-wrap items-center gap-2">
          <button
            type="button"
            data-testid="pms-exceptions-trigger"
            class="inline-flex min-h-8 items-center gap-1.5 rounded-full border border-rose-200 bg-rose-50 px-3 py-1 text-xs font-semibold text-nanhu-cinnabar transition hover:bg-rose-100"
            @click="exceptionsDrawerOpen = true"
          >
            <AlertTriangle class="h-3.5 w-3.5" />
            <span>运营异常 {{ exceptions.length }}</span>
          </button>
        </div>
      </header>

      <!-- Main tabbed workspace card -->
      <section class="nanhu-card overflow-hidden">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-nanhu-border px-3 py-2.5 sm:px-5">
          <div role="tablist" aria-label="房态与业务" class="pms-tabs flex flex-wrap gap-1 rounded-xl bg-nanhu-mist p-1">
            <button role="tab" data-testid="pms-tab-rooms" :aria-selected="tab === 'rooms'" @click="tab = 'rooms'">
              <BedDouble />实时房态
            </button>
            <button role="tab" data-testid="pms-tab-bookings" :aria-selected="tab === 'bookings'" @click="tab = 'bookings'">
              <CalendarDays />预订与入住
            </button>
            <button role="tab" data-testid="pms-tab-checkin" :aria-selected="tab === 'checkin'" @click="tab = 'checkin'">
              <CreditCard />自助入住
              <span v-if="checkinAttention" class="h-2 w-2 rounded-full bg-nanhu-cinnabar" aria-label="有活跃入住伴随或隐私锁" />
            </button>
            <button role="tab" data-testid="pms-tab-forecast" :aria-selected="tab === 'forecast'" @click="tab = 'forecast'">
              <PackageCheck />耗材预测
            </button>
            <button
              v-if="view.staff_tasks_supported !== false"
              role="tab"
              data-testid="pms-tab-tasks"
              :aria-selected="tab === 'tasks'"
              @click="tab = 'tasks'"
            >
              <ClipboardList />运维任务
              <span v-if="openTaskCount" class="rounded-full bg-nanhu-jade px-1.5 py-0.5 text-[10px] leading-none text-white">
                {{ openTaskCount }}
              </span>
            </button>
          </div>
          <span class="text-xs tabular-nums text-nanhu-ink-muted sm:hidden">营业日 {{ today }}</span>
        </div>

        <!-- Tab 1: Live Room Status Matrix -->
        <div v-if="tab === 'rooms'" class="space-y-3.5 p-3.5 sm:p-5">
          <section class="grid grid-cols-2 gap-2.5 md:grid-cols-4" aria-label="核心房态统计">
            <button class="kpi-card" :class="{ active: roomFilter === 'vacant_clean' }" @click="roomFilter = roomFilter === 'vacant_clean' ? '' : 'vacant_clean'">
              <span>空净</span>
              <strong>{{ coreCounts.vacant_clean }} 间</strong>
              <small>待洁 {{ physicalCounts.dirty }} · 维修 {{ physicalCounts.maintenance }}</small>
            </button>
            <button class="kpi-card" :class="{ active: roomFilter === 'occupied' }" @click="roomFilter = roomFilter === 'occupied' ? '' : 'occupied'">
              <span>在住</span>
              <strong>{{ coreCounts.occupied }} 间</strong>
              <small>入住率 {{ (view.stats.occupancy_rate * 100).toFixed(1) }}%</small>
            </button>
            <button class="kpi-card" :class="{ active: roomFilter === 'expected_arrival' }" @click="roomFilter = roomFilter === 'expected_arrival' ? '' : 'expected_arrival'">
              <span>预抵</span>
              <strong>{{ coreCounts.expected_arrival }} 间</strong>
              <small>待入住 {{ bookingCounts.reserved }} 笔<template v-if="rushCount"> · 抢房 {{ rushCount }}</template></small>
            </button>
            <button class="kpi-card" :class="{ active: roomFilter === 'expected_departure' }" @click="roomFilter = roomFilter === 'expected_departure' ? '' : 'expected_departure'">
              <span>预离</span>
              <strong :class="{ '!text-nanhu-cinnabar': overdueCount > 0 }">{{ coreCounts.expected_departure }} 间</strong>
              <small><template v-if="overdueCount">超时未退 {{ overdueCount }} 间</template><template v-else>补货提醒 {{ view.stats.shortage_items }} 项</template></small>
            </button>
          </section>

          <div class="flex flex-wrap items-center gap-2">
            <label class="relative">
              <Search class="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-nanhu-ink-muted" />
              <input v-model="search" aria-label="搜索房号或房型" class="w-40 !pl-8" placeholder="房号或房型" />
            </label>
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

          <p v-if="!floorRooms.length" class="chart-empty">
            没有符合条件的客房 <button class="action" @click="search = roomFilter = ''">清除筛选</button>
          </p>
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

        <!-- Tab 2: Bookings & Check-in Desk -->
        <div v-else-if="tab === 'bookings'" class="space-y-3.5 p-3.5 sm:p-5">
          <section class="grid grid-cols-2 gap-2.5 md:grid-cols-4" aria-label="预订与入住统计">
            <button class="kpi-card" :class="{ active: bookingFilter === 'arrival' }" @click="bookingFilter = bookingFilter === 'arrival' ? '' : 'arrival'">
              <span>今日预抵</span>
              <strong>{{ bookingCounts.arrival }} 笔</strong>
              <small>待办理入住手续</small>
            </button>
            <button class="kpi-card" :class="{ active: bookingFilter === 'departure' }" @click="bookingFilter = bookingFilter === 'departure' ? '' : 'departure'">
              <span>今日预离</span>
              <strong>{{ bookingCounts.departure }} 笔</strong>
              <small>待办理退房结算</small>
            </button>
            <button class="kpi-card" :class="{ active: bookingFilter === 'checked_in' }" @click="bookingFilter = bookingFilter === 'checked_in' ? '' : 'checked_in'">
              <span>当前在住</span>
              <strong>{{ bookingCounts.checked_in }} 笔</strong>
              <small>活跃在住订单</small>
            </button>
            <button class="kpi-card" :class="{ active: bookingFilter === 'reserved' }" @click="bookingFilter = bookingFilter === 'reserved' ? '' : 'reserved'">
              <span>有效预订</span>
              <strong>{{ bookingCounts.reserved }} 笔</strong>
              <small>含今日及未来预订</small>
            </button>
          </section>

          <div class="flex flex-wrap items-center justify-between gap-2.5">
            <div class="flex flex-wrap items-center gap-1" role="group" aria-label="订单状态筛选">
              <button
                v-for="f in bookingStatusChips"
                :key="f.key"
                class="filter"
                :aria-pressed="bookingFilter === f.key"
                @click="bookingFilter = f.key"
              >
                {{ f.label }} {{ searchedBookings.filter(b => matchesBooking(b, f.key)).length }}
              </button>
            </div>
            <div class="flex flex-wrap items-center gap-2">
              <label class="relative">
                <Search class="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-nanhu-ink-muted" />
                <input v-model="bookingSearch" aria-label="搜索订单" placeholder="单号、房号、房型或称呼" class="w-48 !pl-8" />
              </label>
              <button
                v-if="!view.stats.read_only"
                type="button"
                class="action primary h-9"
                data-testid="toggle-booking-form"
                @click="bookingFormOpen = true"
              >
                <Plus />新建预订
              </button>
            </div>
          </div>

          <p v-if="!filteredBookings.length" class="chart-empty">暂无符合条件的订单</p>
          <div v-else class="overflow-x-auto rounded-xl border border-nanhu-border bg-white">
            <table class="booking-table w-full text-left text-xs sm:text-[13px]">
              <thead>
                <tr>
                  <th>房号与房型</th>
                  <th>宾客 / 单号</th>
                  <th>入离日期与晚数</th>
                  <th>状态</th>
                  <th v-if="!view.stats.read_only" class="text-right">前台操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="b in visibleBookings" :key="b.id" :data-testid="`booking-${b.id}`">
                  <td>
                    <div class="font-semibold text-nanhu-jade">{{ b.room_no }}</div>
                    <div class="text-[11px] text-nanhu-ink-muted">{{ roomMap[b.room_no]?.label || '客房' }}</div>
                  </td>
                  <td>
                    <div class="flex flex-wrap items-center gap-1.5">
                      <span class="font-medium text-nanhu-ink">{{ b.guest_label }}</span>
                    </div>
                    <div class="max-w-52 truncate font-mono text-[11px] text-nanhu-ink-muted" :title="b.booking_ref">
                      {{ b.booking_ref }}
                    </div>
                  </td>
                  <td>
                    <div class="tabular-nums">{{ b.check_in || '待核对' }} → {{ b.check_out || '待核对' }}</div>
                    <div v-if="nightsBetween(b.check_in, b.check_out)" class="text-[11px] text-nanhu-ink-muted">
                      共 {{ nightsBetween(b.check_in, b.check_out) }} 晚
                    </div>
                  </td>
                  <td>
                    <span :class="['tag', b.status]">{{ bookingLabels[b.status] }}</span>
                  </td>
                  <td v-if="!view.stats.read_only" class="text-right">
                    <div class="flex justify-end gap-2">
                      <template v-if="b.status === 'reserved'">
                        <button class="action primary !min-h-7 !px-2.5 !py-1" :disabled="invalid || !inStay(b)" :title="inStay(b) ? '办理入住' : '当前日期不在入住期间'" @click="act(b, 'checkin')">入住</button>
                        <button class="action !min-h-7 !px-2.5 !py-1" :disabled="invalid" @click="cancelTarget = b">取消预订</button>
                      </template>
                      <button v-if="b.status === 'checked_in'" class="action !min-h-7 !px-2.5 !py-1" :disabled="invalid" @click="act(b, 'checkout')">退房</button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div class="flex flex-wrap items-center justify-end gap-2 text-xs text-nanhu-ink-muted">
            <span class="mr-auto tabular-nums">共 {{ filteredBookings.length }} 笔订单</span>
            <select v-model.number="bookingSize" aria-label="每页订单数">
              <option v-for="n in [10, 20, 50]" :key="n" :value="n">每页 {{ n }} 笔</option>
            </select>
            <button class="action" :disabled="bookingPage <= 1" @click="bookingPage--">上一页</button>
            <span class="tabular-nums">{{ bookingPage }} / {{ bookingPages }}</span>
            <button class="action" :disabled="bookingPage >= bookingPages" @click="bookingPage++">下一页</button>
          </div>
        </div>

        <!-- Tab 3: Self Check-in Companion -->
        <div v-else-if="tab === 'checkin'" data-testid="pms-panel-checkin" class="p-3.5 sm:p-5">
          <CheckinCompanion :visible="tab === 'checkin'" :destination="checkinDestination" />
        </div>

        <!-- Tab 4: Consumables Forecast & Inventory -->
        <SupplyWorkspace
          v-else-if="tab === 'forecast'"
          ref="inventoryPanel"
          :key="view.source_revision"
          :initial-item="supplyItem"
          :initial-analysis="typeof route?.query.analysis === 'string' ? route.query.analysis : undefined"
          :view="view"
          :disabled="invalid"
          :horizon-days="view.horizon_days ?? horizonDays"
          @changed="load(); refreshAll(true)"
          @horizon-change="handleHorizonChange"
          @open-tasks="openSupplyTask"
        />

        <!-- Tab 4: Commercial Staff Tasks Workbench -->
        <div v-else class="space-y-3.5 p-3.5 sm:p-5" data-testid="pms-tasks-panel">
          <div v-if="taskOrigin === 'checkin'" class="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-nanhu-mist px-3.5 py-2.5 text-xs leading-5 text-nanhu-ink">
            <p>一楼自助入住机求助。请先接手，到现场协助后再结单。隐私锁需单独确认。</p>
            <button type="button" class="inline-flex min-h-8 items-center font-semibold text-nanhu-jade underline" @click="tab = 'checkin'">
              返回陪护与隐私锁
            </button>
          </div>

          <!-- 4 Task KPI Cards -->
          <section class="grid grid-cols-2 gap-2.5 md:grid-cols-4" aria-label="运维任务统计">
            <button class="kpi-card" :class="{ active: taskFilter === 'open' && !taskPriority }" @click="taskFilter = 'open'; taskPriority = ''">
              <span>待处理工单</span>
              <strong>{{ openTaskCount }} 单</strong>
              <small>含待处理、已派单与处理中</small>
            </button>
            <button class="kpi-card" :class="{ active: taskPriority === 'urgent' }" @click="taskFilter = 'open'; taskPriority = taskPriority === 'urgent' ? '' : 'urgent'">
              <span>加急 / 异常</span>
              <strong :class="{ '!text-nanhu-cinnabar': urgentTaskCount > 0 }">{{ urgentTaskCount }} 单</strong>
              <small>点击筛选加急任务</small>
            </button>
            <button class="kpi-card" @click="taskFilter = 'open'; taskPriority = ''">
              <span>处理中</span>
              <strong>{{ inProgressTaskCount }} 单</strong>
              <small>当前页正在跟进</small>
            </button>
            <button class="kpi-card" :class="{ active: taskFilter === 'done' }" @click="taskFilter = 'done'; taskPriority = ''">
              <span>已完结</span>
              <strong>{{ Math.max(0, taskCount - openTaskCount) }} 单</strong>
              <small>历史已完成与已取消</small>
            </button>
          </section>

          <!-- Single-row unified task toolbar -->
          <div class="flex flex-wrap items-center justify-between gap-2.5">
            <div class="flex flex-wrap items-center gap-2">
              <div class="flex items-center gap-1 rounded-lg bg-nanhu-paper p-0.5" role="group" aria-label="工单状态切换">
                <button class="filter" :aria-pressed="taskFilter === 'open'" @click="taskFilter = 'open'">
                  待处理<template v-if="!hasActiveTaskFilters"> ({{ openTaskCount }})</template>
                </button>
                <button class="filter" :aria-pressed="taskFilter === 'all'" @click="taskFilter = 'all'">
                  全部<template v-if="!hasActiveTaskFilters"> ({{ taskCount }})</template>
                </button>
                <button class="filter" :aria-pressed="taskFilter === 'done'" @click="taskFilter = 'done'">
                  已完结<template v-if="!hasActiveTaskFilters"> ({{ Math.max(0, taskCount - openTaskCount) }})</template>
                </button>
              </div>
              <label class="relative">
                <Search class="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-nanhu-ink-muted" />
                <input v-model="taskSearch" aria-label="搜索任务" class="w-44 !pl-8" placeholder="房号、标题或耗材" />
              </label>
              <span v-if="hasActiveTaskFilters && pageTotal !== null" class="text-xs text-nanhu-ink-muted">
                符合筛选 {{ pageTotal }} 张
              </span>
            </div>

            <div class="flex flex-wrap items-center gap-2">
              <div ref="taskFilterRef" class="relative">
                <button
                  type="button"
                  data-testid="task-filter-toggle"
                  class="action h-9"
                  :class="{ '!border-nanhu-jade !bg-nanhu-mist': activeTaskFilterCount > 0 }"
                  :aria-expanded="taskFilterPopoverOpen"
                  @click="taskFilterPopoverOpen = !taskFilterPopoverOpen"
                >
                  <Filter class="h-3.5 w-3.5" />
                  筛选
                  <span v-if="activeTaskFilterCount" class="rounded-full bg-nanhu-jade px-1.5 py-0.5 text-[10px] leading-none text-white">
                    {{ activeTaskFilterCount }}
                  </span>
                </button>
                <div
                  v-if="taskFilterPopoverOpen"
                  class="absolute right-0 top-[calc(100%+6px)] z-30 w-64 space-y-2.5 rounded-xl border border-nanhu-border bg-white p-3.5 text-xs shadow-xl"
                >
                  <label class="block space-y-1">
                    <span class="font-medium text-nanhu-ink-muted">负责部门</span>
                    <select v-model="taskDepartment" aria-label="负责部门" class="w-full">
                      <option value="">全部部门</option>
                      <option v-for="(label, key) in departments" :key="key" :value="key">{{ label }}</option>
                    </select>
                  </label>
                  <label class="block space-y-1">
                    <span class="font-medium text-nanhu-ink-muted">优先级</span>
                    <select v-model="taskPriority" aria-label="优先级" class="w-full">
                      <option value="">全部优先级</option>
                      <option value="urgent">加急</option>
                      <option value="high">优先</option>
                      <option value="normal">常规</option>
                    </select>
                  </label>
                  <label class="block space-y-1">
                    <span class="font-medium text-nanhu-ink-muted">任务来源</span>
                    <select v-model="taskOrigin" aria-label="任务来源" class="w-full">
                      <option value="">全部来源</option>
                      <option value="auto">自动规则</option>
                      <option value="manual">人工创建</option>
                      <option value="checkin">入住求助</option>
                    </select>
                  </label>
                  <label class="block space-y-1">
                    <span class="font-medium text-nanhu-ink-muted">每页条数</span>
                    <select v-model.number="taskPageSize" aria-label="每页任务数" class="w-full">
                      <option :value="10">每页 10 条</option>
                      <option :value="20">每页 20 条</option>
                      <option :value="50">每页 50 条</option>
                    </select>
                  </label>
                  <div class="flex items-center justify-between pt-1">
                    <button v-if="hasActiveTaskFilters" type="button" class="text-nanhu-cinnabar hover:underline" @click="clearTaskFilters">
                      清除筛选
                    </button>
                    <button type="button" class="action ml-auto !min-h-7 !py-1" @click="taskFilterPopoverOpen = false">
                      完成
                    </button>
                  </div>
                </div>
              </div>
              <button type="button" data-testid="open-ops-rules" class="action h-9" :disabled="invalid" @click="rulesModalOpen = true">
                <SlidersHorizontal />规则设置
              </button>
              <button type="button" data-testid="open-manual-task" class="action primary h-9" :disabled="invalid" @click="manualTaskOpen = true">
                <Plus />新建任务
              </button>
            </div>
          </div>

          <!-- Batch Action Bar -->
          <div v-if="selectedTaskIds.length" data-testid="pms-batch-bar" class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-nanhu-jade/35 bg-nanhu-mist px-3.5 py-2 text-xs">
            <span class="font-semibold text-nanhu-jade">已选中 {{ selectedTaskIds.length }} 项待处理任务</span>
            <div class="flex flex-wrap items-center gap-2">
              <button type="button" class="action" :disabled="invalid" @click="runBatchTasks('start')">批量开始</button>
              <button type="button" class="action primary" :disabled="invalid" @click="runBatchTasks('complete')">批量完成</button>
              <button type="button" class="action" @click="selectedTaskIds = []">取消选择</button>
            </div>
          </div>

          <p v-if="taskError" role="alert" class="text-nanhu-cinnabar">{{ taskError }}</p>
          <p v-else-if="tasksLoading" class="chart-empty">正在读取工单…</p>
          <p v-else-if="!filteredTasks.length" class="chart-empty">
            {{ taskOrigin === 'checkin' ? '当前筛选下没有入住求助工单' : '暂无匹配的运维任务' }}
            <button v-if="hasActiveTaskFilters" type="button" class="action" @click="clearTaskFilters">清除筛选</button>
          </p>

          <!-- Normalized 5-column commercial work order table -->
          <div v-else class="overflow-x-auto rounded-xl border border-nanhu-border bg-white">
            <table class="task-table w-full text-left text-xs sm:text-[13px]" aria-label="运维任务列表">
              <thead>
                <tr>
                  <th class="w-[40%] pl-4">
                    <div class="flex items-center gap-2">
                      <input
                        v-if="selectableOpenIds.length"
                        type="checkbox"
                        class="accent-nanhu-jade"
                        aria-label="全选本页待处理任务"
                        :checked="allVisibleSelected"
                        @change="toggleSelectAll"
                      />
                      <span>任务与房号</span>
                    </div>
                  </th>
                  <th>优先级 / 状态</th>
                  <th>负责部门</th>
                  <th>任务类型</th>
                  <th class="pr-4 text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="t in filteredTasks"
                  :key="t.id"
                  :data-testid="`pms-task-${t.id}`"
                  :class="{ 'bg-nanhu-mist/40': taskDrawerId === t.id }"
                  class="cursor-pointer transition hover:bg-nanhu-paper/70"
                  @click="openTaskDrawer(t.id)"
                >
                  <td class="pl-4">
                    <div class="flex items-center gap-2">
                      <input
                        v-if="!['completed', 'cancelled'].includes(t.status)"
                        type="checkbox"
                        class="shrink-0 accent-nanhu-jade"
                        :checked="selectedTaskIds.includes(t.id)"
                        :aria-label="`选择任务 ${t.title}`"
                        @click.stop
                        @change="toggleTaskSelected(t.id)"
                      />
                      <span v-else class="inline-block w-3.5 shrink-0" aria-hidden="true"></span>
                      <div class="min-w-0">
                        <div class="flex flex-wrap items-center gap-1.5">
                          <span v-if="t.room_no" class="shrink-0 rounded bg-nanhu-mist px-1.5 py-0.5 text-[11px] font-semibold text-nanhu-jade">
                            {{ t.room_no }} 室
                          </span>
                          <b class="truncate text-nanhu-ink" :title="t.title">
                            <template v-if="t.origin === 'checkin'">#{{ t.id }} · </template>{{ t.title }}
                          </b>
                          <span v-if="t.origin === 'manual'" class="shrink-0 rounded bg-purple-50 px-1.5 py-0.5 text-[10px] font-semibold text-purple-700">
                            人工
                          </span>
                        </div>
                        <p v-if="t.origin === 'checkin' && t.detail" class="mt-0.5 truncate text-[11px] text-nanhu-ink-muted" :title="t.detail">
                          {{ t.detail }}
                        </p>
                      </div>
                    </div>
                  </td>
                  <td>
                    <div class="flex flex-wrap items-center gap-1.5">
                      <span
                        class="rounded px-1.5 py-0.5 text-[11px] font-semibold"
                        :class="t.priority === 'urgent' ? 'bg-rose-100 text-rose-800' : t.priority === 'high' ? 'bg-amber-100 text-amber-800' : 'bg-nanhu-mist text-nanhu-jade'"
                      >
                        {{ taskPriorityLabel(t.priority) }}
                      </span>
                      <span class="rounded bg-nanhu-paper px-1.5 py-0.5 text-[11px] font-medium text-nanhu-ink-muted">
                        {{ taskStatusLabel(t.status) }}
                      </span>
                    </div>
                  </td>
                  <td class="whitespace-nowrap text-nanhu-ink-muted">
                    {{ departments[t.assignee_type ?? ''] ?? '值班员工' }}
                  </td>
                  <td class="whitespace-nowrap text-nanhu-ink-muted">
                    {{ taskTypeLabels[t.task_type] || t.task_type }}
                  </td>
                  <td class="whitespace-nowrap pr-4 text-right" @click.stop>
                    <div class="inline-flex items-center justify-end gap-1.5">
                      <button
                        v-if="t.task_type === 'consumables_replenish' && !['completed', 'cancelled'].includes(t.status)"
                        type="button"
                        class="action primary !min-h-7 !px-2.5 !py-1 !text-xs"
                        :disabled="invalid"
                        :data-testid="`receive-task-${t.id}`"
                        @click="receiveForTask(t)"
                      >
                        {{ t.payload?.in_transit_qty ? '核对在途' : '登记到货' }}
                      </button>
                      <button
                        v-else-if="t.task_type === 'checkin_help' && ['pending', 'dispatched'].includes(t.status)"
                        type="button"
                        class="action primary !min-h-7 !px-2.5 !py-1 !text-xs"
                        :disabled="invalid"
                        :data-testid="`start-task-${t.id}`"
                        @click="startTask(t)"
                      >
                        接手求助
                      </button>
                      <button
                        v-else-if="t.task_type === 'checkin_help' && t.status === 'in_progress'"
                        type="button"
                        class="action primary !min-h-7 !px-2.5 !py-1 !text-xs"
                        :disabled="invalid"
                        :data-testid="`complete-task-${t.id}`"
                        @click="completeTask(t, false)"
                      >
                        现场已处理，结单
                      </button>
                      <button
                        v-else-if="!['completed', 'cancelled'].includes(t.status) && t.task_type !== 'checkin_help'"
                        type="button"
                        class="action primary !min-h-7 !px-2.5 !py-1 !text-xs"
                        :disabled="invalid"
                        :data-testid="`complete-task-${t.id}`"
                        @click="completeTask(t, false)"
                      >
                        完成任务
                      </button>
                      <button
                        type="button"
                        class="action !min-h-7 !px-2 !py-1 !text-xs"
                        :data-testid="`expand-task-${t.id}`"
                        @click="openTaskDrawer(t.id)"
                      >
                        详情
                      </button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div v-if="taskPages > 1 || taskPage > 1" class="flex items-center justify-end gap-3 text-xs">
            <button class="action" :disabled="tasksLoading || taskPage === 1" @click="taskPage--">上一页</button>
            <span class="tabular-nums">第 {{ taskPage }} / {{ taskPages }} 页</span>
            <button class="action" :disabled="tasksLoading || taskPage === taskPages" @click="taskPage++">下一页</button>
          </div>
        </div>
      </section>

      <!-- Right Slide Drawer: Operational Exceptions -->
      <PmsSlideDrawer
        :open="exceptionsDrawerOpen"
        title="高优先级运营异常"
        :subtitle="`共 ${exceptions.length} 项待核查或处置`"
        testid="pms-exceptions-drawer"
        @close="exceptionsDrawerOpen = false"
      >
        <div class="space-y-3 text-xs">
          <div class="flex flex-wrap gap-1.5">
            <button v-if="overdueCount" type="button" class="rounded-md bg-rose-100 px-2.5 py-1 font-semibold text-rose-800 hover:bg-rose-200" @click="filterExceptionRooms('overdue_checkout')">
              超时未退 {{ overdueCount }} 间
            </button>
            <button v-if="rushCount" type="button" class="rounded-md bg-amber-100 px-2.5 py-1 font-semibold text-amber-800 hover:bg-amber-200" @click="filterExceptionRooms('rush_room')">
              抢房风险 {{ rushCount }} 间
            </button>
            <span v-if="maintExceptionCount" class="rounded-md bg-orange-100 px-2.5 py-1 font-semibold text-orange-800">
              维修告警 {{ maintExceptionCount }} 间
            </span>
            <span v-if="manualExceptionCount" class="rounded-md bg-purple-100 px-2.5 py-1 font-semibold text-purple-800">
              人工异常 {{ manualExceptionCount }} 项
            </span>
          </div>

          <div v-if="!exceptions.length" class="py-8 text-center text-nanhu-ink-muted">当前无高优先级运营异常</div>
          <div v-else class="space-y-2.5">
            <div
              v-for="ex in exceptions"
              :key="ex.id"
              class="space-y-2 rounded-xl border bg-white p-3.5 shadow-sm"
              :class="ex.type === 'overdue_checkout' ? 'border-rose-200' : ex.type === 'manual_exception' ? 'border-purple-200' : 'border-amber-200'"
              :data-testid="`exception-${ex.type}-${ex.room_no || ex.task_id || ex.id}`"
            >
              <div class="flex flex-wrap items-center gap-1.5">
                <span
                  class="rounded px-1.5 py-0.5 text-[11px] font-semibold"
                  :class="ex.type === 'overdue_checkout' ? 'bg-rose-100 text-rose-800' : ex.type === 'manual_exception' ? 'bg-purple-100 text-purple-800' : 'bg-amber-100 text-amber-800'"
                >
                  {{ ex.label_zh }}
                </span>
                <b v-if="ex.room_no" class="text-sm text-nanhu-ink">{{ ex.room_no }} 室</b>
                <b v-else-if="ex.title" class="text-sm text-nanhu-ink">{{ ex.title }}</b>
                <span v-if="ex.guest_label" class="text-nanhu-ink-muted">{{ ex.guest_label }}</span>
                <span v-if="ex.booking_ref" class="font-mono text-[11px] text-nanhu-ink-muted">{{ ex.booking_ref }}</span>
              </div>
              <p class="leading-5 text-nanhu-ink-muted">{{ ex.message }}</p>
              <div class="flex flex-wrap items-center gap-1.5 pt-1">
                <button v-if="ex.room_no" type="button" class="action" @click="inspectRoom(ex.room_no)">查看房态</button>
                <button v-if="ex.room_no && ex.booking_id" type="button" class="action" @click="showBookings(ex.room_no)">关联订单</button>
                <button
                  v-if="!view.stats.read_only && ex.type === 'overdue_checkout' && ex.booking_id"
                  type="button"
                  class="action primary"
                  :disabled="invalid"
                  @click="checkoutById(ex.booking_id)"
                >
                  立即退房
                </button>
                <button
                  v-if="!view.stats.read_only && ex.type === 'rush_room' && ex.room_status === 'dirty'"
                  type="button"
                  class="action primary"
                  :disabled="invalid"
                  @click="changeRoom({ room_no: ex.room_no, floor: 0, room_type: '', label: '', status: 'dirty', guest_label: '' }, 'vacant_clean')"
                >
                  确认已清洁
                </button>
                <button
                  v-if="ex.type === 'manual_exception' && ex.task_id"
                  type="button"
                  class="action primary"
                  :disabled="invalid"
                  @click="completeManualException(ex.task_id)"
                >
                  标记完成
                </button>
              </div>
            </div>
          </div>
        </div>
        <template #footer>
          <div class="flex items-center justify-between gap-2 text-xs">
            <button
              v-if="view.staff_tasks_supported !== false"
              type="button"
              class="font-semibold text-nanhu-jade hover:underline"
              @click="exceptionsDrawerOpen = false; tab = 'tasks'"
            >
              查看员工工单（{{ openTaskCount }}）→
            </button>
            <button type="button" class="action ml-auto" @click="exceptionsDrawerOpen = false">关闭</button>
          </div>
        </template>
      </PmsSlideDrawer>

      <!-- Right Slide Drawer: Room Detail & Actions -->
      <PmsSlideDrawer
        :open="Boolean(current)"
        :title="current ? `${current.room_no} 室 · ${current.label}` : '房间详情'"
        :subtitle="current ? `${current.floor}F · 物理房态：${roomLabels[current.status]}` : ''"
        testid="room-actions"
        @close="selected = ''"
      >
        <div v-if="current" class="space-y-4 text-xs">
          <div class="flex flex-wrap items-center gap-2">
            <span :class="['tag font-semibold', deriveCoreStatus(current)]">{{ coreStatusZh(current) }}</span>
            <span v-if="overdueRooms.has(current.room_no)" class="rounded-md bg-rose-100 px-2 py-1 font-semibold text-rose-800">超时未退</span>
            <span v-if="rushRooms.has(current.room_no)" class="rounded-md bg-amber-100 px-2 py-1 font-semibold text-amber-800">抢房风险</span>
            <span v-if="current.needs_review" class="rounded-md bg-rose-50 px-2 py-1 font-semibold text-nanhu-cinnabar">房态与订单不符，请核对</span>
          </div>

          <section class="space-y-2 rounded-xl border border-nanhu-border bg-nanhu-paper/70 p-3.5">
            <div class="flex items-center justify-between">
              <h3 class="font-semibold text-nanhu-ink">关联订单（{{ associated.length }}）</h3>
              <button v-if="associated.length" type="button" class="font-semibold text-nanhu-jade hover:underline" @click="showBookings(current.room_no)">
                查看关联订单 {{ associated.length }}
              </button>
            </div>
            <p v-if="!associated.length" class="text-nanhu-ink-muted">当前无关联的在住或有效预订订单。</p>
            <div v-else class="space-y-2">
              <div v-for="b in associated" :key="b.id" class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-nanhu-border bg-white px-3 py-2">
                <div class="min-w-0">
                  <div class="font-medium text-nanhu-ink">{{ b.guest_label }} <span class="font-mono text-[11px] text-nanhu-ink-muted">{{ b.booking_ref }}</span></div>
                  <div class="text-[11px] text-nanhu-ink-muted">{{ b.check_in || '待核对' }} → {{ b.check_out || '待核对' }}</div>
                </div>
                <div class="flex items-center gap-1.5">
                  <span :class="['tag', b.status]">{{ bookingLabels[b.status] }}</span>
                  <button v-if="!view.stats.read_only && b.status === 'checked_in'" type="button" class="action !min-h-7 !px-2.5 !py-1 !text-xs" :disabled="invalid" :data-testid="`room-checkout-${b.id}`" @click="act(b, 'checkout')">办理退房</button>
                  <button v-else-if="!view.stats.read_only && b.status === 'reserved' && inStay(b)" type="button" class="action primary !min-h-7 !px-2.5 !py-1 !text-xs" :disabled="invalid" :data-testid="`room-checkin-${b.id}`" @click="act(b, 'checkin')">办理入住</button>
                </div>
              </div>
            </div>
          </section>
        </div>

        <template v-if="current" #footer>
          <div class="flex flex-wrap items-center justify-end gap-2">
            <template v-if="!view.stats.read_only && !current.active_booking_ids?.length && !associated.some(b => b.status === 'checked_in')">
              <button v-if="current.status === 'dirty'" class="action primary" :disabled="invalid" @click="changeRoom(current, 'vacant_clean')">确认已清洁</button>
              <button v-if="current.status !== 'dirty'" class="action" :disabled="invalid" @click="changeRoom(current, 'dirty')">
                {{ current.status === 'maintenance' ? '维修完成，转待洁' : current.status === 'occupied' ? '核对无在住订单，转待洁' : '标记待洁' }}
              </button>
              <button v-if="!['occupied', 'maintenance'].includes(current.status) && !associated.length" class="action" :disabled="invalid" @click="changeRoom(current, 'maintenance')">转维修</button>
              <button v-if="available.includes(current)" class="action primary" @click="openBookingFromRoom(current.room_no)">预订此房</button>
            </template>
            <button type="button" class="action" @click="selected = ''">关闭</button>
          </div>
        </template>
      </PmsSlideDrawer>

      <!-- Right Slide Drawer: Work Order Detail -->
      <PmsSlideDrawer
        :open="Boolean(activeTask)"
        :title="activeTask ? activeTask.title : '工单详情'"
        :subtitle="activeTask ? `工单 #${activeTask.id} · ${taskTypeLabels[activeTask.task_type] || activeTask.task_type} · ${departments[activeTask.assignee_type ?? ''] ?? '值班员工'}` : ''"
        testid="task-detail-drawer"
        @close="taskDrawerId = null"
      >
        <div v-if="activeTask" class="space-y-4 text-xs">
          <div class="flex flex-wrap items-center gap-2">
            <span
              class="rounded px-2 py-0.5 font-semibold"
              :class="activeTask.priority === 'urgent' ? 'bg-rose-100 text-rose-800' : activeTask.priority === 'high' ? 'bg-amber-100 text-amber-800' : 'bg-nanhu-mist text-nanhu-jade'"
            >
              {{ taskPriorityLabel(activeTask.priority) }}
            </span>
            <span class="rounded bg-nanhu-paper px-2 py-0.5 font-medium text-nanhu-ink">
              {{ taskStatusLabel(activeTask.status) }}
            </span>
            <span v-if="activeTask.origin === 'manual'" class="rounded bg-purple-100 px-2 py-0.5 font-semibold text-purple-800">
              人工创建
            </span>
            <span v-if="activeTask.is_exception" class="rounded bg-rose-50 px-2 py-0.5 font-semibold text-nanhu-cinnabar">
              已置顶异常
            </span>
          </div>

          <section class="space-y-2 rounded-xl border border-nanhu-border bg-nanhu-paper/70 p-3.5">
            <div class="flex justify-between gap-2">
              <span class="text-nanhu-ink-muted">任务来源</span>
              <b class="text-nanhu-ink">{{ taskOriginLabel(activeTask.origin) }}</b>
            </div>
            <div class="flex justify-between gap-2">
              <span class="text-nanhu-ink-muted">负责部门</span>
              <b class="text-nanhu-ink">{{ departments[activeTask.assignee_type ?? ''] ?? '值班员工' }}</b>
            </div>
            <div v-if="activeTask.room_no" class="flex items-center justify-between gap-2">
              <span class="text-nanhu-ink-muted">关联客房</span>
              <button type="button" class="font-semibold text-nanhu-jade hover:underline" @click="inspectRoom(activeTask.room_no)">
                {{ activeTask.room_no }} 室（查看房态）
              </button>
            </div>
          </section>

          <section v-if="activeTask.detail" class="space-y-1.5">
            <h3 class="font-semibold text-nanhu-ink">任务详情</h3>
            <p class="rounded-xl border border-nanhu-border bg-white p-3 leading-5 text-nanhu-ink-muted">
              {{ activeTask.detail }}
            </p>
            <button v-if="activeTask.origin === 'checkin'" type="button" class="inline-block font-semibold text-nanhu-jade underline" @click="taskDrawerId = null; tab = 'checkin'">
              查看陪护与隐私锁
            </button>
          </section>

          <p v-if="activeTask.payload?.pending && Object.keys(activeTask.payload.pending).length" class="rounded-lg bg-rose-50 px-3 py-2 text-nanhu-cinnabar">
            仍有耗材待补发，请在库存页核对领用。
          </p>

          <section v-if="parseTaskBom(activeTask).length" class="space-y-2">
            <h3 class="font-semibold text-nanhu-ink">耗材清单（BOM）</h3>
            <div class="grid grid-cols-2 gap-2">
              <div
                v-for="bom in parseTaskBom(activeTask)"
                :key="bom.label"
                class="flex items-center justify-between rounded-lg border border-nanhu-border bg-white px-3 py-2"
              >
                <span class="text-nanhu-ink-muted">{{ bom.label }}</span>{{ ' ' }}<b class="text-nanhu-jade">×{{ bom.qty }}</b>
              </div>
            </div>
          </section>
        </div>

        <template v-if="activeTask" #footer>
          <div class="flex flex-wrap items-center justify-end gap-2">
            <button
              v-if="['pending', 'dispatched'].includes(activeTask.status)"
              type="button"
              class="action"
              :disabled="invalid"
              :data-testid="`start-task-${activeTask.id}`"
              @click="startTask(activeTask)"
            >
              {{ activeTask.task_type === 'checkin_help' ? '接手求助' : '开始处理' }}
            </button>
            <button
              v-if="!view.stats.read_only && !['completed', 'cancelled'].includes(activeTask.status) && ['turnover_clean', 'rush_turnover'].includes(activeTask.task_type) && rooms.some(r => r.room_no === activeTask?.room_no && r.status === 'dirty')"
              type="button"
              class="action"
              :disabled="invalid"
              @click="completeTask(activeTask, true)"
            >
              完成并转空净
            </button>
            <button
              v-if="activeTask.task_type === 'consumables_replenish' && !['completed', 'cancelled'].includes(activeTask.status)"
              type="button"
              class="action primary"
              :disabled="invalid"
              @click="receiveForTask(activeTask)"
            >
              {{ activeTask.payload?.in_transit_qty ? '核对在途' : '登记到货' }}
            </button>
            <button
              v-else-if="!['completed', 'cancelled'].includes(activeTask.status) && (activeTask.task_type !== 'checkin_help' || activeTask.status === 'in_progress')"
              type="button"
              class="action primary"
              :disabled="invalid"
              @click="completeTask(activeTask, false)"
            >
              <CheckCircle2 />{{ activeTask.task_type === 'checkin_help' ? '现场已处理，结单' : '完成任务' }}
            </button>
            <button type="button" class="action" @click="taskDrawerId = null">关闭</button>
          </div>
        </template>
      </PmsSlideDrawer>

      <!-- New Booking Modal -->
      <PmsBookingModal
        v-if="!view.stats.read_only"
        :open="bookingFormOpen"
        :form="form"
        :today="today"
        :min-check-out="nextDay(form.check_in)"
        :available="available"
        :unavailable-room="unavailableRoom"
        :can-book="canBook"
        :busy="busy"
        :disabled="invalid"
        @close="bookingFormOpen = false"
        @submit="createBooking"
      />

      <!-- Cancel Booking Confirmation Modal -->
      <SupplyDialog
        v-if="cancelTarget"
        title="确认取消预订"
        :busy="busy"
        @close="cancelTarget = null"
      >
        <div class="space-y-4 text-xs">
          <p class="leading-5 text-nanhu-ink">
            确认取消 <b>{{ cancelTarget.room_no }} 室</b>（{{ cancelTarget.guest_label }} · {{ cancelTarget.booking_ref }}）的预订并释放该时段吗？
          </p>
          <div class="flex justify-end gap-2 border-t border-nanhu-border pt-3">
            <button type="button" class="action" :disabled="busy" @click="cancelTarget = null">保留</button>
            <button
              type="button"
              class="action !border-nanhu-cinnabar !bg-nanhu-cinnabar !text-white"
              :disabled="invalid"
              @click="cancelTarget && act(cancelTarget, 'cancel')"
            >
              确认取消
            </button>
          </div>
        </div>
      </SupplyDialog>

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
.pms .kpi-card {
  @apply flex min-w-0 flex-col gap-0.5 rounded-xl border border-nanhu-border bg-nanhu-paper/60 px-3.5 py-2.5 text-left text-xs text-nanhu-ink-muted transition hover:border-nanhu-jade/60 hover:bg-white;
}
.pms .kpi-card.active {
  @apply border-nanhu-jade bg-nanhu-mist/70 shadow-sm;
}
.pms .kpi-card strong { @apply text-xl font-bold leading-7 tabular-nums text-nanhu-jade; }
.pms .kpi-card small { @apply text-[11px] text-nanhu-ink-muted; }
.pms input, .pms select { @apply h-9 min-w-0 max-w-full rounded-lg border border-nanhu-border bg-white px-2 text-xs text-nanhu-ink focus:border-nanhu-jade; }
.pms .action, .pms [role=tab], .pms .filter { @apply inline-flex min-h-8 items-center justify-center gap-1.5 whitespace-nowrap rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs font-medium text-nanhu-jade transition hover:border-nanhu-jade disabled:cursor-not-allowed disabled:opacity-50; }
.pms .action svg, .pms [role=tab] svg { @apply h-3.5 w-3.5; }
.pms .primary { @apply border-nanhu-jade bg-nanhu-jade text-white hover:bg-nanhu-ink; }
.pms [role=tab] { @apply border-transparent bg-transparent px-2.5 text-nanhu-ink-muted sm:px-3.5; }
.pms [role=tab][aria-selected=true] { @apply border-white bg-white font-semibold text-nanhu-jade shadow-sm; }
.pms .filter { @apply border-transparent bg-transparent text-nanhu-ink-muted hover:bg-nanhu-paper; }
.pms .filter[aria-pressed=true] { @apply border-nanhu-jade/40 bg-nanhu-mist font-semibold text-nanhu-jade; }
.pms .floor-choice { @apply flex min-w-16 flex-1 items-baseline justify-center gap-1.5 whitespace-nowrap rounded-lg bg-nanhu-paper px-2 py-2 text-sm font-semibold tabular-nums text-nanhu-jade hover:bg-nanhu-mist disabled:cursor-not-allowed disabled:opacity-40; }
.pms .floor-choice[aria-pressed=true] { @apply bg-nanhu-jade text-white; }
.pms .floor-choice span { @apply text-[11px] font-normal opacity-80; }
.pms .booking-table th, .pms .task-table th { @apply bg-[#f4f7f6] px-3 py-2.5 text-xs font-semibold text-[#4d6361] whitespace-nowrap; }
.pms .booking-table td, .pms .task-table td { @apply border-b border-nanhu-border/70 px-3 py-3 align-middle tabular-nums; }
.pms .booking-table tbody tr:last-child td, .pms .task-table tbody tr:last-child td { border-bottom: 0; }
.pms .booking-table tbody tr:hover { @apply bg-nanhu-paper/70; }
@media (max-width: 720px) {
  .pms .pms-tabs { display: grid; grid-template-columns: repeat(3, 1fr) 1.25fr; width: 100%; }
  .pms .pms-tabs [role=tab] { min-height: 36px; padding-inline: 4px; }
  .pms .booking-table, .pms .booking-table tbody, .pms .task-table, .pms .task-table tbody { display: block; }
  .pms .booking-table thead, .pms .task-table thead { display: none; }
  .pms .booking-table tr, .pms .task-table tr { @apply grid grid-cols-[1fr_auto] items-center gap-x-2 gap-y-1.5 border-b border-nanhu-border p-3; }
  .pms .booking-table td, .pms .task-table td { @apply min-w-0 border-0 p-0; }
  .pms .booking-table td:last-child, .pms .task-table td:last-child { grid-column: 1 / -1; }
}
@media (max-width: 520px) {
  .pms .pms-tabs [role=tab] { padding-inline: 0; gap: 3px; }
  .pms .pms-tabs [role=tab] svg { display: none; }
}
@media (max-width: 359px) {
  .pms .pms-tabs { grid-template-columns: 1fr 1fr; }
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
.pms .tag { @apply inline-block rounded-md border px-2 py-0.5 text-xs; }
</style>
