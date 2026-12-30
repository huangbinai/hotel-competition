<script setup lang="ts">
import { ClipboardPlus, X } from 'lucide-vue-next'
import { reactive, ref, watch } from 'vue'
import { PMS_DEPARTMENT_LABELS, PMS_TASK_TYPE_LABELS } from '@/data/hotelCatalog'
import { api, formatApiError, type PmsRoom, type PmsTask, type PmsTaskCreatePayload } from '@/services/api'

const props = defineProps<{
  open: boolean
  rooms: PmsRoom[]
  revision: string
}>()
const emit = defineEmits<{
  close: []
  created: [task: PmsTask]
}>()

const busy = ref(false)
const error = ref('')
const form = reactive<PmsTaskCreatePayload>({
  title: '',
  detail: '',
  room_no: '',
  priority: 'high',
  assignee_type: 'housekeeping',
  task_type: 'custom',
  is_exception: false
})

const departments = Object.entries(PMS_DEPARTMENT_LABELS) as Array<[PmsTaskCreatePayload['assignee_type'], string]>
const types = Object.entries(PMS_TASK_TYPE_LABELS).filter(([key]) => key !== 'checkin_help')

watch(
  () => props.open,
  isOpen => {
    if (isOpen) {
      form.title = ''
      form.detail = ''
      form.room_no = ''
      form.priority = 'high'
      form.assignee_type = 'housekeeping'
      form.task_type = 'custom'
      form.is_exception = false
      error.value = ''
    }
  }
)

async function submit() {
  if (!form.title.trim() || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const res = await api.createPmsTask(
      {
        ...form,
        title: form.title.trim(),
        detail: (form.detail || '').trim(),
        room_no: (form.room_no || '').trim()
      },
      props.revision
    )
    if (!res.ok) throw new Error('任务创建失败')
    emit('created', res.task)
    emit('close')
  } catch (err) {
    error.value = formatApiError(err)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      data-testid="pms-manual-task-modal"
      class="fixed inset-0 z-50 flex items-center justify-center bg-nanhu-jade-deep/50 p-4 backdrop-blur-[2px]"
      @click.self="emit('close')"
    >
      <form class="w-full max-w-lg overflow-hidden rounded-2xl border border-nanhu-border bg-white shadow-2xl" @submit.prevent="submit">
        <header class="flex items-center justify-between border-b border-nanhu-border px-5 py-3.5">
          <div class="flex items-center gap-2">
            <ClipboardPlus class="h-4 w-4 text-nanhu-jade" />
            <h2 class="text-sm font-bold text-nanhu-jade">新建运维任务 / 标记异常</h2>
          </div>
          <button type="button" class="rounded-lg p-1 text-nanhu-ink-muted hover:bg-nanhu-mist" aria-label="关闭新建任务" @click="emit('close')">
            <X class="h-4 w-4" />
          </button>
        </header>

        <div class="space-y-3 p-5 text-xs">
          <label class="block space-y-1">
            <span class="font-medium text-nanhu-ink-muted">任务标题 *</span>
            <input v-model="form.title" required maxlength="80" placeholder="例如：1508 室空调异响需检修" class="h-9 w-full rounded-lg border border-nanhu-border px-3 focus:border-nanhu-jade" />
          </label>

          <div class="grid grid-cols-2 gap-3">
            <label class="block space-y-1">
              <span class="font-medium text-nanhu-ink-muted">关联房号（留空为全店）</span>
              <input v-model="form.room_no" list="pms-room-options" placeholder="如：1508" class="h-9 w-full rounded-lg border border-nanhu-border px-3 focus:border-nanhu-jade" />
              <datalist id="pms-room-options">
                <option v-for="r in rooms" :key="r.room_no" :value="r.room_no">{{ r.room_no }} · {{ r.label }}</option>
              </datalist>
            </label>
            <label class="block space-y-1">
              <span class="font-medium text-nanhu-ink-muted">任务类型</span>
              <select v-model="form.task_type" class="h-9 w-full rounded-lg border border-nanhu-border bg-white px-2.5">
                <option v-for="[k, label] in types" :key="k" :value="k">{{ label }}</option>
              </select>
            </label>
          </div>

          <div class="grid grid-cols-2 gap-3">
            <label class="block space-y-1">
              <span class="font-medium text-nanhu-ink-muted">负责部门</span>
              <select v-model="form.assignee_type" class="h-9 w-full rounded-lg border border-nanhu-border bg-white px-2.5">
                <option v-for="[k, label] in departments" :key="k" :value="k">{{ label }}</option>
              </select>
            </label>
            <label class="block space-y-1">
              <span class="font-medium text-nanhu-ink-muted">优先级</span>
              <select v-model="form.priority" class="h-9 w-full rounded-lg border border-nanhu-border bg-white px-2.5">
                <option value="urgent">加急</option>
                <option value="high">优先</option>
                <option value="normal">常规</option>
              </select>
            </label>
          </div>

          <label class="block space-y-1">
            <span class="font-medium text-nanhu-ink-muted">详情备注（请勿填写宾客完整姓名、手机号或证件号）</span>
            <textarea v-model="form.detail" maxlength="300" rows="3" placeholder="补充现场情况、所需工具或处理要求" class="w-full rounded-lg border border-nanhu-border px-3 py-2 focus:border-nanhu-jade"></textarea>
          </label>

          <label class="flex cursor-pointer items-center gap-2 rounded-xl border border-rose-200 bg-rose-50/70 px-3 py-2 text-rose-900">
            <input v-model="form.is_exception" type="checkbox" class="accent-nanhu-cinnabar" />
            <span>同时置顶到顶部「高优先级运营异常」告警条</span>
          </label>

          <p v-if="error" role="alert" class="rounded-lg bg-nanhu-cinnabar-wash px-3 py-2 text-nanhu-cinnabar">{{ error }}</p>
        </div>

        <footer class="flex items-center justify-end gap-2 border-t border-nanhu-border bg-nanhu-paper/60 px-5 py-3">
          <button type="button" class="rounded-lg border border-nanhu-border bg-white px-3 py-1.5 text-xs font-semibold text-nanhu-ink" @click="emit('close')">
            取消
          </button>
          <button
            type="submit"
            data-testid="submit-manual-task-btn"
            :disabled="busy || !form.title.trim()"
            class="rounded-lg bg-nanhu-jade px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
          >
            {{ busy ? '创建中…' : '创建任务' }}
          </button>
        </footer>
      </form>
    </div>
  </Teleport>
</template>
