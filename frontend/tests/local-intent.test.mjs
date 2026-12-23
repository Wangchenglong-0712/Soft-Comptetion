import test from 'node:test'
import assert from 'node:assert/strict'

import {
  extractFeatureIndices,
  hashFeature,
  intentLabel,
  INTENT_LABELS,
  predictIntent,
  softmax,
} from '../src/utils/localIntent.js'
import { LOCAL_INTENT_MODEL } from '../src/ai/localIntentModel.js'

test('localIntent reproduces backend feature hashing and predictions offline', () => {
  assert.equal(hashFeature('u:福', 512), hashFeature('u:福', 512))
  const indices = extractFeatureIndices('帮我蹲福州到成都的机票', 512)
  assert.ok(indices.includes(hashFeature('k:帮我', 512)))
  assert.ok(indices.includes(hashFeature('b:福州', 512)))
  assert.deepEqual(indices, [...new Set(indices)].sort((a, b) => a - b))

  const cases = [
    ['帮我蹲福州到成都的机票', 'create'],
    ['我的委托', 'query'],
    ['取消委托3', 'cancel'],
    ['预算改成700', 'update'],
    ['附近有什么好吃的', 'other'],
  ]
  for (const [text, expected] of cases) {
    const result = predictIntent(text)
    assert.equal(result.intent, expected, text)
    assert.equal(result.source, 'local_model_js')
    assert.equal(result.model, LOCAL_INTENT_MODEL.version)
    assert.ok(result.confidence > 0 && result.confidence <= 1)
    assert.ok(Object.keys(result.scores).length === LOCAL_INTENT_MODEL.labels.length)
    const total = Object.values(result.scores).reduce((sum, value) => sum + value, 0)
    assert.ok(Math.abs(total - 1) < 0.002)
  }
  assert.equal(intentLabel('create'), INTENT_LABELS.create)
  assert.equal(intentLabel('unknown'), INTENT_LABELS.other)
})

test('localIntent degrades gracefully without a model and softmax handles empty input', () => {
  const fallback = predictIntent('随便说点什么', null)
  assert.equal(fallback.intent, 'other')
  assert.equal(fallback.confidence, 0)
  assert.equal(fallback.source, 'rules_fallback')
  assert.deepEqual(softmax({}), {})
  const probs = softmax({ a: 1, b: 1 })
  assert.ok(Math.abs(probs.a - 0.5) < 1e-9 && Math.abs(probs.b - 0.5) < 1e-9)
})
