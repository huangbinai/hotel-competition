<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ArrowDownRight, ArrowUpRight, Battery, Clock3, LockKeyhole, MapPin, ShieldCheck, Zap } from 'lucide-vue-next'
import HotelBrand from '../components/HotelBrand.vue'

type Range = [number, number] | null
type Guard = { passive_running: boolean, alerts: number | null }
type Slot = {
  index: number, charge_pct: Range, current_ma: Range, plug_samples: number, charging_samples: number,
  current_samples: number, abnormal_observed: true | null, direction: 'charging' | 'discharging' | 'unknown'
}
type Snapshot = {
  source: 'hdu_readonly', phase: 'waiting' | 'collecting' | 'ended' | 'failed',
  updated_at: string | null, age_ms: number | null,
  report: {
    samples: number, capture_complete: boolean, slots?: Slot[], issues: string[], error?: string,
    tf?: Record<string, { valid: number, age_ms: Range }>, before?: Guard, after?: Guard,
    estop_observed?: true | null, alarm_or_reason_observed?: true | null,
    motion_authorized: false, field_accepted: false, estop_clear_confirmed: false
  }
}
const props = defineProps<{ token?: string | null, history?: Snapshot | null }>()
const snapshot = ref<Snapshot | null>(props.history ?? null)
const disconnected = ref(false)
const report = computed(() => snapshot.value?.report)
const phase = computed(() => disconnected.value ? 'disconnected' : snapshot.value?.phase ?? 'waiting')
const title = {
  waiting: '等待首帧', collecting: '采集中', ended: '采样已结束 · 历史记录',
  failed: '采样中断 · 仅供回看', disconnected: '连接中断 · 数据已过期'
}
const slotLabels = { charging: '充电', discharging: '放电', unknown: '方向待核' }
const guardStages = [['before', '采样前'], ['after', '采样后']] as const
const frames = ['base_link', 'pelvis_link']
const samples = computed(() => report.value?.samples ?? 0)
const updated = computed(() => snapshot.value?.updated_at?.slice(0, 19).replace('T', ' ') ?? '尚未收到选样')
const warnings = computed(() => {
  const errors: Record<string, string> = {
    before: '未确认被动运行或空告警列表，未开始采样。', kit: '机上只读包待核对。',
    transport: '未收到连续有效数据或连接已中断。', invalid: '回执校验未通过。',
    decoder: '协议解码未通过。', window: '未取得完整采样窗口。', environment: '采集环境待核实。'
  }
  const names: Record<string, string> = {
    low: '曾低于或等于 20%', incomplete: '电量读数不全', abnormal: '异常位置位',
    charging_unconfirmed: '充电状态与电流未能相互确认'
  }
  const issues: Record<string, string> = {
    'emergency.observed': '观察到急停触发', 'alarm_or_reason.observed': '出现报警位或原因码',
    'after.unconfirmed': '采样后未确认被动运行或空告警列表'
  }
  const lines = (report.value?.issues ?? []).map(code => {
    const [, index, reason] = code.split('.')
    return issues[code] ?? (names[reason] ? `下标 ${index} ${names[reason]}` : '存在待核查项')
  })
  if (report.value?.error) lines.unshift(errors[report.value.error] ?? '采样未完成。')
  return lines
})

function span(range: Range | undefined, unit = '') {
  if (!range) return '未知'
  return (range[0] === range[1] ? `${range[0]}` : `${range[0]} 至 ${range[1]}`) + unit
}
function guardText(guard?: Guard) {
  if (!guard) return '未取得'
  const mode = guard.passive_running ? 'PASSIVE / RUNNING' : '被动运行未确认'
  return `${mode} · 告警 ${guard.alerts ?? '未知'}`
}

