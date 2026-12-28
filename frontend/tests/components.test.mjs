// 核心组件 SSR 渲染测试（零新增依赖：使用 Vue 自带的 @vue/compiler-sfc 与 vue/server-renderer）。
// 覆盖：StatusBadge 状态文案、DecisionCardItem 决策卡核心信息、UserDataSheet 数据主权/Web Push/可访问性属性。
import test from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { compileScript, parse } from '@vue/compiler-sfc'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const COMPONENTS_DIR = path.resolve(__dirname, '..', 'src', 'components')
const tempDir = mkdtempSync(path.join(__dirname, '.sfc-render-'))

async function loadComponent(relativeFile) {
  const filename = path.join(COMPONENTS_DIR, relativeFile)
  const source = readFileSync(filename, 'utf8')
  const { descriptor, errors } = parse(source, { filename })
  if (errors.length) throw new Error(`SFC parse error: ${errors[0].message}`)
  const id = relativeFile.replace(/[^a-zA-Z0-9]/g, '_')
  const compiled = compileScript(descriptor, { id, inlineTemplate: true })
  // 组件编译产物在临时目录执行，需把相对导入改写为指向 src 目录的绝对 URL
  const content = compiled.content.replace(
    /(from\s+['"])(\.{1,2}\/[^'"]+)(['"])/g,
    (_match, prefix, specifier, suffix) => {
      const resolvedPath = path.resolve(COMPONENTS_DIR, specifier)
      const filePath = existsSync(resolvedPath) ? resolvedPath : `${resolvedPath}.js`
      return `${prefix}${pathToFileURL(filePath).href}${suffix}`
    },
  )
  const target = path.join(tempDir, `${id}.mjs`)
  writeFileSync(target, content, 'utf8')
  const module = await import(pathToFileURL(target).href)
  return module.default
}

async function renderComponent(relativeFile, props = {}) {
  const component = await loadComponent(relativeFile)
  return renderToString(createSSRApp(component, props))
}

test.after(() => {
  rmSync(tempDir, { recursive: true, force: true })
})

test('StatusBadge renders readable labels for key statuses', async () => {
  const watching = await renderComponent('StatusBadge.vue', { status: 'watching' })
  assert.match(watching, /盯着中/)
  assert.match(watching, /badge blue/)
  const awaiting = await renderComponent('StatusBadge.vue', { status: 'awaiting_payment' })
  assert.match(awaiting, /待付款/)
  const paid = await renderComponent('StatusBadge.vue', { status: 'payment_confirmed' })
  assert.match(paid, /已付款/)
  const unknown = await renderComponent('StatusBadge.vue', { status: 'custom_state' })
  assert.match(unknown, /custom_state/)
})

test('DecisionCardItem renders price breakdown, reasons and confirm controls', async () => {
  const html = await renderComponent('DecisionCardItem.vue', {
    card: {
      id: 1,
      title: '福州-成都：降价出现！',
      price: 780,
      quantity: 2,
      ticket_price: 600,
      airport_fee: 50,
      fuel_surcharge: 130,
      source_note: '飞猪实时价 · 21:10',
      order_target: '福州-成都',
      fare_source: 'local_rule',
      reasons: ['低于预算 ¥800', '晚班直飞'],
      status: 'pending',
      remaining_seconds: 120,
    },
  })
  assert.match(html, /福州-成都：降价出现/)
  assert.match(html, /780/)
  assert.match(html, /共 ¥1560/)
  assert.match(html, /含税估算/)
  assert.match(html, /低于预算/)
  assert.match(html, /同意购买/)
  assert.match(html, /不要了/)
})

