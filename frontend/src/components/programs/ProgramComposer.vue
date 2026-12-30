<script setup lang="ts">
import { ArrowLeft, ClipboardCheck, LoaderCircle, Pencil, RefreshCw, ShieldAlert, Sparkles, Wand2 } from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import {
  api,
  formatApiError,
  type ComposerOptions,
  type ComposerResources,
  type ProgramRecord
} from '@/services/api'
import { formatGestureName, formatThemeLabel, LANG_LABELS } from '@/data/hotelCatalog'
import { clockText, screenLabel, stepMeta } from './steps'
import { layersOf, triggerText } from './tracks'
import ProgramDiagnostics from './ProgramDiagnostics.vue'

const props = defineProps<{ available: boolean }>()
const emit = defineEmits<{
  close: []
  generated: [program: ProgramRecord]
  edit: [program: ProgramRecord]
}>()

interface PresetItem {
  title: string
  tag: string
  text: string
  options: Partial<ComposerOptions>
}

const presets: PresetItem[] = [
  {
    title: '大堂双语迎宾',
    tag: '常态接待',
    text: '为酒店大堂设计中英双语迎宾流程，表达南湖人文待客之道，温馨提醒前台可办理行李寄存。',
    options: { scene_preset: '大堂双语迎宾', target_duration_sec: 30, langs: ['zh', 'en'], tone: '温馨亲切', motion_mode: 'static', include_photo: false, include_wait: false, step_count: 4 }
  },
  {
    title: '婚宴庆典仪式',
    tag: '婚宴喜庆',
    text: '为婚宴迎宾区设计浪漫合影仪式，先祝福两位新人，提醒保持两米净空，等待摄影师确认后进行倒计时合影，最后交还司仪。',
    options: { scene_preset: '婚宴庆典仪式', target_duration_sec: 45, langs: ['zh'], tone: '温馨亲切', motion_mode: 'gesture', include_photo: true, include_wait: true, step_count: 5 }
  },
  {
    title: '商务年会开场',
    tag: '会宴盛典',
    text: '设计商务年会开场互动，感谢团队一年辛勤付出，提醒观众留出两米安全区，灯光与监护就绪后用一支短舞点燃气氛，最后邀请主持人登场。',
    options: { scene_preset: '商务年会开场', target_duration_sec: 60, langs: ['zh'], tone: '热情欢快', motion_mode: 'dance', include_photo: false, include_wait: true, step_count: 6 }
  },
  {
    title: '政企贵宾接待',
    tag: '庄重礼宾',
    text: '为政企贵宾到访设计庄重典雅的迎宾致辞，使用中英双语，体现嘉兴南湖历史文化底蕴，仅配合礼貌表情不做大幅动作。',
    options: { scene_preset: '政企贵宾接待', target_duration_sec: 45, langs: ['zh', 'en'], tone: '庄重典雅', motion_mode: 'static', include_photo: false, include_wait: false, step_count: 4 }
  },
  {
    title: '佳节主题欢庆',
    tag: '节庆氛围',
    text: '为酒店大堂佳节庆典设计欢乐互动，送上节日祝福，切换主题屏并安排轻松礼仪互动，邀请宾客拍照留念。',
    options: { scene_preset: '佳节主题欢庆', target_duration_sec: 60, langs: ['zh'], tone: '热情欢快', motion_mode: 'gesture', include_photo: true, include_wait: false, step_count: 5 }
  },
  {
    title: '亲子互动合影',
    tag: '家庭客群',
    text: '为周末亲子家庭客群设计轻松活泼的大堂互动，语言亲切可爱，包含比心手势和倒计时合影，提醒家长看护好小朋友保持两米净空。',
    options: { scene_preset: '亲子互动合影', target_duration_sec: 45, langs: ['zh'], tone: '活泼互动', motion_mode: 'gesture', include_photo: true, include_wait: false, step_count: 5 }
  }
]

