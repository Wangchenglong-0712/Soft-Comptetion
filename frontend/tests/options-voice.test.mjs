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
  canRecordAudio,
  createVoiceRecognizer,
  createWavRecorder,
  downsampleFloat32,
  encodeWav,
  getSpeechRecognitionCtor,
  isSecureVoiceContext,
  isSpeechSynthesisSupported,
  mergeFloat32,
  normalizeTranscript,
  resolveVoiceSupport,
  speakText,
  stopSpeaking,
  voiceErrorMessage,
  voiceSupportMessage,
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
  assert.equal(isSpeechSynthesisSupported(win), true)
  assert.equal(isSpeechSynthesisSupported({ speechSynthesis: {} }), false)
  // 优先选择同语言 voice，并在暂停时 resume（Chrome 语音播报常见卡住场景）
  const zhVoice = { lang: 'zh-CN', name: 'Chinese' }
  const enVoice = { lang: 'en-US', name: 'English' }
  const resumed = []
  const voicesWin = {
    SpeechSynthesisUtterance: FakeUtterance,
    speechSynthesis: {
      paused: true,
      getVoices: () => [enVoice, zhVoice],
      cancel() {},
      speak(u) { spoken.push(u) },
      resume() { resumed.push('resume') },
    },
  }
  assert.equal(speakText(voicesWin, '你好'), true)
  assert.equal(spoken[spoken.length - 1].voice, zhVoice)
  assert.deepEqual(resumed, ['resume'])
})

test('voice support resolution covers secure context, browser and local ASR paths', () => {
  assert.equal(isSecureVoiceContext(null), false)
  assert.equal(isSecureVoiceContext({ isSecureContext: false }), false)
  assert.equal(isSecureVoiceContext({ isSecureContext: true }), true)
  assert.equal(isSecureVoiceContext({ location: { protocol: 'https:', hostname: 'example.com' } }), true)
  assert.equal(isSecureVoiceContext({ location: { protocol: 'http:', hostname: '192.168.1.5' } }), false)
  assert.equal(isSecureVoiceContext({ location: { protocol: 'http:', hostname: 'localhost' } }), true)

  const noWindow = resolveVoiceSupport(null)
  assert.equal(noWindow.supported, false)
  assert.equal(noWindow.reason, 'no-window')
  assert.match(voiceSupportMessage(noWindow), /当前浏览器不支持语音识别/)
  assert.equal(voiceSupportMessage({ supported: true }), '')

  const insecure = resolveVoiceSupport({
    isSecureContext: false,
    webkitSpeechRecognition: class {},
    navigator: { mediaDevices: { getUserMedia() {} } },
    AudioContext: class {},
  })
  assert.equal(insecure.supported, false)
  assert.equal(insecure.reason, 'insecure-context')
  assert.equal(canRecordAudio({ isSecureContext: false }), false)
  assert.match(voiceSupportMessage(insecure), /HTTPS/)

  const recordCapable = {
    isSecureContext: true,
    navigator: { mediaDevices: { getUserMedia() {} } },
    AudioContext: class {},
  }
  assert.equal(canRecordAudio(recordCapable), true)
  const browserOnly = resolveVoiceSupport({ ...recordCapable, webkitSpeechRecognition: class {} })
  assert.equal(browserOnly.supported, true)
  assert.equal(browserOnly.browserRecognition, true)
  assert.equal(browserOnly.localAsr, false)

  const localOnly = resolveVoiceSupport(recordCapable, true)
  assert.equal(localOnly.supported, true)
  assert.equal(localOnly.browserRecognition, false)
  assert.equal(localOnly.localAsr, true)
  assert.equal(localOnly.reason, '')

  const unsupported = resolveVoiceSupport(recordCapable, false)
  assert.equal(unsupported.supported, false)
  assert.equal(unsupported.reason, 'unsupported-browser')

  const localWithoutRecorder = resolveVoiceSupport(
    { isSecureContext: true, navigator: {} },
    true
  )
  assert.equal(localWithoutRecorder.supported, false)
  assert.equal(localWithoutRecorder.reason, 'no-recording-api')
  assert.match(voiceSupportMessage(localWithoutRecorder), /无法调用麦克风/)
})