test('ShareSheet renders AI mediator impacts and suggestions', async () => {
  const noop = () => {}
  const html = await renderComponent('ShareSheet.vue', {
    shareJoinPrefs: {},
    shareData: {
      order_id: 3,
      order_target: '福州-成都',
      viewer_role: 'owner',
      code: 'ABCD1234',
      order_status: 'watching',
      members: [
        { id: 1, display_name: '我', role: 'owner', budget_max: 800, time_pref: '晚', direct_only: true },
        { id: 2, display_name: '小王', role: 'member', budget_max: 650, time_pref: '早' },
      ],
      consensus: {
        budget_max: 650,
        time_pref: null,
        direct_only: true,
        conflicts: ['预算不同，已按最严格成员取最低值', '时段偏好不一致（早班 / 晚班）'],
        advice: '已按最严格成员生成共识',
        needs_update: true,
      },
      cards: [],
      can_apply: true,
      disclaimer: '多人共识仅作为改单建议',
    },
    shareMediation: {
      headline: '2 人里有 2 项偏好冲突，建议这样协调',
      summary: '预算 ¥650，时段需要投票。',
      source: 'cloud_llm',
      fallback_reason: null,
      member_impacts: [{ display_name: '小王', impact: '预算 ¥650 与最严格共识一致' }],
      suggestions: ['时段冲突：发起投票选定一个时段'],
      disclaimer: 'AI 协调建议仅作参考，不自动改单',
    },
    joinShareFlow: noop,
    loadShareByCode: noop,
    createShareForOrder: noop,
    applyShareConsensus: noop,
    mediateShare: noop,
    leaveShare: noop,
    saveShareMemberPrefs: noop,
    voteShareCard: noop,
    closeShareForOrder: noop,
  })
  assert.match(html, /AI 搭子协调员/)
  assert.match(html, /偏好冲突/)
  assert.match(html, /小王/)
  assert.match(html, /时段冲突/)
  assert.match(html, /云端 AI 叙述/)
})

test('ForecastSheet renders calibrated probability and AI decision explanation', async () => {
  const html = await renderComponent('ForecastSheet.vue', {
    order: { id: 1, target: '福州-成都' },
    forecast: {
      buy_score: 72,
      recommendation_label: '可考虑尽早锁定',
      disclaimer: '不构成保证',
      narrative: '当前价低于历史中位',
      current_price: 720,
      history_low: 700,
      history_median: 820,
      sample_count: 7,
      confidence: 'high',
      probability_percent: 68,
      probability_label: '偏高',
      factors: [],
      backtest: { evaluated_days: 4, mae: 12.5, brier_score: 0.21, note: '回测说明', direction_accuracy: 0.75 },
      forecast_next_days: [],
      model: 'local-linear-calibrated-v2',
    },
    explain: {
      stance_label: '可考虑锁定',
      headline: '当前更偏向可考虑锁定',
      reasons: ['当前估算价 ¥720，历史区间 ¥700–¥820'],
      risks: ['价格预测基于历史报价统计，不构成价格保证'],
      source: 'local_model',
      fallback_reason: '未配置云端模型',
    },
  })
  assert.match(html, /AI 时机预测/)
  assert.match(html, /启发式买入时机概率约 68%/)
  assert.match(html, /Brier 0.21/)
  assert.match(html, /AI 决策解释/)
  assert.match(html, /历史区间/)
  assert.match(html, /风险提示/)
  assert.match(html, /本地解释模板/)

  const cold = await renderComponent('ForecastSheet.vue', {
    order: { id: 2, target: '福州-成都' },
    forecast: {
      buy_score: 50,
      recommendation_label: '继续观察',
      sufficient_data: false,
      days_span: 1,
      sample_count: 3,
      confidence: 'low',
      current_price: 800,
      disclaimer: '不构成保证',
      narrative: '历史样本较少',
      factors: [],
      forecast_next_days: [],
      model: 'local-linear-calibrated-v2',
    },
  })
  assert.match(cold, /冷启动：已积累 1\/3 个自然日报价/)
  assert.doesNotMatch(cold, /启发式买入时机概率约/)
})

test('AgentChatSheet renders voice dialog controls and streaming-safe dialog', async () => {
  const html = await renderComponent('AgentChatSheet.vue', {})
  assert.match(html, /role="dialog"/)
  assert.match(html, /aria-label="AI 智能体"/)
  assert.match(html, /🎤 语音对话/)
  assert.match(html, /🔊 语音播报回复/)
  assert.match(html, /当前浏览器不支持语音识别/)
})

