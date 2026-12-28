// 后端 REST 封装：统一错误为带 status 的 Error
// 身份约定：
//   - 管理员端（/admin）：setAdminToken() 后所有请求自动带 X-Admin-Token
//   - 用户端（/u）：首次使用匿名注册（POST /api/users/register），把 user_id + user_secret
//     存在 localStorage，之后请求自动带 X-User-Id / X-User-Secret（只看/只操作自己的数据）
const BASE = '/api'
import { createSSEParser } from './utils/sse.js'

let adminToken = ''
let adminTotp = ''
let userCreds = null
let userPromise = null
const identityListeners = new Set()

/** 订阅匿名身份变化（首次注册 / 401 自动重注册 / 恢复码 / 迁移码 / 删除重建）。 */
export function onUserIdentityChange(listener) {
  if (typeof listener !== 'function') return () => {}
  identityListeners.add(listener)
  return () => identityListeners.delete(listener)
}

function notifyIdentityChange(creds) {
  identityListeners.forEach((fn) => {
    try {
      fn(creds)
    } catch {
      /* 监听方异常不影响请求 */
    }
  })
}

function readStoredCreds() {
  try {
    // 新品牌键优先；兼容品牌更名前存下的旧键
    const userId = localStorage.getItem('ww_uid') || localStorage.getItem('w4u_uid')
    const userSecret = localStorage.getItem('ww_secret') || localStorage.getItem('w4u_secret')
    if (userId && userSecret) return { userId, userSecret }
  } catch {
    /* 隐私模式可能不可读，忽略 */
  }
  return null
}

function storeCreds(creds) {
  userCreds = creds
  try {
    localStorage.setItem('ww_uid', creds.userId)
    localStorage.setItem('ww_secret', creds.userSecret)
    localStorage.removeItem('w4u_uid')
    localStorage.removeItem('w4u_secret')
  } catch {
    /* ignore */
  }
  notifyIdentityChange(creds)
}

