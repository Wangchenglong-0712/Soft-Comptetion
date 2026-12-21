<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api, ensureUser, getUserCreds, resetUserIdentity } from '../api'
import { connectWS, onWSMessage, onWSStatus } from '../ws'
import StatusBadge from '../components/StatusBadge.vue'
import DecisionCardItem from '../components/DecisionCardItem.vue'
import PriceTrendChart from '../components/PriceTrendChart.vue'

const wsOk = ref(false)
const orders = ref([])
const cards = ref([])
const toast = ref('')
const notifyPerm = ref('default') // default | granted | denied | unsupported
let offMsg = null
let offStatus = null
let pollTimer = null
let offVisibility = null

// 用户端身份：首次打开自动匿名注册（user_id + user_secret 存 localStorage），
// 只看/只操作自己的委托与决策卡；不需要管理员口令，也不需要登录
const userId = ref('')

// 新建委托弹层
const sheetOpen = ref(false)
const draftText = ref('')
const parsedSpec = ref(null)
const parsing = ref(false)
const submitting = ref(false)
const parseError = ref('')
const createError = ref('')

// 一句话改委托弹层
const editOrder = ref(null)
const editText = ref('')
const editBusy = ref(false)
const editError = ref('')

const EXAMPLES = [
  '帮我盯后天福州到成都的特价机票，800 以内，一张，出现先问我',
  '帮我盯下周福州到成都的机票，哪天便宜哪天走，直飞，经济舱，预算 800，一张',
  '帮我盯福州到成都的往返机票，预算 1000，去程 2 月 14 日，回程 2 月 21 日，各一张',
  '帮我盯 2 月 14 日 MU5108 福州到成都的晚班机票，预算 800，两张，2 月 10 日前有效',
]

const EDIT_EXAMPLES = ['预算改成 700', '改到后天出发', '改成两张', '只要直飞', '改到 3 月 1 日到 5 日之间']

const ACTIVE = ['draft', 'watching', 'triggered', 'awaiting_payment']
const CAN_CANCEL = ['draft', 'watching', 'triggered', 'awaiting_payment']
const CAN_EDIT = ['draft', 'watching']
const pendingCards = computed(() => cards.value.filter((c) => c.status === 'pending'))
const pastCards = computed(() => cards.value.filter((c) => c.status !== 'pending'))
const activeOrders = computed(() => orders.value.filter((o) => ACTIVE.includes(o.status)))
const finishedOrders = computed(() => orders.value.filter((o) => !ACTIVE.includes(o.status)))
const payOrders = computed(() =>
  orders.value.filter((o) => o.status === 'awaiting_payment' && o.payment)
)

// 历史提醒（已确认/已拒绝/已过期）：默认展示最近 3 条，可展开全部
const showAllHistory = ref(false)
const visiblePastCards = computed(() =>
  showAllHistory.value ? pastCards.value : pastCards.value.slice(0, 3)
)

// 每条委托的回执时间线与价格走势（按需加载、展开即刷新）
const expandedOrder = ref(null)
const receiptsByOrder = ref({})
const auditByOrder = ref({})
const loadingReceipts = ref(null)
const expandedTrend = ref(null)
const trendsByOrder = ref({})
const loadingTrend = ref(null)

// 用户使用手册弹窗
const manualOpen = ref(false)

// 「我的数据」：导出 JSON 审计包 / 彻底删除（二次确认）
const dataSheetOpen = ref(false)
const dataBusy = ref('')
const deleteArmed = ref(false)

// 等待体检 / What-if（机票单：未命中归因 + 条件松弛模拟；确认后才调用改单接口）
const insightOrder = ref(null)
const insightByOrder = ref({})
const insightLoading = ref(false)
const insightError = ref('')
const insightAdopting = ref('')
const activeInsight = computed(() =>
  insightOrder.value ? insightByOrder.value[insightOrder.value.id] || null : null
)

// 出行提醒助手（已成交机票单：乘机必备清单 + 定时提醒）
const remindersByOrder = ref({})
const reminderOrder = ref(null)
const reminderLoading = ref(false)
const reminderBusyItem = ref(null)
const addingReminder = ref(false)
const newReminderTitle = ref('')
const reminderPending = new Set()
const REMINDER_CATEGORY_ORDER = ['document', 'electronics', 'luggage', 'health', 'weather', 'other']

const activeReminder = computed(() =>
  reminderOrder.value ? remindersByOrder.value[reminderOrder.value.id] || null : null
)
const reminderProgress = computed(() => {
  const r = activeReminder.value
  if (!r || !r.total) return 0
  return Math.round((r.done / r.total) * 100)
})
const reminderGroups = computed(() => {
  const r = activeReminder.value
  if (!r) return []
  const groups = new Map()
  for (const item of r.items || []) {
    const key = item.category || 'other'
    if (!groups.has(key)) {
      groups.set(key, { category: key, label: item.category_label || '其他', items: [] })
    }
    groups.get(key).items.push(item)
  }
  return [...groups.values()].sort(
    (a, b) => REMINDER_CATEGORY_ORDER.indexOf(a.category) - REMINDER_CATEGORY_ORDER.indexOf(b.category)
  )
})
// 首页提醒条：最近一趟已成交机票行程（清单进度 + 天气）
const tripBanner = computed(() => {
  let best = null
  for (const o of orders.value) {
    if (o.status !== 'executed' || o.category !== 'flight') continue
    const r = remindersByOrder.value[o.id]
    if (!r || r.days_left == null || r.days_left < 0) continue
    if (!best || r.days_left < best.days_left) {
      best = {
        order: o,
        days_left: r.days_left,
        trip_date: r.next_trip_date,
        label: r.next_trip_label,
        done: r.done,
        total: r.total,
        weather: r.weather,
      }
    }
  }
  return best
})

function tripDaysText(days) {
  if (days === 0) return '今天出发'
  if (days === 1) return '明天出发'
  return `还有 ${days} 天出发`
}

async function refresh() {
  if (!userId.value) return
  try {
    const [o, c] = await Promise.all([api.listOrders(userId.value), api.listCards(userId.value)])
    orders.value = o.orders
    cards.value = c.cards
    prefetchReminders(o.orders)
    if (expandedOrder.value) await loadReceipts(expandedOrder.value)
    if (expandedTrend.value) await loadTrend(expandedTrend.value)
  } catch {
    /* 网络抖动时保留旧数据；WS 重连/轮询会再次刷新 */
  }
}

async function loadReminders(orderId, opts = {}) {
  if (!opts.force && remindersByOrder.value[orderId]) return remindersByOrder.value[orderId]
  try {
    const { reminder } = await api.getReminders(orderId)
    remindersByOrder.value = { ...remindersByOrder.value, [orderId]: reminder }
    return reminder
  } catch (e) {
    if (!opts.silent) showToast(e.message || '提醒清单加载失败')
    return null
  }
}

function prefetchReminders(list) {
  for (const o of list || []) {
    if (o.status !== 'executed' || o.category !== 'flight') continue
    if (remindersByOrder.value[o.id] || reminderPending.has(o.id)) continue
    reminderPending.add(o.id)
    loadReminders(o.id, { silent: true }).finally(() => reminderPending.delete(o.id))
  }
}

async function openReminders(order) {
  reminderOrder.value = order
  newReminderTitle.value = ''
  reminderLoading.value = true
  try {
    await loadReminders(order.id, { force: true })
  } finally {
    reminderLoading.value = false
  }
}

function closeReminders() {
  reminderOrder.value = null
}

async function toggleReminderItem(item) {
  const order = reminderOrder.value
  if (!order || reminderBusyItem.value) return
  reminderBusyItem.value = item.id
  try {
    const { reminder } = await api.updateReminderItem(order.id, item.id, !item.done)
    remindersByOrder.value = { ...remindersByOrder.value, [order.id]: reminder }
  } catch (e) {
    showToast(e.message || '更新失败')
  } finally {
    reminderBusyItem.value = null
  }
}

async function addReminderItem() {
  const order = reminderOrder.value
  const title = newReminderTitle.value.trim()
  if (!order || !title || addingReminder.value) return
  addingReminder.value = true
  try {
    const { reminder } = await api.addReminderItem(order.id, title)
    remindersByOrder.value = { ...remindersByOrder.value, [order.id]: reminder }
    newReminderTitle.value = ''
  } catch (e) {
    showToast(e.message || '添加失败')
  } finally {
    addingReminder.value = false
  }
}

