<script setup>
import { onMounted, onUnmounted, reactive, ref } from 'vue'
import { api, getAdminToken, setAdminToken } from '../api'
import { closeWS, connectWS, onWSMessage, onWSStatus } from '../ws'
import StatusBadge from '../components/StatusBadge.vue'

const orders = ref([])
const receipts = ref([])
const polls = ref([])
const health = ref(null)
const rightTab = ref('receipts')
const auditResult = ref(null)
const auditBusy = ref(false)
const aiInvocations = ref([])
const aiStats = ref(null)
const wsOk = ref(false)
const feed = reactive([])
// 单条任务详情：展开后按需加载该委托的回执时间线
const expandedOrder = ref(null)
const receiptsByOrder = ref({})
const loadingReceipts = ref(null)
let offMsg = null
let offStatus = null

// 管理员端登录态：口令存 localStorage（刷新免重登）；管理员接口自动带 X-Admin-Token
const authed = ref(false)
const tokenInput = ref('')
const loginBusy = ref(false)
const loginError = ref('')

// 演示工具：现场注入事件（讲故事用）
const SCENARIOS = [
  ['flight_price_drop', '主航班降价'],
  ['flight_one_left', '只剩一张'],
  ['flight_price_up', '涨价超预算'],
  ['flight_wrong_time', '早班时段不符'],
  ['flight_soon', '后天航班·带天气'],
  ['scalper_flight', '黄牛低价票'],
]

async function refreshOrders() {
  orders.value = (await api.listOrders()).orders
  if (expandedOrder.value && !orders.value.some((o) => o.id === expandedOrder.value)) {
    expandedOrder.value = null
  }
}
const CATEGORY_LABEL = { flight: '机票', ticket: '票务', restaurant: '餐厅', other: '其他' }
const ORDER_STATUS_LABEL = {
  draft: '待确认',
  watching: '盯着中',
  triggered: '等你确认',
  executing: '处理中',
  awaiting_payment: '待付款',
  executed: '已订好',
  expired: '已到期',
  cancelled: '已取消',
}
const TIME_LABEL = { 早: '早班', 午: '中午', 晚: '晚班' }
const CABIN_LABEL = { economy: '经济舱', business: '商务舱', first: '头等舱' }
const CONDITION_ORDER = [
  'route', 'round_trip', 'date', 'date_start', 'date_end',
  'back_route', 'back_date', 'time_pref', 'direct_only', 'cabin',
  'airline', 'flight_no', 'live_only',
]
const CONDITION_LABEL = {
  route: '航线',
  round_trip: '往返',
  date: '出发日期',
  date_start: '日期窗口起',
  date_end: '日期窗口止',
  back_route: '回程航线',
  back_date: '回程日期',
  time_pref: '时段偏好',
  direct_only: '只看直飞',
  cabin: '舱等',
  airline: '航司',
  flight_no: '航班号',
  live_only: '仅真实数据',
}

function formatDate(dateStr) {
  if (!dateStr) return '—'
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(dateStr))
  return m ? `${Number(m[2])}月${Number(m[3])}日` : String(dateStr)
}

function formatConditionValue(key, raw) {
  if (raw === null || raw === undefined || raw === '') return '—'
  const value = String(raw)
  if (key === 'time_pref') return TIME_LABEL[value] || value
  if (key === 'cabin') return CABIN_LABEL[value] || value
  if (key === 'direct_only') return value === 'true' ? '只看直飞' : '不限'
  if (key === 'round_trip') return value === '1' || value === 'true' ? '往返' : value
  if (key === 'live_only') return value === 'true' ? '是（真实飞猪数据）' : value
  if (key === 'date' || key === 'date_start' || key === 'date_end' || key === 'back_date') {
    return formatDate(value)
  }
  if (key === 'flight_no') return value.replace(/,/g, '、')
  return value
}

function conditionRows(order) {
  const c = order.conditions || {}
  const keys = [
    ...CONDITION_ORDER.filter((k) => Object.prototype.hasOwnProperty.call(c, k)),
    ...Object.keys(c).filter((k) => !CONDITION_ORDER.includes(k)),
  ]
  return keys.map((key) => [
    CONDITION_LABEL[key] || key,
    formatConditionValue(key, typeof c[key] === 'object' ? JSON.stringify(c[key]) : c[key]),
  ])
}

async function loadOrderReceipts(orderId) {
  loadingReceipts.value = orderId
  try {
    const res = await api.adminOrderReceipts(orderId)
    receiptsByOrder.value = { ...receiptsByOrder.value, [orderId]: res.receipts || [] }
  } catch (e) {
    pushFeed({ kind: 'error', title: `加载委托 #${orderId} 记录失败：${e.message}`, meta: '' })
  } finally {
    if (loadingReceipts.value === orderId) loadingReceipts.value = null
  }
}

async function toggleOrderDetail(order) {
  if (expandedOrder.value === order.id) {
    expandedOrder.value = null
    return
  }
  expandedOrder.value = order.id
  await loadOrderReceipts(order.id)
}

function refreshExpandedReceipts() {
  if (expandedOrder.value && receiptsByOrder.value[expandedOrder.value]) {
    loadOrderReceipts(expandedOrder.value)
  }
}

