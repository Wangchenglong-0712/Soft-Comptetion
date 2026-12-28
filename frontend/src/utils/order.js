// 订单展示与文案工具：纯函数，供用户端/管理员端与 Node 单元测试共用。

export const CATEGORY_LABEL = {
  flight: '机票',
  ticket: '票务',
  restaurant: '餐厅',
  other: '其他',
}

export const ORDER_STATUS_LABEL = {
  draft: '待确认',
  watching: '盯着中',
  triggered: '等你确认',
  executing: '处理中',
  awaiting_payment: '待付款',
  executed: '已订好',
  expired: '已到期',
  cancelled: '已取消',
}

export const TIME_LABEL = { 早: '早班', 午: '中午', 晚: '晚班', 红眼: '凌晨/红眼' }
export const CABIN_LABEL = { economy: '经济舱', business: '商务舱', first: '头等舱' }

export const CONDITION_ORDER = [
  'route', 'round_trip', 'date', 'date_start', 'date_end',
  'back_route', 'back_date', 'back_date_start', 'back_date_end',
  'time_pref', 'direct_only', 'cabin',
  'airline', 'flight_no', 'arrive_before', 'max_duration_hours',
  'min_checked_baggage_kg', 'refundable', 'changeable', 'fare_tier',
  'adults', 'children', 'infants', 'budget_scope', 'priority', 'route_region',
  'quiet_start', 'quiet_end', 'notify_external', 'live_only', 'legs',
]

export const CONDITION_LABEL = {
  route: '航线',
  round_trip: '往返',
  date: '出发日期',
  date_start: '日期窗口起',
  date_end: '日期窗口止',
  back_route: '回程航线',
  back_date: '回程日期',
  back_date_start: '回程窗口起',
  back_date_end: '回程窗口止',
  legs: '多程行程',
  time_pref: '时段偏好',
  direct_only: '只看直飞',
  cabin: '舱等',
  airline: '航司',
  flight_no: '航班号',
  arrive_before: '最晚到达',
  max_duration_hours: '最长总时长',
  min_checked_baggage_kg: '免费托运行李额',
  refundable: '可退票',
  changeable: '可改签',
  fare_tier: '票价档位',
  adults: '成人',
  children: '儿童',
  infants: '婴儿',
  budget_scope: '预算口径',
  priority: '优先级',
  route_region: '航线区域',
  quiet_start: '免打扰开始(点)',
  quiet_end: '免打扰结束(点)',
  notify_external: '允许站外提醒',
  live_only: '仅真实数据',
}

export function formatDate(dateStr, fallback = '') {
  if (!dateStr) return fallback
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(dateStr))
  return m ? `${Number(m[2])}月${Number(m[3])}日` : String(dateStr)
}

export function formatConditionValue(key, raw) {
  if (raw === null || raw === undefined || raw === '') return '—'
  const value = String(raw)
  if (key === 'time_pref') return TIME_LABEL[value] || value
  if (key === 'cabin') return CABIN_LABEL[value] || value
  if (key === 'direct_only') return value === 'true' ? '只看直飞' : '不限'
  if (key === 'round_trip') return value === '1' || value === 'true' ? '往返' : value
  if (key === 'live_only') return value === 'true' ? '是（真实飞猪数据）' : value
  if (key === 'date' || key === 'date_start' || key === 'date_end' || key === 'back_date' || key === 'back_date_start' || key === 'back_date_end') {
    return formatDate(value, '—')
  }
  if (key === 'flight_no') return value.replace(/,/g, '、')
  if (key === 'arrive_before') return `${value} 前到达`
  if (key === 'max_duration_hours') return `全程 ≤${value} 小时`
  if (key === 'min_checked_baggage_kg') return `免费托运 ≥${value}kg`
  if (key === 'refundable' || key === 'changeable') return value === 'true' ? '要求' : '不限'
  if (key === 'fare_tier') {
    return {
      economy_full: '经济舱全价档', economy_standard: '经济舱标准/折扣档',
      economy_discount: '经济舱特价档', business_flex: '商务舱（灵活）',
      first_flex: '头等舱（灵活）', basic: '特价基础档（不可退改）',
    }[value] || value
  }
  if (key === 'adults' || key === 'children' || key === 'infants') return `${value} 人`
  if (key === 'budget_scope') return value === 'total' ? '整单总预算' : '按张预算'
  if (key === 'priority') return value === 'high' ? '高优先级' : '普通'
  if (key === 'route_region') {
    return { domestic: '国内', hongkong_macau: '港澳', taiwan: '台湾', international: '国际' }[value] || value
  }
  if (key === 'quiet_start' || key === 'quiet_end') return `${value} 点`
  if (key === 'notify_external') return value === 'false' ? '仅站内提醒' : '允许站外提醒'
  return value
}