test('voiceErrorMessage maps browser/recording errors to actionable Chinese messages', () => {
  assert.match(voiceErrorMessage('not-allowed'), /麦克风权限被拒绝/)
  assert.match(voiceErrorMessage('service-not-allowed'), /麦克风权限被拒绝/)
  assert.match(voiceErrorMessage('audio-capture'), /未检测到可用的麦克风/)
  assert.match(voiceErrorMessage('no-speech'), /没有听到语音/)
  assert.match(voiceErrorMessage('network'), /服务端离线识别/)
  assert.match(voiceErrorMessage('language-not-supported'), /不支持中文语音识别/)
  assert.match(voiceErrorMessage('aborted'), /已取消/)
  assert.match(voiceErrorMessage('timeout'), /超时/)
  assert.match(voiceErrorMessage('not-supported'), /不支持麦克风录音/)
  assert.match(voiceErrorMessage('insecure-context'), /HTTPS/)
  assert.match(voiceErrorMessage('custom-error'), /custom-error/)
  assert.match(voiceErrorMessage(''), /请改用文字/)
})

test('encodeWav, downsampleFloat32 and mergeFloat32 produce valid PCM WAV buffers', () => {
  const wav = encodeWav(new Float32Array([-1, 0, 0.5, 1]), 16000)
  assert.equal(wav.byteLength, 44 + 4 * 2)
  const view = new DataView(wav)
  const ascii = (offset, len) =>
    Array.from({ length: len }, (_, i) => String.fromCharCode(view.getUint8(offset + i))).join('')
  assert.equal(ascii(0, 4), 'RIFF')
  assert.equal(ascii(8, 4), 'WAVE')
  assert.equal(ascii(12, 4), 'fmt ')
  assert.equal(ascii(36, 4), 'data')
  assert.equal(view.getUint32(4, true), 36 + 8)
  assert.equal(view.getUint16(22, true), 1)
  assert.equal(view.getUint32(24, true), 16000)
  assert.equal(view.getUint32(40, true), 8)
  assert.equal(view.getInt16(44, true), -32768)
  assert.equal(view.getInt16(46, true), 0)
  assert.equal(view.getInt16(48, true), 16383)
  assert.equal(view.getInt16(50, true), 32767)
  assert.equal(encodeWav(null, 0).byteLength, 44)

  const down = downsampleFloat32(new Float32Array([1, 2, 3, 4, 5, 6, 7, 8]), 4, 2)
  assert.deepEqual(Array.from(down), [1.5, 3.5, 5.5, 7.5])
  const same = downsampleFloat32(new Float32Array([1, 2]), 16000, 16000)
  assert.deepEqual(Array.from(same), [1, 2])
  assert.equal(downsampleFloat32(null, 48000, 16000).length, 0)

  const merged = mergeFloat32([new Float32Array([1, 2]), null, new Float32Array([3])])
  assert.deepEqual(Array.from(merged), [1, 2, 3])
  assert.equal(mergeFloat32(null).length, 0)
})

function makeFakeRecordingWindow({ getUserMedia, withGain = true } = {}) {
  const state = {
    constraints: null,
    trackStops: 0,
    ctxClosed: false,
    resumed: 0,
    proc: null,
    sourceConnected: 0,
    gain: null,
  }
  class FakeProcessor {
    constructor() {
      this.onaudioprocess = null
      this.disconnected = false
      state.proc = this
    }
    connect() {}
    disconnect() {
      this.disconnected = true
    }
  }
  class FakeSource {
    connect() {
      state.sourceConnected += 1
    }
    disconnect() {}
  }
  class FakeGain {
    constructor() {
      this.gain = { value: 1 }
      this.disconnected = false
      state.gain = this
    }
    connect() {}
    disconnect() {
      this.disconnected = true
    }
  }
  class FakeAudioContext {
    constructor() {
      this.sampleRate = 16000
      this.state = 'suspended'
      this.destination = {}
    }
    resume() {
      state.resumed += 1
    }
    createMediaStreamSource() {
      return new FakeSource()
    }
    createScriptProcessor() {
      return new FakeProcessor()
    }
    close() {
      state.ctxClosed = true
    }
  }
  if (withGain) FakeAudioContext.prototype.createGain = () => new FakeGain()
  const stream = {
    getTracks: () => [
      {
        stop: () => {
          state.trackStops += 1
        },
      },
    ],
  }
  const win = {
    isSecureContext: true,
    AudioContext: FakeAudioContext,
    navigator: {
      mediaDevices: {
        getUserMedia: async (constraints) => {
          state.constraints = constraints
          if (getUserMedia) return getUserMedia(constraints)
          return stream
        },
      },
    },
  }
  return { win, state }
}

