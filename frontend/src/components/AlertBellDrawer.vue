<script setup lang="ts">
import { AlertTriangle, Bell, CheckCircle2, ClipboardCheck, X } from 'lucide-vue-next'
import { computed, reactive, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import {
  formatAlertCode,
  formatDateTime,
  formatResolutionCode,
  formatSeverity,
  RESOLUTION_OPTIONS
} from '@/data/hotelCatalog'
import type { AlertRecord, ResolutionCode } from '@/services/api'

const props = defineProps<{
  open: boolean
  selectedId?: number | null
  alerts: AlertRecord[]
  busyId: number | null
  notice: string
  unackedCount: number
}>()

const emit = defineEmits<{
  close: []
  acknowledge: [alertId: number]
  resolve: [payload: { alertId: number; resolutionCode: ResolutionCode }]
}>()

const drawer = ref<HTMLDialogElement>()
const list = ref<HTMLDivElement>()
const orderedAlerts = computed(() => {
  const selected = props.alerts.find(item => item.id === props.selectedId)
  return selected ? [selected, ...props.alerts.filter(item => item !== selected)] : props.alerts
})
const selectedResolution = reactive<Record<number, ResolutionCode>>({})

watch(
  () => props.open,
  (open) => {
    if (open) {
      if (list.value) list.value.scrollTop = 0
      if (drawer.value && typeof drawer.value.showModal === 'function' && !drawer.value.open) {
        drawer.value.showModal()
      }
    } else if (drawer.value && typeof drawer.value.close === 'function' && drawer.value.open) {
      drawer.value.close()
    }
  },
  { flush: 'post' }
)

function resolutionFor(id: number): ResolutionCode {
  return selectedResolution[id] || 'handled_onsite'
}

function setResolution(id: number, val: string) {
  selectedResolution[id] = (val as ResolutionCode) || 'handled_onsite'
}

function severityBadge(level: string): string {
  const key = level.toUpperCase()
  if (key === 'CRITICAL' || key === 'URGENT' || key === 'ERROR') {
    return 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border-nanhu-cinnabar/30'
  }
  if (key === 'WARN' || key === 'WARNING') {
    return 'bg-nanhu-gold-wash text-nanhu-gold-dark border-nanhu-gold/40'
  }
  return 'bg-nanhu-mist text-nanhu-jade border-nanhu-celadon'
}
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="drawer"
      data-testid="alert-bell-drawer"
      class="m-0 ml-auto h-dvh max-h-full w-full max-w-md bg-white p-0 backdrop:bg-nanhu-jade-deep/55 backdrop:backdrop-blur-[2px]"
      aria-labelledby="alerts-title"
      @cancel.prevent="emit('close')"
      @click.self="emit('close')"
    >
      <aside class="flex h-full w-full max-w-md flex-col border-l border-nanhu-border bg-nanhu-ivory shadow-2xl">
        <header class="flex items-center justify-between border-b border-nanhu-border bg-white/90 px-5 py-4">
          <div class="flex items-center gap-2.5">
            <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-nanhu-cinnabar-wash text-nanhu-cinnabar">
              <Bell class="h-4 w-4" />
            </div>
            <div>
              <h2 id="alerts-title" class="panel-heading">前台人工接手与安全告警</h2>
              <p class="text-xs text-nanhu-ink-muted">
                待接手 {{ props.unackedCount }} 条 · 共 {{ props.alerts.length }} 条近期记录
              </p>
            </div>
          </div>
          <button
            type="button"
            aria-label="关闭告警抽屉"
            class="rounded-lg p-1.5 text-nanhu-ink-subtle transition hover:bg-nanhu-mist hover:text-nanhu-jade"
            @click="emit('close')"
          >
            <X class="h-5 w-5" />
          </button>
        </header>

        <p v-if="props.notice" role="status" class="bg-amber-50 px-4 py-2 text-xs text-amber-900">
          {{ props.notice }}
        </p>

        <div ref="list" class="flex-1 space-y-3 overflow-y-auto bg-nanhu-paper/45 p-4">
          <div
            v-if="!props.notice && props.alerts.length === 0"
            class="flex flex-col items-center justify-center rounded-2xl border border-dashed border-nanhu-border bg-white/80 py-14 text-center"
          >
            <CheckCircle2 class="h-10 w-10 text-emerald-600" />
            <p class="mt-3 font-serif text-sm font-semibold text-nanhu-jade">当前暂无待处置告警</p>
            <p class="mt-1 text-xs text-nanhu-ink-subtle">运动状态请以实时任务与安全面板为准</p>
          </div>

          <article
            v-for="alert in orderedAlerts"
            :key="alert.id"
            :data-alert-id="alert.id"
            :data-selected="alert.id === props.selectedId || undefined"
            class="rounded-2xl border p-4 transition"
            :class="
              alert.resolved
                ? 'border-nanhu-border bg-white/75 opacity-80'
                : alert.acknowledged
                  ? 'border-nanhu-gold/40 bg-white shadow-xs'
                  : 'border-nanhu-cinnabar/35 bg-nanhu-cinnabar-wash/70 shadow-sm'
            "
          >
            <p v-if="alert.id === props.selectedId" class="mb-2 text-xs font-semibold text-nanhu-jade">来自带路与安全 · 已定位此告警</p>
            <div class="flex flex-wrap items-start justify-between gap-2">
              <div class="flex flex-wrap items-center gap-1.5">
                <span
                  class="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold"
                  :class="severityBadge(alert.level)"
                >
                  <AlertTriangle class="h-3 w-3" />
                  {{ formatSeverity(alert.level) }}
                </span>
                <span class="rounded-md border border-nanhu-border bg-white px-2 py-0.5 text-[11px] font-medium text-nanhu-ink">
                  {{ formatAlertCode(alert.code) }}
                </span>
              </div>
              <span class="text-[11px] tabular-nums text-nanhu-ink-subtle">{{ formatDateTime(alert.ts) }}</span>
            </div>

            <p class="mt-2.5 text-sm font-medium leading-snug text-nanhu-ink">{{ alert.message }}</p>

            <div class="mt-3 border-t border-nanhu-border/80 pt-3">
              <div v-if="alert.resolved" class="flex flex-wrap items-center justify-between gap-2 text-xs">
                <span class="inline-flex items-center gap-1 rounded-lg bg-emerald-100 px-2.5 py-1 font-medium text-emerald-800">
                  <ClipboardCheck class="h-3.5 w-3.5" />
                  已归档 · {{ formatResolutionCode(alert.resolution_code) }}
                </span>
                <span v-if="alert.resolved_at" class="tabular-nums text-[11px] text-nanhu-ink-subtle">
                  {{ formatDateTime(alert.resolved_at) }}
                </span>
              </div>

              <div v-else-if="alert.checkin_linked" class="flex flex-wrap items-center justify-between gap-2 text-xs">
                <span v-if="alert.checkin_task_id === null" class="font-semibold text-nanhu-cinnabar">工单待同步，请直接联系一楼前台。</span>
                <span v-else><template v-if="alert.checkin_task_id">工单 #{{ alert.checkin_task_id }} · </template>{{ alert.acknowledged ? '前台已接手，待现场处理' : '等待前台接手' }}</span>
                <RouterLink v-if="alert.checkin_task_id === null" to="/dispatch?tab=checkin" class="font-semibold text-nanhu-jade underline"
                  @click="emit('close')">查看陪护与同步状态</RouterLink>
                <RouterLink v-else to="/pms?tab=tasks&origin=checkin" class="rounded-lg bg-nanhu-jade px-3 py-2 font-semibold text-white"
                  @click="emit('close')">查看入住求助工单</RouterLink>
              </div>
              <div v-else class="space-y-2.5">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <span
                    v-if="alert.acknowledged"
                    class="inline-flex items-center gap-1 rounded-lg bg-nanhu-mist px-2.5 py-1 text-xs font-medium text-nanhu-jade"
                  >
                    <CheckCircle2 class="h-3.5 w-3.5" />
                    前台已接手跟进
                  </span>
                  <button
                    v-else
                    type="button"
                    :disabled="props.busyId !== null"
                    class="inline-flex items-center gap-1.5 rounded-lg bg-nanhu-jade px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:opacity-50"
                    @click="emit('acknowledge', alert.id)"
                  >
                    <CheckCircle2 class="h-3.5 w-3.5" />
                    {{ props.busyId === alert.id ? '处理中…' : '确认接手' }}
                  </button>
                </div>

                <div class="flex flex-wrap items-center gap-2">
                  <select
                    :value="resolutionFor(alert.id)"
                    aria-label="选择处置结案方式"
                    class="min-w-0 flex-1 rounded-lg border border-nanhu-border bg-white px-2.5 py-1.5 text-xs text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
                    @change="setResolution(alert.id, ($event.target as HTMLSelectElement).value)"
                  >
                    <option v-for="opt in RESOLUTION_OPTIONS" :key="opt.value" :value="opt.value">
                      {{ opt.label }}
                    </option>
                  </select>
                  <button
                    type="button"
                    :disabled="props.busyId !== null"
                    class="inline-flex shrink-0 items-center gap-1 rounded-lg border border-nanhu-jade/35 bg-white px-3 py-1.5 text-xs font-semibold text-nanhu-jade transition hover:bg-nanhu-mist disabled:opacity-50"
                    @click="emit('resolve', { alertId: alert.id, resolutionCode: resolutionFor(alert.id) })"
                  >
                    <ClipboardCheck class="h-3.5 w-3.5" />
                    结案归档
                  </button>
                </div>
              </div>
            </div>
          </article>
        </div>
      </aside>
    </dialog>
  </Teleport>
</template>
