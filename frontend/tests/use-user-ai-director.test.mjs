import test from 'node:test'
import assert from 'node:assert/strict'
import { ref } from 'vue'
import { useUserAiDirector } from '../src/composables/useUserAiDirector.js'
import { setUserCreds } from '../src/api.js'

function jsonResponse(payload, status = 200) {
  const text = JSON.stringify(payload)
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? 'OK' : 'ERROR',
    json: async () => payload,
    text: async () => text,
  }
}

function makeHarness(handler) {
  const calls = []
  const toasts = []
  let refreshCount = 0
  let persistedCount = 0
  const createError = ref('旧错误')
  const cards = ref([])
  const offlineMode = ref(false)
  const originalFetch = globalThis.fetch
  setUserCreds('u_ai_director', 's_ai_director')
  globalThis.fetch = async (url, options = {}) => {
    const method = (options.method || 'GET').toUpperCase()
    const key = `${method} ${String(url)}`
    const body = options.body ? JSON.parse(options.body) : null
    calls.push({ key, body })
    return handler(key, body)
  }
  const d = useUserAiDirector({
    showToast: (message) => toasts.push(message),
    refresh: async () => {
      refreshCount += 1
    },
    createError,
    cards,
    offlineMode,
    persistOfflineSnapshot: () => {
      persistedCount += 1
    },
  })
  return {
    d,
    calls,
    toasts,
    createError,
    cards,
    offlineMode,
    refreshCount: () => refreshCount,
    persisted: () => persistedCount,
    restore: () => {
      globalThis.fetch = originalFetch
    },
  }
}

function withWindowConfirm(value, fn) {
  const original = globalThis.window
  const calls = []
  globalThis.window = {
    confirm: (message) => {
      calls.push(message)
      return typeof value === 'function' ? value(message) : value
    },
  }
  return Promise.resolve()
    .then(() => fn(calls))
    .finally(() => {
      if (original === undefined) delete globalThis.window
      else globalThis.window = original
    })
}

function withNavigator(value, fn) {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  Object.defineProperty(globalThis, 'navigator', { value, configurable: true, writable: true })
  return Promise.resolve()
    .then(fn)
    .finally(() => {
      if (descriptor) Object.defineProperty(globalThis, 'navigator', descriptor)
      else delete globalThis.navigator
    })
}

test('loadStandup and loadDailyBrief manage briefs, keep old brief on failure and persist offline snapshot', async () => {
  let mode = 'ok'
  const h = makeHarness((key) => {
    if (key === 'GET /api/ai/standup?generate=true' || key === 'GET /api/ai/standup') {
      if (mode === 'fail') throw new Error('offline')
      return jsonResponse({ brief: { headline: '今日简报' }, active_count: 2 })
    }
    throw new Error(`unexpected request ${key}`)
  })
  try {
    await h.d.loadDailyBrief()
    assert.deepEqual(h.d.standup.value, { brief: { headline: '今日简报' }, active_count: 2 })
    assert.equal(h.d.dailyBrief.value.headline, '今日简报')
    assert.equal(h.d.standupError.value, '')
    assert.equal(h.persisted(), 1)
    assert.equal(h.calls.at(-1).key, 'GET /api/ai/standup?generate=true')

    h.offlineMode.value = true
    await h.d.loadDailyBrief()
    assert.equal(h.persisted(), 1)

    mode = 'fail'
    await h.d.loadStandup({ generate: false })
    assert.equal(h.d.dailyBrief.value.headline, '今日简报')
    assert.equal(h.d.standupError.value, '')
  } finally {
    h.restore()
  }
})

test('generateDailyBrief handles success, empty result, busy guard and API errors', async () => {
  let postResult = { brief: { headline: '新简报' } }
  const h = makeHarness((key) => {
    if (key === 'POST /api/ai/daily-brief/generate') {
      return typeof postResult === 'object' && postResult.status
        ? jsonResponse(postResult.body, postResult.status)
        : jsonResponse(postResult)
    }
    if (key === 'GET /api/ai/standup') return jsonResponse({ brief: { headline: '站会简报' } })
    throw new Error(`unexpected request ${key}`)
  })
  try {
    await h.d.generateDailyBrief()
    assert.equal(h.d.dailyBrief.value.headline, '站会简报')
    assert.equal(h.toasts.at(-1), '已生成今日守候简报')
    assert.equal(h.d.dailyBriefBusy.value, false)

    postResult = { message: '当前没有进行中的委托' }
    await h.d.generateDailyBrief()
    assert.equal(h.toasts.at(-1), '当前没有进行中的委托')

    postResult = { status: 500, body: { detail: '生成守候简报失败' } }
    await h.d.generateDailyBrief()
    assert.equal(h.toasts.at(-1), '生成守候简报失败')
    assert.equal(h.d.dailyBriefBusy.value, false)

    const callsBefore = h.calls.length
    h.d.dailyBriefBusy.value = true
    await h.d.generateDailyBrief()
    assert.equal(h.calls.length, callsBefore)
    h.d.dailyBriefBusy.value = false
  } finally {
    h.restore()
  }
})