test('createWavRecorder captures microphone frames, encodes WAV and releases resources', async () => {
  const { win, state } = makeFakeRecordingWindow()
  const completed = []
  const errors = []
  let started = 0
  const rec = createWavRecorder({
    win,
    onStart: () => (started += 1),
    onComplete: (wav, meta) => completed.push({ wav, meta }),
    onError: (reason) => errors.push(reason),
  })
  assert.equal(rec.start(), true)
  await new Promise((resolve) => setTimeout(resolve, 0))
  assert.equal(rec.state, 'recording')
  assert.equal(started, 1)
  assert.equal(state.resumed, 1)
  assert.equal(state.constraints.audio.channelCount, 1)
  assert.equal(rec.start(), true) // 已启动时重复调用保持原会话
  const emit = (value) =>
    state.proc.onaudioprocess({
      inputBuffer: { getChannelData: () => new Float32Array(4096).fill(value) },
    })
  emit(0.25)
  emit(-0.25)
  rec.stop()
  assert.equal(rec.state, 'done')
  assert.deepEqual(errors, [])
  assert.equal(completed.length, 1)
  assert.equal(completed[0].meta.durationSeconds, 0.51)
  assert.equal(completed[0].meta.sampleRate, 16000)
  assert.equal(completed[0].wav.byteLength, 44 + 8192 * 2)
  assert.equal(state.trackStops, 1)
  assert.equal(state.ctxClosed, true)
  assert.equal(state.gain.gain.value, 0)
  // 结束后再次开始不会重用已完成实例
  assert.equal(rec.start(), false)
})

test('createWavRecorder degrades on unsupported, denied, cancelled and too-short recordings', async () => {
  const unsupportedErrors = []
  const unsupported = createWavRecorder({
    win: { isSecureContext: true, navigator: {} },
    onError: (reason) => unsupportedErrors.push(reason),
  })
  assert.equal(unsupported.start(), false)
  assert.deepEqual(unsupportedErrors, ['not-supported'])

  const denied = makeFakeRecordingWindow({
    getUserMedia: () => Promise.reject(Object.assign(new Error('denied'), { name: 'NotAllowedError' })),
  })
  const deniedErrors = []
  const deniedRec = createWavRecorder({
    win: denied.win,
    onError: (reason) => deniedErrors.push(reason),
  })
  assert.equal(deniedRec.start(), true)
  await new Promise((resolve) => setTimeout(resolve, 0))
  assert.deepEqual(deniedErrors, ['permission-denied'])
  assert.equal(deniedRec.state, 'done')

  const missingMic = makeFakeRecordingWindow({
    getUserMedia: () => Promise.reject(Object.assign(new Error('none'), { name: 'NotFoundError' })),
  })
  const micErrors = []
  const micRec = createWavRecorder({
    win: missingMic.win,
    onError: (reason) => micErrors.push(reason),
  })
  micRec.start()
  await new Promise((resolve) => setTimeout(resolve, 0))
  assert.deepEqual(micErrors, ['no-microphone'])

  const { win, state } = makeFakeRecordingWindow()
  const shortErrors = []
  let shortCompleted = 0
  const shortRec = createWavRecorder({
    win,
    onError: (reason) => shortErrors.push(reason),
    onComplete: () => (shortCompleted += 1),
  })
  shortRec.start()
  await new Promise((resolve) => setTimeout(resolve, 0))
  shortRec.stop()
  assert.deepEqual(shortErrors, ['no-speech'])
  assert.equal(shortCompleted, 0)
  assert.equal(state.trackStops, 1)

  const cancelWindow = makeFakeRecordingWindow()
  let cancelCompleted = 0
  const cancelErrors = []
  const cancelRec = createWavRecorder({
    win: cancelWindow.win,
    onComplete: () => (cancelCompleted += 1),
    onError: (reason) => cancelErrors.push(reason),
  })
  cancelRec.start()
  await new Promise((resolve) => setTimeout(resolve, 0))
  cancelRec.cancel()
  cancelRec.stop()
  assert.equal(cancelRec.state, 'cancelled')
  assert.equal(cancelCompleted, 0)
  assert.deepEqual(cancelErrors, [])
  assert.equal(cancelWindow.state.trackStops, 1)

  // 权限请求尚未返回时用户点停止：拿到流后立即释放并回传 aborted
  let releaseStream
  const pending = makeFakeRecordingWindow({
    getUserMedia: () =>
      new Promise((resolve) => {
        releaseStream = resolve
      }),
  })
  const pendingErrors = []
  const pendingRec = createWavRecorder({
    win: pending.win,
    onError: (reason) => pendingErrors.push(reason),
  })
  pendingRec.start()
  pendingRec.stop()
  releaseStream({
    getTracks: () => [{ stop: () => (pending.state.trackStops += 1) }],
  })
  await new Promise((resolve) => setTimeout(resolve, 0))
  assert.deepEqual(pendingErrors, ['aborted'])
  assert.equal(pending.state.trackStops, 1)
})
