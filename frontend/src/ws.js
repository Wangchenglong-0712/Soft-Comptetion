// WebSocket 实时通道：按角色连接（管理员端 / 用户端）+ 自动重连 + 心跳保活
// 管理员端：connectWS({ adminToken }) → /ws?admin_token=…（收全量）
// 用户端：  connectWS({ userId })    → /ws?user_id=…（只收自己的）
let socket = null
let heartbeat = null
let role = null

const listeners = new Set()
const statusListeners = new Set()

function buildUrl() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws'
  const q = new URLSearchParams()
  if (role.adminToken) q.set('admin_token', role.adminToken)
  else if (role.userId) q.set('user_id', role.userId)
  const qs = q.toString()
  return `${proto}://${location.host}/ws${qs ? `?${qs}` : ''}`
}

function connect() {
  if (!role) return
  socket = new WebSocket(buildUrl())

  socket.onopen = () => statusListeners.forEach((fn) => fn(true))
  socket.onmessage = (e) => {
    try {
      const msg = JSON.parse(e.data)
      listeners.forEach((fn) => fn(msg))
    } catch {
      /* 忽略非 JSON 帧 */
    }
  }
  socket.onclose = () => {
    statusListeners.forEach((fn) => fn(false))
    setTimeout(() => {
      if (role) connect()
    }, 2000)
  }
  socket.onerror = () => socket && socket.close()
}

export function connectWS(opts) {
  role = opts
  if (socket) return
  connect()
  heartbeat = setInterval(() => {
    if (socket && socket.readyState === WebSocket.OPEN) socket.send('ping')
  }, 25000)
}

export function closeWS() {
  role = null
  if (heartbeat) {
    clearInterval(heartbeat)
    heartbeat = null
  }
  if (socket) {
    const s = socket
    socket = null
    s.onclose = null
    s.onerror = null
    try {
      s.close()
    } catch {
      /* ignore */
    }
  }
  statusListeners.forEach((fn) => fn(false))
}

export function onWSMessage(fn) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

export function onWSStatus(fn) {
  statusListeners.add(fn)
  return () => statusListeners.delete(fn)
}
