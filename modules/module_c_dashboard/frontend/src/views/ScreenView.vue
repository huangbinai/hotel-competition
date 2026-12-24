<script setup lang="ts">
import { Camera, ShieldAlert, Sparkles, Star } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import ctripHotel from '@/assets/ctrip-hotel.png'
import pagoda from '@/assets/nanhu-pagoda.svg'
import HotelBrand from '@/components/HotelBrand.vue'
import { HOTEL_PROFILE } from '@/data/hotelCatalog'
import { api, withBase } from '@/services/api'
import type { ScreenState } from '@/types/api'

const languages = ['zh', 'en', 'ja', 'ko'] as const
const OTA_COPY = {
  zh: {
    label: '中文', title: '欢迎分享您的入住体验',
    subtitle: '离店后，请在原预订平台打开酒店订单，按提示填写真实评价。',
    hotel: '查看酒店与住客点评', review: '扫码前往评价', timer: '返回欢迎屏',
    gift: '如需了解酒店礼遇，请咨询大堂前台。'
  },
  en: {
    label: 'EN', title: 'How was your stay?',
    subtitle: 'After checkout, open your reservation on the original booking platform to share your experience.',
    hotel: 'View hotel and guest reviews', review: 'Scan to review', timer: 'Welcome screen in',
    gift: 'Ask the front desk about guest benefits.'
  },
  ja: {
    label: '日本語', title: 'ご宿泊の感想をお聞かせください',
    subtitle: 'チェックアウト後、ご利用の予約サイトの予約履歴からクチコミをご投稿ください。',
    hotel: 'ホテル情報とクチコミを見る', review: 'スキャンして投稿', timer: '案内画面に戻るまで',
    gift: 'ご宿泊特典についてはフロントにお問い合わせください。'
  },
  ko: {
    label: '한국어', title: '투숙 경험을 들려주세요',
    subtitle: '체크아웃 후 예약하신 플랫폼의 예약 내역에서 솔직한 후기를 남겨 주세요.',
    hotel: '호텔 정보 및 후기 보기', review: '스캔하여 후기 작성', timer: '환영 화면으로 돌아가기까지',
    gift: '투숙객 혜택은 프런트 데스크에 문의해 주세요.'
  }
}

// Only hotel-supplied review codes may be labelled as review links.
const reviewCodes = import.meta.glob<string>('../assets/qr/*.png', { eager: true, import: 'default' })
const platforms = [
  { id: 'ctrip', name: '携程旅行 Ctrip' },
  { id: 'meituan', name: '美团酒店 Meituan' },
  { id: 'dianping', name: '大众点评 Dianping' }
]
const failedImages = ref(new Set<string>())
const otaPlatforms = computed(() => platforms.flatMap(platform => {
  const review = reviewCodes[`../assets/qr/${platform.id}.png`]
  const useReview = Boolean(review && !failedImages.value.has(review))
  const src = useReview ? review : platform.id === 'ctrip' ? ctripHotel : ''
  return src && !failedImages.value.has(src) ? [{ ...platform, src, useReview }] : []
}))

const welcome: ScreenState = {
  action: 'IDLE', lang: 'zh', duration_sec: 1, title: HOTEL_PROFILE.name,
  subtitle: '智能迎宾助手为您服务', countdown_sec: null
}
const state = ref<ScreenState>(welcome)

const sseConnected = ref(false)
const nowTime = ref(new Date())
const activeOtaLang = ref<typeof languages[number]>('zh')
const otaRemainingSec = ref(0)
let es: EventSource | null = null
let reconnectTimer: number | null = null
let clockTimer: number | null = null
let otaTickTimer: number | undefined
let receivedStreamState = false
let disposed = false
let lastOtaEventId: string | undefined

const formattedClock = computed(() =>
  nowTime.value.toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' })
)