async function deleteReminderItem(item) {
  const order = reminderOrder.value
  if (!order || reminderBusyItem.value) return
  reminderBusyItem.value = item.id
  try {
    const { reminder } = await api.deleteReminderItem(order.id, item.id)
    remindersByOrder.value = { ...remindersByOrder.value, [order.id]: reminder }
  } catch (e) {
    showToast(e.message || '删除失败')
  } finally {
    reminderBusyItem.value = null
  }
}

async function loadTrend(orderId) {
  loadingTrend.value = orderId
  try {
    const { trend } = await api.priceTrend(orderId)
    trendsByOrder.value = { ...trendsByOrder.value, [orderId]: trend }
  } catch (e) {
    showToast(e.message || '价格走势加载失败')
  } finally {
    if (loadingTrend.value === orderId) loadingTrend.value = null
  }
}

async function toggleTrend(order) {
  if (expandedTrend.value === order.id) {
    expandedTrend.value = null
    return
  }
  expandedTrend.value = order.id
  await loadTrend(order.id)
}

async function loadReceipts(orderId) {
  loadingReceipts.value = orderId
  try {
    const { receipts } = await api.orderReceipts(orderId)
    receiptsByOrder.value = { ...receiptsByOrder.value, [orderId]: receipts }
    try {
      const verification = await api.verifyOrderReceipts(orderId)
      auditByOrder.value = { ...auditByOrder.value, [orderId]: verification }
    } catch {
      /* 审计链校验失败不阻塞回执展示；下次展开会重试 */
    }
  } catch (e) {
    showToast(e.message || '回执加载失败')
  } finally {
    if (loadingReceipts.value === orderId) loadingReceipts.value = null
  }
}

async function openInsight(order) {
  insightOrder.value = order
  insightLoading.value = true
  insightError.value = ''
  try {
    const report = await api.orderInsights(order.id)
    insightByOrder.value = { ...insightByOrder.value, [order.id]: report }
  } catch (e) {
    insightError.value = e.message || '等待体检加载失败'
  } finally {
    insightLoading.value = false
  }
}

function closeInsight() {
  if (insightAdopting.value) return
  insightOrder.value = null
}

function blockedRules(report) {
  if (!report || !report.attribution || !report.attribution.rules) return []
  return Object.values(report.attribution.rules).filter((r) => r.blocked_count > 0)
}

async function adoptInsight(s) {
  const order = insightOrder.value
  const report = activeInsight.value
  if (!order || !s.applicable || insightAdopting.value) return
  const ok = window.confirm(
    `确定采纳「${s.title}」吗？\n${s.description}\n\n` +
      `${report ? report.disclaimer : ''}\n\n确认后才会修改委托条件，AI 不会自动改单。`
  )
  if (!ok) return
  insightAdopting.value = s.id
  try {
    const { order: updated, changes } = await api.updateOrder(order.id, s.apply_text, s.patch)
    showToast(`已采纳建议：${formatChanges(changes)}`)
    insightOrder.value = updated
    const next = await api.orderInsights(order.id)
    insightByOrder.value = { ...insightByOrder.value, [order.id]: next }
    await refresh()
  } catch (e) {
    showToast(e.message || '采纳失败')
  } finally {
    insightAdopting.value = ''
  }
}

function openManual() {
  manualOpen.value = true
}

function closeManual() {
  manualOpen.value = false
}

function onManualKeydown(event) {
  if (event.key === 'Escape' && manualOpen.value) closeManual()
}

function openDataSheet() {
  deleteArmed.value = false
  dataSheetOpen.value = true
}

function closeDataSheet() {
  if (dataBusy.value) return
  dataSheetOpen.value = false
  deleteArmed.value = false
}

async function exportMyData() {
  if (dataBusy.value) return
  dataBusy.value = 'export'
  try {
    const pkg = await api.downloadMyData()
    showToast(`审计包已导出（${pkg.data.orders.length} 条委托 · ${pkg.data.receipts.length} 条回执）`)
  } catch (e) {
    showToast(e.message || '导出失败')
  } finally {
    dataBusy.value = ''
  }
}

async function deleteMyData() {
  if (dataBusy.value) return
  dataBusy.value = 'delete'
  try {
    const res = await api.deleteMyData()
    resetUserIdentity()
    const creds = await ensureUser()
    userId.value = creds.userId
    receiptsByOrder.value = {}
    auditByOrder.value = {}
    remindersByOrder.value = {}
    trendsByOrder.value = {}
    expandedOrder.value = null
    expandedTrend.value = null
    deleteArmed.value = false
    dataSheetOpen.value = false
    connectWS({ userId: creds.userId, userSecret: creds.userSecret })
    showToast(`已删除 ${res.deleted.orders} 条委托及全部记录，并生成新的匿名身份`)
    await refresh()
  } catch (e) {
    showToast(e.message || '删除失败')
  } finally {
    dataBusy.value = ''
  }
}

async function toggleReceipts(order) {
  if (expandedOrder.value === order.id) {
    expandedOrder.value = null
    return
  }
  expandedOrder.value = order.id
  if (!receiptsByOrder.value[order.id]) await loadReceipts(order.id)
}

async function addToCalendar(order) {
  try {
    await api.downloadCalendar(order.id)
    showToast('日历文件已下载，打开即可加入日历')
  } catch (e) {
    showToast(e.message || '日历下载失败')
  }
}

function receiptSummary(r) {
  const d = r.detail || {}
  switch (r.action) {
    case 'created':
      return `创建委托：「${d.input || ''}」`
    case 'activated':
      return '已开始帮你盯'
    case 'matched':
      return `蹲到了${(d.reasons || []).length ? '：' + d.reasons.join('；') : ''}`
    case 'confirmed':
      return '你确认了这次提醒'
    case 'price_locked':
      return `已锁价 ¥${d.price} × ${d.quantity}，请到飞猪官方页面付款（AI 不代付）`
    case 'payment_confirmed':
      return `已确认付款 · ${d.quantity} 张 · 共 ¥${d.total_price}`
    case 'payment_abandoned':
      return '这次没付款，继续帮你盯'
    case 'executed':
      if (d.mode === 'booking_link') {
        return `已锁价 ¥${d.price} × ${d.quantity}，等你到官方页面付款`
      }
      return `官方渠道已下单：${d.order_no} · 总价 ¥${d.total_price}`
    case 'updated':
      if (d.source === 'user_edit') return '按你说的改了委托条件'
      return `数量 ${d.quantity_before} → ${d.quantity_after}（${d.reason || '自动更新'}）`
    case 'rejected':
      return '这次不要，继续蹲守'
    case 'expired':
      return '有效期到，自动结束'
    case 'blocked':
      return '已替你拦下不合规报价'
    case 'cancelled':
      return '已取消委托'
    case 'card_expired':
      return '确认超时，已自动释放继续蹲守'
    case 'execution_failed':
      return `下单没成功，已回蹲守：${d.reason || ''}`
    case 'trip_reminder':
      return d.title ? `出行提醒已推送：${d.title}` : '出行提醒已推送'
    case 'data_deleted':
      return '已按你的要求清理全部数据'
    default:
      return ''
  }
}

function showToast(text) {
  toast.value = text
  setTimeout(() => (toast.value = ''), 5000)
}

function detectNotifyPerm() {
  if (typeof window === 'undefined' || !('Notification' in window)) return 'unsupported'
  return window.Notification.permission || 'default'
}

async function enableNotify() {
  if (notifyPerm.value === 'unsupported' || !('Notification' in window)) {
    showToast('当前访问方式不支持系统通知（HTTPS 下可用），页面打开时仍会提醒你')
    return
  }
  try {
    const perm = await window.Notification.requestPermission()
    notifyPerm.value = perm
    showToast(
      perm === 'granted' ? '已开启系统通知，蹲到票会弹通知' : '未授权系统通知，仍会在页面内提醒你'
    )
  } catch {
    notifyPerm.value = 'unsupported'
    showToast('浏览器不支持开启系统通知，仍会在页面内提醒你')
  }
}

// 在用户点击的同步阶段请求权限（部分浏览器要求用户手势）
function requestNotifyOnGesture() {
  if (notifyPerm.value !== 'default' || !('Notification' in window)) return
  try {
    window.Notification.requestPermission().then((perm) => (notifyPerm.value = perm))
  } catch {
    /* 忽略：仍可用页面内提醒 */
  }
}

