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
      class="fixed inset-0 z-50 flex items-center justify-center bg-nanhu-jade-deep/75 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
    >
      <div class="w-full max-w-md rounded-2xl border border-nanhu-gold/50 bg-nanhu-ivory p-6 shadow-2xl">
        <div class="flex items-start justify-between gap-3">
          <div class="flex items-center gap-3">
            <div class="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-nanhu-gold-wash text-nanhu-gold-dark">
              <ShieldAlert class="h-6 w-6" />
            </div>
            <div>
              <h3 class="font-serif text-lg font-bold text-nanhu-jade">2 米安全净空不足，已阻止起舞</h3>
              <p class="text-xs text-nanhu-ink-muted">智元 A3-Ultra 现场安全门控拦截</p>
            </div>
          </div>
          <button
            type="button"
            aria-label="关闭净空提示"
            class="rounded-lg p-1.5 text-nanhu-ink-subtle transition hover:bg-nanhu-mist hover:text-nanhu-jade"
            @click="emit('close')"
          >
            <X class="h-5 w-5" />
          </button>
        </div>

        <div class="mt-4 rounded-xl border border-nanhu-gold/40 bg-nanhu-gold-wash/70 p-4 text-sm text-nanhu-ink">
          <p class="font-semibold text-nanhu-jade">节目《{{ props.programName }}》在执行动作前触发安全拦截：</p>
          <p v-if="props.minObstacleM !== null" class="mt-2 text-base font-bold tabular-nums text-nanhu-cinnabar">
            实测最近障碍物距离：{{ props.minObstacleM.toFixed(2) }} m（安全要求 ≥ 2.00 m）
          </p>
          <p v-else class="mt-2 text-sm font-semibold text-nanhu-cinnabar">
            原因：{{ props.reason || '周围 2 米安全净空未通过检测' }}
          </p>
          <p class="mt-2 text-xs leading-relaxed text-nanhu-ink-muted">
            请先礼貌引导周围宾客退至 2 米安全范围外并清理障碍物，再点击下方按钮重新检测并启动演出。
          </p>
        </div>

        <div class="mt-6 flex items-center justify-end gap-3">
          <button
            type="button"
            class="rounded-xl border border-nanhu-border bg-white px-4 py-2 text-sm font-medium text-nanhu-ink-muted transition hover:bg-nanhu-mist"
            :disabled="props.retrying"
            @click="emit('close')"
          >
            关闭
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-2 rounded-xl bg-nanhu-jade px-4 py-2 text-sm font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:opacity-60"
            :disabled="props.retrying"
            @click="emit('retry')"
          >
            <RotateCcw class="h-4 w-4 text-nanhu-gold-light" :class="props.retrying ? 'animate-spin' : ''" />
            <span>{{ props.retrying ? '重新检测中…' : '清理完成，重新检测并重试' }}</span>
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