test('loadPendingAdvice fetches pending card advice once and retries failed cards', async () => {
  let failCard2 = true
  const h = makeHarness((key) => {
    if (key === 'GET /api/orders/10/purchase-advice?card_id=1') {
      return jsonResponse({ advice: { title: '建议购买' } })
    }
    if (key === 'GET /api/orders/11/purchase-advice?card_id=2') {
      if (failCard2) return jsonResponse({ detail: 'advice unavailable' }, 503)
      return jsonResponse({ advice: { title: '再等等' } })
    }
    throw new Error(`unexpected request ${key}`)
  })
  try {
    h.cards.value = [
      { id: 1, order_id: 10, status: 'pending' },
      { id: 2, order_id: 11, status: 'pending' },
      { id: 3, order_id: 12, status: 'confirmed' },
    ]
    await h.d.loadPendingAdvice()
    assert.deepEqual(h.d.adviceByCard.value['1'], { title: '建议购买' })
    assert.equal(h.d.adviceByCard.value['2'], undefined)
    assert.equal(h.d.adviceByCard.value['3'], undefined)
    assert.equal(h.d.adviceRequested.has('1'), true)
    assert.equal(h.d.adviceRequested.has('2'), false)
    assert.equal(h.d.adviceLoading.value, null)

    failCard2 = false
    const before = h.calls.length
    await h.d.loadPendingAdvice()
    const newCalls = h.calls.slice(before).map((c) => c.key)
    assert.deepEqual(newCalls, ['GET /api/orders/11/purchase-advice?card_id=2'])
    assert.deepEqual(h.d.adviceByCard.value['2'], { title: '再等等' })
    assert.equal(h.d.adviceLoading.value, null)
  } finally {
    h.restore()
  }
})

test('submitStandupReply trims input, reloads standup and reports errors', async () => {
  let failReply = false
  const h = makeHarness((key, body) => {
    if (key === 'POST /api/ai/standup/reply') {
      if (failReply) return jsonResponse({ detail: '站会服务不可用' }, 500)
      assert.deepEqual(body, { text: '把预算改成 900' })
      return jsonResponse({ result: { reply: '已生成待确认方案' } })
    }
    if (key === 'GET /api/ai/standup') return jsonResponse({ brief: { headline: '最新站会' } })
    throw new Error(`unexpected request ${key}`)
  })
  try {
    await h.d.submitStandupReply('   ')
    assert.equal(h.calls.length, 0)
    assert.equal(h.d.standupReplyBusy.value, false)

    await h.d.submitStandupReply('  把预算改成 900  ')
    assert.deepEqual(h.d.standupReplyResult.value, { reply: '已生成待确认方案' })
    assert.equal(h.d.standup.value.brief.headline, '最新站会')
    assert.equal(h.d.standupReplyBusy.value, false)
    assert.equal(h.d.standupError.value, '')

    failReply = true
    await h.d.submitStandupReply('为什么还没蹲到')
    assert.equal(h.d.standupError.value, '站会服务不可用')
    assert.equal(h.d.standupReplyBusy.value, false)
  } finally {
    h.restore()
  }
})

