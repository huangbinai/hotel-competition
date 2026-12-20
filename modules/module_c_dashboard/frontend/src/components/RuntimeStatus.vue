<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Database, Radio, ShieldCheck } from 'lucide-vue-next'
import { api } from '@/services/api'

const props = defineProps<{ connected: boolean }>()
const snapshot = ref<Awaited<ReturnType<typeof api.getHealth>> | null>(null)
const failed = ref(false)
const mode = computed(() => {
  const health = snapshot.value
  if (!health) return failed.value ? '运行环境未确认' : '正在核对运行环境'
  if (health.robot?.online && health.robot.alerts?.some(item => item.code === 'OBSERVE_ONLY')) return '只读联调 · 禁止派单'
  if (health.mock_robot_enabled === true) return '内置仿真已配置'
  if (health.deploy_mode === 'cloud_nginx') return '云端部署'
  if (health.deploy_mode === 'lan_fallback') return '局域网部署'
  return '运行环境未确认'
})

let request: AbortController | undefined
let timer: number | undefined
async function refresh() {
  request?.abort()
  const current = new AbortController()
  request = current
  const timeout = window.setTimeout(() => current.abort(), 4000)
  try {
    const data = await api.getHealth(current.signal)
    if (current === request) {
      snapshot.value = data
      failed.value = false
    }
  } catch {
    if (current === request) {
      snapshot.value = null
      failed.value = true
    }
  } finally {
    window.clearTimeout(timeout)
  }
}

onMounted(() => {
  void refresh()
  timer = window.setInterval(refresh, 15000)
})
watch(() => props.connected, refresh)
onBeforeUnmount(() => {
  window.clearInterval(timer)
  request?.abort()
  request = undefined
})
</script>

<template>
  <div class="shrink-0 border-b border-nanhu-border bg-[#f1f6f4] text-[12px] text-[#45645e]" aria-label="运行环境">
    <div class="shell-width flex flex-wrap items-center gap-x-5 gap-y-1 py-1.5">
      <span class="inline-flex items-center gap-1.5 font-semibold" :class="failed ? 'text-amber-800' : 'text-nanhu-jade'">
        <ShieldCheck class="h-3.5 w-3.5" />{{ mode }}
      </span>
      <span class="inline-flex items-center gap-1" :class="{ 'text-amber-800': !props.connected }">
        <Radio class="h-3.5 w-3.5" />{{ props.connected ? '实时连接正常' : '实时连接待恢复' }}
      </span>
      <template v-if="snapshot">
        <span class="inline-flex items-center gap-1" :class="{ 'text-amber-800': snapshot.db_ok !== true }">
          <Database class="h-3.5 w-3.5" />{{ snapshot.db_ok === true ? '数据库正常' : '数据库待检查' }}
        </span>
        <span :class="{ 'text-amber-800': !snapshot.pms?.online }">PMS {{ snapshot.pms?.online ? '在线' : '离线' }}</span>
      </template>
    </div>
  </div>
</template>
