// 望航 PWA Service Worker：
// 1) 离线应用壳（版本化缓存）：导航网络优先回退缓存；/assets 哈希静态资源缓存优先；
//    /api 与 /ws 永不缓存，避免展示过期业务数据或缓存凭据请求。
// 2) 系统分享目标（POST /share-target）与 Web Push 通知/深链（保持原行为）。
const SHELL_CACHE = 'ww-shell-4.12'
const SHELL_CACHE_PREFIX = 'ww-shell-'
const PRECACHE_URLS = [
  '/u',
  '/manifest.webmanifest',
  '/icon.svg',
  '/icon-192.png',
  '/icon-512.png',
  '/icon-maskable-512.png',
  '/apple-touch-icon.png',
]
const SHARE_CACHE = 'ww-share-v1'
const SHARE_KEY = '/ww-share-payload'

self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      try {
        const cache = await caches.open(SHELL_CACHE)
        await Promise.allSettled(
          PRECACHE_URLS.map(async (url) => {
            const response = await fetch(new Request(url, { cache: 'reload' }))
            if (response && response.ok) await cache.put(url, response.clone())
          })
        )
      } catch (err) {
        /* 缓存不可用时页面仍可在线使用 */
      }
      await self.skipWaiting()
    })()
  )
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      try {
        const keys = await caches.keys()
        await Promise.all(
          keys
            .filter((key) => key.startsWith(SHELL_CACHE_PREFIX) && key !== SHELL_CACHE)
            .map((key) => caches.delete(key))
        )
      } catch (err) {
        /* ignore */
      }
      await self.clients.claim()
    })()
  )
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

async function networkFirstPage(request) {
  const cache = await caches.open(SHELL_CACHE)
  try {
    const response = await fetch(request)
    if (response && response.ok) {
      try {
        await cache.put('/u', response.clone())
      } catch (err) {
        /* 缓存写入失败不影响在线响应 */
      }
    }
    return response
  } catch (err) {
    const cached = (await cache.match('/u')) || (await cache.match('/index.html'))
    if (cached) return cached
    return new Response(
      '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>望航 · 离线</title><body style="font-family:system-ui;padding:32px;line-height:1.7"><h1>望航暂时离线</h1><p>当前网络不可用，且本机还没有缓存过页面。请恢复网络后刷新重试。</p></body>',
      { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } }
    )
  }
}

async function cacheFirstStatic(request) {
  const cache = await caches.open(SHELL_CACHE)
  const cached = await cache.match(request)
  if (cached) return cached
  const response = await fetch(request)
  if (response && response.ok) {
    try {
      await cache.put(request, response.clone())
    } catch (err) {
      /* ignore */
    }
  }
  return response
}

function isStaticShellAsset(pathname) {
  if (pathname.startsWith('/assets/')) return true
  return PRECACHE_URLS.includes(pathname)
}

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url)
  if (event.request.method === 'POST' && url.pathname === '/share-target') {
    event.respondWith(handleShareTarget(event.request))
    return
  }
  if (url.origin !== self.location.origin || event.request.method !== 'GET') return
  // 业务接口、WebSocket、监控与 SW 自身永不缓存
  if (
    url.pathname.startsWith('/api/') ||
    url.pathname === '/ws' ||
    url.pathname === '/metrics' ||
    url.pathname === '/sw.js'
  ) {
    return
  }
  if (event.request.mode === 'navigate') {
    event.respondWith(networkFirstPage(event.request))
    return
  }
  if (isStaticShellAsset(url.pathname)) {
    event.respondWith(cacheFirstStatic(event.request))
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
