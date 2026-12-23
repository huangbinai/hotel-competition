<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Building2, ChevronDown, Database, Radio, ShieldAlert, ShieldCheck } from 'lucide-vue-next'
import { api } from '@/services/api'

const props = defineProps<{
  connected: boolean
  observeOnly?: boolean
}>()

const snapshot = ref<Awaited<ReturnType<typeof api.getHealth>> | null>(null)
const failed = ref(false)
const open = ref(false)
const rootEl = ref<HTMLElement | null>(null)

const isObserveOnly = computed(() => {
  const health = snapshot.value
  return Boolean(
    props.observeOnly
    || (health?.robot?.online && health.robot.alerts?.some(item => item.code === 'OBSERVE_ONLY'))
  )
})

const envLabel = computed(() => {
  const health = snapshot.value
  if (isObserveOnly.value) return '安全只读模式'
  if (!health) return failed.value ? '运行状态待确认' : '检测连接中'
  if (health.mock_robot_enabled === true) return '演练仿真环境'
  if (health.deploy_mode === 'cloud_nginx') return '云端部署'
  if (health.deploy_mode === 'lan_fallback') return '局域网部署'
  return '运行状态待确认'
})

const pillLabel = computed(() => {
  const health = snapshot.value
  if (isObserveOnly.value) return '安全只读模式'
  if (!health) return failed.value ? '运行状态待确认' : '检测连接中'
  if (health.mock_robot_enabled === true) return '演练仿真环境'
  if (health.deploy_mode === 'cloud_nginx') return props.connected ? '云端在线' : '重连中'
  if (health.deploy_mode === 'lan_fallback') return props.connected ? '局域网在线' : '重连中'
  return '运行状态待确认'
})

const pillTone = computed(() => {
  const health = snapshot.value
  if (isObserveOnly.value) {
    return { pill: 'border-amber-200/90 bg-amber-50/90 text-amber-900 hover:bg-amber-100/80', dot: 'bg-amber-500' }
  }
  if (!health) {
    return failed.value
      ? { pill: 'border-amber-200 bg-amber-50/90 text-amber-800 hover:bg-amber-100/80', dot: 'bg-amber-500' }
      : { pill: 'border-nanhu-border bg-[#f4f7f6] text-nanhu-ink-muted hover:bg-[#ebf1ef]', dot: 'bg-[#8ea19f]' }
  }
  if (health.mock_robot_enabled === true) {
    return { pill: 'border-sky-200/90 bg-sky-50/90 text-sky-900 hover:bg-sky-100/80', dot: 'bg-sky-500' }
  }
  if (health.deploy_mode === 'cloud_nginx' || health.deploy_mode === 'lan_fallback') {
    return props.connected
      ? { pill: 'border-emerald-200/80 bg-emerald-50/80 text-emerald-900 hover:bg-emerald-100/75', dot: 'bg-[#159871] shadow-[0_0_0_3px_rgba(21,152,113,0.16)]' }
      : { pill: 'border-amber-200/90 bg-amber-50/90 text-amber-900 hover:bg-amber-100/80', dot: 'bg-amber-500' }
  }
  return { pill: 'border-amber-200 bg-amber-50/90 text-amber-800 hover:bg-amber-100/80', dot: 'bg-amber-500' }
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

function handleDocumentClick(event: MouseEvent) {
  if (!open.value || !rootEl.value) return
  if (!rootEl.value.contains(event.target as Node)) open.value = false
}

function handleKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && open.value) open.value = false
}

onMounted(() => {
  void refresh()
  timer = window.setInterval(refresh, 15000)
  document.addEventListener('click', handleDocumentClick)
  document.addEventListener('keydown', handleKeydown)
})

watch(() => props.connected, refresh)

onBeforeUnmount(() => {
  window.clearInterval(timer)
  request?.abort()
  request = undefined
  document.removeEventListener('click', handleDocumentClick)
  document.removeEventListener('keydown', handleKeydown)
})
</script>