function notify(title, body) {
  if (typeof window !== 'undefined' && 'Notification' in window && Notification.permission === 'granted') {
    try {
      new Notification(title, { body })
    } catch {
      /* 部分浏览器（如 iOS 主屏模式）限制构造 Notification，忽略 */
    }
  }
}

function formatDate(dateStr) {
  if (!dateStr) return ''
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(dateStr))
  return m ? `${Number(m[2])}月${Number(m[3])}日` : String(dateStr)
}

const TIME_LABEL = { 早: '早班', 午: '中午', 晚: '晚班' }
const CABIN_LABEL = { economy: '经济舱', business: '商务舱', first: '头等舱' }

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
  if (o.quantity != null) parts.push(`${o.quantity} 张`)
  if (o.budget_max != null) parts.push(`预算 ¥${o.budget_max} 以内`)
  return parts.join(' · ')
}

function specWhen(spec) {
  const c = spec.conditions || {}
  if (c.round_trip === '1') return `去 ${formatDate(c.date)} · 回 ${formatDate(c.back_date)}`
  if (c.date_start && c.date_end) return `${formatDate(c.date_start)}–${formatDate(c.date_end)} 任一天`
  if (c.date) return formatDate(c.date)
  return '不限'
}

function specPrefs(spec) {
  const joined = prefParts(spec.conditions || {}).join(' · ')
  return joined || '不限'
}

/* ---------- 新建委托 ---------- */

function openSheet() {
  parsedSpec.value = null
  parseError.value = ''
  createError.value = ''
  sheetOpen.value = true
}

function closeSheet() {
  sheetOpen.value = false
}

async function parseDraft() {
  if (!draftText.value.trim()) return
  parsing.value = true
  parseError.value = ''
  parsedSpec.value = null
  try {
    parsedSpec.value = (await api.parseOrder(draftText.value)).spec
  } catch (e) {
    parseError.value = e.message
  } finally {
    parsing.value = false
  }
}

async function submitOrder() {
  if (!parsedSpec.value) return
  requestNotifyOnGesture()
  submitting.value = true
  createError.value = ''
  try {
    const spec = { ...parsedSpec.value, user_id: userId.value }
    const { order } = await api.createOrder(spec)
    await api.activateOrder(order.id)
    sheetOpen.value = false
    draftText.value = ''
    parsedSpec.value = null
    showToast('好，开始帮你盯了')
    await refresh()
  } catch (e) {
    createError.value = e.message
  } finally {
    submitting.value = false
  }
}

/* ---------- 决策卡确认 / 拒绝 ---------- */

async function onConfirm(card) {
  try {
    const { booking } = await api.confirmCard(card.id)
    if (booking.mode === 'booking_link') {
      showToast('已帮你锁价，去飞猪官方页面付款吧')
      notify('替你等 · 已帮你锁价', '请到飞猪官方页面完成付款')
    } else {
      showToast(`订好了，订单号 ${booking.order_no}`)
      notify('替你等 · 订好了', booking.order_no)
    }
    await refresh()
  } catch (e) {
    showToast(e.message)
    await refresh()
  }
}

async function onReject(card) {
  try {
    await api.rejectCard(card.id)
    showToast('好的，先不要这个，继续帮你盯')
    await refresh()
  } catch (e) {
    showToast(e.message)
    await refresh()
  }
}

/* ---------- 付款闭环 ---------- */

async function confirmPay(order) {
  try {
    const { order: updated, done } = await api.confirmPayment(order.id)
    if (done) showToast('已确认付款，订好了')
    else showToast(`已确认付款，继续帮你盯剩下的 ${updated.quantity} 张`)
    await refresh()
  } catch (e) {
    showToast(e.message)
    await refresh()
  }
}

async function abandonPay(order) {
  try {
    await api.abandonPayment(order.id)
    showToast('好，没付就继续帮你盯着')
    await refresh()
  } catch (e) {
    showToast(e.message)
    await refresh()
  }
}

/* ---------- 一句话改委托 ---------- */

function openEdit(order) {
  editOrder.value = order
  editText.value = ''
  editError.value = ''
}

function closeEdit() {
  editOrder.value = null
}

function formatChanges(changes) {
  const label = {
    budget_max: '预算', quantity: '数量', date: '出发日期', date_start: '起始日', date_end: '结束日',
    time_pref: '时段', direct_only: '只看直飞', cabin: '舱等', airline: '航司',
    flight_no: '航班号', valid_until: '有效期', back_date: '回程',
  }
  const val = (k, v) => {
    if (v === null || v === undefined) return '不限'
    if (k === 'direct_only') return v === 'true' ? '只看直飞' : String(v)
    if (k === 'cabin') return CABIN_LABEL[v] || String(v)
    if (k === 'budget_max') return `¥${v}`
    return String(v)
  }
  return Object.entries(changes)
    .map(([k, pair]) => `${label[k] || k} ${val(k, pair[0])} → ${val(k, pair[1])}`)
    .join('；')
}

async function submitEdit() {
  if (!editOrder.value || !editText.value.trim()) return
  editBusy.value = true
  editError.value = ''
  try {
    const { changes } = await api.updateOrder(editOrder.value.id, editText.value)
    showToast(`改好了：${formatChanges(changes)}`)
    editOrder.value = null
    await refresh()
  } catch (e) {
    editError.value = e.message
  } finally {
    editBusy.value = false
  }
}

async function cancelOrder(id) {
  if (!window.confirm('确定取消这条蹲守吗？取消后就不再帮你盯了')) return
  try {
    await api.cancelOrder(id)
    showToast('已经取消了')
  } catch (e) {
    showToast(e.message)
  }
  await refresh()
}

onMounted(async () => {
  document.addEventListener('keydown', onManualKeydown)
  notifyPerm.value = detectNotifyPerm()
  try {
    const creds = await ensureUser()
    userId.value = creds.userId
  } catch (e) {
    showToast(e.message || '初始化身份失败，请刷新重试')
    return
  }
  const creds = getUserCreds()
  connectWS({ userId: creds.userId, userSecret: creds.userSecret })
  offMsg = onWSMessage(async (msg) => {
    if (msg.type === 'card') {
      notify('替你等 · 蹲到了', msg.card.title)
      await refresh()
    }
    if (msg.type === 'deadline_warning') {
      showToast(`「${msg.target}」快到期了，还没蹲到`)
      await refresh()
    }
    if (msg.type === 'departure_warning') {
      showToast(`「${msg.target}」${msg.days_left}就出发了，还没蹲到，要不要放宽点条件？`)
      await refresh()
    }
    if (msg.type === 'reminder') {
      const r = msg.reminder || {}
      notify(`替你等 · ${r.title || '出行提醒'}`, r.body || '')
      showToast(r.body || r.title || '出行提醒')
      if (r.order_id) await loadReminders(r.order_id, { force: true, silent: true })
      await refresh()
    }
    if (msg.type === 'insight') {
      const report = msg.report || {}
      const orderId = msg.order_id || report.order_id
      if (orderId) {
        insightByOrder.value = { ...insightByOrder.value, [orderId]: report }
        if (insightOrder.value && insightOrder.value.id === orderId) {
          insightOrder.value = { ...insightOrder.value, id: orderId }
        }
      }
      const summary = String(report.summary || '有新的放宽建议')
      notify('替你等 · 等待体检', `${msg.target || ''}：${summary}`.slice(0, 120))
      showToast(`「${msg.target || '你的委托'}」等待体检：有新的放宽建议，点「等待体检」查看`)
      await refresh()
    }
    if (msg.type === 'event' || msg.type === 'card_update' || msg.type === 'order_update') {
      await refresh()
    }
  })
  offStatus = onWSStatus((ok) => (wsOk.value = ok))

  // WS 断开期间轮询兜底：页面可见时每 15 秒刷新一次；切回前台立即刷新
  pollTimer = setInterval(() => {
    if (!wsOk.value && document.visibilityState === 'visible') refresh()
  }, 15000)
  offVisibility = () => {
    if (document.visibilityState === 'visible') refresh()
  }
  document.addEventListener('visibilitychange', offVisibility)

  await refresh()
})

onUnmounted(() => {
  document.removeEventListener('keydown', onManualKeydown)
  offMsg?.()
  offStatus?.()
  if (pollTimer) clearInterval(pollTimer)
  if (offVisibility) document.removeEventListener('visibilitychange', offVisibility)
})
</script>

