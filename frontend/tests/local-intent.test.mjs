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
import { buildOfflineDraft } from '../src/utils/offlineDraft.js'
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

  // 端侧离线草稿：断网时也能从中文一句话抽取航线/日期/预算/张数并回填
  const { draft } = buildOfflineDraft(
    '帮我蹲明天福州飞成都的晚班直飞机票，预算800，两张，经济舱',
    { baseDate: new Date(2027, 1, 10) }
  )
  assert.equal(draft.source, 'offline_local')
  assert.equal(draft.spec.target, '福州-成都')
  assert.equal(draft.spec.conditions.route, '福州-成都')
  assert.equal(draft.spec.conditions.date, '2027-02-11')
  assert.equal(draft.spec.conditions.time_pref, '晚')
  assert.equal(draft.spec.conditions.direct_only, 'true')
  assert.equal(draft.spec.conditions.cabin, 'economy')
  assert.equal(draft.spec.budget_max, 800)
  assert.equal(draft.spec.quantity, 2)
  assert.equal(draft.missing_fields.length, 0)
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