function clearOrderDetails() {
  expandedOrder.value = null
  receiptsByOrder.value = {}
  loadingReceipts.value = null
}
async function refreshReceipts() {
  receipts.value = (await api.listReceipts(30)).receipts
}
async function refreshPolls() {
  polls.value = (await api.listPolls(20)).polls
}
async function refreshHealth() {
  try {
    health.value = await api.flightHealth()
  } catch {
    /* 健康面板失败不阻塞主看板 */
  }
}
async function refreshAI() {
  try {
    const [inv, stats] = await Promise.all([api.aiInvocations(50), api.aiStats()])
    aiInvocations.value = inv.invocations || []
    aiStats.value = stats
  } catch {
    /* AI 审计面板失败不阻塞主看板 */
  }
}
function rightTabTitle() {
  if (rightTab.value === 'receipts') return '操作记录'
  if (rightTab.value === 'polls') return '巡检记录'
  if (rightTab.value === 'ai') return 'AI 调用审计'
  return '数据源健康'
}
function aiPurposeLabel(p) {
  return {
    ai_draft: 'AI 帮填草稿',
    multimodal_intake: '多模态识别',
    price_forecast: '价格预测/时机评分',
    trip_plan_narrative: '行程规划',
    trip_plan_vision: '行程图片识别',
    bot_order_draft: '飞书对话建单',
  }[p] || p
}
function aiModeLabel(m) {
  return { cloud: '云端', local: '本地', fallback: '降级', rules: '规则' }[m] || m
}
function healthStateLabel(s) {
  if (s === 'closed') return '正常'
  if (s === 'open') return '熔断中'
  if (s === 'half_open') return '半开试探'
  return s || '未知'
}
function healthStateTone(h) {
  if (!h) return ''
  if (h.state === 'open') return 'bad'
  if (h.state === 'half_open') return 'warn'
  if (h.consecutive_failures > 0 || h.window_failures > 0) return 'warn'
  return 'ok'
}

async function verifyAllChains() {
  if (auditBusy.value) return
  auditBusy.value = true
  try {
    auditResult.value = await api.verifyAllReceipts()
  } catch (e) {
    pushFeed({ kind: 'error', title: `审计链核验失败：${e.message}`, meta: '' })
  } finally {
    auditBusy.value = false
  }
}

function nowText() {
  return new Date().toLocaleTimeString('zh-CN', { hour12: false })
}

function pushFeed(item) {
  if (item.event_id && feed.some((f) => f.event_id === item.event_id)) return
  feed.unshift({ ts: nowText(), ...item })
  if (feed.length > 60) feed.pop()
}

function eventToFeed(event) {
  const p = event.payload || {}
  if (event.channel === 'unofficial') {
    return {
      event_id: event.event_id,
      kind: 'blocked',
      title: `拦下一条黄牛报价：${p.target || '未知'} ¥${p.price ?? '—'}`,
      meta: '不是官方渠道，不打扰你 · 已记录',
    }
  }
  const typeText = { refund: '有退票', vacancy: '有空位', price_drop: '降价了' }[event.type] || event.type
  const who = p.route || p.target || p.restaurant || p.flight_no || '未知'
  const timeText = p.depart_time ? ` · ${p.depart_time} 起飞` : ''
  return {
    event_id: event.event_id,
    kind: 'event',
    title: `${who}：${typeText}`,
    meta: `官方渠道 · ¥${p.price ?? '—'} · 余 ${p.quantity ?? p.seats ?? '—'}${timeText}`,
  }
}

async function inject(scenario) {
  try {
    const { event } = await api.inject(scenario)
    pushFeed(eventToFeed(event))
  } catch (e) {
    pushFeed({ kind: 'error', title: `注入失败：${e.message}`, meta: '' })
  }
}

async function pollRealFlights() {
  pushFeed({ kind: 'info', title: '真实巡检中：正在查询飞猪现价…', meta: '' })
  try {
    const { stats } = await api.pollRealFlights()
    const failed = stats.failed || 0
    if (failed > 0 && failed >= stats.queries) {
      pushFeed({
        kind: 'error',
        title: '真实巡检失败：数据源暂时不可用（已自动重试）',
        meta: '不影响演示，稍后再点或等后台自动巡检',
      })
    } else {
      pushFeed({
        kind: stats.events > 0 ? 'card' : 'info',
        title:
          stats.events > 0
            ? `真实巡检：命中 ${stats.events} 个预算内价格，已推到你手机`
            : `真实巡检完成：查了 ${stats.queries} 条航线，暂时没有更低价`,
        meta: `直达 ${stats.directs ?? 0} 班 · 命中 ${stats.events} 个`,
      })
    }
    await Promise.all([refreshOrders(), refreshReceipts(), refreshPolls(), refreshHealth()])
    refreshExpandedReceipts()
  } catch (e) {
    pushFeed({ kind: 'error', title: `真实巡检不可用：${e.message}`, meta: '' })
  }
}

async function resetDemo() {
  await api.resetDemo()
  feed.splice(0)
  auditResult.value = null
  clearOrderDetails()
  await Promise.all([refreshOrders(), refreshReceipts(), refreshPolls(), refreshHealth()])
}

async function seedDemo() {
  const res = await api.seedDemo()
  feed.splice(0)
  auditResult.value = null
  clearOrderDetails()
  pushFeed({
    kind: 'info',
    title: `已预置 ${res.orders.length} 条示例任务`,
    meta: '手机端再说一句，演示你自己的委托',
  })
  await Promise.all([refreshOrders(), refreshReceipts(), refreshPolls(), refreshHealth()])
}

async function cancelOrder(id) {
  try {
    await api.cancelOrder(id)
  } catch (e) {
    pushFeed({ kind: 'error', title: `取消失败：${e.message}`, meta: '' })
  }
  await refreshOrders()
  await refreshReceipts()
  refreshExpandedReceipts()
}

