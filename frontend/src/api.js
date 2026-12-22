// 后端 REST 封装：统一错误为带 status 的 Error
// 身份约定：
//   - 管理员端（/admin）：setAdminToken() 后所有请求自动带 X-Admin-Token
//   - 用户端（/u）：首次使用匿名注册（POST /api/users/register），把 user_id + user_secret
//     存在 localStorage，之后请求自动带 X-User-Id / X-User-Secret（只看/只操作自己的数据）
const BASE = '/api'

let adminToken = ''
let adminTotp = ''
let userCreds = null
let userPromise = null
// 演示沙箱模式（/demo）：独立 localStorage 键与 demo_ 身份，不覆盖真实用户身份
let demoMode = false

function storageKeys() {
  return demoMode ? ['ww_demo_uid', 'ww_demo_secret'] : ['ww_uid', 'ww_secret']
}

function readStoredCreds() {
  try {
    const [uidKey, secretKey] = storageKeys()
    // 新品牌键优先；兼容品牌更名前存下的旧键（仅真实模式）
    const userId =
      localStorage.getItem(uidKey) || (!demoMode ? localStorage.getItem('w4u_uid') : null)
    const userSecret =
      localStorage.getItem(secretKey) || (!demoMode ? localStorage.getItem('w4u_secret') : null)
    if (userId && userSecret) return { userId, userSecret }
  } catch {
    /* 隐私模式可能不可读，忽略 */
  }
  return null
}

function storeCreds(creds) {
  userCreds = creds
  try {
    const [uidKey, secretKey] = storageKeys()
    localStorage.setItem(uidKey, creds.userId)
    localStorage.setItem(secretKey, creds.userSecret)
    if (!demoMode) {
      localStorage.removeItem('w4u_uid')
      localStorage.removeItem('w4u_secret')
    }
  } catch {
    /* ignore */
  }
}

function clearUserCreds() {
  userCreds = null
  try {
    const [uidKey, secretKey] = storageKeys()
    localStorage.removeItem(uidKey)
    localStorage.removeItem(secretKey)
    if (!demoMode) {
      localStorage.removeItem('w4u_uid')
      localStorage.removeItem('w4u_secret')
    }
  } catch {
    /* ignore */
  }
}

/** 切换真实用户模式 / 演示沙箱模式（演示模式使用独立身份与数据结构）。 */
export function setDemoMode(enabled) {
  demoMode = !!enabled
  userCreds = null
  userPromise = null
}

export function setAdminToken(token, totp = '') {
  adminToken = token || ''
  adminTotp = totp || ''
}

export function getAdminToken() {
  return adminToken
}

export function getAdminTotp() {
  return adminTotp
}

/** 管理员登录：口令（+可选 TOTP）换取 12 小时会话令牌（不把口令长期放在浏览器里校验）。 */
export async function adminLogin(token, totp = '') {
  const res = await fetch(`${BASE}/admin/session`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token, ...(totp ? { totp } : {}) }),
  })
  const text = await res.text()
  let data = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = null
  }
  if (!res.ok) {
    const detail = data && data.detail ? data.detail : res.statusText
    const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    err.status = res.status
    throw err
  }
  return data
}

export function getUserCreds() {
  if (!userCreds) userCreds = readStoredCreds()
  return userCreds
}

/** 写入用户身份凭证（用于「身份恢复码」恢复同一匿名身份）。 */
export function setUserCreds(userId, userSecret) {
  if (!userId || !userSecret) throw new Error('身份凭证不完整')
  storeCreds({ userId, userSecret })
}

/** 校验一组用户凭证是否有效（不触发自动重新注册，用于恢复身份前验证）。 */
export async function verifyUserCreds(userId, userSecret) {
  const res = await fetch(`${BASE}/users/me`, {
    headers: { 'X-User-Id': userId, 'X-User-Secret': userSecret },
  })
  const text = await res.text()
  let data = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = null
  }
  if (!res.ok) {
    const detail = data && data.detail ? data.detail : res.statusText
    const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    err.status = res.status
    throw err
  }
  return data
}

/** 清除本机匿名身份（「我的数据」删除后由服务端注销，前端重新注册新身份）。 */
export function resetUserIdentity() {
  clearUserCreds()
}