const formattedDate = computed(() =>
  nowTime.value.toLocaleDateString('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: 'long', day: 'numeric', weekday: 'long' })
)

const isSafetyWarning = computed(() => (state.value.title || '').includes('净空'))
const EXPRESSION_IDS = [
  'smile', 'welcome', 'happy', 'apology', 'neutral',
  'love', 'celebrate', 'wink', 'guiding', 'listening', 'farewell'
]
const activeExpression = computed(() => {
  const id = state.value.expression_id
  return id && EXPRESSION_IDS.includes(id) ? id : null
})
const EXPRESSION_META: Record<string, { label: string; color: string }> = {
  smile: { label: '礼貌微笑 · Warm Smile', color: 'border-emerald-300/60 bg-emerald-500/20 text-emerald-100' },
  welcome: { label: '热情迎宾 · Welcome', color: 'border-nanhu-gold/70 bg-nanhu-gold/20 text-nanhu-gold-light' },
  happy: { label: '开心庆祝 · Joyful', color: 'border-amber-300/70 bg-amber-400/20 text-amber-100' },
  love: { label: '比心祝福 · Warm Love', color: 'border-rose-300/70 bg-rose-500/20 text-rose-100' },
  celebrate: { label: '盛典欢呼 · Celebrate', color: 'border-yellow-300/80 bg-yellow-400/20 text-yellow-100' },
  wink: { label: '俏皮眨眼 · Playful Wink', color: 'border-fuchsia-300/60 bg-fuchsia-500/20 text-fuchsia-100' },
  guiding: { label: '引导指路 · Guiding Way', color: 'border-teal-300/70 bg-teal-500/20 text-teal-100' },
  listening: { label: '倾听专注 · Listening', color: 'border-cyan-300/70 bg-cyan-500/20 text-cyan-100' },
  farewell: { label: '礼貌送别 · Farewell', color: 'border-indigo-300/60 bg-indigo-500/20 text-indigo-100' },
  apology: { label: '安抚致歉 · Apology', color: 'border-sky-300/60 bg-sky-500/20 text-sky-100' },
  neutral: { label: '待机守候 · Standby', color: 'border-nanhu-celadon/60 bg-nanhu-jade/60 text-nanhu-celadon' }
}

const otaDurationSec = computed(() => Math.max(1, Number(state.value.duration_sec) || 30))
const otaProgressPct = computed(() => Math.min(100, otaRemainingSec.value / otaDurationSec.value * 100))
const activeOtaText = computed(() => OTA_COPY[activeOtaLang.value])

function applyScreenState(next: ScreenState) {
  if (!next || !['IDLE', 'SHOW_EVENT_BANNER', 'SHOW_COUNTDOWN', 'SHOW_OTA_QR'].includes(next.action)) return
  if (next.action === 'SHOW_OTA_QR' && next.event_id && next.event_id === lastOtaEventId) return
  window.clearInterval(otaTickTimer)
  state.value = next
  if (next.action !== 'SHOW_OTA_QR') return

  lastOtaEventId = next.event_id
  const now = Date.now()
  const timestamp = Date.parse(next.timestamp || '')
  // HTTP snapshots and SSE reconnects can replay a long-expired Hub event.
  const start = Number.isFinite(timestamp) ? Math.min(now, timestamp) : now
  const expires = start + otaDurationSec.value * 1000
  const firstLang = Math.max(0, languages.findIndex(lang => lang === next.lang))
  function tick() {
    const current = Date.now()
    if (current >= expires) {
      window.clearInterval(otaTickTimer)
      state.value = welcome
      return
    }
    otaRemainingSec.value = (expires - current) / 1000
    const offset = Math.floor(Math.max(0, current - start) / 4000)
    activeOtaLang.value = languages[(firstLang + offset) % languages.length]
  }
  tick()
  if (state.value.action === 'SHOW_OTA_QR') otaTickTimer = window.setInterval(tick, 200)
}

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
      applyScreenState(next)
      receivedStreamState = true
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

  connectSse()
  try {
    const snapshot = await api.getScreenState()
    if (!disposed && !receivedStreamState) applyScreenState(snapshot)
  } catch {
    // Fallback to initial SSE push
  }
})

