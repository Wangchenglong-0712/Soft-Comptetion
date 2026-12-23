import test from 'node:test'
import assert from 'node:assert/strict'

import {
  AIRLINE_OPTIONS,
  CABIN_OPTIONS,
  CITY_OPTIONS,
  FARE_TIER_OPTIONS,
  QUICK_BUDGETS,
  SOURCE_LABEL,
  TIME_OPTIONS,
} from '../src/utils/options.js'
import {
  appendTranscript,
  createVoiceRecognizer,
  getSpeechRecognitionCtor,
  normalizeTranscript,
  speakText,
  stopSpeaking,
} from '../src/utils/voice.js'

test('options expose expected labels and values', () => {
  assert.ok(CITY_OPTIONS.includes('福州') && CITY_OPTIONS.includes('东京'))
  assert.ok(AIRLINE_OPTIONS.includes('东航'))
  assert.deepEqual(TIME_OPTIONS.map((o) => o.value), ['', '早', '午', '晚', '红眼'])
  assert.ok(FARE_TIER_OPTIONS.some((o) => o.value === 'basic'))
  assert.ok(CABIN_OPTIONS.some((o) => o.value === 'business'))
  assert.deepEqual(QUICK_BUDGETS, [600, 800, 1000, 1500])
  assert.equal(SOURCE_LABEL.local_model, '本地端侧模型')
})

test('normalizeTranscript and appendTranscript handle whitespace and limits', () => {
  assert.equal(normalizeTranscript('  明天   福州飞成都  '), '明天 福州飞成都')
  assert.equal(normalizeTranscript(null), '')
  assert.equal(appendTranscript('', ' 明天福州飞成都 '), '明天福州飞成都')
  assert.equal(appendTranscript('明天福州飞成都', '预算800两张'), '明天福州飞成都 预算800两张')
  assert.equal(appendTranscript('明天福州飞成都', '   '), '明天福州飞成都')
  assert.equal(appendTranscript('12345', '67890', 6), '12345 ')
})

test('createVoiceRecognizer degrades gracefully when unsupported', () => {
  assert.equal(getSpeechRecognitionCtor(null), null)
  const rec = createVoiceRecognizer({ win: {} })
  assert.equal(rec.supported, false)
  assert.doesNotThrow(() => rec.start())
  assert.doesNotThrow(() => rec.stop())
})

test('createVoiceRecognizer wires start/result/error/end callbacks', () => {
  const calls = []
  class FakeRecognition {
    start() {
      calls.push(['start', this.lang, this.interimResults])
    }
    stop() {
      calls.push(['stop'])
    }
  }
  const win = { webkitSpeechRecognition: FakeRecognition }
  const received = []
  const errors = []
  let ended = 0
  const rec = createVoiceRecognizer({
    win,
    onResult: (text) => received.push(text),
    onError: (err) => errors.push(err),
    onEnd: () => (ended += 1),
  })
  assert.equal(rec.supported, true)
  // 构造器返回对象无法直接拿到实例；通过原型 hook 获取最后创建的实例
  assert.doesNotThrow(() => rec.start())
  assert.deepEqual(calls[0], ['start', 'zh-CN', false])
  const instance = Object.values(win).length ? null : null
  assert.equal(instance, null)
  // 通过再次创建并捕获实例验证回调
  let last
  class CapturingRecognition {
    constructor() {
      last = this
    }
    start() {}
    stop() {}
  }
  const rec2 = createVoiceRecognizer({
    win: { SpeechRecognition: CapturingRecognition },
    onResult: (text) => received.push(text),
    onError: (err) => errors.push(err),
    onEnd: () => (ended += 1),
  })
  assert.equal(rec2.supported, true)
  rec2.start()
  last.onresult({ results: [[{ transcript: '  明天 福州飞成都 ' }]] })
  last.onerror({ error: 'not-allowed' })
  last.onend()
  assert.deepEqual(received, ['明天 福州飞成都'])
  assert.deepEqual(errors, ['not-allowed'])
  assert.equal(ended, 1)
  rec.stop()
})

test('speakText and stopSpeaking use SpeechSynthesis with graceful fallback', () => {
  assert.equal(speakText(null, '你好'), false)
  assert.equal(speakText({}, '你好'), false)
  assert.equal(speakText({ speechSynthesis: {}, SpeechSynthesisUtterance: function () {} }, '   '), false)
  const spoken = []
  const cancelled = []
  class FakeUtterance {
    constructor(text) {
      this.text = text
    }
  }
  const win = {
    SpeechSynthesisUtterance: FakeUtterance,
    speechSynthesis: {
      cancel: () => cancelled.push('cancel'),
      speak: (u) => spoken.push(u),
    },
  }
  assert.equal(speakText(win, '  你好 世界 '), true)
  assert.equal(cancelled.length, 1)
  assert.equal(spoken[0].text, '你好 世界')
  assert.equal(spoken[0].lang, 'zh-CN')
  assert.ok(spoken[0].rate > 0)
  assert.equal(stopSpeaking(win), true)
  assert.equal(cancelled.length, 2)
  assert.equal(stopSpeaking(null), false)
  assert.equal(stopSpeaking({}), false)
  const throwing = { speechSynthesis: { cancel() { throw new Error('x') } } }
  assert.equal(stopSpeaking(throwing), false)
  const badSpeak = { speechSynthesis: { cancel() {}, speak() { throw new Error('boom') } }, SpeechSynthesisUtterance: FakeUtterance }
  assert.equal(speakText(badSpeak, '测试'), false)
})
