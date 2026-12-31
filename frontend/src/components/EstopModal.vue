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

watch(
  () => props.open,
  (open) => {
    if (open) {
      reason.value = ''
      if (dialog.value && typeof dialog.value.showModal === 'function' && !dialog.value.open) {
        dialog.value.showModal()
      }
    } else if (dialog.value && typeof dialog.value.close === 'function' && dialog.value.open) {
      dialog.value.close()
    }
  },
  { flush: 'post' }
)

function handleConfirm() {
  emit('confirm', reason.value.trim() || '看板顶栏软件急停')
}
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="dialog"
      class="m-auto w-[calc(100%-2rem)] max-w-md rounded-2xl border border-nanhu-border bg-white p-0 shadow-2xl backdrop:bg-nanhu-jade-deep/70 backdrop:backdrop-blur-sm"
      aria-labelledby="estop-title"
      @cancel.prevent="!props.loading && emit('close')"
    >
      <div class="p-5 sm:p-6">
        <div class="flex items-start justify-between gap-3">
          <div class="flex items-center gap-3">
            <div class="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-nanhu-cinnabar-wash text-nanhu-cinnabar">
              <AlertOctagon class="h-6 w-6" />
            </div>
            <div>
              <h3 id="estop-title" class="text-lg font-semibold text-nanhu-jade">确认触发软件急停？</h3>
              <p class="text-xs text-nanhu-ink-muted">立即中止节目与带路并锁定运动 · 保持站立，不会断电卸力</p>
            </div>
          </div>
          <button
            type="button"
            :disabled="props.loading"
            aria-label="关闭确认窗口"
            class="rounded-lg p-1.5 text-nanhu-ink-subtle transition hover:bg-nanhu-mist hover:text-nanhu-jade"
            @click="emit('close')"
          >
            <X class="h-5 w-5" />
          </button>
        </div>

        <div class="mt-4 rounded-xl border border-nanhu-cinnabar/25 bg-nanhu-cinnabar-wash p-3.5 text-sm leading-relaxed text-nanhu-cinnabar">
          确认后将立即中止在演节目、清除活动任务并锁定全部底盘与肢体运动指令，机器人将<strong>保持当前站立姿态稳停，不会断电或全身卸力</strong>。如遇真机碰撞倾倒等紧急危险需要物理断电卸力，请直接按下机身或遥控器上的<strong>硬件急停</strong>按钮。
        </div>

        <div class="mt-4">
          <label for="estop-reason" class="block text-sm font-medium text-nanhu-jade">急停原因（选填）</label>
          <select
            id="estop-reason"
            v-model="reason"
            class="mt-1.5 w-full rounded-xl border border-nanhu-border bg-white px-3 py-2 text-sm text-nanhu-ink focus:border-nanhu-cinnabar focus:outline-none focus:ring-2 focus:ring-nanhu-cinnabar/20"
          >
            <option value="">看板顶栏软件急停</option>
            <option value="大堂客流密集">大堂客流密集</option>
            <option value="前台人工接管">前台人工接管</option>
            <option value="机器人动作异常">机器人动作异常</option>
          </select>
        </div>

        <div class="mt-6 flex flex-wrap items-center justify-end gap-3">
          <button
            type="button"
            class="rounded-xl border border-nanhu-border bg-white px-4 py-2 text-sm font-medium text-nanhu-ink-muted transition hover:bg-nanhu-mist"
            :disabled="props.loading"
            @click="emit('close')"
          >
            取消
          </button>
          <button
            type="button"
            class="inline-flex items-center gap-2 rounded-xl bg-nanhu-cinnabar px-4 py-2 text-sm font-semibold text-white shadow-sm transition hover:bg-red-700 disabled:opacity-60"
            :disabled="props.loading"
            @click="handleConfirm"
          >
            <AlertOctagon class="h-4 w-4" />
            <span>{{ props.loading ? '正在发送…' : '确认软件急停' }}</span>
          </button>
        </div>
      </div>
    </dialog>
  </Teleport>
</template>
