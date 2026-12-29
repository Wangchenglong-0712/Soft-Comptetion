import test from 'node:test'
import assert from 'node:assert/strict'
import { useDataCenter } from '../src/composables/useDataCenter.js'
import { resetUserIdentity, setUserCreds } from '../src/api.js'
import { closeWS } from '../src/ws.js'
import { encodeRecoveryCode } from '../src/utils/dataCenter.js'

const SAMPLE_VAPID = (() => {
  const bytes = new Uint8Array(65)
  bytes[0] = 4
  for (let i = 1; i < 65; i += 1) bytes[i] = i
  return Buffer.from(bytes).toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
})()

function jsonResponse(payload, status = 200) {
  const text = JSON.stringify(payload)
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? 'OK' : 'ERROR',
    json: async () => payload,
    text: async () => text,
  }
}

class FakeWebSocket {
  static OPEN = 1
  static instances = []
  constructor(url) {
    this.url = url
    this.readyState = FakeWebSocket.OPEN
    FakeWebSocket.instances.push(this)
  }
  send() {}
  close() {}
}

function makeEnv(overrides = {}) {
  const confirmCalls = []
  const prompts = []
  const clipboardWrites = []
  const env = {
    confirmResult: true,
    permission: 'granted',
    clipboardFails: false,
    registration: {
      pushManager: {
        getSubscription: async () => null,
        subscribe: async () => {
          throw new Error('subscribe should be stubbed per test')
        },
      },
    },
    confirmCalls,
    prompts,
    clipboardWrites,
    isSecureContext: true,
    hasPushManager: true,
    hasNotification: true,
    hasServiceWorker: true,
    ...overrides,
  }
  env.window = {
    location: { href: 'https://example.test/u' },
    confirm: (message) => {
      confirmCalls.push(message)
      return env.confirmResult
    },
    prompt: (message, code) => {
      prompts.push([message, code])
    },
    isSecureContext: env.isSecureContext,
    PushManager: function PushManager() {},
    Notification: {
      requestPermission: async () => {
        env.permissionRequests = (env.permissionRequests || 0) + 1
        return env.permission
      },
    },
  }
  if (!env.hasPushManager) delete env.window.PushManager
  if (!env.hasNotification) delete env.window.Notification
  env.navigator = {
    clipboard: {
      writeText: async (text) => {
        if (env.clipboardFails) throw new Error('clipboard denied')
        clipboardWrites.push(text)
      },
    },
  }
  if (env.hasServiceWorker) {
    env.navigator.serviceWorker = { ready: Promise.resolve(env.registration) }
  }
  env.install = () => {
    env.originals = {
      fetch: globalThis.fetch,
      window: globalThis.window,
      navigator: Object.getOwnPropertyDescriptor(globalThis, 'navigator'),
      location: Object.getOwnPropertyDescriptor(globalThis, 'location'),
      WebSocket: globalThis.WebSocket,
      Notification: globalThis.Notification,
      document: Object.getOwnPropertyDescriptor(globalThis, 'document'),
      createObjectURL: URL.createObjectURL,
      revokeObjectURL: URL.revokeObjectURL,
    }
    globalThis.window = env.window
    globalThis.Notification = env.window.Notification
    globalThis.WebSocket = FakeWebSocket
    Object.defineProperty(globalThis, 'navigator', {
      value: env.navigator,
      configurable: true,
      writable: true,
    })
    Object.defineProperty(globalThis, 'location', {
      value: { protocol: 'https:', host: 'example.test' },
      configurable: true,
      writable: true,
    })
    URL.createObjectURL = () => 'blob:wingwatch-test'
    URL.revokeObjectURL = () => {}
  }
  env.restore = () => {
    closeWS()
    globalThis.fetch = env.originals.fetch
    globalThis.window = env.originals.window
    if (env.originals.navigator) {
      Object.defineProperty(globalThis, 'navigator', env.originals.navigator)
    } else {
      delete globalThis.navigator
    }
    if (env.originals.location) {
      Object.defineProperty(globalThis, 'location', env.originals.location)
    } else {
      delete globalThis.location
    }
    globalThis.WebSocket = env.originals.WebSocket
    globalThis.Notification = env.originals.Notification
    if (env.originals.document) {
      Object.defineProperty(globalThis, 'document', env.originals.document)
    } else {
      delete globalThis.document
    }
    URL.createObjectURL = env.originals.createObjectURL
    URL.revokeObjectURL = env.originals.revokeObjectURL
  }
  return env
}

