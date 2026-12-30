<script setup lang="ts">
import { computed } from 'vue'
import { Link2, LockKeyhole, Plus, ShieldCheck, Trash2 } from 'lucide-vue-next'
import { LANG_LABELS } from '@/data/hotelCatalog'
import type { CatalogItem, HeadScreenAsset, ProgramItem, TrackTrigger } from '@/services/api'
import { stepMeta } from './steps'
import { motionSource } from './robotMotion'
import {
  addTrack, changeTrigger, hasTrack, minScreenLength, removeTrack, screenLength, trackStart,
  tracks, triggerChoices, triggerFor, type Track
} from './tracks'

const props = defineProps<{
  number: string; step: ProgramItem; group?: ProgramItem; estimate: ProgramItem; track: Track
  gestures: CatalogItem[]; dances: CatalogItem[]; screens: HeadScreenAsset[]
}>()
const emit = defineEmits<{ patch: [value: Partial<ProgramItem>, typingKey?: string]; track: [key: Track]; remove: [] }>()
const scene = computed(() => props.step.type === 'scene')
const work = computed(() => props.step.gesture_id?.startsWith('sync_work_'))
const photo = computed(() => props.step.type === 'countdown_photo')
const ordinary = computed(() => !photo.value && props.step.type !== 'wait')
const active = computed(() => tracks.find(t => t.key === props.track)!)
const trigger = computed(() => triggerFor(props.step, props.track))
const linked = computed(() => trigger.value !== 'time')
const followers = computed(() => tracks.filter(t => triggerFor(props.step, t.key).startsWith(`${props.track}_`)).map(t => t.name))
const timed = computed(() => props.step.screen_end === 'timed')
const length = computed(() => props.track === 'speech' ? props.estimate.speech_sec : props.estimate.motion_sec)
const missing = computed(() => ordinary.value && !hasTrack(props.step, props.track))
const canRemove = computed(() => scene.value && (!missing.value || !!followers.value.length || linked.value) &&
  tracks.some(t => t.key !== props.track && hasTrack(props.step, t.key)))
const screens = computed(() => props.screens.filter(item => item.group !== '安全警示'))
const expressions = computed(() => screens.value.filter(item => item.asset_id.startsWith('hotel_expr_')))
const danceOptions = computed(() => props.dances.filter(item => !item.package ||
  (props.step.type === 'dance' && !props.group?.layers)))
const text = (event: Event) => (event.target as HTMLInputElement).value
function changeRole(role: string) {
  emit('patch', { wait_role: role as ProgramItem['wait_role'], ...(role === 'safety' ? { wait_mode: 'required' as const } : {}) })
}
function input(key: string, event: Event, numeric = false) {
  const value = text(event)
  emit('patch', { [key]: numeric && value !== '' ? Number(value) : value }, key)
}
function screenChange(key: 'expression_id' | 'asset_id', event: Event) {
  const value = text(event)
  const patch: Partial<ProgramItem> = { [key]: value }
  if (!scene.value && key === 'expression_id') patch.asset_id = `hotel_expr_${value}`
  const updated = { ...props.step, ...patch }
  if (!hasTrack(updated, 'screen') && canRemove.value) return emit('patch', removeTrack(props.estimate, 'screen'))
  if (timed.value && Number(updated.duration_sec) < minScreenLength(updated)) patch.duration_sec = minScreenLength(updated)
  emit('patch', patch)
}
function setScreenEnd(event: Event) {
  const duration = text(event) === 'timed' ? Math.min(600, Math.max(minScreenLength(props.step),
    +screenLength(props.estimate).toFixed(1))) : props.step.duration_sec
  emit('patch', { screen_end: text(event) === 'timed' ? 'timed' : undefined, duration_sec: duration })
}
</script>

