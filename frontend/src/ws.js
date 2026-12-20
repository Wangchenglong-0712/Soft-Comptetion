// WebSocket 实时通道：自动重连 + 心跳保活
let socket = null
let heartbeat = null

const listeners = new Set()
const statusListeners = new Set()

function connect() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws'
  socket = new WebSocket(`${proto}://${location.host}/ws`)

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
    setTimeout(connect, 2000)
  }
  socket.onerror = () => socket.close()
}

export function connectWS() {
  if (socket) return
  connect()
  heartbeat = setInterval(() => {
    if (socket && socket.readyState === WebSocket.OPEN) socket.send('ping')
  }, 25000)
}

export function onWSMessage(fn) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

export function onWSStatus(fn) {
  statusListeners.add(fn)
  return () => statusListeners.delete(fn)
}
