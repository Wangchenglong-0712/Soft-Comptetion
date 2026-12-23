import test from 'node:test'
import assert from 'node:assert/strict'

import {
  conditionRows,
  filterOrders,
  formatChanges,
  formatDate,
  formatPaymentProof,
  orderMeta,
  proofAnalysisSummary,
  receiptSummary,
} from '../src/utils/order.js'

test('formatDate handles ISO dates and fallbacks', () => {
  assert.equal(formatDate('2027-02-14'), '2月14日')
  assert.equal(formatDate('2027-02-14T10:00:00'), '2月14日')
  assert.equal(formatDate(''), '')
  assert.equal(formatDate(null, '—'), '—')
})

test('conditionRows exposes known and unknown conditions with readable labels', () => {
  const order = {
    conditions: {
      route: '福州-成都',
      date: '2027-02-14',
      time_pref: '晚',
      direct_only: 'true',
      cabin: 'economy',
      live_only: 'true',
      custom_flag: 'x',
    },
  }
  const rows = conditionRows(order)
  assert.deepEqual(rows.slice(0, 6), [
    ['航线', '福州-成都'],
    ['出发日期', '2月14日'],
    ['时段偏好', '晚班'],
    ['只看直飞', '只看直飞'],
    ['舱等', '经济舱'],
    ['仅真实数据', '是（真实飞猪数据）'],
  ])
  assert.deepEqual(rows.at(-1), ['custom_flag', 'x'])
  assert.deepEqual(conditionRows({}), [])
})

test('orderMeta renders round-trip, date window and preferences', () => {
  const round = {
    conditions: { round_trip: '1', date: '2027-02-14', back_date: '2027-02-21', airline: '东航' },
    quantity: 2,
    budget_max: 900,
    valid_until_local: '02-10 23:59',
  }
  const text = orderMeta(round)
  assert.match(text, /去 2月14日/)
  assert.match(text, /回 2月21日/)
  assert.match(text, /东航/)
  assert.match(text, /2 张/)
  assert.match(text, /预算 ¥900/)
  assert.match(text, /至 02-10 23:59/)

  const windowOrder = {
    conditions: { date_start: '2027-02-13', date_end: '2027-02-15', direct_only: 'true' },
    quantity: 1,
  }
  assert.match(orderMeta(windowOrder), /2月13日–2月15日 任一天/)
  assert.match(orderMeta(windowOrder), /只看直飞/)
})

test('receiptSummary differs by audience but keeps core facts', () => {
  const locked = { action: 'price_locked', detail: { price: 720, quantity: 2 } }
  assert.match(receiptSummary(locked, 'user'), /请到飞猪官方页面付款/)
  assert.match(receiptSummary(locked, 'admin'), /等用户去官方页面付款/)

  const paid = {
    action: 'payment_confirmed',
    detail: { quantity: 2, total_price: 1440, order_no: 'FZ123' },
  }
  assert.match(receiptSummary(paid, 'user'), /已确认付款/)
  assert.match(receiptSummary(paid, 'admin'), /用户已付款/)
  assert.match(receiptSummary(paid, 'user'), /FZ123/)

  const updated = {
    action: 'updated',
    detail: { source: 'user_edit', changes: { budget_max: [800, 700], direct_only: ['false', 'true'] } },
  }
  assert.equal(receiptSummary(updated, 'user'), '按你说的改了委托条件')
  assert.match(receiptSummary(updated, 'admin'), /预算 ¥800 → ¥700/)
  assert.match(receiptSummary(updated, 'admin'), /直飞 false → 只看直飞/)

  assert.equal(receiptSummary({ action: 'unknown', detail: {} }, 'admin'), '')
  assert.equal(
    receiptSummary({ action: 'created', detail: { input: '123456789012345678901234567890' } }, 'admin'),
    '「1234567890123456789012…」'
  )
})

test('formatChanges and filterOrders support admin filtering/search', () => {
  assert.equal(
    formatChanges({ quantity: [2, 3], budget_max: [null, 800] }),
    '数量 2 → 3；预算 不限 → ¥800'
  )
  const orders = [
    { id: 1, target: '福州-成都', user_id: 'u_a', status: 'watching', conditions: { route: '福州-成都' } },
    { id: 2, target: '上海-北京', user_id: 'u_b', status: 'cancelled', conditions: { flight_no: 'MU5108' } },
  ]
  assert.equal(filterOrders(orders, { status: 'watching' }).length, 1)
  assert.equal(filterOrders(orders, { search: 'u_b' }).length, 1)
  assert.equal(filterOrders(orders, { search: 'mu5108' }).length, 1)
  assert.equal(filterOrders(orders, { search: '#2' }).length, 1)
  assert.equal(filterOrders(orders, { search: '不存在' }).length, 0)
})

test('proofAnalysisSummary and formatPaymentProof expose AI proof verification', () => {
  assert.equal(proofAnalysisSummary(null), '')
  assert.match(proofAnalysisSummary({ source: 'manual', notes: ['请手动回填'] }), /请手动回填/)
  assert.match(proofAnalysisSummary({ source: 'manual' }), /手动核对/)
  const ok = {
    source: 'cloud_vision',
    verified: true,
    fields: { order_no: 'FLIGGY20261222', paid_amount: 1920 },
    notes: [],
  }
  assert.equal(proofAnalysisSummary(ok), 'AI 截图核验通过 · 订单号 FLIGGY20261222 · 实付 ¥1920')
  const bad = {
    source: 'cloud_vision',
    verified: false,
    fields: { order_no: null, paid_amount: 900 },
    notes: ['金额不一致'],
  }
  assert.match(proofAnalysisSummary(bad), /需人工确认/)
  assert.match(proofAnalysisSummary(bad), /金额不一致/)
  assert.equal(formatPaymentProof({ verification: 'unverified' }), '仅确认已付款（未回填凭证）')
  assert.equal(
    formatPaymentProof({ verification: 'order_no_and_amount', ai_verification: { verified: true } }),
    '订单号与金额已核对 · AI 截图核验通过',
  )
  assert.equal(formatPaymentProof({ verification: 'unverified', ai_verification: { verified: false } }), '仅确认已付款（未回填凭证） · 已附 AI 截图核验记录')
  assert.equal(formatPaymentProof(null), '')
})