function makeRoutes(overrides = {}) {
  const routes = {
    'GET /api/me/ai-policy': () => jsonResponse({ ai_policy: { cloud_ai_enabled: true } }),
    'GET /api/ai/me/invocations?limit=30': () =>
      jsonResponse({ invocations: [{ id: 1, purpose: 'trip_plan' }], stats: { total: 1 } }),
    'GET /api/me/push/status': () => jsonResponse({ enabled: true, public_key: SAMPLE_VAPID, subscriptions: [] }),
    'GET /api/me/notifications/status': () =>
      jsonResponse({ channels: [{ channel: 'web_push', label: 'Web Push 系统通知', testable: true }], external_count: 1 }),
    'GET /api/me/calendar/subscription': () => jsonResponse({ subscription: { active: false } }),
    'POST /api/me/calendar/subscription': () =>
      jsonResponse({ subscription: { path: '/api/calendar/token-123.ics' } }),
    'DELETE /api/me/calendar/subscription': () => jsonResponse({ ok: true }),
    'GET /api/me/wait-recap': () =>
      jsonResponse({ summary: { orders_total: 1 }, orders: [] }),
    'POST /api/me/notifications/test': () =>
      jsonResponse({ channel_count: 1, any_ok: true, results: [{ channel: 'web_push', ok: true }] }),
    ...overrides,
  }
  return routes
}

async function setup(routesOverride = {}, envOverrides = {}) {
  const env = makeEnv(envOverrides)
  env.install()
  const calls = []
  const toasts = []
  const changed = []
  let refreshCount = 0
  const routes = makeRoutes(routesOverride)
  globalThis.fetch = async (url, options = {}) => {
    const method = (options.method || 'GET').toUpperCase()
    const key = `${method} ${String(url)}`
    calls.push({ key, body: options.body ? JSON.parse(options.body) : null })
    const route = routes[key]
    if (route === undefined) throw new Error(`unexpected request ${key}`)
    return typeof route === 'function' ? route(options) : route
  }
  resetUserIdentity()
  setUserCreds('u_dc_actions', 's_dc_actions')
  const dc = useDataCenter({
    showToast: (message) => toasts.push(message),
    refresh: async () => {
      refreshCount += 1
    },
    onIdentityChanged: async (id) => {
      changed.push(id)
    },
  })
  return {
    env,
    dc,
    calls,
    toasts,
    changed,
    refreshCount: () => refreshCount,
    cleanup: () => env.restore(),
  }
}

const tick = (ms = 15) => new Promise((resolve) => setTimeout(resolve, ms))

