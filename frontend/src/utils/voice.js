// 语音输入辅助（P-02）：基于浏览器 Web Speech API 的可选语音转文字入口。
// 说明：语音识别由浏览器/系统能力提供；不支持的浏览器降级为文字/截图输入；
// 识别结果只回填“AI 帮填”草稿输入框，不自动提交委托，仍需用户预览确认。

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