function _fmtChange(k, v) {
  if (v === null || v === undefined) return '不限'
  if (k === 'direct_only') return v === 'true' ? '只看直飞' : String(v)
  if (k === 'budget_max') return `¥${v}`
  return String(v)
}

function formatChanges(changes) {
  const label = {
    budget_max: '预算', quantity: '数量', date: '出发日', date_start: '起始日', date_end: '结束日',
    time_pref: '时段', direct_only: '直飞', cabin: '舱等', airline: '航司', flight_no: '航班号', valid_until: '有效期',
  }
  return Object.entries(changes || {})
    .map(([k, pair]) => `${label[k] || k} ${_fmtChange(k, pair[0])} → ${_fmtChange(k, pair[1])}`)
    .join('；')
}

function receiptSummary(r) {
  const d = r.detail || {}
  if (r.action === 'executed') {
    if (d.mode === 'booking_link') {
      return `¥${d.price} × ${d.quantity} · 已锁价，等用户到官方页面付款`
    }
    return `订单 ${d.order_no} · 总价 ¥${d.total_price}`
  }
  if (r.action === 'price_locked') {
    return `已锁价 ¥${d.price} × ${d.quantity}，等用户去官方页面付款（AI 不代付）`
  }
  if (r.action === 'payment_confirmed') {
    return `用户已付款 · ${d.quantity} 张 · 共 ¥${d.total_price}${d.order_no ? ` · 飞猪订单 ${d.order_no}` : ''}`
  }
  if (r.action === 'payment_abandoned') return '用户没付款，回蹲守继续盯'
  if (r.action === 'blocked') return (d.violations || []).join('；')
  if (r.action === 'updated') {
    if (d.source === 'user_edit') return `用户改单：${formatChanges(d.changes)}`
    return `数量 ${d.quantity_before} → ${d.quantity_after}（${d.reason}）`
  }
  if (r.action === 'execution_failed') return d.reason
  if (r.action === 'trip_reminder') {
    const stageLabel = { booked: '订票成功', eve: '出发前一天', day: '出发当天' }[d.stage] || ''
    return `${stageLabel ? stageLabel + ' · ' : ''}${d.title || '出行提醒已推送'}`
  }
  if (r.action === 'data_deleted') {
    const c = d.deleted || {}
    return `用户行使数据主权：清理 ${c.orders ?? 0} 条委托 / ${c.receipts ?? 0} 条回执（匿名审计 ${d.user_ref || ''}）`
  }
  if (r.action === 'matched') return (d.reasons || []).join('；')
  if (r.action === 'created') {
    const input = String(d.input || '')
    return input.length > 22 ? `「${input.slice(0, 22)}…」` : `「${input}」`
  }
  if (r.action === 'activated') return '已开始盯守'
  if (r.action === 'confirmed') return '用户确认了这次提醒'
  if (r.action === 'rejected') return '用户不要了，继续蹲守'
  if (r.action === 'expired') return '有效期到，自动结束'
  if (r.action === 'cancelled') return '委托已取消'
  if (r.action === 'card_expired') return '确认超时，已自动释放继续蹲守'
  return ''
}

function prefParts(c) {
  const parts = []
  if (c.time_pref) parts.push(TIME_LABEL[c.time_pref] || c.time_pref)
  if (c.direct_only === 'true') parts.push('只看直飞')
  if (c.cabin) parts.push(CABIN_LABEL[c.cabin] || c.cabin)
  if (c.airline) parts.push(c.airline)
  if (c.flight_no) parts.push(String(c.flight_no).replace(/,/g, '、'))
  return parts
}

function orderMeta(o) {
  const c = o.conditions || {}
  const parts = []
  if (c.round_trip === '1') {
    parts.push(`去 ${formatDate(c.date)}`)
    parts.push(`回 ${formatDate(c.back_date)}`)
  } else if (c.date_start && c.date_end) {
    parts.push(`${formatDate(c.date_start)}–${formatDate(c.date_end)} 任一天`)
  } else if (c.date) {
    parts.push(formatDate(c.date))
  }
  parts.push(...prefParts(c))
  parts.push(`${o.quantity} 张`)
  if (o.budget_max != null) parts.push(`预算 ¥${o.budget_max}`)
  parts.push(`至 ${o.valid_until_local}`)
  return parts.join(' · ')
}

