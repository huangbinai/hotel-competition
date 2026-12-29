<script setup lang="ts">
import { computed } from 'vue'
import { ArrowLeft, Check, ChevronRight, Pause, Play, Repeat2, SkipForward, Volume2 } from 'lucide-vue-next'
import RobotPreview from './RobotPreview.vue'
import type { ProgramPlan } from '@/services/api'
import { clockText } from './steps'
import { useProgramPlayer } from './useProgramPlayer'

const props = defineProps<{ plan: ProgramPlan; initialIndex?: number }>()
defineEmits<{ close: [] }>()
const player = useProgramPlayer(computed(() => props.plan), props.initialIndex)
const { index, speed, done, localSound, strip, waiting, playing, elapsed, progress, soundSupported, seek, toggle } = player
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
          <button class="p2-btn" :disabled="done" @click="seek(index + 1, true)"><SkipForward />跳过本步</button>
          <button class="p2-btn ml-auto" @click="$emit('close')">退出彩排</button>
        </div>
        <p class="text-xs leading-5 text-nanhu-ink-muted">拖动模型可旋转，取景框可切换半身。只回放已采样的上身轨迹，缺少轨迹时仅显示时长。试听使用本机音色。</p>
      </div>
      <div ref="strip" class="max-h-[28rem] min-w-0 space-y-1.5 overflow-y-auto p-1" aria-label="彩排环节">
        <button v-for="(item, i) in plan.items" :key="i" class="flex w-full items-center gap-2 rounded-xl border p-3 text-left text-sm"
          :class="i === index ? 'border-nanhu-jade/50 bg-nanhu-mist text-nanhu-jade' : 'border-nanhu-border hover:bg-nanhu-paper'"
          :aria-current="i === index ? 'step' : undefined" @click="seek(i)">
          <span class="text-xs tabular-nums text-nanhu-gold-dark">{{ String(i+1).padStart(2, '0') }}</span>
          <span class="flex-1 break-words">{{ item.label }}<small v-if="item.layers" class="block text-nanhu-ink-muted">{{ item.layers.length }} 个片段并行</small></span>
          <span class="text-xs tabular-nums text-nanhu-ink-muted">{{ item.type === 'wait' ? '等待' : clockText(item.estimated_sec || 0) }}</span>
          <ChevronRight class="h-3.5 w-3.5 text-nanhu-ink-subtle" />
        </button>
      </div>
    </div>
  </section>
</template>
