<script setup lang="ts">
import { Camera, Clock, MapPin, ShieldAlert, Sparkles, Star } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, withBase } from '@/services/api'
import type { ScreenState } from '@/types/api'

const OTA_COPY: Record<string, { label: string; title: string; subtitle: string; gift: string }> = {
  zh: {
    label: '中文',
    title: '诚邀留下您的五星好评',
    subtitle: '感谢选择嘉兴南湖雷迪森酒店，欢迎扫码分享您的入住体验',
    gift: '凭好评截图前往大堂前台，即可领取酒店专属迎宾小礼遇一份'
  },
  en: {
    label: 'EN',
    title: 'Share Your 5-Star Stay Experience',
    subtitle: 'Thank you for choosing Landison Hotel Jiaxing Nanhu',
    gift: 'Show your review screenshot at the Front Desk for a complimentary welcome gift'
  },
  ja: {
    label: '日本語',
    title: '5つ星レビューをお待ちしております',
    subtitle: '嘉興南湖レディソンホテルをご利用いただきありがとうございます',
    gift: 'フロントにてレビュー画面をご提示いただくと、ささやかな記念品を差し上げます'
  },
  ko: {
    label: '한국어',
    title: '별점 5점 리뷰를 남겨 주세요',
    subtitle: '자싱 난후 래디슨 호텔을 이용해 주셔서 감사합니다',
    gift: '프런트에 리뷰 화면을 보여 주시면 소정의 감사 선물을 드립니다'
  }
}

const OTA_PLATFORMS = [
  { id: 'ctrip', name: '携程旅行 Ctrip', badge: '精选好评榜', accent: 'text-sky-600 border-sky-200 bg-sky-50' },
  { id: 'meituan', name: '美团酒店 Meituan', badge: '品质优选', accent: 'text-amber-700 border-amber-200 bg-amber-50' },
  { id: 'dianping', name: '大众点评 Dianping', badge: '热门打卡', accent: 'text-orange-700 border-orange-200 bg-orange-50' }
]

const state = ref<ScreenState>({
  action: 'IDLE',
  lang: 'zh',
  duration_sec: 30,
  title: '欢迎莅临嘉兴南湖雷迪森酒店',
  subtitle: '智元 A3-Ultra 智能迎宾助手为您提供多语问答、大堂带路与自助入住引导',
  countdown_sec: null
})

const sseConnected = ref(false)
const nowTime = ref(new Date())
const activeOtaLang = ref<'zh' | 'en' | 'ja' | 'ko'>('zh')
const otaRemainingSec = ref<number>(30)

let es: EventSource | null = null
let reconnectTimer: number | null = null
let clockTimer: number | null = null
let otaLangTimer: number | null = null
let otaTickTimer: number | null = null
let otaExpiresAtMs = 0

const formattedClock = computed(() =>
  nowTime.value.toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' })
)

const formattedDate = computed(() =>
  nowTime.value.toLocaleDateString('zh-CN', { year: 'numeric', month: 'long', day: 'numeric', weekday: 'long' })
)

const isSafetyWarning = computed(() => (state.value.title || '').includes('净空'))

const otaDurationSec = computed(() => Math.max(5, Number(state.value.duration_sec) || 30))

const otaProgressPct = computed(() => {
  const pct = (otaRemainingSec.value / otaDurationSec.value) * 100
  return Math.max(0, Math.min(100, pct))
})

const activeOtaText = computed(() => OTA_COPY[activeOtaLang.value] || OTA_COPY.zh)

