<script setup lang="ts">
import { onBeforeUnmount, watch } from 'vue'
import { X } from 'lucide-vue-next'

const props = withDefaults(defineProps<{
  open: boolean
  title: string
  subtitle?: string
  wide?: boolean
  busy?: boolean
  keepSafetyControls?: boolean
  testid?: string
}>(), {
  subtitle: '',
  wide: false,
  busy: false,
  keepSafetyControls: false,
  testid: undefined
})

const emit = defineEmits<{ close: [] }>()

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && props.open && !props.busy && !document.querySelector('dialog[open]')) {
    event.stopPropagation()
    emit('close')
  }
}

function handleBackdrop() {
  if (!props.busy) emit('close')
}

watch(
  () => props.open,
  isOpen => {
    if (typeof window === 'undefined') return
    if (isOpen) window.addEventListener('keydown', onKeydown)
    else window.removeEventListener('keydown', onKeydown)
  },
  { immediate: true }
)

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Transition name="pms-drawer">
    <div
      v-if="open"
      class="pms-drawer-overlay fixed inset-x-0 bottom-0 flex justify-end"
      :class="keepSafetyControls
        ? 'top-[calc(4rem+var(--dispatch-notices-height,0px))] z-[25] !mt-0 pb-[calc(64px+env(safe-area-inset-bottom))] lg:top-[calc(68px+var(--dispatch-notices-height,0px))] lg:pb-0'
        : 'top-0 z-40'"
      role="presentation"
    >
      <div
        class="pms-drawer-backdrop absolute inset-0 bg-[#0b2324]/35 backdrop-blur-[1.5px]"
        @click="handleBackdrop"
      ></div>
      <aside
        role="dialog"
        :aria-modal="keepSafetyControls ? undefined : 'true'"
        :aria-label="title"
        :data-testid="testid"
        class="pms-drawer-panel relative z-10 flex h-full w-full flex-col bg-white shadow-2xl"
        :class="wide ? 'max-w-3xl' : 'max-w-lg'"
      >
        <header class="sticky top-0 z-10 flex shrink-0 items-start justify-between gap-3 border-b border-nanhu-border bg-white px-5 py-4">
          <div class="min-w-0 flex-1 space-y-1">
            <h2 class="truncate text-base font-semibold text-nanhu-ink">{{ title }}</h2>
            <p v-if="subtitle" class="text-xs leading-5 text-nanhu-ink-muted">{{ subtitle }}</p>
            <slot name="header-extra" />
          </div>
          <button
            type="button"
            class="grid h-9 w-9 shrink-0 place-items-center rounded-lg text-nanhu-ink-muted transition hover:bg-nanhu-mist hover:text-nanhu-jade disabled:opacity-50"
            :aria-label="`关闭${title}`"
            :disabled="busy"
            @click="emit('close')"
          >
            <X class="h-4 w-4" />
          </button>
        </header>
        <div class="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          <slot />
        </div>
        <footer
          v-if="$slots.footer"
          class="sticky bottom-0 z-10 shrink-0 border-t border-nanhu-border bg-nanhu-paper/90 px-5 py-3 backdrop-blur-sm"
        >
          <slot name="footer" />
        </footer>
      </aside>
    </div>
  </Transition>
</template>

<style scoped>
.pms-drawer-enter-active,
.pms-drawer-leave-active {
  transition: opacity 0.2s ease;
}
.pms-drawer-enter-active .pms-drawer-panel,
.pms-drawer-leave-active .pms-drawer-panel {
  transition: transform 0.24s cubic-bezier(0.22, 1, 0.36, 1);
}
.pms-drawer-enter-from,
.pms-drawer-leave-to {
  opacity: 0;
}
.pms-drawer-enter-from .pms-drawer-panel,
.pms-drawer-leave-to .pms-drawer-panel {
  transform: translateX(100%);
}
@media (prefers-reduced-motion: reduce) {
  .pms-drawer-enter-active,
  .pms-drawer-leave-active,
  .pms-drawer-enter-active .pms-drawer-panel,
  .pms-drawer-leave-active .pms-drawer-panel {
    transition: none;
  }
}
</style>