const refineChips = [
  '语气更庄重典雅一些',
  '精简台词到 45 秒以内',
  '补充英文双语播报',
  '改为纯静态无动作',
  '增加倒计时合影环节'
]

const brief = ref('')
const scenePreset = ref('大堂双语迎宾')
const targetDuration = ref(45)
const selectedLangs = ref<string[]>(['zh'])
const tone = ref('温馨亲切')
const motionMode = ref<'static' | 'gesture' | 'dance'>('static')
const includePhoto = ref(false)
const includeWait = ref(false)
const includeClearanceNotice = ref(true)
const stepCount = ref<number | undefined>(undefined)

const inventory = ref<ComposerResources | null>(null)
const draft = ref<ProgramRecord | null>(null)
const previous = ref<ProgramRecord>()
const targetAtGeneration = ref<number>()
const refineText = ref('')
const refineCount = ref(0)
const busy = ref(false)
const refining = ref(false)
const error = ref('')

const langChoices = [
  { key: 'zh', label: '中文' },
  { key: 'en', label: '英文' },
  { key: 'ja', label: '日文' },
  { key: 'ko', label: '韩文' }
]
const toneChoices = ['庄重典雅', '热情欢快', '温馨亲切', '活泼互动']
const durationChoices = [30, 45, 60, 90]

const resourceCounts = computed(() => {
  const res = inventory.value?.resources
  if (!res) return null
  return {
    dances: Object.keys(res.dances || {}).length,
    gestures: Object.keys(res.gestures || {}).length,
    screens: Object.keys(res.screens || {}).length + Object.keys(res.expressions || {}).length,
    countdowns: (res.countdown_seconds || []).length
  }
})

function applyPreset(sample: PresetItem) {
  brief.value = sample.text
  if (sample.options.scene_preset) scenePreset.value = sample.options.scene_preset
  if (sample.options.target_duration_sec) targetDuration.value = sample.options.target_duration_sec
  if (sample.options.langs?.length) selectedLangs.value = [...sample.options.langs]
  if (sample.options.tone) tone.value = sample.options.tone
  if (sample.options.motion_mode) motionMode.value = sample.options.motion_mode
  includePhoto.value = Boolean(sample.options.include_photo)
  includeWait.value = Boolean(sample.options.include_wait)
  stepCount.value = sample.options.step_count
  error.value = ''
}

function toggleLang(key: string) {
  if (selectedLangs.value.includes(key)) {
    if (selectedLangs.value.length > 1) {
      selectedLangs.value = selectedLangs.value.filter(k => k !== key)
    }
  } else {
    selectedLangs.value = [...selectedLangs.value, key]
  }
}

function buildOptions(): ComposerOptions {
  return {
    scene_preset: scenePreset.value,
    target_duration_sec: targetDuration.value,
    langs: selectedLangs.value,
    tone: tone.value,
    motion_mode: motionMode.value,
    include_photo: includePhoto.value,
    include_wait: includeWait.value,
    include_clearance_notice: includeClearanceNotice.value,
    ...(stepCount.value ? { step_count: stepCount.value } : {})
  }
}

async function generate() {
  if (!props.available || busy.value || refining.value || !brief.value.trim()) return
  busy.value = true
  error.value = ''
  try {
    const result = await api.generateProgram(brief.value.trim(), buildOptions())
    if (!result.ok || result.program?.review_state !== 'pending') {
      throw new Error('未收到可供审核的草稿，请刷新节目库核对')
    }
    draft.value = result.program
    previous.value = undefined
    targetAtGeneration.value = targetDuration.value
    refineCount.value = 0
    refineText.value = ''
  } catch (err) {
    error.value = formatApiError(err)
  } finally {
    busy.value = false
  }
}

