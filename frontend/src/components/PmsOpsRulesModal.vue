<script setup lang="ts">
import { Save, SlidersHorizontal, X } from 'lucide-vue-next'
import { ref, watch } from 'vue'
import { PMS_DEPARTMENT_LABELS } from '@/data/hotelCatalog'
import { api, formatApiError, type PmsOpsRules } from '@/services/api'

const props = defineProps<{
  open: boolean
  rules: PmsOpsRules | null
  revision: string
}>()
const emit = defineEmits<{
  close: []
  saved: [rules: PmsOpsRules]
}>()

const draft = ref<PmsOpsRules | null>(null)
const busy = ref(false)
const error = ref('')

const exceptionMeta: Array<{ key: keyof PmsOpsRules['exceptions']; label: string; desc: string }> = [
  { key: 'overdue_checkout', label: '超时未退', desc: '在住客人超过离店日或今日退房截止时间仍未退房' },
  { key: 'rush_room', label: '抢房风险', desc: '今日预抵已排房，但房间仍处于待洁/在住/维修状态' },
  { key: 'maintenance_room', label: '维修房告警', desc: '将处于维修状态的客房纳入异常提醒' }
]

const taskMeta: Array<{ key: keyof PmsOpsRules['auto_tasks']; label: string; desc: string }> = [
  { key: 'turnover_clean', label: '退房翻房清洁', desc: '客房转为待洁时自动派单' },
  { key: 'pre_arrival_prep', label: '预抵客房准备', desc: '今日预抵且房间空净时派发备房单' },
  { key: 'rush_turnover', label: '抢房加急翻房', desc: '今日预抵但房间未空净时派发加急单' },
  { key: 'overdue_followup', label: '超时未退跟进', desc: '触发超时未退时自动派发前台跟进单' },
  { key: 'consumables_replenish', label: '耗材补货备货', desc: '库存触及触发点或存在在途时派发采购单' },
  { key: 'maintenance_check', label: '维修房巡检', desc: '客房处于维修状态时自动派发工程巡检单' }
]

const departments = Object.entries(PMS_DEPARTMENT_LABELS) as Array<[PmsOpsRules['auto_tasks']['turnover_clean']['assignee_type'], string]>
const hours = Array.from({ length: 24 }, (_, i) => i)

let wasOpen = false
watch(
  () => [props.open, props.rules] as const,
  ([isOpen, rules]) => {
    if (isOpen && (!wasOpen || !draft.value) && rules) {
      draft.value = JSON.parse(JSON.stringify(rules)) as PmsOpsRules
      error.value = ''
    }
    wasOpen = isOpen
  },
  { immediate: true }
)

