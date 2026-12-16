<script setup lang="ts">
import { RotateCcw, ShieldAlert, X } from 'lucide-vue-next'

const props = defineProps<{
  open: boolean
  programName: string
  minObstacleM: number | null
  reason: string
  retrying: boolean
}>()

const emit = defineEmits<{
  close: []
  retry: []
}>()
</script>

<template>
  <Teleport to="body">
    <div
      v-if="props.open"
      class="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/75 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
    >
      <div class="w-full max-w-md rounded-2xl border border-amber-300 bg-white p-6 shadow-2xl">
        <div class="flex items-start justify-between gap-3">
          <div class="flex items-center gap-3">
            <div class="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-amber-100 text-amber-700">
              <ShieldAlert class="h-6 w-6" />
            </div>
            <div>
              <h3 class="text-lg font-semibold text-slate-900">2 米安全净空不足，已阻止起舞</h3>
              <p class="text-xs text-slate-500">CLEARANCE_BLOCKED · 智元 A3-Ultra 安全门控</p>
            </div>
          </div>
          <button
            type="button"
            class="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
            @click="emit('close')"
          >
            <X class="h-5 w-5" />
          </button>
        </div>

        <div class="mt-4 rounded-xl border border-amber-200 bg-amber-50/80 p-4 text-sm text-amber-950">
          <p class="font-medium">节目《{{ props.programName }}》在执行舞蹈节点前触发安全拦截：</p>
          <p v-if="props.minObstacleM !== null" class="mt-2 text-base font-bold tabular-nums text-red-700">
            实测最近障碍物距离：{{ props.minObstacleM.toFixed(2) }} m（安全要求 ≥ 2.00 m）
          </p>
          <p v-else class="mt-2 text-sm font-semibold text-red-700">
            原因：{{ props.reason || '机器人离线或未能完成 2 米激光/视觉净空检测' }}
          </p>
          <p class="mt-2 text-xs leading-relaxed text-amber-800">
            请先引导周围宾客或工作人员退至 2 米安全范围外并清理障碍物，再点击下方按钮重新检测并启动演出。
          </p>
        </div>

        <div class="mt-6 flex items-center justify-end gap-3">
          <button
            type="button"
            class="rounded-xl border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
            :disabled="props.retrying"
            @click="emit('close')"
          >
            关闭
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-2 rounded-xl bg-brand-navy px-4 py-2 text-sm font-semibold text-white hover:bg-slate-800 disabled:opacity-60"
            :disabled="props.retrying"
            @click="emit('retry')"
          >
            <RotateCcw class="h-4 w-4 text-brand-gold" :class="props.retrying ? 'animate-spin' : ''" />
            <span>{{ props.retrying ? '重新检测启动中...' : '清理完成，重新检测并重试' }}</span>
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
