import test from 'node:test'
import assert from 'node:assert/strict'
import {
  formatRecapItem,
  formatRecapPercent,
  formatSavedAmount,
  formatWaitHours,
  waitRecapStatusLabel,
} from '../src/utils/waitRecap.js'

test('formatWaitHours renders minutes-less hours, days and zero safely', () => {
  assert.equal(formatWaitHours(0), '0 小时')
  assert.equal(formatWaitHours(null), '0 小时')
  assert.equal(formatWaitHours(0.4), '不到 1 小时')
  assert.equal(formatWaitHours(5.6), '6 小时')
  assert.equal(formatWaitHours(24), '1 天')
  assert.equal(formatWaitHours(30.2), '1 天 6 小时')
  assert.equal(formatWaitHours(48.4), '2 天')
})

test('formatSavedAmount distinguishes saved, overpaid, zero and missing reference', () => {
  assert.equal(formatSavedAmount(null), '—')
  assert.equal(formatSavedAmount(undefined), '—')
  assert.equal(formatSavedAmount('bad'), '—')
  assert.equal(formatSavedAmount(440), '省 ¥440')
  assert.equal(formatSavedAmount(-50), '多付 ¥50')
  assert.equal(formatSavedAmount(0), '与首次观察价持平')
})

test('waitRecapStatusLabel and formatRecapPercent map known keys with fallbacks', () => {
  assert.equal(waitRecapStatusLabel('executed'), '已订好')
  assert.equal(waitRecapStatusLabel('watching'), '蹲守中')
  assert.equal(waitRecapStatusLabel('unknown-x'), 'unknown-x')
  assert.equal(waitRecapStatusLabel(''), '未知')
  assert.equal(formatRecapPercent(0.3333), '33%')
  assert.equal(formatRecapPercent(null), '0%')
})

test('formatRecapItem joins duration, polls, cards, payment and savings', () => {
  const line = formatRecapItem({
    activated_at_local: '2026-12-20 10:00',
    wait_hours: 10,
    polls: 2,
    cards: { total: 3, confirmed: 1, rejected: 1, expired: 1 },
    paid_total: 1560,
    paid_quantity: 2,
    reference_price: 1000,
    saved_amount: 440,
  })
  assert.match(line, /2026-12-20 10:00 起/)
  assert.match(line, /守候 10 小时/)
  assert.match(line, /巡检 2 轮/)
  assert.match(line, /决策卡 1 确认 \/ 1 拒绝 \/ 1 过期/)
  assert.match(line, /实付 ¥1560（2 张）/)
  assert.match(line, /首次观察价 ¥1000/)
  assert.match(line, /省 ¥440/)

  const pending = formatRecapItem({
    wait_hours: 0.5,
    polls: 0,
    cards: { total: 0 },
    paid_total: 0,
    reference_price: null,
    saved_amount: null,
  })
  assert.equal(pending, '守候 不到 1 小时 · 巡检 0 轮')
  assert.equal(formatRecapItem(null), '')
})
