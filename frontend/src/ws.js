// WebSocket 实时通道：首帧鉴权（口令不进 URL）+ 指数退避自动重连 + 心跳保活
// 管理员端：connectWS({ adminToken }) → 连接 /ws 后首帧发 {type:'auth', admin_token}（收全量）
// 用户端：  connectWS({ userId, userSecret }) → 首帧发 {type:'auth', user_id, user_secret}（只收自己的）
let socket = null
let heartbeat = null
let role = null
let reconnectTimer = null
let attempts = 0

const listeners = new Set()
const statusListeners = new Set()

function emitStatus(ok) {
  statusListeners.forEach((fn) => fn(ok))
}

function authFrame() {
  if (!role) return null
  if (role.adminToken) {
    return {
      type: 'auth',
      admin_token: role.adminToken,
      ...(role.adminTotp ? { admin_totp: role.adminTotp } : {}),
    }
  }
  if (role.userId) {
    return { type: 'auth', user_id: role.userId, user_secret: role.userSecret || '' }
  }
  return null
}

function connect() {
  if (!role) return
  const proto = location.protocol === 'https:' ? 'wss' : 'ws'
  const ws = new WebSocket(`${proto}://${location.host}/ws`)
  socket = ws

  ws.onopen = () => {
    const frame = authFrame()
    if (frame) ws.send(JSON.stringify(frame))
  }
  ws.onmessage = (e) => {
    try {
      const msg = JSON.parse(e.data)
      if (msg.type === 'hello') {
        attempts = 0
        emitStatus(true)
        return
      }
      listeners.forEach((fn) => fn(msg))
    } catch {
      /* 忽略非 JSON 帧 */
    }
  }
  ws.onclose = () => {
    if (socket === ws) socket = null
    emitStatus(false)
    if (!role) return
    const delay = Math.min(10000, 1500 * 2 ** attempts)
    attempts += 1
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null
      connect()
    }, delay)
  }
  ws.onerror = () => {
    try {
      ws.close()
    } catch {
      /* ignore */
    }
  }
}

export function connectWS(opts) {
  role = opts
  attempts = 0
  if (reconnectTimer) {
    clearTimeout(reconnectTimer)
    reconnectTimer = null
  }
  if (socket) {
    const old = socket
    socket = null
    old.onclose = null
    old.onerror = null
    try {
      old.close()
    } catch {
      /* ignore */
    }
  }
  emitStatus(false)
  connect()
  if (!heartbeat) {
    heartbeat = setInterval(() => {
      if (socket && socket.readyState === WebSocket.OPEN) socket.send('ping')
    }, 25000)
  }
}

export function closeWS() {
  role = null
  if (heartbeat) {
    clearInterval(heartbeat)
    heartbeat = null
  }
  if (reconnectTimer) {
    clearTimeout(reconnectTimer)
    reconnectTimer = null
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
  emitStatus(false)
}

export function onWSMessage(fn) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

export function onWSStatus(fn) {
  statusListeners.add(fn)
  return () => statusListeners.delete(fn)
}
