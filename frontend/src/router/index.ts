import { createRouter, createWebHistory } from 'vue-router'
import DashboardView from '@/views/DashboardView.vue'
import DebugView from '@/views/DebugView.vue'
import DispatchView from '@/views/DispatchView.vue'
import PmsView from '@/views/PmsView.vue'
import ProgramsView from '@/views/ProgramsView.vue'

// Zero-login V2 router: open straight into the dashboard.
const router = createRouter({
  history: createWebHistory('/'),
  routes: [
    { path: '/', name: 'dashboard', component: DashboardView },
    { path: '/dispatch', name: 'dispatch', component: DispatchView },
    { path: '/programs', name: 'programs', component: ProgramsView },
    { path: '/pms', name: 'pms', component: PmsView },
    { path: '/debug', name: 'debug', component: DebugView },
    { path: '/:pathMatch(.*)*', redirect: '/' }
  ]
})

export default router
