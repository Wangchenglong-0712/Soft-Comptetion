<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { adminLogin, adminLogout, api, getAdminToken, setAdminToken } from '../api'
import { closeWS, connectWS, onWSMessage, onWSStatus } from '../ws'
import StatusBadge from '../components/StatusBadge.vue'
import AdminOrderCard from '../components/AdminOrderCard.vue'
import { filterOrders, receiptSummary } from '../utils/order'

const orders = ref([])
const ordersTotal = ref(0)
const orderSearch = ref('')
const orderStatusFilter = ref('')
const orderLoadingMore = ref(false)
const receipts = ref([])
const polls = ref([])
const health = ref(null)
const rightTab = ref('receipts')
const auditResult = ref(null)
const auditBusy = ref(false)
const aiInvocations = ref([])
const aiStats = ref(null)
const aiOps = ref(null)
const aiWatchRoom = ref(null)
const outboxDeliveries = ref([])
const outboxStats = ref(null)
const outboxBusy = ref(false)
const wsOk = ref(false)
const feed = reactive([])
// 单条任务详情：展开后按需加载该委托的回执时间线
const expandedOrder = ref(null)
const receiptsByOrder = ref({})
const loadingReceipts = ref(null)
let offMsg = null
let offStatus = null

const ORDER_PAGE_SIZE = 100
const filteredOrders = computed(() =>
  filterOrders(orders.value, { search: orderSearch.value, status: orderStatusFilter.value })
)

// 管理员端登录态：口令存 localStorage（刷新免重登）；管理员接口自动带 X-Admin-Token
const authed = ref(false)
const tokenInput = ref('')
const totpInput = ref('')
const loginBusy = ref(false)
const loginError = ref('')
const rememberToken = ref(false)

async function refreshOrders() {
  const res = await api.adminListOrders({ limit: ORDER_PAGE_SIZE, offset: 0 })
  orders.value = res.orders || []
  ordersTotal.value = res.total ?? orders.value.length
  if (expandedOrder.value && !orders.value.some((o) => o.id === expandedOrder.value)) {
    expandedOrder.value = null
  }
}

