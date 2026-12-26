<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, type CheckinSession, type HeadScreenAsset, type PoiItem } from '@/services/api'
import { useBotState } from '@/composables/useBotState'

const { showToast, refreshAll } = useBotState()

const pois = ref<PoiItem[]>([])
const assets = ref<HeadScreenAsset[]>([])
const lastAsset = ref('')
const checkinSessions = ref<CheckinSession[]>([])
const guestLabel = ref('贵宾')
const guestLang = ref('zh')
const guestFloorsInput = ref('1F')
const staffFloorsInput = ref('1F,2F,12F,13F,14F,18F')
const checkFloorTarget = ref('13F')
const checkRole = ref<'guest' | 'staff'>('guest')
const floorCheckResult = ref('')

const groupedAssets = computed(() => {
  const map: Record<string, HeadScreenAsset[]> = {}
  for (const a of assets.value) {
    ;(map[a.group] ??= []).push(a)
  }
  return map
})

async function loadAll() {
  const [cat, wl, chk, hs] = await Promise.all([
    api.getCatalog(),
    api.getWhitelist(),
    api.getCheckinSessions(),
    api.getHeadScreenAssets()
  ])
  pois.value = cat.pois
  assets.value = cat.head_screen
  lastAsset.value = hs.last_asset_id
  guestFloorsInput.value = wl.guest_floors.join(',')
  staffFloorsInput.value = wl.staff_floors.join(',')
  checkinSessions.value = chk.sessions
}

async function gotoPoi(poi: PoiItem) {
  const res = await api.gotoPoi(poi.poi_id)
  showToast(res.ok ? `已开始前往 ${poi.name_zh}` : `拦截：${res.detail || res.error}`, res.ok ? 'info' : 'warn')
  await refreshAll()
}

async function cancelNav(returnOrigin: boolean) {
  const res = await api.cancelNav(returnOrigin)
  showToast(returnOrigin ? (res.returning_origin ? '已取消并返航原点' : '已取消导航') : '已原地停住', 'info')
  await refreshAll()
}

async function playAsset(asset: HeadScreenAsset) {
  const res = await api.playHeadScreen(asset.asset_id)
  if (res.ok) {
    lastAsset.value = asset.asset_id
    showToast(`头屏已切换：${asset.label_zh}`, 'info')
  } else {
    showToast(`头屏失败：${res.detail || res.error}`, 'error')
  }
}

async function startCheckin() {
  const res = await api.startCheckin(guestLabel.value, guestLang.value)
  if (res.ok) {
    showToast(`已启动陪护：${res.prompt}`, 'info')
    checkinSessions.value = (await api.getCheckinSessions()).sessions
  }
}

async function stepCheckin(id: string) {
  const res = await api.stepCheckin(id)
  if (res.ok) showToast(`下一步：${res.prompt}`, 'info')
  checkinSessions.value = (await api.getCheckinSessions()).sessions
}

async function handoffCheckin(id: string) {
  await api.handoffCheckin(id, '现场申请人工接手')
  showToast('已转交前台人工处理并生成告警', 'warn')
  checkinSessions.value = (await api.getCheckinSessions()).sessions
}

async function cancelCheckin(id: string) {
  await api.cancelCheckin(id)
  checkinSessions.value = (await api.getCheckinSessions()).sessions
}

async function saveWhitelist() {
  const parse = (s: string) => s.split(',').map((x) => x.trim().toUpperCase()).filter(Boolean)
  await api.updateWhitelist(parse(guestFloorsInput.value), parse(staffFloorsInput.value))
  showToast('梯控白名单已更新', 'info')
}

async function runFloorCheck() {
  const res = await api.checkFloor(checkRole.value, checkFloorTarget.value)
  floorCheckResult.value = res.ok
    ? `放行：${checkRole.value} 允许访问 ${checkFloorTarget.value}`
    : `拦截（${res.error}）：允许楼层 ${res.allowed.join(', ')}`
}

onMounted(() => void loadAll())
</script>

