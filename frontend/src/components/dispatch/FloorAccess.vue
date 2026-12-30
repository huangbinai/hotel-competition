<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import {
  BedDouble, BriefcaseBusiness, ChevronDown, ChevronRight, ClipboardCheck, ConciergeBell,
  DoorClosed, History, KeyRound, Layers, Presentation, RotateCw, ShieldBan, ShieldCheck, Utensils
} from 'lucide-vue-next'
import { api, formatApiError, type FloorRecord, type FloorScenario, type FloorZone } from '@/services/api'
import { decisions, policyLabels, scenarioLabels, validRecord } from '@/data/floorAccess'
import { showToast } from '@/composables/useBotState'
import FloorCheckResult from './FloorCheckResult.vue'
import FloorRecords from './FloorRecords.vue'

const tabs = [
  { id: 'policy', label: '楼层策略', icon: Layers },
  { id: 'simulation', label: '模拟核验', icon: ClipboardCheck },
  { id: 'records', label: '通行记录', icon: History }
] as const
type Tab = typeof tabs[number]['id']
const tab = ref<Tab>('policy')
const tabBar = ref<HTMLElement>()
const panel = ref<HTMLElement>()
const outcome = ref<HTMLElement>()
const roleInput = ref<HTMLSelectElement>()
const zones = ref<FloorZone[]>([])
const zoneIcons = { lobby: ConciergeBell, meeting: Presentation, dining: Utensils, rooms: BedDouble, staff: BriefcaseBusiness }
const policyColors = {
  allow: 'bg-nanhu-mist text-nanhu-jade', guide: 'bg-amber-50 text-nanhu-gold-dark',
  no_stop: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar', authorized: 'bg-sky-50 text-sky-800',
  deny: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar'
}
const scenarios = [
  { id: 'guest_floor', icon: ShieldBan, description: '请求前往 18F' },
  { id: 'staff_authorized', icon: BriefcaseBusiness, description: '到站后门禁放行' },
  { id: 'guest_stop', icon: BedDouble, description: '途中停靠 18F' },
  { id: 'door_denied', icon: DoorClosed, description: '到站后禁止通过' }
] as const
const exceptions = ['unauthorized', 'lift_timeout', 'door_timeout', 'unknown_stop'] as const

function selectTab(id: Tab, focus = false) {
  if (id !== tab.value && panel.value) panel.value.scrollTop = 0
  tab.value = id
  if (focus) void nextTick(() => tabBar.value?.querySelector<HTMLButtonElement>('[aria-selected="true"]')?.focus({ preventScroll: true }))
}

function navigateTabs(event: KeyboardEvent) {
  const i = tabs.findIndex(t => t.id === tab.value)
  const next = { ArrowLeft: (i + tabs.length - 1) % tabs.length, ArrowRight: (i + 1) % tabs.length, Home: 0, End: tabs.length - 1 }
  if (!Object.hasOwn(next, event.key)) return
  event.preventDefault()
  selectTab(tabs[next[event.key as keyof typeof next]].id, true)
}

const loading = ref(true)
const error = ref('')
const guest = ref('')
const staff = ref('')
const saved = ref('')
const saving = ref(false)
const checking = ref<FloorRecord['scenario'] | null>(null)
const checkError = ref('')
const role = ref<'guest' | 'staff'>('guest')
const target = ref('18F')
const result = ref<FloorRecord | null>(null)
const activeExample = computed(() => {
  const scenario = checking.value ?? result.value?.scenario
  return scenario && scenario !== 'manual' ? scenario : null
})
let checkSequence = 0

