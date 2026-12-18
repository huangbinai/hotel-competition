<script setup lang="ts">
import { AlertTriangle, Bell, CheckCircle2, MapPin, X } from 'lucide-vue-next'
import { ref, watch } from 'vue'
import { formatAlertCode, formatAlertLocation, formatSeverity, formatSourceModule } from '@/data/hotelCatalog'
import type { AlertItem } from '@/types/api'

const props = defineProps<{
  open: boolean
  alerts: AlertItem[]
  ackingId: string | null
  notice: string
  unackedCount: number
}>()

const emit = defineEmits<{
  close: []
  acknowledge: [alertId: string]
}>()

const drawer = ref<HTMLDialogElement>()
watch(() => props.open, (open) => {
  if (open) drawer.value?.showModal()
  else drawer.value?.close()
}, { flush: 'post' })

function formatTime(iso: string) {
  if (!iso) return ''
  return iso.replace('T', ' ').slice(0, 19)
}

function severityBadge(sev: string) {
  if (sev === 'critical' || sev === 'urgent') {
    return 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border-nanhu-cinnabar/30'
  }
  if (sev === 'warn') {
    return 'bg-nanhu-gold-wash text-nanhu-gold-dark border-nanhu-gold/40'
  }
  return 'bg-nanhu-mist text-nanhu-ink-muted border-nanhu-border'
}
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="drawer"
      class="m-0 ml-auto h-dvh max-h-full w-full max-w-md bg-white p-0 backdrop:bg-nanhu-jade-deep/55 backdrop:backdrop-blur-[2px]"
      aria-labelledby="alerts-title"
      @cancel.prevent="emit('close')"
      @click.self="emit('close')"
    >
      <aside class="flex h-full w-full max-w-md flex-col border-l border-nanhu-border bg-nanhu-ivory shadow-2xl">
        <header class="flex items-center justify-between border-b border-nanhu-border bg-white/80 px-5 py-4">
          <div class="flex items-center gap-2.5">
            <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-nanhu-cinnabar-wash text-nanhu-cinnabar">
              <Bell class="h-4 w-4" />
            </div>
            <div>
              <h2 id="alerts-title" class="panel-heading">前台人工接手与安全告警</h2>
              <p class="text-xs text-nanhu-ink-muted">待接手 {{ props.unackedCount }} 条 · 待处理优先，附近期记录</p>
            </div>
          </div>
          <button
            type="button" aria-label="关闭告警"
            class="rounded-lg p-1.5 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade"
            @click="emit('close')"
          >
            <X class="h-5 w-5" />
          </button>
        </header>

        <p v-if="props.notice" role="status" class="bg-amber-50 px-4 py-2 text-sm text-amber-900">{{ props.notice }}</p>
        <div class="flex-1 space-y-3 overflow-y-auto p-4">
          <div
            v-if="!props.notice && props.alerts.length === 0"
            class="flex flex-col items-center justify-center rounded-2xl border border-dashed border-nanhu-border bg-white/60 py-14 text-center"
          >
            <CheckCircle2 class="h-10 w-10 text-emerald-600" />
            <p class="mt-3 font-serif text-sm font-semibold text-nanhu-jade">当前暂无待处置告警</p>
            <p class="mt-1 text-xs text-nanhu-ink-subtle">有新告警时会在这里显示</p>
          </div>

          <article
            v-for="alert in props.alerts"
            :key="alert.alert_id"
            class="rounded-2xl border p-4 transition"
            :class="
              alert.acknowledged
                ? 'border-nanhu-border bg-white/70 opacity-75'
                : 'border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash/60 shadow-sm'
            "
          >
            <div class="flex flex-wrap items-start justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2">
                <span
                  class="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold"
                  :class="severityBadge(alert.severity)"
                >
                  <AlertTriangle class="h-3 w-3" />
                  {{ formatSeverity(alert.severity) }}
                </span>
                <span class="break-all rounded-md border border-nanhu-border bg-white px-2 py-0.5 font-mono text-[11px] text-nanhu-ink-muted">
                  {{ formatAlertCode(alert.code) }}
                </span>
              </div>
              <span class="text-[11px] tabular-nums text-nanhu-ink-subtle">{{ formatTime(alert.created_at) }}</span>
            </div>

            <p class="mt-2.5 text-sm font-medium leading-snug text-nanhu-ink">{{ alert.message }}</p>

            <div class="mt-3 flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-3 text-xs text-nanhu-ink-muted">
                <span>来源 {{ formatSourceModule(alert.source_module) }}</span>
                <span v-if="alert.location_poi" class="inline-flex items-center gap-1">
                  <MapPin class="h-3.5 w-3.5 text-nanhu-gold-dark" />
                  {{ formatAlertLocation(alert.location_poi) }}
                </span>
              </div>

              <span
                v-if="alert.acknowledged"
                class="inline-flex items-center gap-1 rounded-lg bg-emerald-100 px-2.5 py-1 text-xs font-medium text-emerald-800"
              >
                <CheckCircle2 class="h-3.5 w-3.5" />
                {{ alert.acknowledged_by || 'manager' }} 已接手
              </span>
              <button
                v-else
                type="button"
                class="inline-flex items-center gap-1.5 rounded-lg bg-nanhu-jade px-3 py-1.5 text-xs font-semibold text-nanhu-gold-light hover:bg-nanhu-jade-mid disabled:opacity-50"
                :disabled="props.ackingId !== null"
                @click="emit('acknowledge', alert.alert_id)"
              >
                <CheckCircle2 class="h-3.5 w-3.5" />
                {{ props.ackingId === alert.alert_id ? '处理中…' : '确认接手' }}
              </button>
            </div>
          </article>
        </div>
      </aside>
    </dialog>
  </Teleport>
</template>
