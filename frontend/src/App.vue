<script setup lang="ts">
import { RouterView, useRoute } from 'vue-router'
import AppShell from '@/components/AppShell.vue'

const route = useRoute()
</script>

<template>
  <!-- Wait for the initial route before mounting the live dashboard and its connection. -->
  <RouterView v-if="route.meta.standaloneRehearsal || route.meta.standaloneCues" />
  <AppShell v-else-if="route.matched.length" />
</template>