function bindWS() {
  if (offMsg) return
  offMsg = onWSMessage(async (msg) => {
    if (msg.type === 'event') pushFeed(eventToFeed(msg.event))
    if (msg.type === 'card') {
      pushFeed({
        event_id: `card-${msg.card.id}-${msg.card.status}`,
        kind: 'card',
        title: `蹲到了：${msg.card.title}`,
        meta: `¥${msg.card.price} × ${msg.card.quantity} · 已推到你手机，等你确认`,
      })
      refreshOrders()
    }
    if (msg.type === 'blocked') {
      pushFeed({
        kind: 'blocked',
        title: `规则拦下：${msg.target}`,
        meta: (msg.violations || []).join('；'),
      })
      refreshReceipts()
      refreshExpandedReceipts()
    }
    if (msg.type === 'deadline_warning') {
      pushFeed({
        kind: 'warn',
        title: `快到期了：${msg.target}`,
        meta: `还有 ${msg.hours_left} 小时，还没蹲到`,
      })
    }
    if (msg.type === 'departure_warning') {
      pushFeed({
        kind: 'warn',
        title: `快出发了：${msg.target}`,
        meta: `${msg.days_left}就出发，还没蹲到——要不要放宽预算或日期？`,
      })
    }
    if (msg.type === 'reminder') {
      pushFeed({
        kind: 'reminder',
        title: `提醒助手：${msg.reminder.title}`,
        meta: msg.reminder.body,
      })
      refreshReceipts()
      refreshExpandedReceipts()
    }
    if (msg.type === 'insight') {
      pushFeed({
        event_id: `insight-${msg.report?.report_id || msg.order_id}-${msg.report?.trigger}`,
        kind: 'warn',
        title: `等待体检：${msg.target || ''}`,
        meta: msg.report?.summary || '有新的放宽建议',
      })
    }
    if (msg.type === 'source_health') {
      const alert = msg.alert || {}
      const isRecovered = alert.event === 'recovered'
      pushFeed({
        kind: isRecovered ? 'info' : 'error',
        title: `数据源${isRecovered ? '恢复' : '告警'}：${alert.source || 'flyai'}`,
        meta: alert.message || '',
      })
      refreshHealth()
    }
    if (msg.type === 'card_update' || msg.type === 'order_update') {
      refreshOrders()
      refreshReceipts()
      refreshExpandedReceipts()
    }
  })
  offStatus = onWSStatus((ok) => (wsOk.value = ok))
}

async function enter() {
  await Promise.all([refreshOrders(), refreshReceipts(), refreshPolls(), refreshHealth(), refreshAI()])
  bindWS()
  authed.value = true
  connectWS({ adminToken: getAdminToken() })
}

async function submitLogin() {
  const token = tokenInput.value.trim()
  if (!token) return
  loginBusy.value = true
  loginError.value = ''
  setAdminToken(token)
  try {
    await enter()
    try {
      localStorage.setItem('ww_admin_token', token)
      localStorage.removeItem('w4u_admin_token')
    } catch {
      /* 隐私模式可能不可写，忽略 */
    }
    tokenInput.value = ''
  } catch (e) {
    setAdminToken('')
    authed.value = false
    closeWS()
    loginError.value = e.status === 401 ? '口令不对，再试一次' : e.message || '连接失败'
  } finally {
    loginBusy.value = false
  }
}

function logout() {
  closeWS()
  setAdminToken('')
  try {
    localStorage.removeItem('ww_admin_token')
    localStorage.removeItem('w4u_admin_token')
  } catch {
    /* ignore */
  }
  authed.value = false
  orders.value = []
  receipts.value = []
  polls.value = []
  health.value = null
  auditResult.value = null
  clearOrderDetails()
  feed.splice(0)
}

onMounted(async () => {
  let saved = ''
  try {
    saved = localStorage.getItem('ww_admin_token') || localStorage.getItem('w4u_admin_token') || ''
  } catch {
    saved = ''
  }
  if (!saved) return
  setAdminToken(saved)
  try {
    await enter()
  } catch {
    setAdminToken('')
    authed.value = false
  }
})

onUnmounted(() => {
  offMsg?.()
  offStatus?.()
  closeWS()
})
</script>

