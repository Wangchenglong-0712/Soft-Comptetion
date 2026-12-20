import { createRouter, createWebHistory } from 'vue-router'
import BoardView from './views/BoardView.vue'
import MobileView from './views/MobileView.vue'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/board' },
    { path: '/board', component: BoardView },
    { path: '/m', component: MobileView },
  ],
})
