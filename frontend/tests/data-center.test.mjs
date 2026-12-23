import test from 'node:test'
import assert from 'node:assert/strict'
import {
  buildWebcalUrl,
  decodeRecoveryCode,
  encodeRecoveryCode,
  summarizeNotifyTest,
} from '../src/utils/dataCenter.js'

test('recovery code encodes and decodes credentials round-trip', () => {
  const creds = { userId: 'u_abc123', userSecret: 'secret-xyz' }
  const code = encodeRecoveryCode(creds)
  assert.match(code, /^WW1:/)
  assert.deepEqual(decodeRecoveryCode(` ${code} `), creds)
  assert.throws(() => decodeRecoveryCode('bad'), /WW1/)
  assert.throws(() => decodeRecoveryCode('WW1:not-json'), /损坏/)
  assert.throws(
    () => decodeRecoveryCode('WW1:' + Buffer.from('{"u":"u1"}').toString('base64')),
    /缺少身份信息/
  )
})

test('buildWebcalUrl converts http(s) origin to webcal and keeps path', () => {
  assert.equal(
    buildWebcalUrl('/api/calendar/tok.ics', 'https://example.test/u'),
    'webcal://example.test/api/calendar/tok.ics'
  )
  assert.equal(
    buildWebcalUrl('/api/calendar/tok.ics', 'http://192.168.1.5:8000/u'),
    'webcal://192.168.1.5:8000/api/calendar/tok.ics'
  )
  assert.equal(buildWebcalUrl('', 'https://example.test'), '')
  assert.equal(buildWebcalUrl('/x', ''), 'webcal://localhost/x')
})

test('summarizeNotifyTest reports empty, partial success and total failure', () => {
  assert.equal(summarizeNotifyTest({ channel_count: 0, hint: '无通道' }).kind, 'empty')
  const ok = summarizeNotifyTest({
    channel_count: 2,
    any_ok: true,
    results: [{ ok: true }, { ok: false }],
  })
  assert.equal(ok.kind, 'ok')
  assert.match(ok.message, /1 个通道成功/)
  assert.match(ok.message, /部分通道失败/)
  const allOk = summarizeNotifyTest({
    channel_count: 1,
    any_ok: true,
    results: [{ ok: true }],
  })
  assert.equal(allOk.message, '测试通知已发送：1 个通道成功')
  assert.equal(summarizeNotifyTest({ channel_count: 2, any_ok: false, results: [] }).kind, 'fail')
})