function clearUserCreds() {
  userCreds = null
  try {
    localStorage.removeItem('ww_uid')
    localStorage.removeItem('ww_secret')
    localStorage.removeItem('w4u_uid')
    localStorage.removeItem('w4u_secret')
  } catch {
    /* ignore */
  }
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

/** 吊销当前管理员会话（服务端写 revoked_at，退出后旧令牌立即失效；网络失败由调用方忽略）。 */
export async function adminLogout() {
  if (!adminToken) return { revoked: false }
  return request('/admin/logout', { method: 'POST' })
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

/** 清除当前浏览器本地的匿名身份（「我的数据」删除后由服务端注销，前端重新注册新身份）。 */
export function resetUserIdentity() {
  clearUserCreds()
}

/** 确保已有匿名用户身份（没有则注册一个并落 localStorage）。 */
export async function ensureUser() {
  const existing = getUserCreds()
  if (existing) return existing
  if (!userPromise) {
    userPromise = (async () => {
      const res = await fetch(`${BASE}/users/register`, { method: 'POST' })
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

/** 流式运行智能体（SSE）：返回最终结果；过程中通过 onEvent(event, data) 推送 status/step/meta/delta/done。 */
export async function streamAgentRun(payload, onEvent) {
  await ensureUser()
  const res = await fetch(`${BASE}/agent/run/stream`, {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify(payload),
  })
  if (!res.ok) {
    const text = await res.text()
    let data = null
    try {
      data = text ? JSON.parse(text) : null
    } catch {
      data = null
    }
    const detail = data && data.detail ? data.detail : res.statusText
    const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    err.status = res.status
    throw err
  }
  if (!res.body || typeof res.body.getReader !== 'function') {
    throw new Error('当前浏览器不支持流式响应，请升级浏览器或稍后重试')
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let finalResult = null
  let streamError = null
  const parser = createSSEParser((event, data) => {
    if (event === 'done') finalResult = data
    if (event === 'error') streamError = data
    if (typeof onEvent === 'function') onEvent(event, data)
  })
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      parser.push(decoder.decode(value, { stream: true }))
    }
    parser.push(decoder.decode())
    parser.flush()
  } finally {
    try {
      reader.releaseLock()
    } catch {
      /* ignore */
    }
  }
  if (streamError) {
    const err = new Error(streamError.detail || '智能体调用失败')
    err.status = streamError.status || 500
    throw err
  }
  if (!finalResult) throw new Error('流式响应提前结束，请重试')
  return finalResult
}

function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const result = String(reader.result || '')
      const idx = result.indexOf(',')
      resolve(idx >= 0 ? result.slice(idx + 1) : '')
    }
    reader.onerror = () => reject(reader.error || new Error('读取文件失败'))
    reader.readAsDataURL(blob)
  })
}

/** 保存 Blob 文件：Android WebView 壳走原生桥接写入系统「下载」目录，浏览器走 a[download]。 */
async function saveBlobFile(blob, filename) {
  const bridge =
    typeof window !== 'undefined' && window.WingWatchAndroid
      ? window.WingWatchAndroid
      : null
  if (bridge && typeof bridge.saveBase64 === 'function') {
    const base64 = await blobToBase64(blob)
    bridge.saveBase64(filename, blob.type || 'application/octet-stream', base64)
    return
  }
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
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
  await saveBlobFile(blob, `wingwatch-order-${orderId}.ics`)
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
  await saveBlobFile(blob, `wingwatch-audit-${(pkg.user_id || 'me').slice(0, 12)}.json`)
  return pkg
}

const q = encodeURIComponent
const userOpt = (extra = {}) => ({ ...extra, user: true })

/** 上传短 WAV 到后端服务离线识别（不落库；401 时自动重新注册匿名身份后重试一次）。 */
export async function transcribeVoice(audio, lang = 'zh-CN') {
  await ensureUser()
  const send = () => {
    const headers = authHeaders()
    headers['Content-Type'] = 'audio/wav'
    return fetch(`${BASE}/voice/transcribe?lang=${q(lang)}`, {
      method: 'POST',
      headers,
      body: audio,
    })
  }
  let res = await send()
  if (res.status === 401 && !adminToken) {
    clearUserCreds()
    await ensureUser()
    res = await send()
  }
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
  return data || {}
}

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
  updateOrderAutonomy: (id, aiAutonomy) =>
    request(`/orders/${id}/autonomy`, userOpt({ method: 'PATCH', body: { ai_autonomy: aiAutonomy } })),
  refreshOrderPrice: (id) => request(`/orders/${id}/refresh`, userOpt({ method: 'POST' })),
  orderInsights: (id, days) =>
    request(`/orders/${id}/insights${days ? `?days=${days}` : ''}`, userOpt()),
  orderDiagnostics: (id, limit = 20) =>
    request(`/orders/${id}/diagnostics?limit=${limit}`, userOpt()),
  fareProbeOrder: (id, refresh = false) =>
    request(`/orders/${id}/fare-probe${refresh ? '?refresh=1' : ''}`, userOpt({ method: 'POST' })),
  analyzePaymentProof: (id, payload) =>
    request(`/orders/${id}/payment/proof-analyze`, userOpt({ method: 'POST', body: payload })),
  confirmPayment: (id, orderNo, paidAmount, proofInvocationId) => {
    const body = {}
    if (orderNo) body.order_no = orderNo
    if (paidAmount !== null && paidAmount !== undefined && paidAmount !== '') {
      body.paid_amount = Number(paidAmount)
    }
    if (proofInvocationId) body.proof_invocation_id = Number(proofInvocationId)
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
  // 通知通道自检（群机器人 / Web Push / 飞书 / Bark）
  notificationStatus: () => request('/me/notifications/status', userOpt()),
  testNotifications: () => request('/me/notifications/test', userOpt({ method: 'POST' })),
  // 系统日历只读订阅（webcal）
  calendarSubscriptionStatus: () => request('/me/calendar/subscription', userOpt()),
  createCalendarSubscription: (label = '我的望航行程') =>
    request('/me/calendar/subscription', userOpt({ method: 'POST', body: { label } })),
  revokeCalendarSubscription: () =>
    request('/me/calendar/subscription', userOpt({ method: 'DELETE' })),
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
  listPolls: (limit = 20) => request(`/flight/polls?limit=${limit}`),
  flightHealth: () => request('/flight/health'),
  verifyAllReceipts: () => request('/receipts/verify'),
  // 管理员端：手动触发真实巡检（需口令）
  pollRealFlights: () => request('/flight/poll', { method: 'POST' }),
  // ---- AI+ 能力（P1/P2） ----
  aiStatus: () => request('/ai/status'),
  voiceStatus: () => request('/voice/status'),
  aiDraft: (payload) => request('/ai/draft', userOpt({ method: 'POST', body: payload })),
  dailyBrief: () => request('/ai/daily-brief', userOpt()),
  generateDailyBrief: () => request('/ai/daily-brief/generate', userOpt({ method: 'POST' })),
  // ---- AI 主理值守：站会 / 值守日志 / 策略师 / 购买顾问 / 可逆小代办 / 周复盘 ----
  aiStandup: (generate = false) =>
    request(`/ai/standup${generate ? '?generate=true' : ''}`, userOpt()),
  standupReply: (text) =>
    request('/ai/standup/reply', userOpt({ method: 'POST', body: { text } })),
  watchLogs: ({ orderId = null, action = '', limit = 30 } = {}) => {
    const params = new URLSearchParams()
    if (orderId) params.set('order_id', String(orderId))
    if (action) params.set('action', action)
    params.set('limit', String(limit))
    return request(`/ai/watch/logs?${params.toString()}`, userOpt())
  },
  watchRun: (orderId = null) =>
    request('/ai/watch/run', userOpt({ method: 'POST', body: orderId ? { order_id: orderId } : {} })),
  watchRoom: () => request('/ai/watch/room'),
  orderStrategyPlan: (id) => request(`/orders/${id}/strategy-plan`, userOpt()),
  orderStrategyProposals: (id, status = '') =>
    request(`/orders/${id}/strategy/proposals${status ? `?status=${q(status)}` : ''}`, userOpt()),
  createStrategyProposal: (id) =>
    request(`/orders/${id}/strategy/proposals`, userOpt({ method: 'POST' })),
  applyStrategyOption: (id, optionId) =>
    request(`/orders/${id}/strategy/plan/apply`, userOpt({ method: 'POST', body: { option_id: optionId } })),
  acceptStrategyProposal: (id, proposalId) =>
    request(`/orders/${id}/strategy/proposals/${proposalId}/accept`, userOpt({ method: 'POST' })),
  rejectStrategyProposal: (id, proposalId) =>
    request(`/orders/${id}/strategy/proposals/${proposalId}/reject`, userOpt({ method: 'POST' })),
  orderPurchaseAdvice: (id, cardId = null) =>
    request(`/orders/${id}/purchase-advice${cardId ? `?card_id=${cardId}` : ''}`, userOpt()),
  aiActions: ({ orderId = null, status = '', limit = 30 } = {}) => {
    const params = new URLSearchParams()
    if (orderId) params.set('order_id', String(orderId))
    if (status) params.set('status', status)
    params.set('limit', String(limit))
    return request(`/ai/actions?${params.toString()}`, userOpt())
  },
  undoAiAction: (actionId) =>
    request(`/ai/actions/${actionId}/undo`, userOpt({ method: 'POST' })),
  weeklyRecap: () => request('/me/wait-recap/weekly', userOpt()),
  preferenceObservations: () => request('/me/preferences/observations', userOpt()),
  acceptPreferenceObservation: (observationId) =>
    request(`/me/preferences/observations/${q(observationId)}/accept`, userOpt({ method: 'POST' })),
  dismissPreferenceObservation: (observationId) =>
    request(`/me/preferences/observations/${q(observationId)}/dismiss`, userOpt({ method: 'POST' })),
  myAiInvocations: (limit = 30) => request(`/ai/me/invocations?limit=${limit}`, userOpt()),
  waitRecap: () => request('/me/wait-recap', userOpt()),
  aiInvocations: (limit = 50) => request(`/ai/invocations?limit=${limit}`),
  aiStats: () => request('/ai/stats'),
  aiOps: () => request('/ai/ops'),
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
  orderExplain: (id, cardId) =>
    request(`/orders/${id}/explain${cardId ? `?card_id=${cardId}` : ''}`, userOpt()),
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
  // 免 Key 公开数据源：实时出行情报（天气/机场气象/接驳/节假日/汇率/航班动态）
  getOrderIntel: (id) => request(`/intel/orders/${id}`, userOpt()),
  // P2-3 共享委托 / 搭子偏好协调
  createShare: (id) => request(`/orders/${id}/share`, userOpt({ method: 'POST' })),
  getShare: (id) => request(`/orders/${id}/share`, userOpt()),
  applyShare: (id) => request(`/orders/${id}/share/apply`, userOpt({ method: 'POST' })),
  mediateShare: (code) => request(`/shares/${q(code)}/mediate`, userOpt({ method: 'POST' })),
  mediateOrderShare: (id) => request(`/orders/${id}/share/mediate`, userOpt({ method: 'POST' })),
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
