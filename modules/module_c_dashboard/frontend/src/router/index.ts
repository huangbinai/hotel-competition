import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import LoginView from '@/views/LoginView.vue'

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  scrollBehavior(to, _, savedPosition) {
    if (savedPosition) return savedPosition
    if (to.name === 'lobby' && to.hash === '#activity') return { el: '#activity', top: 84 }
    return { top: 0 }
  },
  routes: [
    { path: '/login', name: 'login', component: LoginView, meta: { public: true } },
    { path: '/screen', name: 'screen', component: () => import('@/views/ScreenView.vue'), meta: { public: true } },
    { path: '/', name: 'dashboard', component: () => import('@/views/DashboardView.vue') },
    { path: '/lobby', name: 'lobby', component: () => import('@/views/LobbyOpsView.vue') },
    { path: '/dispatch', name: 'dispatch', component: () => import('@/views/DispatchView.vue') },
    { path: '/security', redirect: '/dispatch' },
    { path: '/programs', name: 'programs', component: () => import('@/views/ProgramsView.vue') },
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
