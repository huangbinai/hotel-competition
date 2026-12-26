<script setup lang="ts">
import {
  AlertTriangle,
  BedDouble,
  Building2,
  CalendarPlus,
  CheckCircle2,
  PackageCheck,
  RefreshCw,
  Sparkles,
  UserCheck
} from 'lucide-vue-next'
import { computed, onMounted, reactive, ref } from 'vue'
import { useBotState } from '@/composables/useBotState'
import { api, formatApiError, type PmsOverview, type PmsRoom } from '@/services/api'

const { showToast, refreshAll } = useBotState()

const overview = ref<PmsOverview | null>(null)
const activeTab = ref<'rooms' | 'bookings' | 'forecast'>('rooms')
const loading = ref(true)
const loadError = ref('')
const busyRoom = ref<string | null>(null)
const submittingBooking = ref(false)
const busyBookingId = ref<number | null>(null)
const form = reactive({ booking_ref: '', guest_label: '', room_no: '1501' })

const roomsByFloor = computed(() => {
  const map: Record<number, PmsRoom[]> = {}
  for (const r of overview.value?.rooms ?? []) {
    ;(map[r.floor] ??= []).push(r)
  }
  return map
})

const roomCounts = computed(() => {
  const list = overview.value?.rooms ?? []
  return {
    vacant_clean: list.filter((r) => r.status === 'vacant_clean').length,
    occupied: list.filter((r) => r.status === 'occupied').length,
    dirty: list.filter((r) => r.status === 'dirty').length
  }
})

const activeBookingCount = computed(() => {
  return (overview.value?.bookings ?? []).filter((b) => b.status === 'reserved' || b.status === 'checked_in').length
})

const occupancyPct = computed(() => {
  const rate = overview.value?.stats.occupancy_rate ?? 0
  return Math.round((rate <= 1 ? rate * 100 : rate) * 10) / 10
})

const roomStyleMap: Record<string, { tile: string; dot: string; label: string }> = {
  vacant_clean: {
    tile: 'border-[#c2e7d6] bg-[#e8f7ef] text-[#097153] hover:border-[#097153]',
    dot: 'bg-[#097153]',
    label: '空净'
  },
  occupied: {
    tile: 'border-[#cddff3] bg-[#edf5ff] text-[#255e9c] hover:border-[#255e9c]',
    dot: 'bg-[#255e9c]',
    label: '在住'
  },
  dirty: {
    tile: 'border-[#f1d99f] bg-[#fff5de] text-[#915a09] hover:border-[#915a09]',
    dot: 'bg-[#915a09]',
    label: '待洁'
  }
}

function bookingStatusMeta(status: string): { label: string; cls: string } {
  switch (status) {
    case 'reserved':
      return { label: '已预订', cls: 'border-nanhu-gold/40 bg-nanhu-gold-wash text-nanhu-gold-dark' }
    case 'checked_in':
      return { label: '已入住', cls: 'border-emerald-200 bg-emerald-50 text-emerald-700' }
    case 'checked_out':
      return { label: '已退房', cls: 'border-nanhu-border bg-nanhu-paper text-nanhu-ink-muted' }
    default:
      return { label: '已更新', cls: 'border-nanhu-border bg-nanhu-paper text-nanhu-ink-muted' }
  }
}

async function loadOverview() {
  loading.value = true
  loadError.value = ''
  try {
    const data = await api.getPmsOverview()
    overview.value = data
    if (data.rooms.length && !data.rooms.some((r) => r.room_no === form.room_no)) {
      form.room_no = data.rooms[0].room_no
    }
  } catch (err) {
    loadError.value = formatApiError(err)
    showToast(`加载酒店房态失败：${loadError.value}`, 'error')
  } finally {
    loading.value = false
  }
}