async function refine(instructionOverride?: string) {
  const instruction = (instructionOverride ?? refineText.value).trim()
  if (!draft.value || !instruction || busy.value || refining.value) return
  refining.value = true
  error.value = ''
  try {
    const mode = instruction.includes('纯静态') || instruction.includes('无动作') ? 'static' : undefined
    const result = await api.refineProgram({
      program_id: draft.value.program_id,
      revision: draft.value.revision || 1,
      instruction,
      ...(mode ? { motion_mode: mode } : {})
    })
    if (!result.ok || result.program?.review_state !== 'pending') {
      throw new Error('未收到微调后的草稿，请重试')
    }
    previous.value = draft.value
    draft.value = result.program
    refineCount.value += 1
    if (!instructionOverride) refineText.value = ''
  } catch (err) {
    error.value = formatApiError(err)
  } finally {
    refining.value = false
  }
}

onMounted(async () => {
  try {
    inventory.value = await api.getComposerResources()
  } catch {
    inventory.value = null
  }
})
</script>

<template>
  <section class="mx-auto max-w-6xl space-y-4" aria-label="AI 智能编排">
    <header class="nanhu-card flex flex-wrap items-center gap-3 px-4 py-3 sm:px-5">
      <button type="button" class="p2-icon" aria-label="返回节目库" @click="emit('close')"><ArrowLeft /></button>
      <div class="min-w-0">
        <div class="flex flex-wrap items-center gap-2">
          <h2 class="panel-heading">AI 智能编排工作台</h2>
          <span class="rounded-full bg-nanhu-gold-wash px-2.5 py-0.5 text-[11px] font-semibold text-nanhu-gold-dark">
            仅生成草稿 · 人工确认后解锁
          </span>
        </div>
        <p class="text-xs text-nanhu-ink-muted">选择商业场景与结构化参数，生成后支持多轮指令微调</p>
      </div>
      <div v-if="resourceCounts" class="ml-auto flex flex-wrap items-center gap-1.5 text-[11px]">
        <span class="rounded-full bg-nanhu-mist px-2.5 py-0.5 font-medium text-nanhu-jade">
          可用舞蹈 {{ resourceCounts.dances }} 支
        </span>
        <span class="rounded-full bg-nanhu-mist px-2.5 py-0.5 font-medium text-nanhu-jade">
          礼仪手势 {{ resourceCounts.gestures }} 项
        </span>
        <span class="rounded-full bg-nanhu-mist px-2.5 py-0.5 font-medium text-nanhu-jade">
          头屏素材 {{ resourceCounts.screens }} 套
        </span>
      </div>
    </header>

    <p v-if="!available" role="alert" class="rounded-xl bg-amber-50 p-3 text-sm text-amber-900">
      酒店大模型尚未配置。可返回节目库选用模板或手动编排。
    </p>

    <div class="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <!-- Left Pane: Structured Commercial Config Form -->
      <form class="nanhu-card space-y-4 p-4 sm:p-5 lg:col-span-5" @submit.prevent="generate">
        <div>
          <p class="mb-2 text-xs font-semibold text-nanhu-jade">1. 酒店商业场景预设</p>
          <div class="grid grid-cols-2 gap-2">
            <button
              v-for="sample in presets"
              :key="sample.title"
              type="button"
              :disabled="busy || refining || !available"
              class="rounded-xl border p-2.5 text-left transition disabled:opacity-50"
              :class="scenePreset === sample.title ? 'border-nanhu-jade bg-nanhu-mist/65' : 'border-nanhu-border bg-[#fbfcfc] hover:border-nanhu-gold'"
              @click="applyPreset(sample)"
            >
              <div class="text-xs font-semibold text-nanhu-jade">{{ sample.title }}</div>
              <div class="mt-0.5 text-[10px] text-nanhu-ink-muted">{{ sample.tag }}</div>
            </button>
          </div>
        </div>

        <fieldset class="space-y-3" :disabled="busy || refining || !available">
          <p class="text-xs font-semibold text-nanhu-jade">2. 结构化编导参数</p>

          <div class="grid grid-cols-2 gap-2.5">
            <label class="p2-field">目标时长
              <select v-model.number="targetDuration">
                <option v-for="sec in durationChoices" :key="sec" :value="sec">约 {{ sec }} 秒</option>
              </select>
            </label>
            <label class="p2-field">主持风格
              <select v-model="tone">
                <option v-for="t in toneChoices" :key="t" :value="t">{{ t }}</option>
              </select>
            </label>
          </div>

          <div>
            <span class="mb-1.5 block text-xs font-medium text-nanhu-ink-muted">语种组合</span>
            <div class="flex flex-wrap gap-1.5">
              <button
                v-for="lang in langChoices"
                :key="lang.key"
                type="button"
                class="rounded-lg border px-2.5 py-1 text-xs font-medium transition"
                :class="selectedLangs.includes(lang.key) ? 'border-nanhu-jade bg-nanhu-jade text-white' : 'border-nanhu-border bg-white text-nanhu-ink-muted'"
                @click="toggleLang(lang.key)"
              >
                {{ lang.label }}
              </button>
            </div>
          </div>

          <div>
            <span class="mb-1.5 block text-xs font-medium text-nanhu-ink-muted">动作与安全策略</span>
            <div class="grid grid-cols-3 gap-1.5 text-xs">
              <button
                type="button"
                class="rounded-lg border px-2 py-1.5 font-medium"
                :class="motionMode === 'static' ? 'border-nanhu-jade bg-nanhu-jade text-white' : 'border-nanhu-border bg-white text-nanhu-ink-muted'"
                @click="motionMode = 'static'"
              >
                纯静态
              </button>
              <button
                type="button"
                class="rounded-lg border px-2 py-1.5 font-medium"
                :class="motionMode === 'gesture' ? 'border-nanhu-jade bg-nanhu-jade text-white' : 'border-nanhu-border bg-white text-nanhu-ink-muted'"
                @click="motionMode = 'gesture'"
              >
                仅礼仪手势
              </button>
              <button
                type="button"
                class="rounded-lg border px-2 py-1.5 font-medium"
                :class="motionMode === 'dance' ? 'border-nanhu-jade bg-nanhu-jade text-white' : 'border-nanhu-border bg-white text-nanhu-ink-muted'"
                @click="motionMode = 'dance'"
              >
                含迎宾舞蹈
              </button>
            </div>
          </div>

          <div class="flex flex-wrap gap-x-4 gap-y-2 text-xs text-nanhu-ink">
            <label class="inline-flex cursor-pointer items-center gap-1.5">
              <input v-model="includePhoto" type="checkbox" class="accent-nanhu-jade" />
              <span>含倒计时合影</span>
            </label>
            <label class="inline-flex cursor-pointer items-center gap-1.5">
              <input v-model="includeWait" type="checkbox" class="accent-nanhu-jade" />
              <span>含司仪确认卡点</span>
            </label>
            <label class="inline-flex cursor-pointer items-center gap-1.5">
              <input v-model="includeClearanceNotice" type="checkbox" class="accent-nanhu-jade" />
              <span>含 2m 净空提示</span>
            </label>
          </div>

          <label class="p2-field">补充演出需求（请勿填写姓名、电话或证件号）
            <textarea
              v-model="brief"
              maxlength="600"
              rows="4"
              placeholder="例如：强调酒店特色餐饮与湖景位置，结尾感谢来宾光临。"
            ></textarea>
          </label>
          <div class="flex items-center justify-between text-[11px] text-nanhu-ink-muted">
            <span>需求仅发送给酒店配置的大模型</span>
            <span class="tabular-nums">{{ brief.length }} / 600</span>
          </div>
        </fieldset>

        <p v-if="error && !draft" role="alert" class="rounded-lg bg-nanhu-cinnabar-wash px-3 py-2 text-xs text-nanhu-cinnabar">
          {{ error }}
        </p>

        <button
          type="submit"
          data-testid="composer-generate-btn"
          class="p2-btn primary w-full justify-center"
          :disabled="busy || refining || !available || !brief.trim()"
        >
          <LoaderCircle v-if="busy" class="animate-spin" />
          <Sparkles v-else />
          {{ busy ? '正在编排并校验素材…' : draft ? '重新生成新草稿' : '生成可编辑草稿' }}
        </button>
      </form>

      <!-- Right Pane: Live Preview & Multi-Turn Refine -->
      <section class="nanhu-card flex flex-col p-4 sm:p-5 lg:col-span-7">
        <template v-if="!draft">
          <div class="flex flex-1 flex-col items-center justify-center rounded-2xl border border-dashed border-nanhu-border bg-nanhu-paper/50 p-8 text-center">
            <span class="flex h-12 w-12 items-center justify-center rounded-2xl bg-nanhu-gold-wash text-nanhu-gold-dark">
              <Wand2 class="h-6 w-6" />
            </span>
            <h3 class="mt-3 font-serif text-base font-bold text-nanhu-jade">实时脚本预览与多轮微调</h3>
            <p class="mt-1.5 max-w-md text-xs leading-6 text-nanhu-ink-muted">
              在左侧选择酒店商用场景并调整时长、语种、动作策略后点击「生成可编辑草稿」。生成后可在此逐步预览语音、头屏与动作，并用自然语言持续微调。
            </p>
            <div class="mt-5 grid w-full max-w-md grid-cols-3 gap-2 text-left text-[11px]">
              <div class="rounded-xl border border-nanhu-border bg-white p-2.5">
                <b class="text-nanhu-jade">① 选场景</b>
                <p class="mt-0.5 text-nanhu-ink-muted">6 大酒店商用预设一键填入</p>
              </div>
              <div class="rounded-xl border border-nanhu-border bg-white p-2.5">
                <b class="text-nanhu-jade">② 调参数</b>
                <p class="mt-0.5 text-nanhu-ink-muted">自动对齐当前设备真实素材</p>
              </div>
              <div class="rounded-xl border border-nanhu-border bg-white p-2.5">
                <b class="text-nanhu-jade">③ 细微调</b>
                <p class="mt-0.5 text-nanhu-ink-muted">确认前锁定不可自动开演</p>
              </div>
            </div>
          </div>
        </template>

        <template v-else>
          <div class="flex flex-wrap items-start justify-between gap-2 border-b border-nanhu-border pb-3">
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <span class="rounded-full bg-nanhu-gold-wash px-2.5 py-0.5 text-[11px] font-semibold text-nanhu-gold-dark">
                  {{ formatThemeLabel(draft.theme) }}
                </span>
                <span class="rounded-full bg-nanhu-mist px-2.5 py-0.5 text-[11px] font-medium text-nanhu-jade">
                  版本 v{{ draft.revision }}<template v-if="refineCount"> · 已微调 {{ refineCount }} 次</template>
                </span>
                <span class="rounded-full bg-white px-2.5 py-0.5 text-[11px] font-medium tabular-nums text-nanhu-ink-muted border border-nanhu-border">
                  {{ draft.items.length }} 步 · 约 {{ clockText(draft.duration_sec) }}{{ draft.has_wait ? ' + 人工等待' : '' }}
                </span>
              </div>
              <h3 class="mt-2 font-serif text-lg font-bold text-nanhu-jade">{{ draft.name }}</h3>
              <p class="mt-0.5 text-xs text-nanhu-ink-muted">{{ draft.description }}</p>
            </div>
          </div>

          <ProgramDiagnostics class="mt-3" :plan="draft" :target="targetAtGeneration" :previous="previous" />
          <p v-if="draft.has_motion" class="mt-3 flex items-center gap-2 rounded-xl bg-amber-50 px-3 py-2 text-xs text-amber-900">
            <ShieldAlert class="h-4 w-4 shrink-0" />
            <span>含肢体动作，真机开演前需确认 2m 净空、现场监护与硬件急停。</span>
          </p>

          <ol class="mt-3 max-h-[380px] flex-1 divide-y divide-nanhu-border overflow-y-auto pr-1">
            <li v-for="(cue, i) in draft.items" :key="i" class="flex gap-3 py-2.5">
              <span class="w-6 shrink-0 pt-0.5 text-xs font-bold tabular-nums text-nanhu-gold-dark">
                {{ String(i + 1).padStart(2, '0') }}
              </span>
              <div class="min-w-0 flex-1 space-y-1">
                <div v-for="(step, k) in layersOf(cue)" :key="k" :class="{ 'border-l-2 border-nanhu-celadon pl-2.5': cue.layers }">
                  <div class="flex flex-wrap items-baseline justify-between gap-2">
                    <span class="text-xs font-semibold text-nanhu-jade">{{ step.label }}</span>
                    <span class="text-[11px] text-nanhu-ink-muted">
                      {{ stepMeta(step.type).name }} · {{ step.type === 'wait' ? '人工放行' : clockText(step.estimated_sec || 0) }}
                    </span>
                  </div>
                  <p v-if="step.text || step.prompt_text" class="text-xs leading-5 text-nanhu-ink">
                    <span class="mr-1.5 rounded bg-nanhu-mist px-1.5 py-0.5 text-[10px] font-medium text-nanhu-jade">
                      {{ LANG_LABELS[step.lang || 'zh'] || step.lang }}
                    </span>
                    {{ step.text || step.prompt_text }}
                  </p>
                  <div class="flex flex-wrap gap-2 text-[11px] text-nanhu-ink-muted">
                    <span v-if="screenLabel(step)">
                      头屏：{{ screenLabel(step) }}{{ triggerText(step, 'screen') ? `（${triggerText(step, 'screen')}）` : '' }}
                    </span>
                    <span v-if="step.gesture_id" class="font-semibold text-nanhu-gold-dark">
                      动作：{{ formatGestureName(step.gesture_id) }} · ≥2m
                    </span>
                  </div>
                </div>
              </div>
            </li>
          </ol>

          <!-- Multi-turn Refine Box -->
          <div class="mt-3 space-y-2 rounded-xl border border-nanhu-border bg-nanhu-paper/75 p-3">
            <div class="flex flex-wrap items-center gap-1.5">
              <span class="text-[11px] font-semibold text-nanhu-jade">快捷微调：</span>
              <button
                v-for="chip in refineChips"
                :key="chip"
                type="button"
                :disabled="refining || busy"
                class="rounded-full border border-nanhu-border bg-white px-2.5 py-0.5 text-[11px] text-nanhu-ink-muted transition hover:border-nanhu-jade hover:text-nanhu-jade disabled:opacity-50"
                @click="refine(chip)"
              >
                {{ chip }}
              </button>
            </div>
            <div class="flex gap-2">
              <input
                v-model="refineText"
                type="text"
                maxlength="400"
                :disabled="refining || busy"
                placeholder="输入微调指令，如：把第 2 步换成比心手势并缩短开场词"
                class="h-9 min-w-0 flex-1 rounded-lg border border-nanhu-border bg-white px-3 text-xs focus:border-nanhu-jade focus:outline-none"
                @keyup.enter="refine()"
              />
              <button
                type="button"
                data-testid="composer-refine-btn"
                class="p2-btn !min-h-9 !py-1.5"
                :disabled="refining || busy || !refineText.trim()"
                @click="refine()"
              >
                <LoaderCircle v-if="refining" class="animate-spin" />
                <RefreshCw v-else />
                <span>{{ refining ? '微调中…' : 'AI 微调' }}</span>
              </button>
            </div>
            <p v-if="error" role="alert" class="text-xs text-nanhu-cinnabar">{{ error }}</p>
          </div>

          <footer class="mt-3 flex flex-wrap items-center justify-end gap-2 border-t border-nanhu-border pt-3">
            <button type="button" class="p2-btn" :disabled="refining || busy" @click="emit('edit', draft)">
              <Pencil />去工作台精修
            </button>
            <button
              type="button"
              data-testid="composer-review-btn"
              class="p2-btn primary"
              :disabled="refining || busy"
              @click="emit('generated', draft)"
            >
              <ClipboardCheck />预览并确认入库
            </button>
          </footer>
        </template>
      </section>
    </div>
  </section>
</template>
