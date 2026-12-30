import { createRouter, createWebHistory } from 'vue-router'
import DashboardView from '@/views/DashboardView.vue'
import DebugView from '@/views/DebugView.vue'
import PmsView from '@/views/PmsView.vue'

// Zero-login V2 router: open straight into the dashboard.
const router = createRouter({
  history: createWebHistory('/'),
  routes: [
    { path: '/', name: 'dashboard', component: DashboardView },
    { path: '/dispatch', name: 'dispatch', component: () => import('@/views/DispatchView.vue') },
    { path: '/programs', name: 'programs', component: () => import('@/views/ProgramsView.vue') },
    { path: '/programs/rehearsal', name: 'rehearsal', component: () => import('@/views/RehearsalView.vue'), meta: { standaloneRehearsal: true } },
    { path: '/programs/cues/:role(host|photo)', name: 'program-cues', component: () => import('@/views/ProgramCuesView.vue'), meta: { standaloneCues: true } },
    { path: '/pms', name: 'pms', component: PmsView },
    { path: '/debug', name: 'debug', component: DebugView },
    { path: '/:pathMatch(.*)*', redirect: '/' }
  ]
})

export default router