test('agent proposal confirm and reject reload standup and refresh orders', async () => {
  let failConfirm = false
  const h = makeHarness((key) => {
    if (key === 'POST /api/agent/sessions/s1/proposals/p1/confirm') {
      if (failConfirm) return jsonResponse({ detail: '确认方案失败' }, 500)
      return jsonResponse({ summary: '已新建委托' })
    }
    if (key === 'POST /api/agent/sessions/s1/proposals/p2/reject') {
      return jsonResponse({ summary: '已忽略该方案' })
    }
    if (key === 'POST /api/agent/sessions/s1/proposals/p3/reject') {
      return jsonResponse({ detail: '忽略方案失败' }, 500)
    }
    if (key === 'GET /api/ai/standup') return jsonResponse({ brief: { headline: '站会' } })
    throw new Error(`unexpected request ${key}`)
  })
  try {
    await h.d.confirmAgentProposal({ sessionId: 's1', proposalId: 'p1' })
    assert.equal(h.toasts.at(-1), '已新建委托')
    assert.equal(h.refreshCount(), 1)
    assert.equal(h.d.standup.value.brief.headline, '站会')

    failConfirm = true
    await h.d.confirmAgentProposal({ sessionId: 's1', proposalId: 'p1' })
    assert.equal(h.toasts.at(-1), '确认方案失败')

    await h.d.rejectAgentProposal({ sessionId: 's1', proposalId: 'p2' })
    assert.equal(h.toasts.at(-1), '已忽略该方案')
    await h.d.rejectAgentProposal({ sessionId: 's1', proposalId: 'p3' })
    assert.equal(h.toasts.at(-1), '忽略方案失败')
  } finally {
    h.restore()
  }
})

test('strategy planner loads plan, guards confirm/busy, applies options and handles proposals', async () => {
  let failPlan = false
  let failApply = false
  let failAccept = false
  let failReject = false
  const h = makeHarness((key, body) => {
    if (key.startsWith('GET /api/orders/') && key.endsWith('/strategy-plan')) {
      if (failPlan) return jsonResponse({ detail: 'AI 策略加载失败' }, 500)
      return jsonResponse({ plan: { summary: '放宽预算' } })
    }
    if (key === 'POST /api/orders/5/strategy/plan/apply') {
      assert.deepEqual(body, { option_id: 'opt1' })
      if (failApply) return jsonResponse({ detail: '应用策略放宽失败' }, 500)
      return jsonResponse({ changes: { budget_max: 1000 } })
    }
    if (key === 'POST /api/orders/5/strategy/proposals/p9/accept') {
      if (failAccept) return jsonResponse({ detail: '采纳策略建议失败' }, 500)
      return jsonResponse({ changes: { a: 1, b: 2 } })
    }
    if (key === 'POST /api/orders/5/strategy/proposals/p9/reject') {
      if (failReject) return jsonResponse({ detail: '忽略策略建议失败' }, 500)
      return jsonResponse({ ok: true })
    }
    if (key === 'GET /api/ai/standup') return jsonResponse({ brief: { headline: '站会' } })
    throw new Error(`unexpected request ${key}`)
  })
  try {
    await h.d.loadStrategyPlan()
    assert.equal(h.calls.length, 0)

    await h.d.openStrategy({ id: 5 })
    assert.equal(h.d.strategyOrder.value.id, 5)
    assert.deepEqual(h.d.strategyPlan.value, { summary: '放宽预算' })
    assert.equal(h.d.strategyLoading.value, false)
    assert.equal(h.d.strategyError.value, '')

    failPlan = true
    await h.d.loadStrategyPlan()
    assert.equal(h.d.strategyError.value, 'AI 策略加载失败')
    assert.equal(h.d.strategyLoading.value, false)
    failPlan = false

    const callsBefore = h.calls.length
    await h.d.applyStrategyOption(null)
    h.d.strategyBusyId.value = 'option:busy'
    await h.d.applyStrategyOption({ id: 'opt1', title: '放宽预算' })
    assert.equal(h.calls.length, callsBefore)
    h.d.strategyBusyId.value = ''

    await withWindowConfirm(false, async () => {
      await h.d.applyStrategyOption({ id: 'opt1', title: '放宽预算' })
    })
    assert.equal(h.calls.length, callsBefore)

    await withWindowConfirm(true, async (confirmCalls) => {
      await h.d.applyStrategyOption({ id: 'opt1', title: '放宽预算' })
      assert.match(confirmCalls.at(-1), /确定采纳「放宽预算」并更新委托条件吗？/)
    })
    assert.equal(h.refreshCount(), 1)
    assert.match(h.toasts.at(-1), /已按策略放宽改单（1 项变更）/)
    assert.equal(h.d.strategyBusyId.value, '')

    await withWindowConfirm(true, async () => {
      failApply = true
      await h.d.applyStrategyOption({ id: 'opt1', title: '放宽预算' })
      assert.equal(h.d.strategyError.value, '应用策略放宽失败')
      assert.equal(h.d.strategyBusyId.value, '')
      failApply = false
    })

    h.createError.value = '旧错误'
    await h.d.acceptStrategyProposalFlow(5, 'p9')
    assert.equal(h.createError.value, '')
    assert.match(h.toasts.at(-1), /已按建议改单（2 项变更）/)
    assert.equal(h.refreshCount(), 2)

    await h.d.rejectStrategyProposalFlow(5, 'p9')
    assert.equal(h.toasts.at(-1), '已忽略该策略建议，委托条件未改动')

    failAccept = true
    await withWindowConfirm(true, async () => {
      h.createError.value = '旧错误'
      h.d.strategyOrder.value = { id: 5 }
      await h.d.acceptProposalFromSheet({ id: 'p9' })
      assert.equal(h.d.strategyBusyId.value, '')
    })
    assert.equal(h.createError.value, '')
    assert.equal(h.toasts.at(-1), '采纳策略建议失败')
    failAccept = false

    failReject = true
    await h.d.rejectProposalFromSheet({ id: 'p9' })
    assert.equal(h.d.strategyBusyId.value, '')
    assert.equal(h.toasts.at(-1), '忽略策略建议失败')
    failReject = false

    await h.d.acceptProposalFromSheet(null)
    await h.d.rejectProposalFromSheet(null)
    await h.d.acceptStrategyFromStandup(null)
    await h.d.rejectStrategyFromStandup(null)
    await h.d.acceptStrategyFromStandup({ order_id: 5, id: 'p9' })
    await h.d.rejectStrategyFromStandup({ order_id: 5, id: 'p9' })
  } finally {
    h.restore()
  }
})

