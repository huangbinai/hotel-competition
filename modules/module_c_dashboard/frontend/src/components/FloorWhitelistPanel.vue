<script setup lang="ts">
import { Check, Plus, RefreshCw, ShieldAlert, ShieldCheck, X } from 'lucide-vue-next'
import { ref, watch } from 'vue'
import { api } from '@/services/api'
import type { FloorWhitelist, HubEventItem } from '@/types/api'

const props = defineProps<{
  whitelist: FloorWhitelist | null
  elevatorEvents: HubEventItem[]
}>()

const emit = defineEmits<{
  updated: []
}>()

const guestFloors = ref<number[]>([])
const staffFloors = ref<number[]>([])
const newGuestFloor = ref('')
const newStaffFloor = ref('')
const saving = ref(false)
const syncing = ref(false)
const feedback = ref<{ ok: boolean; text: string } | null>(null)

watch(
  () => props.whitelist,
  (wl) => {
    if (!wl) return
    guestFloors.value = [...wl.guest_floors]
    staffFloors.value = [...wl.staff_floors]
  },
  { immediate: true, deep: true }
)

function addFloor(target: 'guest' | 'staff') {
  const raw = target === 'guest' ? newGuestFloor.value : newStaffFloor.value
  const parsed = Number.parseInt(raw, 10)
  if (Number.isNaN(parsed) || parsed < -5 || parsed > 100) {
    feedback.value = { ok: false, text: '请输入 -5 ~ 100 之间的有效楼层号' }
    return
  }
  if (target === 'guest') {
    if (!guestFloors.value.includes(parsed)) {
      guestFloors.value = [...guestFloors.value, parsed].sort((a, b) => a - b)
    }
    if (!staffFloors.value.includes(parsed)) {
      staffFloors.value = [...staffFloors.value, parsed].sort((a, b) => a - b)
    }
    newGuestFloor.value = ''
  } else {
    if (!staffFloors.value.includes(parsed)) {
      staffFloors.value = [...staffFloors.value, parsed].sort((a, b) => a - b)
    }
    newStaffFloor.value = ''
  }
}

function removeFloor(target: 'guest' | 'staff', floor: number) {
  if (target === 'guest') {
    if (guestFloors.value.length <= 1) return
    guestFloors.value = guestFloors.value.filter((f) => f !== floor)
  } else {
    if (staffFloors.value.length <= 1) return
    staffFloors.value = staffFloors.value.filter((f) => f !== floor)
  }
}

async function handleSaveAndSync() {
  saving.value = true
  feedback.value = null
  try {
    const res = await api.updateFloorWhitelist(guestFloors.value, staffFloors.value, true)
    feedback.value = res.synced
      ? { ok: true, text: `白名单 v${res.whitelist.version} 已保存并同步至机器人 A` }
      : { ok: false, text: `白名单已保存，同步待执行（${res.reason || '机器人未在线'}）` }
    emit('updated')
  } catch (err) {
    feedback.value = { ok: false, text: (err as Error).message }
  } finally {
    saving.value = false
  }
}

async function handleSyncOnly() {
  syncing.value = true
  feedback.value = null
  try {
    const res = await api.syncFloorWhitelist()
    feedback.value = res.synced
      ? { ok: true, text: `已成功下发至 A（cmd_id: ${res.cmd_id}）` }
      : { ok: false, text: `下发未完成：${res.reason || '机器人离线'}` }
    emit('updated')
  } catch (err) {
    feedback.value = { ok: false, text: (err as Error).message }
  } finally {
    syncing.value = false
  }
}
</script>

