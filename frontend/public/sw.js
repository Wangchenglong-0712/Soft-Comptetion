// 望航 PWA Service Worker：只处理系统分享目标（POST /share-target），不缓存页面/接口，
// 避免发版后旧资源残留；分享内容（文字/链接/图片）暂存 Cache Storage，再由 /u 页面读取并生成 AI 草稿。
const SHARE_CACHE = 'ww-share-v1'
const SHARE_KEY = '/ww-share-payload'

self.addEventListener('install', (event) => {
  self.skipWaiting()
})

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim())
})

function readFileAsBase64(file) {
  return new Promise((resolve) => {
    const reader = new FileReader()
    reader.onload = () => {
      const result = String(reader.result || '')
      const idx = result.indexOf(',')
      resolve(idx >= 0 ? result.slice(idx + 1) : '')
    }
    reader.onerror = () => resolve('')
    reader.readAsDataURL(file)
  })
}

async function handleShareTarget(request) {
  const payload = {
    title: '',
    text: '',
    url: '',
    image_base64: '',
    image_media_type: '',
    received_at: new Date().toISOString(),
  }
  try {
    const form = await request.formData()
    payload.title = String(form.get('title') || '')
    payload.text = String(form.get('text') || '')
    payload.url = String(form.get('url') || '')
    const file = form.get('image')
    if (file && typeof file === 'object' && file.size > 0 && file.size <= 2000000) {
      payload.image_media_type = file.type || 'image/png'
      payload.image_base64 = await readFileAsBase64(file)
    }
  } catch (err) {
    payload.text = ''
  }
  try {
    const cache = await caches.open(SHARE_CACHE)
    await cache.put(
      SHARE_KEY,
      new Response(JSON.stringify(payload), { headers: { 'Content-Type': 'application/json' } })
    )
  } catch (err) {
    /* Cache Storage 不可用时静默降级 */
  }
  return Response.redirect(new URL('/u?share=1', self.location.origin).href, 303)
}

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url)
  if (event.request.method === 'POST' && url.pathname === '/share-target') {
    event.respondWith(handleShareTarget(event.request))
  }
})

// Web Push 系统通知：展示服务端推送的决策卡/待付款变化/出行提醒；点击聚焦或打开用户端
self.addEventListener('push', (event) => {
  let payload = {}
  try {
    payload = event.data ? event.data.json() : {}
  } catch (err) {
    payload = { title: '望航', body: event.data ? event.data.text() : '有新的提醒' }
  }
  const title = String(payload.title || '望航 · 有新的提醒')
  const options = {
    body: String(payload.body || ''),
    tag: String(payload.tag || 'wingwatch'),
    data: payload.data || { url: '/u' },
    icon: '/icon-192.png',
    badge: '/icon-192.png',
  }
  event.waitUntil(self.registration.showNotification(title, options))
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const data = event.notification.data || {}
  const targetUrl = new URL(String(data.url || '/u'), self.location.origin).href
  event.waitUntil(
    (async () => {
      const clientsList = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
      for (const client of clientsList) {
        if (client.url && client.url.startsWith(self.location.origin)) {
          try {
            await client.focus()
            if (typeof client.navigate === 'function') await client.navigate(targetUrl)
          } catch (err) {
            /* 聚焦失败则尝试打开新窗口 */
          }
          return
        }
      }
      await self.clients.openWindow(targetUrl)
    })()
  )
})