async function loadMoreOrders() {
  if (orderLoadingMore.value || orders.value.length >= ordersTotal.value) return
  orderLoadingMore.value = true
  try {
    const res = await api.adminListOrders({ limit: ORDER_PAGE_SIZE, offset: orders.value.length })
    const known = new Set(orders.value.map((o) => o.id))
    orders.value = [...orders.value, ...(res.orders || []).filter((o) => !known.has(o.id))]
    ordersTotal.value = res.total ?? ordersTotal.value
  } catch (e) {
    pushFeed({ kind: 'error', title: `加载更多任务失败：${e.message}`, meta: '' })
  } finally {
    orderLoadingMore.value = false
  }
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
  receipts.value = (await api.adminListReceipts(30)).receipts
}
async function refreshPolls() {
  polls.value = (await api.listPolls(20)).polls
}
async function refreshOutbox() {
  try {
    const res = await api.adminOutbox(50)
    outboxDeliveries.value = res.deliveries || []
    outboxStats.value = res.stats || null
  } catch (e) {
    pushFeed({ kind: 'error', title: `通知队列加载失败：${e.message}`, meta: '' })
  }
}
async function retryOutbox() {
  if (outboxBusy.value) return
  outboxBusy.value = true
  try {
    const res = await api.adminOutboxRetry()
    outboxStats.value = res.outbox || outboxStats.value
    await refreshOutbox()
    pushFeed({
      kind: 'info',
      title: `通知重试完成：成功 ${res.stats?.sent || 0}，失败 ${res.stats?.failed || 0}`,
      meta: `检查 ${res.stats?.checked || 0} 条到期记录`,
    })
  } catch (e) {
    pushFeed({ kind: 'error', title: `通知重试失败：${e.message}`, meta: '' })
  } finally {
    outboxBusy.value = false
  }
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
    const [inv, stats, ops, room] = await Promise.all([
      api.aiInvocations(50),
      api.aiStats(),
      api.aiOps().catch(() => null),
      api.watchRoom().catch(() => null),
    ])
    aiInvocations.value = inv.invocations || []
    aiStats.value = stats
    aiOps.value = ops
    aiWatchRoom.value = room
  } catch {
    /* AI 审计面板失败不阻塞主看板 */
  }
}
function rightTabTitle() {
  if (rightTab.value === 'receipts') return '操作记录'
  if (rightTab.value === 'polls') return '巡检记录'
  if (rightTab.value === 'ai') return 'AI 调用审计'
  if (rightTab.value === 'outbox') return '通知重试队列'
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
    agent_run: 'AI 智能体运行',
    payment_proof_verify: '付款截图 AI 核验',
    decision_explain: 'AI 决策解释',
    daily_brief: 'AI 守候简报',
    share_mediate: 'AI 搭子协调',
    watch_round: 'AI 值守回合',
    strategy_plan: 'AI 盯守策略',
    strategy_adjustment: 'AI 策略调整建议',
    purchase_advice: 'AI 购买顾问',
    ai_auto_action: 'AI 可逆小代办',
  }[p] || p
}
function watchActionLabel(action) {
  return {
    silent: '静默观察',
    card_advice: '已命中·购买建议',
    strategy_proposal: '策略建议',
    notify: '主动提醒',
    clarify: '需要澄清',
  }[action] || action
}
function aiPercent(rate) {
  return `${Math.round(Number(rate || 0) * 100)}%`
}
function formatTokens(n) {
  const value = Number(n || 0)
  if (value >= 1000000) return `${(value / 1000000).toFixed(2)}M`
  if (value >= 1000) return `${(value / 1000).toFixed(1)}k`
  return String(value)
}
function aiCostLabel(stats) {
  const cost = stats && stats.cost
  if (!cost || !cost.configured || cost.estimated_usd == null) return '未配置单价'
  return `$${Number(cost.estimated_usd).toFixed(4)}`
}
function aiModeLabel(m) {
  return { cloud: '云端', local: '本地', fallback: '降级', rules: '规则' }[m] || m
}
function agentStepsText(detail) {
  const steps = (detail && detail.steps) || []
  return steps
    .filter((s) => s.type === 'tool')
    .map((s) => `${s.name}${s.status && s.status !== 'ok' ? `(${s.status})` : ''}`)
    .join(' → ')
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

async function pollRealFlights() {
  pushFeed({ kind: 'info', title: '真实巡检中：正在查询飞猪现价…', meta: '' })
  try {
    const { stats } = await api.pollRealFlights()
    const failed = stats.failed || 0
    if (failed > 0 && failed >= stats.queries) {
      pushFeed({
        kind: 'error',
        title: '真实巡检失败：数据源暂时不可用（已自动重试）',
        meta: '稍后再点或等后台自动巡检',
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
    if (msg.type === 'watch_log' || msg.type === 'strategy_proposal' || msg.type === 'ai_action' || msg.type === 'ai_watch') {
      const log = msg.log || null
      if (log) {
        pushFeed({
          kind: 'info',
          title: `AI 值守：${watchActionLabel(log.action)}`,
          meta: `${log.summary || ''}`.slice(0, 160),
        })
      }
      if (rightTab.value === 'ai') refreshAI()
    }
  })
  offStatus = onWSStatus((ok) => (wsOk.value = ok))
}

async function enter() {
  await Promise.all([
    refreshOrders(),
    refreshReceipts(),
    refreshPolls(),
    refreshHealth(),
    refreshAI(),
    refreshOutbox(),
  ])
  bindWS()
  authed.value = true
  connectWS({ adminToken: getAdminToken() })
}

async function submitLogin() {
  const token = tokenInput.value.trim()
  if (!token) return
  loginBusy.value = true
  loginError.value = ''
  try {
    // 先用口令（+可选 TOTP 动态码）换取 12 小时短期会话令牌，再访问管理员接口
    const loginRes = await adminLogin(token, totpInput.value.trim())
    const sessionToken = loginRes.admin_session_token
    setAdminToken(sessionToken)
    await enter()
    try {
      if (rememberToken.value) {
        localStorage.setItem('ww_admin_token', sessionToken)
        localStorage.removeItem('w4u_admin_token')
      } else {
        // 默认只保存在当前标签页会话，避免公共电脑长期留存管理员会话
        sessionStorage.setItem('ww_admin_token', sessionToken)
        localStorage.removeItem('ww_admin_token')
        localStorage.removeItem('w4u_admin_token')
      }
    } catch {
      /* 隐私模式可能不可写，忽略 */
    }
    tokenInput.value = ''
    totpInput.value = ''
  } catch (e) {
    setAdminToken('')
    authed.value = false
    closeWS()
    loginError.value =
      e.status === 401 ? e.message || '口令或动态码不对，再试一次' : e.message || '连接失败'
  } finally {
    loginBusy.value = false
  }
}

async function logout() {
  try {
    await adminLogout()
  } catch {
    /* 离线/网络失败仍清理本地登录态；服务端会话自然过期 */
  }
  closeWS()
  setAdminToken('')
  try {
    localStorage.removeItem('ww_admin_token')
    localStorage.removeItem('w4u_admin_token')
    sessionStorage.removeItem('ww_admin_token')
  } catch {
    /* ignore */
  }
  authed.value = false
  orders.value = []
  receipts.value = []
  polls.value = []
  health.value = null
  auditResult.value = null
  outboxDeliveries.value = []
  outboxStats.value = null
  orderSearch.value = ''
  orderStatusFilter.value = ''
  clearOrderDetails()
  feed.splice(0)
}

onMounted(async () => {
  let saved = ''
  try {
    saved =
      sessionStorage.getItem('ww_admin_token') ||
      localStorage.getItem('ww_admin_token') ||
      localStorage.getItem('w4u_admin_token') ||
      ''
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
    try {
      sessionStorage.removeItem('ww_admin_token')
      localStorage.removeItem('ww_admin_token')
      localStorage.removeItem('w4u_admin_token')
    } catch {
      /* ignore */
    }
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
        <img class="logo" src="/icon.svg" alt="" width="40" height="40" />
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
      <label class="login-label" for="admin-totp">动态口令（可选）</label>
      <input
        id="admin-totp"
        v-model="totpInput"
        type="text"
        inputmode="numeric"
        autocomplete="one-time-code"
        maxlength="6"
        placeholder="启用 ADMIN_TOTP_SECRET 时输入 6 位动态码"
        @keyup.enter="submitLogin"
      />
      <p v-if="loginError" class="login-error">{{ loginError }}</p>
      <label class="remember-row">
        <input v-model="rememberToken" type="checkbox" />
        <span>在本机记住会话（12 小时有效，仅私人电脑勾选）</span>
      </label>
      <button class="btn primary block" :disabled="loginBusy || !tokenInput.trim()" @click="submitLogin">
        {{ loginBusy ? '正在验证…' : '进入管理员端' }}
      </button>
      <p class="login-hint">管理员口令由部署时配置；登录后颁发 12 小时短期会话令牌</p>
      <p class="login-hint">普通用户请走 <a href="/u">用户端 →</a></p>
    </div>
  </div>

  <!-- 已登录：管理员工作台 -->
  <div v-else class="b-page">
    <header class="b-head">
      <div class="b-brand">
        <img class="logo" src="/icon.svg" alt="" width="40" height="40" />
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

    <section class="ops-bar">
      <span class="ops-label">快捷操作</span>
      <div class="ops-btns">
        <button
          class="chip-btn accent"
          title="立即查询当前所有真实委托航线的最新飞猪价格（后台也会定期自动巡检）"
          @click="pollRealFlights"
        >立即巡检真实票价</button>
      </div>
    </section>

    <main class="b-grid">
      <section class="panel b-col">
        <div class="col-head">
          <h2>蹲守任务</h2>
          <span class="count">{{ filteredOrders.length }}/{{ ordersTotal || orders.length }}</span>
        </div>
        <div class="order-filters">
          <input
            v-model.trim="orderSearch"
            class="filter-input"
            data-testid="order-search"
            type="search"
            placeholder="搜索目标 / 用户 / 编号"
          />
          <select v-model="orderStatusFilter" class="filter-select">
            <option value="">全部状态</option>
            <option value="watching">盯着中</option>
            <option value="triggered">等你确认</option>
            <option value="awaiting_payment">待付款</option>
            <option value="executed">已订好</option>
            <option value="draft">待确认</option>
            <option value="cancelled">已取消</option>
            <option value="expired">已到期</option>
          </select>
        </div>
        <div v-if="!orders.length" class="empty">还没有任务。请用户到手机端说一句或点「选条件，盯真实机票」创建委托。</div>
        <div v-else-if="!filteredOrders.length" class="empty">没有匹配当前搜索/状态的任务</div>
        <AdminOrderCard
          v-for="o in filteredOrders"
          :key="o.id"
          :order="o"
          :expanded="expandedOrder === o.id"
          :receipts="receiptsByOrder[o.id] || []"
          :loading-receipts="loadingReceipts === o.id"
          @toggle="toggleOrderDetail"
          @cancel="cancelOrder"
        />
        <button
          v-if="orders.length < ordersTotal"
          class="more-btn"
          :disabled="orderLoadingMore"
          @click="loadMoreOrders"
        >{{ orderLoadingMore ? '加载中…' : `加载更多（已显示 ${orders.length}/${ordersTotal}）` }}</button>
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
            <button class="tab-btn" :class="{ active: rightTab === 'outbox' }" @click="rightTab = 'outbox'; refreshOutbox()">通知队列</button>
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
              {{ receiptSummary(r, 'admin') }}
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
            <div><span>总 Token</span><b>{{ formatTokens(aiStats.tokens && aiStats.tokens.total_tokens) }}</b></div>
            <div><span>估算成本</span><b>{{ aiCostLabel(aiStats) }}</b></div>
          </div>
          <div v-if="aiOps" class="ai-stats-grid">
            <div><span>降级率</span><b>{{ aiPercent(aiOps.audit.fallback_rate) }}</b></div>
            <div><span>云端占比</span><b>{{ aiPercent(aiOps.audit.cloud_share) }}</b></div>
            <div><span>延迟 P95</span><b>{{ (aiOps.audit.latency_ms && aiOps.audit.latency_ms.p95) || 0 }} ms</b></div>
            <div><span>智能体运行</span><b>{{ aiOps.agent.total_runs }}</b></div>
            <div><span>待确认方案</span><b>{{ aiOps.agent.pending_proposals }}</b></div>
            <div><span>方案确认率</span><b>{{ aiOps.agent.proposal_feedback ? aiPercent(aiOps.agent.proposal_feedback.confirmation_rate) : '—' }}</b></div>
            <div><span>澄清追问</span><b>{{ aiOps.agent.clarification_runs || 0 }}</b></div>
            <div><span>护栏拦截</span><b>{{ aiOps.agent.guardrail_blocked }}</b></div>
            <div><span>每日 Token 上限</span><b>{{ (aiOps.quota && aiOps.quota.daily_cloud_token_limit > 0) ? formatTokens(aiOps.quota.daily_cloud_token_limit) : '不限' }}</b></div>
          </div>
          <div v-if="aiOps && aiOps.dominance" class="ai-stats-grid" data-testid="admin-ai-dominance">
            <div><span>AI 主导率（内部口径）</span><b>{{ aiPercent(aiOps.dominance.composite_rate) }}</b></div>
            <div><span>AI 值守决策占比</span><b>{{ aiPercent(aiOps.dominance.components && aiOps.dominance.components.watch_decision_share) }}</b></div>
            <div><span>助手代办授权率</span><b>{{ aiPercent(aiOps.dominance.components && aiOps.dominance.components.assist_autonomy_share) }}</b></div>
            <div><span>AI 触达委托率</span><b>{{ aiPercent(aiOps.dominance.components && aiOps.dominance.components.ai_touch_share) }}</b></div>
            <div><span>策略采纳率</span><b>{{ aiPercent(aiOps.dominance.components && aiOps.dominance.components.proposal_acceptance_rate) }}</b></div>
            <div><span>AI 代办覆盖率</span><b>{{ aiPercent(aiOps.dominance.components && aiOps.dominance.components.auto_action_coverage) }}</b></div>
            <div><span>AI 主导等级</span><b>{{ aiOps.dominance.level || 'no_data' }}</b></div>
          </div>
          <div v-if="aiWatchRoom && aiWatchRoom.stats" class="watch-room" data-testid="admin-ai-watch-room">
            <div class="watch-room-title">🛰️ AI 值守室（事件驱动主理）</div>
            <div class="ai-stats-grid">
              <div v-if="aiWatchRoom.dominance"><span>AI 主导率</span><b>{{ aiPercent(aiWatchRoom.dominance.composite_rate) }}</b></div>
              <div><span>值守回合</span><b>{{ aiWatchRoom.stats.total_rounds }}</b></div>
              <div><span>静默观察</span><b>{{ aiWatchRoom.stats.silent_rounds }}</b></div>
              <div><span>主动提醒</span><b>{{ aiWatchRoom.stats.notify_rounds }}</b></div>
              <div><span>策略建议</span><b>{{ aiWatchRoom.stats.strategy_rounds }}</b></div>
              <div><span>待确认策略</span><b>{{ (aiWatchRoom.stats.strategy_proposals && aiWatchRoom.stats.strategy_proposals.pending) || 0 }}</b></div>
              <div><span>策略采纳率</span><b>{{ aiPercent(aiWatchRoom.stats.strategy_proposals && aiWatchRoom.stats.strategy_proposals.acceptance_rate) }}</b></div>
              <div><span>可逆小代办</span><b>{{ (aiWatchRoom.stats.auto_actions && aiWatchRoom.stats.auto_actions.total) || 0 }}</b></div>
              <div><span>已撤销</span><b>{{ (aiWatchRoom.stats.auto_actions && aiWatchRoom.stats.auto_actions.undone) || 0 }}</b></div>
              <div><span>云端/本地回合</span><b>{{ (aiWatchRoom.stats.by_mode && aiWatchRoom.stats.by_mode.cloud) || 0 }} / {{ (aiWatchRoom.stats.by_mode && aiWatchRoom.stats.by_mode.local) || 0 }}</b></div>
            </div>
            <div v-if="(aiWatchRoom.logs || []).length" class="watch-room-list">
              <div class="watch-room-sub">最近值守回合</div>
              <div v-for="log in aiWatchRoom.logs.slice(0, 12)" :key="log.id" class="ai-inv-row">
                <div class="ai-inv-top">
                  <b>#{{ log.order_id || '—' }} · {{ log.action_label || watchActionLabel(log.action) }}</b>
                  <span class="ai-mode-tag" :class="log.mode">{{ aiModeLabel(log.mode || (log.detail && log.detail.mode)) }}</span>
                  <span class="ts">{{ log.created_at_local }}</span>
                </div>
                <div class="ai-inv-line">{{ log.summary }}</div>
                <div class="ai-inv-meta"><span>触发：{{ log.trigger }}</span><span>依据：{{ (log.reason || '').slice(0, 80) }}</span></div>
              </div>
            </div>
            <div v-if="(aiWatchRoom.proposals || []).length" class="watch-room-list">
              <div class="watch-room-sub">最近策略建议</div>
              <div v-for="p in aiWatchRoom.proposals.slice(0, 8)" :key="p.id" class="ai-inv-row">
                <div class="ai-inv-top">
                  <b>#{{ p.order_id }} · {{ p.title }}</b>
                  <span class="ai-mode-tag">{{ p.status }}</span>
                  <span class="ts">{{ p.created_at_local }}</span>
                </div>
                <div class="ai-inv-line">{{ p.summary }}</div>
              </div>
            </div>
            <div v-if="(aiWatchRoom.auto_actions || []).length" class="watch-room-list">
              <div class="watch-room-sub">最近可逆小代办</div>
              <div v-for="a in aiWatchRoom.auto_actions.slice(0, 8)" :key="a.id" class="ai-inv-row">
                <div class="ai-inv-top">
                  <b>#{{ a.order_id || '—' }} · {{ a.title }}</b>
                  <span class="ai-mode-tag" :class="a.status === 'undone' ? 'fallback' : 'local'">{{ a.status === 'undone' ? '已撤销' : '已完成' }}</span>
                  <span class="ts">{{ a.created_at_local }}</span>
                </div>
                <div class="ai-inv-line">{{ a.summary }}</div>
              </div>
            </div>
          </div>
          <div v-if="aiStats && aiStats.cost && aiStats.cost.configured === false" class="health-meta">
            Token 用量来自云端模型返回的 usage；未配置每百万 token 单价（AI_PRICE_PROMPT_PER_MTOK / AI_PRICE_COMPLETION_PER_MTOK），因此不估算金额。
          </div>
          <div v-if="aiOps && (aiOps.agent.top_tools || []).length" class="health-meta">
            智能体常用工具：
            <span v-for="t in aiOps.agent.top_tools" :key="t.name">{{ t.label }} ×{{ t.count }}　</span>
          </div>
          <div v-if="aiStats && aiStats.by_day && aiStats.by_day.length" class="health-meta">
            近 {{ aiStats.by_day.length }} 日调用：
            <span v-for="d in aiStats.by_day" :key="d.date">{{ d.date.slice(5) }} {{ d.total }} 次（云端 {{ d.cloud }} / 本地 {{ d.local }} / 降级 {{ d.fallback }}）　</span>
          </div>
          <div v-if="!aiInvocations.length" class="empty">还没有 AI 调用记录。到用户端试试「AI 帮填」「AI 智能体」或「AI 时机预测」。</div>
          <div v-for="inv in aiInvocations" :key="inv.id" class="ai-inv-row">
            <div class="ai-inv-top">
              <b>{{ aiPurposeLabel(inv.purpose) }}</b>
              <span class="ai-mode-tag" :class="inv.mode">{{ aiModeLabel(inv.mode) }} · {{ inv.provider }}{{ inv.model ? ' / ' + inv.model : '' }}</span>
              <span class="ts">{{ inv.created_at_local }}</span>
            </div>
            <div class="ai-inv-line">输入：{{ inv.input_summary || '—' }}</div>
            <div class="ai-inv-line">输出：{{ inv.output_summary || '—' }}</div>
            <div v-if="agentStepsText(inv.detail)" class="ai-inv-line">
              工具轨迹：{{ agentStepsText(inv.detail) }}
            </div>
            <div class="ai-inv-meta">
              <span>{{ inv.latency_ms }} ms</span>
              <span v-if="inv.tokens && inv.tokens.total_tokens">tokens {{ inv.tokens.total_tokens }}（入 {{ inv.tokens.prompt_tokens }} / 出 {{ inv.tokens.completion_tokens }}）</span>
              <span v-if="inv.order_id">委托 #{{ inv.order_id }}</span>
              <span v-if="inv.checks_passed === false" class="bad">护栏未通过</span>
              <span v-else-if="inv.checks_passed === true" class="ok">护栏通过</span>
              <span v-if="inv.adopted === true" class="ok">已被采纳</span>
            </div>
          </div>
        </template>
        <template v-else-if="rightTab === 'outbox'">
          <div class="health-meta">
            外部通知（Webhook / 飞书应用私聊）失败会持久化到 outbox 并按指数退避自动重试；超过最大次数标记 dead，不会阻塞站内通知与主链路。
          </div>
          <div v-if="outboxStats" class="ai-stats-grid">
            <div><span>待重试</span><b>{{ outboxStats.pending }}</b></div>
            <div><span>已送达</span><b>{{ outboxStats.sent }}</b></div>
            <div><span>已放弃</span><b>{{ outboxStats.dead }}</b></div>
          </div>
          <div class="audit-bar">
            <button class="chip-btn" :disabled="outboxBusy" @click="retryOutbox">
              {{ outboxBusy ? '重试中…' : '立即重试到期通知' }}
            </button>
          </div>
          <div v-if="!outboxDeliveries.length" class="empty">暂无失败通知，所有外部推送都正常。</div>
          <div v-for="d in outboxDeliveries" :key="d.id" class="outbox-row">
            <div class="ai-inv-top">
              <b>#{{ d.id }} {{ d.channel === 'feishu_app' ? '飞书私聊' : 'Webhook' }} · {{ d.kind }}</b>
              <span class="ai-mode-tag" :class="{ dead: d.status === 'dead' }">{{ d.status }}</span>
              <span class="ts">{{ d.created_at_local }}</span>
            </div>
            <div class="ai-inv-line">目标：{{ d.target }}</div>
            <div class="ai-inv-meta">
              <span>尝试 {{ d.attempts }}/{{ d.max_attempts }}</span>
              <span v-if="d.next_attempt_at_local">下次重试 {{ d.next_attempt_at_local }}</span>
              <span v-if="d.sent_at_local">送达 {{ d.sent_at_local }}</span>
            </div>
            <div v-if="d.last_error" class="health-err">最近错误：{{ d.last_error }}</div>
          </div>
        </template>
        <template v-else>
          <div class="health-meta">
            <span v-if="health && !health.enabled">健康度开关已关闭（仅展示，不参与熔断）</span>
            <span v-else-if="health && !health.real_flight_enabled">真实盯票未启用（配置 REAL_FLIGHT_ENABLED=true 后生效）</span>
            <span v-else>真实巡检按周期自动记录成功/失败/耗时；异常自动熔断降级，不影响已盯守任务与站内通知。</span>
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
.remember-row {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  color: var(--text-3);
  margin: -2px 0 12px;
  cursor: pointer;
}
.remember-row input { width: auto; margin: 0; padding: 0; background: initial; border: none; }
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

.ops-bar {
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
.ops-label { font-size: 12.5px; color: var(--text-3); font-weight: 600; flex: none; }
.ops-btns { display: flex; flex-wrap: wrap; gap: 8px; flex: 1; }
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
.col-tabs { margin-left: auto; display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 4px; background: var(--bg-soft); padding: 2px; border-radius: 8px; }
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
.order-filters { display: flex; gap: 6px; margin-bottom: 8px; }
.filter-input {
  flex: 1;
  min-width: 0;
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 6px 8px;
  font-size: 12px;
  outline: none;
}
.filter-input:focus { border-color: var(--primary); background: #fff; }
.filter-select {
  max-width: 104px;
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 5px 6px;
  font-size: 12px;
  color: var(--text-2);
  outline: none;
}
.more-btn {
  width: 100%;
  margin-top: 6px;
  padding: 7px;
  border-radius: 8px;
  background: var(--bg);
  color: var(--text-2);
  font-size: 12px;
}
.more-btn:hover:not(:disabled) { background: var(--primary-soft); color: var(--primary); }
.outbox-row { padding: 9px 2px; border-bottom: 1px solid var(--line); font-size: 12px; }
.ai-mode-tag.dead { background: var(--red-soft); color: var(--red); }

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
.watch-room { border: 1px solid #dbe6ff; background: #f7f9ff; border-radius: 12px; padding: 10px; margin-bottom: 10px; }
.watch-room-title { font-size: 13px; font-weight: 700; color: #1e3a8a; margin-bottom: 8px; }
.watch-room-sub { font-size: 11.5px; font-weight: 700; color: var(--text-2); margin: 8px 0 2px; }
.watch-room-list { max-height: 260px; overflow: auto; }

.foot-note { text-align: center; font-size: 12px; color: var(--text-3); margin-top: 18px; }

@media (max-width: 1100px) {
  .b-grid { grid-template-columns: 1fr; }
  .b-col { max-height: none; }
}
</style>
