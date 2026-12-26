<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api, type CatalogItem, type ProgramRecord, type ProgramRun } from '@/services/api'
import { useBotState } from '@/composables/useBotState'

const { showToast, refreshAll } = useBotState()
const programs = ref<ProgramRecord[]>([])
const runs = ref<ProgramRun[]>([])
const dances = ref<CatalogItem[]>([])
const gestures = ref<CatalogItem[]>([])

async function loadAll() {
  const [p, r, cat] = await Promise.all([api.getPrograms(), api.getProgramRuns(), api.getCatalog()])
  programs.value = p.programs
  runs.value = r.runs
  dances.value = cat.dances
  gestures.value = cat.gestures
}

async function startProgram(id: string) {
  const res = await api.startProgram(id)
  showToast(res.ok ? '节目单已开始执行（已自动静音主动语音）' : `拦截：${res.detail || res.error}`, res.ok ? 'info' : 'warn')
  await refreshAll()
  setTimeout(() => void loadAll(), 1200)
}

async function stopProgram() {
  await api.stopProgram()
  showToast('已请求停止节目单', 'warn')
  await refreshAll()
  void loadAll()
}

async function triggerItem(item: CatalogItem) {
  const res = await api.performAction(item.id)
  showToast(res.ok ? `已触发：${item.label}` : `安全拦截：${res.detail || res.error}`, res.ok ? 'info' : 'warn')
}

onMounted(() => void loadAll())
</script>

<template>
  <div class="space-y-5">
    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <div class="flex items-center justify-between mb-3">
        <h2 class="font-semibold">预设节目单（演出期间自动静音主动对话）</h2>
        <button @click="stopProgram" class="px-3 py-1.5 rounded-lg bg-red-100 text-red-700 text-xs font-medium hover:bg-red-200">
          停止当前节目
        </button>
      </div>
      <div class="grid md:grid-cols-2 gap-3">
        <div v-for="p in programs" :key="p.program_id" class="p-3.5 rounded-lg border border-slate-200 flex flex-col justify-between">
          <div>
            <div class="font-semibold text-sm">{{ p.name }}</div>
            <div class="text-xs text-slate-500 mt-1">{{ p.description }}</div>
            <div class="text-[11px] text-slate-400 mt-1">{{ p.items.length }} 个步骤</div>
          </div>
          <button
            @click="startProgram(p.program_id)"
            class="mt-3 self-start px-3.5 py-1.5 rounded-lg bg-amber-600 text-white text-xs font-medium hover:bg-amber-700"
          >
            一键演出
          </button>
        </div>
      </div>
    </section>

    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <h2 class="font-semibold mb-1">5 支舞蹈（强制 ≥ 2.0m 净空）</h2>
      <p class="text-xs text-slate-500 mb-3">真机演出需现场有人监护并可随时按遥控器硬件急停。</p>
      <div class="flex flex-wrap gap-2">
        <button
          v-for="d in dances"
          :key="d.id"
          @click="triggerItem(d)"
          class="px-3.5 py-2 rounded-lg border border-slate-200 hover:border-amber-500 hover:bg-amber-50 text-sm"
        >
          {{ d.label }}（{{ d.duration_sec }}s）
        </button>
      </div>
    </section>

    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <h2 class="font-semibold mb-3">11 项礼仪与指引动作（常规 ≥ 2.0m / 到点指引 ≥ 0.5m）</h2>
      <div class="flex flex-wrap gap-2">
        <button
          v-for="g in gestures"
          :key="g.id"
          @click="triggerItem(g)"
          class="px-3 py-1.5 rounded-lg border border-slate-200 hover:border-amber-500 text-xs"
        >
          {{ g.label }}（≥{{ g.clearance_m }}m）
        </button>
      </div>
    </section>

    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <h2 class="font-semibold mb-2 text-sm">最近演出记录</h2>
      <div v-if="!runs.length" class="text-xs text-slate-400">暂无记录</div>
      <ul v-else class="divide-y divide-slate-100 text-xs">
        <li v-for="r in runs" :key="r.id" class="py-1.5 flex justify-between">
          <span><b>{{ r.name }}</b> · {{ r.status }} {{ r.detail ? `(${r.detail})` : '' }}</span>
          <span class="text-slate-400">{{ r.ts }}</span>
        </li>
      </ul>
    </section>
  </div>
</template>
