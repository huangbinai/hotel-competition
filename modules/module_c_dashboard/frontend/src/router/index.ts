import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import DashboardView from '@/views/DashboardView.vue'
import LoginView from '@/views/LoginView.vue'
import ProgramsView from '@/views/ProgramsView.vue'
import ScreenView from '@/views/ScreenView.vue'

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    { path: '/login', name: 'login', component: LoginView, meta: { public: true } },
    { path: '/screen', name: 'screen', component: ScreenView, meta: { public: true } },
    { path: '/', name: 'dashboard', component: DashboardView },
    { path: '/programs', name: 'programs', component: ProgramsView },
    { path: '/:pathMatch(.*)*', redirect: '/' }
  ]
})

router.beforeEach((to) => {
  const authStore = useAuthStore()
  if (!to.meta.public && !authStore.isAuthenticated.value) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }
  if (to.path === '/login' && authStore.isAuthenticated.value) {
    return { path: '/' }
  }
  return true
})

export default router