<template>
  <!-- 未登录：管理员登录页（管理员端入口） -->
  <div v-if="!authed" class="login-page">
    <div class="login-card">
      <div class="login-brand">
        <span class="logo">望</span>
        <div>
          <h1>望航 · 管理员端</h1>
          <p>查看所有用户的任务、实时动态与审计记录</p>
        </div>
      </div>
      <label class="login-label" for="admin-token">管理员口令</label>
      <input
        id="admin-token"
        v-model="tokenInput"
        type="password"
        placeholder="请输入管理员口令"
        @keyup.enter="submitLogin"
      />
      <p v-if="loginError" class="login-error">{{ loginError }}</p>
      <button class="btn primary block" :disabled="loginBusy || !tokenInput.trim()" @click="submitLogin">
        {{ loginBusy ? '正在验证…' : '进入管理员端' }}
      </button>
      <p class="login-hint">口令来自 backend/.env 的 ADMIN_TOKEN（部署前请修改默认值）</p>
      <p class="login-hint">普通用户请走 <a href="/u">用户端 →</a></p>
    </div>
  </div>

  <!-- 已登录：管理员工作台 -->
  <div v-else class="b-page">
    <header class="b-head">
      <div class="b-brand">
        <span class="logo">望</span>
        <div class="b-brand-text">
          <h1>望航 · 管理员端 <span class="role-tag">管理员</span></h1>
          <p>全部用户的蹲守任务、实时动态与审计记录</p>
        </div>
      </div>
      <div class="b-head-right">
        <a href="/u" target="_blank" rel="noopener">打开用户端 ↗</a>
        <span class="conn"><i class="dot" :class="{ on: wsOk }" />{{ wsOk ? '实时连接中' : '连接中…' }}</span>
        <button class="logout-btn" @click="logout">退出管理</button>
      </div>
    </header>

    <section class="demo-bar">
      <span class="demo-label">演示工具</span>
      <div class="demo-btns">
        <button v-for="[s, text] in SCENARIOS" :key="s" class="chip-btn" @click="inject(s)">{{ text }}</button>
        <button class="chip-btn accent" @click="pollRealFlights">真实巡检（飞猪）</button>
        <button class="chip-btn" @click="seedDemo">预置示例</button>
        <button class="chip-btn" @click="resetDemo">清空</button>
      </div>
    </section>

    <main class="b-grid">
      <section class="panel b-col">
        <div class="col-head">
          <h2>蹲守任务</h2>
          <span class="count">{{ orders.length }}</span>
        </div>
        <div v-if="!orders.length" class="empty">还没有任务。点上面「预置示例」开场，或到手机端说一句。</div>
        <div v-for="o in orders" :key="o.id" class="o-item">
          <div class="o-card" :class="{ open: expandedOrder === o.id }">
            <div class="o-main">
              <div class="o-title">{{ o.target }}</div>
              <div class="o-meta">{{ orderMeta(o) }}</div>
            </div>
            <div class="o-side">
              <StatusBadge :status="o.status" />
              <div class="o-actions">
                <button class="link-btn" @click="toggleOrderDetail(o)">
                  {{ expandedOrder === o.id ? '收起' : '详情' }}
                </button>
                <button
                  v-if="['draft', 'watching', 'triggered', 'awaiting_payment'].includes(o.status)"
                  class="link-btn danger"
                  @click="cancelOrder(o.id)"
                >取消</button>
              </div>
            </div>
          </div>
          <div v-if="expandedOrder === o.id" class="o-detail">
            <div class="detail-head">
              <b>委托 #{{ o.id }}</b>
              <span class="detail-tag">{{ CATEGORY_LABEL[o.category] || o.category }}</span>
              <span class="detail-tag">用户 {{ o.user_id }}</span>
            </div>
            <div class="detail-grid">
              <div><span>蹲守目标</span><b>{{ o.target }}</b></div>
              <div><span>数量</span><b>{{ o.quantity }} 张</b></div>
              <div><span>单张预算</span><b>{{ o.budget_max != null ? `¥${o.budget_max} 以内` : '不限预算' }}</b></div>
              <div><span>有效期至</span><b>{{ o.valid_until_local || '—' }}</b></div>
              <div><span>创建时间</span><b>{{ o.created_at_local || '—' }}</b></div>
              <div><span>状态</span><b>{{ ORDER_STATUS_LABEL[o.status] || o.status }}</b></div>
            </div>
            <div class="detail-sub">蹲守条件</div>
            <div v-if="!conditionRows(o).length" class="detail-empty">未设置附加条件</div>
            <div v-else class="detail-grid">
              <div v-for="[label, value] in conditionRows(o)" :key="label">
                <span>{{ label }}</span><b>{{ value }}</b>
              </div>
            </div>
            <template v-if="o.alternatives && o.alternatives.length">
              <div class="detail-sub">备选方案</div>
              <div class="detail-tags">
                <span v-for="a in o.alternatives" :key="a" class="detail-tag">{{ a }}</span>
              </div>
            </template>
            <template v-if="o.payment">
              <div class="detail-sub">待付款</div>
              <div class="detail-pay">
                <span>已锁价 ¥{{ o.payment.total }} × {{ o.payment.quantity }} 张（AI 不代付）</span>
                <a v-if="o.payment.url" :href="o.payment.url" target="_blank" rel="noopener">打开官方付款链接 ↗</a>
              </div>
            </template>
            <div class="detail-sub">
              执行记录
              <span class="count">{{ (receiptsByOrder[o.id] || []).length }}</span>
            </div>
            <div v-if="loadingReceipts === o.id && !receiptsByOrder[o.id]" class="detail-empty">正在加载记录…</div>
            <div v-else-if="!(receiptsByOrder[o.id] || []).length" class="detail-empty">还没有执行记录</div>
            <div v-for="r in receiptsByOrder[o.id] || []" :key="r.id" class="detail-receipt">
              <StatusBadge :status="r.action" />
              <div class="r-body">{{ receiptSummary(r) || r.action }}</div>
              <span class="ts">{{ r.created_at_local }}</span>
            </div>
          </div>
        </div>
      </section>

      <section class="panel b-col">
        <div class="col-head"><h2>实时动态</h2></div>
        <div v-if="!feed.length" class="empty">等待事件…</div>
        <div v-for="(f, i) in feed" :key="`${f.event_id || 'f'}-${i}`" class="feed-row">
          <i class="fdot" :class="f.kind"></i>
          <div class="feed-body">
            <div class="feed-title">{{ f.title }}</div>
            <div class="feed-meta">{{ f.meta }}</div>
          </div>
          <span class="ts">{{ f.ts }}</span>
        </div>
      </section>

      <section class="panel b-col">
        <div class="col-head">
          <h2>{{ rightTabTitle() }}</h2>
          <div class="col-tabs">
            <button class="tab-btn" :class="{ active: rightTab === 'receipts' }" @click="rightTab = 'receipts'">操作</button>
            <button class="tab-btn" :class="{ active: rightTab === 'polls' }" @click="rightTab = 'polls'">真巡检</button>
            <button class="tab-btn" :class="{ active: rightTab === 'ai' }" @click="rightTab = 'ai'; refreshAI()">AI 审计</button>
            <button class="tab-btn" :class="{ active: rightTab === 'health' }" @click="rightTab = 'health'; refreshHealth()">来源健康</button>
          </div>
        </div>
        <template v-if="rightTab === 'receipts'">
          <div class="audit-bar">
            <button class="chip-btn" :disabled="auditBusy" @click="verifyAllChains">
              {{ auditBusy ? '正在核验…' : '🔒 一键核验审计链' }}
            </button>
            <span v-if="auditResult" class="audit-result" :class="{ bad: !auditResult.valid }">
              <template v-if="auditResult.valid">审计链完整 ✓ · 共核验 {{ auditResult.checked_count }} 条回执</template>
              <template v-else>审计链异常 ⚠ · 委托 #{{ auditResult.broken_order_id ?? '系统' }} 第 #{{ auditResult.broken_at }} 条回执校验失败</template>
            </span>
          </div>
          <div v-if="!receipts.length" class="empty">暂无记录</div>
          <div v-for="r in receipts" :key="r.id" class="r-row">
            <StatusBadge :status="r.action" />
            <div class="r-body">
              <div v-if="r.order_id" class="muted">委托 #{{ r.order_id }}</div>
              {{ receiptSummary(r) }}
            </div>
            <span class="ts">{{ r.created_at_local }}</span>
          </div>
        </template>
        <template v-else-if="rightTab === 'polls'">
          <div v-if="!polls.length" class="empty">还没有真实巡检记录。点上面「真实巡检（飞猪）」试试。</div>
          <div v-for="p in polls" :key="p.id" class="r-row">
            <div class="r-body">
              <div class="poll-route">{{ p.route }} · {{ p.date }}</div>
              <div v-if="p.failed" class="poll-failed">查询失败（已自动重试）</div>
              <div v-else class="muted">直达 {{ p.directs }} 班 · 最低 ¥{{ p.min_price ?? '—' }} · 命中 {{ p.hits }} 单</div>
            </div>
            <span class="ts">{{ p.checked_at_local }}</span>
          </div>
        </template>
        <template v-else-if="rightTab === 'ai'">
          <div class="health-meta">
            记录每次 AI 参与（云端/本地端侧/降级/规则）的用途、模型、耗时、事实校验与采纳状态；不存密钥与完整原文。
          </div>
          <div v-if="aiStats" class="ai-stats-grid">
            <div><span>总调用</span><b>{{ aiStats.total }}</b></div>
            <div><span>云端</span><b>{{ (aiStats.by_mode && aiStats.by_mode.cloud) || 0 }}</b></div>
            <div><span>本地端侧</span><b>{{ (aiStats.by_mode && aiStats.by_mode.local) || 0 }}</b></div>
            <div><span>降级/规则</span><b>{{ ((aiStats.by_mode && aiStats.by_mode.fallback) || 0) + ((aiStats.by_mode && aiStats.by_mode.rules) || 0) }}</b></div>
            <div><span>已采纳</span><b>{{ aiStats.adopted }}</b></div>
            <div><span>护栏未过</span><b>{{ aiStats.checks_failed }}</b></div>
          </div>
          <div v-if="!aiInvocations.length" class="empty">还没有 AI 调用记录。到用户端试试「AI 帮填」或「AI 时机预测」。</div>
          <div v-for="inv in aiInvocations" :key="inv.id" class="ai-inv-row">
            <div class="ai-inv-top">
              <b>{{ aiPurposeLabel(inv.purpose) }}</b>
              <span class="ai-mode-tag" :class="inv.mode">{{ aiModeLabel(inv.mode) }} · {{ inv.provider }}{{ inv.model ? ' / ' + inv.model : '' }}</span>
              <span class="ts">{{ inv.created_at_local }}</span>
            </div>
            <div class="ai-inv-line">输入：{{ inv.input_summary || '—' }}</div>
            <div class="ai-inv-line">输出：{{ inv.output_summary || '—' }}</div>
            <div class="ai-inv-meta">
              <span>{{ inv.latency_ms }} ms</span>
              <span v-if="inv.order_id">委托 #{{ inv.order_id }}</span>
              <span v-if="inv.checks_passed === false" class="bad">护栏未通过</span>
              <span v-else-if="inv.checks_passed === true" class="ok">护栏通过</span>
              <span v-if="inv.adopted === true" class="ok">已被采纳</span>
            </div>
          </div>
        </template>
        <template v-else>
          <div class="health-meta">
            <span v-if="health && !health.enabled">健康度开关已关闭（仅展示，不参与熔断）</span>
            <span v-else-if="health && !health.real_flight_enabled">真实盯票未启用（配置 REAL_FLIGHT_ENABLED=true 后生效）</span>
            <span v-else>真实巡检按周期自动记录成功/失败/耗时；异常自动熔断降级，不影响 Mock 演示与站内通知。</span>
          </div>
          <div v-if="!health || !health.sources || !health.sources.length" class="empty">暂无数据源健康记录</div>
          <div v-for="s in (health && health.sources) || []" :key="s.source" class="health-card" :class="healthStateTone(s)">
            <div class="health-top">
              <div>
                <span class="health-source">{{ s.source === 'flyai' ? '飞猪 FlyAI（真实票价）' : s.source }}</span>
                <span class="health-state" :class="healthStateTone(s)">{{ healthStateLabel(s.state) }}</span>
              </div>
              <span class="ts">更新 {{ s.updated_at_local || '—' }}</span>
            </div>
            <div class="health-grid">
              <div><span>最近成功</span><b>{{ s.last_success_at_local || '尚无' }}</b></div>
              <div><span>连续失败</span><b>{{ s.consecutive_failures }} 次</b></div>
              <div><span>平均耗时</span><b>{{ s.avg_latency_ms }} ms（{{ s.sample_count }} 次样本）</b></div>
              <div><span>窗口失败率</span><b>{{ Math.round((s.failure_rate || 0) * 100) }}%（{{ s.window_failures }}/{{ s.window_samples }}）</b></div>
              <div><span>熔断阈值</span><b>连续 {{ s.failure_threshold }} 次 或 失败率 &gt; {{ Math.round(s.failure_rate_threshold * 100) }}%</b></div>
              <div><span>退避</span><b>{{ s.backoff_factor }}× · {{ s.cooldown_seconds }}s（上限 {{ s.max_backoff_factor }}×）</b></div>
              <div v-if="s.state === 'open'"><span>下次试探</span><b>{{ s.next_probe_at_local || '—' }}（{{ Math.ceil(s.retry_after_seconds) }}s 后）</b></div>
              <div v-if="s.state === 'half_open'"><span>半开试探</span><b>{{ s.probe_in_flight ? '试探进行中（互斥）' : '等待单次试探' }}</b></div>
            </div>
            <div v-if="s.last_error" class="health-err">最近失败原因：{{ s.last_error }}</div>
          </div>
        </template>
      </section>
    </main>

    <p class="foot-note">只走官方渠道 · 一人一单 · 每一步操作都有记录可查</p>
  </div>
