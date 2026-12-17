<script setup lang="ts">
import { Camera, Clock, MapPin, ShieldAlert, Sparkles, Star } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import nanhuLandscape from '@/assets/nanhu-landscape.svg'
import HotelBrand from '@/components/HotelBrand.vue'
import { HOTEL_FACILITY_HOURS, HOTEL_PROFILE } from '@/data/hotelCatalog'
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
  { id: 'ctrip', name: '携程旅行 Ctrip', badge: '精选好评榜', accent: 'text-sky-700 border-sky-200 bg-sky-50' },
  { id: 'meituan', name: '美团酒店 Meituan', badge: '品质优选', accent: 'text-nanhu-gold-dark border-nanhu-gold/40 bg-nanhu-gold-wash' },
  { id: 'dianping', name: '大众点评 Dianping', badge: '热门打卡', accent: 'text-nanhu-cinnabar border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash' }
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
  <div class="relative flex min-h-screen w-full flex-col justify-between overflow-hidden bg-gradient-to-b from-nanhu-jade-deep via-nanhu-jade to-nanhu-jade-deep text-nanhu-ivory select-none">
    <!-- Ambient Nanhu Landscape & Lattice Frame -->
    <div class="nanhu-lattice-dark pointer-events-none absolute inset-0 opacity-60" />
    <img
      :src="nanhuLandscape"
      alt=""
      aria-hidden="true"
      class="pointer-events-none absolute inset-x-0 bottom-0 h-[66vh] w-full object-cover object-bottom opacity-35 mix-blend-luminosity"
      style="mask-image: linear-gradient(to bottom, transparent 0%, rgba(0, 0, 0, 0.45) 38%, black 100%); -webkit-mask-image: linear-gradient(to bottom, transparent 0%, rgba(0, 0, 0, 0.45) 38%, black 100%);"
    />
    <div class="pointer-events-none absolute inset-0 bg-gradient-to-b from-nanhu-jade-deep/90 via-nanhu-jade/55 to-nanhu-jade-deep/90" />
    <div class="pointer-events-none absolute -left-24 -top-24 h-96 w-96 rounded-full bg-nanhu-gold/10 blur-3xl" />
    <div class="pointer-events-none absolute -bottom-24 -right-24 h-[28rem] w-[28rem] rounded-full bg-nanhu-jade-soft/25 blur-3xl" />

    <!-- Delicate Gold Corner Brackets -->
    <div class="pointer-events-none absolute inset-4 hidden border border-nanhu-gold/15 sm:block" />

    <!-- Top Brand & Clock Bar (Fullscreen Read-Only, Zero Nav Links) -->
    <header class="relative z-10 flex flex-wrap items-center justify-between gap-4 px-6 pt-5 sm:px-12 sm:pt-7">
      <div class="flex items-center gap-3">
        <HotelBrand light subtitle="LANDISON HOTEL JIAXING NANHU" />
        <span class="hidden rounded border border-nanhu-cinnabar/70 bg-nanhu-cinnabar/85 px-2 py-0.5 font-brush text-xs tracking-widest text-white sm:inline-flex">
          烟雨南湖
        </span>
      </div>

      <div class="flex items-center gap-4 text-right">
        <div class="hidden sm:block">
          <p class="font-serif text-2xl font-bold tabular-nums tracking-wider text-nanhu-gold-light">
            {{ formattedClock }}
          </p>
          <p class="text-xs text-nanhu-celadon/80">{{ formattedDate }}</p>
        </div>
        <span
          class="inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium backdrop-blur-sm"
          :class="
            sseConnected
              ? 'border-emerald-400/40 bg-emerald-500/15 text-emerald-200'
              : 'border-nanhu-gold/40 bg-nanhu-gold/15 text-nanhu-gold-light'
          "
        >
          <span class="h-2 w-2 rounded-full" :class="sseConnected ? 'bg-emerald-400 animate-pulse' : 'bg-nanhu-gold-light'" />
          {{ sseConnected ? 'SSE 实时同步' : '重连中' }}
        </span>
      </div>
    </header>

    <!-- Main Dynamic Stage -->
    <main class="relative z-10 mx-auto flex w-full max-w-6xl flex-1 items-center justify-center px-6 py-6 sm:px-12">
      <Transition name="screen-fade" mode="out-in">
        <!-- 1. SHOW_COUNTDOWN: Fullscreen 3-2-1 Photo Countdown -->
        <section
          v-if="state.action === 'SHOW_COUNTDOWN'"
          key="SHOW_COUNTDOWN"
          class="w-full max-w-3xl rounded-3xl border border-nanhu-gold/45 bg-nanhu-jade-deep/85 p-8 text-center shadow-2xl backdrop-blur-md sm:p-14"
        >
          <div class="mx-auto flex h-16 w-16 items-center justify-center rounded-2xl border border-nanhu-gold/30 bg-nanhu-gold/15 text-nanhu-gold-light">
            <Camera class="h-8 w-8" />
          </div>
          <h1 class="mt-5 font-serif text-3xl font-bold tracking-wide text-white sm:text-4xl">
            {{ state.title || '南湖盛典合影时刻' }}
          </h1>
          <p class="mt-3 text-lg text-nanhu-gold-light sm:text-xl">
            {{ state.subtitle || '请各位来宾看镜头微笑，定格美好瞬间！' }}
          </p>

          <div class="relative mx-auto mt-8 flex h-48 w-48 items-center justify-center">
            <div class="absolute inset-0 rounded-full border-4 border-nanhu-gold/30" />
            <div class="absolute inset-3 rounded-full border border-nanhu-gold-light/35" />
            <div class="absolute inset-0 animate-ping rounded-full border-2 border-nanhu-gold/45" />
            <span class="font-serif text-8xl font-black tabular-nums text-nanhu-gold-light drop-shadow-lg sm:text-9xl">
              {{ state.countdown_sec ?? 3 }}
            </span>
          </div>
        </section>

        <!-- 2. SHOW_OTA_QR: 4-Language Auto-Switching + Local Vector QR Cards + 30s Bar -->
        <section
          v-else-if="state.action === 'SHOW_OTA_QR'"
          key="SHOW_OTA_QR"
          class="w-full rounded-3xl border border-nanhu-gold/40 bg-nanhu-jade-deep/88 p-6 shadow-2xl backdrop-blur-md sm:p-10"
        >
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div class="flex items-center gap-2">
              <Star class="h-6 w-6 fill-nanhu-gold-light text-nanhu-gold-light" />
              <span class="text-sm font-semibold tracking-wider text-nanhu-gold-light">五星好评专属礼遇</span>
            </div>
            <div class="flex items-center gap-1.5">
              <span
                v-for="(copy, code) in OTA_COPY"
                :key="code"
                class="rounded-full px-3 py-1 text-xs font-semibold transition"
                :class="
                  activeOtaLang === code
                    ? 'bg-nanhu-gold-light text-nanhu-jade-deep'
                    : 'border border-nanhu-gold/25 bg-nanhu-jade/70 text-nanhu-celadon/80'
                "
              >
                {{ copy.label }}
              </span>
            </div>
          </div>

          <div class="mt-5 text-center">
            <h1 class="font-serif text-3xl font-bold text-white sm:text-4xl">{{ activeOtaText.title }}</h1>
            <p class="mt-2 text-base text-nanhu-celadon/90 sm:text-lg">{{ activeOtaText.subtitle }}</p>
          </div>

          <!-- 3 Offline Vector QR Platform Cards -->
          <div class="mt-7 grid grid-cols-1 gap-4 sm:grid-cols-3">
            <div
              v-for="plat in OTA_PLATFORMS"
              :key="plat.id"
              class="flex flex-col items-center rounded-2xl border border-nanhu-gold/40 bg-nanhu-ivory p-5 text-nanhu-ink shadow-xl"
            >
              <span class="rounded-full border px-2.5 py-0.5 text-[11px] font-semibold" :class="plat.accent">
                {{ plat.badge }}
              </span>
              <!-- Deterministic Offline SVG QR Placeholder -->
              <svg viewBox="0 0 120 120" class="mt-3 h-36 w-36 rounded-xl border border-nanhu-border bg-white p-2">
                <rect x="6" y="6" width="32" height="32" rx="4" fill="#16312a" />
                <rect x="12" y="12" width="20" height="20" rx="2" fill="#fbf9f4" />
                <rect x="17" y="17" width="10" height="10" fill="#16312a" />
                <rect x="82" y="6" width="32" height="32" rx="4" fill="#16312a" />
                <rect x="88" y="12" width="20" height="20" rx="2" fill="#fbf9f4" />
                <rect x="93" y="17" width="10" height="10" fill="#16312a" />
                <rect x="6" y="82" width="32" height="32" rx="4" fill="#16312a" />
                <rect x="12" y="88" width="20" height="20" rx="2" fill="#fbf9f4" />
                <rect x="17" y="93" width="10" height="10" fill="#16312a" />
                <path
                  d="M46 10h8v8h-8zm16 0h12v8H62zm-16 16h14v8H46zm22 10h8v14h-8zM10 46h16v8H10zm24 0h18v12H34zm28 12h12v14H62zm22-12h28v10H84zm0 20h14v12H84zm18 14h10v28h-10zM46 72h14v12H46zm22 16h16v10H68zm-22 16h14v10H46zm38 0h28v10H84z"
                  fill="#16312a"
                />
                <circle cx="60" cy="60" r="8" fill="#c49a52" />
              </svg>
              <p class="mt-3 font-serif text-sm font-bold text-nanhu-jade">{{ plat.name }}</p>
            </div>
          </div>

          <div class="mt-6 rounded-2xl border border-nanhu-gold/35 bg-nanhu-gold/15 px-5 py-3.5 text-center text-sm font-medium text-nanhu-gold-light sm:text-base">
            {{ activeOtaText.gift }}
          </div>

          <!-- 30s Smooth Countdown Progress Bar -->
          <div class="mt-5">
            <div class="flex items-center justify-between text-xs text-nanhu-celadon/80">
              <span>大屏展示自动倒计时</span>
              <span class="tabular-nums font-semibold text-nanhu-gold-light">{{ otaRemainingSec.toFixed(0) }} s</span>
            </div>
            <div class="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-nanhu-jade">
              <div
                class="h-full rounded-full bg-gradient-to-r from-nanhu-gold to-nanhu-gold-light transition-[width] duration-200"
                :style="{ width: `${otaProgressPct}%` }"
              />
            </div>
          </div>
        </section>

        <!-- 3. SHOW_EVENT_BANNER: Activity Main Visual + Real-Time Speech Subtitle -->
        <section
          v-else-if="state.action === 'SHOW_EVENT_BANNER'"
          key="SHOW_EVENT_BANNER"
          class="w-full max-w-4xl rounded-3xl border p-8 text-center shadow-2xl backdrop-blur-md sm:p-14"
          :class="
            isSafetyWarning
              ? 'border-red-400/60 bg-red-950/85'
              : 'border-nanhu-gold/45 bg-nanhu-jade-deep/85'
          "
        >
          <div
            class="mx-auto flex h-16 w-16 items-center justify-center rounded-2xl border"
            :class="
              isSafetyWarning
                ? 'border-red-400/40 bg-red-500/20 text-red-200'
                : 'border-nanhu-gold/35 bg-nanhu-gold/15 text-nanhu-gold-light'
            "
          >
            <ShieldAlert v-if="isSafetyWarning" class="h-9 w-9" />
            <Sparkles v-else class="h-9 w-9" />
          </div>

          <p
            class="mt-4 text-xs font-semibold uppercase tracking-[0.25em]"
            :class="isSafetyWarning ? 'text-red-300' : 'text-nanhu-gold-light'"
          >
            {{ isSafetyWarning ? 'Safety Clearance Notice' : 'Lobby Live Event' }}
          </p>

          <h1 class="mt-3 font-serif text-3xl font-bold text-white sm:text-5xl">
            {{ state.title || '大堂迎宾活动进行中' }}
          </h1>

          <div
            class="mt-8 rounded-2xl border px-6 py-6 sm:px-10"
            :class="
              isSafetyWarning
                ? 'border-red-400/40 bg-red-900/45 text-red-100'
                : 'border-nanhu-gold/30 bg-nanhu-jade/75 text-nanhu-ivory'
            "
          >
            <p class="font-serif text-xl font-medium leading-relaxed sm:text-3xl">
              {{ state.subtitle || '欢迎各位来宾莅临嘉兴南湖雷迪森酒店！' }}
            </p>
          </div>
        </section>

        <!-- 4. IDLE: High-End Hotel Welcome Screen + Real-Time Clock + Facility Hours -->
        <section
          v-else
          key="IDLE"
          class="w-full max-w-5xl rounded-3xl border border-nanhu-gold/35 bg-nanhu-jade-deep/80 p-7 text-center shadow-2xl backdrop-blur-md sm:p-12"
        >
          <div class="inline-flex items-center gap-2 rounded-full border border-nanhu-gold/40 bg-nanhu-gold/10 px-4 py-1.5 text-xs font-semibold text-nanhu-gold-light">
            <Clock class="h-3.5 w-3.5" />
            <span>{{ formattedDate }} · {{ formattedClock }}</span>
          </div>

          <p class="mt-5 font-brush text-4xl tracking-[0.22em] text-nanhu-gold-light/95 sm:text-5xl">
            欢迎莅临
          </p>

          <h1 class="mt-2 font-serif text-3xl font-bold tracking-wider text-white sm:text-5xl">
            {{ state.title || '欢迎莅临嘉兴南湖雷迪森酒店' }}
          </h1>

          <div class="mx-auto mt-4 h-px w-48 bg-gradient-to-r from-transparent via-nanhu-gold/70 to-transparent" />

          <p class="mx-auto mt-4 max-w-2xl text-sm leading-relaxed text-nanhu-celadon/90 sm:text-lg">
            {{ state.subtitle || '智元 A3-Ultra 智能迎宾助手为您服务' }}
          </p>

          <!-- 4 Core Embodied Concierge Services -->
          <div class="mt-8 grid grid-cols-2 gap-3 text-left sm:grid-cols-4">
            <div class="rounded-2xl border border-nanhu-gold/20 bg-nanhu-jade/65 p-4 backdrop-blur-sm">
              <p class="font-serif text-sm font-bold text-nanhu-gold-light">四语迎宾问答</p>
              <p class="mt-1 text-[11px] text-nanhu-celadon/80">中 / EN / 日本語 / 한국어</p>
            </div>
            <div class="rounded-2xl border border-nanhu-gold/20 bg-nanhu-jade/65 p-4 backdrop-blur-sm">
              <p class="font-serif text-sm font-bold text-nanhu-gold-light">大堂 11 点带路</p>
              <p class="mt-1 text-[11px] text-nanhu-celadon/80">前台 · 餐厅 · 宴会厅 · 电梯</p>
            </div>
            <div class="rounded-2xl border border-nanhu-gold/20 bg-nanhu-jade/65 p-4 backdrop-blur-sm">
              <p class="font-serif text-sm font-bold text-nanhu-gold-light">自助入住指引</p>
              <p class="mt-1 text-[11px] text-nanhu-celadon/80">身份证 · 人脸 · 取卡分步引导</p>
            </div>
            <div class="rounded-2xl border border-nanhu-gold/20 bg-nanhu-jade/65 p-4 backdrop-blur-sm">
              <p class="font-serif text-sm font-bold text-nanhu-gold-light">安全梯控护送</p>
              <p class="mt-1 text-[11px] text-nanhu-celadon/80">授权楼层精准乘梯送达</p>
            </div>
          </div>

          <!-- Hotel Dining & Wellness Hours -->
          <div class="mt-6 border-t border-nanhu-gold/20 pt-5 text-left">
            <p class="mb-2.5 text-center text-[11px] font-semibold uppercase tracking-[0.22em] text-nanhu-gold-light/85">
              酒店餐饮与康体营业礼遇指南
            </p>
            <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
              <div
                v-for="fac in HOTEL_FACILITY_HOURS"
                :key="fac.name"
                class="rounded-xl border border-nanhu-gold/15 bg-nanhu-jade-deep/65 px-3.5 py-2.5"
              >
                <div class="flex items-center justify-between gap-2">
                  <span class="font-serif text-xs font-bold text-white">{{ fac.name }}</span>
                  <span class="rounded bg-nanhu-gold/20 px-1.5 py-0.5 text-[10px] font-semibold text-nanhu-gold-light">
                    {{ fac.floor }}
                  </span>
                </div>
                <p class="mt-1 text-xs font-medium tabular-nums text-nanhu-gold-light/95">{{ fac.hours }}</p>
                <p class="mt-0.5 text-[10px] text-nanhu-celadon/75">{{ fac.desc }}</p>
              </div>
            </div>
          </div>
        </section>
      </Transition>
    </main>

    <!-- Footer Location Bar -->
    <footer class="relative z-10 flex flex-wrap items-center justify-between gap-2 px-6 pb-5 text-xs text-nanhu-celadon/75 sm:px-12">
      <span class="inline-flex items-center gap-1.5">
        <MapPin class="h-3.5 w-3.5 text-nanhu-gold-light" />
        {{ HOTEL_PROFILE.address }}
      </span>
      <span class="tracking-wider text-nanhu-gold-light/80">Landison Hotel Jiaxing Nanhu · A3-Ultra 具身礼宾</span>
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