const normalize = (text: string) => text.normalize('NFKC').trim().toUpperCase()
const validFloor = (floor: string) => /^(?:[1-9]\d{0,2}F|B[1-9]\d?)$/.test(floor)
function floors(text: string) {
  const values = normalize(text).split(/[,\s、]+/).filter(Boolean)
  if (!values.length || !values.every(validFloor)) return []
  return [...new Set(['1F', ...values])].sort((a, b) => a.localeCompare(b, 'en', { numeric: true }))
}
const guestTags = computed(() => floors(guest.value))
const staffTags = computed(() => floors(staff.value))
const normalized = computed(() => JSON.stringify([guestTags.value, staffTags.value]))
const dirty = computed(() => !!saved.value && saved.value !== normalized.value)
const valid = computed(() => !!guestTags.value.length && !!staffTags.value.length)
const ready = computed(() => !!saved.value && !loading.value && !saving.value && !error.value)
const canSave = computed(() => ready.value && dirty.value && valid.value)
const canCheck = computed(() => ready.value && !dirty.value && !checking.value && validFloor(normalize(target.value)))

function clearResult() {
  checkSequence++
  checking.value = null
  checkError.value = ''
  result.value = null
}
function openManualCheck() {
  clearResult()
  void nextTick(() => roleInput.value?.focus())
}
watch([guest, staff, target, role], () => {
  if (checking.value === 'manual' || result.value?.scenario === 'manual' || checkError.value) clearResult()
}, { flush: 'sync' })

function accept(data: { guest_floors: string[]; staff_floors: string[] }) {
  for (const list of [data.guest_floors, data.staff_floors]) {
    if (!Array.isArray(list) || !list.length || !list.every(f => typeof f === 'string' && validFloor(normalize(f)))) {
      throw new Error('未读到完整的楼层规则')
    }
  }
  guest.value = data.guest_floors.join(', ')
  staff.value = data.staff_floors.join(', ')
  saved.value = normalized.value
}
async function load() {
  loading.value = true
  saved.value = ''
  error.value = ''
  try {
    const data = await api.getWhitelist()
    zones.value = data.zones ?? []
    accept(data)
  } catch (err) {
    error.value = formatApiError(err)
  } finally {
    loading.value = false
  }
}
async function save() {
  if (!canSave.value) return
  saving.value = true
  clearResult()
  try {
    const data = await api.updateWhitelist(guestTags.value, staffTags.value)
    if (!data.ok) throw new Error(data.detail || '规则保存未确认')
    accept(data)
    showToast('楼层白名单已保存', 'info')
  } catch (err) {
    // A timed-out write may have succeeded. Require another read before retrying.
    error.value = `保存结果待核实。${formatApiError(err)}`
    saved.value = ''
  } finally {
    saving.value = false
  }
}
async function check(scenario: FloorScenario | 'manual') {
  if (checking.value || (scenario === 'manual' && !canCheck.value)) return
  if (tab.value !== 'simulation') selectTab('simulation', true)
  const floor = normalize(target.value)
  const ticket = ++checkSequence
  checking.value = scenario
  checkError.value = ''
  result.value = null
  try {
    const record = scenario === 'manual'
      ? (await api.checkFloor(role.value, floor)).record
      : await api.simulateFloor(scenario)
    if (ticket !== checkSequence) return
    if (!validRecord(record) || !record.steps || record.scenario !== scenario
      || (scenario === 'manual' && (record.floor !== floor || record.role !== role.value))) {
      throw new Error('核验结果不完整或与本次请求不符')
    }
    result.value = record
  } catch (err) {
    if (ticket === checkSequence) checkError.value = formatApiError(err)
  } finally {
    if (ticket === checkSequence) {
      checking.value = null
      await nextTick()
      if (ticket === checkSequence && tab.value === 'simulation') {
        outcome.value?.scrollIntoView?.({ block: 'nearest' })
      }
    }
  }
}
onMounted(load)
</script>

