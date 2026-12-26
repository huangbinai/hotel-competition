<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { api, type PmsOverview, type PmsRoom } from '@/services/api'
import { useBotState } from '@/composables/useBotState'

const { showToast, refreshAll } = useBotState()
const overview = ref<PmsOverview | null>(null)
const form = reactive({ booking_ref: '', guest_label: '', room_no: '1501', vip: false })

const roomsByFloor = computed(() => {
  const map: Record<number, PmsRoom[]> = {}
  for (const r of overview.value?.rooms ?? []) {
    ;(map[r.floor] ??= []).push(r)
  }
  return map
})

const statusClass: Record<string, string> = {
  vacant_clean: 'bg-emerald-50 border-emerald-200 text-emerald-800',
  occupied: 'bg-amber-50 border-amber-300 text-amber-900',
  dirty: 'bg-slate-100 border-slate-300 text-slate-600'
}
const statusLabel: Record<string, string> = {
  vacant_clean: '空净',
  occupied: '在住',
  dirty: '待洁'
}

async function loadOverview() {
  overview.value = await api.getPmsOverview()
}

async function cycleRoom(r: PmsRoom) {
  const next = r.status === 'vacant_clean' ? 'occupied' : r.status === 'occupied' ? 'dirty' : 'vacant_clean'
  await api.updateRoomStatus(r.room_no, next, next === 'occupied' ? '现场登记' : '')
  await loadOverview()
}

async function submitBooking() {
  if (!form.guest_label.trim()) {
    showToast('请输入客人称呼（请勿填完整隐私姓名）', 'warn')
    return
  }
  const refCode = form.booking_ref.trim() || `BK${Date.now().toString().slice(-5)}`
  await api.createBooking({ booking_ref: refCode, guest_label: form.guest_label.trim(), room_no: form.room_no, vip: form.vip })
  form.booking_ref = ''
  form.guest_label = ''
  showToast(`已创建预订 ${refCode}`, 'info')
  await loadOverview()
  await refreshAll()
}

async function checkin(id: number) {
  await api.checkinBooking(id)
  showToast('已办理入住', 'info')
  await loadOverview()
  await refreshAll()
}

async function checkout(id: number) {
  await api.checkoutBooking(id)
  showToast('已退房，房态转为待洁', 'info')
  await loadOverview()
  await refreshAll()
}

async function vipWelcome(id: number) {
  const res = await api.dispatchVipWelcome(id)
  showToast(res.ok ? '已派发 VIP 迎宾播报与带路' : '迎宾派发被拦截或失败', res.ok ? 'info' : 'warn')
}

onMounted(() => void loadOverview())
</script>

<template>
  <div class="space-y-5" v-if="overview">
    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <div class="flex flex-wrap items-center justify-between mb-3">
        <h2 class="font-semibold">30 间模拟房态（点击房间切换状态）</h2>
        <span class="text-xs text-slate-500">
          在住 {{ overview.stats.occupied_rooms }}/{{ overview.stats.total_rooms }} · 入住率 {{ Math.round(overview.stats.occupancy_rate * 100) }}%
        </span>
      </div>
      <div class="space-y-3">
        <div v-for="(rooms, floor) in roomsByFloor" :key="floor">
          <div class="text-xs font-semibold text-slate-500 mb-1.5">{{ floor }}F</div>
          <div class="grid grid-cols-5 sm:grid-cols-10 gap-1.5">
            <button
              v-for="r in rooms"
              :key="r.room_no"
              @click="cycleRoom(r)"
              class="p-2 rounded border text-center text-xs transition"
              :class="statusClass[r.status] || 'bg-white border-slate-200'"
            >
              <div class="font-semibold">{{ r.room_no }}</div>
              <div class="text-[10px]">{{ statusLabel[r.status] || r.status }}</div>
            </button>
          </div>
        </div>
      </div>
    </section>

    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <h2 class="font-semibold mb-3">预订与 VIP 迎宾派单</h2>
      <div class="flex flex-wrap gap-2 mb-3">
        <input v-model="form.booking_ref" class="px-2.5 py-1.5 border rounded-lg text-sm w-32" placeholder="单号（可选）" />
        <input v-model="form.guest_label" class="px-2.5 py-1.5 border rounded-lg text-sm w-36" placeholder="称呼（如：陈先生）" />
        <select v-model="form.room_no" class="px-2.5 py-1.5 border rounded-lg text-sm">
          <option v-for="r in overview.rooms" :key="r.room_no" :value="r.room_no">{{ r.room_no }} · {{ r.label }}</option>
        </select>
        <label class="inline-flex items-center gap-1 text-sm">
          <input type="checkbox" v-model="form.vip" /> VIP
        </label>
        <button @click="submitBooking" class="px-3.5 py-1.5 rounded-lg bg-amber-600 text-white text-sm">新建预订</button>
      </div>
      <div v-if="!overview.bookings.length" class="text-xs text-slate-400">暂无预订</div>
      <table v-else class="w-full text-sm">
        <thead class="text-left text-xs text-slate-500 border-b">
          <tr>
            <th class="py-1.5">单号</th>
            <th>客人</th>
            <th>房号</th>
            <th>状态</th>
            <th class="text-right">操作</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100">
          <tr v-for="b in overview.bookings" :key="b.id">
            <td class="py-2">{{ b.booking_ref }}</td>
            <td>{{ b.guest_label }} <span v-if="b.vip" class="text-[10px] px-1 rounded bg-amber-100 text-amber-800">VIP</span></td>
            <td>{{ b.room_no }}</td>
            <td>{{ b.status }}</td>
            <td class="text-right space-x-1.5">
              <button v-if="b.status === 'reserved'" @click="checkin(b.id)" class="px-2 py-1 text-xs rounded bg-emerald-600 text-white">入住</button>
              <button v-if="b.status === 'checked_in'" @click="checkout(b.id)" class="px-2 py-1 text-xs rounded bg-slate-600 text-white">退房</button>
              <button v-if="b.vip" @click="vipWelcome(b.id)" class="px-2 py-1 text-xs rounded bg-amber-600 text-white">VIP迎宾</button>
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <section class="bg-white rounded-xl border border-slate-200 p-4 overflow-x-auto">
      <div class="flex items-center justify-between mb-3">
        <h2 class="font-semibold">13 种客房耗材未来 3 天预测与补货建议</h2>
        <span class="text-xs text-red-600 font-medium">需补货：{{ overview.stats.shortage_items }} 项</span>
      </div>
      <table class="w-full text-sm">
        <thead class="text-left text-xs text-slate-500 border-b">
          <tr>
            <th class="py-1.5">耗材</th>
            <th>库存</th>
            <th>安全库存</th>
            <th>明日用量</th>
            <th>3天预计</th>
            <th>建议补货</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100">
          <tr v-for="f in overview.forecast" :key="f.item" :class="f.status === 'shortage' ? 'bg-red-50' : ''">
            <td class="py-1.5 font-medium">{{ f.label_zh }}</td>
            <td>{{ f.stock }} {{ f.unit }}</td>
            <td>{{ f.safety }}</td>
            <td>{{ f.day1_demand }}</td>
            <td>{{ f.demand_3d }}</td>
            <td class="font-semibold" :class="f.replenish_qty > 0 ? 'text-red-600' : 'text-emerald-600'">
              {{ f.replenish_qty > 0 ? `+${f.replenish_qty} ${f.unit}` : '充足' }}
            </td>
          </tr>
        </tbody>
      </table>
    </section>
  </div>
</template>
