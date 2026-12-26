<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '@/services/api'
import { useBotState } from '@/composables/useBotState'

const { health, snapshot, showToast, refreshAll } = useBotState()
const turns = ref<Array<Record<string, unknown>>>([])

const pmsSummary = computed(() => (snapshot.pms_summary as Record<string, number> | undefined) ?? {})
const alerts = computed(() => (snapshot.open_alerts as Array<Record<string, unknown>> | undefined) ?? [])
const events = computed(() => (snapshot.recent_events as Array<Record<string, unknown>> | undefined) ?? [])
const fastRate = computed(() => {
  if (!turns.value.length) return '--'
  const hits = turns.value.filter((t) => t.channel === 'fast').length
  return `${Math.round((hits / turns.value.length) * 100)}%`
})

async function loadTurns() {
  try {
    const res = await api.getDialogueTurns(50)
    turns.value = res.turns
  } catch {
    // Non-blocking.
  }
}

async function quickGoto(poi: string, label: string) {
  const res = await api.gotoPoi(poi)
  showToast(res.ok ? `已下发前往${label}` : `被拦截: ${res.detail || res.error}`, res.ok ? 'info' : 'warn')
  await refreshAll()
}

async function quickAction(id: string, label: string) {
  const res = await api.performAction(id)
  showToast(res.ok ? `已执行动作：${label}` : `被拦截: ${res.detail || res.error}`, res.ok ? 'info' : 'warn')
}

onMounted(() => {
  void refreshAll()
  void loadTurns()
})
</script>

<template>
  <div class="space-y-5">
    <section class="grid grid-cols-2 lg:grid-cols-4 gap-4">
      <div class="bg-white rounded-xl border border-slate-200 p-4">
        <div class="text-xs text-slate-500">机器人状态</div>
        <div class="text-xl font-bold mt-1" :class="health?.robot_online ? 'text-emerald-600' : 'text-red-600'">
          {{ health?.robot_online ? '在线就绪' : '未连接' }}
        </div>
        <div class="text-xs text-slate-400 mt-1">模式：{{ health?.mock ? 'MOCK 演示' : '真实 HDU' }}</div>
      </div>

      <div class="bg-white rounded-xl border border-slate-200 p-4">
        <div class="text-xs text-slate-500">对话轮次 / 快通道命中</div>
        <div class="text-xl font-bold mt-1">{{ turns.length }} / {{ fastRate }}</div>
        <div class="text-xs text-slate-400 mt-1">快通道 &lt;50ms · 慢通道前缀缓存</div>
      </div>

      <div class="bg-white rounded-xl border border-slate-200 p-4">
        <div class="text-xs text-slate-500">PMS 在住 / 待补耗材</div>
        <div class="text-xl font-bold mt-1">
          {{ pmsSummary.occupied_rooms ?? 0 }}/{{ pmsSummary.total_rooms ?? 30 }} · {{ pmsSummary.shortage_items ?? 0 }}项
        </div>
        <div class="text-xs text-slate-400 mt-1">30 间模拟房 · 13 种耗材预测</div>
      </div>

      <div class="bg-white rounded-xl border border-slate-200 p-4">
        <div class="text-xs text-slate-500">未关闭告警</div>
        <div class="text-xl font-bold mt-1" :class="alerts.length ? 'text-red-600' : 'text-emerald-600'">
          {{ alerts.length }}
        </div>
        <div class="text-xs text-slate-400 mt-1">数据库：{{ health?.db_ok ? 'WAL 正常' : '异常' }}</div>
      </div>
    </section>

    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <h2 class="font-semibold text-sm mb-3">高频快捷操作</h2>
      <div class="flex flex-wrap gap-2">
        <button @click="quickGoto('welcome_origin', '迎宾原点')" class="px-3.5 py-2 rounded-lg bg-amber-600 text-white text-sm hover:bg-amber-700">
          回迎宾原点
        </button>
        <button @click="quickGoto('front_desk', '前台')" class="px-3.5 py-2 rounded-lg bg-slate-800 text-white text-sm hover:bg-slate-900">
          带路去前台
        </button>
        <button @click="quickGoto('elevator', '电梯口')" class="px-3.5 py-2 rounded-lg bg-slate-100 text-slate-800 text-sm hover:bg-slate-200">
          去电梯口
        </button>
        <button @click="quickAction('wave_hands', '挥手致意')" class="px-3.5 py-2 rounded-lg bg-slate-100 text-slate-800 text-sm hover:bg-slate-200">
          挥手致意
        </button>
        <button @click="quickAction('hand_heart', '比心礼仪')" class="px-3.5 py-2 rounded-lg bg-slate-100 text-slate-800 text-sm hover:bg-slate-200">
          比心礼仪
        </button>
      </div>
    </section>

    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <div class="flex items-center justify-between mb-3">
        <h2 class="font-semibold text-sm">实时事件流</h2>
        <button @click="refreshAll" class="text-xs text-amber-700 hover:underline">手动刷新</button>
      </div>
      <div v-if="!events.length" class="text-sm text-slate-400 py-4 text-center">暂无事件</div>
      <ul v-else class="divide-y divide-slate-100 text-sm max-h-80 overflow-auto">
        <li v-for="ev in events" :key="String(ev.id)" class="py-2 flex items-start justify-between gap-3">
          <div>
            <span class="px-1.5 py-0.5 text-xs rounded bg-slate-100 text-slate-600 mr-2">{{ ev.category }}</span>
            <span class="font-medium">{{ ev.name }}</span>
            <span class="text-slate-500 text-xs ml-2">{{ JSON.stringify(ev.payload) }}</span>
          </div>
          <span class="text-xs text-slate-400 whitespace-nowrap">{{ ev.ts }}</span>
        </li>
      </ul>
    </section>
  </div>
</template>
