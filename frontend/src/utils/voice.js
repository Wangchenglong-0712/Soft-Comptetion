// 语音辅助（P-02）：浏览器 Web Speech API + 服务端离线录音转文字兜底。
// 说明：
// - 识别文本只回填输入框/草稿，不自动提交委托，仍需用户预览确认；
// - 浏览器 Web Speech API 在部分地区/浏览器（Chrome 在线识别依赖 Google 服务）会报 network，
//   因此支持"浏览器录制 WAV → 后端服务离线识别（Windows System.Speech）"作为优先/兜底路径；
// - 语音播报使用浏览器 SpeechSynthesis API，不支持或异常时优雅降级。

export function normalizeTranscript(raw) {
  return String(raw || '').replace(/\s+/g, ' ').trim()
}

export function appendTranscript(existing, transcript, maxLen = 500) {
  const left = normalizeTranscript(existing)
  const right = normalizeTranscript(transcript)
  if (!right) return left
  const merged = left ? `${left} ${right}` : right
  return maxLen > 0 ? merged.slice(0, maxLen) : merged
}

export function getSpeechRecognitionCtor(win) {
  if (!win) return null
  return win.SpeechRecognition || win.webkitSpeechRecognition || null
}

/** 是否处于安全上下文（麦克风/Web Speech API 在非 HTTPS 地址不可用；服务器部署请使用 HTTPS 域名）。 */
export function isSecureVoiceContext(win) {
  if (!win) return false
  if (typeof win.isSecureContext === 'boolean') return win.isSecureContext
  try {
    const loc = win.location
    if (!loc) return true
    if (String(loc.protocol || '') === 'https:') return true
    const host = String(loc.hostname || '')
    return host === 'localhost' || host === '127.0.0.1' || host === '::1' || host === '[::1]'
  } catch {
    return false
  }
}

/** 浏览器是否具备本地录音（getUserMedia + Web Audio）能力。 */
export function canRecordAudio(win) {
  if (!win || !isSecureVoiceContext(win)) return false
  const nav = win.navigator
  const media = nav && nav.mediaDevices
  const AudioCtor = win.AudioContext || win.webkitAudioContext
  return Boolean(
    media &&
      typeof media.getUserMedia === 'function' &&
      typeof AudioCtor === 'function'
  )
}

/**
 * 汇总语音输入能力：浏览器在线识别 / 服务端离线录音识别。
 * localAsrAvailable 来自后端 /api/voice/status 的 local_asr.available。
 */
export function resolveVoiceSupport(win, localAsrAvailable = false) {
  const secure = isSecureVoiceContext(win)
  const browserRecognition = Boolean(getSpeechRecognitionCtor(win)) && secure
  const recording = canRecordAudio(win)
  const localAsr = Boolean(localAsrAvailable) && recording
  const supported = browserRecognition || localAsr
  let reason = ''
  if (!supported) {
    if (!win) reason = 'no-window'
    else if (!secure) reason = 'insecure-context'
    else if (localAsrAvailable && !recording) reason = 'no-recording-api'
    else reason = 'unsupported-browser'
  }
  return { supported, browserRecognition, recording, localAsr, secure, reason }
}

export function voiceSupportMessage(info) {
  if (!info || info.supported) return ''
  switch (info.reason) {
    case 'insecure-context':
      return '当前浏览器不支持语音识别（当前不是 HTTPS 安全环境，无法使用麦克风；请改用 HTTPS 访问或文字/截图输入）'
    case 'no-recording-api':
      return '当前浏览器不支持语音识别（无法调用麦克风录音），请改用文字/截图输入'
    default:
      return '当前浏览器不支持语音识别，请改用文字/截图输入'
  }
}

