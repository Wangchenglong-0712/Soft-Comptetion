// 后端 REST 封装：统一错误为带 status 的 Error
const BASE = '/api'

async function request(path, options = {}) {
  const res = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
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

export const api = {
  // 委托单
  parseOrder: (text) => request('/orders/parse', { method: 'POST', body: { text } }),
  createOrder: (spec) => request('/orders', { method: 'POST', body: spec }),
  listOrders: () => request('/orders'),
  getOrder: (id) => request(`/orders/${id}`),
  activateOrder: (id) => request(`/orders/${id}/activate`, { method: 'POST' }),
  cancelOrder: (id) => request(`/orders/${id}/cancel`, { method: 'POST' }),
  updateOrder: (id, text) => request(`/orders/${id}/update`, { method: 'POST', body: { text } }),
  confirmPayment: (id) => request(`/orders/${id}/payment/confirm`, { method: 'POST' }),
  abandonPayment: (id) => request(`/orders/${id}/payment/abandon`, { method: 'POST' }),
  orderReceipts: (id) => request(`/orders/${id}/receipts`),
  // 决策卡
  listCards: () => request('/cards'),
  confirmCard: (id) => request(`/cards/${id}/confirm`, { method: 'POST' }),
  rejectCard: (id) => request(`/cards/${id}/reject`, { method: 'POST' }),
  // 回执 / 演示控制台
  listReceipts: (limit = 30) => request(`/receipts?limit=${limit}`),
  inject: (scenario) => request(`/demo/inject/${scenario}`, { method: 'POST' }),
  resetDemo: () => request('/demo/reset', { method: 'POST' }),
  seedDemo: () => request('/demo/seed', { method: 'POST' }),
  pollRealFlights: () => request('/demo/poll', { method: 'POST' }),
  listPolls: (limit = 20) => request(`/flight/polls?limit=${limit}`),
}