<template>
  <div class="m-page">
    <header class="m-head">
      <div class="m-brand">
        <span class="logo">等</span>
        <div class="m-brand-text">
          <h1>替你等 <span class="role-tag">用户端</span></h1>
          <p>你说一句，剩下的交给我</p>
        </div>
      </div>
      <div class="m-head-right">
        <button class="data-link" @click="openManual">使用手册</button>
        <button class="data-link" @click="openDataSheet">我的数据</button>
        <span class="conn"><i class="dot" :class="{ on: wsOk }" />{{ wsOk ? '在线' : '连接中' }}</span>
      </div>
    </header>

    <div v-if="notifyPerm !== 'granted'" class="notify-bar" :class="notifyPerm">
      <span v-if="notifyPerm === 'default'">开启系统通知，蹲到票第一时间弹给你</span>
      <span v-else-if="notifyPerm === 'denied'">系统通知未授权：页面打开时仍会提醒你</span>
      <span v-else>当前访问方式不支持系统通知（HTTPS 下可用）：页面打开时仍会提醒</span>
      <button v-if="notifyPerm === 'default'" class="notify-btn" @click="enableNotify">开启通知</button>
    </div>

    <button v-if="tripBanner" class="trip-banner" @click="openReminders(tripBanner.order)">
      <span class="trip-icon">🧳</span>
      <span class="trip-body">
        <b>出行提醒助手 · {{ tripBanner.label ? tripBanner.label + ' ' : '' }}{{ formatDate(tripBanner.trip_date) }} {{ tripDaysText(tripBanner.days_left) }}</b>
        <em>乘机必备已准备 {{ tripBanner.done }}/{{ tripBanner.total }}<template v-if="tripBanner.weather"> · 目的地 {{ tripBanner.weather }}</template></em>
      </span>
      <span class="trip-go">查看清单 ›</span>
    </button>

    <section v-if="pendingCards.length" class="m-section">
      <DecisionCardItem
        v-for="c in pendingCards"
        :key="c.id"
        :card="c"
        @confirm="onConfirm"
        @reject="onReject"
      />
    </section>

    <section v-if="payOrders.length" class="m-section">
      <div v-for="po in payOrders" :key="po.id" class="pay-card">
        <div class="pay-top">
          <span class="pay-pill">已帮你锁价</span>
          <span class="pay-amt">¥{{ po.payment.total }}<span class="pay-unit">（{{ po.payment.quantity }} 张）</span></span>
        </div>
        <p class="pay-tip">{{ po.target }} · 请到飞猪官方页面完成付款（AI 不会替你付钱）</p>
        <a class="btn green block" :href="po.payment.url" target="_blank" rel="noopener">去飞猪付款 →</a>
        <div class="pay-actions">
          <button class="btn ghost small" @click="abandonPay(po)">没付，继续盯</button>
          <button class="btn primary small" @click="confirmPay(po)">我已经付好了</button>
        </div>
      </div>
    </section>

    <section class="m-section">
      <div class="sec-head">
        <h2>正在帮你盯</h2>
        <span class="count">{{ activeOrders.length }}</span>
      </div>
      <div v-if="!activeOrders.length" class="empty">
        <p class="empty-main">现在还没在盯什么</p>
        <p class="empty-sub">点下面的按钮，说一句就行</p>
      </div>
      <div v-for="o in activeOrders" :key="o.id" class="o-item">
        <div class="o-card">
          <div class="o-main">
            <div class="o-title">{{ o.target }}</div>
            <div class="o-meta">{{ orderMeta(o) }}</div>
          </div>
          <StatusBadge :status="o.status" />
        </div>
        <div class="o-foot">
          <button class="link-btn" @click="toggleReceipts(o)">
            {{ expandedOrder === o.id ? '收起记录' : `看记录${receiptsByOrder[o.id] ? `（${receiptsByOrder[o.id].length}）` : ''}` }}
          </button>
          <button v-if="o.category === 'flight'" class="link-btn" @click="openInsight(o)">等待体检</button>
          <button v-if="o.category === 'flight'" class="link-btn" @click="toggleTrend(o)">
            {{ expandedTrend === o.id ? '收起走势' : '看价格走势' }}
          </button>
          <button v-if="CAN_EDIT.includes(o.status)" class="link-btn" @click="openEdit(o)">改一下</button>
          <button v-if="CAN_CANCEL.includes(o.status)" class="link-btn danger" @click="cancelOrder(o.id)">取消</button>
        </div>
        <div v-if="expandedTrend === o.id" class="trend-box">
          <div v-if="loadingTrend === o.id && !trendsByOrder[o.id]" class="r-empty">正在加载走势…</div>
          <PriceTrendChart v-else :trend="trendsByOrder[o.id]" />
        </div>
        <div v-if="expandedOrder === o.id" class="receipts">
          <div v-if="loadingReceipts === o.id && !receiptsByOrder[o.id]" class="r-empty">正在加载记录…</div>
          <div v-else>
            <div v-if="auditByOrder[o.id]" class="audit-chip" :class="{ bad: auditByOrder[o.id].valid === false }">
              <template v-if="auditByOrder[o.id].valid">审计链完整 ✓ · 已核验 {{ auditByOrder[o.id].checked_count }} 条回执</template>
              <template v-else>审计链异常 ⚠ · 第 #{{ auditByOrder[o.id].broken_at }} 条回执校验失败</template>
            </div>
            <div v-if="!(receiptsByOrder[o.id] || []).length" class="r-empty">还没有记录</div>
            <div v-for="r in receiptsByOrder[o.id] || []" :key="r.id" class="r-row">
              <StatusBadge :status="r.action" />
              <div class="r-body">{{ receiptSummary(r) }}</div>
              <span class="r-ts">{{ r.created_at_local }}</span>
            </div>
          </div>
        </div>
      </div>
    </section>

    <section v-if="finishedOrders.length" class="m-section">
      <div class="sec-head"><h2>已经结束的</h2></div>
      <div v-for="o in finishedOrders" :key="o.id" class="o-item">
        <div class="o-card done">
          <div class="o-main">
            <div class="o-title">{{ o.target }}</div>
            <div class="o-meta">{{ orderMeta(o) }}</div>
          </div>
          <StatusBadge :status="o.status" />
        </div>
        <div class="o-foot">
          <button class="link-btn" @click="toggleReceipts(o)">
            {{ expandedOrder === o.id ? '收起记录' : `看记录${receiptsByOrder[o.id] ? `（${receiptsByOrder[o.id].length}）` : ''}` }}
          </button>
          <button v-if="o.status === 'executed' && o.category === 'flight'" class="link-btn" @click="openReminders(o)">
            提醒助手{{ remindersByOrder[o.id] ? ` ${remindersByOrder[o.id].done}/${remindersByOrder[o.id].total}` : '' }}
          </button>
          <button v-if="o.category === 'flight'" class="link-btn" @click="toggleTrend(o)">
            {{ expandedTrend === o.id ? '收起走势' : '看价格走势' }}
          </button>
          <button v-if="o.status === 'executed'" class="link-btn" @click="addToCalendar(o)">加日历</button>
        </div>
        <div v-if="expandedTrend === o.id" class="trend-box">
          <div v-if="loadingTrend === o.id && !trendsByOrder[o.id]" class="r-empty">正在加载走势…</div>
          <PriceTrendChart v-else :trend="trendsByOrder[o.id]" />
        </div>
        <div v-if="expandedOrder === o.id" class="receipts">
          <div v-if="loadingReceipts === o.id && !receiptsByOrder[o.id]" class="r-empty">正在加载记录…</div>
          <div v-else>
            <div v-if="auditByOrder[o.id]" class="audit-chip" :class="{ bad: auditByOrder[o.id].valid === false }">
              <template v-if="auditByOrder[o.id].valid">审计链完整 ✓ · 已核验 {{ auditByOrder[o.id].checked_count }} 条回执</template>
              <template v-else>审计链异常 ⚠ · 第 #{{ auditByOrder[o.id].broken_at }} 条回执校验失败</template>
            </div>
            <div v-if="!(receiptsByOrder[o.id] || []).length" class="r-empty">还没有记录</div>
            <div v-for="r in receiptsByOrder[o.id] || []" :key="r.id" class="r-row">
              <StatusBadge :status="r.action" />
              <div class="r-body">{{ receiptSummary(r) }}</div>
              <span class="r-ts">{{ r.created_at_local }}</span>
            </div>
          </div>
        </div>
      </div>
    </section>

    <section v-if="pastCards.length" class="m-section">
      <div class="sec-head">
        <h2>历史提醒</h2>
        <span class="count">{{ pastCards.length }}</span>
      </div>
      <div v-for="c in visiblePastCards" :key="c.id" class="h-card">
        <div class="h-main">
          <div class="h-title">{{ c.title }}</div>
          <div class="h-meta">¥{{ c.price }} × {{ c.quantity }} 张 · {{ c.created_at_local }}</div>
        </div>
        <StatusBadge :status="c.status" />
      </div>
      <button v-if="pastCards.length > 3" class="more-btn" @click="showAllHistory = !showAllHistory">
        {{ showAllHistory ? '收起' : `查看全部 ${pastCards.length} 条` }}
      </button>
    </section>

    <p class="foot-note">只走官方渠道 · 一人一单 · 每一步都有记录</p>

    <div class="m-bottom">
      <button class="btn primary block" @click="openSheet">＋ 说一句，让它帮我盯</button>
    </div>

    <!-- 新建委托弹层 -->
    <div v-if="sheetOpen" class="sheet-mask" @click.self="closeSheet">
      <div class="sheet">
        <div class="sheet-head">
          <h2>你想让它盯什么？</h2>
          <button class="x" @click="closeSheet">✕</button>
        </div>

        <template v-if="!parsedSpec">
          <textarea
            v-model="draftText"
            rows="3"
            placeholder="比如：帮我盯后天福州到成都的机票，800 以内，两张"
          ></textarea>
          <div class="examples">
            <button v-for="(e, i) in EXAMPLES" :key="i" class="ex" @click="draftText = e">{{ e }}</button>
          </div>
          <p v-if="parseError" class="err">{{ parseError }}</p>
          <button
            class="btn primary block"
            :disabled="parsing || !draftText.trim()"
            @click="parseDraft"
          >
            {{ parsing ? '正在理解…' : '看看我理解得对不对' }}
          </button>
        </template>

        <template v-else>
          <div class="preview">
            <div class="pv-row"><span>盯什么</span><b>{{ parsedSpec.target || '—' }}</b></div>
            <div class="pv-row"><span>哪天</span><b>{{ specWhen(parsedSpec) }}</b></div>
            <div class="pv-row"><span>偏好</span><b>{{ specPrefs(parsedSpec) }}</b></div>
            <div class="pv-row"><span>要几张</span><b>{{ parsedSpec.quantity != null ? parsedSpec.quantity + ' 张' : '—' }}</b></div>
            <div class="pv-row"><span>每张最多</span><b>{{ parsedSpec.budget_max != null ? '¥' + parsedSpec.budget_max : '不限' }}</b></div>
          </div>
          <ul v-if="parsedSpec.follow_up_questions && parsedSpec.follow_up_questions.length" class="followups">
            <li v-for="q in parsedSpec.follow_up_questions" :key="q">{{ q }}</li>
          </ul>
          <p v-if="createError" class="err">{{ createError }}</p>
          <div class="sheet-actions">
            <button class="btn ghost" @click="parsedSpec = null">重新说</button>
            <button class="btn primary grow" :disabled="submitting" @click="submitOrder">
              {{ submitting ? '正在开始…' : '就按这个，开始盯' }}
            </button>
          </div>
        </template>
      </div>
    </div>

    <!-- 一句话改委托弹层 -->
    <div v-if="editOrder" class="sheet-mask" @click.self="closeEdit">
      <div class="sheet">
        <div class="sheet-head">
          <h2>想怎么改「{{ editOrder.target }}」？</h2>
          <button class="x" @click="closeEdit">✕</button>
        </div>
        <textarea v-model="editText" rows="2" placeholder="比如：预算改成 700、改到后天出发、只要直飞"></textarea>
        <div class="examples">
          <button v-for="e in EDIT_EXAMPLES" :key="e" class="ex" @click="editText = e">{{ e }}</button>
        </div>
        <p v-if="editError" class="err">{{ editError }}</p>
        <button class="btn primary block" :disabled="editBusy || !editText.trim()" @click="submitEdit">
          {{ editBusy ? '正在改…' : '就按这个改' }}
        </button>
      </div>
    </div>

    <!-- 出行提醒助手弹层 -->
    <div v-if="reminderOrder" class="sheet-mask" @click.self="closeReminders">
      <div class="sheet reminder-sheet">
        <div class="sheet-head">
          <h2>🧳 出行提醒助手</h2>
          <button class="x" @click="closeReminders">✕</button>
        </div>
        <p class="rm-sub">
          {{ reminderOrder.target }}
          <template v-if="activeReminder && activeReminder.trip_dates && activeReminder.trip_dates.length">
            · {{ activeReminder.trip_dates.map((t) => (t.label ? t.label + ' ' : '') + formatDate(t.date)).join(' / ') }}
          </template>
        </p>
        <p v-if="activeReminder && activeReminder.weather" class="rm-weather">
          目的地天气：{{ activeReminder.weather }}
        </p>

        <div v-if="reminderLoading && !activeReminder" class="r-empty">正在准备出行清单…</div>
        <template v-else-if="activeReminder">
          <div class="rm-progress">
            <div class="rm-progress-top">
              <span>已准备 <b>{{ activeReminder.done }}</b> / {{ activeReminder.total }} 项</span>
              <span>{{ reminderProgress }}%</span>
            </div>
            <div class="rm-bar"><i :style="{ width: reminderProgress + '%' }"></i></div>
          </div>

          <div v-if="activeReminder.schedule && activeReminder.schedule.length" class="rm-schedule">
            <span
              v-for="s in activeReminder.schedule"
              :key="s.stage + s.trip_date"
              class="rm-chip"
              :class="{ sent: s.status === 'sent' }"
            >
              {{ s.status === 'sent' ? '✓ ' : '⏰ ' }}{{ s.label }}{{ s.status === 'sent' && s.sent_at_local ? ' · ' + s.sent_at_local : '' }}
            </span>
          </div>

          <div v-for="g in reminderGroups" :key="g.category" class="rm-group">
            <div class="rm-group-title">{{ g.label }}</div>
            <div v-for="item in g.items" :key="item.id" class="rm-item" :class="{ done: item.done }">
              <button
                class="rm-check"
                :class="{ on: item.done }"
                :disabled="reminderBusyItem === item.id"
                :aria-label="item.done ? '标记为还没准备' : '标记为已准备'"
                @click="toggleReminderItem(item)"
              >{{ item.done ? '✓' : '' }}</button>
              <div class="rm-text" @click="toggleReminderItem(item)">
                <div class="rm-title">{{ item.title }}</div>
                <div v-if="item.note" class="rm-note">{{ item.note }}</div>
              </div>
              <button v-if="item.source === 'user'" class="rm-del" title="删除自定义项" @click="deleteReminderItem(item)">✕</button>
            </div>
          </div>

          <div class="rm-add">
            <input
              v-model="newReminderTitle"
              type="text"
              maxlength="40"
              placeholder="再加一项，比如：泳衣 / 转换插头"
              @keyup.enter="addReminderItem"
            />
            <button class="btn primary small" :disabled="addingReminder || !newReminderTitle.trim()" @click="addReminderItem">
              添加
            </button>
          </div>
        </template>
        <p v-else class="r-empty">暂时拿不到提醒清单，请稍后再试</p>
      </div>
    </div>

    <!-- 用户使用手册弹窗 -->
    <div v-if="manualOpen" class="sheet-mask" @click.self="closeManual">
      <div class="sheet manual-sheet" role="dialog" aria-modal="true" aria-label="用户使用手册">
        <div class="sheet-head manual-head">
          <h2>📖 用户使用手册</h2>
          <button class="x" aria-label="关闭使用手册" @click="closeManual">✕</button>
        </div>
        <p class="manual-lead">
          「替你等」帮你盯着机票价格和余票：你只说一句，剩下的交给它；<b>降价才来找你，你不确认，它绝不下单、更不代付。</b>
        </p>

        <div class="manual-list">
          <div class="manual-step">
            <span class="manual-no">1</span>
            <div>
              <b>说一句，开始盯</b>
              <p>点底部「＋ 说一句，让它帮我盯」，用大白话写清航线、日期、预算、张数，以及偏好（如晚班、直飞、经济舱、某航司）。核对预览后点「就按这个，开始盯」。同一目标同时只保留一张进行中的委托，只走官方渠道。</p>
            </div>
          </div>
          <div class="manual-step">
            <span class="manual-no">2</span>
            <div>
              <b>蹲到票了，怎么确认</b>
              <p>命中后手机上会弹出「决策卡」，带价格、理由、同航线比价与确认倒计时。点「就要它，帮我订」才会进入下一步；点「不要了」或超时未确认，会继续帮你蹲守。</p>
              <p>真实票价确认后，系统只帮你<b>锁定意向价</b>并给出飞猪官方预订链接，请到官方页面自行付款（AI 不代付）。付完点「我已经付好了」；没付就点「没付，继续盯」。</p>
            </div>
          </div>
          <div class="manual-step">
            <span class="manual-no">3</span>
            <div>
              <b>改条件、看走势、取消</b>
              <p>委托卡片下方：「改一下」支持一句话改预算、日期、张数、时段、直飞/中转、航司、舱等、航班号或有效期；「看价格走势」可看近 7 天同航线最低价变化；「取消」会终止本次蹲守。</p>
            </div>
          </div>
          <div class="manual-step">
            <span class="manual-no">4</span>
            <div>
              <b>一直没蹲到？试试「等待体检」</b>
              <p>机票委托点「等待体检」，系统会基于本地历史报价告诉你主要卡在哪条条件（预算、日期、直飞、时段、航司、余票等），并模拟放宽后的历史命中次数：预算上浮、日期前后 ±1 天或扩窗、接受中转、放宽时段/航司等，也有组合方案。</p>
              <p><b>结果只是基于历史估算，不构成价格保证</b>，也不会自动改单；点「确认采纳」并在弹窗二次确认后，才会按建议修改委托。等待 24 小时无命中或临近起飞时，也会主动推送等待体检提醒。</p>
            </div>
          </div>
          <div class="manual-step">
            <span class="manual-no">5</span>
            <div>
              <b>每一步都有记录，可验证</b>
              <p>委托卡片点「看记录」可展开回执时间线，并显示「审计链完整 ✓」：每条回执都写入链式哈希，按顺序校验，发现异常会指出具体回执。改单、确认、拦截、提醒等全链路都留痕。</p>
            </div>
          </div>
          <div class="manual-step">
            <span class="manual-no">6</span>
            <div>
              <b>出行提醒助手</b>
              <p>已成交的机票单会自动生成乘机必备清单（证件、充电宝、液体、常用药等），并结合目的地天气补充雨具/衣物建议。可勾选「已准备」、添加或删除自定义项；订票成功、出发前一天与当天会推送提醒，已成交单还可「加日历」导出 .ics。</p>
            </div>
          </div>
          <div class="manual-step">
            <span class="manual-no">7</span>
            <div>
              <b>通知与连接</b>
              <p>点页面顶部「开启通知」可授权浏览器系统通知（HTTPS 或 localhost 下更完整）；未授权时，页面打开期间仍会弹站内提醒。顶部显示「在线」表示实时连接正常；断线时会自动重连，并每 15 秒轮询兜底。</p>
            </div>
          </div>
          <div class="manual-step">
            <span class="manual-no">8</span>
            <div>
              <b>我的数据与隐私</b>
              <p>你使用的是一个只保存在本机的匿名身份，委托、回执、提醒只属于你自己，其他人看不到。点顶部「我的数据」可导出 JSON 审计包（含回执审计链与 sha256 摘要）；也可在二次确认后彻底删除全部数据，系统只保留一条不含原始身份标识的匿名清理审计。</p>
            </div>
          </div>
          <div class="manual-step">
            <span class="manual-no">?</span>
            <div>
              <b>常见问题</b>
              <p>· <b>为什么没收到决策卡？</b> 超出预算、时段不符、非官方渠道（黄牛）会被规则静默过滤或拦截；免打扰时段会先暂存，结束后补发；真实数据源异常时会自动熔断降级，不影响站内演示与提醒。</p>
              <p>· <b>为什么没有立刻锁到最低价？</b> 系统只按你设定的条件持续蹲守，命中预算内价格才会提醒；价格和余票随时变化，建议结合「等待体检」决定是否放宽条件。</p>
            </div>
          </div>
        </div>

        <div class="manual-foot">
          <button class="btn primary block" @click="closeManual">我知道了</button>
        </div>
      </div>
    </div>

    <!-- 等待体检 / What-if 弹层 -->
    <div v-if="insightOrder" class="sheet-mask" @click.self="closeInsight">
      <div class="sheet insight-sheet">
        <div class="sheet-head">
          <h2>🩺 等待体检 · What-if</h2>
          <button class="x" @click="closeInsight">✕</button>
        </div>
        <p class="ins-sub">{{ insightOrder.target }}</p>
        <div v-if="insightLoading && !activeInsight" class="r-empty">正在基于历史数据做体检…</div>
        <p v-else-if="insightError" class="err">{{ insightError }}</p>
        <template v-else-if="activeInsight">
          <div class="ins-disclaimer">⚠ {{ activeInsight.disclaimer }}</div>
          <div class="ins-summary">{{ activeInsight.summary }}</div>

          <div class="ins-block">
            <div class="ins-block-title">为什么还没蹲到（基于近 {{ activeInsight.history.days }} 天 {{ activeInsight.history.candidate_count }} 条历史候选）</div>
            <div v-if="!blockedRules(activeInsight).length" class="r-empty">当前条件下历史样本均可命中，或暂无足够历史数据</div>
            <div v-for="r in blockedRules(activeInsight)" :key="r.key" class="ins-rule">
              <span class="ins-rule-label">{{ r.label }}</span>
              <span class="ins-rule-count">拦下 {{ r.blocked_count }} 次</span>
              <span v-if="r.latest" class="ins-rule-latest">
                最近 ¥{{ r.latest.price }} · {{ formatDate(r.latest.date) }}<template v-if="r.latest.flight_no"> · {{ r.latest.flight_no }}</template>
              </span>
            </div>
          </div>

          <div class="ins-block">
            <div class="ins-block-title">放宽什么更容易蹲到（历史命中估算）</div>
            <div v-if="!(activeInsight.what_if || []).length" class="r-empty">暂无可模拟的放宽项</div>
            <div
              v-for="s in activeInsight.what_if || []"
              :key="s.id"
              class="ins-sim"
              :class="{ combo: s.is_combo, disabled: !s.applicable }"
            >
              <div class="ins-sim-top">
                <b>{{ s.title }}</b>
                <span class="ins-hits" :class="{ plus: s.delta_hits > 0 }">
                  历史可命中 {{ s.hits }} 次<template v-if="s.delta_hits > 0">（+{{ s.delta_hits }}）</template>
                </span>
              </div>
              <div class="ins-sim-desc">{{ s.description }}</div>
              <div v-if="s.latest_hit" class="ins-sim-latest">
                最近一次：¥{{ s.latest_hit.price }} · {{ formatDate(s.latest_hit.date) }}<template v-if="s.latest_hit.flight_no"> · {{ s.latest_hit.flight_no }}</template>
              </div>
              <div class="ins-sim-foot">
                <span class="ins-est">历史估算 · 不构成保证</span>
                <button
                  v-if="s.applicable"
                  class="btn primary small"
                  :disabled="!!insightAdopting"
                  @click="adoptInsight(s)"
                >{{ insightAdopting === s.id ? '正在改单…' : '确认采纳' }}</button>
                <span v-else class="ins-na">当前条件已满足</span>
              </div>
            </div>
          </div>
          <p class="ins-tip">AI 只给出建议，不会自动改单；点「确认采纳」并在系统弹窗确认后，才会通过改单接口更新委托条件。</p>
        </template>
      </div>
    </div>

    <!-- 我的数据：导出 JSON 审计包 / 彻底删除 -->
    <div v-if="dataSheetOpen" class="sheet-mask" @click.self="closeDataSheet">
      <div class="sheet">
        <div class="sheet-head">
          <h2>我的数据</h2>
          <button class="x" @click="closeDataSheet">✕</button>
        </div>
        <p class="data-tip">你的委托、回执、决策卡与提醒只属于这个匿名身份。你可以随时带走，也可以彻底删除。</p>
        <div class="data-block">
          <b>导出 JSON 审计包</b>
          <p>含全部委托、回执、决策卡、提醒与回执审计链，并附 sha256 摘要，可离线校验完整性。</p>
          <button class="btn ghost block" :disabled="!!dataBusy" @click="exportMyData">
            {{ dataBusy === 'export' ? '正在打包…' : '导出我的数据' }}
          </button>
        </div>
        <div class="data-block danger-zone">
          <b>删除我的全部数据</b>
          <p>将清理你的委托、提醒、回执与匿名身份，不可恢复；只保留一条不含原始身份标识的匿名清理审计。</p>
          <button v-if="!deleteArmed" class="btn danger-outline block" :disabled="!!dataBusy" @click="deleteArmed = true">
            删除我的全部数据
          </button>
          <div v-else class="data-confirm">
            <span>真的要删除吗？此操作不可恢复。</span>
            <div class="sheet-actions">
              <button class="btn ghost" :disabled="!!dataBusy" @click="deleteArmed = false">再想想</button>
              <button class="btn danger grow" :disabled="!!dataBusy" @click="deleteMyData">
                {{ dataBusy === 'delete' ? '正在删除…' : '确认删除' }}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div v-if="toast" class="toast">{{ toast }}</div>
  </div>