/** 确保已有匿名用户身份（没有则注册一个并落 localStorage）；演示模式创建演示沙箱身份。 */
export async function ensureUser() {
  const existing = getUserCreds()
  if (existing) return existing
  if (!userPromise) {
    userPromise = (async () => {
      const url = demoMode ? `${BASE}/sandbox/session` : `${BASE}/users/register`
      const res = await fetch(url, { method: 'POST' })
      if (!res.ok) throw new Error('初始化用户身份失败，请刷新重试')
      const data = await res.json()
      const creds = { userId: data.user_id, userSecret: data.user_secret }
      storeCreds(creds)
      return creds
    })().finally(() => {
      userPromise = null
    })
  }
  return userPromise
}

function authHeaders() {
  const headers = { 'Content-Type': 'application/json' }
  if (adminToken) headers['X-Admin-Token'] = adminToken
  if (adminToken && adminTotp) headers['X-Admin-TOTP'] = adminTotp
  const creds = getUserCreds()
  if (creds) {
    headers['X-User-Id'] = creds.userId
    headers['X-User-Secret'] = creds.userSecret
  }
  return headers
}

async function request(path, options = {}, retried = false) {
  const { user = false, body, ...init } = options
  if (user) await ensureUser()
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: authHeaders(),
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  })
  const text = await res.text()
  let data = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = null // 网关/代理返回非 JSON 时降级为 null
  }
  if (!res.ok) {
    // 用户凭证失效（例如服务端换了库）：自动重新注册匿名身份并重试一次
    if (res.status === 401 && user && !adminToken && !retried) {
      clearUserCreds()
      await ensureUser()
      return request(path, options, true)
    }
    const detail = data && data.detail ? data.detail : res.statusText
    const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    err.status = res.status
    throw err
  }
  return data
}