function startOtaTimers() {
  stopOtaTimers()
  const initialLang = (state.value.lang || 'zh') as 'zh' | 'en' | 'ja' | 'ko'
  activeOtaLang.value = OTA_COPY[initialLang] ? initialLang : 'zh'
  const dur = otaDurationSec.value
  otaExpiresAtMs = Date.now() + dur * 1000
  otaRemainingSec.value = dur

  const langs: Array<'zh' | 'en' | 'ja' | 'ko'> = ['zh', 'en', 'ja', 'ko']
  otaLangTimer = window.setInterval(() => {
    const idx = langs.indexOf(activeOtaLang.value)
    activeOtaLang.value = langs[(idx + 1) % langs.length]
  }, 4000)

  otaTickTimer = window.setInterval(() => {
    const left = Math.max(0, (otaExpiresAtMs - Date.now()) / 1000)
    otaRemainingSec.value = Number(left.toFixed(1))
  }, 200)
}

function stopOtaTimers() {
  if (otaLangTimer !== null) {
    window.clearInterval(otaLangTimer)
    otaLangTimer = null
  }
  if (otaTickTimer !== null) {
    window.clearInterval(otaTickTimer)
    otaTickTimer = null
  }
}

watch(
  () => [state.value.action, state.value.timestamp, state.value.lang, state.value.duration_sec],
  ([action]) => {
    if (action === 'SHOW_OTA_QR') {
      startOtaTimers()
    } else {
      stopOtaTimers()
    }
  },
  { immediate: true }
)

function connectSse() {
  if (es) {
    es.close()
    es = null
  }
  es = new EventSource(withBase('/api/screen/stream'))
  es.onopen = () => {
    sseConnected.value = true
  }
  es.onmessage = (evt) => {
    try {
      const next = JSON.parse(evt.data) as ScreenState
      state.value = next
    } catch {
      // Ignore malformed SSE packets
    }
  }
  es.onerror = () => {
    sseConnected.value = false
    if (es && es.readyState === EventSource.CLOSED) {
      es.close()
      es = null
      if (reconnectTimer === null) {
        reconnectTimer = window.setTimeout(() => {
          reconnectTimer = null
          connectSse()
        }, 3000)
      }
    }
  }
}

onMounted(async () => {
  clockTimer = window.setInterval(() => {
    nowTime.value = new Date()
  }, 1000)

  try {
    state.value = await api.getScreenState()
  } catch {
    // Fallback to initial SSE push
  }
  connectSse()
})

onBeforeUnmount(() => {
  stopOtaTimers()
  if (clockTimer !== null) window.clearInterval(clockTimer)
  if (reconnectTimer !== null) window.clearTimeout(reconnectTimer)
  es?.close()
  es = null
})
</script>