test('data center loads sheets, exposes AI ledger and tolerates failing status endpoints', async () => {
  const h = await setup()
  try {
    h.dc.openDataSheet()
    assert.equal(h.dc.dataSheetOpen.value, true)
    await tick()
    assert.equal(h.dc.aiPolicy.value.cloud_ai_enabled, true)
    assert.deepEqual(h.dc.aiInvocations.value, [{ id: 1, purpose: 'trip_plan' }])
    assert.equal(h.dc.aiStats.value.total, 1)
    assert.equal(h.dc.pushStatus.value.enabled, true)
    assert.equal(h.dc.notifyStatus.value.external_count, 1)
    assert.equal(h.dc.calendarStatus.value.active, false)
    assert.equal(h.dc.waitRecap.value.summary.orders_total, 1)
    assert.equal(h.dc.aiLedgerBusy.value, false)
    assert.equal(h.dc.waitRecapBusy.value, false)

    h.dc.deleteArmed.value = true
    h.dc.closeDataSheet()
    assert.equal(h.dc.dataSheetOpen.value, false)
    assert.equal(h.dc.deleteArmed.value, false)
  } finally {
    h.cleanup()
  }

  const failing = await setup({
    'GET /api/me/ai-policy': () => jsonResponse({ detail: 'offline' }, 503),
    'GET /api/ai/me/invocations?limit=30': () => jsonResponse({ detail: 'offline' }, 503),
    'GET /api/me/push/status': () => jsonResponse({ detail: 'offline' }, 503),
    'GET /api/me/notifications/status': () => jsonResponse({ detail: 'offline' }, 503),
    'GET /api/me/calendar/subscription': () => jsonResponse({ detail: 'offline' }, 503),
    'GET /api/me/wait-recap': () => jsonResponse({ detail: 'offline' }, 503),
  })
  try {
    failing.dc.openDataSheet()
    await tick()
    assert.equal(failing.dc.aiPolicy.value, null)
    assert.deepEqual(failing.dc.aiInvocations.value, [])
    assert.equal(failing.dc.aiStats.value, null)
    assert.equal(failing.dc.pushStatus.value, null)
    assert.equal(failing.dc.notifyStatus.value, null)
    assert.equal(failing.dc.calendarStatus.value, null)
    assert.equal(failing.dc.waitRecap.value, null)
    assert.equal(failing.dc.aiLedgerBusy.value, false)
    assert.equal(failing.dc.waitRecapBusy.value, false)
  } finally {
    failing.cleanup()
  }
})

test('data center guards re-entrant ledger and recap loads', async () => {
  let resolveInvocations
  let resolveRecap
  const h = await setup({
    'GET /api/ai/me/invocations?limit=30': () =>
      new Promise((resolve) => {
        resolveInvocations = resolve
      }),
    'GET /api/me/wait-recap': () =>
      new Promise((resolve) => {
        resolveRecap = resolve
      }),
  })
  try {
    const first = h.dc.loadAiInvocations()
    assert.equal(h.dc.aiLedgerBusy.value, true)
    await h.dc.loadAiInvocations()
    assert.equal(h.calls.filter((c) => c.key === 'GET /api/ai/me/invocations?limit=30').length, 1)
    resolveInvocations(jsonResponse({ invocations: [{ id: 2 }], stats: { total: 1 } }))
    await first
    assert.equal(h.dc.aiLedgerBusy.value, false)
    assert.deepEqual(h.dc.aiInvocations.value, [{ id: 2 }])
    assert.equal(h.dc.aiStats.value.total, 1)

    const pendingRecap = h.dc.loadWaitRecap()
    assert.equal(h.dc.waitRecapBusy.value, true)
    await h.dc.loadWaitRecap()
    assert.equal(h.calls.filter((c) => c.key === 'GET /api/me/wait-recap').length, 1)
    resolveRecap(jsonResponse({ summary: { orders_total: 1 }, orders: [] }))
    await pendingRecap
    assert.equal(h.dc.waitRecapBusy.value, false)
    assert.equal(h.dc.waitRecap.value.summary.orders_total, 1)
  } finally {
    h.cleanup()
  }
})

