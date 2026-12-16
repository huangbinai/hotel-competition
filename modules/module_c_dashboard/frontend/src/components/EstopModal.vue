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
      class="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/70 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
    >
      <div class="w-full max-w-md rounded-2xl border border-red-200 bg-white p-6 shadow-2xl">
        <div class="flex items-start justify-between gap-3">
          <div class="flex items-center gap-3">
            <div class="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-red-100 text-red-600">
              <AlertOctagon class="h-6 w-6" />
            </div>
            <div>
              <h3 class="text-lg font-semibold text-slate-900">确认触发机器人软急停？</h3>
              <p class="text-xs text-slate-500">E-STOP · 最高优先级 P0/P1 安全中断</p>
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

        <div class="mt-4 rounded-xl border border-red-100 bg-red-50/70 p-3.5 text-sm leading-relaxed text-red-900">
          确认后将立即中止正在进行的节目单表演、带路或引导任务，向智元 A3-Ultra 下发
          <code class="rounded bg-red-100 px-1 py-0.5 font-mono text-xs">cmd.estop</code>，并生成紧急告警。
        </div>

        <div class="mt-4">
          <label class="block text-xs font-medium text-slate-600">急停原因备注</label>
          <input
            v-model="reason"
            type="text"
            class="mt-1.5 w-full rounded-xl border border-slate-200 px-3 py-2 text-sm text-slate-900 focus:border-red-500 focus:outline-none focus:ring-2 focus:ring-red-200"
            placeholder="例如：大堂客流密集 / 人工接管"
          />
        </div>

        <div class="mt-6 flex items-center justify-end gap-3">
          <button
            type="button"
            class="rounded-xl border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
            :disabled="props.loading"
            @click="emit('close')"
          >
            取消
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-2 rounded-xl bg-red-600 px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-red-700 disabled:opacity-60"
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