/** 把底层错误码转换为可操作的中文提示，避免只看到 network/not-allowed。 */
export function voiceErrorMessage(reason) {
  const code = String(reason || '').trim()
  switch (code) {
    case 'insecure-context':
      return '语音识别失败：当前不是 HTTPS 安全环境，无法使用麦克风；请改用文字/截图输入'
    case 'not-allowed':
    case 'service-not-allowed':
    case 'permission-denied':
    case 'NotAllowedError':
    case 'SecurityError':
      return '语音识别失败：麦克风权限被拒绝，请在浏览器地址栏允许麦克风后重试（或改用文字/截图）'
    case 'audio-capture':
    case 'no-microphone':
    case 'NotFoundError':
    case 'DevicesNotFoundError':
      return '语音识别失败：未检测到可用的麦克风，请改用文字/截图输入'
    case 'no-speech':
      return '没有听到语音，请靠近麦克风说清楚后重试'
    case 'network':
      return '语音识别失败：浏览器在线语音识别网络不可用（常见于 Chrome 无法访问语音服务）；请刷新使用服务端离线识别或改用文字/截图'
    case 'language-not-supported':
      return '语音识别失败：当前浏览器不支持中文语音识别，请改用文字/截图输入'
    case 'aborted':
      return '语音输入已取消'
    case 'timeout':
      return '语音识别超时，请缩短语音后重试或改用文字输入'
    case 'not-supported':
      return '语音识别失败：当前浏览器不支持麦克风录音，请改用文字/截图输入'
    case 'audio-error':
      return '语音识别失败：麦克风录音异常，请检查设备或改用文字/截图输入'
    default:
      return code ? `语音识别失败：${code}，可改用文字/截图输入` : '语音识别失败，请改用文字/截图输入'
  }
}

/** 语音播报（浏览器 SpeechSynthesis API，零依赖；不支持/异常时返回 false 并优雅降级）。 */
export function speakText(win, text, { lang = 'zh-CN', rate = 1.05 } = {}) {
  const clean = normalizeTranscript(text)
  if (!clean) return false
  if (!win || !win.speechSynthesis || typeof win.SpeechSynthesisUtterance !== 'function') {
    return false
  }
  try {
    const synth = win.speechSynthesis
    synth.cancel()
    const utterance = new win.SpeechSynthesisUtterance(clean.slice(0, 600))
    utterance.lang = lang
    utterance.rate = rate
    if (typeof synth.getVoices === 'function') {
      try {
        const voices = synth.getVoices() || []
        const target = String(lang || '').toLowerCase()
        const voice =
          voices.find((v) => String((v && v.lang) || '').toLowerCase() === target) ||
          voices.find((v) =>
            String((v && v.lang) || '').toLowerCase().startsWith(target.slice(0, 2))
          )
        if (voice) utterance.voice = voice
      } catch {
        /* 语音列表读取失败不影响默认播报 */
      }
    }
    synth.speak(utterance)
    if (synth.paused && typeof synth.resume === 'function') synth.resume()
    return true
  } catch {
    return false
  }
}

/** 浏览器是否具备语音播报能力。 */
export function isSpeechSynthesisSupported(win) {
  return Boolean(
    win &&
      win.speechSynthesis &&
      typeof win.speechSynthesis.speak === 'function' &&
      typeof win.SpeechSynthesisUtterance === 'function'
  )
}

/** 停止正在进行的语音播报（无能力时静默忽略）。 */
export function stopSpeaking(win) {
  if (!win || !win.speechSynthesis) return false
  try {
    win.speechSynthesis.cancel()
    return true
  } catch {
    return false
  }
}

/** 把单声道 Float32 PCM 编码为标准 16-bit PCM WAV（ArrayBuffer）。 */
export function encodeWav(samples, sampleRate = 16000) {
  const input = samples || new Float32Array(0)
  const frames = input.length || 0
  const rate = Math.max(1, Math.round(Number(sampleRate) || 16000))
  const buffer = new ArrayBuffer(44 + frames * 2)
  const view = new DataView(buffer)
  const writeAscii = (offset, text) => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i))
  }
  writeAscii(0, 'RIFF')
  view.setUint32(4, 36 + frames * 2, true)
  writeAscii(8, 'WAVE')
  writeAscii(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 1, true)
  view.setUint32(24, rate, true)
  view.setUint32(28, rate * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  writeAscii(36, 'data')
  view.setUint32(40, frames * 2, true)
  let offset = 44
  for (let i = 0; i < frames; i += 1) {
    const raw = Number(input[i]) || 0
    const sample = Math.max(-1, Math.min(1, raw))
    view.setInt16(offset, sample < 0 ? sample * 0x8000 : sample * 0x7fff, true)
    offset += 2
  }
  return buffer
}

