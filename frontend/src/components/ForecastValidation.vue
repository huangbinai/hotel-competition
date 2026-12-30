<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChartNoAxesCombined, ChevronDown, FlaskConical } from 'lucide-vue-next'
import { api, formatApiError, type ConsumableForecast, type ForecastValidation } from '@/services/api'
import SupplyChart, { type SupplyLine } from './SupplyChart.vue'

const props = defineProps<{
  row: ConsumableForecast; revision: string; today: string; allowExample: boolean; simulation?: boolean; initialDays?: number
  hasDailySimulation?: boolean
}>()
const days = ref(props.simulation ? (props.initialDays ?? 30) : 30)
const example = ref(false)
const details = ref(false)
const retry = ref(0)
const report = ref<ForecastValidation>()
const error = ref('')
const reasons = {
  ready: '计入对比', warming: '校准采样中', disabled: '校准停用', unrecorded: '无常规领用',
  no_snapshot: '无前日预测', unsealed: '尚未结算', excluded: '样本已排除'
}
watch(() => props.allowExample, allowed => { if (!allowed) example.value = false })
watch([() => props.row.item, () => props.revision, () => props.today, () => props.row.revision, days, example, retry],
  async ([item, revision], _, cleanup) => {
    let current = true
    cleanup(() => { current = false })
    report.value = undefined
    details.value = false
    error.value = ''
    try {
      const data = props.simulation ? await api.getSimulationValidation(item, days.value, revision) :
        await api.getForecastValidation(item, days.value, example.value, revision)
      if (!current) return
      if (data.source_revision !== revision || data.item !== item || data.example !== example.value ||
          data.days !== days.value || !!data.simulation !== !!props.simulation) {
        throw new Error('账本或统计范围已更新，请刷新后再试')
      }
      report.value = data
    } catch (err) { if (current) error.value = formatApiError(err) }
  }, { immediate: true })

const baselineOnly = computed(() => !!report.value?.all_baseline?.days && !report.value.matched_days)
const lines = computed<SupplyLine[]>(() => {
  const data = report.value?.daily ?? []
  const values = (key: 'baseline' | 'calibrated' | 'issued') => data.map(r =>
    r.status === 'ready' || (baselineOnly.value && ['warming', 'disabled'].includes(r.status)) ? r[key] : null)
  return [
    { name: '原始定额', color: '#a57527', style: 'dashed' as const, values: values('baseline') },
    ...(baselineOnly.value ? [] : [{ name: 'EWMA 校准', color: '#3267bb', style: 'dotted' as const, values: values('calibrated') }]),
    { name: example.value || props.simulation ? '模拟领用' : '实际领用', color: '#0a7868', values: values('issued') }
  ]
})
const delta = computed(() => {
  const a = report.value?.baseline.wape, b = report.value?.calibrated.wape
  if (a == null || b == null) return ''
  const change = Number((a - b).toFixed(2))
  return change === 0 ? '两者误差持平' : `校准后误差${change > 0 ? '降低' : '增加'} ${Math.abs(change)} 个百分点`
})
const pct = (v: number | null) => v == null ? '—' : `${v.toFixed(2)}%`
const comparable = computed(() => !!props.row.manual_base?.some(n => n > 0))
</script>

