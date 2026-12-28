// 离线只读快照：把最近一次成功加载的委托/决策卡/守候简报缓存到本地，
// 断网或服务不可达时在用户端展示上次数据（与当前匿名身份强绑定，不跨身份读取）。
export const OFFLINE_SNAPSHOT_KEY = 'ww_offline_snapshot_v1'
export const OFFLINE_SNAPSHOT_MAX_AGE_MS = 14 * 24 * 60 * 60 * 1000
const MAX_SNAPSHOT_ITEMS = 80
const MAX_SNAPSHOT_BYTES = 350000

function resolveStorage(storage) {
  if (storage !== undefined) return storage
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null
  } catch {
    return null
  }
}

function normalizeItems(value) {
  if (!Array.isArray(value)) return []
  return value.filter((item) => item && typeof item === 'object').slice(0, MAX_SNAPSHOT_ITEMS)
}

export function saveOfflineSnapshot(
  { userId, orders = [], cards = [], brief = null } = {},
  { storage, now = Date.now() } = {}
) {
  const uid = String(userId || '').trim()
  const store = resolveStorage(storage)
  if (!uid || !store) return false
  try {
    const payload = {
      v: 1,
      userId: uid,
      savedAt: Number(now) || Date.now(),
      orders: normalizeItems(orders),
      cards: normalizeItems(cards),
      brief: brief && typeof brief === 'object' ? brief : null,
    }
    const text = JSON.stringify(payload)
    if (text.length > MAX_SNAPSHOT_BYTES) return false
    store.setItem(OFFLINE_SNAPSHOT_KEY, text)
    return true
  } catch {
    return false
  }
}

export function loadOfflineSnapshot(
  userId,
  { storage, now = Date.now(), maxAgeMs = OFFLINE_SNAPSHOT_MAX_AGE_MS } = {}
) {
  const uid = String(userId || '').trim()
  const store = resolveStorage(storage)
  if (!uid || !store) return null
  try {
    const raw = store.getItem(OFFLINE_SNAPSHOT_KEY)
    if (!raw) return null
    const data = JSON.parse(raw)
    if (!data || data.v !== 1 || data.userId !== uid) return null
    const savedAt = Number(data.savedAt) || 0
    if (!savedAt || savedAt > now + 5 * 60 * 1000) return null
    const ageMs = Math.max(0, now - savedAt)
    if (ageMs > maxAgeMs) return null
    const orders = normalizeItems(data.orders)
    const cards = normalizeItems(data.cards)
    if (!orders.length && !cards.length) return null
    return {
      savedAt,
      ageMs,
      stale: ageMs > 24 * 60 * 60 * 1000,
      orders,
      cards,
      brief: data.brief && typeof data.brief === 'object' ? data.brief : null,
    }
  } catch {
    return null
  }
}

export function clearOfflineSnapshot({ storage } = {}) {
  const store = resolveStorage(storage)
  if (!store) return false
  try {
    store.removeItem(OFFLINE_SNAPSHOT_KEY)
    return true
  } catch {
    return false
  }
}

export function formatSnapshotAge(ageMs) {
  const ms = Math.max(0, Number(ageMs) || 0)
  const minutes = Math.floor(ms / 60000)
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return `${minutes} 分钟前`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} 小时前`
  return `${Math.floor(hours / 24)} 天前`
}

export function isNetworkError(error) {
  return !error || typeof error.status !== 'number'
}