onBeforeUnmount(() => {
  disposed = true
  window.clearInterval(otaTickTimer)
  if (clockTimer !== null) window.clearInterval(clockTimer)
  if (reconnectTimer !== null) window.clearTimeout(reconnectTimer)
  es?.close()
  es = null
})
</script>

<template>
  <div class="screen relative isolate flex min-h-screen w-full select-none flex-col overflow-hidden text-white">
    <img :src="pagoda" alt="" class="scenery pointer-events-none absolute right-0 -z-10 max-w-none" />
    <header class="flex items-center justify-between gap-3 px-[5vw] pt-[4vh]">
      <HotelBrand light class="min-w-0 max-sm:[&_.hotel-brand-en]:hidden" />
      <div class="shrink-0 text-right">
        <p class="text-xl font-medium tabular-nums sm:text-3xl">{{ formattedClock }}</p>
        <p class="mt-1 hidden text-sm text-nanhu-celadon sm:block">{{ formattedDate }}</p>
        <p v-if="!sseConnected" role="status" class="text-xs text-nanhu-gold-light">正在连接</p>
      </div>
    </header>
    <main class="flex flex-1 items-center justify-center px-[5vw] py-6">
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

        <!-- 2. Four-language review guidance -->
        <section
          v-else-if="state.action === 'SHOW_OTA_QR'"
          key="SHOW_OTA_QR"
          :lang="activeOtaLang"
          class="ota-panel w-full max-w-5xl rounded-3xl border border-nanhu-gold/40 bg-nanhu-jade-deep/95 p-5 shadow-2xl sm:p-7"
        >
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div class="flex items-center gap-2">
              <Star class="h-6 w-6 fill-nanhu-gold-light text-nanhu-gold-light" />
              <span class="text-sm font-semibold tracking-wider text-nanhu-gold-light">{{ HOTEL_PROFILE.enName }}</span>
            </div>
            <div class="flex flex-wrap items-center gap-1.5">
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

          <div v-if="otaPlatforms.length" class="mt-5 flex flex-wrap justify-center gap-4">
            <figure
              v-for="plat in otaPlatforms" :key="plat.src"
              class="flex w-full max-w-[16rem] flex-col items-center rounded-2xl bg-nanhu-ivory px-3 py-4 text-center text-nanhu-ink"
            >
              <img :src="plat.src" :alt="`${plat.name} · ${plat.useReview ? activeOtaText.review : activeOtaText.hotel}`"
                class="aspect-square w-[clamp(9rem,22vh,13rem)] bg-white object-contain" @error="failedImages.add(plat.src)" />
              <figcaption class="mt-2 text-sm text-nanhu-jade">
                <strong class="block text-base">{{ plat.name }}</strong>
                {{ plat.useReview ? activeOtaText.review : activeOtaText.hotel }}
              </figcaption>
            </figure>
          </div>

          <div class="ota-benefits mt-6 rounded-2xl border border-nanhu-gold/35 bg-nanhu-gold/15 px-5 py-3.5 text-center text-sm font-medium text-nanhu-gold-light sm:text-base">
            {{ activeOtaText.gift }}
          </div>

          <div class="mt-5">
            <div class="flex items-center justify-between text-xs text-nanhu-celadon/80">
              <span>{{ activeOtaText.timer }}</span>
              <span class="tabular-nums font-semibold text-nanhu-gold-light">{{ Math.ceil(otaRemainingSec) }} s</span>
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
            v-if="activeExpression"
            class="expr-face mx-auto flex h-36 w-56 items-center justify-center rounded-[2.5rem] border-2 shadow-inner sm:h-44 sm:w-64"
            :class="EXPRESSION_META[activeExpression]?.color"
            :data-expression="activeExpression"
          >
            <svg viewBox="0 0 220 120" class="h-full w-full p-5" aria-hidden="true">
              <template v-if="activeExpression === 'happy'">
                <path d="M52 54 Q70 30 88 54" fill="none" stroke="currentColor" stroke-width="10" stroke-linecap="round" />
                <path d="M132 54 Q150 30 168 54" fill="none" stroke="currentColor" stroke-width="10" stroke-linecap="round" />
                <path d="M76 76 Q110 108 144 76" fill="none" stroke="currentColor" stroke-width="9" stroke-linecap="round" />
              </template>
              <template v-else-if="activeExpression === 'welcome'">
                <circle cx="72" cy="48" r="13" fill="currentColor" />
                <circle cx="148" cy="48" r="13" fill="currentColor" />
                <path d="M78 78 Q110 102 142 78" fill="none" stroke="currentColor" stroke-width="8" stroke-linecap="round" />
              </template>
              <template v-else-if="activeExpression === 'smile'">
                <path d="M56 50 Q72 38 88 50" fill="none" stroke="currentColor" stroke-width="9" stroke-linecap="round" />
                <path d="M132 50 Q148 38 164 50" fill="none" stroke="currentColor" stroke-width="9" stroke-linecap="round" />
                <path d="M84 78 Q110 96 136 78" fill="none" stroke="currentColor" stroke-width="8" stroke-linecap="round" />
              </template>
              <template v-else-if="activeExpression === 'love'">
                <path d="M72 60 C56 48 56 30 72 40 C88 30 88 48 72 60 Z" fill="currentColor" class="expr-pulse" />
                <path d="M148 60 C132 48 132 30 148 40 C164 30 164 48 148 60 Z" fill="currentColor" class="expr-pulse" />
                <path d="M84 80 Q110 100 136 80" fill="none" stroke="currentColor" stroke-width="8" stroke-linecap="round" />
              </template>
              <template v-else-if="activeExpression === 'celebrate'">
                <path d="M72 28 L77 42 L92 42 L80 51 L84 65 L72 56 L60 65 L64 51 L52 42 L67 42 Z" fill="currentColor" class="expr-pulse" />
                <path d="M148 28 L153 42 L168 42 L156 51 L160 65 L148 56 L136 65 L140 51 L128 42 L143 42 Z" fill="currentColor" class="expr-pulse" />
                <path d="M74 74 Q110 112 146 74 Z" fill="currentColor" opacity="0.9" />
              </template>
              <template v-else-if="activeExpression === 'wink'">
                <circle cx="72" cy="48" r="12" fill="currentColor" />
                <path d="M132 48 Q148 38 164 48" fill="none" stroke="currentColor" stroke-width="9" stroke-linecap="round" />
                <path d="M80 78 Q110 98 142 74" fill="none" stroke="currentColor" stroke-width="8" stroke-linecap="round" />
                <circle cx="176" cy="30" r="5" fill="currentColor" class="expr-pulse" />
              </template>
              <template v-else-if="activeExpression === 'guiding'">
                <path d="M56 48 Q72 38 88 48" fill="none" stroke="currentColor" stroke-width="8" stroke-linecap="round" />
                <circle cx="144" cy="48" r="10" fill="currentColor" />
                <path d="M168 48 L192 48 M182 38 L194 48 L182 58" fill="none" stroke="currentColor" stroke-width="7" stroke-linecap="round" stroke-linejoin="round" class="expr-nudge" />
                <path d="M84 80 Q110 94 136 80" fill="none" stroke="currentColor" stroke-width="8" stroke-linecap="round" />
              </template>
              <template v-else-if="activeExpression === 'listening'">
                <circle cx="72" cy="50" r="12" fill="currentColor" />
                <circle cx="148" cy="50" r="12" fill="currentColor" />
                <line x1="92" y1="84" x2="128" y2="84" stroke="currentColor" stroke-width="7" stroke-linecap="round" />
                <path d="M178 38 Q192 50 178 62" fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="round" class="expr-pulse" />
                <path d="M188 28 Q208 50 188 72" fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="round" opacity="0.65" class="expr-pulse" />
              </template>
              <template v-else-if="activeExpression === 'farewell'">
                <path d="M56 52 Q72 34 88 52" fill="none" stroke="currentColor" stroke-width="9" stroke-linecap="round" />
                <path d="M132 52 Q148 34 164 52" fill="none" stroke="currentColor" stroke-width="9" stroke-linecap="round" />
                <path d="M82 78 Q110 96 138 78" fill="none" stroke="currentColor" stroke-width="8" stroke-linecap="round" />
                <path d="M176 28 Q186 20 194 28 Q202 36 192 46" fill="none" stroke="currentColor" stroke-width="6" stroke-linecap="round" class="expr-wave" />
              </template>
              <template v-else-if="activeExpression === 'apology'">
                <path d="M54 44 L86 52" fill="none" stroke="currentColor" stroke-width="8" stroke-linecap="round" />
                <path d="M166 44 L134 52" fill="none" stroke="currentColor" stroke-width="8" stroke-linecap="round" />
                <circle cx="72" cy="60" r="8" fill="currentColor" />
                <circle cx="148" cy="60" r="8" fill="currentColor" />
                <path d="M88 90 Q110 78 132 90" fill="none" stroke="currentColor" stroke-width="7" stroke-linecap="round" />
              </template>
              <template v-else>
                <rect x="60" y="40" width="24" height="16" rx="8" fill="currentColor" />
                <rect x="136" y="40" width="24" height="16" rx="8" fill="currentColor" />
                <line x1="88" y1="82" x2="132" y2="82" stroke="currentColor" stroke-width="7" stroke-linecap="round" />
              </template>
            </svg>
          </div>
          <div
            v-else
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
            {{
              isSafetyWarning
                ? 'Safety Clearance Notice'
                : activeExpression
                  ? EXPRESSION_META[activeExpression]?.label
                  : 'Lobby Live Event'
            }}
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

        <section v-else key="IDLE" class="w-full text-center">
          <p v-if="!state.title?.startsWith('欢迎莅临')" class="welcome font-brush tracking-[0.22em] text-nanhu-gold-light">欢迎莅临</p>
          <h1 class="hotel-title mt-3 font-serif font-semibold leading-tight">{{ state.title || HOTEL_PROFILE.name }}</h1>
        </section>
      </Transition>
    </main>

  </div>