test('data center calendar, notification test and sheet busy guards', async () => {
  const h = await setup()
  try {
    h.dc.openDataSheet()
    await tick()
    await h.dc.testNotifications()
    assert.match(h.toasts.at(-1), /测试通知已发送/)
    assert.equal(h.dc.notifyTestBusy.value, false)

    await h.dc.createCalendarSubscription()
    assert.equal(h.dc.calendarStatus.value.active, true)
    assert.equal(h.dc.calendarUrl.value, 'webcal://example.test/api/calendar/token-123.ics')

    await h.dc.copyCalendarLink()
    assert.equal(h.toasts.at(-1), '日历订阅链接已复制')
    assert.deepEqual(h.env.clipboardWrites.at(-1), 'webcal://example.test/api/calendar/token-123.ics')

    h.env.clipboardFails = true
    await h.dc.copyCalendarLink()
    assert.equal(h.toasts.at(-1), '复制失败，请长按输入框手动复制')

    // 已激活时取消确认不再发 POST
    h.env.confirmResult = false
    const postsBefore = h.calls.filter((c) => c.key === 'POST /api/me/calendar/subscription').length
    await h.dc.createCalendarSubscription()
    assert.equal(h.calls.filter((c) => c.key === 'POST /api/me/calendar/subscription').length, postsBefore)
    assert.equal(h.dc.calendarBusy.value, false)

    await h.dc.revokeCalendarSubscription()
    assert.equal(h.dc.calendarStatus.value.active, true)

    h.env.confirmResult = true
    await h.dc.revokeCalendarSubscription()
    assert.equal(h.dc.calendarStatus.value.active, false)
    assert.equal(h.dc.calendarUrl.value, '')
    assert.equal(h.toasts.at(-1), '已撤销系统日历订阅，旧链接立即失效')
    assert.equal(h.dc.calendarBusy.value, false)

    // 空链接复制直接返回
    const toastsBefore = h.toasts.length
    await h.dc.copyCalendarLink()
    assert.equal(h.toasts.length, toastsBefore)

    // 弹层：dataBusy 时不允许关闭
    h.dc.dataBusy.value = 'export'
    h.dc.closeDataSheet()
    assert.equal(h.dc.dataSheetOpen.value, true)
    h.dc.dataBusy.value = ''
    h.dc.closeDataSheet()
    assert.equal(h.dc.dataSheetOpen.value, false)
  } finally {
    h.cleanup()
  }

  const failing = await setup({
    'POST /api/me/calendar/subscription': () => jsonResponse({ detail: '生成日历订阅失败' }, 500),
    'DELETE /api/me/calendar/subscription': () => jsonResponse({ detail: '撤销日历订阅失败' }, 500),
    'POST /api/me/notifications/test': () => jsonResponse({ detail: '测试通知发送失败' }, 500),
  })
  try {
    await failing.dc.createCalendarSubscription()
    assert.equal(failing.toasts.at(-1), '生成日历订阅失败')
    assert.equal(failing.dc.calendarBusy.value, false)

    failing.dc.calendarStatus.value = { active: true }
    failing.env.confirmResult = true
    await failing.dc.revokeCalendarSubscription()
    assert.equal(failing.toasts.at(-1), '撤销日历订阅失败')
    assert.equal(failing.dc.calendarBusy.value, false)

    await failing.dc.testNotifications()
    assert.equal(failing.toasts.at(-1), '测试通知发送失败')
    assert.equal(failing.dc.notifyTestBusy.value, false)
  } finally {
    failing.cleanup()
  }
})