</template>

<style scoped>
.m-page {
  max-width: 480px;
  margin: 0 auto;
  min-height: 100vh;
  padding: 18px 16px 96px;
  position: relative;
}

.m-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 6px 2px 16px;
}
.m-brand { display: flex; align-items: center; gap: 10px; }
.m-brand-text h1 { font-size: 20px; line-height: 1.2; }
.role-tag {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  color: var(--primary);
  background: var(--primary-soft);
  border-radius: 999px;
  padding: 1px 7px;
  vertical-align: 2px;
  margin-left: 4px;
}
.m-brand-text p { font-size: 12.5px; color: var(--text-3); margin-top: 2px; }
.conn { font-size: 12px; color: var(--text-3); white-space: nowrap; }

.notify-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  background: var(--primary-soft);
  color: var(--primary-dark);
  border-radius: 12px;
  padding: 9px 12px;
  margin-bottom: 14px;
  font-size: 12.5px;
  line-height: 1.45;
}
.notify-bar.denied,
.notify-bar.unsupported {
  background: var(--bg-soft);
  color: var(--text-3);
}
.notify-btn {
  flex: none;
  background: var(--primary);
  color: #fff;
  font-size: 12.5px;
  font-weight: 600;
  padding: 5px 10px;
  border-radius: 999px;
}