<template>
  <div class="-mx-5 -my-4 flex h-[calc(100%+2rem)] flex-col text-xs text-nanhu-ink-muted" data-testid="floor-access">
    <div ref="tabBar" role="tablist" aria-label="楼层通行管理" class="grid shrink-0 grid-cols-3 border-b border-nanhu-border bg-white px-4" @keydown="navigateTabs">
      <button v-for="item in tabs" :id="`floor-tab-${item.id}`" :key="item.id" role="tab"
        :data-testid="`floor-tab-${item.id}`" :aria-selected="tab === item.id" :aria-controls="`floor-panel-${item.id}`"
        :tabindex="tab === item.id ? 0 : -1" class="floor-tab" @click="selectTab(item.id)">
        <component :is="item.icon" class="h-4 w-4 shrink-0 max-[365px]:hidden" />{{ item.label }}
      </button>
    </div>

    <div ref="panel" :id="`floor-panel-${tab}`" role="tabpanel" :aria-labelledby="`floor-tab-${tab}`"
      class="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain scroll-py-4 px-5 py-4">
      <template v-if="tab === 'records'">
        <p v-if="checking" role="status">正在完成本次核验…</p>
        <FloorRecords v-else />
      </template>
      <template v-else>
        <div v-if="error" role="alert" class="rounded-xl bg-nanhu-cinnabar-wash px-3 py-2 text-nanhu-cinnabar">
          楼层规则暂不可用。{{ error }}
          <button data-testid="retry-floor-rules" class="inline-flex min-h-10 items-center gap-1 font-semibold underline" @click="load">
            <RotateCw class="h-4 w-4" />重新读取规则
          </button>
        </div>
        <p v-if="loading" role="status">正在读取楼层规则…</p>
        <section v-if="tab === 'policy' && !loading && !error">
          <div class="section-title"><h3>机器人通行策略</h3><span>未配置区域默认拦截</span></div>
          <ul v-if="zones.length" class="divide-y divide-nanhu-border overflow-hidden rounded-xl border border-nanhu-border">
            <li v-for="zone in zones" :key="zone.key" :data-testid="`zone-${zone.key}`" class="zone-row">
              <component :is="zoneIcons[zone.key]" class="h-4 w-4 text-nanhu-jade max-[360px]:hidden" />
              <span class="font-semibold tabular-nums" :class="zone.key === 'staff' ? 'text-xs text-nanhu-ink-muted' : 'text-nanhu-jade-deep'">{{ zone.floors }}</span>
              <span>{{ zone.name }}</span>
              <span class="badge" :class="policyColors[zone.policy]"><i class="h-1.5 w-1.5 rounded-full bg-current"></i>{{ policyLabels[zone.policy] }}</span>
            </li>
          </ul>
          <p v-else role="alert">楼层分区未载入，请检查服务版本。</p>
          <p class="mt-2 leading-5">员工区楼层待酒店确认。即使员工可进入客房层，机器人也不得在该层停留或出梯。</p>
        </section>

        <section>
          <div class="section-title"><h3>梯控与门禁联动</h3><span>离线模拟 · 真机限于 1F</span></div>
          <div class="grid grid-cols-2 gap-2.5" :class="{ compact: tab === 'simulation' }">
            <button v-for="item in scenarios" :key="item.id" :data-testid="`scenario-${item.id}`"
              class="scenario" :disabled="!!checking || saving" :aria-pressed="activeExample === item.id"
              @click="check(item.id)">
              <component v-if="tab === 'policy'" :is="item.icon" class="h-[18px] w-[18px] shrink-0 text-nanhu-jade" />
              <span class="min-w-0">
                <span class="block font-semibold text-nanhu-ink">{{ scenarioLabels[item.id] }}</span>
                <span :class="tab === 'policy' ? 'mt-0.5 block text-xs text-nanhu-ink-muted' : 'sr-only'">{{ item.description }}</span>
              </span>
              <ChevronRight v-if="tab === 'policy'" class="ml-auto h-3.5 w-3.5 shrink-0 text-nanhu-ink-muted max-[445px]:hidden" />
            </button>
          </div>
          <div class="mt-1.5 grid grid-cols-4 gap-1.5 max-[355px]:grid-cols-2" role="group" aria-label="其他异常场景">
            <button v-for="id in exceptions" :key="id" class="extra-case" :data-testid="`scenario-${id}`"
              :aria-pressed="activeExample === id" :disabled="!!checking || saving" @click="check(id)">
              {{ scenarioLabels[id] }}
            </button>
          </div>
        </section>

        <details v-show="tab === 'policy'" v-if="!loading && !error" class="group border-t border-nanhu-border">
          <summary class="flex min-h-12 cursor-pointer list-none items-center gap-2">
            <KeyRound class="h-4 w-4 text-nanhu-jade" />
            <span class="text-[13px] font-semibold text-nanhu-ink">人员楼层白名单</span>
            <span class="ml-auto" :class="{ 'text-nanhu-gold-dark': dirty }">{{ dirty ? '待保存' : '查看与编辑' }}</span>
            <ChevronDown class="h-4 w-4 transition-transform group-open:rotate-180" />
          </summary>
          <div class="space-y-3">
            <p class="leading-5">仅供自定义核验使用，不改变机器人通行策略或快捷场景。1F 常驻放行，楼层间用逗号或空格分隔。</p>
            <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-[1fr_1.5fr]">
              <label class="min-w-0 font-medium text-nanhu-jade">宾客授权楼层
                <input v-model="guest" data-testid="guest-floors" :disabled="saving" :aria-invalid="!guestTags.length" class="field mt-1.5" />
              </label>
              <label class="min-w-0 font-medium text-nanhu-jade">员工授权楼层
                <input v-model="staff" data-testid="staff-floors" :disabled="saving" :aria-invalid="!staffTags.length" class="field mt-1.5" />
              </label>
            </div>
            <p v-if="!valid" role="alert" class="text-nanhu-cinnabar">两个角色均需填写有效楼层，如 1F、12F。可用逗号或空格分隔。</p>
            <p v-else-if="dirty" class="break-words leading-5 text-nanhu-gold-dark">
              待保存 · 宾客 {{ guestTags.join('、') }}，员工 {{ staffTags.join('、') }}。保存后可核验。
            </p>
            <div class="flex flex-wrap items-center justify-end gap-3">
              <button v-if="dirty" class="min-h-11 font-medium text-nanhu-jade underline" :disabled="saving" @click="load">放弃修改</button>
              <button data-testid="save-whitelist" :disabled="!canSave" class="primary" @click="save">
                <ShieldCheck class="h-4 w-4" />{{ saving ? '保存中…' : '保存楼层白名单' }}
              </button>
            </div>
          </div>
        </details>

        <section v-if="tab === 'simulation'" class="space-y-4">
          <div v-if="!activeExample && !loading && !error" class="border-t border-nanhu-border pt-4">
            <div class="section-title"><h3>自定义核验</h3><span>使用已保存的人员白名单</span></div>
            <div class="grid grid-cols-[1fr_1fr_auto] gap-2">
              <select ref="roleInput" v-model="role" aria-label="核验角色" class="field">
                <option value="guest">宾客</option><option value="staff">员工</option>
              </select>
              <input v-model="target" aria-label="目标楼层" placeholder="18F" class="field uppercase" :aria-invalid="!validFloor(normalize(target))" @keyup.enter="check('manual')" />
              <button class="primary" :disabled="!canCheck" @click="check('manual')">
                {{ checking === 'manual' ? '核验中…' : '模拟核验' }}
              </button>
            </div>
            <p v-if="dirty" class="mt-2 text-nanhu-gold-dark">请先在「楼层策略」保存或放弃白名单修改。</p>
            <p v-else-if="!validFloor(normalize(target))" class="mt-2 text-nanhu-cinnabar">请输入有效楼层，如 1F、18F。</p>
          </div>
          <p v-if="checking" role="status" class="flex items-center gap-2"><RotateCw class="h-4 w-4 animate-spin" />正在核验…</p>
          <p v-else-if="checkError" ref="outcome" role="alert" class="rounded-xl bg-nanhu-cinnabar-wash p-3 leading-5 text-nanhu-cinnabar">核验异常。{{ checkError }}</p>
          <div v-else-if="result" ref="outcome" role="status" data-testid="floor-result" class="rounded-xl border border-nanhu-border p-3.5">
            <div class="section-title">
              <h3>核验结果 <span class="text-xs font-normal text-nanhu-ink-muted">· {{ scenarioLabels[result.scenario] }}</span></h3>
              <span class="badge" :class="decisions[result.decision].color">{{ decisions[result.decision].label }}</span>
            </div>
            <FloorCheckResult :record="result" />
          </div>
          <p v-else class="rounded-xl bg-nanhu-paper p-3 leading-5">选择快捷场景或输入目标楼层，即可查看核验步骤。模拟不会控制底盘、电梯或门禁。</p>
          <button v-if="activeExample && !checking && !loading && !error" class="flex min-h-12 w-full items-center gap-2 border-t border-nanhu-border text-nanhu-jade" @click="openManualCheck">
            <KeyRound class="h-4 w-4" />
            <span class="text-[13px] font-semibold">自定义核验</span>
            <span class="ml-auto text-nanhu-ink-muted">使用已保存的人员白名单</span>
            <ChevronRight class="h-4 w-4 shrink-0" />
          </button>
        </section>
      </template>
    </div>
  </div>
