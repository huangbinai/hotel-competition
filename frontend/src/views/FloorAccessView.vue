<script setup lang="ts">
import FloorAccess from '@/components/dispatch/FloorAccess.vue'
</script>

<template>
  <div class="space-y-3.5 pb-6">
    <section class="nanhu-card flex flex-wrap items-center justify-between gap-2.5 px-4 py-3 text-xs font-medium sm:px-5">
      <div class="flex flex-wrap items-center gap-2">
        <span class="inline-flex items-center gap-1.5 rounded-full bg-nanhu-mist px-2.5 py-1 text-nanhu-jade">
          <span class="h-1.5 w-1.5 rounded-full bg-emerald-600" />
          1F 安全锁定
        </span>
        <span class="inline-flex items-center gap-1.5 rounded-full bg-amber-50 px-2.5 py-1 text-nanhu-gold-dark">
          <span class="h-1.5 w-1.5 rounded-full bg-amber-500" />
          梯控未接入 · 门禁离线模拟
        </span>
      </div>
      <span class="text-nanhu-ink-muted">机器人仅在一楼公共区域作业，高楼层由权限白名单与人工梯控管理</span>
    </section>

    <FloorAccess />
  </div>
</template>
