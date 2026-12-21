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
