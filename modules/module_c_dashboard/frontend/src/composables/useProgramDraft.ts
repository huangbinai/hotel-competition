import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import type { ProgramRecord } from '@/types/api'

export function cloneProgram(program: ProgramRecord): ProgramRecord {
  return JSON.parse(JSON.stringify(program))
}

export function useProgramDraft(initial: ProgramRecord) {
  const auth = useAuthStore()
  const key = `program-draft:${import.meta.env.BASE_URL}:${auth.username.value}`
  const draft = ref(cloneProgram(initial))
  const baseline = ref(JSON.stringify(initial))
  const dirty = computed(() => JSON.stringify(draft.value) !== baseline.value)
  const cached = ref(false)
  const restored = ref(false)

  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || 'null') as ProgramRecord | null
    if (saved?.program_id && saved.schedule && Array.isArray(saved.items) && saved.items.length) {
      draft.value = saved
      baseline.value = ''
      restored.value = true
    }
  } catch {
    // Storage can be unavailable in a private window. Keep the navigation guards.
  }

  function beforeUnload(event: BeforeUnloadEvent) {
    event.preventDefault()
    event.returnValue = true
  }

  watch(() => JSON.stringify(draft.value), persist, { immediate: true })
  watch(dirty, changed => {
    if (changed) window.addEventListener('beforeunload', beforeUnload)
    else window.removeEventListener('beforeunload', beforeUnload)
  }, { immediate: true })
  onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))

  function persist() {
    try {
      if (dirty.value) sessionStorage.setItem(key, JSON.stringify(draft.value))
      else sessionStorage.removeItem(key)
      cached.value = dirty.value
    } catch {
      cached.value = false
    }
  }

  function replaceDraft(program: ProgramRecord, saved = true) {
    draft.value = cloneProgram(program)
    baseline.value = saved ? JSON.stringify(program) : ''
    restored.value = false
    persist()
  }

  function canReplace() {
    return !dirty.value || window.confirm('当前节目单尚未保存，继续将丢弃这些修改。确定继续吗？')
  }

  onBeforeRouteLeave(() => {
    if (!dirty.value || !auth.isAuthenticated.value) return true
    return window.confirm(cached.value
      ? '节目单尚未保存。草稿只保留在此标签页，确定离开吗？'
      : '节目单尚未保存，离开将丢失修改。确定离开吗？')
  })

  return { draft, dirty, cached, restored, canReplace, replaceDraft }
}