async function cycleRoom(r: PmsRoom) {
  if (busyRoom.value) return
  busyRoom.value = r.room_no
  const next = r.status === 'vacant_clean' ? 'occupied' : r.status === 'occupied' ? 'dirty' : 'vacant_clean'
  try {
    const res = await api.updateRoomStatus(r.room_no, next, next === 'occupied' ? '现场登记' : '')
    if (!res.ok) {
      showToast(`房态更新失败：${res.detail || ''}`, 'warn')
    } else {
      showToast(`${r.room_no} 室房态已切换为「${roomStyleMap[next]?.label || next}」`, 'info')
    }
    await loadOverview()
    await refreshAll(true)
  } catch (err) {
    showToast(`切换房态失败：${formatApiError(err)}`, 'error')
  } finally {
    busyRoom.value = null
  }
}

async function submitBooking() {
  const guest = form.guest_label.trim()
  if (!guest) {
    showToast('请输入脱敏称呼（如：陈先生，请勿填完整隐私姓名）', 'warn')
    return
  }
  if (!form.room_no) {
    showToast('请选择房号', 'warn')
    return
  }
  const refCode = form.booking_ref.trim() || `BK${Date.now().toString().slice(-5)}`
  submittingBooking.value = true
  try {
    const res = await api.createBooking({
      booking_ref: refCode,
      guest_label: guest,
      room_no: form.room_no
    })
    if (res.ok) {
      form.booking_ref = ''
      form.guest_label = ''
      showToast(`已创建预订 ${refCode}（${form.room_no} 室）`, 'info')
      await loadOverview()
      await refreshAll(true)
    } else {
      showToast(`创建预订失败：${res.detail || ''}`, 'warn')
    }
  } catch (err) {
    showToast(`创建预订失败：${formatApiError(err)}`, 'error')
  } finally {
    submittingBooking.value = false
  }
}

async function checkin(id: number) {
  if (busyBookingId.value !== null) return
  busyBookingId.value = id
  try {
    const res = await api.checkinBooking(id)
    if (res.ok) {
      showToast('已办理入住并同步房态', 'info')
      await loadOverview()
      await refreshAll(true)
    } else {
      showToast(`办理入住被拦截：${res.detail || '请检查当前房态'}`, 'warn')
    }
  } catch (err) {
    showToast(`办理入住失败：${formatApiError(err)}`, 'error')
  } finally {
    busyBookingId.value = null
  }
}

async function checkout(id: number) {
  if (busyBookingId.value !== null) return
  busyBookingId.value = id
  try {
    const res = await api.checkoutBooking(id)
    if (res.ok) {
      showToast('已办理退房，房态已转为待洁', 'info')
      await loadOverview()
      await refreshAll(true)
    } else {
      showToast(`办理退房失败：${res.detail || ''}`, 'warn')
    }
  } catch (err) {
    showToast(`办理退房失败：${formatApiError(err)}`, 'error')
  } finally {
    busyBookingId.value = null
  }
}

async function triggerCheckinWelcome(id: number) {
  if (busyBookingId.value !== null) return
  busyBookingId.value = id
  try {
    const res = await api.dispatchCheckinWelcome(id)
    if (res.ok) {
      const navNote = res.nav && res.nav.ok === false ? '（移动已暂停，已完成前台迎宾播报）' : ''
      showToast(`已派发入住迎宾联动${navNote}`, navNote ? 'warn' : 'info')
    } else {
      showToast(`迎宾联动暂未成功：${res.detail || res.nav?.detail || '请检查安全状态'}`, 'warn')
    }
    await refreshAll(true)
  } catch (err) {
    showToast(`迎宾联动失败：${formatApiError(err)}`, 'error')
  } finally {
    busyBookingId.value = null
  }
}

onMounted(() => void loadOverview())
</script>