</template>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
}
.login-card {
  width: 100%;
  max-width: 400px;
  background: var(--card);
  border-radius: 18px;
  box-shadow: 0 1px 2px rgba(16, 24, 40, 0.04), 0 10px 34px rgba(16, 24, 40, 0.08);
  padding: 28px 26px 22px;
}
.login-brand { display: flex; align-items: center; gap: 12px; margin-bottom: 22px; }
.login-brand h1 { font-size: 19px; line-height: 1.25; }
.login-brand p { font-size: 12.5px; color: var(--text-3); margin-top: 3px; }
.login-label { display: block; font-size: 13px; color: var(--text-2); margin-bottom: 6px; font-weight: 600; }
.login-card input {
  width: 100%;
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 11px 12px;
  font-size: 15px;
  outline: none;
  margin-bottom: 12px;
}
.login-card input:focus { border-color: var(--primary); background: #fff; }
.login-error { color: var(--red); font-size: 13px; margin: -4px 0 10px; }
.login-hint { font-size: 12px; color: var(--text-3); margin-top: 12px; text-align: center; }

.role-tag {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  color: var(--primary);
  background: var(--primary-soft);
  border-radius: 999px;
  padding: 1px 8px;
  vertical-align: 2px;
  margin-left: 4px;
}
.logout-btn {
  font-size: 13px;
  color: var(--text-3);
  padding: 4px 2px;
}
.logout-btn:hover { color: var(--red); }

.b-page {
  max-width: 1400px;
  margin: 0 auto;
  padding: 22px 24px 30px;
}

.b-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
}
.b-brand { display: flex; align-items: center; gap: 12px; }
.b-brand-text h1 { font-size: 21px; line-height: 1.2; }
.b-brand-text p { font-size: 13px; color: var(--text-3); margin-top: 2px; }
.b-head-right { display: flex; align-items: center; gap: 16px; font-size: 13px; }
.conn { color: var(--text-3); }

