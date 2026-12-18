<script setup lang="ts">
import { AlertOctagon, X } from 'lucide-vue-next'
import { ref, watch } from 'vue'

const props = defineProps<{
  open: boolean
  loading: boolean
}>()

const emit = defineEmits<{
  close: []
  confirm: [reason: string]
}>()

const reason = ref('')
const dialog = ref<HTMLDialogElement>()

watch(() => props.open, (open) => {
  if (open) {
    reason.value = ''
    dialog.value?.showModal()
  } else {
    dialog.value?.close()
  }
}, { flush: 'post' })

function handleConfirm() {
  emit('confirm', reason.value.trim() || 'manager_estop')
}
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="dialog"
      class="m-auto w-[calc(100%-2rem)] max-w-md rounded-2xl bg-white p-0 shadow-2xl backdrop:bg-nanhu-jade-deep/70 backdrop:backdrop-blur-sm"
      aria-labelledby="estop-title"
      @cancel.prevent="!props.loading && emit('close')"
    >
      <div class="p-4 sm:p-6">
        <div class="flex items-start justify-between gap-3">
          <div class="flex items-center gap-3">
            <div class="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-nanhu-cinnabar-wash text-nanhu-cinnabar">
              <AlertOctagon class="h-6 w-6" />
            </div>
            <div>
              <h3 id="estop-title" class="text-lg font-semibold text-nanhu-jade">确认触发机器人软急停？</h3>
              <p class="text-xs text-nanhu-ink-muted">远程指令依赖机器人在线</p>
            </div>
          </div>
          <button
            type="button"
            :disabled="props.loading"
            aria-label="关闭确认窗口" class="rounded-lg p-1.5 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade"
            @click="emit('close')"
          >
            <X class="h-5 w-5" />
          </button>
        </div>

        <div class="mt-4 rounded-xl border border-nanhu-cinnabar/25 bg-nanhu-cinnabar-wash p-3.5 text-sm leading-relaxed text-nanhu-cinnabar">
          确认后将请求云端中止演出、锁定任务并向在线机器人发送急停指令并记录告警。请现场确认机器人已停稳，遇险立即使用本机急停。
        </div>

        <div class="mt-4">
          <label for="estop-reason" class="block text-sm font-medium text-nanhu-jade">急停原因（选填）</label>
          <select
            id="estop-reason" v-model="reason"
            class="mt-1.5 w-full rounded-xl border border-nanhu-border bg-white px-3 py-2 text-sm text-nanhu-ink focus:border-nanhu-cinnabar focus:outline-none focus:ring-2 focus:ring-nanhu-cinnabar/20"
          >
            <option value="">未指定</option>
            <option value="crowd_safety">大堂客流密集</option>
            <option value="operator_takeover">前台人工接管</option>
            <option value="abnormal_motion">机器人动作异常</option>
          </select>
        </div>

        <div class="mt-6 flex flex-wrap items-center justify-end gap-3">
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
            <span>{{ props.loading ? '正在发送…' : '发送软急停指令' }}</span>
          </button>
        </div>
      </div>
    </dialog>
  </Teleport>
</template>