async function save() {
  if (!draft.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const res = await api.updatePmsRules(draft.value, props.revision)
    if (!res.ok) throw new Error('规则保存未生效')
    emit('saved', res.rules)
    emit('close')
  } catch (err) {
    error.value = formatApiError(err)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open && draft"
      data-testid="pms-rules-modal"
      class="fixed inset-0 z-50 flex items-center justify-center bg-nanhu-jade-deep/50 p-4 backdrop-blur-[2px]"
      @click.self="emit('close')"
    >
      <div class="flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-nanhu-border bg-white shadow-2xl">
        <header class="flex items-center justify-between border-b border-nanhu-border px-5 py-3.5">
          <div class="flex items-center gap-2">
            <SlidersHorizontal class="h-4 w-4 text-nanhu-jade" />
            <h2 class="text-sm font-bold text-nanhu-jade">酒店自主异常与运维规则设置</h2>
          </div>
          <button type="button" class="rounded-lg p-1 text-nanhu-ink-muted hover:bg-nanhu-mist" aria-label="关闭规则设置" @click="emit('close')">
            <X class="h-4 w-4" />
          </button>
        </header>

        <div class="flex-1 space-y-5 overflow-y-auto p-5 text-xs">
          <p class="rounded-xl bg-nanhu-mist/80 px-3 py-2 leading-5 text-nanhu-jade">
            所有自动异常检测、退房超时阈值与自动派单规则均由酒店自主决定；关闭某条自动规则不会影响员工手动新建的任务。
          </p>

          <section class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-nanhu-border bg-nanhu-paper p-3.5">
            <div>
              <b class="text-nanhu-ink">今日退房截止时间（北京时间）</b>
              <p class="mt-0.5 text-nanhu-ink-muted">超过此时限仍未办理退房的今日预离房间将被判定为「超时未退」。</p>
            </div>
            <select v-model.number="draft.checkout_cutoff_hour" aria-label="退房截止时间" class="h-9 rounded-lg border border-nanhu-border bg-white px-3 text-xs font-semibold text-nanhu-jade">
              <option v-for="h in hours" :key="h" :value="h">{{ String(h).padStart(2, '0') }}:00</option>
            </select>
          </section>

          <section class="space-y-2">
            <h3 class="font-semibold text-nanhu-jade">高优先级异常检测规则</h3>
            <div class="divide-y divide-nanhu-border rounded-xl border border-nanhu-border">
              <div v-for="item in exceptionMeta" :key="item.key" class="flex flex-wrap items-center justify-between gap-3 px-3.5 py-2.5">
                <label class="flex min-w-[200px] flex-1 cursor-pointer items-start gap-2.5">
                  <input v-model="draft.exceptions[item.key].enabled" type="checkbox" class="mt-0.5 accent-nanhu-jade" />
                  <span>
                    <b class="text-nanhu-ink">{{ item.label }}</b>
                    <span class="block text-[11px] text-nanhu-ink-muted">{{ item.desc }}</span>
                  </span>
                </label>
                <div class="flex items-center gap-2">
                  <select
                    v-model="draft.exceptions[item.key].severity"
                    :disabled="!draft.exceptions[item.key].enabled"
                    class="h-8 rounded-lg border border-nanhu-border bg-white px-2 text-xs disabled:opacity-50"
                  >
                    <option value="critical">严重（紧急）</option>
                    <option value="high">高优先级</option>
                  </select>
                  <label class="inline-flex cursor-pointer items-center gap-1 whitespace-nowrap text-[11px] text-nanhu-ink-muted">
                    <input v-model="draft.exceptions[item.key].banner" :disabled="!draft.exceptions[item.key].enabled" type="checkbox" class="accent-nanhu-jade" />
                    置顶告警条
                  </label>
                </div>
              </div>
            </div>
          </section>

          <section class="space-y-2">
            <h3 class="font-semibold text-nanhu-jade">自动派发运维任务规则</h3>
            <div class="divide-y divide-nanhu-border rounded-xl border border-nanhu-border">
              <div v-for="item in taskMeta" :key="item.key" class="flex flex-wrap items-center justify-between gap-3 px-3.5 py-2.5">
                <label class="flex min-w-[200px] flex-1 cursor-pointer items-start gap-2.5">
                  <input v-model="draft.auto_tasks[item.key].enabled" type="checkbox" class="mt-0.5 accent-nanhu-jade" />
                  <span>
                    <b class="text-nanhu-ink">{{ item.label }}</b>
                    <span class="block text-[11px] text-nanhu-ink-muted">{{ item.desc }}</span>
                  </span>
                </label>
                <div class="flex items-center gap-2">
                  <select
                    v-model="draft.auto_tasks[item.key].priority"
                    :disabled="!draft.auto_tasks[item.key].enabled"
                    class="h-8 rounded-lg border border-nanhu-border bg-white px-2 text-xs disabled:opacity-50"
                  >
                    <option value="urgent">加急</option>
                    <option value="high">优先</option>
                    <option value="normal">常规</option>
                  </select>
                  <select
                    v-model="draft.auto_tasks[item.key].assignee_type"
                    :disabled="!draft.auto_tasks[item.key].enabled"
                    class="h-8 rounded-lg border border-nanhu-border bg-white px-2 text-xs disabled:opacity-50"
                  >
                    <option v-for="[val, label] in departments" :key="val" :value="val">{{ label }}</option>
                  </select>
                </div>
              </div>
            </div>
          </section>

          <p v-if="error" role="alert" class="rounded-lg bg-nanhu-cinnabar-wash px-3 py-2 text-nanhu-cinnabar">{{ error }}</p>
        </div>

        <footer class="flex items-center justify-end gap-2 border-t border-nanhu-border bg-nanhu-paper/60 px-5 py-3">
          <button type="button" class="rounded-lg border border-nanhu-border bg-white px-3 py-1.5 text-xs font-semibold text-nanhu-ink" @click="emit('close')">
            取消
          </button>
          <button
            type="button"
            data-testid="save-ops-rules-btn"
            :disabled="busy"
            class="inline-flex items-center gap-1.5 rounded-lg bg-nanhu-jade px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
            @click="save"
          >
            <Save class="h-3.5 w-3.5" />
            {{ busy ? '保存并同步中…' : '保存并立即生效' }}
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>
