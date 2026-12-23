import { createRouter, createWebHistory } from 'vue-router'
import WorkspaceLayout from '@/components/WorkspaceLayout.vue'
import { useAuthStore } from '@/stores/auth'
import DashboardView from '@/views/DashboardView.vue'
import DispatchView from '@/views/DispatchView.vue'
import LobbyOpsView from '@/views/LobbyOpsView.vue'
import LoginView from '@/views/LoginView.vue'
import ProgramsView from '@/views/ProgramsView.vue'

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
    {
      path: '/',
      component: WorkspaceLayout,
      children: [
        { path: '', name: 'dashboard', component: DashboardView },
        { path: 'lobby', name: 'lobby', component: LobbyOpsView, meta: { fullHeight: true, bleed: true } },
        { path: 'dispatch', name: 'dispatch', component: DispatchView },
        { path: 'security', redirect: '/dispatch' },
        { path: 'programs', name: 'programs', component: ProgramsView }
      ]
    },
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
