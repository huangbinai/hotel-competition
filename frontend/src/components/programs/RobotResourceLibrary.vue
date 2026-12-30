<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { AlertTriangle, AudioLines, ChevronLeft, ChevronRight, Clapperboard, Hand, Music2, RefreshCw, Search, ShieldCheck, Smile } from 'lucide-vue-next'
import { api, formatApiError, type RobotLibrary, type RobotResource } from '@/services/api'
import { formatGestureName } from '@/data/hotelCatalog'

const emit = defineEmits<{ changed: [] }>()
const groups = [
  { label: '才艺舞蹈', icon: Music2, kinds: ['dance', 'skill'] },
  { label: '我的创作', icon: Clapperboard, kinds: ['offring_work'] },
  { label: '上肢动作', icon: Hand, kinds: ['action', 'motion'] },
  { label: '表情动画', icon: Smile, kinds: ['emoticon'] },
  { label: '音频素材', icon: AudioLines, kinds: ['audio'] }
]
const kinds = { dance: '运控舞蹈', skill: '才艺技能包', offring_work: '创作作品', action: '运控动作', motion: '普通动作', emoticon: '表情', audio: '音频' }
const sources = { default: '设备预置', firmware: '固件目录', native: '运控目录', custom: '用户自定义', linkcraft: '灵创', linksoul: '灵心', unknown: '来源待确认' }
const states = { mapped: '已登记', approved: '已核验', pending: '待核验', listed: '仅查阅' }
const channels: Record<string, string> = { motions: '动作', emoticons: '表情', audios: '音频', walkers: '行走', actions: '行为' }
const library = ref<RobotLibrary>()
const busy = ref(false)
const error = ref('')
const group = ref(0)
const keyword = ref('')
const origin = ref('')
const status = ref('')
const page = ref(1)
const changedOnly = ref(false)
const selected = ref<RobotResource>()
const compatible = ref(false)
const tested = ref(false)
const pageSize = 12
const items = computed(() => library.value?.items || [])
const byGroup = computed(() => groups.map(g => items.value.filter(r => g.kinds.includes(r.kind))))
const filtered = computed(() => byGroup.value[group.value].filter(r =>
  (!changedOnly.value || !!r.change) &&
  (!origin.value || origin.value === r.source) && (!status.value || status.value === r.status) &&
  [r.name, r.resource_id ?? '', kinds[r.kind], sources[r.source], ...r.aliases.map(formatGestureName)]
    .join(' ').toLowerCase().includes(keyword.value.trim().toLowerCase())))
