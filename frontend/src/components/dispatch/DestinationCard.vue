<script setup lang="ts">
import { Navigation, Star } from 'lucide-vue-next'
import { formatDateTime } from '@/data/hotelCatalog'
import type { Destination, DispatchControl } from '@/composables/useDispatchControl'

defineProps<{
  item: Destination
  control: DispatchControl
  favorite: boolean
  recentTime?: string
}>()
defineEmits<{ favorite: [item: Destination] }>()
</script>

<template>
  <div class="destination-card" :aria-current="control.activeDestinationId === item.id ? 'true' : undefined">
    <button type="button" class="star" :aria-pressed="favorite" :aria-label="`${favorite ? '取消常用' : '设为常用'} · ${item.name}`"
      :title="favorite ? '从常用点位移除' : '加入常用点位'" @click="$emit('favorite', item)">
      <Star class="h-[17px] w-[17px]" :class="favorite ? 'fill-nanhu-gold text-nanhu-gold-dark' : 'text-[#758b87]'" />
    </button>
    <div class="min-w-0 flex-1">
      <div class="flex flex-wrap items-center gap-x-1.5 gap-y-1">
        <p class="text-sm font-semibold leading-snug text-nanhu-ink">{{ item.name }}</p>
        <span class="rounded bg-nanhu-mist px-1.5 py-0.5 text-[11px] font-semibold text-nanhu-jade">{{ item.floor }}</span>
      </div>
      <div :id="`destination-detail-${item.id}`">
        <p v-if="item.dining || item.colocatedWith || item.id === 'hecheng'" class="mt-1 text-xs font-medium leading-[18px] text-nanhu-jade">
          停靠 · 1F {{ item.stop }}{{ item.colocatedWith === 'restroom' ? '旁' : '' }}
        </p>
        <p class="mt-0.5 break-words text-xs leading-[1.55]" :class="item.blocked ? 'text-nanhu-cinnabar' : 'text-[#526b68]'">{{ item.blocked || item.note }}</p>
      </div>
      <time v-if="recentTime" :datetime="recentTime" class="mt-1 block text-xs tabular-nums text-nanhu-gold-dark">
        {{ formatDateTime(recentTime).slice(5, 16) }} 派发
      </time>
    </div>
    <button type="button" :data-testid="`goto-${item.id}`" :aria-label="`${control.choosingRoute ? '改带至' : '派往'}${item.name}`"
      :aria-describedby="`destination-detail-${item.id}`"
      :disabled="control.dispatchingId !== null || !control.canDispatch || !!item.blocked || (control.choosingRoute && control.activeDestinationId === item.id)"
      class="dispatch-button" @click="control.dispatch(item)">
      <Navigation v-if="control.activeDestinationId !== item.id" class="h-3.5 w-3.5" />
      <span>{{ item.blocked ? '已停用' : control.dispatchingId === item.id ? '派发中' : control.activeDestinationId === item.id ? '当前目标' : control.choosingRoute ? '改带' : '派往' }}</span>
    </button>
  </div>
</template>

<style scoped>
.destination-card {
  @apply flex min-w-0 items-center rounded-xl border border-nanhu-border bg-[#fbfcfc] py-2.5 pr-2.5 transition-colors hover:border-nanhu-jade/35 hover:bg-white;
}
.destination-card[aria-current="true"] { @apply border-nanhu-jade bg-nanhu-mist; }
.star { @apply -my-1.5 inline-flex h-11 w-11 shrink-0 items-center justify-center self-start rounded-xl hover:bg-nanhu-gold-wash/50; }
.dispatch-button {
  @apply ml-2 inline-flex min-h-11 min-w-[62px] shrink-0 items-center justify-center gap-1 rounded-xl bg-nanhu-jade px-2.5 text-[13px] font-semibold text-white transition-colors hover:bg-nanhu-jade-mid disabled:cursor-not-allowed disabled:bg-[#e7eeec] disabled:text-[#536d66];
}
[aria-current="true"] .dispatch-button:disabled { @apply bg-white text-nanhu-jade; }
@media (min-width: 1024px) and (max-width: 1199px), (max-width: 360px) {
  .dispatch-button { min-width: 48px; margin-left: 4px; padding: 0 7px; }
  .dispatch-button svg { display: none; }
}
</style>
