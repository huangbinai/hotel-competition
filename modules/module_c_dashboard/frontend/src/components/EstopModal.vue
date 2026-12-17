<script setup lang="ts">
import { AlertOctagon, X } from 'lucide-vue-next'
import { ref } from 'vue'

const props = defineProps<{
  open: boolean
  loading: boolean
}>()

const emit = defineEmits<{
  close: []
  confirm: [reason: string]
}>()

const reason = ref('manager_estop')

function handleConfirm() {
  emit('confirm', reason.value.trim() || 'manager_estop')
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="props.open"
      class="fixed inset-0 z-50 flex items-center justify-center bg-nanhu-jade-deep/70 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
    >
      <div class="w-full max-w-md rounded-2xl border border-nanhu-cinnabar/35 bg-nanhu-ivory p-6 shadow-2xl">
        <div class="flex items-start justify-between gap-3">
          <div class="flex items-center gap-3">
            <div class="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-nanhu-cinnabar-wash text-nanhu-cinnabar">
              <AlertOctagon class="h-6 w-6" />
            </div>
            <div>
              <h3 class="font-serif text-lg font-bold text-nanhu-jade">确认触发机器人软急停？</h3>
              <p class="text-xs text-nanhu-ink-muted">E-STOP · 最高优先级安全中断保护</p>
            </div>
          </div>
          <button
            type="button"
            class="rounded-lg p-1.5 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade"
            @click="emit('close')"
          >
            <X class="h-5 w-5" />
          </button>
        </div>

        <div class="mt-4 rounded-xl border border-nanhu-cinnabar/25 bg-nanhu-cinnabar-wash p-3.5 text-sm leading-relaxed text-nanhu-cinnabar">
          确认后将立即中止正在进行的节目单表演、带路或引导任务，向智元 A3-Ultra 下发
          <code class="rounded bg-white/80 px-1.5 py-0.5 font-mono text-xs text-nanhu-cinnabar">cmd.estop</code>，并生成紧急告警。
        </div>

        <div class="mt-4">
          <label class="block text-xs font-semibold text-nanhu-jade">急停原因备注</label>
          <input
            v-model="reason"
            type="text"
            class="mt-1.5 w-full rounded-xl border border-nanhu-border bg-white px-3 py-2 text-sm text-nanhu-ink focus:border-nanhu-cinnabar focus:outline-none focus:ring-2 focus:ring-nanhu-cinnabar/20"
            placeholder="例如：大堂客流密集 / 前台人工接管"
          />
        </div>

        <div class="mt-6 flex items-center justify-end gap-3">
          <button
            type="button"
            class="rounded-xl border border-nanhu-border bg-white px-4 py-2 text-sm font-medium text-nanhu-ink-muted hover:bg-nanhu-mist"
            :disabled="props.loading"
            @click="emit('close')"
          >
            取消
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-2 rounded-xl bg-nanhu-cinnabar px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-red-700 disabled:opacity-60"
            :disabled="props.loading"
            @click="handleConfirm"
          >
            <AlertOctagon class="h-4 w-4" />
            <span>{{ props.loading ? '正在下发急停...' : '立即执行软急停' }}</span>
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