.trip-banner {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  text-align: left;
  background: linear-gradient(135deg, #eef4ff 0%, #ffffff 72%);
  border: 1px solid #d6e4ff;
  border-radius: 16px;
  padding: 12px 14px;
  margin-bottom: 14px;
  box-shadow: var(--shadow);
}
.trip-icon { font-size: 22px; flex: none; }
.trip-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.trip-body b { font-size: 13.5px; color: var(--text); font-weight: 700; }
.trip-body em { font-style: normal; font-size: 12px; color: var(--text-3); }
.trip-go { flex: none; font-size: 12.5px; font-weight: 600; color: var(--primary); }

.rm-sub { font-size: 13px; color: var(--text-2); margin: -4px 0 6px; }
.rm-weather {
  font-size: 12.5px;
  color: var(--primary-dark);
  background: var(--primary-soft);
  border-radius: 10px;
  padding: 6px 10px;
  margin-bottom: 10px;
}
.rm-progress { background: var(--bg); border-radius: 12px; padding: 10px 12px; margin-bottom: 10px; }
.rm-progress-top { display: flex; justify-content: space-between; font-size: 12.5px; color: var(--text-2); margin-bottom: 6px; }
.rm-progress-top b { color: var(--text); font-size: 14px; }
.rm-bar { height: 6px; background: #e2e8f0; border-radius: 999px; overflow: hidden; }
.rm-bar i { display: block; height: 100%; background: var(--green); border-radius: 999px; transition: width 0.2s; }
.rm-schedule { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
.rm-chip { font-size: 11.5px; color: var(--text-3); background: var(--bg); border-radius: 999px; padding: 3px 9px; line-height: 1.5; }
.rm-chip.sent { color: var(--green); background: var(--green-soft); }
.rm-group { margin-bottom: 4px; }
.rm-group-title { font-size: 12px; font-weight: 700; color: var(--text-3); margin: 8px 2px 2px; }
.rm-item { display: flex; align-items: flex-start; gap: 10px; padding: 9px 2px; border-bottom: 1px solid var(--line); }
.rm-item:last-child { border-bottom: none; }
.rm-check {
  flex: none;
  width: 22px;
  height: 22px;
  margin-top: 1px;
  border-radius: 7px;
  border: 1.5px solid #cbd5e1;
  background: #fff;
  color: #fff;
  font-size: 13px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.rm-check.on { background: var(--green); border-color: var(--green); }
.rm-text { flex: 1; min-width: 0; cursor: pointer; }
.rm-title { font-size: 14px; font-weight: 600; color: var(--text); line-height: 1.45; }
.rm-item.done .rm-title { color: var(--text-3); text-decoration: line-through; font-weight: 500; }
.rm-note { font-size: 12px; color: var(--text-3); margin-top: 2px; line-height: 1.5; }
.rm-item.done .rm-note { opacity: 0.65; }
.rm-del { flex: none; color: var(--text-3); font-size: 12px; padding: 4px 2px; }
.rm-del:hover { color: var(--red); }
.rm-add { display: flex; gap: 8px; margin-top: 12px; }
.rm-add input {
  flex: 1;
  min-width: 0;
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 9px 11px;
  font-size: 14px;
  outline: none;
}
.rm-add input:focus { border-color: var(--primary); background: #fff; }
.rm-add .btn { flex: none; }

.m-section { margin-bottom: 18px; }
.sec-head { display: flex; align-items: center; gap: 6px; margin: 0 2px 8px; }
.sec-head h2 { font-size: 15px; font-weight: 700; }
.count {
  font-size: 12px;
  color: var(--text-3);
  background: var(--bg-soft);
  border-radius: 999px;
  padding: 0 8px;
  line-height: 1.7;
}

.empty {
  background: var(--card);
  border-radius: var(--radius);
  box-shadow: var(--shadow);
  padding: 34px 16px;
  text-align: center;
}
.empty-main { font-size: 15px; color: var(--text-2); }
.empty-sub { font-size: 13px; color: var(--text-3); margin-top: 4px; }

.o-item { margin-bottom: 10px; }
.o-card {
  display: flex;
  align-items: center;
  gap: 10px;
  background: var(--card);
  border-radius: var(--radius);
  box-shadow: var(--shadow);
  padding: 14px;
}
.o-card.done .o-main { opacity: 0.72; }
.o-main { flex: 1; min-width: 0; }
.o-title { font-size: 15px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.o-meta { font-size: 12.5px; color: var(--text-3); margin-top: 3px; }
.o-side { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; flex: none; }
.o-foot {
  display: flex;
  gap: 16px;
  padding: 7px 14px 0;
}
.link-btn { font-size: 13px; color: var(--text-3); padding: 2px 0; }
.link-btn:hover { color: var(--primary); }
.link-btn.danger:hover { color: var(--red); }

.receipts,
.trend-box {
  margin: 6px 4px 0;
  background: var(--card);
  border-radius: 12px;
  padding: 6px 12px;
  box-shadow: var(--shadow);
}
.trend-box { padding: 10px 12px; }
.r-empty { font-size: 12.5px; color: var(--text-3); padding: 8px 0; text-align: center; }
.r-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 8px 0;
  border-bottom: 1px solid var(--line);
}
.r-row:last-child { border-bottom: none; }
.r-body { flex: 1; min-width: 0; font-size: 12.5px; color: var(--text-2); line-height: 1.5; word-break: break-word; }
.r-ts { flex: none; font-size: 11.5px; color: var(--text-3); font-variant-numeric: tabular-nums; padding-top: 2px; }

.h-card {
  display: flex;
  align-items: center;
  gap: 10px;
  background: var(--card);
  border-radius: 12px;
  padding: 11px 13px;
  margin-bottom: 8px;
  box-shadow: var(--shadow);
}
.h-main { flex: 1; min-width: 0; }
.h-title { font-size: 13.5px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.h-meta { font-size: 12px; color: var(--text-3); margin-top: 2px; }
.more-btn {
  display: block;
  width: 100%;
  font-size: 12.5px;
  color: var(--text-3);
  padding: 6px 0;
}
.more-btn:hover { color: var(--primary); }

/* 待付款卡片 */
.pay-card {
  background: #fff;
  border: 1px solid #f3d9a4;
  border-radius: 16px;
  padding: 16px;
  margin-bottom: 16px;
  box-shadow: 0 1px 2px rgba(16, 24, 40, 0.04), 0 6px 22px rgba(201, 122, 6, 0.12);
}
.pay-top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; }
.pay-pill {
  background: var(--amber-soft);
  color: var(--amber);
  font-weight: 700;
  font-size: 13px;
  padding: 3px 10px;
  border-radius: 999px;
}
.pay-amt { font-size: 24px; font-weight: 700; }
.pay-unit { font-size: 12.5px; font-weight: 400; color: var(--text-3); }
.pay-tip { font-size: 13px; color: var(--text-2); margin-bottom: 12px; }
.pay-actions { display: flex; justify-content: space-between; gap: 10px; margin-top: 10px; }
.pay-actions .btn { flex: 1; }

.foot-note { text-align: center; font-size: 12px; color: var(--text-3); margin: 22px 0 8px; }

.m-bottom {
  position: fixed;
  left: 50%;
  transform: translateX(-50%);
  bottom: 0;
  width: 100%;
  max-width: 480px;
  padding: 10px 16px calc(12px + env(safe-area-inset-bottom, 0px));
  background: linear-gradient(180deg, rgba(244, 245, 247, 0), var(--bg) 35%);
}
.m-bottom .btn {
  height: 48px;
  font-size: 16px;
  box-shadow: 0 6px 18px rgba(47, 109, 246, 0.28);
}

.toast {
  position: fixed;
  top: 16px;
  left: 50%;
  transform: translateX(-50%);
  background: #1b2430;
  color: #fff;
  font-size: 13.5px;
  padding: 10px 16px;
  border-radius: 12px;
  z-index: 50;
  max-width: 90vw;
  text-align: center;
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.18);
}

.sheet-mask {
  position: fixed;
  inset: 0;
  background: rgba(16, 24, 40, 0.42);
  z-index: 40;
  display: flex;
  align-items: flex-end;
  justify-content: center;
}
.sheet {
  width: 100%;
  max-width: 480px;
  background: var(--card);
  border-radius: 20px 20px 0 0;
  padding: 18px 18px calc(18px + env(safe-area-inset-bottom, 0px));
  max-height: 88vh;
  overflow: auto;
}
.sheet-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; }
.sheet-head h2 { font-size: 17px; }
.x { color: var(--text-3); font-size: 16px; padding: 4px 6px; }

textarea {
  width: 100%;
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 11px 12px;
  font-size: 14.5px;
  line-height: 1.55;
  resize: vertical;
  outline: none;
}
textarea:focus { border-color: var(--primary); background: #fff; }

.examples { display: flex; flex-direction: column; gap: 6px; margin: 10px 0 12px; }
.ex {
  text-align: left;
  font-size: 12.5px;
  color: var(--text-2);
  background: var(--bg);
  border-radius: 10px;
  padding: 8px 10px;
  line-height: 1.45;
}
.ex:hover { background: var(--primary-soft); color: var(--primary); }

.err { color: var(--red); font-size: 13px; margin-top: 8px; }

.preview { background: var(--bg); border-radius: 12px; padding: 4px 12px; margin-bottom: 10px; }
.pv-row {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 0;
  border-bottom: 1px solid var(--line);
  font-size: 14px;
}
.pv-row:last-child { border-bottom: none; }
.pv-row span { color: var(--text-3); flex: none; }
.pv-row b { font-weight: 600; text-align: right; }

.followups {
  background: var(--amber-soft);
  color: var(--amber);
  border-radius: 10px;
  padding: 8px 10px;
  font-size: 13px;
  margin-bottom: 10px;
}
.followups li { margin-bottom: 2px; }

.sheet-actions { display: flex; gap: 10px; margin-top: 12px; }
.sheet-actions .btn { padding: 12px 16px; }
.grow { flex: 1; }

.m-head-right { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 6px; }
.data-link {
  font-size: 12px;
  color: var(--text-2);
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 999px;
  padding: 4px 8px;
  white-space: nowrap;
}
.data-link:hover { color: var(--primary); border-color: var(--primary); }
.audit-chip {
  font-size: 12px;
  color: var(--green);
  background: var(--green-soft);
  border-radius: 8px;
  padding: 6px 9px;
  margin-bottom: 8px;
  line-height: 1.45;
}
.audit-chip.bad { color: var(--red); background: var(--red-soft); }
.data-tip { font-size: 13px; color: var(--text-2); line-height: 1.6; margin-bottom: 12px; }
.data-block {
  background: var(--bg);
  border-radius: 12px;
  padding: 12px;
  margin-bottom: 10px;
}
.data-block b { font-size: 14px; }
.data-block p { font-size: 12.5px; color: var(--text-3); line-height: 1.55; margin: 5px 0 10px; }
.data-block.danger-zone { background: var(--red-soft); }
.data-block.danger-zone b { color: var(--red); }
.data-confirm { font-size: 13px; color: var(--red); font-weight: 600; line-height: 1.5; }
.btn.danger { background: var(--red); color: #fff; }
.btn.danger:hover:not(:disabled) { background: #b91c1c; }
.btn.danger-outline { background: #fff; color: var(--red); border: 1px solid #f3b5b5; }
.btn.danger-outline:hover:not(:disabled) { background: var(--red-soft); }

.manual-sheet { max-height: 90vh; }
.manual-head { position: sticky; top: 0; z-index: 2; background: var(--card); padding-bottom: 8px; }
.manual-lead {
  font-size: 13px;
  line-height: 1.65;
  color: var(--text-2);
  background: var(--primary-soft);
  border-radius: 12px;
  padding: 10px 12px;
  margin-bottom: 4px;
}
.manual-lead b { color: var(--primary-dark); }
.manual-list { margin-top: 2px; }
.manual-step {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 0;
  border-bottom: 1px dashed var(--line);
}
.manual-step:last-child { border-bottom: none; }
.manual-no {
  flex: none;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: var(--primary);
  color: #fff;
  font-size: 11.5px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  margin-top: 1px;
}
.manual-step b { font-size: 13.5px; color: var(--text); }
.manual-step p { font-size: 12.5px; color: var(--text-2); line-height: 1.65; margin-top: 3px; }
.manual-step p b { font-size: 12.5px; color: var(--text); }
.manual-foot {
  position: sticky;
  bottom: 0;
  z-index: 2;
  background: var(--card);
  padding-top: 10px;
  margin-top: -2px;
}
.manual-foot .btn { height: 44px; }

.insight-sheet { max-height: 90vh; }
.ins-sub { font-size: 13px; color: var(--text-2); margin: -4px 0 10px; }
.ins-disclaimer {
  font-size: 12px;
  color: var(--amber);
  background: var(--amber-soft);
  border-radius: 9px;
  padding: 7px 10px;
  line-height: 1.5;
}
.ins-summary { font-size: 13.5px; color: var(--text); line-height: 1.6; margin: 10px 0 4px; }
.ins-block { margin-top: 12px; }
.ins-block-title { font-size: 12.5px; font-weight: 700; color: var(--text-2); margin-bottom: 7px; }
.ins-rule {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  background: var(--bg);
  border-radius: 9px;
  padding: 7px 10px;
  margin-bottom: 6px;
  font-size: 12.5px;
}
.ins-rule-label { font-weight: 700; color: var(--red); }
.ins-rule-count { color: var(--text-2); }
.ins-rule-latest { color: var(--text-3); margin-left: auto; font-size: 12px; }
.ins-sim {
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 10px 11px;
  margin-bottom: 8px;
  background: #fff;
}
.ins-sim.combo { background: #f8faff; border-color: #cfdcff; }
.ins-sim.disabled { opacity: 0.55; }
.ins-sim-top { display: flex; justify-content: space-between; gap: 8px; align-items: baseline; }
.ins-sim-top b { font-size: 13.5px; line-height: 1.4; }
.ins-hits { font-size: 12px; color: var(--text-2); white-space: nowrap; font-weight: 600; }
.ins-hits.plus { color: var(--green); }
.ins-sim-desc { font-size: 12.5px; color: var(--text-2); line-height: 1.5; margin-top: 3px; }
.ins-sim-latest { font-size: 12px; color: var(--text-3); margin-top: 4px; }
.ins-sim-foot { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 8px; }
.ins-est { font-size: 11.5px; color: var(--text-3); }
.ins-na { font-size: 11.5px; color: var(--text-3); }
.ins-tip { font-size: 12px; color: var(--text-3); line-height: 1.55; margin-top: 10px; }
</style>