test('data center Web Push enable/disable covers unsupported, denied, subscribe and unsubscribe paths', async () => {
  const h = await setup()
  try {
    // 非安全上下文
    h.env.window.isSecureContext = false
    await h.dc.enablePushNotify()
    assert.match(h.toasts.at(-1), /Web Push 需要 HTTPS 安全上下文/)
    assert.equal(h.dc.pushBusy.value, false)
    h.env.window.isSecureContext = true

    // 缺少 PushManager
    delete h.env.window.PushManager
    await h.dc.enablePushNotify()
    assert.match(h.toasts.at(-1), /当前浏览器不支持 Web Push/)
    h.env.window.PushManager = function PushManager() {}

    // 服务端未启用
    h.env.registration.pushManager.getSubscription = async () => null
    const disabled = await setup({
      'GET /api/me/push/status': () => jsonResponse({ enabled: false }),
    })
    try {
      await disabled.dc.enablePushNotify()
      assert.equal(disabled.toasts.at(-1), '服务端未启用 Web Push')
      assert.equal(disabled.dc.pushBusy.value, false)
    } finally {
      disabled.cleanup()
    }

    // 权限被拒绝
    h.env.permission = 'denied'
    await h.dc.enablePushNotify()
    assert.match(h.toasts.at(-1), /系统通知权限未授予/)
    assert.equal(h.env.permissionRequests, 1)
    assert.equal(h.dc.pushBusy.value, false)

    // 新建订阅成功
    h.env.permission = 'granted'
    let subscribeOptions = null
    h.env.registration.pushManager.subscribe = async (options) => {
      subscribeOptions = options
      return {
        endpoint: 'https://push.example.test/sub/1',
        toJSON: () => ({
          endpoint: 'https://push.example.test/sub/1',
          keys: { p256dh: 'p256dh-key', auth: 'auth-key' },
        }),
      }
    }
    const subscribed = []
    let statusLoaded = 0
    const ok = await setup({
      'GET /api/me/push/status': () => {
        statusLoaded += 1
        return jsonResponse({
          enabled: true,
          public_key: SAMPLE_VAPID,
          subscriptions: statusLoaded > 1 ? [{ endpoint: 'https://push.example.test/sub/1' }] : [],
        })
      },
      'POST /api/me/push/subscribe': (options) => {
        subscribed.push(JSON.parse(options.body))
        return jsonResponse({ ok: true })
      },
    })
    try {
      ok.env.registration.pushManager.getSubscription = async () => null
      ok.env.registration.pushManager.subscribe = h.env.registration.pushManager.subscribe
      await ok.dc.enablePushNotify()
      assert.ok(subscribeOptions)
      assert.equal(subscribeOptions.userVisibleOnly, true)
      assert.equal(subscribeOptions.applicationServerKey.length, 65)
      assert.deepEqual(subscribed, [
        {
          endpoint: 'https://push.example.test/sub/1',
          keys: { p256dh: 'p256dh-key', auth: 'auth-key' },
        },
      ])
      assert.match(ok.toasts.at(-1), /系统通知已开启/)
      assert.equal(ok.dc.pushBusy.value, false)
      assert.equal(statusLoaded, 2)

      // 已有订阅时不重复 subscribe
      h.env.registration.pushManager.subscribe = async () => {
        throw new Error('should not subscribe again')
      }
      ok.env.registration.pushManager.getSubscription = async () => ({
        endpoint: 'https://push.example.test/sub/1',
        toJSON: () => ({
          endpoint: 'https://push.example.test/sub/1',
          keys: { p256dh: 'p256dh-key', auth: 'auth-key' },
        }),
      })
      await ok.dc.enablePushNotify()
      assert.match(ok.toasts.at(-1), /系统通知已开启/)

      // 关闭通知：退订并重新加载状态
      let unsubscribeCalled = false
      const unsubscribed = []
      ok.env.registration.pushManager.getSubscription = async () => ({
        endpoint: 'https://push.example.test/sub/1',
        unsubscribe: async () => {
          unsubscribeCalled = true
          return true
        },
      })
      // 复用 fetch 包装以追加退订路由
      const originalFetch = globalThis.fetch
      globalThis.fetch = async (url, options = {}) => {
        const method = (options.method || 'GET').toUpperCase()
        const key = `${method} ${String(url)}`
        if (key === 'POST /api/me/push/unsubscribe') {
          unsubscribed.push(JSON.parse(options.body))
          return jsonResponse({ ok: true })
        }
        return originalFetch(url, options)
      }
      try {
        await ok.dc.disablePushNotify()
        assert.equal(unsubscribeCalled, true)
        assert.deepEqual(unsubscribed, [{ endpoint: 'https://push.example.test/sub/1' }])
        assert.equal(ok.toasts.at(-1), '已关闭系统通知')
        assert.equal(ok.dc.pushBusy.value, false)
      } finally {
        globalThis.fetch = originalFetch
      }
    } finally {
      ok.cleanup()
    }
  } finally {
    h.cleanup()
  }

  // 开启与关闭失败路径
  const failing = await setup({
    'GET /api/me/push/status': () => jsonResponse({ detail: '推送状态读取失败' }, 500),
    'POST /api/me/push/unsubscribe': () => jsonResponse({ detail: '退订失败' }, 500),
  })
  try {
    await failing.dc.enablePushNotify()
    assert.equal(failing.toasts.at(-1), '推送状态读取失败')
    assert.equal(failing.dc.pushBusy.value, false)

    failing.env.registration.pushManager.getSubscription = async () => ({
      endpoint: 'https://push.example.test/sub/1',
      unsubscribe: async () => true,
    })
    await failing.dc.disablePushNotify()
    assert.equal(failing.toasts.at(-1), '退订失败')
    assert.equal(failing.dc.pushBusy.value, false)
  } finally {
    failing.cleanup()
  }
})

