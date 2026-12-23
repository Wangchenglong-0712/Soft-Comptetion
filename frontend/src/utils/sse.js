// 零依赖 SSE 解析器：处理后端 /api/agent/run/stream 的 event/data 帧。
// 支持分块到达（TCP 任意切分）、CRLF、多行 data 与非 JSON 文本。

export function createSSEParser(onEvent) {
  let buffer = ''

  function handleFrame(frame) {
    const lines = String(frame || '').split('\n')
    let event = 'message'
    const dataLines = []
    for (const rawLine of lines) {
      const line = rawLine.replace(/\r$/, '')
      if (!line || line.startsWith(':')) continue
      if (line.startsWith('event:')) {
        event = line.slice(6).trim() || 'message'
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trimStart())
      }
    }
    if (!dataLines.length) return
    const rawData = dataLines.join('\n')
    let data = rawData
    try {
      data = JSON.parse(rawData)
    } catch {
      // 非 JSON 数据保留原始文本
    }
    if (typeof onEvent === 'function') onEvent(event, data)
  }

  function drain() {
    let injected = false
    while (true) {
      const idx = buffer.indexOf('\n\n')
      if (idx < 0) break
      const frame = buffer.slice(0, idx)
      buffer = buffer.slice(idx + 2)
      handleFrame(frame)
      injected = true
    }
    return injected
  }

  return {
    push(chunk) {
      if (chunk) buffer += String(chunk).replace(/\r\n/g, '\n').replace(/\r/g, '\n')
      drain()
    },
    flush() {
      if (buffer.trim()) handleFrame(buffer)
      buffer = ''
    },
  }
}
