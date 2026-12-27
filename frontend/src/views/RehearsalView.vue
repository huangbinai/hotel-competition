<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { ChevronRight, MonitorPlay } from 'lucide-vue-next'
import HotelBrand from '@/components/HotelBrand.vue'
import ProgramRehearsal from '@/components/programs/ProgramRehearsal.vue'
import { clockText } from '@/components/programs/steps'
import { api, type ProgramRecord } from '@/services/api'

const templates = ref<ProgramRecord[]>([])
const selected = ref<ProgramRecord>()
const failed = ref(false)
let request: AbortController | undefined

async function load() {
  failed.value = false
  const controller = new AbortController()
  request = controller
  const timeout = window.setTimeout(() => controller.abort(), 8000)
  try {
    const result = await api.getRehearsalTemplates(controller.signal)
    if (controller.signal.aborted) throw new Error('timeout')
    templates.value = result.templates.filter(p => p.builtin && p.items?.length && !p.invalid)
    if (!templates.value.length) throw new Error('empty')
    selected.value = templates.value.find(p => p.program_id === 'preset_nanhu_romance')
  } catch {
    failed.value = true
  } finally {
    window.clearTimeout(timeout)
  }
}

onMounted(load)
onBeforeUnmount(() => request?.abort())
</script>

<template>
  <main class="shell-width space-y-4 pb-8 pt-4 sm:space-y-6 sm:pt-7">
    <header class="flex flex-wrap items-center justify-between gap-3">
      <HotelBrand subtitle="" />
      <span class="inline-flex items-center gap-2 rounded-full bg-nanhu-mist px-3 py-2 text-xs font-semibold text-nanhu-jade">
        <MonitorPlay class="h-4 w-4" />仅供彩排 · 不控制机器人
      </span>
    </header>
    <section v-if="failed" class="nanhu-card space-y-3 p-5" role="alert">
      <p>暂时无法载入彩排节目。请检查与酒店看板的网络连接。</p>
      <button class="p2-btn" @click="load">重新载入</button>
    </section>
    <ProgramRehearsal v-else-if="selected" :plan="selected" @close="selected = undefined" />
    <section v-else-if="templates.length" class="nanhu-card space-y-3 p-4 sm:p-6">
      <h1 class="panel-heading">选择彩排节目</h1>
      <button v-for="plan in templates" :key="plan.program_id"
        class="flex w-full items-center gap-3 rounded-xl border border-nanhu-border p-4 text-left hover:bg-nanhu-mist"
        @click="selected = plan">
        <span class="min-w-0 flex-1">
          <strong class="block text-sm text-nanhu-jade">{{ plan.name }}</strong>
          <span class="mt-1 block text-xs leading-5 text-nanhu-ink-muted">{{ plan.description }}</span>
        </span>
        <span class="text-xs tabular-nums text-nanhu-ink-muted">{{ plan.items.length }} 步 · {{ clockText(plan.duration_sec) }}</span>
        <ChevronRight class="h-4 w-4 shrink-0 text-nanhu-jade" />
      </button>
    </section>
    <p v-else class="nanhu-card p-5 text-sm" role="status">正在载入彩排节目…</p>
  </main>
</template>
