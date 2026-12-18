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
  selectedIndex: number
  activeItemIndex: number | null
  disabled?: boolean
}>()

const emit = defineEmits<{
  'update:items': [items: ProgramItem[]]
  select: [index: number, openInspector?: boolean]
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
      label: '迎宾舞蹈',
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
  emit('select', list.length - 1)
}

function removeItem(idx: number) {
  if (props.items.length <= 1) return
  const list = cloneItems()
  list.splice(idx, 1)
  const next = reindexAndRecalcOffsets(list)
  emit('update:items', next)
  const selected = idx < props.selectedIndex ? props.selectedIndex - 1 : props.selectedIndex
  emit('select', Math.min(selected, next.length - 1), false)
}

function moveItem(from: number, to: number) {
  if (to < 0 || to >= props.items.length || from === to) return
  const list = cloneItems()
  const [moved] = list.splice(from, 1)
  list.splice(to, 0, moved)
  emit('update:items', reindexAndRecalcOffsets(list))
  emit('select', to, false)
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

function summarizeItem(item: ProgramItem): string {
  if (item.type === 'speech') {
    const txt = String(item.params?.text || '').trim()
    return txt ? `“${txt}”` : '未填写主持词'
  }
  if (item.type === 'expression') {
    const found = EXPRESSION_OPTIONS.find((o) => o.value === item.params?.expression_id)
    return found ? `表情：${found.label}` : '表情切换'
  }
  if (item.type === 'gesture') {
    const found = GESTURE_OPTIONS.find((o) => o.value === item.params?.action_id)
    return found ? `动作：${found.label}` : '礼仪动作'
  }
  if (item.type === 'dance') {
    const found = DANCE_OPTIONS.find((o) => o.value === item.params?.dance_id)
    return found ? `${found.label} · 强制 2m 净空` : '舞蹈演出 · 强制 2m 净空'
  }
  const sec = Number(item.params?.countdown_sec ?? 3)
  return `${sec} 秒倒计时 · ${String(item.params?.prompt_text || '嘉宾合影留念')}`
}

function nodeMeta(type: ProgramItem['type']) {
  switch (type) {
    case 'speech':
      return { name: '主持词', color: 'bg-[#2d6a87]', badge: 'bg-sky-50 text-[#2d6a87] border border-sky-200', icon: MessageSquareText }
    case 'expression':
      return { name: '表情', color: 'bg-[#6c567b]', badge: 'bg-purple-50 text-[#6c567b] border border-purple-200', icon: Smile }
    case 'gesture':
      return { name: '礼仪', color: 'bg-[#2f7a5e]', badge: 'bg-nanhu-mist text-nanhu-jade border border-nanhu-celadon', icon: Hand }
    case 'dance':
      return { name: '舞蹈', color: 'bg-[#916522]', badge: 'bg-nanhu-gold-wash text-nanhu-gold-dark border border-nanhu-gold/40', icon: Music2 }
    case 'countdown_photo':
      return { name: '合影', color: 'bg-[#b94a48]', badge: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar border border-nanhu-cinnabar/30', icon: Camera }
  }
}
</script>

<template>
  <div class="flex min-h-0 flex-1 flex-col space-y-3">
    <!-- Visual Horizontal Timeline Track -->
    <div class="shrink-0 rounded-xl border border-nanhu-border bg-white p-3">
      <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
        <span class="font-semibold text-nanhu-jade">
          时间轴 · {{ totalDuration.toFixed(1) }} 秒
        </span>
        <button
          type="button"
          class="inline-flex items-center gap-1 rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1 text-xs font-medium text-nanhu-jade hover:border-nanhu-gold hover:bg-nanhu-gold-wash/40 disabled:opacity-50"
          :disabled="props.disabled"
          @click="handleAutoReflow"
        >
          <Sparkles class="h-3 w-3 text-nanhu-gold-dark" />
          自动顺延
        </button>
      </div>

      <div class="mt-2.5 flex min-h-[2.75rem] w-full gap-1.5 overflow-x-auto rounded-xl border border-nanhu-border bg-nanhu-paper p-1">
        <button
          v-for="(item, idx) in props.items"
          :key="item.item_id"
          type="button"
          class="flex min-w-[4.25rem] basis-0 items-center justify-center whitespace-nowrap rounded-md px-1 text-xs font-semibold text-white transition-colors"
          :aria-pressed="props.selectedIndex === idx"
          :class="[
            nodeMeta(item.type).color,
            props.activeItemIndex === idx
              ? 'ring-2 ring-nanhu-cinnabar ring-offset-1 animate-pulse'
              : props.selectedIndex === idx
                ? 'ring-2 ring-nanhu-jade ring-offset-1'
                : 'hover:brightness-110'
          ]"
          :style="{ flexGrow: Math.max(0.5, Number(item.duration_sec) || 1) }"
          :title="`${item.label || nodeMeta(item.type).name} (${item.offset_sec}s ~ ${(Number(item.offset_sec) + Number(item.duration_sec)).toFixed(1)}s)`"
          @click="emit('select', idx)"
        >
          <span>{{ idx + 1 }} {{ nodeMeta(item.type).name }}</span>
        </button>
      </div>
    </div>

    <!-- Add Node Toolbar -->
    <div class="flex shrink-0 flex-wrap items-center gap-1.5">
      <span class="text-xs font-semibold text-nanhu-ink-muted">添加步骤</span>
      <button
        type="button"
        class="rounded-lg border border-sky-200 bg-sky-50 px-2 py-1 text-xs font-medium text-[#2d6a87] hover:bg-sky-100 disabled:opacity-50"
        :disabled="props.disabled"
        @click="addItem('speech')"
      >
        + 主持词
      </button>
      <button
        type="button"
        class="rounded-lg border border-purple-200 bg-purple-50 px-2 py-1 text-xs font-medium text-[#6c567b] hover:bg-purple-100 disabled:opacity-50"
        :disabled="props.disabled"
        @click="addItem('expression')"
      >
        + 表情
      </button>
      <button
        type="button"
        class="rounded-lg border border-nanhu-celadon bg-nanhu-mist px-2 py-1 text-xs font-medium text-nanhu-jade hover:bg-nanhu-celadon/60 disabled:opacity-50"
        :disabled="props.disabled"
        @click="addItem('gesture')"
      >
        + 礼仪
      </button>
      <button
        type="button"
        class="inline-flex items-center gap-1 rounded-lg border border-nanhu-gold/50 bg-nanhu-gold-wash px-2 py-1 text-xs font-semibold text-nanhu-gold-dark hover:bg-nanhu-gold/25 disabled:opacity-50"
        :disabled="props.disabled"
        @click="addItem('dance')"
      >
        <ShieldCheck class="h-3 w-3 text-nanhu-gold-dark" />
        + 舞蹈 · 2m 净空
      </button>
      <button
        type="button"
        class="rounded-lg border border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash px-2 py-1 text-xs font-medium text-nanhu-cinnabar hover:bg-red-100/80 disabled:opacity-50"
        :disabled="props.disabled"
        @click="addItem('countdown_photo')"
      >
        + 合影
      </button>
    </div>

    <!-- Compact Draggable Step List -->
    <div class="min-h-0 flex-1 space-y-2 overflow-y-auto p-0.5">
      <div
        v-for="(item, idx) in props.items"
        :key="item.item_id"
        :draggable="!props.disabled"
        class="flex cursor-pointer items-center justify-between gap-1 rounded-xl border px-2 py-2.5 transition sm:gap-2 sm:px-3"
        :class="[
          props.activeItemIndex === idx
            ? 'border-nanhu-cinnabar ring-2 ring-nanhu-cinnabar/20 bg-nanhu-cinnabar-wash/30'
            : props.selectedIndex === idx
              ? 'border-nanhu-gold bg-nanhu-gold-wash/45 ring-1 ring-nanhu-gold/30'
              : dragOverIdx === idx
                ? 'border-nanhu-gold/70 bg-nanhu-gold-wash/20'
                : 'border-nanhu-border hover:border-nanhu-gold/50'
        ]"
        @click="emit('select', idx)"
        @dragstart="onDragStart(idx)"
        @dragover.prevent="onDragOver(idx)"
        @drop.prevent="onDrop(idx)"
        @dragend="onDragEnd"
      >
        <div class="flex min-w-0 items-center gap-1.5 sm:gap-2.5">
          <span class="hidden cursor-grab text-nanhu-ink-subtle sm:block hover:text-nanhu-jade" title="拖拽调整顺序" @click.stop>
            <GripVertical class="h-4 w-4" />
          </span>

          <span
            class="inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-1 text-xs font-semibold"
            :class="nodeMeta(item.type).badge"
          >
            <component :is="nodeMeta(item.type).icon" class="hidden h-3.5 w-3.5 sm:block" />
            {{ idx + 1 }}. {{ nodeMeta(item.type).name }}
          </span>

          <div class="min-w-0">
            <div class="flex items-center gap-2">
              <p class="break-words text-[13px] font-semibold text-nanhu-jade">
                {{ item.label || nodeMeta(item.type).name }}
              </p>
              <span
                v-if="item.type === 'dance'"
                class="hidden shrink-0 xl:inline-flex items-center gap-0.5 rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700"
              >
                <ShieldCheck class="h-3 w-3" />
                2m 净空
              </span>
              <span
                v-if="props.activeItemIndex === idx"
                class="rounded-full bg-nanhu-cinnabar px-1.5 py-0.5 text-[10px] font-bold text-white animate-pulse shrink-0"
              >
                执行中
              </span>
            </div>
            <p class="mt-0.5 truncate text-xs text-nanhu-ink-muted">
              <span class="tabular-nums font-medium text-nanhu-gold-dark">
                {{ Number(item.offset_sec).toFixed(1) }}s – {{ (Number(item.offset_sec) + Number(item.duration_sec)).toFixed(1) }}s
              </span>
              · {{ summarizeItem(item) }}
            </p>
          </div>
        </div>

        <div class="flex shrink-0 items-center gap-0.5" @click.stop>
          <button
            type="button"
            class="rounded-md p-1.5 text-nanhu-ink-muted hover:bg-nanhu-mist hover:text-nanhu-jade disabled:opacity-35"
            title="上移"
            :disabled="props.disabled || idx === 0"
            @click="moveItem(idx, idx - 1)"
          >
            <ArrowUp class="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            class="rounded-md p-1.5 text-nanhu-ink-muted hover:bg-nanhu-mist hover:text-nanhu-jade disabled:opacity-35"
            title="下移"
            :disabled="props.disabled || idx === props.items.length - 1"
            @click="moveItem(idx, idx + 1)"
          >
            <ArrowDown class="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            class="rounded-md p-1.5 text-nanhu-ink-muted hover:bg-nanhu-cinnabar-wash hover:text-nanhu-cinnabar disabled:opacity-35"
            title="删除步骤"
            :disabled="props.disabled || props.items.length <= 1"
            @click="removeItem(idx)"
          >
            <Trash2 class="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
