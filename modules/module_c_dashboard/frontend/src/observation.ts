import { createApp } from 'vue'
import ObservationView from './views/ObservationView.vue'
import './style.css'

const initial = document.getElementById('initial')!
const props = JSON.parse(initial.textContent!)
initial.remove()
createApp(ObservationView, props).mount('#app')
