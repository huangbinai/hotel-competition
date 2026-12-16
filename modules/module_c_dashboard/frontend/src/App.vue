<script setup lang="ts">
import { useRouter } from 'vue-router'
import { registerUnauthorizedHandler } from '@/services/api'

const router = useRouter()

registerUnauthorizedHandler(() => {
  if (router.currentRoute.value.path !== '/login') {
    void router.replace({ path: '/login', query: { redirect: router.currentRoute.value.fullPath } })
  }
})
</script>

<template>
  <RouterView />
</template>