const pages = computed(() => Math.max(1, Math.ceil(filtered.value.length / pageSize)))
const visible = computed(() => filtered.value.slice((page.value - 1) * pageSize, page.value * pageSize))
const lastSync = computed(() => library.value?.synced_at && new Date(library.value.synced_at).toLocaleString('zh-CN', {
  timeZone: 'Asia/Shanghai', hour12: false, month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit'
}))
function detail(row: RobotResource) {
  if (row.aliases.length) return row.aliases.map(formatGestureName).join('、')
  if (row.kind === 'offring_work') {
    if (row.package) {
      const p = row.package
      if (p.check !== 'verified') return ({
        missing: '未找到完整作品包', mismatch: '版本或分轨与目录不符，请重新同步',
        invalid: '作品包描述或文件无效', unsupported: '暂不支持此作品的轨道结构',
        reader_unavailable: '桥接缺少作品描述读取依赖'
      })[p.check]
      const parts = [`${p.dof} 自由度 · 动作 ${Number(p.motion_ms) / 1000} 秒 · 音频 ${Number(p.audio_ms) / 1000} 秒`]
      if (p.audio_start_ms) parts.push(`音频从 ${p.audio_start_ms / 1000} 秒起`)
      if (!row.interruptible) parts.push('设备未允许中断')
      if (!p.feedback) parts.push('未接通会话回执')
      if (!p.player && !library.value?.mock) parts.push('播放接口未启用')
      if (row.seconds && row.seconds > 65) parts.push('超出当前时长限制')
      if (row.status === 'approved') parts.push(row.simulation ? '仅限模拟编排' : '可单独编排')
      return parts.join(' · ')
    }
    const tracks = Object.entries(row.tracks || {}).map(([k, n]) => `${k === 'motions' && row.whole_body ? '全身舞蹈' : channels[k]} × ${n}`)
    return [tracks.join(' · ') || '接口未列出分轨', !row.interruptible && '未声明可中断'].filter(Boolean).join(' · ')
  }
  if (row.kind === 'skill') return '技能包播放与停止回执待验证'
  if (row.kind === 'motion') return '普通动作文件与播放方式待核对'
  if (row.kind === 'emoticon') return '设备表情，独立于酒店头屏'
  if (row.kind === 'audio') return '仅同步素材信息'
  if (row.status === 'approved') return '可在节目编排中选择'
  return row.status === 'pending' ? '需核对兼容性和现场试演记录' : '名称、时长或播放接口未通过检查'
}
function resetFilters() {
  keyword.value = origin.value = status.value = ''
  changedOnly.value = false
  page.value = 1
}
watch(group, resetFilters)
watch([keyword, origin, status, changedOnly, group, page], () => { selected.value = undefined })
watch([keyword, origin, status, changedOnly], () => { page.value = 1 })
function select(row: RobotResource) {
  selected.value = row
  compatible.value = tested.value = false
}
async function refresh(sync = false) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  selected.value = undefined
  try {
    library.value = await (sync ? api.syncRobotLibrary() : api.getRobotLibrary())
    if (sync) emit('changed')
    page.value = Math.min(page.value, pages.value)
  } catch (e) {
    error.value = formatApiError(e)
  } finally { busy.value = false }
}
async function review() {
  const row = selected.value
  if (!row || busy.value || !library.value?.current) return
  busy.value = true
  error.value = ''
  try {
    library.value = await api.reviewRobotResource({
      revision: library.value.revision, key: row.key, approve: row.status !== 'approved',
      compatible: compatible.value, supervised_test: tested.value
    })
    page.value = Math.min(page.value, pages.value)
    selected.value = undefined
    emit('changed')
  } catch (e) {
    error.value = formatApiError(e)
    selected.value = undefined
  } finally { busy.value = false }
}
onMounted(() => refresh())
</script>