let poll: number | undefined
let watchdog: number | undefined
let stopped = false
const controller = new AbortController()
function stop() {
  stopped = true
  controller.abort()
  window.clearTimeout(poll)
  window.clearTimeout(watchdog)
}
function disconnect() {
  disconnected.value = true
  stop()
}
async function refresh() {
  if (!props.token || stopped) return
  const started = performance.now()
  const timer = window.setTimeout(disconnect, 1200)
  try {
    const response = await fetch('/api/observation', {
      headers: { Authorization: `Bearer ${props.token}` }, cache: 'no-store',
      signal: controller.signal, redirect: 'error', credentials: 'omit'
    })
    if (!response.ok) throw new Error()
    const data: Snapshot = await response.json()
    if (stopped) return
    const sample = data.report.samples
    if (data.source !== 'hdu_readonly' || !Object.hasOwn(title, data.phase) ||
        data.report.motion_authorized !== false || data.report.field_accepted !== false ||
        data.report.estop_clear_confirmed !== false || !Number.isInteger(sample) ||
        sample < samples.value || sample > 20) throw new Error()
    if (data.phase === 'collecting') {
      if (!sample || data.age_ms == null || data.age_ms < 0 || !Number.isFinite(data.age_ms)) throw new Error()
      const remaining = 1500 - data.age_ms - (performance.now() - started)
      if (remaining <= 0) throw new Error()
      if (sample > samples.value) {
        window.clearTimeout(watchdog)
        watchdog = window.setTimeout(disconnect, remaining)
      }
    }
    snapshot.value = data
    if (data.phase === 'ended' || data.phase === 'failed') stop()
    else poll = window.setTimeout(refresh, 250)
  } catch {
    if (!stopped) disconnect()
  } finally {
    window.clearTimeout(timer)
  }
}
onMounted(() => { if (!props.history) void refresh() })
onBeforeUnmount(stop)
</script>

<template>
  <main class="observation tabular-nums" :data-phase="phase">
    <header>
      <HotelBrand compact subtitle="LANDISON · JIAXING NANHU" />
      <span class="lock"><LockKeyhole :size="14" /> 真机只读 · 禁止派单</span>
    </header>
    <section class="banner">
      <div>
        <p class="eyebrow">A3 ULTRA &nbsp; / &nbsp; 设备观测</p>
        <h1>{{ title[phase] }}</h1>
        <p class="line"><Clock3 :size="14" /> 最后接收（北京时间） {{ updated }}</p>
      </div>
      <div class="progress">
        <div class="pair"><span>双路选样</span><b>{{ samples }} / 20</b></div>
        <div class="ticks" aria-hidden="true"><i v-for="n in 20" :key="n" :class="{ filled: n <= samples }" /></div>
        <p>{{ report?.capture_complete ? '窗口完整' : '窗口未完成' }} · 未授权运动</p>
      </div>
    </section>
    <div v-if="warnings.length" class="warn" role="alert">{{ warnings.join('　·　') }}</div>
    <div class="section-title"><h2>双电池</h2><span>按设备数组下标排列，实体槽位待核实</span></div>
    <div class="columns">
      <section v-for="index in [0, 1]" :key="index" class="panel battery">
        <template v-for="slot in [report?.slots?.[index]]" :key="index">
          <div class="pair">
            <h3><Battery :size="20" /> 数组下标 {{ index }}</h3>
            <span class="direction" :class="slot?.direction">
              <ArrowUpRight v-if="slot?.direction === 'charging'" :size="16" />
              <ArrowDownRight v-else-if="slot?.direction === 'discharging'" :size="16" />
              {{ slotLabels[slot?.direction ?? 'unknown'] }}
            </span>
          </div>
          <div class="power" :class="{ low: (slot?.charge_pct?.[0] ?? 100) <= 20 }">
            <strong>{{ span(slot?.charge_pct, '%') }}</strong>
            <div class="gauge" aria-hidden="true"><i :style="{ width: `${slot?.charge_pct?.[0] ?? 0}%` }" /></div>
          </div>
          <div class="pair"><span>电流范围</span><b>{{ span(slot?.current_ma, ' mA') }}</b></div>
          <div class="pair"><span>非零电流读数</span><b>{{ slot ? `${slot.current_samples} / ${samples}` : '未知' }}</b></div>
          <div class="pair"><span>充电器已接</span><b>{{ slot ? `${slot.plug_samples} / ${samples}` : '未知' }}</b></div>
          <div class="pair"><span>充电状态与正电流一致</span><b>{{ slot ? `${slot.charging_samples} / ${samples}` : '未知' }}</b></div>
          <div class="pair"><span>电池异常位</span><b :class="{ low: slot?.abnormal_observed }">{{ slot?.abnormal_observed ? '观察到异常' : '正常未确认' }}</b></div>
        </template>
      </section>
    </div>
    <div class="columns details">
      <section class="panel">
        <h3><MapPin :size="18" /> 定位信号</h3>
        <div v-for="frame in frames" :key="frame" class="tf">
          <div class="pair"><code>map → {{ frame }}</code>
            <b>{{ report?.tf ? `${report.tf[frame].valid} / ${samples} 有效` : '未取得' }}</b>
          </div>
          <small>来源年龄 {{ span(report?.tf?.[frame]?.age_ms, ' ms') }}</small>
        </div>
        <p class="note">仅检查信号质量，场地地图和本体坐标系待确认。</p>
      </section>
      <section class="panel">
        <h3><ShieldCheck :size="18" /> 运控与安全</h3>
        <div v-for="[key, label] in guardStages" :key="key" class="pair"><span>{{ label }}</span><b>{{ guardText(report?.[key]) }}</b></div>
        <div class="pair"><span>急停</span><b class="caution">{{ report?.estop_observed ? '观察到触发' : '解除未确认' }}</b></div>
        <div class="pair"><span>报警位或原因码</span><b>{{ report?.alarm_or_reason_observed ? '观察到置位' : '正常未确认' }}</b></div>
      </section>
    </div>
    <footer><Zap :size="14" /> 单次观测仅反映窗口内读数。页面不提供运动、急停或回充控制。</footer>
  </main>
