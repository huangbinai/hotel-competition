<script setup lang="ts">
import { computed } from 'vue'
import { LockKeyhole, ShieldCheck } from 'lucide-vue-next'
import { LANG_LABELS } from '@/data/hotelCatalog'
import type { CatalogItem, HeadScreenAsset } from '@/services/api'
import { motionSource } from './robotMotion'
import { estimateSpeechSec, isSyncWork, minScreenDuration, round1, type StudioClip, type StudioPause } from './studioModel'

const props = defineProps<{
  clip?: StudioClip | null
  pause?: StudioPause | null
  gestures: CatalogItem[]
  dances: CatalogItem[]
  screens: HeadScreenAsset[]
}>()

const emit = defineEmits<{
  patchClip: [patch: Partial<StudioClip>, typingKey?: string]
  patchPause: [patch: Partial<StudioPause>, typingKey?: string]
}>()

const usableScreens = computed(() => props.screens.filter(item => item.group !== '安全警示'))
const exprScreens = computed(() => usableScreens.value.filter(item => item.asset_id.startsWith('hotel_expr_')))
const bannerScreens = computed(() => usableScreens.value.filter(item => item.asset_id.startsWith('hotel_banner_')))
const otherScreens = computed(() => usableScreens.value.filter(item =>
  !item.asset_id.startsWith('hotel_expr_') && !item.asset_id.startsWith('hotel_banner_')))

const danceOptions = computed(() => props.dances.filter(item => !item.package || isSyncWork(props.clip)))
const syncWork = computed(() => isSyncWork(props.clip))
const speechEst = computed(() => props.clip?.track === 'speech' ? estimateSpeechSec(props.clip.text || '', props.clip.lang || 'zh') : 0)

const val = (e: Event) => (e.target as HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement).value
const numVal = (e: Event, fallback = 0) => {
  const n = Number(val(e))
  return Number.isFinite(n) ? round1(n) : fallback
}

function onScreenAssetChange(assetId: string) {
  const minDur = minScreenDuration(assetId)
  const duration = Math.max(minDur, props.clip?.duration || minDur)
  emit('patchClip', { asset_id: assetId, duration })
}

function onMotionChange(gestureId: string) {
  const meta = [...props.gestures, ...props.dances].find(g => g.id === gestureId)
  emit('patchClip', {
    gesture_id: gestureId,
    label: meta?.label,
    motion_label: meta?.program_only ? meta.label : undefined,
    motion_sec: meta?.duration_sec || undefined,
    duration: meta?.duration_sec || props.clip?.duration || 4
  })
}

function onSpeechText(text: string) {
  emit('patchClip', {
    text,
    duration: estimateSpeechSec(text, props.clip?.lang || 'zh')
  }, 'text')
}

function onSpeechLang(lang: string) {
  emit('patchClip', {
    lang,
    duration: estimateSpeechSec(props.clip?.text || '', lang)
  })
}

function onRoleChange(role: string) {
  const waitRole = role as StudioPause['wait_role']
  emit('patchPause', {
    wait_role: waitRole,
    ...(waitRole === 'safety' ? { wait_mode: 'required' as const } : {})
  })
}
</script>