test('TravelIntelSheet renders live weather, airport weather, transfer and sources', async () => {
  const html = await renderComponent('TravelIntelSheet.vue', {
    order: { id: 1, target: '福州-成都' },
    intel: {
      sources: ['Open-Meteo', 'NOAA Aviation Weather', '高德地图', 'Nager.Date'],
      destination: {
        city: '成都',
        airport: { iata: 'CTU', icao: 'ZUUU', name: 'Chengdu Shuangliu International Airport' },
        local_time: { local_time: '2027-01-15 19:30' },
        weather: {
          brief: '多云 12~20°C',
          forecast: { precipitation_probability: 10, wind_speed_max: 5 },
          air_quality: { pm2_5: 12, us_aqi: 55, level: '良' },
        },
        metar: { raw: 'METAR ZUUU 150600Z 9999 FEW030 18/10 Q1020' },
        taf: { raw: 'TAF ZUUU 150305Z 1506/1606 02004MPS 6000 BKN020' },
      },
      ground_transfer: {
        city: '成都',
        airport: { iata: 'CTU' },
        route: { distance_km: 45, duration_minutes: 60, source_label: '高德地图' },
      },
      holiday: { date: '2027-01-01', local_name: '元旦', source_label: 'Nager.Date' },
      fx: { base: 'USD', quote: 'CNY', rate: 6.7, amount: 10, converted: 67, source_label: 'Frankfurter（ECB）' },
      flight_status: { count: 1, states: [{ callsign: 'MF8101' }] },
      disclaimer: '外部公开信息仅作行程辅助，请以官方最新发布为准',
    },
  })
  assert.match(html, /实时出行情报/)
  assert.match(html, /role="dialog"/)
  assert.match(html, /aria-label="实时出行情报"/)
  assert.match(html, /Open-Meteo/)
  assert.match(html, /多云 12~20°C/)
  assert.match(html, /PM2\.5 12/)
  assert.match(html, /METAR ZUUU/)
  assert.match(html, /TAF ZUUU/)
  assert.match(html, /45 km/)
  assert.match(html, /元旦/)
  assert.match(html, /1 USD ≈ 6\.7 CNY/)
  assert.match(html, /MF8101/)
  assert.match(html, /官方最新发布为准/)
  const empty = await renderComponent('TravelIntelSheet.vue', {
    order: { id: 1, target: '福州-成都' },
    intel: null,
  })
  assert.match(empty, /暂无实时情报/)
})

