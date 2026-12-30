<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowLeft, Check, ChevronRight, Pause, Play, Repeat2, SkipForward, Volume2 } from 'lucide-vue-next'
import RobotPreview from './RobotPreview.vue'
import type { ProgramPlan } from '@/services/api'
import { clockText, cueLine, timingDelta, waitRoles } from './steps'
import { useProgramPlayer } from './useProgramPlayer'

const props = defineProps<{ plan: ProgramPlan; initialIndex?: number }>()
defineEmits<{ close: [] }>()
const backup = ref(false)
const hasBackup = computed(() => props.plan.static_items?.length === props.plan.items.length && !!props.plan.items.length)
const plan = computed<ProgramPlan>(() => backup.value && hasBackup.value ? {
  ...props.plan, items: props.plan.static_items!, duration_sec: props.plan.static_duration_sec ?? 0, has_motion: false
} : props.plan)
const player = useProgramPlayer(plan, props.initialIndex)
const { index, speed, done, localSound, strip, waiting, playing, elapsed, progress, soundSupported, seek, toggle } = player
const cue = computed(() => plan.value.items[index.value])
const substitute = computed(() => props.plan.static_items?.[index.value])
const handoff = computed(() => {
  const at = plan.value.items.findIndex((s, i) => i > index.value && (['wait', 'countdown_photo'].includes(s.type) ||
    (s.layers ?? [s]).some(p => p.handoff_role === 'host')))
  const next = at < 0 ? index.value + 1 : at
  if (done.value || !plan.value.items[next]) return
  function start(items: ProgramPlan['items']) {
    return items.slice(0, next).reduce((sum, s) => sum + (s.estimated_sec ?? 0), 0)
  }
  return { step: next + 1, label: plan.value.items[next].label, time: start(plan.value.items),
    delta: start(props.plan.static_items || []) - start(props.plan.items) }
})
function switchVersion(value: boolean) {
  if (value === backup.value) return
  backup.value = value
  seek(index.value, false)
}
</script>

