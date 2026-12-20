// 后端 REST 封装：统一错误为带 status 的 Error
// 两端约定：
//   - 管理员端（/admin）：setAdminToken() 后所有请求自动带 X-Admin-Token；列表接口不带 user_id → 全量
//   - 用户端（/u）：列表接口带 user_id → 只看自己的数据，不需要口令
const BASE = '/api'

let adminToken = ''

export function setAdminToken(token) {
  adminToken = token || ''
}

export function getAdminToken() {
  return adminToken
}

async function request(path, options = {}) {
  const res = await fetch(`${BASE}${path}`, {
    headers: {
      'Content-Type': 'application/json',
      ...(adminToken ? { 'X-Admin-Token': adminToken } : {}),
    },
    ...options,
    ...(options.body ? { body: JSON.stringify(options.body) } : {}),
  })
  const text = await res.text()
  let data = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = null // 网关/代理返回非 JSON 时降级为 null
  }
  if (!res.ok) {
    const detail = data && data.detail ? data.detail : res.statusText
    const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    err.status = res.status
    throw err
  }
  return data
}

const q = encodeURIComponent

export const api = {
  // 委托单
  parseOrder: (text) => request('/orders/parse', { method: 'POST', body: { text } }),
  createOrder: (spec) => request('/orders', { method: 'POST', body: spec }),
  /** 带 userId：用户端只看自己的；不带：管理员端看全部（需口令） */
  listOrders: (userId) => request(userId ? `/orders?user_id=${q(userId)}` : '/orders'),
  getOrder: (id) => request(`/orders/${id}`),
  activateOrder: (id) => request(`/orders/${id}/activate`, { method: 'POST' }),
  cancelOrder: (id) => request(`/orders/${id}/cancel`, { method: 'POST' }),
  updateOrder: (id, text) => request(`/orders/${id}/update`, { method: 'POST', body: { text } }),
  confirmPayment: (id) => request(`/orders/${id}/payment/confirm`, { method: 'POST' }),
  abandonPayment: (id) => request(`/orders/${id}/payment/abandon`, { method: 'POST' }),
  orderReceipts: (id) => request(`/orders/${id}/receipts`),
  // 决策卡
  listCards: (userId) => request(userId ? `/cards?user_id=${q(userId)}` : '/cards'),
  confirmCard: (id) => request(`/cards/${id}/confirm`, { method: 'POST' }),
  rejectCard: (id) => request(`/cards/${id}/reject`, { method: 'POST' }),
  // 回执 / 巡检
  listReceipts: (limit = 30, userId) =>
    request(`/receipts?limit=${limit}${userId ? `&user_id=${q(userId)}` : ''}`),
  listPolls: (limit = 20) => request(`/flight/polls?limit=${limit}`),
  // 管理员端：演示工具（需口令）
  inject: (scenario) => request(`/demo/inject/${scenario}`, { method: 'POST' }),
  resetDemo: () => request('/demo/reset', { method: 'POST' }),
  seedDemo: () => request('/demo/seed', { method: 'POST' }),
  pollRealFlights: () => request('/demo/poll', { method: 'POST' }),
}