</template>

<style scoped>
.observation { max-width: 1040px; margin: auto; padding: 24px 32px; color: #183b39; font-size: 14px; }
header, .pair, .banner, .section-title, .power { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.lock, .direction, .line, h3, footer { display: flex; align-items: center; gap: 7px; }
.lock { font-size: 13px; font-weight: 600; color: #10675c; }
.banner { margin-top: 22px; background: linear-gradient(110deg, #103e3d, #0a6055); padding: 24px 30px; border-radius: 18px; color: white; }
.eyebrow { color: #e7d2a6; font-size: 11px; font-weight: 600; letter-spacing: .13em; }
h1 { font-size: 26px; line-height: 1.4; font-weight: 650; margin: 6px 0 10px; }
.progress { width: 220px; }
.line, .progress p { font-size: 12px; color: #c1ded6; }
.ticks { display: flex; gap: 3px; margin: 10px 0; }
.ticks i { flex: 1; height: 9px; background: #ffffff35; border-radius: 2px; }
.ticks .filled { background: #e8d29c; }
.section-title { margin: 22px 0 12px; flex-wrap: wrap; gap: 4px; }
.section-title span, .note, footer, small { font-size: 12px; color: #58706e; }
h2, h3 { font-weight: 650; font-size: 17px; }
h3 :deep(svg) { color: #0b7566; }
.columns { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.panel { border-radius: 16px; border: 1px solid #dce6e3; background: white; padding: 18px 22px; }
.pair { font-size: 13px; }
.panel .pair span:first-child { color: #536b68; }
.pair b { font-weight: 550; text-align: right; }
.panel .pair + .pair, .power + .pair, .details h3 + .pair { margin-top: 10px; }
.direction { font-size: 12px; font-weight: 600; color: #58696a; background: #eff3f3; border-radius: 20px; padding: 4px 10px; }
.charging { color: #066155; background: #ddf6ec; }
.discharging { color: #435e85; background: #e8eff8; }
.power { color: #07655b; border-bottom: 1px solid #e9eeec; padding: 10px 0 12px; gap: 22px; }
.power strong { font-size: 32px; font-weight: 600; letter-spacing: -.025em; }
.gauge { height: 10px; background: #e7efed; flex: 1; border-radius: 4px; overflow: hidden; }
.gauge i { background: currentColor; display: block; height: 100%; }
.details { margin-top: 16px; }
.details h3 { margin-bottom: 14px; }
.tf + .tf { margin-top: 8px; }
.note { margin-top: 10px; }
.caution { color: #966316; }
.low, .warn { color: #aa3626; }
.warn { margin-top: 12px; padding: 12px 18px; background: #fff0e9; border-radius: 10px; }
footer { margin-top: 16px; }
footer :deep(svg) { flex-shrink: 0; }
@media (max-width: 720px) {
  .observation { padding: 18px 14px; }
  .columns { grid-template-columns: 1fr; gap: 12px; }
  .banner { flex-direction: column; align-items: stretch; padding: 18px; margin-top: 16px; }
  .progress { width: auto; }
  .panel { padding: 16px; }
  .lock { font-size: 11px; gap: 4px; }
  h1 { font-size: 21px; }
  .section-title { flex-direction: column; align-items: flex-start; }
  .line, .pair, .section-title span { font-size: 12px; }
  .pair { flex-wrap: wrap; gap: 5px; }
  .power strong { font-size: 27px; }
  header :deep(.hotel-brand-en) { display: none; }
}
</style>
