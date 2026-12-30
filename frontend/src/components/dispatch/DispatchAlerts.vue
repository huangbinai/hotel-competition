<script setup lang="ts">
import { computed, inject } from 'vue'
import { Bell, ChevronRight, RefreshCw } from 'lucide-vue-next'
import { openAlertKey, useBotState } from '@/composables/useBotState'
import { formatAlertCode, formatClock } from '@/data/hotelCatalog'
import type { AlertRecord } from '@/services/api'

const { alerts, alertsNotice, refreshAlerts } = useBotState()
const openAlert = inject(openAlertKey, null)
const relevant = /^(?:NAV_|TOUR_|ARRIVAL_|ESTOP_|CHECKIN_|ROBOT_|CLEARANCE_|MOTION_|LOW_BATTERY$|WHITELIST_BLOCKED$|GUEST_ASSIST_NEEDED$)/
const urgent = (a: AlertRecord) => ['CRITICAL', 'URGENT', 'ERROR'].includes(a.level)
const priority = (a: AlertRecord) => (urgent(a) ? 0 : 2) + Number(a.acknowledged)
const records = computed(() => alerts.value.filter(item => !item.resolved && relevant.test(item.code))
  .sort((a, b) => priority(a) - priority(b) || b.id - a.id))
</script>

<template>
  <div v-if="records.length || alertsNotice" class="mt-3 border-t border-nanhu-border pt-3" data-testid="dispatch-alerts">
    <div class="flex items-center justify-between gap-2 text-xs text-nanhu-ink-muted">
      <span class="inline-flex items-center gap-1.5 font-semibold text-nanhu-ink"><Bell class="h-3.5 w-3.5" />关联告警</span>
      <span v-if="records.length && !alertsNotice">{{ records.length }} 条未结案</span>
    </div>
    <div v-if="alertsNotice" role="status" class="flex items-center justify-between gap-2 text-xs text-nanhu-gold-dark">
      <span>告警列表更新失败，记录可能已过期。</span>
      <button class="inline-flex min-h-11 items-center gap-1 font-semibold" @click="refreshAlerts(false)"><RefreshCw class="h-3.5 w-3.5" />重试</button>
    </div>
    <button v-for="alert in records.slice(0, 2)" :key="alert.id" :data-testid="`dispatch-alert-${alert.id}`"
      class="mt-2 flex min-h-11 w-full items-center gap-2 rounded-xl border px-3 py-2 text-left text-xs"
      :class="urgent(alert) ? 'border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash text-nanhu-cinnabar' : 'border-[#e9ddc1] bg-[#fdf9ef] text-[#865817]'"
      :disabled="!openAlert" @click="openAlert?.(alert.id)">
      <span class="shrink-0 tabular-nums">{{ formatClock(alert.ts).slice(0, 5) }}</span>
      <span class="flex-1 font-semibold leading-5">{{ formatAlertCode(alert.code) }}</span>
      <span class="shrink-0">{{ alert.acknowledged ? '已接手' : '待接手' }}</span><ChevronRight class="h-4 w-4 shrink-0" />
    </button>
    <button v-if="records.length > 2" class="mt-1 min-h-11 w-full text-center text-xs font-semibold text-nanhu-jade"
      @click="openAlert?.(records[2].id)">查看其余 {{ records.length - 2 }} 条告警</button>
  </div>
</template>