/** 线性平均降采样到目标采样率（浏览器 AudioContext 常见 44.1k/48k → 16k）。 */
export function downsampleFloat32(samples, inRate, outRate = 16000) {
  const input = samples || new Float32Array(0)
  const inLen = input.length || 0
  if (!inLen || !inRate || inRate <= outRate) {
    return input instanceof Float32Array ? input : Float32Array.from(input)
  }
  const ratio = inRate / outRate
  const outLen = Math.max(1, Math.floor(inLen / ratio))
  const output = new Float32Array(outLen)
  for (let i = 0; i < outLen; i += 1) {
    const start = Math.floor(i * ratio)
    const end = Math.min(inLen, Math.max(start + 1, Math.floor((i + 1) * ratio)))
    let sum = 0
    for (let j = start; j < end; j += 1) sum += input[j] || 0
    output[i] = sum / (end - start)
  }
  return output
}

/** 合并多段录音缓冲。 */
export function mergeFloat32(chunks) {
  const list = Array.isArray(chunks) ? chunks : []
  let total = 0
  for (const chunk of list) total += chunk && chunk.length ? chunk.length : 0
  const merged = new Float32Array(total)
  let offset = 0
  for (const chunk of list) {
    if (!chunk || !chunk.length) continue
    merged.set(chunk, offset)
    offset += chunk.length
  }
  return merged
}

/**
 * 录制麦克风为 16k 单声道 WAV（供后端服务离线识别上传）。
 * 返回 { start(), stop(), cancel(), state }：
 * - start(): 请求麦克风并开始采集；失败通过 onError(错误码) 回调；
 * - stop(): 停止并产出 WAV ArrayBuffer（onComplete(wav, meta)）；录音过短回调 no-speech；
 * - cancel(): 立即释放麦克风且不触发任何结果回调。
 */
