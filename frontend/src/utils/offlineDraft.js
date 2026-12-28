// 端侧离线草稿生成（零网络）：本地意图模型不可用/服务端断网时，用浏览器内规则抽取
// 航线/日期/预算/张数/时段/舱等/直飞，回填表单草案，最终仍需用户核对确认。
// 不是端侧大模型；与 localIntent 的 5 类逻辑回归模型互补，保证 PWA 离线可用。

import { predictIntent } from './localIntent.js'

function pad2(value) {
  return String(value).padStart(2, '0')
}

function toIsoDate(date) {
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`
}

function addDays(base, days) {
  const next = new Date(base.getFullYear(), base.getMonth(), base.getDate())
  next.setDate(next.getDate() + days)
  return next
}

function nextWeekday(base, target) {
  const delta = (target - base.getDay() + 7) % 7
  return addDays(base, delta)
}

function parseChineseNumber(raw) {
  const text = String(raw || '').trim()
  if (/^\d+$/.test(text)) return Number(text)
  const digits = { 零: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9 }
  if (text === '十') return 10
  if (text.includes('十')) {
    const [left, right] = text.split('十')
    return (left ? digits[left] || 0 : 1) * 10 + (right ? digits[right] || 0 : 0)
  }
  return digits[text] ?? null
}

export function parseOfflineDate(text, base = new Date()) {
  const today = new Date(base.getFullYear(), base.getMonth(), base.getDate())
  if (/大后天/.test(text)) return toIsoDate(addDays(today, 3))
  if (/后天/.test(text)) return toIsoDate(addDays(today, 2))
  if (/明天|明日/.test(text)) return toIsoDate(addDays(today, 1))
  if (/今天|今日/.test(text)) return toIsoDate(today)
  const weekdayMatch = /(?:周|星期|礼拜)([一二三四五六日天])/.exec(text)
  if (weekdayMatch) {
    const map = { 一: 1, 二: 2, 三: 3, 四: 4, 五: 5, 六: 6, 日: 0, 天: 0 }
    return toIsoDate(nextWeekday(today, map[weekdayMatch[1]]))
  }
  const md = /(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?/.exec(text)
  if (md) {
    const month = Number(md[1])
    const day = Number(md[2])
    if (month >= 1 && month <= 12 && day >= 1 && day <= 31) {
      let year = today.getFullYear()
      const candidate = new Date(year, month - 1, day)
      if (candidate.getTime() < today.getTime()) year += 1
      const safe = new Date(year, month - 1, day)
      if (safe.getMonth() === month - 1 && safe.getDate() === day) return toIsoDate(safe)
    }
  }
  return ''
}

export function buildOfflineDraft(text, { baseDate = new Date() } = {}) {
  const raw = String(text || '').trim()
  if (!raw) return null
  const intent = predictIntent(raw)
  const conditions = {}
  const routeSource = raw.replace(
    /帮我|蹲|盯|买|订|查|今天|明日|明天|大后天|后天|周[一二三四五六日天]|星期[一二三四五六日天]|\d+\s*月\s*\d+\s*[日号]?/g,
    ' '
  )
  const routeMatch = /([\u4e00-\u9fa5]{2,8}?)(?:飞往|飞到|飞|到|去|至|→|-)([\u4e00-\u9fa5]{2,8})/.exec(
    routeSource
  )
  if (routeMatch) {
    const origin = routeMatch[1].replace(/^(?:帮我|蹲|盯|买|订|查)+/, '').trim()
    const destination = routeMatch[2].replace(/(?:的|机票|航班|特价|便宜).*$/, '').trim()
    if (origin && destination) {
      conditions.route = `${origin}-${destination}`
      conditions.origin_city = origin
      conditions.destination_city = destination
    }
  }
  const date = parseOfflineDate(raw, baseDate)
  if (date) conditions.date = date
  const budgetMatch = /(?:预算|最多|不超过|控制在)\s*(\d+)\s*元?/.exec(raw) || /(\d+)\s*元/.exec(raw)
  const quantityMatch = /(\d+|[零一二两三四五六七八九十]+)\s*张/.exec(raw)
  const quantity = quantityMatch ? parseChineseNumber(quantityMatch[1]) : 1
  if (/早班|早上|上午/.test(raw)) conditions.time_pref = '早'
  else if (/中午|下午/.test(raw)) conditions.time_pref = '午'
  else if (/晚班|晚上|傍晚|夜班/.test(raw)) conditions.time_pref = '晚'
  else if (/红眼|凌晨/.test(raw)) conditions.time_pref = '红眼'
  if (/直飞|直达|不经停|不中转/.test(raw)) conditions.direct_only = 'true'
  if (/商务舱|公务舱/.test(raw)) conditions.cabin = 'business'
  else if (/头等舱/.test(raw)) conditions.cabin = 'first'
  else if (/经济舱/.test(raw)) conditions.cabin = 'economy'
  if (/往返|双程/.test(raw)) conditions.round_trip = '1'
  if (/可退|能退/.test(raw)) conditions.refundable = 'true'
  if (/可改签|能改/.test(raw)) conditions.changeable = 'true'

  const missing_fields = []
  if (!conditions.route) missing_fields.push('route')
  if (!conditions.date) missing_fields.push('date')
  const target = conditions.route || '待补充航线'
  const spec = {
    target,
    category: 'flight',
    conditions,
    quantity: Number.isFinite(quantity) && quantity > 0 ? quantity : 1,
    budget_max: budgetMatch ? Number(budgetMatch[1]) : null,
    alternatives: [],
    raw_text: raw,
    valid_until: null,
    follow_up_questions: missing_fields.length
      ? ['未识别到完整航线/日期，请在表单中手动补充']
      : [],
    parse_mode: 'rules',
  }
  const draft = {
    source: 'offline_local',
    provider: 'local',
    model: intent.model || 'offline-rules-v1',
    spec,
    missing_fields,
    follow_up_questions: spec.follow_up_questions,
    reply:
      missing_fields.length
        ? '端侧离线草稿：已尽量抽取信息，请补充缺失项后提交'
        : '端侧离线草稿：已根据本地规则预填，请核对后提交',
    disclaimer: '端侧离线草稿由浏览器本地规则生成，不代表云端大模型结果；不会自动提交。',
  }
  return { draft, intent }
}

export { toIsoDate }
