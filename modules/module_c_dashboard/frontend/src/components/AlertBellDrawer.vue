<script setup lang="ts">
import { AlertTriangle, Bell, CheckCircle2, MapPin, X } from 'lucide-vue-next'
import type { AlertItem } from '@/types/api'

const props = defineProps<{
  open: boolean
  alerts: AlertItem[]
  ackingId: string | null
}>()

const emit = defineEmits<{
  close: []
  acknowledge: [alertId: string]
}>()

function formatTime(iso: string) {
  if (!iso) return ''
  return iso.replace('T', ' ').slice(0, 19)
}

function severityBadge(sev: string) {
  if (sev === 'critical' || sev === 'urgent') {
    return 'bg-red-100 text-red-700 border-red-200'
  }
  if (sev === 'warn') {
    return 'bg-amber-100 text-amber-800 border-amber-200'
  }
  return 'bg-slate-100 text-slate-700 border-slate-200'
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="props.open"
      class="fixed inset-0 z-50 flex justify-end bg-slate-950/50 backdrop-blur-[2px]"
      @click.self="emit('close')"
    >
      <aside class="flex h-full w-full max-w-md flex-col bg-white shadow-2xl">
        <header class="flex items-center justify-between border-b border-slate-200 px-5 py-4">
          <div class="flex items-center gap-2.5">
            <Bell class="h-5 w-5 text-red-600" />
            <div>
              <h2 class="text-base font-semibold text-slate-900">前台人工接手与安全告警</h2>
              <p class="text-xs text-slate-500">挑战 2 异常升级 · 缺卡 · 急停 / 看门狗超时</p>
            </div>
          </div>
          <button
            type="button"
            class="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
            @click="emit('close')"
          >
            <X class="h-5 w-5" />
          </button>
        </header>

        <div class="flex-1 space-y-3 overflow-y-auto p-4">
          <div
            v-if="props.alerts.length === 0"
            class="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-200 py-14 text-center"
          >
            <CheckCircle2 class="h-10 w-10 text-emerald-500" />
            <p class="mt-3 text-sm font-medium text-slate-700">当前暂无告警记录</p>
            <p class="mt-1 text-xs text-slate-400">所有设备与自助入住会话运行平稳</p>
          </div>

          <article
            v-for="alert in props.alerts"
            :key="alert.alert_id"
            class="rounded-2xl border p-4 transition"
            :class="
              alert.acknowledged
                ? 'border-slate-200 bg-slate-50/70 opacity-75'
                : 'border-red-200 bg-red-50/40 shadow-sm'
            "
          >
            <div class="flex items-start justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2">
                <span
                  class="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold"
                  :class="severityBadge(alert.severity)"
                >
                  <AlertTriangle class="h-3 w-3" />
                  {{ alert.severity.toUpperCase() }}
                </span>
                <span class="rounded-md bg-slate-100 px-2 py-0.5 font-mono text-[11px] text-slate-700">
                  {{ alert.code }}
                </span>
              </div>
              <span class="text-[11px] tabular-nums text-slate-400">{{ formatTime(alert.created_at) }}</span>
            </div>

            <p class="mt-2.5 text-sm font-medium leading-snug text-slate-900">{{ alert.message }}</p>

            <div class="mt-3 flex flex-wrap items-center justify-between gap-2">
              <div class="flex items-center gap-3 text-xs text-slate-500">
                <span>来源: {{ alert.source_module }}</span>
                <span v-if="alert.location_poi" class="inline-flex items-center gap-1">
                  <MapPin class="h-3.5 w-3.5 text-slate-400" />
                  {{ alert.location_poi }}
                </span>
              </div>

              <span
                v-if="alert.acknowledged"
                class="inline-flex items-center gap-1 rounded-lg bg-emerald-100 px-2.5 py-1 text-xs font-medium text-emerald-700"
              >
                <CheckCircle2 class="h-3.5 w-3.5" />
                {{ alert.acknowledged_by || 'manager' }} 已接手
              </span>
              <button
                v-else
                type="button"
                class="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
                :disabled="props.ackingId === alert.alert_id"
                @click="emit('acknowledge', alert.alert_id)"
              >
                <CheckCircle2 class="h-3.5 w-3.5" />
                {{ props.ackingId === alert.alert_id ? '处理中...' : '已接手确认' }}
              </button>
            </div>
          </article>
        </div>
      </aside>
    </div>
  </Teleport>
</template>