<template>
  <div class="space-y-5">
    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
        <h2 class="font-semibold">1F 9 点位导览派发（7 物理点 · 合法共位）</h2>
        <div class="flex gap-2">
          <button @click="cancelNav(true)" class="px-3 py-1.5 rounded-lg bg-amber-100 text-amber-800 text-xs font-medium hover:bg-amber-200">
            取消并返航原点
          </button>
          <button @click="cancelNav(false)" class="px-3 py-1.5 rounded-lg bg-slate-200 text-slate-800 text-xs font-medium hover:bg-slate-300">
            仅原地停住
          </button>
        </div>
      </div>
      <div class="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2.5">
        <button
          v-for="poi in pois"
          :key="poi.poi_id"
          @click="gotoPoi(poi)"
          class="text-left p-3 rounded-lg border border-slate-200 hover:border-amber-500 hover:bg-amber-50 transition"
        >
          <div class="font-medium text-sm">{{ poi.name_zh }}</div>
          <div class="text-xs text-slate-500 mt-0.5">{{ poi.poi_id }} · {{ poi.floor }}</div>
          <div v-if="poi.colocated_with" class="text-[11px] text-amber-700 mt-0.5">共位：{{ poi.colocated_with }}</div>
        </button>
      </div>
    </section>

    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <h2 class="font-semibold mb-3">忆客自助入住陪护（挑战 2）</h2>
      <div class="flex flex-wrap gap-2 mb-3">
        <input v-model="guestLabel" class="px-3 py-1.5 border rounded-lg text-sm w-40" placeholder="客人称呼（勿填全名）" />
        <select v-model="guestLang" class="px-3 py-1.5 border rounded-lg text-sm">
          <option value="zh">中文</option>
          <option value="en">English</option>
          <option value="ja">日本語</option>
          <option value="ko">한국어</option>
        </select>
        <button @click="startCheckin" class="px-3.5 py-1.5 rounded-lg bg-amber-600 text-white text-sm hover:bg-amber-700">
          启动入住陪护
        </button>
      </div>
      <div v-if="!checkinSessions.length" class="text-xs text-slate-400">暂无陪护会话</div>
      <div v-else class="space-y-2">
        <div
          v-for="s in checkinSessions"
          :key="s.session_id"
          class="flex flex-wrap items-center justify-between gap-2 p-2.5 rounded-lg bg-slate-50 border border-slate-200 text-sm"
        >
          <div>
            <span class="font-medium">{{ s.guest_label }}</span>
            <span class="text-xs text-slate-500 ml-2">步骤：{{ s.step }} · 状态：{{ s.status }} · {{ s.lang }}</span>
          </div>
          <div v-if="s.status === 'active'" class="flex gap-1.5">
            <button @click="stepCheckin(s.session_id)" class="px-2.5 py-1 text-xs rounded bg-emerald-600 text-white">下一步</button>
            <button @click="handoffCheckin(s.session_id)" class="px-2.5 py-1 text-xs rounded bg-amber-600 text-white">转人工</button>
            <button @click="cancelCheckin(s.session_id)" class="px-2.5 py-1 text-xs rounded bg-slate-300 text-slate-800">结束</button>
          </div>
        </div>
      </div>
    </section>

    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <div class="flex items-center justify-between mb-3">
        <h2 class="font-semibold">曲面头屏 21 套素材试播</h2>
        <span class="text-xs text-slate-500">当前：{{ lastAsset }}</span>
      </div>
      <div class="space-y-3">
        <div v-for="(items, group) in groupedAssets" :key="group">
          <div class="text-xs font-medium text-slate-500 mb-1.5">{{ group }}</div>
          <div class="flex flex-wrap gap-2">
            <button
              v-for="a in items"
              :key="a.asset_id"
              @click="playAsset(a)"
              class="px-3 py-1.5 rounded-lg text-xs border transition"
              :class="lastAsset === a.asset_id ? 'bg-amber-600 text-white border-amber-600' : 'bg-white border-slate-200 hover:border-amber-500'"
            >
              {{ a.label_zh }}
            </button>
          </div>
        </div>
      </div>
    </section>

    <section class="bg-white rounded-xl border border-slate-200 p-4">
      <h2 class="font-semibold mb-3">梯控楼层白名单与零运动核验（挑战 3）</h2>
      <div class="grid md:grid-cols-2 gap-3 mb-3">
        <label class="text-xs text-slate-600">
          客人允许楼层（逗号分隔，1F 常驻允许）
          <input v-model="guestFloorsInput" class="mt-1 w-full px-3 py-1.5 border rounded-lg text-sm" />
        </label>
        <label class="text-xs text-slate-600">
          员工允许楼层（逗号分隔）
          <input v-model="staffFloorsInput" class="mt-1 w-full px-3 py-1.5 border rounded-lg text-sm" />
        </label>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <button @click="saveWhitelist" class="px-3.5 py-1.5 rounded-lg bg-slate-800 text-white text-sm">保存白名单</button>
        <select v-model="checkRole" class="px-2.5 py-1.5 border rounded-lg text-sm">
          <option value="guest">客人</option>
          <option value="staff">员工</option>
        </select>
        <input v-model="checkFloorTarget" class="px-2.5 py-1.5 border rounded-lg text-sm w-20" placeholder="13F" />
        <button @click="runFloorCheck" class="px-3 py-1.5 rounded-lg bg-amber-100 text-amber-800 text-sm">零运动核验</button>
        <span v-if="floorCheckResult" class="text-xs font-medium text-slate-700">{{ floorCheckResult }}</span>
      </div>
    </section>
  </div>
</template>
