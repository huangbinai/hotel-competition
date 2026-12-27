import { createRouter, createWebHistory } from 'vue-router'
import DashboardView from '@/views/DashboardView.vue'
import DebugView from '@/views/DebugView.vue'
import DispatchView from '@/views/DispatchView.vue'
import PmsView from '@/views/PmsView.vue'
import ProgramsView from '@/views/ProgramsView.vue'
import RehearsalView from '@/views/RehearsalView.vue'

// Zero-login V2 router: open straight into the dashboard.
const router = createRouter({
  history: createWebHistory('/'),
  routes: [
    { path: '/', name: 'dashboard', component: DashboardView },
    { path: '/dispatch', name: 'dispatch', component: DispatchView },
    { path: '/programs', name: 'programs', component: ProgramsView },
    { path: '/programs/rehearsal', name: 'rehearsal', component: RehearsalView, meta: { standaloneRehearsal: true } },
    { path: '/pms', name: 'pms', component: PmsView },
    { path: '/debug', name: 'debug', component: DebugView },
    { path: '/:pathMatch(.*)*', redirect: '/' }
  ]
})

export default router