export function createWavRecorder({
  win = typeof window !== 'undefined' ? window : null,
  maxSeconds = 15,
  sampleRate = 16000,
  minSeconds = 0.3,
  onStart,
  onComplete,
  onError,
} = {}) {
  let state = 'idle'
  let stream = null
  let ctx = null
  let source = null
  let processor = null
  let silent = null
  let timer = null
  let chunks = []
  let stopRequested = false

  const cleanup = () => {
    if (timer) {
      clearTimeout(timer)
      timer = null
    }
    try {
      if (processor) {
        processor.onaudioprocess = null
        if (typeof processor.disconnect === 'function') processor.disconnect()
      }
    } catch {
      /* ignore */
    }
    try {
      if (source && typeof source.disconnect === 'function') source.disconnect()
    } catch {
      /* ignore */
    }
    try {
      if (silent && typeof silent.disconnect === 'function') silent.disconnect()
    } catch {
      /* ignore */
    }
    try {
      if (ctx && typeof ctx.close === 'function') ctx.close()
    } catch {
      /* ignore */
    }
    try {
      if (stream && typeof stream.getTracks === 'function') {
        for (const track of stream.getTracks() || []) {
          if (track && typeof track.stop === 'function') track.stop()
        }
      }
    } catch {
      /* ignore */
    }
    stream = null
    ctx = null
    source = null
    processor = null
    silent = null
  }

  const fail = (reason) => {
    if (state === 'done' || state === 'cancelled') return
    state = 'done'
    cleanup()
    if (typeof onError === 'function') onError(reason)
  }

  const finish = () => {
    if (state !== 'recording') return
    state = 'stopping'
    const rate = (ctx && ctx.sampleRate) || sampleRate
    const merged = mergeFloat32(chunks)
    chunks = []
    const duration = rate > 0 ? merged.length / rate : 0
    cleanup()
    if (!merged.length || duration < minSeconds) {
      state = 'done'
      if (typeof onError === 'function') onError('no-speech')
      return
    }
    const downsampled = downsampleFloat32(merged, rate, sampleRate)
    const wav = encodeWav(downsampled, sampleRate)
    state = 'done'
    if (typeof onComplete === 'function') {
      onComplete(wav, {
        durationSeconds: Number(duration.toFixed(2)),
        sampleRate,
        bytes: wav.byteLength,
      })
    }
  }

  const handleAudio = (event) => {
    if (state !== 'recording') return
    try {
      const input = event && event.inputBuffer && event.inputBuffer.getChannelData(0)
      if (input && input.length) chunks.push(new Float32Array(input))
    } catch {
      /* 忽略单帧读取异常 */
    }
  }

  const handleStream = (mediaStream) => {
    if (state === 'cancelled') {
      try {
        for (const track of mediaStream.getTracks() || []) track.stop()
      } catch {
        /* ignore */
      }
      return
    }
    stream = mediaStream
    if (state !== 'requesting') return
    if (stopRequested) {
      cleanup()
      state = 'done'
      if (typeof onError === 'function') onError('aborted')
      return
    }
    try {
      const AudioCtor = win.AudioContext || win.webkitAudioContext
      ctx = new AudioCtor()
      if (ctx.state === 'suspended' && typeof ctx.resume === 'function') ctx.resume()
      source = ctx.createMediaStreamSource(stream)
      processor = ctx.createScriptProcessor(4096, 1, 1)
      processor.onaudioprocess = handleAudio
      if (typeof ctx.createGain === 'function') {
        silent = ctx.createGain()
        silent.gain.value = 0
        source.connect(processor)
        processor.connect(silent)
        silent.connect(ctx.destination)
      } else {
        source.connect(processor)
        processor.connect(ctx.destination)
      }
      state = 'recording'
      timer = setTimeout(() => {
        if (state === 'recording') finish()
      }, Math.max(1000, Number(maxSeconds) * 1000 || 15000))
      if (timer && typeof timer.unref === 'function') timer.unref()
      if (typeof onStart === 'function') onStart()
    } catch {
      fail('audio-error')
    }
  }

  function start() {
    if (state === 'requesting' || state === 'recording') return true
    if (state !== 'idle') return false
    if (!win || !canRecordAudio(win)) {
      fail('not-supported')
      return false
    }
    state = 'requesting'
    try {
      const promise = win.navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      })
      if (!promise || typeof promise.then !== 'function') throw new Error('getUserMedia unavailable')
      promise.then(handleStream).catch((err) => {
        const name = String((err && err.name) || '')
        if (name === 'NotAllowedError' || name === 'SecurityError') fail('permission-denied')
        else if (name === 'NotFoundError' || name === 'DevicesNotFoundError') fail('no-microphone')
        else fail('audio-error')
      })
      return true
    } catch {
      fail('audio-error')
      return false
    }
  }

  function stop() {
    if (state === 'requesting') {
      stopRequested = true
      return
    }
    if (state === 'recording') finish()
  }

  function cancel() {
    if (state === 'done' || state === 'cancelled') return
    state = 'cancelled'
    cleanup()
  }

  return {
    start,
    stop,
    cancel,
    get state() {
      return state
    },
  }
}

export function createVoiceRecognizer({
  win = typeof window !== 'undefined' ? window : null,
  lang = 'zh-CN',
  onResult,
  onError,
  onEnd,
} = {}) {
  const Ctor = getSpeechRecognitionCtor(win)
  if (!Ctor) {
    return {
      supported: false,
      start() {},
      stop() {},
    }
  }
  const recognition = new Ctor()
  recognition.lang = lang
  recognition.interimResults = false
  recognition.continuous = false
  recognition.maxAlternatives = 1
  let active = false
  recognition.onresult = (event) => {
    try {
      const results = event && event.results
      const first = results && results[0] && results[0][0]
      const text = normalizeTranscript(first ? first.transcript : '')
      if (text && typeof onResult === 'function') onResult(text)
    } catch {
      /* 忽略单次结果解析异常 */
    }
  }
  recognition.onerror = (event) => {
    active = false
    if (typeof onError === 'function') onError(String((event && event.error) || 'unknown'))
  }
  recognition.onend = () => {
    active = false
    if (typeof onEnd === 'function') onEnd()
  }
  return {
    supported: true,
    start() {
      if (active) return true
      try {
        active = true
        recognition.start()
        return true
      } catch (err) {
        active = false
        if (typeof onError === 'function') onError(String(err && err.message ? err.message : err))
        return false
      }
    },
    stop() {
      if (!active) return
      active = false
      try {
        recognition.stop()
      } catch {
        /* ignore */
      }
    },
  }
}
