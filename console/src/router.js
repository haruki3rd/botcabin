import { createRouter, createWebHashHistory } from 'vue-router'
import { brand } from './brand.js'

// 管理台 7 页(ROADMAP:CONSOLE-UI-PRODUCT-PLAN §二)
const routes = [
  { path: '/', redirect: '/home' },
  { path: '/home', name: 'home', component: () => import('./pages/Home.vue'), meta: { title: '首页' } },
  { path: '/new', name: 'new', component: () => import('./pages/NewTask.vue'), meta: { title: '新建任务' } },
  { path: '/tasks', name: 'tasks', component: () => import('./pages/Tasks.vue'), meta: { title: '任务中心' } },
  { path: '/agents', name: 'agents', component: () => import('./pages/Agents.vue'), meta: { title: '执行体' } },
  { path: '/usage', name: 'usage', component: () => import('./pages/Usage.vue'), meta: { title: '会话与用量' } },
  { path: '/plugins', name: 'plugins', component: () => import('./pages/Plugins.vue'), meta: { title: '插件中心' } },
  { path: '/settings', name: 'settings', component: () => import('./pages/Settings.vue'), meta: { title: '设置' } },
  { path: '/diag', name: 'diag', component: () => import('./pages/Diag.vue'), meta: { title: '诊断' } }
]

const router = createRouter({
  history: createWebHashHistory(),
  routes
})

router.afterEach(to => {
  // 品牌名单一来源(scripts/brand.py → /api/brand), 不再写死在标题里
  document.title = (to.meta.title ? to.meta.title + ' · ' : '') + brand.name
})

export default router