<template>
  <div class="space-y-3.5">
    <div v-if="loading && !overview" class="nanhu-card py-12 text-center text-sm text-nanhu-ink-muted">
      正在载入酒店房态与客房耗材预测数据…
    </div>

    <div
      v-else-if="loadError && !overview"
      class="nanhu-card flex flex-col items-center justify-center gap-3 py-12 text-center"
    >
      <AlertTriangle class="h-8 w-8 text-nanhu-cinnabar" />
      <p class="text-sm font-medium text-nanhu-ink">暂时无法载入房态数据：{{ loadError }}</p>
      <button
        type="button"
        class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-jade px-4 py-2 text-xs font-semibold text-white hover:bg-nanhu-jade-mid"
        @click="loadOverview"
      >
        <RefreshCw class="h-3.5 w-3.5" />
        重新连接
      </button>
    </div>

    <template v-else-if="overview">
      <!-- Compact 4-Card KPI Strip -->
      <section class="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div class="nanhu-card px-4 py-3">
          <div class="flex items-center justify-between text-xs text-nanhu-ink-muted">
            <span>今日入住率</span>
            <BedDouble class="h-4 w-4 text-nanhu-jade" />
          </div>
          <div class="mt-1 flex items-baseline gap-1.5 text-xl font-bold tabular-nums text-nanhu-jade">
            <span>{{ occupancyPct.toFixed(1) }}%</span>
            <span class="text-xs font-normal text-nanhu-ink-muted">
              ({{ overview.stats.occupied_rooms }}/{{ overview.stats.total_rooms }} 间)
            </span>
          </div>
          <div class="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-nanhu-celadon/60">
            <div class="h-full rounded-full bg-nanhu-jade transition-all" :style="{ width: `${Math.min(100, occupancyPct)}%` }" />
          </div>
        </div>

        <div class="nanhu-card px-4 py-3">
          <div class="flex items-center justify-between text-xs text-nanhu-ink-muted">
            <span>实时房态分布</span>
            <Building2 class="h-4 w-4 text-nanhu-gold-dark" />
          </div>
          <div class="mt-1.5 flex flex-wrap items-center gap-3 text-xs tabular-nums">
            <span class="inline-flex items-center gap-1 font-semibold text-[#097153]">
              <span class="h-2 w-2 rounded-full bg-[#097153]" />
              空净 {{ roomCounts.vacant_clean }}
            </span>
            <span class="inline-flex items-center gap-1 font-semibold text-[#255e9c]">
              <span class="h-2 w-2 rounded-full bg-[#255e9c]" />
              在住 {{ roomCounts.occupied }}
            </span>
            <span class="inline-flex items-center gap-1 font-semibold text-[#915a09]">
              <span class="h-2 w-2 rounded-full bg-[#915a09]" />
              待洁 {{ roomCounts.dirty }}
            </span>
          </div>
          <p class="mt-1 text-[11px] text-nanhu-ink-muted">点击房号可循环切换房态</p>
        </div>

        <div class="nanhu-card px-4 py-3">
          <div class="flex items-center justify-between text-xs text-nanhu-ink-muted">
            <span>前台预订与接待</span>
            <UserCheck class="h-4 w-4 text-nanhu-gold-dark" />
          </div>
          <div class="mt-1 flex items-baseline gap-2 text-xl font-bold tabular-nums text-nanhu-ink">
            <span>{{ overview.stats.total_bookings }}</span>
            <span class="rounded-full bg-nanhu-mist px-2 py-0.5 text-[11px] font-medium text-nanhu-jade">
              待办/在住 {{ activeBookingCount }}
            </span>
          </div>
          <p class="mt-1 text-[11px] text-nanhu-ink-muted">支持任意预订一键入住迎宾联动</p>
        </div>

        <div class="nanhu-card px-4 py-3">
          <div class="flex items-center justify-between text-xs text-nanhu-ink-muted">
            <span>未来 3 日耗材预警</span>
            <PackageCheck class="h-4 w-4 text-nanhu-jade" />
          </div>
          <div
            class="mt-1 text-xl font-bold tabular-nums"
            :class="overview.stats.shortage_items > 0 ? 'text-nanhu-cinnabar' : 'text-emerald-700'"
          >
            {{ overview.stats.shortage_items }} <span class="text-xs font-normal text-nanhu-ink-muted">项需补货</span>
          </div>
          <p class="mt-1 text-[11px] text-nanhu-ink-muted">13 类客房耗材自动联动房态</p>
        </div>
      </section>

      <!-- Unified 3-Sub-Tab PMS Shell -->
      <section class="nanhu-card overflow-hidden">
        <div class="flex flex-wrap items-center justify-between gap-3 border-b border-nanhu-border bg-[#fbfcfc] px-4 py-3 sm:px-5">
          <div role="tablist" aria-label="房态与业务模块" class="inline-flex flex-wrap rounded-xl bg-[#e7efec] p-1 text-xs">
            <button
              type="button"
              role="tab"
              data-testid="pms-tab-rooms"
              :aria-selected="activeTab === 'rooms'"
              class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-semibold transition"
              :class="activeTab === 'rooms' ? 'bg-white text-nanhu-jade shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
              @click="activeTab = 'rooms'"
            >
              <BedDouble class="h-3.5 w-3.5" />
              客房实时房态
            </button>
            <button
              type="button"
              role="tab"
              data-testid="pms-tab-bookings"
              :aria-selected="activeTab === 'bookings'"
              class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-semibold transition"
              :class="activeTab === 'bookings' ? 'bg-white text-nanhu-jade shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
              @click="activeTab = 'bookings'"
            >
              <CalendarPlus class="h-3.5 w-3.5" />
              预订与迎宾联动
              <span class="rounded-full bg-nanhu-mist px-1.5 py-0.2 text-[10px] tabular-nums text-nanhu-jade">
                {{ overview.bookings.length }}
              </span>
            </button>
            <button
              type="button"
              role="tab"
              data-testid="pms-tab-forecast"
              :aria-selected="activeTab === 'forecast'"
              class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-semibold transition"
              :class="activeTab === 'forecast' ? 'bg-white text-nanhu-jade shadow-xs' : 'text-[#526e68] hover:text-nanhu-jade'"
              @click="activeTab = 'forecast'"
            >
              <PackageCheck class="h-3.5 w-3.5" />
              未来 3 日耗材预测
              <span
                v-if="overview.stats.shortage_items > 0"
                class="rounded-full bg-nanhu-cinnabar px-1.5 py-0.2 text-[10px] font-bold tabular-nums text-white"
              >
                {{ overview.stats.shortage_items }}
              </span>
            </button>
          </div>

          <div class="flex flex-wrap items-center gap-3 text-xs">
            <template v-if="activeTab === 'rooms'">
              <span class="inline-flex items-center gap-1 text-nanhu-ink-muted">
                <span class="h-2 w-2 rounded-full bg-[#097153]" />空净 <b class="tabular-nums text-[#097153]">{{ roomCounts.vacant_clean }}</b>
              </span>
              <span class="inline-flex items-center gap-1 text-nanhu-ink-muted">
                <span class="h-2 w-2 rounded-full bg-[#255e9c]" />在住 <b class="tabular-nums text-[#255e9c]">{{ roomCounts.occupied }}</b>
              </span>
              <span class="inline-flex items-center gap-1 text-nanhu-ink-muted">
                <span class="h-2 w-2 rounded-full bg-[#915a09]" />待洁 <b class="tabular-nums text-[#915a09]">{{ roomCounts.dirty }}</b>
              </span>
            </template>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded-lg border border-nanhu-border bg-white px-2.5 py-1 font-medium text-nanhu-jade transition hover:bg-nanhu-mist"
              @click="loadOverview"
            >
              <RefreshCw class="h-3.5 w-3.5" :class="loading ? 'animate-spin' : ''" />
              刷新
            </button>
          </div>
        </div>

        <!-- Tab 1: Compact 30-Room Grid -->
        <div v-show="activeTab === 'rooms'" class="divide-y divide-[#eef2f0]">
          <div
            v-for="(rooms, floor) in roomsByFloor"
            :key="floor"
            class="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center sm:gap-4 sm:px-5"
          >
            <div class="w-11 shrink-0 font-serif text-sm font-bold tabular-nums text-[#365350]">{{ floor }}F</div>
            <div class="grid flex-1 grid-cols-2 gap-1.5 sm:grid-cols-5 lg:grid-cols-10">
              <button
                v-for="r in rooms"
                :key="r.room_no"
                type="button"
                :disabled="busyRoom === r.room_no"
                class="flex flex-col items-center justify-center rounded-lg border px-2 py-1.5 text-center transition hover:shadow-xs disabled:opacity-50"
                :class="roomStyleMap[r.status]?.tile || 'border-nanhu-border bg-white text-nanhu-ink'"
                :title="`${r.room_no} ${r.label}${r.guest_label ? ` · ${r.guest_label}` : ''}`"
                @click="cycleRoom(r)"
              >
                <span class="text-[13px] font-bold leading-tight tabular-nums">{{ r.room_no }}</span>
                <span class="max-w-full truncate text-[10px] leading-tight text-[#516b6d]">{{ r.label }}</span>
                <span class="mt-0.5 inline-flex items-center gap-1 text-[10px] font-semibold leading-tight">
                  <span class="h-1.5 w-1.5 rounded-full" :class="roomStyleMap[r.status]?.dot || 'bg-nanhu-ink-muted'" />
                  {{ roomStyleMap[r.status]?.label || r.status }}
                </span>
              </button>
            </div>
          </div>
        </div>

        <!-- Tab 2: Bookings & Check-in Welcome Dispatch -->
        <div v-show="activeTab === 'bookings'" class="p-4 sm:p-5">
          <form
            class="mb-4 flex flex-wrap items-center gap-2 rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3"
            @submit.prevent="submitBooking"
          >
            <input
              v-model="form.booking_ref"
              maxlength="24"
              class="w-36 rounded-lg border border-nanhu-border bg-white px-3 py-1.5 text-xs text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
              placeholder="单号（选填）"
            />
            <input
              v-model="form.guest_label"
              maxlength="24"
              class="w-44 rounded-lg border border-nanhu-border bg-white px-3 py-1.5 text-xs text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
              placeholder="脱敏称呼（如：陈先生）"
            />
            <select
              v-model="form.room_no"
              aria-label="选择房号"
              class="rounded-lg border border-nanhu-border bg-white px-3 py-1.5 text-xs text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
            >
              <option v-for="r in overview.rooms" :key="r.room_no" :value="r.room_no">
                {{ r.room_no }} · {{ r.label }}（{{ roomStyleMap[r.status]?.label || r.status }}）
              </option>
            </select>
            <button
              type="submit"
              :disabled="submittingBooking"
              class="inline-flex items-center gap-1.5 rounded-lg bg-nanhu-jade px-4 py-1.5 text-xs font-semibold text-white shadow-xs transition hover:bg-nanhu-jade-mid disabled:opacity-50"
            >
              <CalendarPlus class="h-3.5 w-3.5" />
              {{ submittingBooking ? '创建中…' : '新建预订' }}
            </button>
          </form>

          <div
            v-if="!overview.bookings.length"
            class="rounded-xl border border-dashed border-nanhu-border bg-[#f8faf9] py-8 text-center text-xs text-nanhu-ink-muted"
          >
            暂无前台预订记录，可在上方登记新预订并触发入住迎宾联动
          </div>

          <div v-else class="overflow-x-auto">
            <table class="w-full text-left text-xs sm:text-[13px]">
              <thead class="border-b border-nanhu-border text-[11px] font-semibold text-nanhu-ink-muted">
                <tr>
                  <th class="py-2 pr-3">预订单号</th>
                  <th class="py-2 pr-3">宾客称呼</th>
                  <th class="py-2 pr-3">房号</th>
                  <th class="py-2 pr-3">状态</th>
                  <th class="py-2 text-right">前台操作</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-nanhu-border">
                <tr v-for="b in overview.bookings" :key="b.id" class="transition hover:bg-[#f5faf8]">
                  <td class="py-2 pr-3 font-mono text-xs font-medium text-nanhu-ink">{{ b.booking_ref }}</td>
                  <td class="py-2 pr-3 font-medium text-nanhu-ink">{{ b.guest_label }}</td>
                  <td class="py-2 pr-3 font-semibold tabular-nums text-nanhu-jade">{{ b.room_no }}</td>
                  <td class="py-2 pr-3">
                    <span
                      class="inline-flex rounded-full border px-2 py-0.5 text-[11px] font-medium"
                      :class="bookingStatusMeta(b.status).cls"
                    >
                      {{ bookingStatusMeta(b.status).label }}
                    </span>
                  </td>
                  <td class="py-2 text-right">
                    <div class="inline-flex flex-wrap justify-end gap-1.5">
                      <button
                        v-if="b.status === 'reserved'"
                        type="button"
                        :disabled="busyBookingId === b.id"
                        class="rounded-lg bg-nanhu-jade px-2.5 py-1 text-xs font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:opacity-50"
                        @click="checkin(b.id)"
                      >
                        入住
                      </button>
                      <button
                        v-if="b.status === 'checked_in'"
                        type="button"
                        :disabled="busyBookingId === b.id"
                        class="rounded-lg border border-nanhu-border bg-white px-2.5 py-1 text-xs font-semibold text-nanhu-ink-muted transition hover:border-nanhu-jade/40 hover:text-nanhu-jade disabled:opacity-50"
                        @click="checkout(b.id)"
                      >
                        退房
                      </button>
                      <button
                        v-if="b.status === 'reserved' || b.status === 'checked_in'"
                        type="button"
                        :disabled="busyBookingId === b.id"
                        class="inline-flex items-center gap-1 rounded-lg border border-nanhu-gold/50 bg-nanhu-gold-wash px-2.5 py-1 text-xs font-semibold text-nanhu-gold-dark transition hover:bg-nanhu-gold/25 disabled:opacity-50"
                        @click="triggerCheckinWelcome(b.id)"
                      >
                        <Sparkles class="h-3 w-3" />
                        迎宾联动
                      </button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- Tab 3: 13-Consumable 3-Day Forecast -->
        <div v-show="activeTab === 'forecast'" class="p-4 sm:p-5">
          <div class="mb-3 flex flex-wrap items-center justify-between gap-2 text-xs">
            <span class="text-nanhu-ink-muted">基于当前在住房型、退房转洁与待入住预订自动测算未来 3 日用量</span>
            <span
              class="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 font-semibold"
              :class="
                overview.stats.shortage_items > 0
                  ? 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
                  : 'bg-emerald-50 text-emerald-700'
              "
            >
              <component :is="overview.stats.shortage_items > 0 ? AlertTriangle : CheckCircle2" class="h-3.5 w-3.5" />
              {{ overview.stats.shortage_items > 0 ? `需补货 ${overview.stats.shortage_items} 项` : '库存充足' }}
            </span>
          </div>

          <div class="overflow-x-auto">
            <table class="w-full text-left text-xs sm:text-[13px]">
              <thead class="border-b border-nanhu-border text-[11px] font-semibold text-nanhu-ink-muted">
                <tr>
                  <th class="py-2 pr-3">客房耗材</th>
                  <th class="py-2 pr-3">当前库存</th>
                  <th class="py-2 pr-3">安全库存</th>
                  <th class="py-2 pr-3">明日预计</th>
                  <th class="py-2 pr-3">3 日总需求</th>
                  <th class="py-2 text-right">补货建议</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-nanhu-border tabular-nums">
                <tr
                  v-for="f in overview.forecast"
                  :key="f.item"
                  class="transition"
                  :class="f.status === 'shortage' ? 'bg-nanhu-cinnabar-wash/60' : 'hover:bg-[#f5faf8]'"
                >
                  <td class="py-2 pr-3 font-medium text-nanhu-ink">{{ f.label_zh }}</td>
                  <td class="py-2 pr-3 text-nanhu-ink">{{ f.stock }} {{ f.unit }}</td>
                  <td class="py-2 pr-3 text-nanhu-ink-muted">{{ f.safety }}</td>
                  <td class="py-2 pr-3 text-nanhu-ink-muted">{{ f.day1_demand }}</td>
                  <td class="py-2 pr-3 font-medium text-nanhu-ink">{{ f.demand_3d }}</td>
                  <td class="py-2 text-right">
                    <span
                      class="inline-flex rounded-full px-2.5 py-0.5 text-xs font-semibold"
                      :class="f.replenish_qty > 0 ? 'bg-nanhu-cinnabar text-white' : 'bg-emerald-50 text-emerald-700'"
                    >
                      {{ f.replenish_qty > 0 ? `+${f.replenish_qty} ${f.unit}` : '充足' }}
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </section>
    </template>
  </div>
</template>