<template>
  <section class="validation" aria-label="预测效果验证" data-testid="forecast-validation">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex flex-wrap items-center gap-2.5">
        <div v-if="allowExample" class="supply-switch" role="group" aria-label="验证数据来源">
          <button :aria-pressed="!example" @click="example = false">{{ hasDailySimulation ? '领用记录' : '当前账本' }}</button>
          <button data-testid="example-replay" :aria-pressed="example" @click="example = true"><FlaskConical />{{ hasDailySimulation ? '固定示例' : '模拟回测' }}</button>
        </div>
        <span v-if="example" class="text-xs font-medium text-amber-800">合成数据 · 仅供演示，不写入账本</span>
        <span v-else-if="simulation" class="text-xs text-nanhu-ink-muted">前一日预测与次日模拟领用对比，库存触底的样本不计入</span>
        <span v-else class="text-xs text-nanhu-ink-muted">前一日预测与次日常规领用对比</span>
      </div>
      <div class="supply-switch" role="group" aria-label="验证周期">
        <button v-for="n in (simulation ? [7, 14, 30, 90] : [7, 14, 30])" :key="n" :aria-pressed="days === n" @click="days = n">近 {{ n }} 天</button>
      </div>
    </div>
    <div v-if="error" role="alert" class="chart-empty text-nanhu-cinnabar">{{ error }}<button class="action" @click="retry++">重试</button></div>
    <div v-else-if="!report" role="status" class="chart-empty">正在核对预测与领用记录…</div>
    <template v-else>
      <div class="supply-split">
        <SupplyChart v-if="report.matched_days || baselineOnly" :lines="lines" :labels="report.daily.map(r => r.day.slice(5).replace('-', '/'))"
          :unit="row.unit" :description="`${row.label_zh}近 ${days} 天，${baselineOnly ? `仅定额可评 ${report.all_baseline.days} 天` : `${report.matched_days} 天可比。${delta}`}。逐日数值可在对账明细查看。`" />
        <div v-else class="validation-empty" data-testid="validation-empty">
          <ChartNoAxesCombined class="h-7 w-7 text-nanhu-jade" />
          <strong>{{ example && !report.daily.length ? '此耗材没有常规领用定额' : '暂无可比的完整营业日' }}</strong>
          <p v-if="example">此项没有续住或预抵定额，无法模拟常规领用校准。</p>
          <p v-else-if="simulation">本期没有可比较的常规领用。翻房扣减单独记录，可在「库存回顾」查看。</p>
          <p v-else-if="!row.ewma_enabled">当前已停用校准。可在库存参数中开启，已保存的历史预测仍然保留。</p>
          <p v-else-if="!comparable">当前预测期内无续住或预抵定额。翻房自动扣减不参与校准。</p>
          <p v-else>请按日登记常规领用。累计 {{ row.ewma_min_days ?? 3 }} 个有效日后，系统会保存次日校准预测，待次日结算后计入对比。</p>
          <button v-if="allowExample && !example" class="action" @click="example = true"><FlaskConical />查看模拟回测</button>
        </div>
        <aside class="supply-aside">
          <div class="flex items-center justify-between gap-2">
            <h3 class="font-semibold">加权绝对百分比误差</h3><span class="text-xs text-nanhu-ink-muted">WAPE · 越低越好</span>
          </div>
          <template v-if="baselineOnly">
            <div class="validation-pair"><div>仅原始定额<strong>{{ pct(report.all_baseline.wape) }}</strong></div></div>
            <p class="text-xs leading-5 text-nanhu-ink-muted">尚无校准预测可对比，当前只评估定额与实际领用的偏差。</p>
            <div class="supply-kv"><span>有效天数</span><b>{{ report.all_baseline.days }} / {{ days }} 天</b></div>
            <div class="supply-kv"><span>日均绝对误差</span><b>{{ report.all_baseline.mae }} {{ row.unit }}</b></div>
          </template>
          <template v-else>
          <div class="validation-pair">
            <div>原始定额<strong>{{ pct(report.baseline.wape) }}</strong></div>
            <div>EWMA 校准<strong>{{ pct(report.calibrated.wape) }}</strong></div>
          </div>
          <p v-if="delta" class="font-medium" :class="(report.baseline.wape ?? 0) < (report.calibrated.wape ?? 0) ? 'text-amber-800' : 'text-nanhu-jade'">{{ delta }}</p>
          <div class="supply-kv"><span>可比天数</span><b>{{ report.matched_days }} / {{ days }} 天</b></div>
          <div class="supply-kv"><span>日均绝对误差</span><b>{{ report.baseline.mae ?? '—' }} → {{ report.calibrated.mae ?? '—' }} {{ row.unit }}</b></div>
          </template>
          <div class="text-xs text-nanhu-ink-muted">{{ report.start }} 至 {{ report.end }}</div>
        </aside>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-nanhu-ink-muted">
        <p>仅统计同日可比样本，剔除翻房、补发和人工修正。WAPE 为绝对偏差总量除以领用总量。</p>
        <button v-if="report.daily.length" :aria-expanded="details" class="supply-text-link" @click="details = !details">
          对账明细<ChevronDown class="h-3.5 w-3.5" :class="{ 'rotate-180': details }" />
        </button>
      </div>
      <div v-if="details" class="supply-day-table" data-testid="validation-detail">
        <table class="w-full text-right text-xs">
          <thead><tr><th class="text-left">日期</th><th>定额</th><th>校准</th><th>{{ example || simulation ? '模拟领用' : '实领' }}</th><th>状态</th></tr></thead>
          <tbody><tr v-for="r in [...report.daily].reverse()" :key="r.day">
            <td class="text-left">{{ r.day.slice(5) }}</td><td>{{ r.baseline ?? '—' }}</td><td>{{ r.calibrated ?? '—' }}</td>
            <td>{{ r.issued ?? '—' }}</td><td>{{ reasons[r.status] }}</td>
          </tr></tbody>
        </table>
      </div>
    </template>
  </section>
</template>

<style scoped>
.validation { display:grid; gap:16px; min-width:0; grid-template-columns:minmax(0,1fr); }
.validation-empty { min-height:205px; display:flex; flex-direction:column; justify-content:center; align-items:center;
  gap:9px; padding:14px; background:#f9fbfa; border-radius:10px; text-align:center; }
.validation-empty strong { font-size:15px; }
.validation-empty p { font-size:12px; line-height:1.7; max-width:410px; color:#596e6d; }
.validation-pair { display:grid; grid-template-columns:1fr 1fr; gap:15px; font-size:12px; color:#536b69; }
.validation-pair strong { display:block; font-size:clamp(18px, 2vw, 24px); color:#163937; margin-top:2px; }
</style>
