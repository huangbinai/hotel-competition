<script setup lang="ts">
import { Lock, ShieldCheck, User } from 'lucide-vue-next'
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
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
  <div class="flex min-h-screen items-center justify-center bg-brand-navy px-4 py-10">
    <div class="w-full max-w-md rounded-3xl border border-slate-800 bg-slate-900/90 p-7 shadow-2xl">
      <div class="flex items-center gap-3">
        <div
          class="flex h-12 w-12 items-center justify-center rounded-2xl bg-brand-gold/20 text-brand-gold ring-1 ring-brand-gold/40"
        >
          <ShieldCheck class="h-6 w-6" />
        </div>
        <div>
          <h1 class="text-lg font-bold text-white">嘉兴南湖雷迪森酒店</h1>
          <p class="text-xs text-brand-gold">A3-Ultra 智能迎宾中枢 · 店长端登录</p>
        </div>
      </div>

      <form class="mt-7 space-y-4" @submit.prevent="handleSubmit">
        <div>
          <label class="block text-xs font-medium text-slate-300">店长账号</label>
          <div class="relative mt-1.5">
            <User class="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
            <input
              v-model="username"
              type="text"
              autocomplete="username"
              class="w-full rounded-xl border border-slate-700 bg-slate-800/80 py-2.5 pl-10 pr-3 text-sm text-white placeholder-slate-500 focus:border-brand-gold focus:outline-none"
              placeholder="manager"
            />
          </div>
        </div>

        <div>
          <label class="block text-xs font-medium text-slate-300">管理密码</label>
          <div class="relative mt-1.5">
            <Lock class="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
            <input
              v-model="password"
              type="password"
              autocomplete="current-password"
              class="w-full rounded-xl border border-slate-700 bg-slate-800/80 py-2.5 pl-10 pr-3 text-sm text-white placeholder-slate-500 focus:border-brand-gold focus:outline-none"
              placeholder="请输入 .env 中的 ADMIN_PASSWORD"
            />
          </div>
        </div>

        <p
          v-if="errorMsg"
          class="rounded-xl border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-300"
        >
          {{ errorMsg }}
        </p>

        <button
          type="submit"
          class="w-full rounded-xl bg-brand-gold py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-amber-400 disabled:opacity-60"
          :disabled="loading"
        >
          {{ loading ? '登录校验中...' : '登录管理看板' }}
        </button>
      </form>

      <div class="mt-6 flex items-center justify-between border-t border-slate-800 pt-4 text-xs text-slate-400">
        <span>公网与局域网模式通用鉴权</span>
        <RouterLink to="/screen" class="font-medium text-brand-gold hover:underline">
          大堂大屏视图 (/screen)
        </RouterLink>
      </div>
    </div>
  </div>
</template>
