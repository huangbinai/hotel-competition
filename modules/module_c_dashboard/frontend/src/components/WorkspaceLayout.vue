<script setup lang="ts">
import { useRoute } from 'vue-router'
import AlertBellDrawer from '@/components/AlertBellDrawer.vue'
import AppShell from '@/components/AppShell.vue'
import EstopModal from '@/components/EstopModal.vue'
import { provideHotelWorkspace } from '@/composables/useHotelWorkspace'

const route = useRoute()
const workspace = provideHotelWorkspace()
</script>

<template>
  <AppShell
    :observe-only="workspace.observeOnly.value"
    :estop-notice="workspace.estopNotice.value"
    :unlock-loading="workspace.unlockLoading.value"
    :toast-msg="workspace.toastMsg.value"
    :ws-connected="workspace.wsConnected.value"
    :robot-online="Boolean(workspace.activeSummary.value?.robot.online)"
    :unacked-count="workspace.unackedCount.value"
    :last-updated-at="workspace.activeSummary.value?.generated_at || workspace.lastUpdatedAt.value"
    :full-height="Boolean(route.meta.fullHeight)"
    :bleed="Boolean(route.meta.bleed)"
    @open-alerts="workspace.alertDrawerOpen.value = true"
    @open-estop="workspace.estopModalOpen.value = true"
    @unlock-safety="workspace.handleUnlockSafety"
    @refresh="workspace.triggerHeaderRefresh"
  >
    <RouterView v-slot="{ Component }">
      <KeepAlive include="LobbyOpsView">
        <component :is="Component" />
      </KeepAlive>
    </RouterView>

    <AlertBellDrawer
      :notice="workspace.alertNotice.value"
      :unacked-count="workspace.unackedCount.value"
      :open="workspace.alertDrawerOpen.value"
      :alerts="workspace.alerts.value"
      :acking-id="workspace.ackingId.value"
      @close="workspace.alertDrawerOpen.value = false"
      @acknowledge="workspace.handleAcknowledge"
    />

    <EstopModal
      :open="workspace.estopModalOpen.value"
      :loading="workspace.estopLoading.value"
      @close="workspace.estopModalOpen.value = false"
      @confirm="workspace.handleEstopConfirm"
    />
  </AppShell>
</template>
