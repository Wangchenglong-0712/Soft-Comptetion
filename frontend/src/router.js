import { createRouter, createWebHistory } from 'vue-router'
import UserView from './views/UserView.vue'
import AdminView from './views/AdminView.vue'

// 系统只有两个交互端：用户端 /u（手机）与管理员端 /admin（PC，需口令）
export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/u' },
    { path: '/u', component: UserView }, // 用户端（真实模式）
    { path: '/demo', component: UserView }, // 演示沙箱（Mock 数据隔离）
    { path: '/admin', component: AdminView }, // 管理员端
    // 旧链接兼容
    { path: '/m', redirect: '/u' },
    { path: '/board', redirect: '/admin' },
    { path: '/:pathMatch(.*)*', redirect: '/u' },
  ],
})
