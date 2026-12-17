<script setup lang="ts">
import { ShieldCheck } from 'lucide-vue-next'
import { DANCE_OPTIONS, EXPRESSION_OPTIONS, GESTURE_OPTIONS } from '@/data/programTemplates'
import type { ProgramItem } from '@/types/api'

const props = defineProps<{
  item: ProgramItem | null
  index: number
  disabled?: boolean
}>()

const emit = defineEmits<{
  updateField: [index: number, patch: Partial<ProgramItem>]
  updateParam: [index: number, key: string, value: unknown]
}>()
</script>

<template>
  <div v-if="!props.item" class="flex h-48 items-center justify-center rounded-xl border border-dashed border-nanhu-border text-xs text-nanhu-ink-subtle">
    请在中间时间轴或步骤列表中点击选择一个节点
  </div>

  <div v-else class="space-y-3.5 text-[13px]">
    <div class="rounded-xl border border-nanhu-border bg-white p-3 space-y-3">
      <div>
        <label class="block text-xs font-semibold text-nanhu-jade">步骤名称</label>
        <input
          :value="props.item.label || ''"
          type="text"
          :disabled="props.disabled"
          class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-2 text-[13px] focus:border-nanhu-gold focus:outline-none"
          @input="emit('updateField', props.index, { label: ($event.target as HTMLInputElement).value })"
        />
      </div>

      <div class="grid grid-cols-2 gap-2.5">
        <div>
          <label class="block text-xs font-semibold text-nanhu-jade">起始偏移 (秒)</label>
          <input
            :value="props.item.offset_sec"
            type="number"
            min="0"
            step="0.5"
            :disabled="props.disabled"
            class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-2 text-[13px] tabular-nums focus:border-nanhu-gold focus:outline-none"
            @input="
              emit('updateField', props.index, {
                offset_sec: Math.max(0, Number(($event.target as HTMLInputElement).value) || 0)
              })
            "
          />
        </div>
        <div>
          <label class="block text-xs font-semibold text-nanhu-jade">持续时长 (秒)</label>
          <input
            :value="props.item.duration_sec"
            type="number"
            min="0.5"
            step="0.5"
            :disabled="props.disabled"
            class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-2 text-[13px] tabular-nums focus:border-nanhu-gold focus:outline-none"
            @input="
              emit('updateField', props.index, {
                duration_sec: Math.max(0.5, Number(($event.target as HTMLInputElement).value) || 0.5)
              })
            "
          />
        </div>
      </div>
    </div>

    <!-- Type-specific parameters -->
    <div v-if="props.item.type === 'speech'" class="rounded-xl border border-nanhu-border bg-white p-3 space-y-3">
      <div>
        <label class="block text-xs font-semibold text-nanhu-jade">语音播报主持词</label>
        <textarea
          :value="(props.item.params.text as string) || ''"
          rows="3"
          :disabled="props.disabled"
          class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-2 text-[13px] leading-relaxed focus:border-nanhu-gold focus:outline-none"
          @input="emit('updateParam', props.index, 'text', ($event.target as HTMLTextAreaElement).value)"
        />
      </div>

      <div class="grid grid-cols-2 gap-2.5">
        <div>
          <label class="block text-xs font-semibold text-nanhu-jade">播报语种</label>
          <select
            :value="(props.item.params.lang as string) || 'zh'"
            :disabled="props.disabled"
            class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
            @change="emit('updateParam', props.index, 'lang', ($event.target as HTMLSelectElement).value)"
          >
            <option value="zh">中文</option>
            <option value="en">英文</option>
            <option value="ja">日文</option>
            <option value="ko">韩文</option>
          </select>
        </div>
        <div>
          <label class="block text-xs font-semibold text-nanhu-jade">播报语速</label>
          <input
            :value="(props.item.params.speed as number) ?? 1.0"
            type="number"
            min="0.6"
            max="1.5"
            step="0.1"
            :disabled="props.disabled"
            class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-2 text-[13px] tabular-nums focus:border-nanhu-gold focus:outline-none"
            @input="emit('updateParam', props.index, 'speed', Number(($event.target as HTMLInputElement).value) || 1.0)"
          />
        </div>
      </div>

      <div>
        <label class="block text-xs font-semibold text-nanhu-jade">大屏同步字幕</label>
        <input
          :value="(props.item.params.screen_subtitle as string) || ''"
          type="text"
          :disabled="props.disabled"
          class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-2 text-[13px] focus:border-nanhu-gold focus:outline-none"
          placeholder="留空则默认同步主持词文本"
          @input="emit('updateParam', props.index, 'screen_subtitle', ($event.target as HTMLInputElement).value)"
        />
      </div>
    </div>

    <div v-else-if="props.item.type === 'expression'" class="rounded-xl border border-nanhu-border bg-white p-3">
      <label class="block text-xs font-semibold text-nanhu-jade">表情选择</label>
      <select
        :value="(props.item.params.expression_id as string) || 'welcome'"
        :disabled="props.disabled"
        class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-2 text-xs focus:border-nanhu-gold focus:outline-none"
        @change="emit('updateParam', props.index, 'expression_id', ($event.target as HTMLSelectElement).value)"
      >
        <option v-for="opt in EXPRESSION_OPTIONS" :key="opt.value" :value="opt.value">
          {{ opt.label }}
        </option>
      </select>
    </div>

    <div v-else-if="props.item.type === 'gesture'" class="rounded-xl border border-nanhu-border bg-white p-3">
      <label class="block text-xs font-semibold text-nanhu-jade">礼仪动作</label>
      <select
        :value="(props.item.params.action_id as string) || 'wave_hands'"
        :disabled="props.disabled"
        class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-2 text-xs focus:border-nanhu-gold focus:outline-none"
        @change="emit('updateParam', props.index, 'action_id', ($event.target as HTMLSelectElement).value)"
      >
        <option v-for="opt in GESTURE_OPTIONS" :key="opt.value" :value="opt.value">
          {{ opt.label }}
        </option>
      </select>
    </div>

    <div v-else-if="props.item.type === 'dance'" class="rounded-xl border border-nanhu-border bg-white p-3 space-y-3">
      <div>
        <label class="block text-xs font-semibold text-nanhu-jade">舞蹈曲目</label>
        <select
          :value="(props.item.params.dance_id as string) || 'wedding_celebration_01'"
          :disabled="props.disabled"
          class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-2 text-xs focus:border-nanhu-gold focus:outline-none"
          @change="emit('updateParam', props.index, 'dance_id', ($event.target as HTMLSelectElement).value)"
        >
          <option v-for="opt in DANCE_OPTIONS" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>
      </div>
      <div class="flex items-start gap-2 rounded-xl border border-emerald-200 bg-emerald-50/80 px-3 py-2 text-xs font-medium text-emerald-900">
        <ShieldCheck class="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
        <span>起舞前强制执行 2 米安全净空检测（系统安全策略已锁定开启）</span>
      </div>
    </div>

    <div v-else-if="props.item.type === 'countdown_photo'" class="rounded-xl border border-nanhu-border bg-white p-3 space-y-3">
      <div class="grid grid-cols-2 gap-2.5">
        <div>
          <label class="block text-xs font-semibold text-nanhu-jade">倒计时秒数</label>
          <input
            :value="(props.item.params.countdown_sec as number) ?? 3"
            type="number"
            min="1"
            max="10"
            :disabled="props.disabled"
            class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-2 text-[13px] tabular-nums focus:border-nanhu-gold focus:outline-none"
            @input="
              emit(
                'updateParam',
                props.index,
                'countdown_sec',
                Math.max(1, Number(($event.target as HTMLInputElement).value) || 3)
              )
            "
          />
        </div>
        <div>
          <label class="block text-xs font-semibold text-nanhu-jade">合影姿势</label>
          <select
            :value="(props.item.params.pose_action_id as string) || 'photo_pose'"
            :disabled="props.disabled"
            class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
            @change="emit('updateParam', props.index, 'pose_action_id', ($event.target as HTMLSelectElement).value)"
          >
            <option v-for="opt in GESTURE_OPTIONS" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
        </div>
      </div>

      <div>
        <label class="block text-xs font-semibold text-nanhu-jade">大屏合影引导语</label>
        <textarea
          :value="(props.item.params.prompt_text as string) || ''"
          rows="2"
          :disabled="props.disabled"
          class="mt-1.5 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-2 text-[13px] leading-relaxed focus:border-nanhu-gold focus:outline-none"
          @input="emit('updateParam', props.index, 'prompt_text', ($event.target as HTMLTextAreaElement).value)"
        />
      </div>
    </div>
  </div>
</template>