test('DailyBriefCard renders brief summary, suggestions and source label', async () => {
  const html = await renderComponent('DailyBriefCard.vue', {
    brief: {
      headline: '今日守候简报 · 1 个进行中的委托',
      summary: '你当前有 1 个进行中的委托（福州-成都）。',
      generated_at_local: '2026-12-23 08:00',
      source: 'cloud_llm',
      orders: [
        { order_id: 7, target: '福州-成都', status_label: '蹲守中', suggestion: '继续观察价格趋势' },
      ],
      suggestions: ['保持当前条件继续蹲守'],
      disclaimer: 'AI 不代付',
    },
  })
  assert.match(html, /AI 守候简报/)
  assert.match(html, /今日守候简报 · 1 个进行中的委托/)
  assert.match(html, /#7 福州-成都/)
  assert.match(html, /云端 AI 叙述/)
  assert.match(html, /保持当前条件继续蹲守/)
  const empty = await renderComponent('DailyBriefCard.vue', { brief: null })
  assert.match(empty, /生成简报/)
})

test('UserDataSheet renders accessible dialog, Web Push block, recovery rotation and AI policy', async () => {
  const html = await renderComponent('UserDataSheet.vue', {
    aiPolicy: { cloud_ai_enabled: true },
    pushStatus: {
      enabled: true,
      public_key: 'test-key',
      subscriptions: [{ id: 1, endpoint: 'https://push.example.com/sub/1' }],
    },
  })
  assert.match(html, /role="dialog"/)
  assert.match(html, /aria-modal="true"/)
  assert.match(html, /aria-label="我的数据"/)
  assert.match(html, /aria-label="关闭"/)
  assert.match(html, /系统通知（Web Push/)
  assert.match(html, /当前已订阅 1 台设备/)
  assert.match(html, /开启本机系统通知/)
  assert.match(html, /关闭本机通知/)
  assert.match(html, /重新生成恢复码/)
  assert.match(html, /仅本地 AI/)
  assert.match(html, /通知通道自检/)
  assert.match(html, /发送测试通知（逐通道返回结果）/)
  assert.match(html, /删除我的全部数据/)
})

test('UserDataSheet shows per-channel self-check results, latest delivery status and degraded fallback', async () => {
  const html = await renderComponent('UserDataSheet.vue', {
    notifyStatus: {
      channels: [
        {
          channel: 'web_push',
          label: 'Web Push 系统通知',
          last_event: { ok: false, error: '当前身份未订阅 Web Push 设备', created_at_local: '12-23 18:00' },
        },
        { channel: 'wecom', label: '企业微信群机器人', last_event: null },
      ],
      external_count: 2,
      fallback: { state: 'all_failed', degraded: true, advice: '最近一次外部通道全部失败，已回退站内实时提醒' },
    },
    notifyTestResults: {
      results: [
        { channel: 'web_push', label: 'Web Push 系统通知', ok: false, error: '当前身份未订阅 Web Push 设备' },
        { channel: 'wecom', label: '企业微信群机器人', ok: true, error: null },
      ],
      channel_count: 2,
      any_ok: true,
    },
  })
  assert.match(html, /企业微信群机器人/)
  assert.match(html, /当前身份未订阅 Web Push 设备/)
  assert.match(html, /notify-selfcheck-results/)
  assert.match(html, /notify-latest-events/)
  assert.match(html, /最近失败/)
  assert.match(html, /暂无投递记录/)
  assert.match(html, /已回退站内实时提醒/)
  assert.match(html, /notify-fallback/)
})

test('UserDataSheet renders read-only webcal subscription controls and link', async () => {
  const html = await renderComponent('UserDataSheet.vue', {
    calendarStatus: { active: true, label: '我的望航行程', last_used_at: '2026-12-23T02:00:00' },
    calendarUrl: 'webcal://example.test/api/calendar/secret-token.ics',
  })
  assert.match(html, /系统日历订阅（只读 webcal）/)
  assert.match(html, /calendar-subscribe-block/)
  assert.match(html, /重新生成订阅链接/)
  assert.match(html, /撤销订阅/)
  assert.match(html, /webcal:\/\/example\.test\/api\/calendar\/secret-token\.ics/)
  assert.match(html, /aria-label="日历订阅链接"/)
  assert.match(html, /复制链接/)
})

test('UserDataSheet renders wait recap summary and per-order rows', async () => {
  const html = await renderComponent('UserDataSheet.vue', {
    waitRecap: {
      summary: {
        orders_total: 2,
        wait_hours_total: 17,
        polls_total: 4,
        paid_orders: 1,
        confirm_rate: 0.5,
        saved_total: 440,
        overpaid_total: 50,
        net_saved_total: 390,
      },
      orders: [
        {
          order_id: 7,
          target: '福州-成都机票',
          status: 'executed',
          wait_hours: 10,
          polls: 2,
          cards: { total: 3, confirmed: 1, rejected: 1, expired: 1 },
          paid_total: 1560,
          paid_quantity: 2,
          reference_price: 1000,
          saved_amount: 440,
          activated_at_local: '2026-12-20 10:00',
        },
      ],
      disclaimer: '节省金额为估算，以飞猪官方订单页为准',
    },
  })
  assert.match(html, /等待成绩单/)
  assert.match(html, /wait-recap-block/)
  assert.match(html, /wait-recap-summary/)
  assert.match(html, /17 小时/)
  assert.match(html, /50%/)
  assert.match(html, /福州-成都机票/)
  assert.match(html, /省 ¥440/)
  assert.match(html, /已订好/)
  assert.match(html, /净节省 ¥390/)
  assert.match(html, /节省金额为估算/)
})

test('DiagnosticsSheet renders funnel summary, rejected reasons and poll timeline', async () => {
  const html = await renderComponent('DiagnosticsSheet.vue', {
    order: { id: 1, target: '福州-成都' },
    report: {
      window: 2,
      summary: '本轮看到 2 个报价，均未通过偏好筛选：非直飞 1 个、免费行李额不足 1 个。',
      rejected_totals: [
        { reason: 'not_direct', label: '非直飞', count: 1 },
        { reason: 'baggage_insufficient', label: '免费行李额不足', count: 1 },
      ],
      latest: {
        total_quotes: 2,
        eligible: 0,
        in_budget: 0,
        created_at_local: '12-23 10:00',
      },
      polls: [
        {
          id: 1,
          outcome_label: '有报价，但全部不符合偏好条件',
          created_at_local: '12-23 10:00',
          summary: '本轮看到 2 个报价，均未通过偏好筛选：非直飞 1 个、免费行李额不足 1 个。',
          rejected_labels: [
            { reason: 'not_direct', label: '非直飞', count: 1 },
            { reason: 'baggage_insufficient', label: '免费行李额不足', count: 1 },
          ],
        },
      ],
    },
  })
  assert.match(html, /role="dialog"/)
  assert.match(html, /aria-label="未命中诊断"/)
  assert.match(html, /非直飞/)
  assert.match(html, /免费行李额不足/)
  assert.match(html, /本轮报价/)
  assert.match(html, /12-23 10:00/)
})

test('NewOrderSheet renders the create-order dialog when mounted', async () => {
  const noop = () => {}
  const baseProps = {
    form: {
      tripType: 'oneway',
      origin: '福州',
      destination: '成都',
      dateMode: 'single',
      date: '2026-12-24',
      dateStart: '2026-12-23',
      dateEnd: '2026-12-29',
      backDate: '2026-12-27',
      roundtripWindow: false,
      backDateStart: '2026-12-27',
      backDateEnd: '2026-12-29',
      legs: [{ origin: '', destination: '', date: '2026-12-24', budget: '', quantity: '' }],
      budget: '800',
      quantity: 1,
      adults: 1,
      children: 0,
      infants: 0,
      timePref: '',
      directOnly: false,
      cabin: '',
      airline: '',
      flightNo: '',
      fareTier: '',
      arriveBefore: '',
      maxDurationHours: '',
      minBaggageKg: '',
      refundable: false,
      changeable: false,
      quietStart: '',
      quietEnd: '',
      notifyExternal: true,
      priorityHigh: false,
      validUntil: '2026-12-29',
    },
    createPassengerMix: { adults: 1, children: 0, infants: 0, seats: 1, active: false },
    closeSheet: noop,
    submitOrder: noop,
    swapRoute: noop,
    onAiDraftImageChange: noop,
    clearAiDraftImage: noop,
    runAiDraft: noop,
    applyPreferenceDefaultsToForm: noop,
    addCreateLeg: noop,
    removeCreateLeg: noop,
    setQuickBudget: noop,
    toggleVoiceDraft: noop,
    aiDraftText: '帮我蹲明天福州飞成都的机票',
  }
  const html = await renderComponent('NewOrderSheet.vue', baseProps)
  assert.match(html, /role="dialog"/)
  assert.match(html, /aria-modal="true"/)
  assert.match(html, /新建蹲守/)
  assert.match(html, /就按这些条件，开始盯/)
  assert.match(html, /端侧模型离线预判/)
  assert.match(html, /ww-local-intent-v1/)
  // 录音中按钮必须可点击停止（此前被 disabled 导致卡在"停止录音…"）
  const listeningHtml = await renderComponent('NewOrderSheet.vue', {
    ...baseProps,
    voiceSupported: true,
    voiceListening: true,
  })
  const voiceBtn = listeningHtml.match(/<button[^>]*data-testid="voice-draft-btn"[^>]*>[\s\S]*?<\/button>/)
  assert.ok(voiceBtn, 'voice button should render')
  assert.match(voiceBtn[0], /停止录音…/)
  assert.doesNotMatch(voiceBtn[0], /\bdisabled\b/)
})

test('UserManualSheet documents the user-facing Feishu bot binding tutorial', async () => {
  const html = await renderComponent('UserManualSheet.vue')
  assert.match(html, /如何绑定飞书机器人/)
  assert.match(html, /绑定步骤/)
  assert.match(html, /生成飞书绑定码/)
  assert.match(html, /绑定 你的绑定码/)
  assert.match(html, /联系管理员/)
  assert.match(html, /解绑/)
  assert.doesNotMatch(html, /\.env|FEISHU_|api\/bots|backend\//)
})