<template>
  <section v-if="pause" class="space-y-3" aria-label="暂停点属性">
    <div class="flex items-center justify-between gap-2">
      <strong class="text-sm text-nanhu-gold-dark">暂停标记</strong>
      <span class="rounded-md border border-nanhu-gold/50 bg-nanhu-gold-wash/50 px-2 py-0.5 text-[11px] font-semibold text-nanhu-gold-dark">不计入时长</span>
    </div>
    <label class="p2-field">暂停位置（秒）
      <input type="number" min="0" max="3599" step="0.1" :value="pause.at"
        @change="emit('patchPause', { at: numVal($event, pause.at) })" />
    </label>
    <label class="p2-field">现场提示语
      <textarea rows="3" maxlength="64" :value="pause.label" placeholder="写明需要现场确认的事项"
        @input="emit('patchPause', { label: val($event) }, 'pause-label')" />
    </label>
    <label class="p2-field">配合人员
      <select :value="pause.wait_role" @change="onRoleChange(val($event))">
        <option value="host">司仪</option>
        <option value="photo">摄影师</option>
        <option value="safety">监护员</option>
        <option value="stage">现场人员</option>
      </select>
    </label>
    <label class="p2-field">等待方式
      <select :value="pause.wait_mode" :disabled="pause.wait_role === 'safety'"
        @change="emit('patchPause', { wait_mode: val($event) === 'optional' ? 'optional' : 'required' })">
        <option value="required">必需确认 · 不可跳过</option>
        <option value="optional">普通等待 · 可跳过</option>
      </select>
    </label>
    <p class="text-xs leading-5 text-nanhu-ink-muted">演出至此会暂停，等待现场人员点击继续；10 分钟未操作将自动结束本场。</p>
  </section>

  <section v-else-if="clip" class="space-y-3" aria-label="片段属性">
    <div class="flex items-center justify-between gap-2">
      <strong class="text-sm text-nanhu-ink">
        {{ clip.track === 'screen' ? '头屏画面' : clip.track === 'speech' ? '语音播报' : '动作与舞蹈' }}
      </strong>
      <span class="rounded-md border px-2 py-0.5 text-[11px] font-semibold"
        :class="clip.track === 'screen' ? 'p2-screen' : clip.track === 'speech' ? 'p2-speech' : 'p2-motion'">
        {{ clip.track === 'screen' ? '画面轨' : clip.track === 'speech' ? '语音轨' : '动作轨' }}
      </span>
    </div>

    <label class="p2-field">开始时间（秒）
      <input type="number" min="0" max="3599" step="0.1" :aria-label="`${clip.track === 'screen' ? '画面' : clip.track === 'speech' ? '语音' : '动作'}起点（秒）`"
        :value="clip.start" @change="emit('patchClip', { start: numVal($event, clip.start) })" />
    </label>

    <template v-if="clip.track === 'screen'">
      <label class="p2-field">选择画面
        <select :value="clip.asset_id || ''" @change="onScreenAssetChange(val($event))">
          <optgroup v-if="exprScreens.length" label="面部表情">
            <option v-for="item in exprScreens" :key="item.asset_id" :value="item.asset_id">{{ item.label_zh }}</option>
          </optgroup>
          <optgroup v-if="bannerScreens.length" label="主题头屏">
            <option v-for="item in bannerScreens" :key="item.asset_id" :value="item.asset_id">{{ item.label_zh }}</option>
          </optgroup>
          <optgroup v-if="otherScreens.length" label="评价码与倒计时">
            <option v-for="item in otherScreens" :key="item.asset_id" :value="item.asset_id">{{ item.label_zh }}</option>
          </optgroup>
        </select>
      </label>
      <div class="grid grid-cols-2 gap-2">
        <label class="p2-field">结束方式
          <select :value="clip.screen_end || 'timed'" aria-label="画面结束方式"
            @change="emit('patchClip', { screen_end: val($event) === 'cue' ? 'cue' : 'timed' })">
            <option value="timed">定时结束</option>
            <option value="cue">自动延续</option>
          </select>
        </label>
        <label class="p2-field">时长（秒）
          <input type="number" :min="minScreenDuration(clip.asset_id)" max="600" step="0.1" aria-label="画面时长（秒）"
            :value="clip.duration"
            @change="emit('patchClip', { duration: Math.max(minScreenDuration(clip.asset_id), numVal($event, clip.duration)) })" />
        </label>
      </div>
      <p class="text-xs leading-5 text-nanhu-ink-muted">
        {{ clip.screen_end === 'cue' ? '保持显示直到下一个画面片段或整场结束。' : '到时自动收起，语音和动作继续。' }}可直接拖动时间轴左右边缘调整时长。
      </p>
    </template>

    <template v-else-if="clip.track === 'speech'">
      <label class="p2-field">播报台词
        <textarea rows="4" maxlength="500" :value="clip.text || ''" placeholder="使用宾客称谓，不填写个人信息"
          @input="onSpeechText(val($event))" />
      </label>
      <label class="p2-field">播报语种
        <select :value="clip.lang || 'zh'" @change="onSpeechLang(val($event))">
          <option v-for="(name, lang) in LANG_LABELS" :key="lang" :value="lang">{{ name }}</option>
        </select>
      </label>
      <div class="track-note">
        <p><LockKeyhole />预计约 {{ speechEst.toFixed(1) }} 秒，随文案和实际语速变化。</p>
      </div>
    </template>

    <template v-else>
      <label class="p2-field">选择动作或舞蹈
        <select :value="clip.gesture_id || ''" @change="onMotionChange(val($event))">
          <option v-if="clip.gesture_id && ![...gestures, ...dances].some(item => item.id === clip?.gesture_id)"
            :value="clip.gesture_id" disabled>
            {{ clip.motion_label || '原动作' }} · 不可用，请重新选择
          </option>
          <optgroup label="礼仪与指引">
            <option v-for="item in gestures" :key="item.id" :value="item.id">
              {{ item.label }} · {{ motionSource(item.id) }}
            </option>
          </optgroup>
          <optgroup label="迎宾舞蹈">
            <option v-for="item in danceOptions" :key="item.id" :value="item.id">
              {{ item.label }} · {{ item.duration_sec }} 秒 · {{ item.package ? '灵创整包' : motionSource(item.id) }}
            </option>
          </optgroup>
        </select>
      </label>
      <div class="track-note">
        <p><LockKeyhole />时长约 {{ (clip?.duration ?? 0).toFixed(1) }} 秒，由动作资源决定。</p>
        <p v-if="clip?.gesture_id === 'point_left' || clip?.gesture_id === 'point_right'">左右以机器人自身为准，面对机器人时方向相反。</p>
      </div>
      <p v-if="syncWork" class="rounded-lg bg-nanhu-mist p-2 text-xs leading-5 text-nanhu-jade">
        灵创整包自带动作和音频，须独立播放，不可与其他片段重叠。
      </p>
      <p class="flex items-start gap-2 rounded-lg bg-nanhu-gold-wash/50 p-2 text-xs leading-5 text-nanhu-gold-dark">
        <ShieldCheck class="mt-0.5 h-4 w-4 shrink-0" />节目动作仅限一楼，须有现场监护并保持 2 米净空。
      </p>
    </template>
  </section>

  <div v-else class="flex h-full flex-col items-center justify-center gap-2 p-4 text-center text-xs leading-5 text-nanhu-ink-muted">
    <strong class="text-sm text-nanhu-jade">片段属性</strong>
    <p>在时间轴上点击任意片段或暂停点，即可在这里编辑内容与时间。</p>
  </div>
</template>
