<script setup lang="ts">
import {
  ArrowDown,
  ArrowUp,
  Camera,
  GripVertical,
  Hand,
  MessageSquareText,
  Music2,
  ShieldCheck,
  Smile,
  Sparkles,
  Trash2
} from 'lucide-vue-next'
import { computed, ref } from 'vue'
import { DANCE_OPTIONS, EXPRESSION_OPTIONS, GESTURE_OPTIONS } from '@/data/programTemplates'
import type { ProgramItem } from '@/types/api'

const props = defineProps<{
  items: ProgramItem[]
  activeItemIndex: number | null
  disabled?: boolean
}>()

const emit = defineEmits<{
  'update:items': [items: ProgramItem[]]
}>()

const dragSourceIdx = ref<number | null>(null)
const dragOverIdx = ref<number | null>(null)

const totalDuration = computed(() => {
  if (props.items.length === 0) return 1
  return Math.max(
    1,
    props.items.reduce((acc, it) => Math.max(acc, Number(it.offset_sec) + Number(it.duration_sec)), 0)
  )
})

function cloneItems(): ProgramItem[] {
  return props.items.map((it) => ({
    ...it,
    params: { ...(it.params || {}) }
  }))
}

function reindexAndRecalcOffsets(list: ProgramItem[]): ProgramItem[] {
  let cursor = 0
  return list.map((it, idx) => {
    const dur = Math.max(0.5, Number(it.duration_sec) || 1)
    const updated: ProgramItem = {
      ...it,
      order: idx,
      offset_sec: Number(cursor.toFixed(1)),
      duration_sec: dur
    }
    cursor += dur
    return updated
  })
}

function handleAutoReflow() {
  emit('update:items', reindexAndRecalcOffsets(cloneItems()))
}

function addItem(type: ProgramItem['type']) {
  const list = cloneItems()
  const idx = list.length
  const nextOffset =
    list.length === 0
      ? 0
      : Number(
          (
            Number(list[list.length - 1].offset_sec) + Number(list[list.length - 1].duration_sec)
          ).toFixed(1)
        )

  const defaults: Record<ProgramItem['type'], { label: string; duration: number; params: Record<string, unknown> }> = {
    speech: {
      label: '主持词播报',
      duration: 2.0,
      params: { text: '欢迎各位宾客光临嘉兴南湖雷迪森酒店！', lang: 'zh', speed: 1.0, screen_subtitle: '欢迎莅临嘉兴南湖雷迪森酒店！' }
    },
    expression: {
      label: '表情切换',
      duration: 1.0,
      params: { expression_id: 'welcome' }
    },
    gesture: {
      label: '礼仪动作',
      duration: 1.5,
      params: { action_id: 'wave_hands' }
    },
    dance: {
      label: '迎宾舞蹈（2m 净空保护）',
      duration: 3.0,
      params: { dance_id: 'wedding_celebration_01', require_clearance_2m: true }
    },
    countdown_photo: {
      label: '3-2-1 倒计时合影',
      duration: 3.0,
      params: { countdown_sec: 3, prompt_text: '请大家看镜头微笑，3-2-1 合影！', pose_action_id: 'photo_pose' }
    }
  }

  const preset = defaults[type]
  list.push({
    item_id: `item_${Date.now().toString(36)}_${idx}`,
    order: idx,
    offset_sec: nextOffset,
    duration_sec: preset.duration,
    type,
    label: preset.label,
    params: { ...preset.params }
  })
  emit('update:items', list)
}

function removeItem(idx: number) {
  if (props.items.length <= 1) return
  const list = cloneItems()
  list.splice(idx, 1)
  emit('update:items', reindexAndRecalcOffsets(list))
}

function moveItem(from: number, to: number) {
  if (to < 0 || to >= props.items.length || from === to) return
  const list = cloneItems()
  const [moved] = list.splice(from, 1)
  list.splice(to, 0, moved)
  emit('update:items', reindexAndRecalcOffsets(list))
}

