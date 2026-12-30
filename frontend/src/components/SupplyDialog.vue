<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { X } from 'lucide-vue-next'

defineProps<{ title: string; busy?: boolean; wide?: boolean }>()
const emit = defineEmits<{ close: [] }>()
const panel = ref<HTMLDialogElement>()
onMounted(() => {
  if (panel.value?.showModal) panel.value.showModal()
  else panel.value?.setAttribute('open', '')
})
onBeforeUnmount(() => panel.value?.close?.())
</script>

<template>
  <dialog ref="panel" class="supply-dialog" :class="{ wide }" :aria-label="title" @cancel.prevent="!busy && emit('close')">
    <header class="flex items-center justify-between gap-3">
      <h2 class="text-base font-semibold">{{ title }}</h2>
      <button type="button" :aria-label="`关闭${title}`" class="grid h-9 w-9 shrink-0 place-items-center rounded-lg hover:bg-nanhu-mist"
        :disabled="busy" @click="emit('close')"><X class="h-4 w-4" /></button>
    </header>
    <div class="supply-dialog-content"><slot /></div>
  </dialog>
</template>

<style scoped>
.supply-dialog { margin:auto; padding:0; width:min(610px, calc(100vw - 26px)); max-width:none; max-height:88dvh;
  border:0; border-radius:16px; color:#1a3335; box-shadow:0 24px 85px #122c3540; font-size:13px; }
.supply-dialog.wide { width:min(910px, calc(100vw - 26px)); }
.supply-dialog::backdrop { background:rgb(11 35 36 / 38%); backdrop-filter:blur(2px); }
header { position:sticky; top:0; z-index:2; padding:12px 20px; border-bottom:1px solid #e2eae8; background:white; }
.supply-dialog-content { padding:20px; }
@media (max-width:640px) {
  header { padding:9px 14px; }
  .supply-dialog-content { padding:14px; }
}
</style>