.demo-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  background: var(--card);
  border-radius: 14px;
  box-shadow: var(--shadow);
  padding: 10px 14px;
  margin-bottom: 16px;
  flex-wrap: wrap;
}
.demo-label { font-size: 12.5px; color: var(--text-3); font-weight: 600; flex: none; }
.demo-btns { display: flex; flex-wrap: wrap; gap: 8px; flex: 1; }
.chip-btn {
  font-size: 13px;
  padding: 7px 13px;
  border-radius: 999px;
  background: var(--bg);
  color: var(--text-2);
  font-weight: 500;
  transition: background 0.15s, color 0.15s;
}
.chip-btn:hover { background: var(--primary-soft); color: var(--primary); }
.chip-btn.accent { background: var(--primary); color: #fff; font-weight: 600; }
.chip-btn.accent:hover { background: var(--primary-dark); color: #fff; }

.b-grid {
  display: grid;
  grid-template-columns: 350px minmax(0, 1fr) 380px;
  gap: 16px;
  align-items: start;
}
.b-col { padding: 14px 14px 10px; max-height: calc(100vh - 230px); overflow: auto; }
.col-head { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }
.col-head h2 { font-size: 15px; font-weight: 700; }
.col-tabs { margin-left: auto; display: flex; gap: 4px; background: var(--bg-soft); padding: 2px; border-radius: 8px; }
.tab-btn { font-size: 12px; padding: 3px 9px; border-radius: 6px; color: var(--text-3); }
.tab-btn.active { background: #fff; color: var(--text); font-weight: 600; box-shadow: 0 1px 2px rgba(16, 24, 40, 0.08); }
.poll-route { font-size: 13px; font-weight: 600; color: var(--text); }
.poll-failed { color: var(--red); font-size: 12px; }
.count {
  font-size: 12px;
  color: var(--text-3);
  background: var(--bg-soft);
  border-radius: 999px;
  padding: 0 8px;
  line-height: 1.7;
}
.empty { color: var(--text-3); font-size: 13.5px; text-align: center; padding: 26px 8px; }

.o-item { margin-bottom: 10px; }
.o-card {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 11px 10px;
  border-radius: 12px;
  background: var(--bg);
}
.o-card.open { border-radius: 12px 12px 0 0; background: var(--primary-soft); }
.o-main { flex: 1; min-width: 0; }
.o-title { font-size: 14px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.o-meta { font-size: 12px; color: var(--text-3); margin-top: 2px; word-break: break-word; }
.o-side { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; flex: none; }
.o-actions { display: flex; align-items: center; gap: 8px; }
.link-btn { font-size: 12px; color: var(--text-3); }
.link-btn:hover { color: var(--primary); }
.link-btn.danger:hover { color: var(--red); }
.o-detail {
  border: 1px solid var(--line);
  border-top: none;
  border-radius: 0 0 12px 12px;
  background: #fff;
  padding: 10px 11px 12px;
}
.detail-head { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.detail-head b { font-size: 12.5px; color: var(--text); }
.detail-tag {
  font-size: 11px;
  color: var(--text-2);
  background: var(--bg-soft);
  border-radius: 999px;
  padding: 1px 7px;
  line-height: 1.6;
  word-break: break-all;
}
.detail-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 7px 10px; }
.detail-grid > div { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.detail-grid span { font-size: 11px; color: var(--text-3); }
.detail-grid b { font-size: 12px; font-weight: 600; color: var(--text-2); word-break: break-word; }
.detail-sub {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  font-weight: 700;
  color: var(--text-3);
  margin: 11px 0 6px;
}
.detail-empty { font-size: 12px; color: var(--text-3); padding: 2px 0; }
.detail-tags { display: flex; flex-wrap: wrap; gap: 5px; }
.detail-pay { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--text-2); word-break: break-word; }
.detail-receipt {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  padding: 6px 0;
  border-top: 1px solid var(--line);
}
.detail-sub + .detail-receipt { border-top: none; }

.feed-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 4px;
  border-bottom: 1px solid var(--line);
}
.fdot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  margin-top: 5px;
  flex: none;
  background: #c3c9d2;
}
.fdot.event { background: var(--primary); }
.fdot.card { background: var(--green); }
.fdot.blocked,
.fdot.error { background: var(--red); }
.fdot.warn { background: var(--amber); }
.fdot.reminder { background: #8b5cf6; }
.feed-body { flex: 1; min-width: 0; }
.feed-title { font-size: 13.5px; }
.feed-meta { font-size: 12px; color: var(--text-3); margin-top: 1px; word-break: break-word; }
.ts { font-size: 12px; color: var(--text-3); flex: none; font-variant-numeric: tabular-nums; }

.r-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 4px;
  border-bottom: 1px solid var(--line);
}
.r-body { flex: 1; font-size: 12.5px; color: var(--text-2); min-width: 0; word-break: break-word; }

.health-meta { font-size: 12px; color: var(--text-3); line-height: 1.55; padding: 0 2px 10px; }
.health-card {
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 11px 12px;
  background: var(--bg);
}
.health-card.ok { border-color: #b7e4cf; background: #f4fbf7; }
.health-card.warn { border-color: #f3d49b; background: #fffaf0; }
.health-card.bad { border-color: #f3b5b5; background: var(--red-soft); }
.health-top { display: flex; justify-content: space-between; gap: 8px; align-items: center; margin-bottom: 8px; }
.health-source { font-size: 14px; font-weight: 700; }
.health-state {
  display: inline-block;
  margin-left: 8px;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 700;
  background: #e7ebf0;
  color: var(--text-2);
}
.health-state.ok { background: var(--green-soft); color: var(--green); }
.health-state.warn { background: var(--amber-soft); color: var(--amber); }
.health-state.bad { background: var(--red-soft); color: var(--red); }
.health-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 7px 12px; }
.health-grid div { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.health-grid span { font-size: 11.5px; color: var(--text-3); }
.health-grid b { font-size: 12.5px; font-weight: 600; color: var(--text-2); word-break: break-word; }
.health-err { margin-top: 9px; font-size: 12px; color: var(--red); word-break: break-word; }

.audit-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 2px 2px 10px;
}
.audit-result { font-size: 12px; color: var(--green); line-height: 1.45; }
.audit-result.bad { color: var(--red); }
.muted { font-size: 11.5px; color: var(--text-3); }

.ai-stats-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 7px; margin-bottom: 10px; }
.ai-stats-grid div { background: var(--bg); border-radius: 10px; padding: 7px 9px; display: flex; flex-direction: column; gap: 2px; }
.ai-stats-grid span { font-size: 11px; color: var(--text-3); }
.ai-stats-grid b { font-size: 15px; color: var(--text); font-variant-numeric: tabular-nums; }
.ai-inv-row { padding: 9px 2px; border-bottom: 1px solid var(--line); font-size: 12px; }
.ai-inv-top { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 4px; }
.ai-inv-top b { font-size: 12.5px; color: var(--text); }
.ai-mode-tag { font-size: 10.5px; font-weight: 600; border-radius: 999px; padding: 1px 7px; background: #e7ebf0; color: var(--text-2); }
.ai-mode-tag.cloud { background: var(--primary-soft); color: var(--primary-dark); }
.ai-mode-tag.local { background: var(--green-soft); color: var(--green); }
.ai-mode-tag.fallback, .ai-mode-tag.rules { background: var(--amber-soft); color: var(--amber); }
.ai-inv-line { color: var(--text-2); line-height: 1.5; word-break: break-word; }
.ai-inv-meta { display: flex; flex-wrap: wrap; gap: 5px 8px; margin-top: 4px; font-size: 11px; color: var(--text-3); }
.ai-inv-meta .ok { color: var(--green); }
.ai-inv-meta .bad { color: var(--red); }

.foot-note { text-align: center; font-size: 12px; color: var(--text-3); margin-top: 18px; }

@media (max-width: 1100px) {
  .b-grid { grid-template-columns: 1fr; }
  .b-col { max-height: none; }
}
</style>
