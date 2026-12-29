import test from 'node:test'
import assert from 'node:assert/strict'
import { useUserOrderActions } from '../src/composables/useUserOrderActions.js'
import { setUserCreds } from '../src/api.js'
import { proofAnalysisSummary } from '../src/utils/order.js'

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

function makeHarness(handler) {
  const toasts = []
  const calls = []
  let refreshCount = 0
  const originalFetch = globalThis.fetch
  setUserCreds('u_order_actions', 's_order_actions')
  globalThis.fetch = async (url, options = {}) => {
    const method = (options.method || 'GET').toUpperCase()
    const key = `${method} ${String(url)}`
    calls.push(key)
    return handler(key, options)
  }
  const actions = useUserOrderActions({
    showToast: (message) => toasts.push(message),
    refresh: async () => {
      refreshCount += 1
    },
    readImageFile: (file, cb) => cb({ base64: 'AAAA', type: 'image/png' }),
  })
  return {
    actions,
    toasts,
    calls,
    refreshCount: () => refreshCount,
    restore: () => {
      globalThis.fetch = originalFetch
    },
  }
}

const tick = () => new Promise((resolve) => setTimeout(resolve, 10))

test('onProofImageChange ignores empty selection and fills payment fields after AI proof analysis', async () => {
  const analysis = {
    invocation_id: 4,
    source: 'cloud_vision',
    verified: true,
    fields: { order_no: 'FLIGGY20261222', paid_amount: 900 },
    notes: ['截图清晰'],
  }
  const h = makeHarness((key) => {
    if (key === 'POST /api/orders/7/payment/proof-analyze') return jsonResponse(analysis)
    throw new Error(`unexpected request ${key}`)
  })
  try {
    const emptyEvent = { target: { files: [], value: 'C:\\fakepath\\empty.png' } }
    h.actions.onProofImageChange({ id: 7 }, emptyEvent)
    assert.equal(emptyEvent.target.value, '')
    assert.equal(h.calls.length, 0)

    const event = { target: { files: [{ name: 'proof.png' }], value: 'C:\\fakepath\\proof.png' } }
    h.actions.onProofImageChange({ id: 7 }, event)
    assert.equal(event.target.value, '')
    await tick()
    assert.equal(h.calls.length, 1)
    assert.deepEqual(h.actions.proofAnalysis[7], analysis)
    assert.equal(h.actions.payOrderNos[7], 'FLIGGY20261222')
    assert.equal(h.actions.payAmounts[7], 900)
    assert.equal(h.toasts.at(-1), proofAnalysisSummary(analysis))
    assert.equal(h.actions.proofAnalyzing.value, null)
  } finally {
    h.restore()
  }
})

test('onProofImageChange reports analysis failure and clears busy state', async () => {
  const h = makeHarness((key) => {
    if (key === 'POST /api/orders/8/payment/proof-analyze') {
      return jsonResponse({ detail: '核验服务不可用' }, 500)
    }
    throw new Error(`unexpected request ${key}`)
  })
  try {
    h.actions.proofAnalysis[8] = { stale: true }
    const event = { target: { files: [{ name: 'proof.png' }], value: 'proof.png' } }
    h.actions.onProofImageChange({ id: 8 }, event)
    await tick()
    assert.equal(h.actions.proofAnalysis[8], undefined)
    assert.equal(h.toasts.at(-1), '核验服务不可用')
    assert.equal(h.actions.proofAnalyzing.value, null)
  } finally {
    h.restore()
  }
})

test('confirmPay rejects invalid proof fields before calling the API', async () => {
  const h = makeHarness((key) => {
    throw new Error(`unexpected request ${key}`)
  })
  try {
    const order = { id: 7, quantity: 1, payment: { total: 960 } }
    h.actions.payOrderNos[7] = 'bad no!'
    await h.actions.confirmPay(order)
    assert.match(h.toasts.at(-1), /订单号需为 6–32 位/)
    assert.equal(h.calls.length, 0)

    h.actions.payOrderNos[7] = 'FLIGGY20261222'
    h.actions.payAmounts[7] = '1.5'
    await h.actions.confirmPay(order)
    assert.match(h.toasts.at(-1), /实付金额需为正整数/)
    assert.equal(h.calls.length, 0)
    assert.equal(h.refreshCount(), 0)
  } finally {
    h.restore()
  }
})

