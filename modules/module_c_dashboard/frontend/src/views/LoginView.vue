<script setup lang="ts">
import { ArrowRight, Eye, EyeOff, LockKeyhole, MonitorPlay, UserRound } from 'lucide-vue-next'
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import pagoda from '@/assets/nanhu-pagoda.svg'
import HotelBrand from '@/components/HotelBrand.vue'
import { api } from '@/services/api'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()

const username = ref('manager')
const password = ref('')
const loading = ref(false)
const showPassword = ref(false)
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
    errorMsg.value = (err as Error).message === 'invalid_credentials'
      ? '账号或密码错误，请重新输入'
      : '暂时无法登录，请检查网络或稍后重试'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <main class="login-page flex min-h-screen items-center justify-center px-4 py-6 sm:p-8">
    <div class="grid w-full max-w-[440px] overflow-hidden rounded-3xl border border-nanhu-border bg-white shadow-[0_24px_80px_-28px_#123e3940] lg:max-w-[1020px] lg:grid-cols-[1.2fr_1fr]">
      <section class="relative isolate overflow-hidden bg-gradient-to-br from-nanhu-jade-deep to-nanhu-jade px-6 py-6 text-white sm:px-10 sm:py-8 lg:p-12">
        <img :src="pagoda" alt="" class="pointer-events-none absolute bottom-0 right-0 -z-10 h-[95%] max-w-none opacity-75 lg:h-[44%] lg:opacity-100" />
        <HotelBrand light class="max-lg:[&_.hotel-brand-en]:hidden" />
        <div class="mt-20 hidden lg:block">
          <p class="font-brush text-[58px] tracking-[0.18em] text-nanhu-gold-light">烟雨南湖</p>
          <p class="mt-2 font-serif text-xl tracking-[0.35em] text-white/90">礼遇江南</p>
        </div>
      </section>
      <section class="p-6 sm:p-10 lg:px-14 lg:py-16">
        <h1 class="text-[26px] font-semibold tracking-wide text-nanhu-ink">店长登录</h1>
        <p class="mt-2 text-sm text-nanhu-ink-muted">登录后查看酒店运营数据，管理礼宾机器人。</p>
        <form class="mt-8 space-y-5" @submit.prevent="handleSubmit">
          <div>
            <label for="username">店长账号</label>
            <div class="relative mt-2">
              <UserRound class="field-icon" />
              <input id="username" v-model="username" name="username" autocomplete="username" placeholder="请输入账号" />
            </div>
          </div>
          <div>
            <label for="password">登录密码</label>
            <div class="relative mt-2">
              <LockKeyhole class="field-icon" />
              <input id="password" v-model="password" name="password" :type="showPassword ? 'text' : 'password'" autocomplete="current-password" placeholder="请输入密码" />
              <button type="button" class="absolute inset-y-0 right-0 grid w-11 place-items-center rounded-lg text-nanhu-ink-muted hover:text-nanhu-jade"
                :aria-label="showPassword ? '隐藏密码' : '显示密码'" @click="showPassword = !showPassword">
                <component :is="showPassword ? EyeOff : Eye" class="h-[18px] w-[18px]" />
              </button>
            </div>
          </div>
          <p v-if="errorMsg" role="alert" class="text-sm text-red-700">{{ errorMsg }}</p>
          <button type="submit" :disabled="loading" class="flex h-12 w-full items-center justify-center gap-2 rounded-xl bg-nanhu-jade text-[15px] font-semibold text-white transition hover:bg-nanhu-jade-mid disabled:opacity-60">
            {{ loading ? '登录中…' : '登录运营看板' }}<ArrowRight class="h-4 w-4" />
          </button>
        </form>
        <div class="mt-7 flex justify-center border-t border-nanhu-border pt-5">
          <RouterLink to="/screen" target="_blank" rel="noopener" class="inline-flex items-center gap-2 text-sm font-medium text-nanhu-jade-soft hover:underline">
            <MonitorPlay class="h-4 w-4" />打开大堂公屏
          </RouterLink>
        </div>
      </section>
    </div>
  </main>
</template>

<style scoped>
.login-page { min-height: 100svh; background: linear-gradient(135deg, #e0ebe6, #f7f8f5 55%, #f3ecde); }
label { @apply text-sm font-medium text-nanhu-ink; }
input { @apply h-12 w-full rounded-xl border border-[#ccd8d3] bg-white pl-10 pr-11 text-base placeholder:text-nanhu-ink-subtle focus:border-nanhu-jade-soft focus:outline-none focus:ring-2 focus:ring-nanhu-jade-soft/20; }
.field-icon { @apply pointer-events-none absolute left-3.5 top-1/2 h-[18px] w-[18px] -translate-y-1/2 text-nanhu-ink-subtle; }
</style>
