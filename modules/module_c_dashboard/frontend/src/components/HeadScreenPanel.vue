<script setup lang="ts">
import { MonitorPlay, RefreshCw, Send } from 'lucide-vue-next'
import { onMounted, ref } from 'vue'
import { api } from '@/services/api'
import type { HeadScreenSnapshot } from '@/types/api'

const props = defineProps<{
  robotOnline?: boolean
}>()

const QUICK_ASSETS = [
  { id: 'hotel_expr_neutral', label: '待机守候' },
  { id: 'hotel_expr_welcome', label: '热情迎宾' },
  { id: 'hotel_photo_countdown_321', label: '3-2-1 合影' },
  { id: 'hotel_ota_qr_zh', label: '中文 OTA 码' },
  { id: 'hotel_banner_wedding', label: '婚宴主题' },
  { id: 'hotel_banner_clearance_warn', label: '2m 净空警示' }
]

const snapshot = ref<HeadScreenSnapshot | null>(null)
const selectedAssetId = ref('hotel_expr_welcome')
const loading = ref(false)
const playingId = ref<string | null>(null)
const feedback = ref<{ ok: boolean; text: string } | null>(null)

async function refresh() {
  loading.value = true
  try {
    snapshot.value = await api.getHeadScreenAssets()
  } catch (err) {
    feedback.value = { ok: false, text: (err as Error).message }
  } finally {
    loading.value = false
  }
}

async function playAsset(assetId: string) {
  playingId.value = assetId
  feedback.value = null
  try {
    const res = await api.playHeadScreenAsset(assetId)
    if (res.ok) {
      feedback.value = { ok: true, text: `已推送至机器人头屏：${assetId}` }
      if (snapshot.value) snapshot.value.last_asset_id = assetId
    } else {
      feedback.value = {
        ok: false,
        text: res.reason === 'robot_offline'
          ? '机器人当前离线，无法投送头屏。'
          : `头屏切换失败：${res.reason || '未获机器人确认'}`
      }
    }
  } catch (err) {
    feedback.value = { ok: false, text: (err as Error).message }
  } finally {
    playingId.value = null
  }
}

onMounted(() => {
  void refresh()
})
</script>

<template>
  <section class="nanhu-card p-5 sm:p-6">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <span class="flex h-7 w-7 items-center justify-center rounded-lg bg-nanhu-mist text-nanhu-jade">
          <MonitorPlay class="h-4 w-4" />
        </span>
        <h2 class="panel-heading">头部曲面屏控制</h2>
      </div>
      <div class="flex items-center gap-2 text-xs">
        <span
          class="rounded-full border px-2.5 py-0.5 font-medium"
          :class="snapshot?.enabled ? 'border-emerald-200 bg-emerald-50 text-emerald-700' : 'border-nanhu-border bg-[#f4f7f6] text-nanhu-ink-muted'"
        >
          {{ snapshot?.enabled ? '自动联动已开启' : '仅手动试播' }}
        </span>
        <button
          type="button"
          class="rounded-lg border border-nanhu-border bg-white p-1.5 text-nanhu-ink-muted hover:text-nanhu-jade"
          aria-label="刷新头屏素材列表"
          @click="refresh"
        >
          <RefreshCw class="h-3.5 w-3.5" :class="loading ? 'animate-spin' : ''" />
        </button>
      </div>
    </div>

    <p class="mt-2.5 text-xs leading-5 text-nanhu-ink-muted">
      A3-Ultra 1344×608 原生曲面屏（21 套黑底防畸变视频），零外屏、零底盘运动风险。
      <span v-if="snapshot?.last_asset_id" class="font-mono text-nanhu-jade">
        最近：{{ snapshot.last_asset_id }}
      </span>
    </p>

    <div class="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">
      <button
        v-for="item in QUICK_ASSETS"
        :key="item.id"
        type="button"
        class="rounded-lg border border-nanhu-border bg-white px-2.5 py-2 text-xs font-medium text-nanhu-jade transition hover:border-nanhu-gold hover:bg-nanhu-gold-wash/40 disabled:opacity-50"
        :disabled="playingId !== null || props.robotOnline === false"
        @click="playAsset(item.id)"
      >
        {{ playingId === item.id ? '切换中...' : item.label }}
      </button>
    </div>

    <div class="mt-3 flex gap-2">
      <select
        v-model="selectedAssetId"
        aria-label="选择头屏素材"
        class="w-full rounded-lg border border-nanhu-border bg-nanhu-ivory px-2.5 py-1.5 text-xs text-nanhu-ink focus:border-nanhu-gold focus:outline-none"
      >
        <option v-for="asset in snapshot?.items ?? []" :key="asset.asset_id" :value="asset.asset_id">
          [{{ asset.group }}] {{ asset.label_zh }} ({{ asset.asset_id }})
        </option>
      </select>
      <button
        type="button"
        class="inline-flex shrink-0 items-center gap-1 rounded-lg bg-nanhu-jade px-3 py-1.5 text-xs font-semibold text-white hover:bg-nanhu-jade-mid disabled:opacity-50"
        :disabled="playingId !== null || props.robotOnline === false || !snapshot?.items.length"
        @click="playAsset(selectedAssetId)"
      >
        <Send class="h-3.5 w-3.5" />
        推送
      </button>
    </div>

    <p
      v-if="feedback"
      class="mt-2.5 text-xs font-medium"
      :class="feedback.ok ? 'text-emerald-700' : 'text-nanhu-cinnabar'"
    >
      {{ feedback.text }}
    </p>
  </section>
</template>
