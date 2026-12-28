import test from 'node:test'
import assert from 'node:assert/strict'

import {
  pushSupportReason,
  subscriptionToPayload,
  urlBase64ToUint8Array,
} from '../src/utils/push.js'
import { formatPaymentProof, receiptSummary, validatePaymentProof } from '../src/utils/order.js'

function base64url(bytes) {
  return Buffer.from(bytes).toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

test('urlBase64ToUint8Array decodes a 65-byte uncompressed P-256 public key', () => {
  const raw = new Uint8Array(65)
  raw[0] = 4
  for (let i = 1; i < raw.length; i += 1) raw[i] = i
  const decoded = urlBase64ToUint8Array(base64url(raw))
  assert.equal(decoded.length, 65)
  assert.deepEqual(Array.from(decoded), Array.from(raw))
  assert.throws(() => urlBase64ToUint8Array(''), /缺少 VAPID 公钥/)
  assert.throws(() => urlBase64ToUint8Array('not valid!!'), /格式不正确/)
  assert.throws(() => urlBase64ToUint8Array(base64url(new Uint8Array(10))), /65 字节/)
})

test('subscriptionToPayload normalizes subscription JSON', () => {
  const payload = subscriptionToPayload({
    endpoint: 'https://push.example.com/sub/1',
    keys: { p256dh: 'pub-key', auth: 'auth-key' },
  })
  assert.deepEqual(payload, {
    endpoint: 'https://push.example.com/sub/1',
    keys: { p256dh: 'pub-key', auth: 'auth-key' },
  })
  const viaToJson = subscriptionToPayload({
    toJSON: () => ({
      endpoint: 'https://push.example.com/sub/2',
      keys: { p256dh: 'p2', auth: 'a2' },
    }),
  })
  assert.equal(viaToJson.endpoint, 'https://push.example.com/sub/2')
  assert.throws(() => subscriptionToPayload({ endpoint: '', keys: {} }), /不完整/)
})

test('pushSupportReason reports secure-context and capability gaps', () => {
  assert.equal(
    pushSupportReason({
      isSecureContext: true,
      hasServiceWorker: true,
      hasPushManager: true,
      hasNotification: true,
    }),
    ''
  )
  assert.match(
    pushSupportReason({
      isSecureContext: false,
      hasServiceWorker: true,
      hasPushManager: true,
      hasNotification: true,
    }),
    /HTTPS/
  )
  assert.match(
    pushSupportReason({
      isSecureContext: true,
      hasServiceWorker: false,
      hasPushManager: true,
      hasNotification: true,
    }),
    /Service Worker/
  )
  assert.match(
    pushSupportReason({
      isSecureContext: true,
      hasServiceWorker: true,
      hasPushManager: false,
      hasNotification: true,
    }),
    /Web Push/
  )
  assert.match(
    pushSupportReason({
      isSecureContext: true,
      hasServiceWorker: true,
      hasPushManager: true,
      hasNotification: false,
    }),
    /系统通知/
  )
})

test('validatePaymentProof validates order number and records amount difference', () => {
  const ok = validatePaymentProof('FLIGGY20261222', '960', 960)
  assert.deepEqual(ok.body, { order_no: 'FLIGGY20261222', paid_amount: 960 })
  assert.equal(ok.ok, true)
  assert.equal(ok.priceChanged, false)
  assert.deepEqual(validatePaymentProof('', '', 960).body, {})
  const badNo = validatePaymentProof('bad no!', '', 960)
  assert.equal(badNo.ok, false)
  assert.match(badNo.message, /订单号/)
  // 待付款期间官方调价：允许按实际金额回填，并标记差额供前端提示/回执记录
  const mismatch = validatePaymentProof('FLIGGY20261222', '900', 960)
  assert.equal(mismatch.ok, true)
  assert.equal(mismatch.priceChanged, true)
  assert.match(mismatch.message, /不同/)
  assert.deepEqual(mismatch.body, { order_no: 'FLIGGY20261222', paid_amount: 900 })
  const badAmount = validatePaymentProof('', '1.5', 960)
  assert.equal(badAmount.ok, false)
  assert.match(badAmount.message, /正整数/)
  assert.deepEqual(validatePaymentProof('ABC-12345', '', 960).body, { order_no: 'ABC-12345' })
})

test('formatPaymentProof and receiptSummary expose verification label', () => {
  assert.equal(formatPaymentProof(null), '')
  assert.equal(
    formatPaymentProof({ verification: 'order_no_and_amount' }),
    '订单号与金额已核对'
  )
  assert.equal(formatPaymentProof({ verification: 'unverified' }), '仅确认已付款（未回填凭证）')
  assert.equal(formatPaymentProof({ verification: 'unknown' }), '')
  const changed = formatPaymentProof({
    verification: 'order_no_amount_mismatch',
    price_changed: true,
    variance: -60,
    locked_total: 960,
    paid_amount: 900,
  })
  assert.match(changed, /实付金额与锁定价不同/)
  assert.match(changed, /差额 -60/)
  const text = receiptSummary(
    {
      action: 'payment_confirmed',
      detail: {
        quantity: 2,
        total_price: 1920,
        order_no: 'FLIGGY20261222',
        payment_proof: { verification: 'order_no_and_amount' },
      },
    },
    'user'
  )
  assert.match(text, /订单号与金额已核对/)
})