export function conditionRows(order) {
  const c = (order && order.conditions) || {}
  const keys = [
    ...CONDITION_ORDER.filter((k) => Object.prototype.hasOwnProperty.call(c, k)),
    ...Object.keys(c).filter((k) => !CONDITION_ORDER.includes(k)),
  ]
  return keys.map((key) => [
    CONDITION_LABEL[key] || key,
    formatConditionValue(key, typeof c[key] === 'object' ? JSON.stringify(c[key]) : c[key]),
  ])
}

export function prefParts(c) {
  const parts = []
  if (c.time_pref) parts.push(TIME_LABEL[c.time_pref] || c.time_pref)
  if (c.direct_only === 'true') parts.push('只看直飞')
  if (c.cabin) parts.push(CABIN_LABEL[c.cabin] || c.cabin)
  if (c.airline) parts.push(c.airline)
  if (c.flight_no) parts.push(String(c.flight_no).replace(/,/g, '、'))
  if (c.arrive_before) parts.push(`${c.arrive_before} 前到`)
  if (c.max_duration_hours) parts.push(`全程≤${c.max_duration_hours}小时`)
  if (c.min_checked_baggage_kg) parts.push(`托运≥${c.min_checked_baggage_kg}kg`)
  if (c.refundable === 'true') parts.push('可退票')
  if (c.changeable === 'true') parts.push('可改签')
  if (c.adults != null || c.children != null || c.infants != null) {
    const a = Number(c.adults || 1), ch = Number(c.children || 0), inf = Number(c.infants || 0)
    if (a !== 1 || ch > 0 || inf > 0) {
      parts.push(`${a}成人` + (ch ? `+${ch}儿童` : '') + (inf ? `+${inf}婴儿` : ''))
    }
  }
  return parts
}

export function orderMeta(o) {
  const c = (o && o.conditions) || {}
  const parts = []
  if (Array.isArray(c.legs) && c.legs.length >= 2) {
    for (const [idx, leg] of c.legs.entries()) {
      const dates = leg.date
        ? formatDate(leg.date, '—')
        : `${formatDate(leg.date_start, '—')}–${formatDate(leg.date_end, '—')}`
      parts.push(`第${idx + 1}程 ${leg.route || '—'} ${dates}`)
    }
  } else if (c.round_trip === '1') {
    const out = c.date ? formatDate(c.date, '—') : `${formatDate(c.date_start, '—')}–${formatDate(c.date_end, '—')}`
    const back = c.back_date ? formatDate(c.back_date, '—') : `${formatDate(c.back_date_start, '—')}–${formatDate(c.back_date_end, '—')}`
    parts.push(`去 ${out}`)
    parts.push(`回 ${back}`)
  } else if (c.date_start && c.date_end) {
    parts.push(`${formatDate(c.date_start)}–${formatDate(c.date_end)} 任一天`)
  } else if (c.date) {
    parts.push(formatDate(c.date))
  }
  parts.push(...prefParts(c))
  if (o.quantity != null) parts.push(`${o.quantity} 张`)
  if (o.budget_max != null) parts.push(`预算 ¥${o.budget_max}`)
  if (o.valid_until_local) parts.push(`至 ${o.valid_until_local}`)
  return parts.join(' · ')
}

function fmtChange(key, value) {
  if (value === null || value === undefined) return '不限'
  if (key === 'direct_only') return value === 'true' ? '只看直飞' : String(value)
  if (key === 'budget_max') return `¥${value}`
  return String(value)
}

