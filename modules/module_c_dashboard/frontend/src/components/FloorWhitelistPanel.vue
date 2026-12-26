<script setup lang="ts">
import { Check, Plus, RefreshCw, ShieldAlert, ShieldCheck, X } from 'lucide-vue-next'
import { computed, ref, watch } from 'vue'
import { getFloorLabel, QUICK_SELECT_FLOORS } from '@/data/hotelCatalog'
import { api } from '@/services/api'
import type { FloorAccessCheckResult, FloorWhitelist, HubEventItem } from '@/types/api'

const props = defineProps<{
  whitelist: FloorWhitelist | null
  elevatorEvents: HubEventItem[]
  robotOnline?: boolean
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
const checking = ref(false)
const testRole = ref<'guest' | 'staff'>('guest')
const testFloor = ref<string>('18')
const checkResult = ref<FloorAccessCheckResult | null>(null)
const checkError = ref<string | null>(null)
const feedback = ref<{ ok: boolean; text: string } | null>(null)
const busy = computed(() => !props.whitelist || saving.value || syncing.value)
const parsedTestFloor = computed(() => {
  const n = Number(testFloor.value)
  return testFloor.value !== '' && Number.isInteger(n) && n >= -5 && n <= 100 ? n : null
})
const expectedAllowed = computed(() => {
  if (!props.whitelist || parsedTestFloor.value === null) return null
  const list = testRole.value === 'staff' ? props.whitelist.staff_floors : props.whitelist.guest_floors
  return list.includes(parsedTestFloor.value)
})
const modified = computed(() => !!props.whitelist && (
  guestFloors.value.join() !== props.whitelist.guest_floors.join()
  || staffFloors.value.join() !== props.whitelist.staff_floors.join()
))

// A reconnect can confirm the saved version without a new edit or a new version.
watch(() => props.whitelist?.synced_to_robot, confirmed => {
  if (confirmed && !modified.value && feedback.value?.ok === false) feedback.value = null
})

watch(
  () => props.whitelist?.version,
  () => {
    const wl = props.whitelist
    if (!wl) return
    guestFloors.value = [...wl.guest_floors]
    staffFloors.value = [...wl.staff_floors]
  },
  { immediate: true }
)

function addSpecificFloor(target: 'guest' | 'staff', floor: number) {
  feedback.value = null
  if (target === 'guest') {
    if (!guestFloors.value.includes(floor)) {
      guestFloors.value = [...guestFloors.value, floor].sort((a, b) => a - b)
    }
    if (!staffFloors.value.includes(floor)) {
      staffFloors.value = [...staffFloors.value, floor].sort((a, b) => a - b)
    }
  } else if (!staffFloors.value.includes(floor)) {
    staffFloors.value = [...staffFloors.value, floor].sort((a, b) => a - b)
  }
}

function addFloor(target: 'guest' | 'staff') {
  const raw = target === 'guest' ? newGuestFloor.value : newStaffFloor.value
  const parsed = Number(raw)
  if (raw === '' || !Number.isInteger(parsed) || parsed < -5 || parsed > 100) {
    feedback.value = { ok: false, text: '请输入 -5 至 100 之间的整数楼层号' }
    return
  }
  addSpecificFloor(target, parsed)
  if (target === 'guest') {
    newGuestFloor.value = ''
  } else {
    newStaffFloor.value = ''
  }
}

function removeFloor(target: 'guest' | 'staff', floor: number) {
  feedback.value = null
  if (target === 'guest') {
    if (guestFloors.value.length <= 1) return
    guestFloors.value = guestFloors.value.filter((f) => f !== floor)
  } else {
    if (staffFloors.value.length <= 1 || guestFloors.value.includes(floor)) return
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
      : { ok: false, text: res.reason === 'whitelist_changed'
          ? '白名单已更新，请核对最新版本的同步状态'
          : `白名单已保存，同步待执行（${res.reason || '等待机器人确认'}）` }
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
      : { ok: false, text: `下发未完成：${res.reason || '未获机器人确认'}` }
    emit('updated')
  } catch (err) {
    feedback.value = { ok: false, text: (err as Error).message }
  } finally {
    syncing.value = false
  }
}

async function handleCheckFloorAccess() {
  const floor = parsedTestFloor.value
  if (floor === null) {
    checkError.value = '请输入 -5 至 100 之间的整数楼层号'
    checkResult.value = null
    return
  }
  checking.value = true
  checkError.value = null
  checkResult.value = null
  try {
    const res = await api.checkFloorAccess(testRole.value, floor)
    checkResult.value = res
    if (!res.ok) {
      checkError.value = res.reason === 'robot_offline'
        ? '机器人当前离线，无法发起本机楼层验权。'
        : `验权未完成：${res.reason || '未获机器人确认'}`
    }
    emit('updated')
  } catch (err) {
    checkError.value = (err as Error).message
  } finally {
    checking.value = false
  }
}
</script>

<template>
  <section class="nanhu-card p-5 sm:p-6">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-gold-wash text-nanhu-gold-dark">
          <ShieldCheck class="h-4 w-4" />
        </span>
        <h2 class="panel-heading">楼层通行权限</h2>
      </div>
      <div class="flex items-center gap-2 text-xs">
        <span class="rounded-md border border-nanhu-border bg-white px-2 py-0.5 font-mono text-nanhu-ink-muted">
          {{ props.whitelist ? `v${props.whitelist.version}` : '—' }}
        </span>
        <span
          class="rounded-full border px-2.5 py-0.5 font-medium"
          :class="
            !modified && props.whitelist?.synced_to_robot
              ? (props.robotOnline === false
                  ? 'border-nanhu-border bg-[#f4f7f6] text-nanhu-ink-muted'
                  : 'border-emerald-200 bg-emerald-50 text-emerald-700')
              : 'border-nanhu-gold/40 bg-nanhu-gold-wash text-nanhu-gold-dark'
          "
        >
          {{
            !props.whitelist ? '未获取'
              : modified ? '有未保存的修改'
                : props.whitelist.synced_to_robot
                  ? (props.robotOnline === false ? '已同步机器人（当前离线）' : '已同步机器人')
                  : '待同步'
          }}
        </span>
      </div>
    </div>

    <p class="mt-3 text-xs leading-5 text-nanhu-ink-muted">派发受限时管理员仍可编辑。保存后以机器人对当前版本的回执为准，乘梯前还会在本机复核。</p>
    <div v-if="modified && whitelist" role="status" class="mt-2 rounded-lg bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-900">
      <p>宾客 {{ whitelist.guest_floors.join('、') }}F → {{ guestFloors.join('、') }}F</p>
      <p>员工 {{ whitelist.staff_floors.join('、') }}F → {{ staffFloors.join('、') }}F</p>
      <p v-if="!robotOnline">当前离线，保存后将待同步。机器人重连并上报心跳后会尝试同步最新版本。</p>
    </div>
    <fieldset :disabled="busy" class="mt-4 grid min-w-0 grid-cols-1 gap-4 md:grid-cols-2">
      <!-- Guest Floors -->
      <div class="flex min-w-0 flex-col rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3.5">
        <p class="text-xs font-semibold text-nanhu-jade">宾客授权楼层</p>
        <div class="mt-3 mb-auto flex flex-wrap gap-2">
          <span
            v-for="fl in guestFloors"
            :key="`g-${fl}`"
            class="inline-flex items-center gap-1 rounded-lg border border-nanhu-celadon bg-nanhu-mist px-2.5 py-1 text-xs font-semibold text-nanhu-jade tabular-nums"
          >
            <span>{{ fl }}F</span>
            <span v-if="getFloorLabel(fl)" class="text-xs font-normal text-nanhu-jade-soft">
              · {{ getFloorLabel(fl) }}
            </span>
            <button
              type="button"
              class="ml-0.5 p-1 text-nanhu-ink-subtle hover:text-nanhu-cinnabar"
              :aria-label="`移除宾客 ${fl} 楼权限`"
              :disabled="guestFloors.length <= 1"
              @click="removeFloor('guest', fl)"
            >
              <X class="h-3 w-3" />
            </button>
          </span>
        </div>

        <div class="mt-2.5 flex flex-wrap items-center gap-1">
          <span class="text-xs text-nanhu-ink-subtle">常用</span>
          <button
            v-for="qfl in QUICK_SELECT_FLOORS"
            :key="`qg-${qfl}`"
            type="button"
            class="rounded border border-nanhu-border bg-nanhu-paper px-2 py-1.5 text-xs font-medium text-nanhu-ink-muted hover:border-nanhu-gold hover:text-nanhu-jade"
            @click="addSpecificFloor('guest', qfl)"
          >
            +{{ qfl }}F
          </button>
        </div>

        <div class="mt-3 flex gap-2">
          <input
            v-model="newGuestFloor"
            type="number"
            aria-label="添加宾客楼层" placeholder="输入楼层号"
            class="w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
            @keyup.enter="addFloor('guest')"
          />
          <button
            type="button"
            class="inline-flex shrink-0 items-center gap-1 rounded-lg bg-nanhu-jade px-3 py-1.5 text-xs font-medium text-white hover:bg-nanhu-jade-mid"
            @click="addFloor('guest')"
          >
            <Plus class="h-3.5 w-3.5" />
            添加
          </button>
        </div>
      </div>

      <!-- Staff Floors -->
      <div class="flex min-w-0 flex-col rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3.5">
        <p class="text-xs font-semibold text-nanhu-jade">员工授权楼层 <span class="font-normal text-nanhu-ink-muted">· 包含全部宾客楼层</span></p>
        <div class="mt-3 mb-auto flex flex-wrap gap-2">
          <span
            v-for="fl in staffFloors"
            :key="`s-${fl}`"
            class="inline-flex items-center gap-1 rounded-lg border border-nanhu-gold/35 bg-nanhu-gold-wash px-2.5 py-1 text-xs font-semibold text-nanhu-gold-dark tabular-nums"
          >
            <span>{{ fl }}F</span>
            <span v-if="getFloorLabel(fl)" class="text-xs font-normal text-nanhu-gold-dark/80">
              · {{ getFloorLabel(fl) }}
            </span>
            <button
              type="button"
              class="ml-0.5 p-1 text-nanhu-gold-dark/70 hover:text-nanhu-cinnabar"
              :aria-label="`移除员工 ${fl} 楼权限`"
              :disabled="staffFloors.length <= 1 || guestFloors.includes(fl)"
              :title="guestFloors.includes(fl) ? '需先移除对应的宾客楼层权限' : undefined"
              @click="removeFloor('staff', fl)"
            >
              <X class="h-3 w-3" />
            </button>
          </span>
        </div>

        <div class="mt-2.5 flex flex-wrap items-center gap-1">
          <span class="text-xs text-nanhu-ink-subtle">常用</span>
          <button
            v-for="qfl in QUICK_SELECT_FLOORS"
            :key="`qs-${qfl}`"
            type="button"
            class="rounded border border-nanhu-border bg-nanhu-paper px-2 py-1.5 text-xs font-medium text-nanhu-ink-muted hover:border-nanhu-gold hover:text-nanhu-jade"
            @click="addSpecificFloor('staff', qfl)"
          >
            +{{ qfl }}F
          </button>
        </div>

        <div class="mt-3 flex gap-2">
          <input
            v-model="newStaffFloor"
            type="number"
            aria-label="添加员工楼层" placeholder="输入楼层号"
            class="w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
            @keyup.enter="addFloor('staff')"
          />
          <button
            type="button"
            class="inline-flex shrink-0 items-center gap-1 rounded-lg bg-nanhu-jade px-3 py-1.5 text-xs font-medium text-white hover:bg-nanhu-jade-mid"
            @click="addFloor('staff')"
          >
            <Plus class="h-3.5 w-3.5" />
            添加
          </button>
        </div>
      </div>
    </fieldset>

    <div class="mt-4 flex flex-wrap items-center justify-between gap-2">
      <div class="flex flex-wrap items-center gap-2">
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-xl bg-nanhu-jade px-4 py-2 text-xs font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:opacity-60"
          :disabled="busy"
          @click="handleSaveAndSync"
        >
          <Check class="h-3.5 w-3.5" />
          {{ saving ? '保存同步中...' : '保存并同步梯控' }}
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-xl border border-nanhu-border bg-white px-3 py-2 text-xs font-medium text-nanhu-jade hover:bg-nanhu-gold-wash/40 disabled:opacity-60"
          :disabled="busy || modified"
          @click="handleSyncOnly"
        >
          <RefreshCw class="h-3.5 w-3.5 text-nanhu-gold-dark" :class="syncing ? 'animate-spin' : ''" />
          重发同步
        </button>
      </div>

      <p
        v-if="feedback"
        class="text-xs font-medium"
        :class="feedback.ok ? 'text-emerald-700' : 'text-nanhu-gold-dark'"
      >
        {{ feedback.text }}
      </p>
    </div>

    <!-- Local Floor Allowlist Verification Test (no physical elevator motion) -->
    <div class="mt-4 rounded-xl border border-nanhu-border bg-[#fbfcfc] p-3.5">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <p class="text-xs font-semibold text-nanhu-jade">本机楼层限权实机验权测试</p>
        <span class="text-[11px] text-nanhu-ink-muted">仅校验 A 端白名单并播报/记录 · 不执行物理乘梯</span>
      </div>
      <div class="mt-2.5 flex flex-wrap items-center gap-2">
        <div class="inline-flex overflow-hidden rounded-lg border border-nanhu-border bg-white text-xs">
          <button
            type="button"
            class="px-2.5 py-1.5 font-medium transition"
            :class="testRole === 'guest' ? 'bg-nanhu-jade text-white' : 'text-nanhu-ink-muted hover:bg-nanhu-ivory'"
            @click="testRole = 'guest'"
          >
            宾客
          </button>
          <button
            type="button"
            class="px-2.5 py-1.5 font-medium transition"
            :class="testRole === 'staff' ? 'bg-nanhu-jade text-white' : 'text-nanhu-ink-muted hover:bg-nanhu-ivory'"
            @click="testRole = 'staff'"
          >
            员工
          </button>
        </div>
        <input
          v-model="testFloor"
          type="number"
          aria-label="测试目标楼层"
          placeholder="楼层"
          class="w-20 rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs tabular-nums focus:border-nanhu-gold focus:outline-none"
          @keyup.enter="handleCheckFloorAccess"
        />
        <button
          v-for="qf in [1, 13, 18]"
          :key="`chk-${qf}`"
          type="button"
          class="rounded border border-nanhu-border bg-white px-2 py-1.5 text-xs font-medium text-nanhu-ink-muted hover:border-nanhu-gold hover:text-nanhu-jade"
          @click="testFloor = String(qf)"
        >
          {{ qf }}F
        </button>
        <button
          type="button"
          class="ml-auto inline-flex items-center gap-1.5 rounded-lg bg-nanhu-jade px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:opacity-50"
          :disabled="busy || checking || modified || props.robotOnline === false || parsedTestFloor === null"
          @click="handleCheckFloorAccess"
        >
          <ShieldCheck v-if="expectedAllowed !== false" class="h-3.5 w-3.5" />
          <ShieldAlert v-else class="h-3.5 w-3.5" />
          {{ checking ? '验权中...' : '发往机器人验权' }}
        </button>
      </div>
      <p v-if="parsedTestFloor !== null && props.whitelist" class="mt-2 text-[11px] text-nanhu-ink-muted">
        当前已保存策略预判：{{ parsedTestFloor }}F ({{ testRole === 'staff' ? '员工' : '宾客' }})
        <span :class="expectedAllowed ? 'font-semibold text-emerald-700' : 'font-semibold text-nanhu-cinnabar'">
          {{ expectedAllowed ? '在白名单内（预期放行）' : '不在白名单内（预期硬拦截）' }}
        </span>
      </p>
      <p v-if="checkError" class="mt-2 text-xs font-medium text-nanhu-cinnabar">
        {{ checkError }}
      </p>
      <div
        v-else-if="checkResult && checkResult.ok"
        class="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border px-2.5 py-2 text-xs"
        :class="
          checkResult.phase === 'WHITELIST_BLOCKED'
            ? 'border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
            : 'border-emerald-200 bg-emerald-50 text-emerald-800'
        "
      >
        <span class="inline-flex items-center gap-1.5 font-semibold">
          <ShieldAlert v-if="checkResult.phase === 'WHITELIST_BLOCKED'" class="h-3.5 w-3.5" />
          <ShieldCheck v-else class="h-3.5 w-3.5" />
          {{ checkResult.phase === 'WHITELIST_BLOCKED' ? '本机硬拦截 (WHITELIST_BLOCKED)' : '核验放行 (ARRIVED_FLOOR)' }}
        </span>
        <span class="text-xs">{{ checkResult.detail || `${checkResult.target_floor}F 核验完成` }}</span>
      </div>
    </div>

    <!-- Recent Elevator Events -->
    <div v-if="props.elevatorEvents.length > 0" class="mt-4 border-t border-nanhu-border pt-3">
      <p class="text-xs font-semibold text-nanhu-jade">近期梯控与本机限权记录</p>
      <div class="mt-2 space-y-1.5">
        <div
          v-for="evt in props.elevatorEvents.slice(0, 4)"
          :key="evt.event_id"
          class="flex flex-wrap items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 text-xs"
          :class="
            evt.payload.phase === 'WHITELIST_BLOCKED'
              ? 'border-nanhu-cinnabar/25 bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
              : 'border-nanhu-border bg-white text-nanhu-ink'
          "
        >
          <span class="inline-flex items-center gap-1.5 font-medium">
            <ShieldAlert
              v-if="evt.payload.phase === 'WHITELIST_BLOCKED'"
              class="h-3.5 w-3.5 text-nanhu-cinnabar"
            />
            <span>
              {{ evt.payload.target_floor }}F ({{ evt.payload.role === 'staff' ? '员工' : '宾客' }}) ·
              {{ evt.payload.phase === 'WHITELIST_BLOCKED' ? '限权拦截' : '乘梯通行' }}
            </span>
          </span>
          <span class="text-xs text-nanhu-ink-muted">{{ evt.payload.detail || evt.timestamp }}</span>
        </div>
      </div>
    </div>
  </section>
</template>