<template>
  <section class="nanhu-card space-y-4 p-3 sm:p-5" data-testid="rehearsal" aria-label="独立模拟彩排">
    <header class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex min-w-0 items-center gap-3">
        <button type="button" class="p2-icon" aria-label="返回编排或节目库" @click="$emit('close')"><ArrowLeft /></button>
        <div class="min-w-0"><p class="text-xs font-semibold text-nanhu-gold-dark">独立模拟彩排 · 仅在此浏览器播放</p>
          <h2 class="panel-heading break-words">{{ plan.name }}</h2></div>
      </div>
      <div class="flex flex-wrap items-center gap-3">
        <label v-if="soundSupported" class="flex items-center gap-1.5 text-xs text-nanhu-ink-muted">
          <input v-model="localSound" type="checkbox" class="accent-nanhu-jade" /><Volume2 class="h-4 w-4" />本机试听
        </label>
        <select v-model.number="speed" aria-label="彩排倍速" class="rounded-lg border border-nanhu-border bg-white px-3 py-2 text-xs font-semibold text-nanhu-jade">
          <option v-for="rate in [0.5, 1, 2, 4, 8]" :key="rate" :value="rate">{{ rate }}× 倍速</option>
        </select>
      </div>
    </header>
    <div v-if="hasBackup" class="flex flex-wrap items-center gap-2 rounded-xl bg-nanhu-mist/70 p-2 text-xs">
      <div class="flex flex-wrap gap-1" role="group" aria-label="彩排版本">
        <button v-for="item in [false,true]" :key="String(item)" class="p2-btn !min-h-8 !py-1.5"
          :class="{ primary: backup === item }" :aria-pressed="backup === item" @click="switchVersion(item)">
          {{ item ? '静态版' : '正常版' }} · {{ item ? props.plan.static_duration_sec : props.plan.duration_sec }} 秒
        </button>
      </div>
      <span class="px-1 text-nanhu-ink-muted">静态版结束{{ timingDelta((props.plan.static_duration_sec ?? 0) - props.plan.duration_sec) }} · 等待另计</span>
    </div>
    <div class="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,1fr)_18rem]">
      <div class="min-w-0 space-y-3">
        <RobotPreview :player="player" large />
        <div class="flex items-center gap-3">
          <div role="progressbar" aria-label="彩排进度" :aria-valuenow="Math.round(progress)" class="h-1.5 flex-1 overflow-hidden rounded-full bg-nanhu-mist">
            <div class="h-full rounded-full bg-nanhu-jade" :style="{ width: `${progress}%` }"></div>
          </div>
          <span class="text-xs tabular-nums text-nanhu-ink-muted">{{ clockText(elapsed) }} / {{ clockText(plan.duration_sec) }}</span>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <button class="p2-btn primary" data-testid="rehearsal-play" @click="toggle">
            <component :is="waiting ? Check : playing ? Pause : Play" />{{ done ? '重新彩排' : waiting ? '确认并继续' : playing ? '暂停彩排' : elapsed ? '继续彩排' : '开始彩排' }}
          </button>
          <button class="p2-btn" :disabled="done" @click="seek(index, true)"><Repeat2 />重播本步</button>
          <button v-if="!waiting || cue?.wait_mode === 'optional'" class="p2-btn" :disabled="done" @click="seek(index + 1, true)"><SkipForward />跳过本步</button>
          <button class="p2-btn ml-auto" @click="$emit('close')">退出彩排</button>
        </div>
        <div v-if="!done" class="space-y-1 rounded-xl border border-nanhu-border px-3 py-2 text-xs leading-5 text-nanhu-ink-muted">
          <p v-if="waiting" class="font-semibold text-nanhu-gold-dark">{{ waitRoles[cue.wait_role || 'stage'] }} · {{ cue.wait_mode === 'optional' ? '普通等待' : '必需确认' }} · {{ cue.label }}</p>
          <p v-if="substitute && cueLine(substitute) !== cueLine(props.plan.items[index])" class="break-words text-nanhu-jade">
            {{ backup ? '正常版台词' : '静态版台词' }} · {{ cueLine(backup ? props.plan.items[index] : substitute) || '无台词' }}
          </p>
          <p v-if="handoff">第 {{ handoff.step }} 步 · {{ handoff.label }} · 约 {{ +handoff.time.toFixed(2) }} 秒处
            <strong v-if="hasBackup && Math.abs(handoff.delta) > 0.005" class="text-nanhu-gold-dark"> · 静态版{{ timingDelta(handoff.delta) }}</strong>
          </p>
          <p v-if="!backup && plan.has_motion">真机动作需在 1F 保持 2 米净空并全程监护。彩排不检测现场净空。</p>
        </div>
        <p class="text-xs leading-5 text-nanhu-ink-muted">拖动模型可旋转，取景框可切换半身。仅回放已采样的上身轨迹。切换版本会暂停在同一步开头。</p>
      </div>
      <div ref="strip" class="max-h-[28rem] min-w-0 space-y-1.5 overflow-y-auto p-1" aria-label="彩排环节">
        <button v-for="(item, i) in plan.items" :key="i" class="flex w-full items-center gap-2 rounded-xl border p-3 text-left text-sm"
          :class="i === index ? 'border-nanhu-jade/50 bg-nanhu-mist text-nanhu-jade' : 'border-nanhu-border hover:bg-nanhu-paper'"
          :aria-current="i === index ? 'step' : undefined" @click="seek(i)">
          <span class="text-xs tabular-nums text-nanhu-gold-dark">{{ String(i+1).padStart(2, '0') }}</span>
          <span class="flex-1 break-words">{{ item.label }}<small v-if="item.layers" class="block text-nanhu-ink-muted">{{ item.layers.length }} 个片段并行</small></span>
          <span class="shrink-0 text-xs tabular-nums text-nanhu-ink-muted">{{ item.type === 'wait' ? item.wait_mode === 'optional' ? '可跳过' : '必确认' : clockText(item.estimated_sec || 0) }}</span>
          <ChevronRight class="h-3.5 w-3.5 text-nanhu-ink-subtle" />
        </button>
      </div>
    </div>
  </section>
</template>
