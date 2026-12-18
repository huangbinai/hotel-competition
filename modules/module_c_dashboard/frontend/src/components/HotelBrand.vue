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
    <div class="hotel-brand-badge" aria-hidden="true">
      <svg viewBox="0 0 42 42" fill="none" class="hotel-brand-mark">
        <g stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
          <path d="M10 25V19a11 11 0 0 1 22 0v6M15 23v-4a6 6 0 0 1 12 0v4" />
          <path d="M9 27q6-4 12 0t12 0m-22 5q5-3 10 0t10 0" />
        </g>
      </svg>
    </div>
    <div class="min-w-0">
      <p class="hotel-brand-name truncate">{{ compact ? '南湖雷迪森' : '嘉兴南湖雷迪森酒店' }}</p>
      <p v-if="subtitle" class="hotel-brand-en truncate">{{ subtitle }}</p>
    </div>
  </div>
</template>