<template>
  <div class="relative flex min-h-screen w-full flex-col justify-between overflow-hidden bg-brand-navy text-white select-none">
    <!-- Ambient Decorative Background -->
    <div class="pointer-events-none absolute inset-0 overflow-hidden">
      <div class="absolute -left-24 -top-24 h-96 w-96 rounded-full bg-brand-gold/10 blur-3xl" />
      <div class="absolute -bottom-32 -right-24 h-[28rem] w-[28rem] rounded-full bg-sky-500/10 blur-3xl" />
    </div>

    <!-- Top Brand & Clock Bar (Fullscreen Read-Only, Zero Nav Links) -->
    <header class="relative z-10 flex flex-wrap items-center justify-between gap-4 px-6 pt-5 sm:px-12 sm:pt-7">
      <div class="flex items-center gap-3">
        <div class="flex h-11 w-11 items-center justify-center rounded-2xl border border-brand-gold/40 bg-brand-gold/15 text-brand-gold">
          <Sparkles class="h-5 w-5" />
        </div>
        <div>
          <p class="text-sm font-bold tracking-wider text-white sm:text-base">嘉兴南湖雷迪森酒店</p>
          <p class="text-[11px] uppercase tracking-[0.22em] text-brand-gold">
            Landison Hotel Jiaxing Nanhu
          </p>
        </div>
      </div>

      <div class="flex items-center gap-4 text-right">
        <div class="hidden sm:block">
          <p class="text-xl font-bold tabular-nums tracking-wider text-white">{{ formattedClock }}</p>
          <p class="text-xs text-slate-400">{{ formattedDate }}</p>
        </div>
        <span
          class="inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium"
          :class="
            sseConnected
              ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
              : 'border-amber-500/40 bg-amber-500/10 text-amber-300'
          "
        >
          <span class="h-2 w-2 rounded-full" :class="sseConnected ? 'bg-emerald-400 animate-pulse' : 'bg-amber-400'" />
          {{ sseConnected ? 'SSE 实时同步' : '重连中' }}
        </span>
      </div>
    </header>

    <!-- Main Dynamic Stage -->
    <main class="relative z-10 mx-auto flex w-full max-w-6xl flex-1 items-center justify-center px-6 py-8 sm:px-12">
      <Transition name="screen-fade" mode="out-in">
        <!-- 1. SHOW_COUNTDOWN: Fullscreen 3-2-1 Photo Countdown -->
        <section
          v-if="state.action === 'SHOW_COUNTDOWN'"
          key="SHOW_COUNTDOWN"
          class="w-full max-w-3xl rounded-3xl border border-brand-gold/40 bg-slate-900/85 p-8 text-center shadow-2xl backdrop-blur sm:p-14"
        >
          <div class="mx-auto flex h-16 w-16 items-center justify-center rounded-2xl bg-brand-gold/20 text-brand-gold">
            <Camera class="h-8 w-8" />
          </div>
          <h1 class="mt-5 text-3xl font-bold tracking-wide text-white sm:text-4xl">
            {{ state.title || '南湖盛典合影时刻' }}
          </h1>
          <p class="mt-3 text-lg text-brand-gold sm:text-xl">
            {{ state.subtitle || '请各位来宾看镜头微笑，定格美好瞬间！' }}
          </p>

          <div class="relative mx-auto mt-8 flex h-48 w-48 items-center justify-center">
            <div class="absolute inset-0 rounded-full border-4 border-brand-gold/25" />
            <div class="absolute inset-0 animate-ping rounded-full border-2 border-brand-gold/40" />
            <span class="text-8xl font-black tabular-nums text-brand-gold drop-shadow-lg sm:text-9xl">
              {{ state.countdown_sec ?? 3 }}
            </span>
          </div>
        </section>

        <!-- 2. SHOW_OTA_QR: 4-Language Auto-Switching + Local Vector QR Cards + 30s Bar -->
        <section
          v-else-if="state.action === 'SHOW_OTA_QR'"
          key="SHOW_OTA_QR"
          class="w-full rounded-3xl border border-brand-gold/35 bg-slate-900/90 p-6 shadow-2xl backdrop-blur sm:p-10"
        >
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div class="flex items-center gap-2">
              <Star class="h-6 w-6 fill-brand-gold text-brand-gold" />
              <span class="text-sm font-semibold tracking-wider text-brand-gold">五星好评专属礼遇</span>
            </div>
            <div class="flex items-center gap-1.5">
              <span
                v-for="(copy, code) in OTA_COPY"
                :key="code"
                class="rounded-full px-3 py-1 text-xs font-semibold transition"
                :class="
                  activeOtaLang === code
                    ? 'bg-brand-gold text-slate-950'
                    : 'bg-slate-800 text-slate-400'
                "
              >
                {{ copy.label }}
              </span>
            </div>
          </div>

          <div class="mt-5 text-center">
            <h1 class="text-3xl font-bold text-white sm:text-4xl">{{ activeOtaText.title }}</h1>
            <p class="mt-2 text-base text-slate-300 sm:text-lg">{{ activeOtaText.subtitle }}</p>
          </div>

          <!-- 3 Offline Vector QR Platform Cards -->
          <div class="mt-7 grid grid-cols-1 gap-4 sm:grid-cols-3">
            <div
              v-for="plat in OTA_PLATFORMS"
              :key="plat.id"
              class="flex flex-col items-center rounded-2xl bg-white p-5 text-slate-900 shadow-lg"
            >
              <span class="rounded-full border px-2.5 py-0.5 text-[11px] font-semibold" :class="plat.accent">
                {{ plat.badge }}
              </span>
              <!-- Deterministic Offline SVG QR Placeholder -->
              <svg viewBox="0 0 120 120" class="mt-3 h-36 w-36 rounded-xl border border-slate-100 bg-white p-2">
                <rect x="6" y="6" width="32" height="32" rx="4" fill="#0f172a" />
                <rect x="12" y="12" width="20" height="20" rx="2" fill="#ffffff" />
                <rect x="17" y="17" width="10" height="10" fill="#0f172a" />
                <rect x="82" y="6" width="32" height="32" rx="4" fill="#0f172a" />
                <rect x="88" y="12" width="20" height="20" rx="2" fill="#ffffff" />
                <rect x="93" y="17" width="10" height="10" fill="#0f172a" />
                <rect x="6" y="82" width="32" height="32" rx="4" fill="#0f172a" />
                <rect x="12" y="88" width="20" height="20" rx="2" fill="#ffffff" />
                <rect x="17" y="93" width="10" height="10" fill="#0f172a" />
                <path
                  d="M46 10h8v8h-8zm16 0h12v8H62zm-16 16h14v8H46zm22 10h8v14h-8zM10 46h16v8H10zm24 0h18v12H34zm28 12h12v14H62zm22-12h28v10H84zm0 20h14v12H84zm18 14h10v28h-10zM46 72h14v12H46zm22 16h16v10H68zm-22 16h14v10H46zm38 0h28v10H84z"
                  fill="#0f172a"
                />
                <circle cx="60" cy="60" r="8" fill="#c89d54" />
              </svg>
              <p class="mt-3 text-sm font-bold text-slate-900">{{ plat.name }}</p>
            </div>
          </div>

          <div class="mt-6 rounded-2xl border border-brand-gold/30 bg-brand-gold/10 px-5 py-3.5 text-center text-sm font-medium text-amber-100 sm:text-base">
            {{ activeOtaText.gift }}
          </div>

          <!-- 30s Smooth Countdown Progress Bar -->
          <div class="mt-5">
            <div class="flex items-center justify-between text-xs text-slate-400">
              <span>大屏展示自动倒计时</span>
              <span class="tabular-nums font-semibold text-brand-gold">{{ otaRemainingSec.toFixed(0) }} s</span>
            </div>
            <div class="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-slate-800">
              <div
                class="h-full rounded-full bg-gradient-to-r from-brand-gold to-amber-300 transition-[width] duration-200"
                :style="{ width: `${otaProgressPct}%` }"
              />
            </div>
          </div>
        </section>

        <!-- 3. SHOW_EVENT_BANNER: Activity Main Visual + Real-Time Speech Subtitle -->
        <section
          v-else-if="state.action === 'SHOW_EVENT_BANNER'"
          key="SHOW_EVENT_BANNER"
          class="w-full max-w-4xl rounded-3xl border p-8 text-center shadow-2xl backdrop-blur sm:p-14"
          :class="
            isSafetyWarning
              ? 'border-red-400/60 bg-red-950/75'
              : 'border-brand-gold/45 bg-slate-900/85'
          "
        >
          <div
            class="mx-auto flex h-16 w-16 items-center justify-center rounded-2xl"
            :class="isSafetyWarning ? 'bg-red-500/20 text-red-300' : 'bg-brand-gold/20 text-brand-gold'"
          >
            <ShieldAlert v-if="isSafetyWarning" class="h-9 w-9" />
            <Sparkles v-else class="h-9 w-9" />
          </div>

          <p
            class="mt-4 text-xs font-semibold uppercase tracking-[0.25em]"
            :class="isSafetyWarning ? 'text-red-300' : 'text-brand-gold'"
          >
            {{ isSafetyWarning ? 'Safety Clearance Notice' : 'Lobby Live Event' }}
          </p>

          <h1 class="mt-3 text-3xl font-bold text-white sm:text-5xl">
            {{ state.title || '大堂迎宾活动进行中' }}
          </h1>

          <div
            class="mt-8 rounded-2xl border px-6 py-6 sm:px-10"
            :class="
              isSafetyWarning
                ? 'border-red-400/40 bg-red-900/40 text-red-100'
                : 'border-brand-gold/30 bg-slate-800/75 text-amber-50'
            "
          >
            <p class="text-xl font-medium leading-relaxed sm:text-3xl">
              {{ state.subtitle || '欢迎各位来宾莅临嘉兴南湖雷迪森酒店！' }}
            </p>
          </div>
        </section>

        <!-- 4. IDLE: High-End Hotel Welcome Screen + Real-Time Clock -->
        <section
          v-else
          key="IDLE"
          class="w-full max-w-4xl rounded-3xl border border-brand-gold/30 bg-slate-900/80 p-8 text-center shadow-2xl backdrop-blur sm:p-14"
        >
          <div class="inline-flex items-center gap-2 rounded-full border border-brand-gold/40 bg-brand-gold/10 px-4 py-1.5 text-xs font-semibold text-brand-gold">
            <Clock class="h-3.5 w-3.5" />
            <span>{{ formattedDate }} · {{ formattedClock }}</span>
          </div>

          <h1 class="mt-6 text-4xl font-bold tracking-wide text-white sm:text-5xl">
            {{ state.title || '欢迎莅临嘉兴南湖雷迪森酒店' }}
          </h1>
          <p class="mt-4 text-base leading-relaxed text-slate-300 sm:text-xl">
            {{ state.subtitle || '智元 A3-Ultra 智能迎宾助手为您服务' }}
          </p>

          <div class="mt-10 grid grid-cols-2 gap-3 text-left sm:grid-cols-4">
            <div class="rounded-2xl border border-slate-800 bg-slate-950/60 p-4">
              <p class="text-xs font-semibold text-brand-gold">四语迎宾问答</p>
              <p class="mt-1 text-[11px] text-slate-400">中 / EN / 日本語 / 한국어</p>
            </div>
            <div class="rounded-2xl border border-slate-800 bg-slate-950/60 p-4">
              <p class="text-xs font-semibold text-brand-gold">大堂 11 点带路</p>
              <p class="mt-1 text-[11px] text-slate-400">前台 · 餐厅 · 宴会厅 · 电梯</p>
            </div>
            <div class="rounded-2xl border border-slate-800 bg-slate-950/60 p-4">
              <p class="text-xs font-semibold text-brand-gold">自助入住指引</p>
              <p class="mt-1 text-[11px] text-slate-400">身份证 · 人脸 · 取卡分步引导</p>
            </div>
            <div class="rounded-2xl border border-slate-800 bg-slate-950/60 p-4">
              <p class="text-xs font-semibold text-brand-gold">安全梯控护送</p>
              <p class="mt-1 text-[11px] text-slate-400">授权楼层精准乘梯送达</p>
            </div>
          </div>
        </section>
      </Transition>
    </main>

    <!-- Footer Location Bar -->
    <footer class="relative z-10 flex items-center justify-between px-6 pb-5 text-xs text-slate-500 sm:px-12">
      <span class="inline-flex items-center gap-1.5">
        <MapPin class="h-3.5 w-3.5 text-brand-gold" />
        中国 · 浙江嘉兴南湖
      </span>
      <span>A3-Ultra Embodied Hospitality Hub</span>
    </footer>
  </div>
</template>

<style scoped>
.screen-fade-enter-active,
.screen-fade-leave-active {
  transition: opacity 0.35s ease, transform 0.35s ease;
}
.screen-fade-enter-from {
  opacity: 0;
  transform: translateY(10px) scale(0.99);
}
.screen-fade-leave-to {
  opacity: 0;
  transform: translateY(-10px) scale(0.99);
}
</style>
