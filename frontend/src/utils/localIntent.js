// 端侧本地意图模型推理（与后端 backend/app/services/local_ai.py 完全同构）：
// 字符 unigram/bigram + 关键词哈希特征 → 多项逻辑回归（权重来自 localIntentModel.js，随前端打包）。
// 纯 JavaScript 零依赖、零网络：PWA 离线时也能即时预判用户意图（仅提示/路由，不替代用户确认）。

import { LOCAL_INTENT_MODEL } from '../ai/localIntentModel.js'

export const INTENT_LABELS = {
  create: '新建/蹲票委托',
  query: '查询委托',
  cancel: '取消委托',
  update: '修改委托',
  other: '其他',
}

const KEYWORDS = [
  '帮我',
  '蹲',
  '盯',
  '机票',
  '航班',
  '预算',
  '改成',
  '取消',
  '我的',
  '委托',
  '往返',
  '回收',
  '多少',
]

const CRC_TABLE = (() => {
  const table = new Uint32Array(256)
  for (let i = 0; i < 256; i += 1) {
    let c = i
    for (let k = 0; k < 8; k += 1) {
      c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
    }
    table[i] = c >>> 0
  }
  return table
})()

const encoder = new TextEncoder()

export function crc32(text) {
  const bytes = encoder.encode(String(text ?? ''))
  let crc = 0xffffffff
  for (const byte of bytes) {
    crc = CRC_TABLE[(crc ^ byte) & 0xff] ^ (crc >>> 8)
  }
  return (crc ^ 0xffffffff) >>> 0
}

export function hashFeature(token, space = 512) {
  return crc32(token) % space
}

/** 复刻后端 LocalAIEngine 的特征：中文 unigram/bigram + 关键词哈希，去重后按索引升序。 */
export function extractFeatureIndices(text, space = 512) {
  const clean = String(text ?? '')
    .toLowerCase()
    .replace(/\s+/g, '')
  const chars = Array.from(clean)
  const indices = new Set()
  for (const ch of chars) indices.add(hashFeature(`u:${ch}`, space))
  for (let i = 0; i < chars.length - 1; i += 1) {
    indices.add(hashFeature(`b:${chars[i]}${chars[i + 1]}`, space))
  }
  for (const keyword of KEYWORDS) {
    if (clean.includes(keyword)) indices.add(hashFeature(`k:${keyword}`, space))
  }
  return Array.from(indices).sort((a, b) => a - b)
}

export function softmax(scores) {
  const entries = Object.entries(scores || {})
  if (!entries.length) return {}
  const max = Math.max(...entries.map(([, value]) => Number(value)))
  const exps = entries.map(([key, value]) => [key, Math.exp(Number(value) - max)])
  const total = exps.reduce((sum, [, value]) => sum + value, 0) || 1
  const out = {}
  for (const [key, value] of exps) out[key] = value / total
  return out
}

function round4(value) {
  return Math.round(Number(value) * 10000) / 10000
}

export function predictIntent(text, model = LOCAL_INTENT_MODEL) {
  if (!model || !model.weights || !model.labels) {
    return {
      intent: 'other',
      confidence: 0,
      scores: {},
      source: 'rules_fallback',
      model: 'local-intent-unavailable',
    }
  }
  const labels = model.labels
  const space = Number(model.feature_space) || 512
  const weights = model.weights || {}
  const bias = model.bias || {}
  const indices = extractFeatureIndices(text, space)
  const rawScores = {}
  for (const label of labels) {
    const row = weights[label] || []
    let total = Number(bias[label] || 0)
    for (const idx of indices) {
      if (idx < row.length) total += Number(row[idx] || 0)
    }
    rawScores[label] = total
  }
  const probs = softmax(rawScores)
  let bestLabel = 'other'
  let bestProb = -1
  for (const [label, prob] of Object.entries(probs)) {
    if (prob > bestProb) {
      bestLabel = label
      bestProb = prob
    }
  }
  const roundedScores = {}
  for (const [label, prob] of Object.entries(probs)) roundedScores[label] = round4(prob)
  return {
    intent: bestLabel,
    confidence: round4(Math.max(0, bestProb)),
    scores: roundedScores,
    source: 'local_model_js',
    model: String(model.version || 'local-intent-v1'),
  }
}

export function intentLabel(intent) {
  return INTENT_LABELS[intent] || INTENT_LABELS.other
}
