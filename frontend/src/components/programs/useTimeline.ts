import { computed, ref, shallowRef } from 'vue'
import type { ProgramDraft, ProgramItem, ProgramItemType } from '@/services/api'
import { newStep } from './steps'

type Frame = { draft: ProgramDraft; index: number }

/** Immutable frames keep edits isolated from the list and allow a single undo for a typing burst. */
export function useTimeline(initial: ProgramDraft) {
  const draft = shallowRef(initial)
  const index = ref(0)
  const current = computed(() => draft.value.items[index.value])
  const past = shallowRef<Frame[]>([])
  const future = shallowRef<Frame[]>([])
  const dirty = computed(() => JSON.stringify(draft.value) !== JSON.stringify(initial))
  const frame = () => ({ draft: draft.value, index: index.value })
  let lastKey = ''
  let lastAt = 0
  function restore(next: Frame) {
    lastKey = ''
    draft.value = next.draft
    index.value = next.index
  }
  function edit(value: ProgramDraft, at: number, key = '') {
    if (value.items.reduce((n, item) => n + (item.layers?.length ?? 1), 0) > 60) return
    const now = Date.now()
    if (!key || key !== lastKey || now - lastAt > 900) past.value = [...past.value.slice(-79), frame()]
    future.value = []
    lastKey = key
    lastAt = now
    draft.value = value
    index.value = Math.max(0, Math.min(at, value.items.length - 1))
  }
  function undo() {
    if (!past.value.length) return
    future.value = [...future.value, frame()]
    restore(past.value[past.value.length - 1])
    past.value = past.value.slice(0, -1)
  }
  function redo() {
    if (!future.value.length) return
    past.value = [...past.value, frame()]
    restore(future.value[future.value.length - 1])
    future.value = future.value.slice(0, -1)
  }
  function select(at: number) {
    if (!draft.value.items[at]) return
    lastKey = ''
    index.value = at
  }
  function patchTitle(key: 'name' | 'description' | 'theme', value: string) {
    edit({ ...draft.value, [key]: value }, index.value, key === 'theme' ? '' : key)
  }
  function patchStep(patch: Partial<ProgramItem>, typingKey = '') {
    if (!current.value) return
    const items = [...draft.value.items]
    items[index.value] = { ...current.value, ...patch }
    edit({ ...draft.value, items }, index.value, typingKey && `${index.value}-${typingKey}`)
  }
  function insert(type: ProgramItemType | 'copy', at = index.value + 1) {
    if (type === 'copy' && !current.value) return
    const items = [...draft.value.items]
    items.splice(at, 0, type === 'copy' ? { ...current.value } : newStep(type))
    edit({ ...draft.value, items }, at)
  }
  function remove() {
    if (!current.value) return
    const items = draft.value.items.filter((_, i) => i !== index.value)
    edit({ ...draft.value, items }, Math.min(index.value, items.length - 1))
  }
  function replaceItems(items: ProgramItem[], at: number, typingKey = '') {
    edit({ ...draft.value, items }, at, typingKey)
  }
  function move(from: number, to: number) {
    const items = [...draft.value.items]
    if (!items[from] || !items[to] || from === to) return
    items.splice(to, 0, ...items.splice(from, 1))
    edit({ ...draft.value, items }, to)
  }
  function applyTemplate(template: ProgramDraft) {
    const { items, theme, description, name } = template
    edit({ ...draft.value, items: items.map(s => ({ ...s })), theme, description, name }, 0)
  }
  return {
    draft, current, index, dirty, patchTitle, patchStep, move, insert, select, remove, applyTemplate, undo, redo, replaceItems,
    canUndo: computed(() => !!past.value.length), canRedo: computed(() => !!future.value.length)
  }
}
