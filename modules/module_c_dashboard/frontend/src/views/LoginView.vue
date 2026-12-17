<script setup lang="ts">
import { ArrowRight, Lock, MapPin, MonitorPlay, User } from 'lucide-vue-next'
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import nanhuLandscape from '@/assets/nanhu-landscape.svg'
import HotelBrand from '@/components/HotelBrand.vue'
import { HOTEL_PROFILE } from '@/data/hotelCatalog'
import { api } from '@/services/api'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()

const username = ref('manager')
const password = ref('')
const loading = ref(false)
const errorMsg = ref('')

async function handleSubmit() {
  if (!username.value.trim() || !password.value) {
    errorMsg.value = '请输入店长账号与密码'
    return
  }
  loading.value = true
  errorMsg.value = ''
  try {
    const res = await api.login(username.value.trim(), password.value)
    authStore.setSession(res.access_token, res.username)
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/'
    router.replace(redirect || '/')
  } catch (err) {
    errorMsg.value = (err as Error).message === 'invalid_credentials' ? '账号或密码错误' : (err as Error).message
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="relative flex min-h-screen items-center justify-center overflow-hidden bg-nanhu-jade-deep px-4 py-8 sm:px-6 lg:px-10">
    <!-- Subtle Ambient Backdrop -->
    <div class="nanhu-lattice-dark pointer-events-none absolute inset-0 opacity-70" />
    <div class="pointer-events-none absolute -left-32 -top-32 h-96 w-96 rounded-full bg-nanhu-gold/10 blur-3xl" />
    <div class="pointer-events-none absolute -bottom-32 -right-24 h-[28rem] w-[28rem] rounded-full bg-nanhu-jade-soft/20 blur-3xl" />

    <div class="relative z-10 grid w-full max-w-5xl overflow-hidden rounded-3xl border border-nanhu-gold/25 bg-nanhu-ivory shadow-[0_28px_70px_-20px_rgba(6,16,13,0.75)] lg:grid-cols-12">
      <!-- Left: Nanhu Lake Landscape & Brand Story -->
      <section class="relative flex flex-col justify-between overflow-hidden bg-nanhu-jade px-7 py-8 text-nanhu-ivory sm:px-10 sm:py-10 lg:col-span-7">
        <img
          :src="nanhuLandscape"
          alt=""
          aria-hidden="true"
          class="pointer-events-none absolute inset-0 h-full w-full object-cover object-bottom opacity-35 mix-blend-luminosity"
        />
        <div class="pointer-events-none absolute inset-0 bg-gradient-to-b from-nanhu-jade/95 via-nanhu-jade/70 to-nanhu-jade-deep/95" />

        <div class="relative z-10 flex items-center justify-between gap-3">
          <HotelBrand light />
          <span class="rounded border border-nanhu-cinnabar/70 bg-nanhu-cinnabar/85 px-2 py-0.5 font-brush text-sm tracking-widest text-nanhu-ivory shadow-sm">
            南湖
          </span>
        </div>

        <div class="relative z-10 my-10 sm:my-14">
          <div class="flex flex-wrap items-baseline gap-4">
            <span class="font-brush text-5xl tracking-[0.14em] text-nanhu-gold-light drop-shadow sm:text-6xl">
              烟雨南湖
            </span>
            <span class="rounded-full border border-nanhu-gold/40 bg-nanhu-jade-deep/60 px-3 py-1 font-brush text-lg tracking-[0.2em] text-nanhu-ivory/90">
              礼遇江南
            </span>
          </div>

          <p class="mt-5 font-serif text-lg tracking-wider text-nanhu-ivory sm:text-xl">
            {{ HOTEL_PROFILE.motto }}
          </p>
          <p class="mt-2.5 max-w-md text-xs leading-relaxed text-nanhu-celadon/85 sm:text-sm">
            智元 A3-Ultra 具身迎宾中枢统一联动大堂 11 处礼宾点位、四语问询、自助入住引导与电梯安全梯控，守候每一位宾客的江南旅居时刻。
          </p>
        </div>

        <div class="relative z-10 space-y-3 border-t border-nanhu-gold/25 pt-5">
          <div class="grid grid-cols-3 gap-2 text-center sm:gap-2.5 sm:text-left">
            <div class="rounded-xl border border-nanhu-gold/20 bg-nanhu-jade-deep/55 px-2.5 py-2.5 backdrop-blur-sm sm:px-3">
              <p class="font-serif text-base font-bold text-nanhu-gold-light tabular-nums">22 层</p>
              <p class="mt-0.5 text-[11px] text-nanhu-celadon/80">科技城地标</p>
            </div>
            <div class="rounded-xl border border-nanhu-gold/20 bg-nanhu-jade-deep/55 px-2.5 py-2.5 backdrop-blur-sm sm:px-3">
              <p class="font-serif text-base font-bold text-nanhu-gold-light tabular-nums">225 间</p>
              <p class="mt-0.5 text-[11px] text-nanhu-celadon/80">智能客房</p>
            </div>
            <div class="rounded-xl border border-nanhu-gold/20 bg-nanhu-jade-deep/55 px-2.5 py-2.5 backdrop-blur-sm sm:px-3">
              <p class="font-serif text-base font-bold text-nanhu-gold-light tabular-nums">11 点位</p>
              <p class="mt-0.5 text-[11px] text-nanhu-celadon/80">大堂导览</p>
            </div>
          </div>
          <p class="flex items-center gap-1.5 text-[11px] text-nanhu-celadon/75">
            <MapPin class="h-3.5 w-3.5 shrink-0 text-nanhu-gold-light" />
            <span>{{ HOTEL_PROFILE.address }}</span>
          </p>
        </div>
      </section>

      <!-- Right: Manager Concierge Sign-In Form -->
      <section class="nanhu-lattice-light flex flex-col justify-between bg-nanhu-ivory px-7 py-8 sm:px-10 sm:py-10 lg:col-span-5">
        <div>
          <div class="flex items-center justify-between">
            <span class="text-[11px] font-semibold uppercase tracking-[0.22em] text-nanhu-gold-dark">
              Concierge Console
            </span>
            <span class="h-px flex-1 bg-gradient-to-r from-nanhu-gold/40 to-transparent ml-3" />
          </div>

          <h1 class="mt-3 font-serif text-2xl font-bold tracking-wide text-nanhu-jade">
            店长端礼宾中枢
          </h1>
          <p class="mt-1.5 text-xs leading-relaxed text-nanhu-ink-muted">
            请验证值班店长身份，进入嘉兴南湖雷迪森酒店服务态势与迎宾演出调度台。
          </p>

          <form class="mt-7 space-y-4" @submit.prevent="handleSubmit">
            <div>
              <label class="block text-xs font-semibold text-nanhu-jade">店长账号</label>
              <div class="relative mt-1.5">
                <User class="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-nanhu-ink-subtle" />
                <input
                  v-model="username"
                  type="text"
                  autocomplete="username"
                  class="w-full rounded-xl border border-nanhu-border bg-white py-2.5 pl-10 pr-3 text-sm text-nanhu-ink placeholder-nanhu-ink-subtle transition focus:border-nanhu-gold focus:outline-none focus:ring-2 focus:ring-nanhu-gold/20"
                  placeholder="manager"
                />
              </div>
            </div>

            <div>
              <label class="block text-xs font-semibold text-nanhu-jade">管理密码</label>
              <div class="relative mt-1.5">
                <Lock class="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-nanhu-ink-subtle" />
                <input
                  v-model="password"
                  type="password"
                  autocomplete="current-password"
                  class="w-full rounded-xl border border-nanhu-border bg-white py-2.5 pl-10 pr-3 text-sm text-nanhu-ink placeholder-nanhu-ink-subtle transition focus:border-nanhu-gold focus:outline-none focus:ring-2 focus:ring-nanhu-gold/20"
                  placeholder="请输入店长端管理密码"
                />
              </div>
            </div>

            <p
              v-if="errorMsg"
              class="rounded-xl border border-nanhu-cinnabar/30 bg-nanhu-cinnabar-wash px-3.5 py-2.5 text-xs font-medium text-nanhu-cinnabar"
            >
              {{ errorMsg }}
            </p>

            <button
              type="submit"
              class="group flex w-full items-center justify-center gap-2 rounded-xl bg-nanhu-jade py-3 text-sm font-semibold text-nanhu-gold-light shadow-md transition hover:bg-nanhu-jade-mid disabled:opacity-60"
              :disabled="loading"
            >
              <span>{{ loading ? '正在核验身份...' : '进入南湖礼宾看板' }}</span>
              <ArrowRight class="h-4 w-4 transition-transform group-hover:translate-x-0.5" />
            </button>
          </form>
        </div>

        <div class="mt-8 flex flex-wrap items-center justify-between gap-2 border-t border-nanhu-border pt-4 text-xs text-nanhu-ink-muted">
          <span>公网与局域网通用安全鉴权</span>
          <RouterLink
            to="/screen"
            class="inline-flex items-center gap-1.5 font-semibold text-nanhu-gold-dark hover:text-nanhu-jade hover:underline"
          >
            <MonitorPlay class="h-3.5 w-3.5" />
            <span>大堂迎宾大屏 (/screen)</span>
          </RouterLink>
        </div>
      </section>
    </div>
  </div>
</template>