test('toggleAutonomy confirms before switching assist and advise', async () => {
  let fail = false
  const h = makeHarness((key, body) => {
    if (key === 'PATCH /api/orders/7/autonomy') {
      if (fail) return jsonResponse({ detail: '调整 AI 授权失败' }, 500)
      return jsonResponse({ order: { id: 7, ai_autonomy: body.ai_autonomy } })
    }
    throw new Error(`unexpected request ${key}`)
  })
  try {
    await h.d.toggleAutonomy(null)
    assert.equal(h.calls.length, 0)

    await withWindowConfirm(false, async () => {
      await h.d.toggleAutonomy({ id: 7, ai_autonomy: 'assist' })
    })
    assert.equal(h.calls.length, 0)

    await withWindowConfirm(true, async () => {
      await h.d.toggleAutonomy({ id: 7, ai_autonomy: 'assist' })
    })
    assert.deepEqual(h.calls.at(-1), {
      key: 'PATCH /api/orders/7/autonomy',
      body: { ai_autonomy: 'advise' },
    })
    assert.equal(h.toasts.at(-1), '已关闭 AI 助手代办，仅提醒与建议')
    assert.equal(h.refreshCount(), 1)

    await withWindowConfirm(true, async (confirmCalls) => {
      await h.d.toggleAutonomy({ id: 7, ai_autonomy: 'advise' })
      assert.match(confirmCalls.at(-1), /开启「助手代办」后/)
    })
    assert.deepEqual(h.calls.at(-1).body, { ai_autonomy: 'assist' })
    assert.equal(h.toasts.at(-1), '已开启 AI 助手代办（可逆小事，可撤销）')
    assert.equal(h.refreshCount(), 2)

    fail = true
    await withWindowConfirm(true, async () => {
      await h.d.toggleAutonomy({ id: 7, ai_autonomy: 'assist' })
    })
    assert.equal(h.toasts.at(-1), '调整 AI 授权失败')
  } finally {
    h.restore()
  }
})