export function formatChanges(changes) {
  const label = {
    budget_max: '预算', quantity: '数量', date: '出发日', date_start: '起始日', date_end: '结束日',
    time_pref: '时段', direct_only: '直飞', cabin: '舱等', airline: '航司', flight_no: '航班号', valid_until: '有效期',
    arrive_before: '最晚到达', max_duration_hours: '最长总时长', quiet_start: '免打扰开始',
    quiet_end: '免打扰结束', notify_external: '站外提醒',
    min_checked_baggage_kg: '免费托运行李额', refundable: '可退票', changeable: '可改签',
    back_date_start: '回程窗口起', back_date_end: '回程窗口止', legs: '多程行程',
  }
  return Object.entries(changes || {})
    .map(([k, pair]) => `${label[k] || k} ${fmtChange(k, pair[0])} → ${fmtChange(k, pair[1])}`)
    .join('；')
}

export function receiptSummary(r, mode = 'user') {
  const d = (r && r.detail) || {}
  const admin = mode === 'admin'
  switch (r.action) {
    case 'created': {
      const input = String(d.input || '')
      if (admin) {
        return input.length > 22 ? `「${input.slice(0, 22)}…」` : `「${input}」`
      }
      return `创建委托：「${input}」`
    }
    case 'activated':
      return admin ? '已开始盯守' : '已开始帮你盯'
    case 'matched':
      if (admin) return (d.reasons || []).join('；')
      return `蹲到了${(d.reasons || []).length ? '：' + d.reasons.join('；') : ''}`
    case 'confirmed':
      return admin ? '用户确认了这次提醒' : '你确认了这次提醒'
    case 'price_locked':
      return admin
        ? `已锁价 ¥${d.price} × ${d.quantity}，等用户去官方页面付款（AI 不代付）`
        : `已锁价 ¥${d.price} × ${d.quantity}，请到飞猪官方页面付款（AI 不代付）`
    case 'payment_confirmed': {
      const proofNote = formatPaymentProof(d.payment_proof)
      const suffix = `${d.order_no ? ` · 飞猪订单 ${d.order_no}` : ''}${proofNote ? ` · ${proofNote}` : ''}`
      return admin
        ? `用户已付款 · ${d.quantity} 张 · 共 ¥${d.total_price}${suffix}`
        : `已确认付款 · ${d.quantity} 张 · 共 ¥${d.total_price}${suffix}`
    }
    case 'payment_abandoned':
      return admin ? '用户没付款，回蹲守继续盯' : '这次没付款，继续帮你盯'
    case 'executed':
      if (d.mode === 'booking_link') {
        return admin
          ? `¥${d.price} × ${d.quantity} · 已锁价，等用户到官方页面付款`
          : `已锁价 ¥${d.price} × ${d.quantity}，等你到官方页面付款`
      }
      return admin
        ? `订单 ${d.order_no} · 总价 ¥${d.total_price}`
        : `官方渠道已下单：${d.order_no} · 总价 ¥${d.total_price}`
    case 'updated':
      if (d.source === 'user_edit') {
        return admin ? `用户改单：${formatChanges(d.changes)}` : '按你说的改了委托条件'
      }
      return `数量 ${d.quantity_before} → ${d.quantity_after}（${d.reason || '自动更新'}）`
    case 'rejected':
      return admin ? '用户不要了，继续蹲守' : '这次不要，继续蹲守'
    case 'expired':
      return admin ? '有效期到，自动结束' : '有效期到，自动结束'
    case 'blocked':
      return admin ? (d.violations || []).join('；') : '已替你拦下不合规报价'
    case 'cancelled':
      return admin ? '委托已取消' : '已取消委托'
    case 'card_expired':
      return '确认超时，已自动释放继续蹲守'
    case 'payment_change_notice':
      return d.message || (admin ? `待付款期间报价变化：${d.kind || ''}` : '待付款期间报价/余票/链接有变化，请查看')
    case 'payment_expiring':
      return `待付款即将到期（还剩约 ${Math.max(1, Math.round(d.minutes_left || 0))} 分钟）`
    case 'execution_failed':
      return admin ? d.reason : `下单没成功，已回蹲守：${d.reason || ''}`
    case 'trip_reminder': {
      if (admin) {
        const stageLabel = { booked: '订票成功', eve: '出发前一天', day: '出发当天' }[d.stage] || ''
        return `${stageLabel ? stageLabel + ' · ' : ''}${d.title || '出行提醒已推送'}`
      }
      return d.title ? `出行提醒已推送：${d.title}` : '出行提醒已推送'
    }
    case 'data_deleted': {
      const c = d.deleted || {}
      if (admin) {
        return `用户行使数据主权：清理 ${c.orders ?? 0} 条委托 / ${c.receipts ?? 0} 条回执（匿名审计 ${d.user_ref || ''}）`
      }
      return '已按你的要求清理全部数据'
    }
    default:
      return ''
  }
}