<template>
  <div ref="rootEl" class="relative shrink-0" aria-label="运行环境">
    <button
      type="button"
      :aria-expanded="open"
      aria-haspopup="true"
      class="inline-flex h-8 items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 text-xs font-medium transition sm:px-3"
      :class="pillTone.pill"
      :title="`查看系统运行状态：${pillLabel}`"
      @click="open = !open"
    >
      <span class="h-2 w-2 shrink-0 rounded-full" :class="pillTone.dot" />
      <span class="hidden sm:inline">{{ pillLabel }}</span>
      <ChevronDown class="h-3.5 w-3.5 shrink-0 opacity-70 transition-transform" :class="open ? 'rotate-180' : ''" />
    </button>

    <Transition
      enter-active-class="transition duration-150 ease-out"
      enter-from-class="translate-y-1 opacity-0"
      enter-to-class="translate-y-0 opacity-100"
      leave-active-class="transition duration-100 ease-in"
      leave-from-class="translate-y-0 opacity-100"
      leave-to-class="translate-y-1 opacity-0"
    >
      <div
        v-if="open"
        class="absolute right-0 top-[calc(100%+8px)] z-50 w-72 rounded-2xl border border-nanhu-border bg-white p-4 text-left shadow-[0_14px_38px_-12px_rgba(12,65,62,0.22)]"
      >
        <div class="flex items-center justify-between border-b border-nanhu-border pb-2.5">
          <p class="text-[13px] font-semibold text-nanhu-ink">系统运行状态</p>
          <span class="text-[11px] font-medium text-nanhu-ink-muted">每 15 秒自动检测</span>
        </div>

        <dl class="mt-3 space-y-2.5 text-xs">
          <div class="flex items-center justify-between gap-3">
            <dt class="inline-flex items-center gap-1.5 text-nanhu-ink-muted">
              <component :is="isObserveOnly ? ShieldAlert : ShieldCheck" class="h-3.5 w-3.5 text-nanhu-jade" />
              运行环境
            </dt>
            <dd class="font-semibold" :class="failed || isObserveOnly ? 'text-amber-800' : 'text-nanhu-ink'">
              {{ envLabel }}
            </dd>
          </div>

          <div class="flex items-center justify-between gap-3">
            <dt class="inline-flex items-center gap-1.5 text-nanhu-ink-muted">
              <Radio class="h-3.5 w-3.5 text-nanhu-jade" />
              实时通道
            </dt>
            <dd class="font-semibold" :class="props.connected ? 'text-emerald-700' : 'text-amber-800'">
              {{ props.connected ? '已连接' : '重连中' }}
            </dd>
          </div>

          <template v-if="snapshot">
            <div class="flex items-center justify-between gap-3">
              <dt class="inline-flex items-center gap-1.5 text-nanhu-ink-muted">
                <Database class="h-3.5 w-3.5 text-nanhu-jade" />
                数据服务
              </dt>
              <dd class="font-semibold" :class="snapshot.db_ok === true ? 'text-emerald-700' : 'text-amber-800'">
                {{ snapshot.db_ok === true ? '正常' : '待检查' }}
              </dd>
            </div>

            <div class="flex items-center justify-between gap-3">
              <dt class="inline-flex items-center gap-1.5 text-nanhu-ink-muted">
                <Building2 class="h-3.5 w-3.5 text-nanhu-jade" />
                酒店房态 PMS
              </dt>
              <dd class="font-semibold" :class="snapshot.pms?.online ? 'text-emerald-700' : 'text-amber-800'">
                {{ snapshot.pms?.online ? '在线' : '离线' }}
              </dd>
            </div>
          </template>
        </dl>

        <p
          v-if="isObserveOnly"
          class="mt-3 rounded-xl border border-amber-200/80 bg-amber-50/85 px-3 py-2 text-[11px] leading-relaxed text-amber-900"
        >
          当前为安全只读观察模式，仅同步设备状态，移动派发与演出启动暂未开放。
        </p>
      </div>
    </Transition>
  </div>
</template>
