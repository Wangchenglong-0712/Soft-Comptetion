import test from 'node:test'
import assert from 'node:assert/strict'

import { createSSEParser } from '../src/utils/sse.js'

test('createSSEParser parses chunks, CRLF, multiline data and non-JSON payloads', () => {
  const events = []
  const parser = createSSEParser((event, data) => events.push([event, data]))
  const frame =
    'event: status\r\ndata: {"stage":"start"}\r\n\r\n' +
    'event: delta\r\ndata: {"text":"你"}\r\n\r\n'
  // 任意切分（模拟 TCP 分块）
  parser.push(frame.slice(0, 12))
  parser.push(frame.slice(12, 31))
  parser.push(frame.slice(31))
  parser.push('event: note\ndata: plain text\ndata: second line\n\n')
  parser.push(': comment\n\nevent: empty\ndata: {"ok":true}\n\n')
  parser.flush()
  assert.deepEqual(events, [
    ['status', { stage: 'start' }],
    ['delta', { text: '你' }],
    ['note', 'plain text\nsecond line'],
    ['empty', { ok: true }],
  ])
})

test('createSSEParser handles trailing frame on flush and ignores empty input', () => {
  const events = []
  const parser = createSSEParser((event, data) => events.push([event, data]))
  parser.push('')
  parser.push('data: {"a":1}') // 没有结尾空行，等待 flush
  parser.flush()
  parser.flush()
  assert.deepEqual(events, [['message', { a: 1 }]])
  assert.doesNotThrow(() => createSSEParser(null).push('data: 1\n\n'))
})