</template>

<style scoped>
.floor-tab {
  @apply flex min-h-12 items-center justify-center gap-1.5 border-b-2 border-transparent text-[13px] font-medium transition-colors hover:text-nanhu-jade;
}
.floor-tab[aria-selected="true"] {
  @apply border-nanhu-jade font-semibold text-nanhu-jade;
}
.section-title {
  @apply mb-2.5 flex flex-wrap items-center justify-between gap-1.5;
}
.section-title h3 {
  @apply text-sm font-semibold text-nanhu-ink;
}
.zone-row {
  @apply grid min-h-11 grid-cols-[auto_5.25rem_1fr_auto] items-center gap-2 px-3 py-2 text-[13px] text-nanhu-ink;
}
.badge {
  @apply inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-1 text-xs font-medium;
}
.scenario {
  @apply flex min-h-[66px] items-center gap-2.5 rounded-xl border border-nanhu-border px-3 py-2 text-left text-[13px] leading-5 transition-colors hover:border-nanhu-jade/50 hover:bg-nanhu-mist/50 disabled:opacity-60;
}
.extra-case {
  @apply min-h-9 rounded-lg border border-nanhu-border px-1 font-medium text-nanhu-ink-muted hover:border-nanhu-jade/50 hover:text-nanhu-jade disabled:opacity-60;
}
.compact {
  @apply grid-cols-4 gap-1.5;
}
.compact .scenario {
  @apply min-h-9 flex-row items-center justify-center rounded-lg px-0.5 py-1 text-center text-xs;
}
@media (max-width: 355px) {
  .compact { @apply grid-cols-2; }
}
.scenario[aria-pressed="true"], .extra-case[aria-pressed="true"] {
  @apply border-nanhu-jade bg-nanhu-mist;
}
.primary {
  @apply inline-flex min-h-11 items-center justify-center gap-1.5 rounded-xl bg-nanhu-jade px-3 font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:bg-nanhu-mist disabled:text-nanhu-ink-muted;
}
.field {
  @apply block min-h-11 w-full min-w-0 rounded-xl border border-nanhu-border bg-white px-2.5 text-[13px] font-normal text-nanhu-ink focus:border-nanhu-jade focus:outline-none focus:ring-2 focus:ring-nanhu-jade/15;
}
@media (max-width: 420px) {
  .zone-row { @apply gap-1.5 px-2; grid-template-columns: auto 4.25rem 1fr auto; }
  .scenario { @apply gap-1.5 px-2; }
  .badge { @apply px-2; }
}
@media (max-width: 360px) {
  .zone-row { grid-template-columns: 4.25rem 1fr auto; }
  .scenario { @apply flex-col items-start gap-1; }
}
</style>