test('confirmPay records price difference, clears drafts and reports remaining quantity', async () => {
  let sentBody = null
  const h = makeHarness((key, options) => {
    if (key === 'POST /api/orders/7/payment/confirm') {
      sentBody = JSON.parse(options.body)
      return jsonResponse({
        order: { quantity: 2 },
        done: false,
        payment_receipt: {
          proof: {
            verification: 'order_no_amount_mismatch',
            price_changed: true,
            variance: -60,
            locked_total: 960,
            paid_amount: 900,
          },
        },
      })
    }
    throw new Error(`unexpected request ${key}`)
  })
  try {
    const order = { id: 7, quantity: 3, payment: { total: 960 } }
    h.actions.payOrderNos[7] = 'FLIGGY20261222'
    h.actions.payAmounts[7] = 900
    h.actions.proofAnalysis[7] = { invocation_id: 5 }
    await h.actions.confirmPay(order)
    assert.deepEqual(sentBody, {
      order_no: 'FLIGGY20261222',
      paid_amount: 900,
      proof_invocation_id: 5,
    })
    assert.equal(h.toasts.length, 2)
    assert.match(h.toasts[0], /实付金额与锁定价不同/)
    assert.match(h.toasts[1], /已确认付款，继续帮你盯剩下的 2 张/)
    assert.match(h.toasts[1], /（订单 FLIGGY20261222）/)
    assert.match(h.toasts[1], /订单号已核对/)
    assert.equal(h.actions.payOrderNos[7], undefined)
    assert.equal(h.actions.payAmounts[7], undefined)
    assert.equal(h.actions.proofAnalysis[7], undefined)
    assert.equal(h.refreshCount(), 1)
  } finally {
    h.restore()
  }
})

test('confirmPay reports completed purchase and refreshes after API errors', async () => {
  let sentBody = null
  const h = makeHarness((key, options) => {
    if (key === 'POST /api/orders/7/payment/confirm') {
      sentBody = JSON.parse(options.body)
      return jsonResponse({ order: { quantity: 1 }, done: true, payment_receipt: { proof: null } })
    }
    if (key === 'POST /api/orders/8/payment/confirm') {
      return jsonResponse({ detail: '待付款状态已变化，请刷新' }, 409)
    }
    throw new Error(`unexpected request ${key}`)
  })
  try {
    h.actions.payOrderNos[7] = 'FLIGGY20261222'
    await h.actions.confirmPay({ id: 7, quantity: 1, payment: { total: 500 } })
    assert.deepEqual(sentBody, { order_no: 'FLIGGY20261222' })
    assert.equal(h.toasts.at(-1), '已确认付款，订好了（订单 FLIGGY20261222）')
    assert.equal(h.refreshCount(), 1)

    h.actions.payOrderNos[8] = 'FLIGGY20261222'
    await h.actions.confirmPay({ id: 8, quantity: 1, payment: { total: 500 } })
    assert.equal(h.toasts.at(-1), '待付款状态已变化，请刷新')
    assert.equal(h.refreshCount(), 2)
  } finally {
    h.restore()
  }
})

test('abandonPay refreshes after success and reports API errors', async () => {
  const h = makeHarness((key) => {
    if (key === 'POST /api/orders/7/payment/abandon') return jsonResponse({ ok: true })
    if (key === 'POST /api/orders/8/payment/abandon') {
      return jsonResponse({ detail: '委托不存在' }, 404)
    }
    throw new Error(`unexpected request ${key}`)
  })
  try {
    await h.actions.abandonPay({ id: 7 })
    assert.equal(h.toasts.at(-1), '好，没付就继续帮你盯着')
    await h.actions.abandonPay({ id: 8 })
    assert.equal(h.toasts.at(-1), '委托不存在')
    assert.equal(h.refreshCount(), 2)
  } finally {
    h.restore()
  }
})

test('refreshRealPrice covers pending, skipped, events, unavailable and default outcomes', async () => {
  const responses = [
    [{ pending: true, stats: {} }, /已开始在后台定向查价/],
    [{ stats: { skipped_locked: true } }, /后台正在巡检，稍后会自动重试本单/],
    [{ stats: { skipped: true } }, /真实价格源暂时熔断/],
    [{ stats: { events: 2, queries: 3 } }, /命中 2 个符合条件价格/],
    [{ stats: { failed: 3, queries: 3 } }, /真实价格源暂时不可用/],
    [{ stats: { queries: 3 } }, /查询 3 条日期，暂无符合条件的新低价/],
    [jsonResponse({ detail: '刷新太频繁' }, 429), /刷新太频繁/],
  ]
  let index = 0
  const h = makeHarness((key) => {
    if (key !== 'POST /api/orders/7/refresh') throw new Error(`unexpected request ${key}`)
    const item = responses[index]
    index += 1
    if (item[0] instanceof Error || item[0].ok === false) return item[0]
    return jsonResponse(item[0])
  })
  try {
    for (const [, pattern] of responses) {
      await h.actions.refreshRealPrice({ id: 7 })
      assert.match(h.toasts.at(-1), pattern)
      assert.equal(h.actions.refreshingOrder.value, null)
    }
    // 出错的那次不触发 refresh，其余 6 次各刷新一次
    assert.equal(h.refreshCount(), 6)

    // 正在刷新时忽略重复点击
    const callsBefore = h.calls.length
    h.actions.refreshingOrder.value = 99
    await h.actions.refreshRealPrice({ id: 7 })
    assert.equal(h.calls.length, callsBefore)
    assert.equal(h.actions.refreshingOrder.value, 99)
  } finally {
    h.restore()
  }
})