test('AI hub loads recap/actions/logs and handles observations and action undo', async () => {
  let failHub = false
  let failObs = false
  let failUndo = false
  const h = makeHarness((key) => {
    if (key === 'GET /api/me/wait-recap/weekly') {
      if (failHub) return jsonResponse({ detail: 'AI 值守室加载失败' }, 500)
      return jsonResponse({ summary: { saved_total: 120 } })
    }
    if (key === 'GET /api/ai/actions?limit=30') {
      return jsonResponse({ actions: [{ id: 9, title: '摘要' }] })
    }
    if (key === 'GET /api/ai/watch/logs?limit=40') {
      return jsonResponse({ logs: [{ id: 1, action: 'silent' }] })
    }
    if (key === 'POST /api/me/preferences/observations/obs-1/accept') {
      if (failObs) return jsonResponse({ detail: '采纳偏好失败' }, 500)
      return jsonResponse({ ok: true })
    }
    if (key === 'POST /api/me/preferences/observations/obs-2/dismiss') {
      if (failObs) return jsonResponse({ detail: '忽略偏好失败' }, 500)
      return jsonResponse({ ok: true })
    }
    if (key === 'POST /api/ai/actions/9/undo') {
      if (failUndo) return jsonResponse({ detail: '撤销失败' }, 500)
      return jsonResponse({ removed_items: 2 })
    }
    if (key === 'GET /api/ai/standup') return jsonResponse({ brief: { headline: '站会' } })
    throw new Error(`unexpected request ${key}`)
  })
  try {
    await h.d.openAIHub()
    assert.equal(h.d.aiHubOpen.value, true)
    assert.equal(h.d.weeklyReview.value.summary.saved_total, 120)
    assert.deepEqual(h.d.aiActionsList.value, [{ id: 9, title: '摘要' }])
    assert.deepEqual(h.d.aiLogs.value, [{ id: 1, action: 'silent' }])
    assert.equal(h.d.aiHubLoading.value, false)
    assert.equal(h.d.aiHubError.value, '')

    failHub = true
    await h.d.loadAIHub()
    assert.equal(h.d.aiHubError.value, 'AI 值守室加载失败')
    assert.equal(h.d.aiHubLoading.value, false)
    failHub = false

    await h.d.acceptObservation(null)
    await h.d.dismissObservation(null)
    h.d.aiHubBusyId.value = 'busy'
    const before = h.calls.length
    await h.d.acceptObservation({ id: 'obs-1' })
    await h.d.dismissObservation({ id: 'obs-2' })
    await h.d.undoAiAction({ id: 9, title: '摘要' })
    assert.equal(h.calls.length, before)
    h.d.aiHubBusyId.value = ''

    await h.d.acceptObservation({ id: 'obs-1' })
    assert.equal(h.toasts.at(-1), '已采纳为默认偏好（可在 AI 记忆中修改或清空）')
    assert.equal(h.d.aiHubBusyId.value, '')

    await h.d.dismissObservation({ id: 'obs-2' })
    assert.equal(h.toasts.at(-1), '已忽略这条偏好线索')

    await h.d.undoAiAction({ id: 9, title: '摘要' })
    assert.equal(h.toasts.at(-1), '已撤销「摘要」，并移除 2 条清单项')
    assert.equal(h.refreshCount(), 1)
    assert.equal(h.d.aiHubBusyId.value, '')

    await h.d.undoAiAction({ id: 9, title: '无移除摘要' })
    assert.equal(h.d.aiHubBusyId.value, '')

    failObs = true
    failUndo = true
    await h.d.acceptObservation({ id: 'obs-1' })
    assert.equal(h.toasts.at(-1), '采纳偏好失败')
    assert.equal(h.d.aiHubBusyId.value, '')
    await h.d.dismissObservation({ id: 'obs-2' })
    assert.equal(h.toasts.at(-1), '忽略偏好失败')
    await h.d.undoAiAction({ id: 9, title: '摘要' })
    assert.equal(h.toasts.at(-1), '撤销失败')
    assert.equal(h.d.aiHubBusyId.value, '')
  } finally {
    h.restore()
  }
})

test('copyDraft copies via clipboard and degrades when clipboard is missing or throws', async () => {
  const h = makeHarness(() => {
    throw new Error('no fetch expected')
  })
  try {
    const written = []
    await withNavigator(
      { clipboard: { writeText: (text) => written.push(text) } },
      async () => {
        h.d.copyDraft('搭子你好')
        assert.deepEqual(written, ['搭子你好'])
        assert.equal(h.toasts.at(-1), '已复制搭子消息草稿（AI 不会自动发送）')
        h.d.copyDraft('')
        assert.deepEqual(written, ['搭子你好', ''])
      }
    )
    await withNavigator({}, async () => {
      h.d.copyDraft('没有剪贴板')
      assert.equal(h.toasts.at(-1), '当前环境不支持自动复制，请手动选择文本复制')
    })
    await withNavigator(
      {
        clipboard: {
          writeText: () => {
            throw new Error('denied')
          },
        },
      },
      async () => {
        h.d.copyDraft('会失败')
        assert.equal(h.toasts.at(-1), '复制失败，请手动选择文本复制')
      }
    )
  } finally {
    h.restore()
  }
})