/** 下载已成交委托单的 .ics 日历（需要带用户凭证，故用 fetch + blob 而不是裸链接）。 */
async function downloadCalendar(orderId) {
  await ensureUser()
  const res = await fetch(`${BASE}/orders/${orderId}/calendar.ics`, { headers: authHeaders() })
  if (!res.ok) {
    let detail = res.statusText
    try {
      const data = await res.json()
      if (data && data.detail) detail = data.detail
    } catch {
      /* ignore */
    }
    const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    err.status = res.status
    throw err
  }
  const blob = await res.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `wingwatch-order-${orderId}.ics`
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** 下载「我的数据」JSON 审计包（需用户凭证）。 */
async function downloadMyData() {
  await ensureUser()
  const res = await fetch(`${BASE}/me/export`, { headers: authHeaders() })
  if (!res.ok) {
    let detail = res.statusText
    try {
      const data = await res.json()
      if (data && data.detail) detail = data.detail
    } catch {
      /* ignore */
    }
    const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    err.status = res.status
    throw err
  }
  const pkg = await res.json()
  const blob = new Blob([JSON.stringify(pkg, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `wingwatch-audit-${(pkg.user_id || 'me').slice(0, 12)}.json`
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  return pkg
}

const q = encodeURIComponent
const userOpt = (extra = {}) => ({ ...extra, user: true })

export const api = {
  // 委托单
  parseOrder: (text) => request('/orders/parse', userOpt({ method: 'POST', body: { text } })),
  createOrder: (spec) => request('/orders', userOpt({ method: 'POST', body: spec })),
  /** 带 userId：用户端只看自己的；不带：管理员端看全部 */
  listOrders: (userId) =>
    request(userId ? `/orders?user_id=${q(userId)}` : '/orders', userId ? userOpt() : {}),
  /** 管理员端订单列表：支持分页与状态/类别过滤 */
  adminListOrders: ({ limit = 100, offset = 0, status = '', category = '' } = {}) => {
    const params = new URLSearchParams()
    if (limit != null) params.set('limit', String(limit))
    if (offset) params.set('offset', String(offset))
    if (status) params.set('status', status)
    if (category) params.set('category', category)
    return request(`/orders?${params.toString()}`)
  },
  getOrder: (id) => request(`/orders/${id}`, userOpt()),
  activateOrder: (id) => request(`/orders/${id}/activate`, userOpt({ method: 'POST' })),
  cancelOrder: (id) => request(`/orders/${id}/cancel`, userOpt({ method: 'POST' })),
  updateOrder: (id, text, patch) => {
    const body = {}
    if (text) body.text = text
    if (patch && Object.keys(patch).length) body.patch = patch
    return request(`/orders/${id}/update`, userOpt({ method: 'POST', body }))
  },
  refreshOrderPrice: (id) => request(`/orders/${id}/refresh`, userOpt({ method: 'POST' })),
  orderInsights: (id, days) =>
    request(`/orders/${id}/insights${days ? `?days=${days}` : ''}`, userOpt()),
  fareProbeOrder: (id, refresh = false) =>
    request(`/orders/${id}/fare-probe${refresh ? '?refresh=1' : ''}`, userOpt({ method: 'POST' })),
  confirmPayment: (id, orderNo, paidAmount) => {
    const body = {}
    if (orderNo) body.order_no = orderNo
    if (paidAmount !== null && paidAmount !== undefined && paidAmount !== '') {
      body.paid_amount = Number(paidAmount)
    }
    return request(
      `/orders/${id}/payment/confirm`,
      userOpt({
        method: 'POST',
        ...(Object.keys(body).length ? { body } : {}),
      })
    )
  },
  abandonPayment: (id) => request(`/orders/${id}/payment/abandon`, userOpt({ method: 'POST' })),
  orderReceipts: (id) => request(`/orders/${id}/receipts`, userOpt()),
  verifyOrderReceipts: (id) => request(`/orders/${id}/receipts/verify`, userOpt()),
  priceTrend: (id) => request(`/orders/${id}/price-trend`, userOpt()),
  downloadMyData,
  deleteMyData: () => request('/me/data', userOpt({ method: 'DELETE', body: { confirm: true } })),
  rotateRecoveryCode: () => request('/me/recovery-code/rotate', userOpt({ method: 'POST' })),
  // Web Push 系统通知（VAPID）
  pushStatus: () => request('/me/push/status', userOpt()),
  pushSubscribe: (payload) =>
    request('/me/push/subscribe', userOpt({ method: 'POST', body: payload })),
  pushUnsubscribe: (endpoint) =>
    request('/me/push/unsubscribe', userOpt({ method: 'POST', body: { endpoint } })),
  // 出行提醒助手（已成交机票单：乘机必备清单 + 定时提醒）
  getReminders: (id) => request(`/orders/${id}/reminders`, userOpt()),
  addReminderItem: (id, title, note = '') =>
    request(`/orders/${id}/reminders/items`, userOpt({ method: 'POST', body: { title, note } })),
  updateReminderItem: (id, itemId, done) =>
    request(`/orders/${id}/reminders/items/${itemId}`, userOpt({ method: 'PATCH', body: { done } })),
  deleteReminderItem: (id, itemId) =>
    request(`/orders/${id}/reminders/items/${itemId}`, userOpt({ method: 'DELETE' })),
  downloadCalendar,
  // 决策卡
  listCards: (userId) =>
    request(userId ? `/cards?user_id=${q(userId)}` : '/cards', userId ? userOpt() : {}),
  confirmCard: (id) => request(`/cards/${id}/confirm`, userOpt({ method: 'POST' })),
  rejectCard: (id) => request(`/cards/${id}/reject`, userOpt({ method: 'POST' })),
  // 回执 / 巡检
  listReceipts: (limit = 30, userId) =>
    request(
      `/receipts?limit=${limit}${userId ? `&user_id=${q(userId)}` : ''}`,
      userId ? userOpt() : {},
    ),
  /** 管理员端查看单条委托的全部回执（不触发用户端匿名注册） */
  adminOrderReceipts: (id) => request(`/orders/${id}/receipts`),
  adminListReceipts: (limit = 30, offset = 0) =>
    request(`/receipts?limit=${limit}&offset=${offset}`),
  // 管理员端：通知 outbox（失败持久化重试队列）
  adminOutbox: (limit = 50, status = '') =>
    request(`/ops/outbox?limit=${limit}${status ? `&status=${q(status)}` : ''}`),
  adminOutboxRetry: () => request('/ops/outbox/retry', { method: 'POST' }),
  serviceStatus: () => request('/status'),
  resetSandbox: () => request('/sandbox/reset', userOpt({ method: 'POST' })),
  listPolls: (limit = 20) => request(`/flight/polls?limit=${limit}`),
  flightHealth: () => request('/flight/health'),
  verifyAllReceipts: () => request('/receipts/verify'),
  // 管理员端：演示工具（需口令）
  inject: (scenario) => request(`/demo/inject/${scenario}`, { method: 'POST' }),
  resetDemo: () => request('/demo/reset', { method: 'POST' }),
  seedDemo: () => request('/demo/seed', { method: 'POST' }),
  seedDemoMulticategory: () => request('/demo/seed-multicategory', { method: 'POST' }),
  pollRealFlights: () => request('/demo/poll', { method: 'POST' }),
  // ---- AI+ 能力（P1/P2） ----
  aiStatus: () => request('/ai/status'),
  aiDraft: (payload) => request('/ai/draft', userOpt({ method: 'POST', body: payload })),
  myAiInvocations: (limit = 30) => request(`/ai/me/invocations?limit=${limit}`, userOpt()),
  aiInvocations: (limit = 50) => request(`/ai/invocations?limit=${limit}`),
  aiStats: () => request('/ai/stats'),
  // ---- AI 智能体（工具调用 + 多轮记忆 + 待确认方案） ----
  agentCapabilities: () => request('/agent/capabilities'),
  agentRun: (payload) => request('/agent/run', userOpt({ method: 'POST', body: payload })),
  agentListSessions: () => request('/agent/sessions', userOpt()),
  agentGetSession: (sessionId) => request(`/agent/sessions/${q(sessionId)}`, userOpt()),
  agentCloseSession: (sessionId) =>
    request(`/agent/sessions/${q(sessionId)}`, userOpt({ method: 'DELETE' })),
  agentConfirmProposal: (sessionId, proposalId) =>
    request(
      `/agent/sessions/${q(sessionId)}/proposals/${q(proposalId)}/confirm`,
      userOpt({ method: 'POST' })
    ),
  agentRejectProposal: (sessionId, proposalId) =>
    request(
      `/agent/sessions/${q(sessionId)}/proposals/${q(proposalId)}/reject`,
      userOpt({ method: 'POST' })
    ),
  orderAlternatives: (id) => request(`/orders/${id}/alternatives`, userOpt()),
  // P1-5 价格预测 / 时机评分
  orderForecast: (id) => request(`/orders/${id}/forecast`, userOpt()),
  // P1-6 偏好记忆
  getPreferences: () => request('/me/preferences', userOpt()),
  // 用户级 AI 数据边界（仅本地 AI 开关）
  getAiPolicy: () => request('/me/ai-policy', userOpt()),
  updateAiPolicy: (cloudAiEnabled) =>
    request('/me/ai-policy', userOpt({ method: 'PUT', body: { cloud_ai_enabled: !!cloudAiEnabled } })),
  // 多设备身份迁移（一次性迁移码）
  createTransferCode: () => request('/users/transfer/code', userOpt({ method: 'POST' })),
  claimTransferCode: (code, label = '') =>
    request('/users/transfer/claim', { method: 'POST', body: { code, label } }),
  updatePreferences: (entries) =>
    request('/me/preferences', userOpt({ method: 'PUT', body: { entries } })),
  clearPreferences: () => request('/me/preferences', userOpt({ method: 'DELETE' })),
  refreshPreferences: () => request('/me/preferences/refresh', userOpt({ method: 'POST' })),
  // P1-7 跨应用入口（飞书绑定码）
  createBindCode: (channel = 'feishu') =>
    request(`/me/channel-bindings/${channel}/code`, userOpt({ method: 'POST' })),
  listBindings: () => request('/me/channel-bindings', userOpt()),
  deleteBinding: (id) => request(`/me/channel-bindings/${id}`, userOpt({ method: 'DELETE' })),
  // P2-2 多模态行程规划
  getTripPlan: (id) => request(`/orders/${id}/trip-plan`, userOpt()),
  createTripPlan: (id, payload) =>
    request(`/orders/${id}/trip-plan`, userOpt({ method: 'POST', body: payload })),
  // P2-3 共享委托 / 搭子偏好协调
  createShare: (id) => request(`/orders/${id}/share`, userOpt({ method: 'POST' })),
  getShare: (id) => request(`/orders/${id}/share`, userOpt()),
  applyShare: (id) => request(`/orders/${id}/share/apply`, userOpt({ method: 'POST' })),
  closeShare: (id) => request(`/orders/${id}/share`, userOpt({ method: 'DELETE' })),
  listShares: () => request('/shares', userOpt()),
  joinShare: (code, displayName, preferences) =>
    request('/shares/join', userOpt({
      method: 'POST',
      body: { code, display_name: displayName, preferences },
    })),
  getShareByCode: (code) => request(`/shares/${q(code)}`, userOpt()),
  updateShareMember: (code, payload) =>
    request(`/shares/${q(code)}/me`, userOpt({ method: 'PATCH', body: payload })),
  leaveShare: (code) => request(`/shares/${q(code)}/leave`, userOpt({ method: 'POST' })),
  voteShareCard: (code, cardId, vote) =>
    request(`/shares/${q(code)}/cards/${cardId}/vote`, userOpt({ method: 'POST', body: { vote } })),
}
