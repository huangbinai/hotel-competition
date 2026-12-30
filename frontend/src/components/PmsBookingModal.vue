<script setup lang="ts">
import { ROOM_STATUS_LABELS as roomLabels } from '@/data/hotelCatalog'
import type { PmsRoom } from '@/services/api'
import SupplyDialog from './SupplyDialog.vue'

defineProps<{
  open: boolean
  form: {
    booking_ref: string
    guest_label: string
    room_no: string
    check_in: string
    check_out: string
    guest_count: number | ''
  }
  today: string
  minCheckOut: string
  available: PmsRoom[]
  unavailableRoom: string
  canBook: boolean
  busy?: boolean
  disabled?: boolean
}>()

const emit = defineEmits<{
  close: []
  submit: []
}>()
</script>

<template>
  <SupplyDialog
    v-if="open"
    title="新建预订"
    :busy="busy"
    @close="emit('close')"
  >
    <form class="space-y-4" data-testid="booking-modal-form" @submit.prevent="emit('submit')">
      <div class="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
        <label class="flex flex-col gap-1 text-xs font-medium text-nanhu-ink-muted">
          <span>宾客称呼 *</span>
          <input
            v-model.trim="form.guest_label"
            required
            maxlength="24"
            autocomplete="off"
            placeholder="脱敏称呼（如：陈先生）"
            class="h-9 w-full rounded-lg border border-nanhu-border bg-white px-2.5 text-xs text-nanhu-ink focus:border-nanhu-jade"
          />
        </label>
        <label class="flex flex-col gap-1 text-xs font-medium text-nanhu-ink-muted">
          <span>同住总人数</span>
          <input
            v-model.number="form.guest_count"
            type="number"
            min="1"
            max="8"
            step="1"
            data-testid="guest-count"
            placeholder="按房型"
            class="h-9 w-full rounded-lg border border-nanhu-border bg-white px-2.5 text-xs text-nanhu-ink focus:border-nanhu-jade"
          />
        </label>
        <label class="flex flex-col gap-1 text-xs font-medium text-nanhu-ink-muted">
          <span>入住日 *</span>
          <input
            v-model="form.check_in"
            type="date"
            required
            :min="today"
            class="h-9 w-full rounded-lg border border-nanhu-border bg-white px-2.5 text-xs text-nanhu-ink focus:border-nanhu-jade"
          />
        </label>
        <label class="flex flex-col gap-1 text-xs font-medium text-nanhu-ink-muted">
          <span>离店日 *</span>
          <input
            v-model="form.check_out"
            type="date"
            required
            :min="minCheckOut"
            class="h-9 w-full rounded-lg border border-nanhu-border bg-white px-2.5 text-xs text-nanhu-ink focus:border-nanhu-jade"
          />
        </label>
        <label class="flex flex-col gap-1 text-xs font-medium text-nanhu-ink-muted sm:col-span-2">
          <span>可订客房 *</span>
          <select
            v-model="form.room_no"
            required
            aria-label="选择房号"
            class="h-9 w-full rounded-lg border border-nanhu-border bg-white px-2.5 text-xs text-nanhu-ink focus:border-nanhu-jade"
          >
            <option value="" disabled>{{ available.length ? '请选择房号' : '该时段无房' }}</option>
            <option v-for="r in available" :key="r.room_no" :value="r.room_no">
              {{ r.room_no }} · {{ r.label }}（{{ roomLabels[r.status] }}）
            </option>
          </select>
        </label>
        <label class="flex flex-col gap-1 text-xs font-medium text-nanhu-ink-muted sm:col-span-2">
          <span>预订单号</span>
          <input
            v-model.trim="form.booking_ref"
            maxlength="40"
            placeholder="单号（选填）"
            class="h-9 w-full rounded-lg border border-nanhu-border bg-white px-2.5 text-xs text-nanhu-ink focus:border-nanhu-jade"
          />
        </label>
      </div>

      <p v-if="unavailableRoom" class="rounded-lg bg-rose-50 px-3 py-2 text-xs text-nanhu-cinnabar" role="alert">
        {{ unavailableRoom }} 室在所选时段不可订，请重新选房。
      </p>
      <p class="text-xs leading-5 text-nanhu-ink-muted">
        仅填脱敏称呼。人数留空按房型配额计算，已自动排除维修及日期冲突房。
      </p>

      <div class="flex items-center justify-end gap-2 border-t border-nanhu-border pt-3.5">
        <button type="button" class="action" :disabled="busy" @click="emit('close')">取消</button>
        <button
          class="action primary"
          type="submit"
          data-testid="submit-booking-btn"
          :disabled="disabled || busy || !canBook"
        >
          {{ busy ? '提交中…' : '确认预订' }}
        </button>
      </div>
    </form>
  </SupplyDialog>
</template>
