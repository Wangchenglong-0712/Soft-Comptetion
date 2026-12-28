import test from 'node:test'
import assert from 'node:assert/strict'
import { useDataCenter } from '../src/composables/useDataCenter.js'

function jsonResponse(payload) {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    json: async () => payload,
    text: async () => JSON.stringify(payload),
  }
}

test('useDataCenter loads sheet status, tests channels, toggles AI policy and creates webcal link', async () => {
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  const calls = []
  const toasts = []
  const changed = []
  try {
    globalThis.window = {
      location: { href: 'https://example.test/u' },
      confirm: () => true,
      prompt: () => {},
    }
    globalThis.fetch = async (url, options = {}) => {
      const path = String(url)
      const method = options.method || 'GET'
      calls.push(`${method} ${path}`)
      if (path.endsWith('/users/register') && method === 'POST') {
        return jsonResponse({ user_id: 'u_test', user_secret: 's_test' })
      }
      if (path.endsWith('/me/ai-policy') && method === 'GET') {
        return jsonResponse({ ai_policy: { cloud_ai_enabled: true } })
      }
      if (path.endsWith('/me/ai-policy') && method === 'PUT') {
        return jsonResponse({ ai_policy: { cloud_ai_enabled: false } })
      }
      if (path.endsWith('/me/push/status')) {
        return jsonResponse({ enabled: true, public_key: 'pub', subscriptions: [] })
      }
      if (path.endsWith('/me/wait-recap')) {
        return jsonResponse({
          summary: { orders_total: 2, saved_total: 120, wait_hours_total: 5 },
          orders: [{ order_id: 1, target: '福州-成都', status: 'executed' }],
        })
      }
      if (path.endsWith('/me/notifications/status')) {
        return jsonResponse({
          channels: [{ channel: 'web_push', label: 'Web Push 系统通知', testable: true }],
          external_count: 1,
        })
      }
      if (path.endsWith('/me/calendar/subscription') && method === 'GET') {
        return jsonResponse({ subscription: { active: false } })
      }
      if (path.endsWith('/me/calendar/subscription') && method === 'POST') {
        // 真实历史响应可能缺少 active 字段：前端应据此仍判定为已启用
        return jsonResponse({
          subscription: { path: '/api/calendar/token-123.ics' },
        })
      }
      if (path.endsWith('/me/notifications/test') && method === 'POST') {
        return jsonResponse({
          channel_count: 2,
          any_ok: true,
          results: [
            { channel: 'web_push', ok: true },
            { channel: 'wecom', ok: false, error: 'down' },
          ],
        })
      }
      throw new Error(`unexpected request ${method} ${path}`)
    }

    const dc = useDataCenter({
      showToast: (message) => toasts.push(message),
      refresh: async () => {},
      onIdentityChanged: async (id) => changed.push(id),
    })

    dc.openDataSheet()
    await new Promise((resolve) => setTimeout(resolve, 20))
    assert.equal(dc.dataSheetOpen.value, true)
    assert.equal(dc.aiPolicy.value.cloud_ai_enabled, true)
    assert.equal(dc.pushStatus.value.enabled, true)
    assert.equal(dc.notifyStatus.value.external_count, 1)
    assert.equal(dc.calendarStatus.value.active, false)
    assert.equal(dc.waitRecap.value.summary.orders_total, 2)
    assert.equal(dc.waitRecap.value.orders[0].target, '福州-成都')

    await dc.testNotifications()
    assert.equal(dc.notifyTestResults.value.any_ok, true)
    assert.match(toasts.at(-1), /1 个通道成功/)
    assert.match(toasts.at(-1), /部分通道失败/)

    await dc.toggleAiPolicy()
    assert.equal(dc.aiPolicy.value.cloud_ai_enabled, false)
    assert.match(toasts.at(-1), /仅本地 AI/)

    await dc.createCalendarSubscription()
    assert.equal(dc.calendarStatus.value.active, true)
    assert.equal(dc.calendarUrl.value, 'webcal://example.test/api/calendar/token-123.ics')
    assert.ok(calls.includes('POST /api/me/notifications/test'))
    assert.deepEqual(changed, [])

    dc.deleteArmed.value = true
    dc.closeDataSheet()
    assert.equal(dc.dataSheetOpen.value, false)
    assert.equal(dc.deleteArmed.value, false)
  } finally {
    globalThis.fetch = originalFetch
    globalThis.window = originalWindow
  }
})
