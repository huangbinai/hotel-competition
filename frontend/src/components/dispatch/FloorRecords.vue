<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ChevronDown, ClipboardList, RotateCw } from 'lucide-vue-next'
import { api, formatApiError, type FloorRecord } from '@/services/api'
import { decisions, scenarioLabels, validRecord } from '@/data/floorAccess'
import { formatDateTime } from '@/data/hotelCatalog'
import FloorCheckResult from './FloorCheckResult.vue'

const records = ref<FloorRecord[]>([])
const loading = ref(false)
const error = ref('')

async function load() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const data = await api.getFloorRecords()
    if (!Array.isArray(data.records) || !data.records.every(validRecord)) throw new Error('通行记录不完整')
    records.value = data.records
  } catch (err) {
    error.value = formatApiError(err)
  } finally {
    loading.value = false
  }
}
onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-center justify-between gap-2">
      <h3 class="text-sm font-semibold text-nanhu-ink">模拟核验记录</h3>
      <button class="inline-flex min-h-10 items-center gap-1.5 text-xs font-medium text-nanhu-jade" :disabled="loading" @click="load">
        <RotateCw class="h-3.5 w-3.5" :class="{ 'animate-spin': loading }" />刷新记录
      </button>
    </div>
    <p class="mb-3 text-xs leading-5 text-nanhu-ink-muted">最近 50 次软件核验，不含真实乘梯或门禁操作。</p>
    <p v-if="error" role="alert" class="rounded-xl bg-nanhu-cinnabar-wash p-3 text-nanhu-cinnabar">
      读取记录失败。{{ error }}
    </p>
    <p v-else-if="loading && !records.length" role="status">正在读取通行记录…</p>
    <div v-else-if="!records.length" class="grid justify-items-center gap-2 rounded-xl bg-nanhu-paper px-4 py-10">
      <ClipboardList class="h-7 w-7 text-nanhu-jade" />
      <p class="font-semibold text-nanhu-ink">暂无核验记录</p>
      <p>运行一次模拟核验后，结果会保存在这里。</p>
    </div>
    <div v-else class="divide-y divide-nanhu-border border-y border-nanhu-border" data-testid="floor-records">
      <details v-for="row in records" :key="row.id" class="group">
        <summary class="flex cursor-pointer list-none items-center gap-2 py-3">
          <div class="min-w-0 flex-1">
            <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span class="text-[13px] font-semibold text-nanhu-ink">{{ scenarioLabels[row.scenario] }}</span>
              <span v-if="row.scenario === 'manual'">{{ row.role === 'guest' ? '宾客' : '员工' }} · {{ row.floor }}</span>
              <span v-else>{{ row.floor || '员工区示例' }}</span>
            </div>
            <time class="mt-1 block tabular-nums" :datetime="row.ts">{{ formatDateTime(row.ts) }}</time>
          </div>
          <span class="shrink-0 rounded-md px-2 py-1 font-medium" :class="decisions[row.decision].color">{{ decisions[row.decision].label }}</span>
          <ChevronDown class="h-4 w-4 shrink-0 transition-transform group-open:rotate-180" />
        </summary>
        <FloorCheckResult :record="row" class="pb-4 pt-1" />
      </details>
    </div>
  </div>
</template>