<template>
  <section class="space-y-2" aria-label="环节属性">
    <div class="flex items-center gap-1.5">
      <span class="text-xs font-semibold tabular-nums text-nanhu-ink-muted">{{ number }}</span>
      <input v-if="step.type !== 'wait'" class="min-w-0 flex-1 rounded-md border border-transparent bg-transparent text-sm font-semibold text-nanhu-ink hover:border-nanhu-border"
        aria-label="环节名称" :value="step.label" :placeholder="stepMeta(step.type).name" maxlength="64" @input="input('label', $event)" />
      <span class="shrink-0 rounded-md border px-2 py-0.5 text-xs" :class="stepMeta(step.type).badge">{{ stepMeta(step.type).name }}</span>
    </div>
    <textarea v-if="step.type === 'wait'" class="w-full rounded-lg border border-nanhu-border p-2 text-sm font-semibold"
      aria-label="环节名称" rows="2" :value="step.label" maxlength="64" @input="input('label', $event)" />
    <label v-if="scene || step.type === 'speech'" class="flex items-center gap-2 text-xs text-nanhu-ink-muted">
      <input type="checkbox" class="accent-nanhu-jade" :checked="step.handoff_role === 'host'"
        @change="emit('patch', { handoff_role: ($event.target as HTMLInputElement).checked ? 'host' : undefined })" />
      本环节开始时交还司仪（只提示，不暂停）
    </label>
    <div v-if="ordinary" class="flex gap-1 rounded-lg bg-nanhu-paper p-1" aria-label="编辑轨道">
      <button v-for="t in tracks" :key="t.key" type="button" :data-track="t.key" :aria-pressed="track === t.key" :aria-label="`编辑${t.name}轨`"
        :disabled="work && t.key !== 'motion'"
        class="flex flex-1 items-center justify-center gap-1 rounded-md py-1.5 text-xs font-semibold disabled:opacity-40"
        :class="track !== t.key && 'text-nanhu-ink-muted hover:bg-white/70'" @click="emit('track', t.key)">
        <component :is="t.icon" class="h-3.5 w-3.5" />{{ t.name }}<Plus v-if="!hasTrack(group ?? step,t.key)" class="h-3 w-3" />
      </button>
    </div>
    <div v-if="step.type === 'wait'" class="space-y-2 rounded-lg bg-nanhu-gold-wash/50 p-3 text-xs leading-5 text-nanhu-gold-dark">
      <label class="p2-field">配合人员
        <select :value="step.wait_role || 'stage'" @change="changeRole(text($event))">
          <option value="stage">现场人员</option><option value="host">司仪</option>
          <option value="photo">摄影师</option><option value="safety">监护员</option>
        </select>
      </label>
      <label class="p2-field">等待方式
        <select :value="step.wait_mode || 'required'" :disabled="step.wait_role === 'safety'"
          @change="emit('patch', { wait_mode: text($event) === 'optional' ? 'optional' : 'required' })">
          <option value="required">必需确认 · 不可跳过</option><option value="optional">普通等待 · 可跳过</option>
        </select>
      </label>
      <p>写明现场要核对的事项。{{ step.wait_mode === 'optional' ? '导演可以跳过本步。' : '导演确认后才能继续。' }}10 分钟未操作将结束本场。</p>
    </div>
    <div v-if="missing && !scene && !work" class="rounded-lg bg-nanhu-paper p-3 text-xs leading-5 text-nanhu-ink-muted">
      <p>本环节还没有{{ active.name }}片段。添加后可单独调整开始时间。</p>
      <button class="p2-btn mt-2" @click="emit('patch', addTrack(step, track))"><Plus />添加{{ active.name }}片段</button>
    </div>
    <div v-if="ordinary && !missing" class="track-timing">
      <label class="p2-field">触发方式
        <select :aria-label="`${active.name}触发方式`" :value="trigger" :disabled="!scene"
          @change="emit('patch', changeTrigger(estimate, track, text($event) as TrackTrigger))">
          <option v-for="o in triggerChoices(step, track)" :key="o.value" :value="o.value" :disabled="!!o.reason">
            {{ o.label }}{{ o.reason ? `（${o.reason}）` : '' }}
          </option>
        </select>
      </label>
      <label class="p2-field">{{ linked ? '延迟（秒）' : '起点（秒）' }}
        <input type="number" min="0" max="600" step="0.1" :aria-label="`${active.name}${linked ? '延迟' : '起点'}（秒）`"
          :value="step[active.delay] ?? 0" @input="input(active.delay, $event, true)" />
      </label>
      <template v-if="track === 'screen'">
        <label class="p2-field">画面结束
          <select :value="step.screen_end || 'cue'" aria-label="画面结束方式" @change="setScreenEnd">
            <option value="cue">自动延续</option><option value="timed">定时结束</option>
          </select>
        </label>
        <label class="p2-field">{{ timed ? '显示时长（秒）' : '最短停留（秒）' }}
          <input type="number" :min="timed ? minScreenLength(step) : 0" max="600" step="0.1" aria-label="表情轨时长（秒）"
            :value="step.duration_sec ?? 2" @input="input('duration_sec', $event, true)" />
        </label>
      </template>
    </div>
    <template v-if="photo || (ordinary && track === 'speech' && (!missing || scene))">
      <label class="p2-field">{{ photo ? '合影语音引导语' : (scene ? '主持词（可选）' : '主持词') }}
        <textarea :value="photo ? step.prompt_text : step.text" rows="3" :maxlength="photo ? 200 : 500"
          :placeholder="photo ? '留空则直接报数' : '使用宾客称谓，不填写个人信息'"
          @input="input(photo ? 'prompt_text' : 'text', $event)" />
      </label>
      <label class="p2-field">播报语种
        <select :value="step.lang || 'zh'" @change="emit('patch', { lang: text($event) })">
          <option v-for="(name, lang) in LANG_LABELS" :key="lang" :value="lang">{{ name }}</option>
        </select>
      </label>
    </template>
    <div v-if="track === 'screen' && (step.type === 'head_screen' || step.type === 'expression' || scene)"
      class="grid gap-2" :class="{ 'grid-cols-2': scene }">
      <label v-if="step.type === 'head_screen' || scene" class="p2-field">曲面头屏画面
        <select :value="step.asset_id || ''" @change="screenChange('asset_id', $event)">
          <option v-if="scene" value="">不切换画面</option>
          <option v-for="item in screens" :key="item.asset_id" :value="item.asset_id">{{ item.label_zh }}</option>
        </select>
      </label>
      <label v-if="step.type === 'expression' || scene" class="p2-field">面部表情
        <select aria-label="面部表情" :value="step.expression_id || ''" @change="screenChange('expression_id', $event)">
          <option v-if="scene" value="">不切换表情</option>
          <option v-for="item in expressions" :key="item.asset_id" :value="item.asset_id.slice(11)">{{ item.label_zh }}</option>
        </select>
      </label>
    </div>
    <label v-if="track === 'screen' && scene && step.expression_id && step.asset_id" class="p2-field">头屏显示几秒后切换表情
      <input type="number" min="0.5" :max="timed ? Math.min(60, (step.duration_sec || 0) - 1) : 60" step="0.1" :value="step.expression_delay_sec ?? 1.5"
        @input="input('expression_delay_sec', $event, true)" />
    </label>
    <label v-if="photo" class="p2-field">倒计时（秒）
      <input type="number" min="1" max="10" step="1" :value="step.countdown_sec" @input="input('countdown_sec', $event, true)" />
    </label>
    <label v-if="photo || (track === 'motion' && (scene || step.type === 'gesture' || step.type === 'dance'))" class="p2-field">
      {{ photo ? '合影姿势' : step.type === 'dance' ? '舞蹈曲目' : scene ? '同步动作' : '礼仪手势' }}
      <select :value="step.gesture_id || ''" @change="emit('patch', scene && !text($event) && canRemove ? removeTrack(estimate,'motion') : { gesture_id: text($event) })">
        <option v-if="scene || photo" value="">不执行肢体动作</option>
        <option v-if="step.gesture_id && ![...gestures, ...dances].some(item => item.id === step.gesture_id)" :value="step.gesture_id" disabled>
          {{ step.motion_label || '原动作' }} · 不可用，请重新核验或替换
        </option>
        <optgroup v-if="step.type !== 'dance'" label="礼仪与指引">
          <option v-for="item in gestures.filter(g => !photo || !g.program_only)" :key="item.id" :value="item.id">{{ item.label }} · {{ motionSource(item.id) }}</option>
        </optgroup>
        <optgroup v-if="scene || step.type === 'dance'" label="舞蹈">
          <option v-for="item in danceOptions" :key="item.id" :value="item.id">{{ item.label }} · {{ item.duration_sec }} 秒 · {{ item.package ? '灵创整包' : motionSource(item.id) }}</option>
        </optgroup>
      </select>
    </label>
    <p v-if="work" class="rounded-lg bg-nanhu-mist p-2 text-xs text-nanhu-jade">
      灵创整包自带动作和音频，须独立播放。预览只展示时长，真机按会话回执确认结束。
    </p>
    <template v-if="ordinary && !missing">
      <div class="track-note">
        <p v-if="linked"><Link2 />预计第 {{ +trackStart(estimate, track).toFixed(2) }} 秒开始，演出时等{{ trigger === 'speech_start' ? '开口' : trigger === 'speech_end' ? '播报结束' : '动作结束' }}回执。</p>
        <p v-if="track !== 'screen'"><LockKeyhole />{{ length ? `约 ${length} 秒，` : '' }}{{ track === 'speech' ? '随文案和实际语速变化。' : '时长由动作资源决定。' }}</p>
        <p v-else>{{ timed ? '到时收起画面，语音和动作继续。' : '达到最短停留时间后，画面会延续到被替换或整场结束。' }}</p>
        <p v-if="track === 'motion' && (step.gesture_id === 'point_left' || step.gesture_id === 'point_right')">左右以机器人自身为准，面对机器人时方向相反。</p>
      </div>
      <p v-if="track === 'screen' && step.asset_id && step.expression_id" class="text-xs text-nanhu-ink-muted">时长包含头屏和表情，切换后至少显示 1 秒。</p>
    </template>
    <p v-if="step.gesture_id && (track === 'motion' || photo)" class="flex items-start gap-2 rounded-lg bg-nanhu-gold-wash/50 p-2 text-xs leading-5 text-nanhu-gold-dark">
      <ShieldCheck class="mt-0.5 h-4 w-4 shrink-0" />节目动作仅限一楼，须有现场监护并保持 2 米净空。
    </p>
    <button v-if="!missing || canRemove" type="button" class="p2-btn danger w-full"
      @click="emit('remove')"><Trash2 />{{ !ordinary ? '删除整个环节' : scene && track === 'screen' && step.asset_id && step.expression_id ? '移除整条画面（含切换）' : `移除${active.name}片段` }}</button>
    <p v-if="canRemove && followers.length" class="text-xs text-nanhu-ink-muted">移除后，{{ followers.join('和') }}将改为按预计起点触发。</p>
    <details v-if="scene || ['speech', 'dance', 'gesture'].includes(step.type)" class="rounded-lg bg-nanhu-mist/60 px-3 py-2 text-xs text-nanhu-jade">
      <summary class="cursor-pointer font-semibold">静态演出备用台词{{ step.static_text ? ' · 已设置' : '' }}</summary>
      <label class="p2-field mt-2">无动作时播报
        <textarea :value="step.static_text || ''" rows="3" maxlength="500" placeholder="留空沿用原台词。单独的动作将替换为表情。"
          @input="input('static_text', $event)" />
      </label>
      <label v-if="step.type === 'gesture' || step.type === 'dance'" class="p2-field mt-2">备用台词语种
        <select :value="step.lang || 'zh'" @change="emit('patch', { lang: text($event) })">
          <option v-for="(name, lang) in LANG_LABELS" :key="lang" :value="lang">{{ name }}</option>
        </select>
      </label>
    </details>
    <p v-if="photo" class="text-xs leading-5 text-nanhu-ink-muted">合影三轨自动联动。先播引导语，再显示数字并报数。请由现场摄影师按下快门。</p>
  </section>
</template>