<template>
  <section class="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <ShieldCheck class="h-4 w-4 text-brand-gold-dark" />
        <h2 class="text-sm font-semibold text-slate-900 sm:text-base">挑战 3 · 电梯楼层白名单管理</h2>
      </div>
      <div class="flex items-center gap-2 text-xs">
        <span class="rounded-md bg-slate-100 px-2 py-0.5 font-mono text-slate-600">
          v{{ props.whitelist?.version ?? 1 }}
        </span>
        <span
          class="rounded-full px-2.5 py-0.5 font-medium"
          :class="
            props.whitelist?.synced_to_robot
              ? 'bg-emerald-100 text-emerald-700'
              : 'bg-amber-100 text-amber-800'
          "
        >
          {{ props.whitelist?.synced_to_robot ? '已同步至 A' : '待同步' }}
        </span>
      </div>
    </div>

    <div class="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
      <!-- Guest Floors -->
      <div class="rounded-xl border border-slate-100 bg-slate-50/70 p-3.5">
        <p class="text-xs font-semibold text-slate-700">客人允许楼层（guest_floors）</p>
        <div class="mt-2.5 flex flex-wrap gap-1.5">
          <span
            v-for="fl in guestFloors"
            :key="`g-${fl}`"
            class="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-semibold text-slate-800 tabular-nums"
          >
            {{ fl }}F
            <button
              type="button"
              class="text-slate-400 hover:text-red-600"
              aria-label="删除客人楼层"
              @click="removeFloor('guest', fl)"
            >
              <X class="h-3 w-3" />
            </button>
          </span>
        </div>
        <div class="mt-3 flex gap-2">
          <input
            v-model="newGuestFloor"
            type="number"
            placeholder="楼层号如 15"
            class="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs focus:border-brand-gold focus:outline-none"
            @keyup.enter="addFloor('guest')"
          />
          <button
            type="button"
            class="inline-flex shrink-0 items-center gap-1 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-700"
            @click="addFloor('guest')"
          >
            <Plus class="h-3.5 w-3.5" />
            添加
          </button>
        </div>
      </div>

      <!-- Staff Floors -->
      <div class="rounded-xl border border-slate-100 bg-slate-50/70 p-3.5">
        <p class="text-xs font-semibold text-slate-700">员工允许楼层（staff_floors）</p>
        <div class="mt-2.5 flex flex-wrap gap-1.5">
          <span
            v-for="fl in staffFloors"
            :key="`s-${fl}`"
            class="inline-flex items-center gap-1 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1 text-xs font-semibold text-amber-900 tabular-nums"
          >
            {{ fl }}F
            <button
              type="button"
              class="text-amber-500 hover:text-red-600"
              aria-label="删除员工楼层"
              @click="removeFloor('staff', fl)"
            >
              <X class="h-3 w-3" />
            </button>
          </span>
        </div>
        <div class="mt-3 flex gap-2">
          <input
            v-model="newStaffFloor"
            type="number"
            placeholder="楼层号如 18"
            class="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs focus:border-brand-gold focus:outline-none"
            @keyup.enter="addFloor('staff')"
          />
          <button
            type="button"
            class="inline-flex shrink-0 items-center gap-1 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-700"
            @click="addFloor('staff')"
          >
            <Plus class="h-3.5 w-3.5" />
            添加
          </button>
        </div>
      </div>
    </div>

    <div class="mt-4 flex flex-wrap items-center justify-between gap-2">
      <div class="flex flex-wrap items-center gap-2">
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-xl bg-brand-navy px-4 py-2 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-60"
          :disabled="saving"
          @click="handleSaveAndSync"
        >
          <Check class="h-3.5 w-3.5 text-brand-gold" />
          {{ saving ? '保存同步中...' : '保存并一键同步 A' }}
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-60"
          :disabled="syncing"
          @click="handleSyncOnly"
        >
          <RefreshCw class="h-3.5 w-3.5" :class="syncing ? 'animate-spin' : ''" />
          仅重发同步
        </button>
      </div>

      <p
        v-if="feedback"
        class="text-xs font-medium"
        :class="feedback.ok ? 'text-emerald-600' : 'text-amber-700'"
      >
        {{ feedback.text }}
      </p>
    </div>

    <!-- Recent Elevator Events -->
    <div v-if="props.elevatorEvents.length > 0" class="mt-4 border-t border-slate-100 pt-3">
      <p class="text-xs font-medium text-slate-600">近期梯控与本机限权记录</p>
      <div class="mt-2 space-y-1.5">
        <div
          v-for="evt in props.elevatorEvents.slice(0, 4)"
          :key="evt.event_id"
          class="flex flex-wrap items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs"
          :class="
            evt.payload.phase === 'WHITELIST_BLOCKED'
              ? 'bg-red-50 text-red-800'
              : 'bg-slate-50 text-slate-700'
          "
        >
          <span class="inline-flex items-center gap-1.5 font-medium">
            <ShieldAlert
              v-if="evt.payload.phase === 'WHITELIST_BLOCKED'"
              class="h-3.5 w-3.5 text-red-600"
            />
            <span>{{ evt.payload.target_floor }}F ({{ evt.payload.role }}) · {{ evt.payload.phase }}</span>
          </span>
          <span class="text-[11px] text-slate-500">{{ evt.payload.detail || evt.timestamp }}</span>
        </div>
      </div>
    </div>
  </section>
</template>
