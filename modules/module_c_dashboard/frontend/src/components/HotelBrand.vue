<script setup lang="ts">
withDefaults(
  defineProps<{
    light?: boolean
    compact?: boolean
    subtitle?: string
  }>(),
  {
    light: false,
    compact: false,
    subtitle: 'LANDISON · JIAXING NANHU'
  }
)
</script>

<template>
  <div class="hotel-brand" :class="{ 'hotel-brand-light': light, 'hotel-brand-compact': compact }">
    <svg viewBox="0 0 42 48" fill="none" aria-hidden="true" class="hotel-brand-mark">
      <path d="M7 35V14L21 5l14 9v21M13 35V18l8-5 8 5v17M21 13v22M4 39h34M10 44h22" stroke="currentColor" stroke-width="1.5" />
      <path d="M17 24h8M17 29h8" stroke="currentColor" stroke-width="1.3" />
    </svg>
    <div class="min-w-0">
      <p class="hotel-brand-name truncate">{{ compact ? '南湖雷迪森' : '嘉兴南湖雷迪森酒店' }}</p>
      <p class="hotel-brand-en truncate">{{ subtitle }}</p>
    </div>
  </div>
</template>