/** 校验付款回填凭证（订单号格式 + 实付金额一致性），返回可提交的请求体。 */
export function validatePaymentProof(orderNo, paidAmountInput, lockedTotal) {
  const order_no = String(orderNo || '').trim()
  if (order_no && !/^[A-Za-z0-9-]{6,32}$/.test(order_no)) {
    return { ok: false, message: '订单号需为 6–32 位字母/数字/短横线（以飞猪官方页面为准）', body: {} }
  }
  let paid_amount = null
  const rawAmount = paidAmountInput === null || paidAmountInput === undefined ? '' : String(paidAmountInput).trim()
  if (rawAmount !== '') {
    const value = Number(rawAmount)
    if (!Number.isInteger(value) || value <= 0) {
      return { ok: false, message: '实付金额需为正整数（元）', body: {} }
    }
    // 待付款期间官方调价时允许按实际金额回填；差异会记录进回执，不再拒绝用户提交
    paid_amount = value
  }
  const body = {}
  if (order_no) body.order_no = order_no
  if (paid_amount !== null) body.paid_amount = paid_amount
  const changed =
    paid_amount !== null &&
    lockedTotal !== null &&
    lockedTotal !== undefined &&
    paid_amount !== Number(lockedTotal)
  return {
    ok: true,
    message: changed
      ? `实付金额与锁定价不同（¥${paid_amount} vs ¥${lockedTotal}），将按实际金额记录差异`
      : '',
    priceChanged: changed,
    body,
  }
}

export function formatPaymentProof(proof) {
  if (!proof || typeof proof !== 'object') return ''
  const labels = {
    order_no_and_amount: '订单号与金额已核对',
    order_no_amount_mismatch: '订单号已核对，实付金额与锁定价不同（已记录差额）',
    order_no_format: '订单号格式已核对',
    amount_only: '金额一致性已核对',
    amount_mismatch: '实付金额与锁定价不同（已记录差额）',
    unverified: '仅确认已付款（未回填凭证）',
  }
  if (proof.price_changed && proof.variance) {
    labels.__variance = `锁价 ¥${proof.locked_total} → 实付 ¥${proof.paid_amount}（差额 ${proof.variance > 0 ? '+' : ''}${proof.variance}）`
  }
  let text = labels[proof.verification] || ''
  if (labels.__variance) text = text ? `${text}（${labels.__variance}）` : labels.__variance
  const ai = proof.ai_verification
  if (ai && typeof ai === 'object') {
    const aiLabel = ai.verified ? 'AI 截图核验通过' : '已附 AI 截图核验记录'
    text = text ? `${text} · ${aiLabel}` : aiLabel
  }
  return text
}

/** 付款截图 AI 核验结果的一句话摘要（用于列表/提示）。 */
export function proofAnalysisSummary(result) {
  if (!result || typeof result !== 'object') return ''
  const notes = Array.isArray(result.notes) ? result.notes.filter(Boolean) : []
  if (result.source !== 'cloud_vision') {
    return notes[0] || '请手动核对并回填订单号与实付金额'
  }
  const parts = []
  parts.push(result.verified ? 'AI 截图核验通过' : 'AI 截图核验需人工确认')
  const fields = result.fields || {}
  if (fields.order_no) parts.push(`订单号 ${fields.order_no}`)
  if (fields.paid_amount !== null && fields.paid_amount !== undefined) {
    parts.push(`实付 ¥${fields.paid_amount}`)
  }
  if (notes.length) parts.push(notes[0])
  return parts.join(' · ')
}

export function filterOrders(orders, { search = '', status = '' } = {}) {
  const q = String(search || '').trim().toLowerCase().replace(/^#/, '')
  return (orders || []).filter((order) => {
    if (status && order.status !== status) return false
    if (!q) return true
    const haystack = [
      order.id,
      order.target,
      order.user_id,
      (order.conditions || {}).route,
      (order.conditions || {}).flight_no,
    ]
      .filter((item) => item !== null && item !== undefined)
      .join(' ')
      .toLowerCase()
    return haystack.includes(q)
  })
}