function onDragStart(idx: number) {
  if (props.disabled) return
  dragSourceIdx.value = idx
}

function onDragOver(idx: number) {
  if (props.disabled) return
  dragOverIdx.value = idx
}

function onDrop(targetIdx: number) {
  if (props.disabled || dragSourceIdx.value === null) return
  moveItem(dragSourceIdx.value, targetIdx)
  dragSourceIdx.value = null
  dragOverIdx.value = null
}

function onDragEnd() {
  dragSourceIdx.value = null
  dragOverIdx.value = null
}

function updateItemField(idx: number, patch: Partial<ProgramItem>) {
  const list = cloneItems()
  list[idx] = { ...list[idx], ...patch }
  emit('update:items', list)
}

function updateItemParam(idx: number, key: string, value: unknown) {
  const list = cloneItems()
  list[idx] = {
    ...list[idx],
    params: {
      ...(list[idx].params || {}),
      [key]: value
    }
  }
  emit('update:items', list)
}

function nodeMeta(type: ProgramItem['type']) {
  switch (type) {
    case 'speech':
      return { name: '主持词播报', color: 'bg-[#2d6a87]', badge: 'bg-sky-50 text-[#2d6a87] border border-sky-200', icon: MessageSquareText }
    case 'expression':
      return { name: '表情控制', color: 'bg-[#6c567b]', badge: 'bg-purple-50 text-[#6c567b] border border-purple-200', icon: Smile }
    case 'gesture':
      return { name: '礼仪动作', color: 'bg-[#2f7a5e]', badge: 'bg-nanhu-mist text-nanhu-jade border border-nanhu-celadon', icon: Hand }
    case 'dance':
      return { name: '舞蹈演出', color: 'bg-[#c49a52]', badge: 'bg-nanhu-gold-wash text-nanhu-gold-dark border border-nanhu-gold/40', icon: Music2 }
    case 'countdown_photo':
      return { name: '倒计时合影', color: 'bg-[#b94a48]', badge: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border border-nanhu-cinnabar/30', icon: Camera }
  }
}
</script>

<template>
  <div class="space-y-4">
    <!-- Visual Horizontal Timeline Track -->
    <div class="rounded-2xl border border-nanhu-border bg-white p-3.5">
      <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
        <span class="font-semibold text-nanhu-jade">
          时间轴预览（总时长 {{ totalDuration.toFixed(1) }} s · 支持拖拽下方卡片排序）
        </span>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1 text-[11px] font-medium text-nanhu-jade hover:border-nanhu-gold hover:bg-nanhu-gold-wash/40 disabled:opacity-50"
          :disabled="props.disabled"
          @click="handleAutoReflow"
        >
          <Sparkles class="h-3 w-3 text-nanhu-gold-dark" />
          自动重排时间偏移
        </button>
      </div>

      <div class="mt-3 flex min-h-[2.75rem] w-full gap-1 overflow-hidden rounded-xl border border-nanhu-border bg-nanhu-paper p-1">
        <div
          v-for="(item, idx) in props.items"
          :key="item.item_id"
          class="flex min-w-[2.5rem] items-center justify-center truncate rounded-lg px-2 text-[11px] font-semibold text-white transition-all"
          :class="[
            nodeMeta(item.type).color,
            props.activeItemIndex === idx ? 'ring-2 ring-nanhu-cinnabar ring-offset-1 animate-pulse scale-[1.02]' : ''
          ]"
          :style="{ flexGrow: Math.max(0.5, Number(item.duration_sec) || 1) }"
          :title="`${item.label || nodeMeta(item.type).name} (${item.offset_sec}s ~ ${(Number(item.offset_sec) + Number(item.duration_sec)).toFixed(1)}s)`"
        >
          <span class="truncate">{{ idx + 1 }}. {{ item.label || nodeMeta(item.type).name }}</span>
        </div>
      </div>
    </div>

    <!-- Add Node Toolbar -->
    <div class="flex flex-wrap items-center gap-2">
      <span class="text-xs font-semibold text-nanhu-ink-muted">添加节点：</span>
      <button
        type="button"
        class="rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-1.5 text-xs font-medium text-[#2d6a87] hover:bg-sky-100 disabled:opacity-50"
        :disabled="props.disabled"
        @click="addItem('speech')"
      >
        + 主持词
      </button>
      <button
        type="button"
        class="rounded-lg border border-purple-200 bg-purple-50 px-2.5 py-1.5 text-xs font-medium text-[#6c567b] hover:bg-purple-100 disabled:opacity-50"
        :disabled="props.disabled"
        @click="addItem('expression')"
      >
        + 表情
      </button>
      <button
        type="button"
        class="rounded-lg border border-nanhu-celadon bg-nanhu-mist px-2.5 py-1.5 text-xs font-medium text-nanhu-jade hover:bg-nanhu-celadon/60 disabled:opacity-50"
        :disabled="props.disabled"
        @click="addItem('gesture')"
      >
        + 礼仪动作
      </button>
      <button
        type="button"
        class="inline-flex items-center gap-1 rounded-lg border border-nanhu-gold/50 bg-nanhu-gold-wash px-2.5 py-1.5 text-xs font-semibold text-nanhu-gold-dark hover:bg-nanhu-gold/25 disabled:opacity-50"
        :disabled="props.disabled"
        @click="addItem('dance')"
      >
        <ShieldCheck class="h-3.5 w-3.5 text-nanhu-gold-dark" />
        + 舞蹈（2m净空）
      </button>
      <button
        type="button"
        class="rounded-lg border border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash px-2.5 py-1.5 text-xs font-medium text-nanhu-cinnabar hover:bg-red-100/80 disabled:opacity-50"
        :disabled="props.disabled"
        @click="addItem('countdown_photo')"
      >
        + 倒计时合影
      </button>
    </div>

    <!-- Draggable Node Cards -->
    <div class="space-y-3">
      <div
        v-for="(item, idx) in props.items"
        :key="item.item_id"
        :draggable="!props.disabled"
        class="rounded-2xl border bg-white p-4 shadow-sm transition"
        :class="[
          props.activeItemIndex === idx
            ? 'border-nanhu-cinnabar ring-2 ring-nanhu-cinnabar/20 bg-nanhu-cinnabar-wash/30'
            : dragOverIdx === idx
              ? 'border-nanhu-gold ring-2 ring-nanhu-gold/30'
              : 'border-nanhu-border'
        ]"
        @dragstart="onDragStart(idx)"
        @dragover.prevent="onDragOver(idx)"
        @drop.prevent="onDrop(idx)"
        @dragend="onDragEnd"
      >
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex flex-wrap items-center gap-2">
            <span class="cursor-grab text-nanhu-ink-subtle hover:text-nanhu-jade" title="拖拽调整顺序">
              <GripVertical class="h-4 w-4" />
            </span>
            <span
              class="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
              :class="nodeMeta(item.type).badge"
            >
              <component :is="nodeMeta(item.type).icon" class="h-3 w-3" />
              {{ idx + 1 }}. {{ nodeMeta(item.type).name }}
            </span>

            <!-- Mandatory 2m Clearance Badge on Dance Nodes -->
            <span
              v-if="item.type === 'dance'"
              class="inline-flex items-center gap-1 rounded-full border border-emerald-300 bg-emerald-50 px-2.5 py-0.5 text-[11px] font-bold text-emerald-800"
            >
              <ShieldCheck class="h-3.5 w-3.5 text-emerald-600" />
              2米净空检测（强制安全门控）
            </span>

            <span
              v-if="props.activeItemIndex === idx"
              class="rounded-full bg-nanhu-cinnabar px-2 py-0.5 text-[10px] font-bold text-white animate-pulse"
            >
              正在执行
            </span>
          </div>

          <div class="flex items-center gap-1">
            <button
              type="button"
              class="rounded-lg p-1 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade disabled:opacity-40"
              title="上移"
              :disabled="props.disabled || idx === 0"
              @click="moveItem(idx, idx - 1)"
            >
              <ArrowUp class="h-4 w-4" />
            </button>
            <button
              type="button"
              class="rounded-lg p-1 text-nanhu-ink-subtle hover:bg-nanhu-mist hover:text-nanhu-jade disabled:opacity-40"
              title="下移"
              :disabled="props.disabled || idx === props.items.length - 1"
              @click="moveItem(idx, idx + 1)"
            >
              <ArrowDown class="h-4 w-4" />
            </button>
            <button
              type="button"
              class="rounded-lg p-1 text-nanhu-ink-subtle hover:bg-nanhu-cinnabar-wash hover:text-nanhu-cinnabar disabled:opacity-40"
              title="删除节点"
              :disabled="props.disabled || props.items.length <= 1"
              @click="removeItem(idx)"
            >
              <Trash2 class="h-4 w-4" />
            </button>
          </div>
        </div>

        <!-- Common timing & label -->
        <div class="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-12">
          <div class="sm:col-span-6">
            <label class="block text-[11px] font-medium text-nanhu-ink-muted">节点名称</label>
            <input
              :value="item.label || ''"
              type="text"
              :disabled="props.disabled"
              class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
              @input="updateItemField(idx, { label: ($event.target as HTMLInputElement).value })"
            />
          </div>
          <div class="sm:col-span-3">
            <label class="block text-[11px] font-medium text-nanhu-ink-muted">起始偏移 (s)</label>
            <input
              :value="item.offset_sec"
              type="number"
              min="0"
              step="0.5"
              :disabled="props.disabled"
              class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs tabular-nums focus:border-nanhu-gold focus:outline-none"
              @input="updateItemField(idx, { offset_sec: Math.max(0, Number(($event.target as HTMLInputElement).value) || 0) })"
            />
          </div>
          <div class="sm:col-span-3">
            <label class="block text-[11px] font-medium text-nanhu-ink-muted">持续时长 (s)</label>
            <input
              :value="item.duration_sec"
              type="number"
              min="0.5"
              step="0.5"
              :disabled="props.disabled"
              class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs tabular-nums focus:border-nanhu-gold focus:outline-none"
              @input="updateItemField(idx, { duration_sec: Math.max(0.5, Number(($event.target as HTMLInputElement).value) || 0.5) })"
            />
          </div>
        </div>

        <!-- Type-specific parameters -->
        <div v-if="item.type === 'speech'" class="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-12">
          <div class="sm:col-span-8">
            <label class="block text-[11px] font-medium text-nanhu-ink-muted">语音播报主持词</label>
            <input
              :value="(item.params.text as string) || ''"
              type="text"
              :disabled="props.disabled"
              class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
              @input="updateItemParam(idx, 'text', ($event.target as HTMLInputElement).value)"
            />
          </div>
          <div class="sm:col-span-2">
            <label class="block text-[11px] font-medium text-nanhu-ink-muted">语种</label>
            <select
              :value="(item.params.lang as string) || 'zh'"
              :disabled="props.disabled"
              class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
              @change="updateItemParam(idx, 'lang', ($event.target as HTMLSelectElement).value)"
            >
              <option value="zh">中文 (zh)</option>
              <option value="en">英文 (en)</option>
              <option value="ja">日文 (ja)</option>
              <option value="ko">韩文 (ko)</option>
            </select>
          </div>
          <div class="sm:col-span-2">
            <label class="block text-[11px] font-medium text-nanhu-ink-muted">语速</label>
            <input
              :value="(item.params.speed as number) ?? 1.0"
              type="number"
              min="0.6"
              max="1.5"
              step="0.1"
              :disabled="props.disabled"
              class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2 py-1.5 text-xs tabular-nums focus:border-nanhu-gold focus:outline-none"
              @input="updateItemParam(idx, 'speed', Number(($event.target as HTMLInputElement).value) || 1.0)"
            />
          </div>
          <div class="sm:col-span-12">
            <label class="block text-[11px] font-medium text-nanhu-ink-muted">/screen 同步大字幕</label>
            <input
              :value="(item.params.screen_subtitle as string) || ''"
              type="text"
              :disabled="props.disabled"
              class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
              placeholder="留空则默认使用主持词文本"
              @input="updateItemParam(idx, 'screen_subtitle', ($event.target as HTMLInputElement).value)"
            />
          </div>
        </div>

        <div v-else-if="item.type === 'expression'" class="mt-3">
          <label class="block text-[11px] font-medium text-nanhu-ink-muted">标准表情 (expression_id)</label>
          <select
            :value="(item.params.expression_id as string) || 'welcome'"
            :disabled="props.disabled"
            class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none sm:max-w-xs"
            @change="updateItemParam(idx, 'expression_id', ($event.target as HTMLSelectElement).value)"
          >
            <option v-for="opt in EXPRESSION_OPTIONS" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
        </div>

        <div v-else-if="item.type === 'gesture'" class="mt-3">
          <label class="block text-[11px] font-medium text-nanhu-ink-muted">标准礼仪动作 (action_id)</label>
          <select
            :value="(item.params.action_id as string) || 'wave_hands'"
            :disabled="props.disabled"
            class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none sm:max-w-xs"
            @change="updateItemParam(idx, 'action_id', ($event.target as HTMLSelectElement).value)"
          >
            <option v-for="opt in GESTURE_OPTIONS" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
        </div>

        <div v-else-if="item.type === 'dance'" class="mt-3 flex flex-wrap items-center gap-4">
          <div class="min-w-[220px] flex-1">
            <label class="block text-[11px] font-medium text-nanhu-ink-muted">舞蹈曲目 (dance_id)</label>
            <select
              :value="(item.params.dance_id as string) || 'wedding_celebration_01'"
              :disabled="props.disabled"
              class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
              @change="updateItemParam(idx, 'dance_id', ($event.target as HTMLSelectElement).value)"
            >
              <option v-for="opt in DANCE_OPTIONS" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
          </div>
          <label class="mt-4 inline-flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50/70 px-3 py-1.5 text-xs font-medium text-emerald-900">
            <input
              type="checkbox"
              :checked="item.params.require_clearance_2m !== false"
              disabled
              class="rounded text-emerald-600"
            />
            起舞前强制校验 2m 净空（安全策略锁定开启）
          </label>
        </div>

        <div v-else-if="item.type === 'countdown_photo'" class="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-12">
          <div class="sm:col-span-3">
            <label class="block text-[11px] font-medium text-nanhu-ink-muted">倒计时秒数</label>
            <input
              :value="(item.params.countdown_sec as number) ?? 3"
              type="number"
              min="1"
              max="10"
              :disabled="props.disabled"
              class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs tabular-nums focus:border-nanhu-gold focus:outline-none"
              @input="updateItemParam(idx, 'countdown_sec', Math.max(1, Number(($event.target as HTMLInputElement).value) || 3))"
            />
          </div>
          <div class="sm:col-span-3">
            <label class="block text-[11px] font-medium text-nanhu-ink-muted">合影姿势</label>
            <select
              :value="(item.params.pose_action_id as string) || 'photo_pose'"
              :disabled="props.disabled"
              class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
              @change="updateItemParam(idx, 'pose_action_id', ($event.target as HTMLSelectElement).value)"
            >
              <option v-for="opt in GESTURE_OPTIONS" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
          </div>
          <div class="sm:col-span-6">
            <label class="block text-[11px] font-medium text-nanhu-ink-muted">合影提示语</label>
            <input
              :value="(item.params.prompt_text as string) || ''"
              type="text"
              :disabled="props.disabled"
              class="mt-1 w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs focus:border-nanhu-gold focus:outline-none"
              @input="updateItemParam(idx, 'prompt_text', ($event.target as HTMLInputElement).value)"
            />
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
