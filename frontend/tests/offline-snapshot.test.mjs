import test from 'node:test'
import assert from 'node:assert/strict'

import {
  OFFLINE_SNAPSHOT_KEY,
  OFFLINE_SNAPSHOT_MAX_AGE_MS,
  clearOfflineSnapshot,
  formatSnapshotAge,
  isNetworkError,
  loadOfflineSnapshot,
  saveOfflineSnapshot,
} from '../src/utils/offlineSnapshot.js'

function memoryStorage() {
  const map = new Map()
  return {
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => map.set(key, String(value)),
    removeItem: (key) => map.delete(key),
  }
}

const NOW = 1_800_000_000_000

test('离线快照按身份保存并读取最近委托/决策卡/简报', () => {
  const storage = memoryStorage()
  const saved = saveOfflineSnapshot(
    {
      userId: 'u-1',
      orders: [{ id: 1, status: 'watching' }, { id: 2, status: 'executed' }],
      cards: [{ id: 3, status: 'pending' }],
      brief: { headline: '今日简报' },
    },
    { storage, now: NOW }
  )
  assert.equal(saved, true)
  assert.equal(JSON.parse(storage.getItem(OFFLINE_SNAPSHOT_KEY)).userId, 'u-1')
  const snap = loadOfflineSnapshot('u-1', { storage, now: NOW + 5 * 60 * 1000 })
  assert.ok(snap)
  assert.equal(snap.orders.length, 2)
  assert.equal(snap.cards.length, 1)
  assert.equal(snap.brief.headline, '今日简报')
  assert.equal(snap.ageMs, 5 * 60 * 1000)
  assert.equal(snap.stale, false)
  // 其他身份（换设备/删除重建）不可读取旧快照
  assert.equal(loadOfflineSnapshot('u-2', { storage, now: NOW }), null)
})

test('离线快照过期/未来时间/损坏/空数据/超限均安全降级', () => {
  const storage = memoryStorage()
  saveOfflineSnapshot({ userId: 'u-1', orders: [{ id: 1 }] }, { storage, now: NOW })
  assert.equal(
    loadOfflineSnapshot('u-1', { storage, now: NOW + OFFLINE_SNAPSHOT_MAX_AGE_MS + 1 }),
    null
  )
  assert.equal(loadOfflineSnapshot('u-1', { storage, now: NOW - 10 * 60 * 1000 }), null)
  storage.setItem(OFFLINE_SNAPSHOT_KEY, '{not-json')
  assert.equal(loadOfflineSnapshot('u-1', { storage, now: NOW }), null)
  saveOfflineSnapshot({ userId: 'u-1', orders: [], cards: [] }, { storage, now: NOW })
  assert.equal(loadOfflineSnapshot('u-1', { storage, now: NOW }), null)
  // 超大快照拒绝写入，不覆盖已有有效快照
  saveOfflineSnapshot({ userId: 'u-1', orders: [{ id: 1 }] }, { storage, now: NOW })
  const huge = Array.from({ length: 50 }, (_, i) => ({ id: i, note: 'x'.repeat(9000) }))
  assert.equal(saveOfflineSnapshot({ userId: 'u-1', orders: huge }, { storage, now: NOW }), false)
  assert.equal(loadOfflineSnapshot('u-1', { storage, now: NOW }).orders[0].id, 1)
  assert.equal(clearOfflineSnapshot({ storage }), true)
  assert.equal(storage.getItem(OFFLINE_SNAPSHOT_KEY), null)
})

test('快照年龄文案、网络错误识别与存储不可用处理', () => {
  assert.equal(formatSnapshotAge(30 * 1000), '刚刚')
  assert.equal(formatSnapshotAge(5 * 60 * 1000), '5 分钟前')
  assert.equal(formatSnapshotAge(3 * 3600 * 1000), '3 小时前')
  assert.equal(formatSnapshotAge(2 * 24 * 3600 * 1000), '2 天前')
  assert.equal(isNetworkError(new TypeError('Failed to fetch')), true)
  assert.equal(isNetworkError({ status: 500 }), false)
  assert.equal(saveOfflineSnapshot({ userId: 'u-1', orders: [] }, { storage: null }), false)
  assert.equal(loadOfflineSnapshot('u-1', { storage: null }), null)
  const broken = {
    getItem: () => {
      throw new Error('denied')
    },
    setItem: () => {
      throw new Error('denied')
    },
    removeItem: () => {
      throw new Error('denied')
    },
  }
  assert.equal(clearOfflineSnapshot({ storage: broken }), false)
  assert.equal(loadOfflineSnapshot('u-1', { storage: broken }), null)
  assert.equal(saveOfflineSnapshot({ userId: 'u-1', orders: [] }, { storage: broken }), false)
})
