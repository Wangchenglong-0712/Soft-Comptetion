// Web Push 订阅辅助纯函数（供用户端与 Node 单元测试共用）。

/** VAPID 公钥 base64url → Uint8Array（pushManager.subscribe 的 applicationServerKey）。 */
export function urlBase64ToUint8Array(base64String) {
  const raw = String(base64String || '').trim()
  if (!raw) throw new Error('缺少 VAPID 公钥')
  if (!/^[A-Za-z0-9_-]+=*$/.test(raw)) throw new Error('VAPID 公钥格式不正确')
  const padding = '='.repeat((4 - (raw.length % 4)) % 4)
  const base64 = (raw + padding).replace(/-/g, '+').replace(/_/g, '/')
  const binary = atob(base64)
  const output = new Uint8Array(binary.length)
  for (let index = 0; index < binary.length; index += 1) {
    output[index] = binary.charCodeAt(index)
  }
  if (output.length !== 65 || output[0] !== 4) {
    throw new Error('VAPID 公钥必须为未压缩 P-256 公钥（65 字节）')
  }
  return output
}

/** 浏览器 PushSubscription → 后端 /api/me/push/subscribe 载荷。 */
export function subscriptionToPayload(subscription) {
  const data = subscription && typeof subscription.toJSON === 'function' ? subscription.toJSON() : subscription
  const endpoint = String((data && data.endpoint) || '').trim()
  const keys = (data && data.keys) || {}
  const p256dh = String(keys.p256dh || '').trim()
  const auth = String(keys.auth || '').trim()
  if (!endpoint || !p256dh || !auth) throw new Error('推送订阅信息不完整')
  return { endpoint, keys: { p256dh, auth } }
}

/** 判断当前环境是否具备 Web Push 条件，返回不可用原因（可用时返回空字符串）。 */
export function pushSupportReason({ isSecureContext, hasServiceWorker, hasPushManager, hasNotification }) {
  if (!isSecureContext) return 'Web Push 需要 HTTPS 安全上下文（服务器部署请通过 HTTPS 域名访问；本地演示可用 .\\启动服务.ps1 -Https 或受信任反向代理）'
  if (!hasServiceWorker) return '当前浏览器不支持 Service Worker'
  if (!hasPushManager) return '当前浏览器不支持 Web Push（iOS 需 16.4+ 并添加到主屏幕）'
  if (!hasNotification) return '当前浏览器不支持系统通知'
  return ''
}