</template>

<style scoped>
.screen { min-height: 100svh; background: linear-gradient(115deg, #0c302d 15%, #164d46 75%, #285e56); }
.scenery { width: 115%; bottom: 22%; }
.welcome { font-size: clamp(2rem, 3.8vw, 5rem); }
.hotel-title { font-size: clamp(1.65rem, 4.5vw, 6rem); }
@media (max-width: 1023px) {
  .scenery { width: 150%; opacity: 0.45; bottom: 28%; }
}
@media (max-width: 639px) {
  .scenery { width: 180%; opacity: 0.4; bottom: 32%; }
}
@media (max-height: 800px) {
  main { padding-block: 0.75rem; }
  .ota-panel { padding-block: 1rem; }
  .ota-panel > div + div { margin-top: 0.75rem; }
  .ota-panel figure, .ota-benefits { padding-block: 0.5rem; }
}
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
.expr-face {
  animation: expr-float 2.6s ease-in-out infinite;
}
.expr-pulse {
  transform-box: fill-box;
  transform-origin: center;
  animation: expr-pulse 1.4s ease-in-out infinite;
}
.expr-nudge {
  animation: expr-nudge 1.2s ease-in-out infinite;
}
.expr-wave {
  transform-box: fill-box;
  transform-origin: bottom center;
  animation: expr-wave 1.6s ease-in-out infinite;
}
@keyframes expr-float {
  0%, 100% { transform: translateY(0) scale(1); }
  50% { transform: translateY(-6px) scale(1.02); }
}
@keyframes expr-pulse {
  0%, 100% { transform: scale(1); opacity: 1; }
  50% { transform: scale(1.12); opacity: 0.8; }
}
@keyframes expr-nudge {
  0%, 100% { transform: translateX(0); }
  50% { transform: translateX(6px); }
}
@keyframes expr-wave {
  0%, 100% { transform: rotate(0deg); }
  25% { transform: rotate(-12deg); }
  75% { transform: rotate(10deg); }
}
</style>