<template>
  <section class="nanhu-card min-w-0 space-y-4 p-4 sm:p-5" aria-label="机器人资源库" :aria-busy="busy">
    <header class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <div class="flex flex-wrap items-center gap-2">
          <h2 class="text-base font-semibold text-nanhu-jade-deep">机器人资源库</h2>
          <span v-if="library?.mock" class="rounded bg-amber-50 px-2 py-1 text-xs text-amber-900">模拟环境</span>
          <span v-if="lastSync" class="text-xs text-nanhu-ink-muted">{{ library?.current ? '上次同步' : '历史快照' }} · {{ lastSync }}（北京时间）</span>
        </div>
        <p class="mt-1 text-xs leading-5 text-nanhu-ink-muted">读取本机目录，不下发作品、不播放。灵创作品需先在平台合成并下发到这台机器人。</p>
      </div>
      <button type="button" class="p2-btn primary" :disabled="busy" @click="refresh(true)">
        <RefreshCw :class="{ 'animate-spin': busy }" />{{ busy ? '读取中…' : '一键同步机器人资源' }}
      </button>
    </header>
    <div v-if="error || library?.error || (lastSync && !library?.current)" role="alert" class="flex flex-wrap items-center gap-2 rounded-lg bg-amber-50 p-3 text-xs text-amber-900">
      <AlertTriangle class="h-4 w-4" />{{ error || library?.error || '重启后请重新同步，新增动作须重新核验。' }}
      <button type="button" class="font-semibold underline" :disabled="busy" @click="refresh()">刷新本地目录</button>
    </div>
    <div v-if="library?.missing.length" class="rounded-lg bg-nanhu-cinnabar-wash px-3 py-2 text-xs leading-5 text-nanhu-cinnabar">
      设备缺少已登记资源，已从编排选项中移除 · {{ library.missing.map(formatGestureName).join('、') }}
    </div>
    <div v-if="lastSync" role="status" class="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-nanhu-ink-muted">
      <b class="text-nanhu-jade">{{ items.length }} 条目录记录</b>
      <span>新增 {{ library?.added }} · 变更 {{ library?.changed }} · 移除 {{ library?.removed }}</span>
      <span>同一舞蹈可能同时出现在运控和才艺目录</span>
    </div>
    <div class="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5" aria-label="资源分类">
      <button v-for="(section, index) in groups" :key="section.label" type="button" :aria-pressed="group === index"
        class="flex min-w-0 items-center gap-2 rounded-xl border px-3 py-3 text-left text-sm transition"
        :class="group === index ? 'border-nanhu-jade bg-nanhu-jade text-white' : 'border-nanhu-border text-nanhu-jade hover:bg-nanhu-mist'"
        @click="group = index">
        <component :is="section.icon" class="h-4 w-4 shrink-0" />
        <span class="font-medium">{{ section.label }}</span>
        <span class="ml-auto font-semibold tabular-nums">{{ lastSync ? byGroup[index].length : '—' }}</span>
      </button>
    </div>
    <p v-if="!lastSync" class="rounded-xl bg-nanhu-mist/60 px-4 py-10 text-center text-sm text-nanhu-ink-muted">
      {{ busy ? '正在读取本地目录…' : '还没有完整的同步记录。连接机器人后，点右上方同步按钮获取资源清单。' }}
    </p>
    <template v-else>
      <div class="flex flex-wrap items-center gap-2 text-xs">
        <label class="flex min-w-0 flex-1 items-center gap-2 rounded-lg border border-nanhu-border bg-white px-3 py-2 focus-within:border-nanhu-jade">
          <Search class="h-4 w-4 shrink-0 text-nanhu-ink-muted" />
          <input v-model="keyword" type="search" aria-label="搜索资源" class="min-w-0 flex-1 outline-none" placeholder="搜索名称或编号" />
        </label>
        <select v-model="origin" aria-label="资源来源" class="rounded-lg border border-nanhu-border bg-white px-2 py-2">
          <option value="">全部来源</option>
          <option v-for="s in [...new Set(byGroup[group].map(r => r.source))]" :key="s" :value="s">{{ sources[s] }}</option>
        </select>
        <select v-model="status" aria-label="接入状态" class="rounded-lg border border-nanhu-border bg-white px-2 py-2">
          <option value="">全部状态</option>
          <option v-for="(label, k) in states" :key="k" :value="k">{{ label }}</option>
        </select>
        <label class="flex items-center gap-1.5 text-nanhu-ink-muted">
          <input v-model="changedOnly" type="checkbox" aria-label="仅看本次新增和更新" class="accent-nanhu-jade" />仅看本次新增和更新
        </label>
      </div>
      <p v-if="group === 1" class="rounded-lg bg-nanhu-mist/60 px-3 py-2 text-xs leading-5 text-nanhu-jade">
        对应 AimMaster 的「技能 → 我的创作」。灵创作品按整包核对动作和音频。未允许中断、缺少会话回执或包不完整时，真机禁止编排。
        <span v-if="library?.mock">模拟编排只演练时间和流程，不播放素材、不控制机器人。</span>
      </p>
      <div class="divide-y divide-nanhu-border overflow-hidden rounded-xl border border-nanhu-border text-xs">
        <div class="resource-line hidden bg-nanhu-mist/60 font-medium text-nanhu-ink-muted md:grid">
          <span>资源名称 / 类型</span><span>来源</span><span>时长</span><span>接入说明</span><span>状态</span>
        </div>
        <div v-for="r in visible" :key="r.key">
          <div class="resource-line grid grid-cols-2 items-center leading-5">
            <div class="min-w-0 break-words">
              <strong class="text-sm font-semibold text-nanhu-ink">{{ r.name }}</strong>
              <span v-if="r.change" class="ml-1.5 font-medium text-nanhu-jade">{{ r.change === 'added' ? '新增' : '已更新' }}</span>
              <div class="text-nanhu-ink-muted">{{ kinds[r.kind] }}<span v-if="r.resource_id"> · #{{ r.resource_id }}</span></div>
            </div>
            <span class="justify-self-end md:justify-self-start" :class="r.source === 'linkcraft' ? 'font-semibold text-nanhu-jade' : ''">{{ sources[r.source] }}</span>
            <span class="tabular-nums">{{ r.seconds == null ? '时长未知' : `${+r.seconds.toFixed(3)} 秒` }}</span>
            <span class="col-span-2 break-words text-nanhu-ink-muted md:col-span-1">{{ detail(r) }}</span>
            <div class="col-start-2 row-start-2 justify-self-end md:col-auto md:row-auto md:justify-self-start">
              <button v-if="['approved','pending'].includes(r.status) || (library?.mock && r.simulation)" type="button" class="inline-flex items-center gap-1 rounded-lg border border-nanhu-border px-2 py-1 font-semibold text-nanhu-jade disabled:opacity-50"
                :disabled="busy || !library?.current || !!error" :aria-label="`${r.name} · ${r.status === 'approved' ? '管理核验' : r.simulation ? '模拟编排' : '核验资源'}`" @click="select(r)">
                <ShieldCheck class="h-3.5 w-3.5" />{{ r.simulation ? (r.status === 'approved' ? '已选模拟' : '模拟编排') : states[r.status] }}
              </button>
              <span v-else :class="r.status === 'mapped' ? 'font-semibold text-nanhu-jade' : 'text-nanhu-ink-muted'">{{ states[r.status] }}</span>
            </div>
          </div>
          <div v-if="selected?.key === r.key" class="space-y-2 bg-nanhu-mist/60 p-4 leading-5">
            <strong class="text-sm text-nanhu-jade">{{ r.name }} · {{ r.status === 'approved' ? '撤销核验' : r.simulation ? '模拟编排' : '编排准入核验' }}</strong>
            <p v-if="r.status === 'approved'">撤销后，现有节目无法再使用此动作。静态版仍可用。</p>
            <label v-else-if="r.simulation && library?.mock" class="flex items-start gap-2">
              <input v-model="compatible" aria-label="仅加入模拟编排" class="mt-1" type="checkbox" />仅加入模拟节目的「迎宾舞蹈」选项，不作为真机试演或中止记录
            </label>
            <template v-else>
              <p>{{ library?.mock ? '仅模拟核验流程，不会批准真机资源。' : '仅登记已经完成的现场验证。未试演请取消。每次开演仍须单独确认现场监护。' }}</p>
              <label class="flex items-start gap-2"><input v-model="compatible" aria-label="已核对机型与动作范围" class="mt-1" type="checkbox" />已核对 A3 Ultra 机型、名称、时长及动作范围</label>
              <label class="flex items-start gap-2"><input v-model="tested" aria-label="已监护试演并验证中止" class="mt-1" type="checkbox" />已在现场监护、可硬件急停且净空至少 2 米的条件下验证试演和中止</label>
            </template>
            <div class="flex flex-wrap gap-2">
              <button type="button" class="p2-btn primary" :disabled="busy || (r.status !== 'approved' && (!compatible || (!r.simulation && !tested)))" @click="review()">
                {{ r.status === 'approved' ? '确认撤销' : r.simulation ? '加入模拟编排' : '允许加入编排' }}
              </button>
              <button type="button" class="p2-btn" :disabled="busy" @click="selected = undefined">取消</button>
            </div>
          </div>
        </div>
        <div v-if="!visible.length" class="p-8 text-center text-nanhu-ink-muted">
          {{ byGroup[group].length ? '没有匹配的资源' : '本次同步未发现此类资源' }}
          <button v-if="byGroup[group].length" class="ml-2 font-semibold text-nanhu-jade underline" @click="resetFilters()">清除筛选</button>
        </div>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-nanhu-ink-muted">
        <span>共 {{ filtered.length }} 条 · {{ library?.mock && group === 1 ? '模拟选择不会同步到真机' : '仅查阅的资源不会加入编排' }}</span>
        <div v-if="pages > 1" class="flex items-center gap-3">
          <button class="p2-btn" :disabled="page <= 1" aria-label="上一页" @click="page--"><ChevronLeft /></button>
          <span>{{ page }} / {{ pages }}</span>
          <button class="p2-btn" :disabled="page >= pages" aria-label="下一页" @click="page++"><ChevronRight /></button>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.resource-line { gap: .375rem .75rem; padding: .75rem 1rem; }
@media (min-width: 768px) {
  .resource-line { grid-template-columns: minmax(0, 1.25fr) 6rem 5rem minmax(0, 1.6fr) 5.5rem; }
}
</style>