test('data center recovery, export, restore, transfer and delete flows', async () => {
  const documentStub = {
    createElement: () => ({ click() {}, remove() {} }),
    body: { appendChild() {} },
  }
  const h = await setup(
    {
      'POST /api/me/recovery-code/rotate': () => jsonResponse({ user_id: 'u_rot', user_secret: 's_rot' }),
      'GET /api/me/export': () =>
        jsonResponse({ user_id: 'u_export_123456', data: { orders: [1, 2], receipts: [1, 2, 3] } }),
      'GET /api/users/me': () => jsonResponse({ user_id: 'u_restore' }),
      'POST /api/users/transfer/code': () => jsonResponse({ transfer_code: 'ZXUKGL' }),
      'POST /api/users/transfer/claim': () => jsonResponse({ user_id: 'u_new', user_secret: 's_new' }),
      'DELETE /api/me/data': () => jsonResponse({ deleted: { orders: 2 } }),
      'POST /api/users/register': () => jsonResponse({ user_id: 'u_fresh', user_secret: 's_fresh' }),
    }
  )
  const originalDocument = Object.getOwnPropertyDescriptor(globalThis, 'document')
  Object.defineProperty(globalThis, 'document', { value: documentStub, configurable: true, writable: true })
  try {
    // 轮换恢复码：未确认不执行
    h.env.confirmResult = false
    await h.dc.rotateRecoveryCode()
    assert.equal(h.calls.filter((c) => c.key === 'POST /api/me/recovery-code/rotate').length, 0)
    h.env.confirmResult = true
    await h.dc.rotateRecoveryCode()
    assert.match(h.toasts.at(-1), /恢复码已重新生成/)
    assert.equal(h.dc.recoveryCopied.value, false)
    assert.equal(h.dc.recoveryBusy.value, false)

    // 导出审计包
    await h.dc.exportMyData()
    assert.equal(h.toasts.at(-1), '审计包已导出（2 条委托 · 3 条回执）')
    assert.equal(h.dc.dataBusy.value, '')

    // 复制恢复码：无身份 → 提示；成功 → toast；剪贴板失败 → 回退 prompt
    resetUserIdentity()
    await h.dc.copyRecoveryCode()
    assert.equal(h.toasts.at(-1), '当前没有可备份的匿名身份')
    setUserCreds('u_copy', 's_copy')
    await h.dc.copyRecoveryCode()
    assert.equal(h.toasts.at(-1), '身份恢复码已复制，请妥善保管（等同于登录凭证）')
    assert.equal(h.dc.recoveryCopied.value, true)
    const expectedCode = encodeRecoveryCode({ userId: 'u_copy', userSecret: 's_copy' })
    assert.equal(h.env.clipboardWrites.at(-1), expectedCode)
    h.env.clipboardFails = true
    await h.dc.copyRecoveryCode()
    assert.equal(h.env.prompts.at(-1)[1], expectedCode)
    assert.match(h.env.prompts.at(-1)[0], /复制身份恢复码/)
    h.env.clipboardFails = false

    // 恢复身份：格式错误 → 提示；验证失败 → 401 提示；成功 → 切换身份并刷新
    h.dc.recoveryCodeInput.value = 'bad-code'
    await h.dc.restoreIdentity()
    assert.match(h.toasts.at(-1), /恢复码格式不正确/)
    assert.equal(h.dc.recoveryBusy.value, false)

    h.dc.recoveryCodeInput.value = encodeRecoveryCode({ userId: 'u_restore', userSecret: 's_restore' })
    await h.dc.restoreIdentity()
    assert.deepEqual(h.changed, ['u_restore'])
    assert.equal(h.dc.recoveryCodeInput.value, '')
    assert.equal(h.dc.dataSheetOpen.value, false)
    assert.match(h.toasts.at(-1), /已恢复匿名身份 u_restore/)
    assert.equal(h.refreshCount(), 1)
    assert.equal(h.dc.recoveryBusy.value, false)

    // 生成迁移码
    await h.dc.generateTransferCode()
    assert.equal(h.dc.transferCode.value, 'ZXUKGL')
    assert.match(h.toasts.at(-1), /设备迁移码已生成/)
    assert.equal(h.dc.transferCodeBusy.value, false)

    // 认领迁移码
    h.dc.transferClaimInput.value = 'ZXUKGL'
    await h.dc.claimTransferIdentity()
    const claimCall = h.calls.find((c) => c.key === 'POST /api/users/transfer/claim')
    assert.deepEqual(claimCall.body, { code: 'ZXUKGL', label: 'new-device' })
    assert.equal(h.changed.at(-1), 'u_new')
    assert.equal(h.dc.transferClaimInput.value, '')
    assert.match(h.toasts.at(-1), /已迁移到新设备身份 u_new/)
    assert.equal(h.refreshCount(), 2)
    assert.equal(h.dc.transferClaimBusy.value, false)

    // 删除全部数据并自动生成新匿名身份
    await h.dc.deleteMyData()
    const deleteCall = h.calls.find((c) => c.key === 'DELETE /api/me/data')
    assert.deepEqual(deleteCall.body, { confirm: true })
    assert.equal(h.changed.at(-1), 'u_fresh')
    assert.equal(h.dc.deleteArmed.value, false)
    assert.match(h.toasts.at(-1), /已删除 2 条委托及全部记录，并生成新的匿名身份/)
    assert.equal(h.refreshCount(), 3)
    assert.equal(h.dc.dataBusy.value, '')
  } finally {
    if (originalDocument) {
      Object.defineProperty(globalThis, 'document', originalDocument)
    } else {
      delete globalThis.document
    }
    h.cleanup()
  }

  // 失败路径
  const failing = await setup({
    'POST /api/me/recovery-code/rotate': () => jsonResponse({ detail: '轮换失败' }, 500),
    'GET /api/me/export': () => jsonResponse({ detail: '导出失败' }, 500),
    'GET /api/users/me': () => jsonResponse({ detail: 'invalid' }, 401),
    'POST /api/users/transfer/code': () => jsonResponse({ detail: '生成迁移码失败' }, 500),
    'POST /api/users/transfer/claim': () => jsonResponse({ detail: '迁移码无效或已过期' }, 400),
    'DELETE /api/me/data': () => jsonResponse({ detail: '删除失败' }, 500),
  })
  try {
    failing.env.confirmResult = true
    await failing.dc.rotateRecoveryCode()
    assert.equal(failing.toasts.at(-1), '轮换失败')
    assert.equal(failing.dc.recoveryBusy.value, false)

    await failing.dc.exportMyData()
    assert.equal(failing.toasts.at(-1), '导出失败')
    assert.equal(failing.dc.dataBusy.value, '')

    failing.dc.recoveryCodeInput.value = encodeRecoveryCode({ userId: 'u_bad', userSecret: 's_bad' })
    await failing.dc.restoreIdentity()
    assert.equal(failing.toasts.at(-1), '恢复码无效或身份已不存在')
    assert.equal(failing.dc.recoveryBusy.value, false)

    await failing.dc.generateTransferCode()
    assert.equal(failing.toasts.at(-1), '生成迁移码失败')
    assert.equal(failing.dc.transferCodeBusy.value, false)

    failing.dc.transferClaimInput.value = 'BADCODE'
    await failing.dc.claimTransferIdentity()
    assert.equal(failing.toasts.at(-1), '迁移码无效或已过期')
    assert.equal(failing.dc.transferClaimBusy.value, false)

    await failing.dc.deleteMyData()
    assert.equal(failing.toasts.at(-1), '删除失败')
    assert.equal(failing.dc.dataBusy.value, '')
  } finally {
    failing.cleanup()
  }
})
