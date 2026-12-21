<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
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

// 结构化条件选择：所有字段由用户亲自选择，不调用大模型解析自然语言
const CITY_OPTIONS = [
  '福州', '成都', '北京', '上海', '广州', '深圳', '杭州', '重庆', '西安', '厦门',
  '昆明', '南京', '武汉', '长沙', '青岛', '三亚', '海口', '天津', '郑州', '济南',
  '大连', '沈阳', '哈尔滨', '长春', '贵阳', '南宁', '兰州', '太原', '乌鲁木齐',
  '呼和浩特', '银川', '西宁', '南昌', '合肥', '石家庄', '宁波', '温州', '珠海',
  '无锡', '桂林', '丽江', '泉州', '揭阳', '绵阳', '泸州', '宜宾', '南充', '万州',
]
const AIRLINE_OPTIONS = [
  '国航', '东航', '南航', '海航', '川航', '厦航', '深航', '山航', '吉祥', '春秋',
  '奥凯', '天津航空', '首都航空', '西部航空', '成都航空', '长龙航空',
]
const TIME_OPTIONS = [
  { value: '', label: '不限时段' },
  { value: '早', label: '早班（05–12 点）' },
  { value: '午', label: '午间（12–16 点）' },
  { value: '晚', label: '晚班（16–24 点）' },
]
const CABIN_OPTIONS = [
  { value: '', label: '不限舱等' },
  { value: 'economy', label: '经济舱' },
  { value: 'business', label: '商务舱' },
  { value: 'first', label: '头等舱' },
]
const QUICK_BUDGETS = [600, 800, 1000, 1500]
const todayIso = ref('')

function isoFromDate(d) {
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function localToday() {
  return isoFromDate(new Date())
}

function addDaysIso(iso, days) {
  const d = new Date(`${iso}T12:00:00`)
  d.setDate(d.getDate() + days)
  return isoFromDate(d)
}

function diffDaysIso(startIso, endIso) {
  return Math.round(
    (new Date(`${endIso}T12:00:00`).getTime() - new Date(`${startIso}T12:00:00`).getTime()) /
      86400000
  )
}

function localDateFromUtcIso(iso) {
  if (!iso) return ''
  const clean = String(iso).replace(' ', 'T')
  const d = new Date(`${clean.slice(0, 19)}Z`)
  return Number.isNaN(d.getTime()) ? '' : isoFromDate(d)
}

function validUntilToIso(dateStr) {
  if (!dateStr) return null
  const d = new Date(`${dateStr}T23:59:59`)
  if (Number.isNaN(d.getTime())) throw new Error('有效期格式不正确')
  if (d.getTime() <= Date.now()) throw new Error('有效期必须晚于当前时间')
  return d.toISOString()
}

function emptyCreateForm() {
  const today = localToday()
  const date = addDaysIso(today, 2)
  return {
    tripType: 'oneway',
    origin: '',
    destination: '',
    dateMode: 'single',
    date,
    dateStart: addDaysIso(today, 1),
    dateEnd: addDaysIso(today, 7),
    backDate: addDaysIso(date, 3),
    budget: '',
    quantity: 1,
    timePref: '',
    directOnly: false,
    cabin: '',
    airline: '',
    flightNo: '',
    validUntil: addDaysIso(today, 7),
  }
}

function emptyEditForm() {
  return {
    dateMode: 'single',
    date: '',
    dateStart: '',
    dateEnd: '',
    backDate: '',
    budget: '',
    quantity: 1,
    timePref: '',
    directOnly: false,
    cabin: '',
    airline: '',
    flightNo: '',
    validUntil: '',
  }
}

// 新建委托弹层（表单）
const sheetOpen = ref(false)
const submitting = ref(false)
const createError = ref('')
const createForm = reactive(emptyCreateForm())
const serviceStatus = ref(null)
const refreshingOrder = ref(null)
const payOrderNos = reactive({})

async function loadServiceStatus() {
  try {
    serviceStatus.value = await api.serviceStatus()
  } catch {
    serviceStatus.value = null
  }
}

const liveReady = computed(
  () =>
    Boolean(serviceStatus.value) &&
    serviceStatus.value.real_flight_enabled &&
    serviceStatus.value.real_flight_poller_ready
)

// 结构化改委托弹层
const editOrder = ref(null)
const editForm = reactive(emptyEditForm())
const editBusy = ref(false)
const editError = ref('')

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
      return `已确认付款 · ${d.quantity} 张 · 共 ¥${d.total_price}${d.order_no ? ` · 飞猪订单 ${d.order_no}` : ''}`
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

/* ---------- 结构化新建委托（用户自己选择条件，不经大模型） ---------- */

const createSummary = computed(() => {
  const f = createForm
  const parts = []
  const origin = f.origin.trim() || '出发地'
  const dest = f.destination.trim() || '目的地'
  parts.push(`${origin} → ${dest}`)
  if (f.tripType === 'roundtrip') {
    parts.push('往返')
    parts.push(`去 ${f.date ? formatDate(f.date) : '未选'}`)
    parts.push(`回 ${f.backDate ? formatDate(f.backDate) : '未选'}`)
  } else if (f.dateMode === 'window') {
    parts.push(
      `${f.dateStart ? formatDate(f.dateStart) : '未选'} 至 ${f.dateEnd ? formatDate(f.dateEnd) : '未选'} 任一天`
    )
  } else {
    parts.push(f.date ? formatDate(f.date) : '未选日期')
  }
  if (f.timePref) parts.push(TIME_LABEL[f.timePref] || f.timePref)
  if (f.directOnly) parts.push('只看直飞')
  if (f.cabin) parts.push(CABIN_LABEL[f.cabin] || f.cabin)
  if (f.airline) parts.push(f.airline)
  if (String(f.flightNo || '').trim()) parts.push(String(f.flightNo).trim().toUpperCase())
  parts.push(`${f.quantity || '—'} 张`)
  parts.push(f.budget !== '' && f.budget != null ? `预算 ¥${f.budget}/张` : '不限预算')
  return parts.join(' · ')
})

function parseBudget(raw) {
  if (raw === '' || raw === null || raw === undefined) return null
  const value = Number(raw)
  if (!Number.isInteger(value) || value <= 0 || value > 10_000_000) {
    throw new Error('预算请输入正整数（元），或留空表示不限预算')
  }
  return value
}

function parseQuantity(raw) {
  const value = Number(raw)
  if (!Number.isInteger(value) || value < 1 || value > 99) {
    throw new Error('数量请输入 1–99 的整数')
  }
  return value
}

function parseFlightNos(raw) {
  const list = String(raw || '')
    .split(/[,，\s]+/)
    .map((item) => item.trim().toUpperCase())
    .filter(Boolean)
  for (const flightNo of list) {
    if (!/^[A-Z0-9]{2}\d{3,5}$/.test(flightNo)) {
      throw new Error(`航班号「${flightNo}」格式不对，示例：MU5108（多个用逗号分隔）`)
    }
  }
  return list
}

function buildCreateSpec() {
  const f = createForm
  const today = localToday()
  const quantity = parseQuantity(f.quantity)
  const budget = parseBudget(f.budget)
  const validUntil = validUntilToIso(f.validUntil)
  const origin = f.origin.trim()
  const destination = f.destination.trim()
  if (!origin || !destination) throw new Error('请选择或填写出发地和目的地')
  if (origin === destination) throw new Error('出发地和目的地不能相同')
  const route = `${origin}-${destination}`
  // live_only：真实模式标记——只接受真实飞猪数据源事件，绝不落到 Mock 演示订单
  const conditions = { route, live_only: 'true' }
  let target = route
  if (f.tripType === 'roundtrip') {
    if (!f.date) throw new Error('请选择去程日期')
    if (!f.backDate) throw new Error('请选择回程日期')
    if (f.date < today) throw new Error('去程日期不能早于今天')
    if (f.backDate < f.date) throw new Error('回程日期不能早于去程日期')
    conditions.round_trip = '1'
    conditions.date = f.date
    conditions.back_route = `${destination}-${origin}`
    conditions.back_date = f.backDate
    target = `${route} 往返`
  } else if (f.dateMode === 'window') {
    if (!f.dateStart || !f.dateEnd) throw new Error('请选择日期窗口的最早和最晚出发日')
    if (f.dateStart < today) throw new Error('最早出发日期不能早于今天')
    if (f.dateEnd < f.dateStart) throw new Error('最晚出发日期不能早于最早出发日')
    if (diffDaysIso(f.dateStart, f.dateEnd) + 1 > 14) throw new Error('灵活日期窗口最长 14 天')
    conditions.date_start = f.dateStart
    conditions.date_end = f.dateEnd
  } else {
    if (!f.date) throw new Error('请选择出发日期')
    if (f.date < today) throw new Error('出发日期不能早于今天')
    conditions.date = f.date
  }
  const flightNos = parseFlightNos(f.flightNo)
  if (flightNos.length) {
    conditions.flight_no = flightNos.join(',')
    if (f.tripType !== 'roundtrip') target = `${flightNos[0]} ${route}`
  }
  if (f.timePref) conditions.time_pref = f.timePref
  if (f.directOnly) conditions.direct_only = 'true'
  if (f.cabin) conditions.cabin = f.cabin
  if (f.airline) conditions.airline = String(f.airline).trim()
  return {
    target,
    category: 'flight',
    conditions,
    quantity,
    budget_max: budget,
    alternatives: [],
    raw_text: '',
    parse_mode: 'rules',
    valid_until: validUntil,
  }
}

function openSheet() {
  todayIso.value = localToday()
  Object.assign(createForm, emptyCreateForm())
  createError.value = ''
  sheetOpen.value = true
  loadServiceStatus()
}

function closeSheet() {
  if (submitting.value) return
  sheetOpen.value = false
}

function swapRoute() {
  const origin = createForm.origin
  createForm.origin = createForm.destination
  createForm.destination = origin
}

function setQuickBudget(value) {
  createForm.budget = String(value)
}

async function submitOrder() {
  createError.value = ''
  let spec
  try {
    spec = buildCreateSpec()
  } catch (e) {
    createError.value = e.message
    return
  }
  requestNotifyOnGesture()
  submitting.value = true
  try {
    const { order } = await api.createOrder({ ...spec, user_id: userId.value })
    await api.activateOrder(order.id)
    sheetOpen.value = false
    showToast('好，开始帮你盯了')
    await refresh()
  } catch (e) {
    createError.value = e.message
  } finally {
    submitting.value = false
  }
}

/* ---------- 决策卡确认 / 拒绝 ---------- */

function isHttpUrl(url) {
  return /^https?:\/\//i.test(String(url || ''))
}

// 点击确认时同步预开新窗口（保留用户手势，避免 await 后弹窗被浏览器拦截）
function prepareJumpWindow() {
  let win = null
  try {
    win = window.open('', '_blank')
  } catch {
    win = null
  }
  if (win) {
    try {
      win.document.title = '正在跳转飞猪官方…'
      win.document.body.innerHTML =
        '<p style="font-family:system-ui,sans-serif;padding:24px;color:#334155;line-height:1.6">' +
        '已确认购买，正在跳转到飞猪官方页面…<br>请在官方页面自行完成付款（AI 不代付）。</p>'
    } catch {
      /* 部分浏览器 about:blank 写入受限，忽略，仍会跳转 */
    }
  }
  return win
}

function closeJumpWindow(win) {
  try {
    if (win && !win.closed) win.close()
  } catch {
    /* ignore */
  }
}

function jumpToPlatform(url, win) {
  if (win && !win.closed) {
    try {
      win.opener = null
      win.location.replace(url)
      return
    } catch {
      /* 落入当前页跳转 */
    }
  }
  // 弹窗被拦截 / 移动端 PWA 不支持新窗口：当前页直接跳转官方平台
  window.location.assign(url)
}

async function onConfirm(card) {
  const jumpWin = prepareJumpWindow()
  try {
    const { booking } = await api.confirmCard(card.id)
    if (booking.mode === 'booking_link') {
      if (!isHttpUrl(booking.url)) {
        closeJumpWindow(jumpWin)
        showToast('未拿到有效的官方购买链接，请稍后在待付款卡片重试')
        await refresh()
        return
      }
      showToast('已确认购买，正在跳转到飞猪官方页面…')
      notify('望航 · 已确认购买', '正在跳转飞猪官方页面，请自行完成付款（AI 不代付）')
      jumpToPlatform(booking.url, jumpWin)
    } else {
      closeJumpWindow(jumpWin)
      showToast(`订好了，订单号 ${booking.order_no}`)
      notify('望航 · 订好了', booking.order_no)
    }
    await refresh()
  } catch (e) {
    closeJumpWindow(jumpWin)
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
    const orderNo = String(payOrderNos[order.id] || '').trim()
    const { order: updated, done } = await api.confirmPayment(order.id, orderNo)
    delete payOrderNos[order.id]
    if (done) showToast(orderNo ? `已确认付款，订好了（订单 ${orderNo}）` : '已确认付款，订好了')
    else showToast(`已确认付款，继续帮你盯剩下的 ${updated.quantity} 张`)
    await refresh()
  } catch (e) {
    showToast(e.message)
    await refresh()
  }
}

async function refreshRealPrice(order) {
  if (refreshingOrder.value) return
  refreshingOrder.value = order.id
  try {
    const res = await api.refreshOrderPrice(order.id)
    const stats = res.stats || {}
    if (stats.skipped) {
      showToast('真实价格源暂时熔断，稍后会自动重试')
    } else if (stats.events > 0) {
      showToast(`真实查价完成：命中 ${stats.events} 个符合条件价格，已生成提醒`)
    } else if ((stats.failed || 0) >= (stats.queries || 1) && stats.failed > 0) {
      showToast('真实价格源暂时不可用，已记录健康状态，稍后自动重试')
    } else {
      showToast(`真实查价完成：查询 ${stats.queries || 0} 条日期，暂无符合条件的新低价`)
    }
    await refresh()
  } catch (e) {
    showToast(e.message || '真实查价失败')
  } finally {
    if (refreshingOrder.value === order.id) refreshingOrder.value = null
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

/* ---------- 结构化改委托（表单回填 + 只提交改动 patch，不经大模型） ---------- */

function openEdit(order) {
  todayIso.value = localToday()
  editOrder.value = order
  editError.value = ''
  Object.assign(editForm, emptyEditForm())
  const c = order.conditions || {}
  if (order.category === 'flight') {
    const isRoundTrip = c.round_trip === '1'
    editForm.dateMode = !isRoundTrip && c.date_start && c.date_end ? 'window' : 'single'
    editForm.date = c.date || ''
    editForm.dateStart = c.date_start || ''
    editForm.dateEnd = c.date_end || ''
    editForm.backDate = c.back_date || ''
    editForm.timePref = c.time_pref || ''
    editForm.directOnly = c.direct_only === 'true'
    editForm.cabin = c.cabin || ''
    editForm.airline = c.airline || ''
    editForm.flightNo = c.flight_no || ''
  } else {
    editForm.date = c.date || ''
  }
  editForm.budget = order.budget_max ?? ''
  editForm.quantity = order.quantity ?? 1
  editForm.validUntil = localDateFromUtcIso(order.valid_until_utc)
}

function closeEdit() {
  if (editBusy.value) return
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
    if (k === 'time_pref') return TIME_LABEL[v] || String(v)
    if (k === 'budget_max') return `¥${v}`
    return String(v)
  }
  return Object.entries(changes)
    .map(([k, pair]) => `${label[k] || k} ${val(k, pair[0])} → ${val(k, pair[1])}`)
    .join('；')
}

function buildEditPatch() {
  const order = editOrder.value
  const c = order.conditions || {}
  const patch = {}
  const today = localToday()
  if (order.category === 'flight') {
    if (c.round_trip === '1') {
      if (!editForm.date) throw new Error('请选择去程日期')
      if (!editForm.backDate) throw new Error('请选择回程日期')
      if (editForm.date < today) throw new Error('去程日期不能早于今天')
      if (editForm.backDate < editForm.date) throw new Error('回程日期不能早于去程日期')
      if (editForm.date !== (c.date || '')) patch.date = editForm.date
      if (editForm.backDate !== (c.back_date || '')) patch.back_date = editForm.backDate
    } else {
      const origWindow = Boolean(c.date_start && c.date_end)
      if (editForm.dateMode === 'window') {
        if (!editForm.dateStart || !editForm.dateEnd) throw new Error('请选择日期窗口的最早和最晚出发日')
        if (editForm.dateStart < today) throw new Error('最早出发日期不能早于今天')
        if (editForm.dateEnd < editForm.dateStart) throw new Error('最晚出发日期不能早于最早出发日')
        if (diffDaysIso(editForm.dateStart, editForm.dateEnd) + 1 > 14) {
          throw new Error('灵活日期窗口最长 14 天')
        }
        if (!origWindow) {
          patch.date = null
          patch.date_start = editForm.dateStart
          patch.date_end = editForm.dateEnd
        } else {
          if (editForm.dateStart !== c.date_start) patch.date_start = editForm.dateStart
          if (editForm.dateEnd !== c.date_end) patch.date_end = editForm.dateEnd
        }
      } else {
        if (!editForm.date) throw new Error('请选择出发日期')
        if (editForm.date < today) throw new Error('出发日期不能早于今天')
        if (origWindow) {
          patch.date = editForm.date
          patch.date_start = null
          patch.date_end = null
        } else if (editForm.date !== (c.date || '')) {
          patch.date = editForm.date
        }
      }
    }
    if (editForm.timePref !== (c.time_pref || '')) patch.time_pref = editForm.timePref || null
    if (Boolean(editForm.directOnly) !== (c.direct_only === 'true')) {
      patch.direct_only = editForm.directOnly ? 'true' : null
    }
    if (editForm.cabin !== (c.cabin || '')) patch.cabin = editForm.cabin || null
    const newAirline = String(editForm.airline || '').trim()
    if (newAirline !== (c.airline || '')) patch.airline = newAirline || null
    const flightNos = parseFlightNos(editForm.flightNo).join(',')
    if (flightNos !== String(c.flight_no || '').toUpperCase()) patch.flight_no = flightNos || null
  } else {
    if (!editForm.date) throw new Error('请选择日期')
    if (editForm.date < today) throw new Error('日期不能早于今天')
    if (editForm.date !== (c.date || '')) patch.date = editForm.date
  }
  const budget = parseBudget(editForm.budget)
  if ((order.budget_max ?? null) !== budget) patch.budget_max = budget
  const quantity = parseQuantity(editForm.quantity)
  if (Number(order.quantity) !== quantity) patch.quantity = quantity
  if (!editForm.validUntil) throw new Error('请选择有效期')
  if (editForm.validUntil !== localDateFromUtcIso(order.valid_until_utc)) {
    patch.valid_until = validUntilToIso(editForm.validUntil)
  }
  return patch
}

async function submitEdit() {
  if (!editOrder.value || editBusy.value) return
  editError.value = ''
  let patch
  try {
    patch = buildEditPatch()
  } catch (e) {
    editError.value = e.message
    return
  }
  if (!Object.keys(patch).length) {
    editError.value = '没有修改任何条件'
    return
  }
  editBusy.value = true
  try {
    const { changes } = await api.updateOrder(editOrder.value.id, undefined, patch)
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
  loadServiceStatus()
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
      notify('望航 · 蹲到了', msg.card.title)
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
      notify(`望航 · ${r.title || '出行提醒'}`, r.body || '')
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
      notify('望航 · 等待体检', `${msg.target || ''}：${summary}`.slice(0, 120))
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
        <span class="logo">望</span>
        <div class="m-brand-text">
          <h1>望航 <span class="role-tag">用户端</span></h1>
          <p>真实机票盯守 · 你选条件，剩下的交给我</p>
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
        <a class="btn green block" :href="po.payment.url" target="_blank" rel="noopener">去飞猪官方付款 →</a>
        <input
          v-model.trim="payOrderNos[po.id]"
          class="pay-order-input"
          type="text"
          maxlength="64"
          placeholder="付款后回填飞猪订单号（可选，写入回执/日历）"
        />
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
        <p class="empty-sub">点下面的按钮，选好条件就行</p>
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
          <button
            v-if="o.category === 'flight' && o.status === 'watching' && (o.conditions || {}).live_only === 'true'"
            class="link-btn"
            :disabled="refreshingOrder === o.id"
            @click="refreshRealPrice(o)"
          >{{ refreshingOrder === o.id ? '真实查价中…' : '立即查真实价' }}</button>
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
          <div class="h-meta">¥{{ c.price }} × {{ c.quantity }} 张<template v-if="c.ticket_price != null">（含税估算）</template> · {{ c.created_at_local }}</div>
        </div>
        <StatusBadge :status="c.status" />
      </div>
      <button v-if="pastCards.length > 3" class="more-btn" @click="showAllHistory = !showAllHistory">
        {{ showAllHistory ? '收起' : `查看全部 ${pastCards.length} 条` }}
      </button>
    </section>

    <p class="foot-note">只走官方渠道 · 一人一单 · 每一步都有记录</p>

    <div class="m-bottom">
      <button class="btn primary block" @click="openSheet">＋ 选条件，盯真实机票</button>
    </div>

    <!-- 新建委托弹层：结构化条件选择（不调用大模型） -->
    <div v-if="sheetOpen" class="sheet-mask" @click.self="closeSheet">
      <div class="sheet form-sheet" role="dialog" aria-modal="true" aria-label="新建蹲守条件">
        <div class="sheet-head form-head">
          <h2>新建蹲守 · 自己选条件</h2>
          <button class="x" aria-label="关闭新建弹层" @click="closeSheet">✕</button>
        </div>
        <p class="form-lead">只盯<b>真实飞猪机票价格</b>：所有条件由你亲自选择，系统不猜测、不经大模型改写，也绝不会用模拟订单代替真实结果。</p>
        <div class="live-status" :class="{ off: serviceStatus && !liveReady }">
          <template v-if="!serviceStatus">正在确认真实价格源状态…</template>
          <template v-else-if="liveReady">
            ✓ 真实飞猪价格源已启用 · 每 {{ Math.round((serviceStatus.interval_seconds || 1800) / 60) }} 分钟自动巡检
            <template v-if="serviceStatus.source_state === 'open'">（数据源熔断中，稍后自动重试）</template>
            <template v-else-if="serviceStatus.source_state === 'half_open'">（数据源试探恢复中）</template>
          </template>
          <template v-else>
            ⚠ 真实价格源未启用：请联系管理员在 backend/.env 开启 REAL_FLIGHT_ENABLED=true 并安装 FlyAI CLI 后重启；未启用时不会产生真实提醒，也不会生成演示订单。
          </template>
        </div>

        <div class="form-block">
            <div class="form-block-title">行程</div>
            <div class="seg">
              <button type="button" :class="{ active: createForm.tripType === 'oneway' }" @click="createForm.tripType = 'oneway'">单程</button>
              <button type="button" :class="{ active: createForm.tripType === 'roundtrip' }" @click="createForm.tripType = 'roundtrip'">往返</button>
            </div>
            <div class="route-grid">
              <div class="field">
                <label for="f-origin">出发地</label>
                <input id="f-origin" v-model.trim="createForm.origin" list="city-options" type="text" maxlength="20" placeholder="选择或输入城市" />
              </div>
              <button type="button" class="swap-btn" title="交换出发地和目的地" aria-label="交换出发地和目的地" @click="swapRoute">⇄</button>
              <div class="field">
                <label for="f-dest">目的地</label>
                <input id="f-dest" v-model.trim="createForm.destination" list="city-options" type="text" maxlength="20" placeholder="选择或输入城市" />
              </div>
            </div>
          </div>

          <div class="form-block">
            <div class="form-block-title">日期</div>
            <template v-if="createForm.tripType === 'roundtrip'">
              <div class="form-grid two">
                <div class="field">
                  <label for="f-date">去程日期</label>
                  <input id="f-date" v-model="createForm.date" type="date" :min="todayIso" />
                </div>
                <div class="field">
                  <label for="f-back">回程日期</label>
                  <input id="f-back" v-model="createForm.backDate" type="date" :min="createForm.date || todayIso" />
                </div>
              </div>
            </template>
            <template v-else>
              <div class="seg">
                <button type="button" :class="{ active: createForm.dateMode === 'single' }" @click="createForm.dateMode = 'single'">指定日期</button>
                <button type="button" :class="{ active: createForm.dateMode === 'window' }" @click="createForm.dateMode = 'window'">灵活日期 · 哪天便宜哪天走</button>
              </div>
              <div v-if="createForm.dateMode === 'single'" class="field">
                <label for="f-date">出发日期</label>
                <input id="f-date" v-model="createForm.date" type="date" :min="todayIso" />
              </div>
              <div v-else class="form-grid two">
                <div class="field">
                  <label for="f-start">最早出发</label>
                  <input id="f-start" v-model="createForm.dateStart" type="date" :min="todayIso" />
                </div>
                <div class="field">
                  <label for="f-end">最晚出发</label>
                  <input id="f-end" v-model="createForm.dateEnd" type="date" :min="createForm.dateStart || todayIso" />
                </div>
              </div>
              <p v-if="createForm.dateMode === 'window'" class="form-hint">窗口最长 14 天，系统会逐日查询并挑最便宜的一天。</p>
            </template>
          </div>

          <div class="form-block">
            <div class="form-block-title">预算与数量</div>
            <div class="form-grid two">
              <div class="field">
                <label for="f-budget">每张预算上限（元）</label>
                <input id="f-budget" v-model="createForm.budget" type="number" inputmode="numeric" min="1" step="1" placeholder="留空 = 不限预算" />
                <div class="quick-chips">
                  <button
                    v-for="b in QUICK_BUDGETS"
                    :key="b"
                    type="button"
                    class="chip-mini"
                    :class="{ active: String(createForm.budget) === String(b) }"
                    @click="setQuickBudget(b)"
                  >¥{{ b }}</button>
                </div>
                <p class="form-hint">预算按<b>含税估算价</b>比较：票面价 + 机场建设费 + 燃油附加费（以飞猪官方页面为准）。</p>
              </div>
              <div class="field">
                <label for="f-qty">需要几张</label>
                <input id="f-qty" v-model.number="createForm.quantity" type="number" inputmode="numeric" min="1" max="99" step="1" />
              </div>
            </div>
          </div>

          <div class="form-block">
            <div class="form-block-title">偏好（可选，不选 = 不限）</div>
            <div class="form-grid two">
              <div class="field">
                <label for="f-time">起飞时段</label>
                <select id="f-time" v-model="createForm.timePref">
                  <option v-for="o in TIME_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
                </select>
              </div>
              <div class="field">
                <label for="f-cabin">舱等</label>
                <select id="f-cabin" v-model="createForm.cabin">
                  <option v-for="o in CABIN_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
                </select>
              </div>
              <div class="field">
                <label for="f-airline">航司</label>
                <select id="f-airline" v-model="createForm.airline">
                  <option value="">不限航司</option>
                  <option v-for="a in AIRLINE_OPTIONS" :key="a" :value="a">{{ a }}</option>
                </select>
              </div>
              <div class="field">
                <label for="f-flightno">指定航班号（可选）</label>
                <input id="f-flightno" v-model.trim="createForm.flightNo" type="text" maxlength="80" placeholder="如 MU5108，多个用逗号" />
              </div>
            </div>
            <label class="check-row">
              <input v-model="createForm.directOnly" type="checkbox" />
              <span>只看直飞（不接受中转）</span>
            </label>
          </div>

        <div class="form-block compact">
          <div class="field">
            <label for="f-valid">有效至（到期自动结束）</label>
            <input id="f-valid" v-model="createForm.validUntil" type="date" :min="todayIso" />
          </div>
        </div>

        <div class="form-summary">
          <span>将按以下条件盯守</span>
          <b>{{ createSummary }}</b>
        </div>
        <p v-if="createError" class="err">{{ createError }}</p>
        <div class="sheet-actions">
          <button class="btn ghost" :disabled="submitting" @click="closeSheet">取消</button>
          <button class="btn primary grow" :disabled="submitting" @click="submitOrder">
            {{ submitting ? '正在开始…' : '就按这些条件，开始盯' }}
          </button>
        </div>
        <datalist id="city-options">
          <option v-for="c in CITY_OPTIONS" :key="c" :value="c" />
        </datalist>
      </div>
    </div>

    <!-- 结构化改委托弹层（表单回填，只提交改动项） -->
    <div v-if="editOrder" class="sheet-mask" @click.self="closeEdit">
      <div class="sheet form-sheet" role="dialog" aria-modal="true" aria-label="修改蹲守条件">
        <div class="sheet-head form-head">
          <h2>修改「{{ editOrder.target }}」的条件</h2>
          <button class="x" aria-label="关闭修改弹层" @click="closeEdit">✕</button>
        </div>
        <p class="form-lead">直接调整下面条件，系统只提交你改动的项，不经大模型改写。</p>
        <p v-if="editOrder.category === 'flight'" class="form-hint route-hint">
          航线：{{ (editOrder.conditions || {}).route }}（如需更换航线或目标，请取消后重新新建）
        </p>

        <template v-if="editOrder.category === 'flight'">
          <div class="form-block">
            <div class="form-block-title">日期</div>
            <template v-if="(editOrder.conditions || {}).round_trip === '1'">
              <div class="form-grid two">
                <div class="field">
                  <label for="e-date">去程日期</label>
                  <input id="e-date" v-model="editForm.date" type="date" :min="todayIso" />
                </div>
                <div class="field">
                  <label for="e-back">回程日期</label>
                  <input id="e-back" v-model="editForm.backDate" type="date" :min="editForm.date || todayIso" />
                </div>
              </div>
            </template>
            <template v-else>
              <div class="seg">
                <button type="button" :class="{ active: editForm.dateMode === 'single' }" @click="editForm.dateMode = 'single'">指定日期</button>
                <button type="button" :class="{ active: editForm.dateMode === 'window' }" @click="editForm.dateMode = 'window'">灵活日期</button>
              </div>
              <div v-if="editForm.dateMode === 'single'" class="field">
                <label for="e-date">出发日期</label>
                <input id="e-date" v-model="editForm.date" type="date" :min="todayIso" />
              </div>
              <div v-else class="form-grid two">
                <div class="field">
                  <label for="e-start">最早出发</label>
                  <input id="e-start" v-model="editForm.dateStart" type="date" :min="todayIso" />
                </div>
                <div class="field">
                  <label for="e-end">最晚出发</label>
                  <input id="e-end" v-model="editForm.dateEnd" type="date" :min="editForm.dateStart || todayIso" />
                </div>
              </div>
            </template>
          </div>

          <div class="form-block">
            <div class="form-block-title">预算与数量</div>
            <div class="form-grid two">
              <div class="field">
                <label for="e-budget">每张预算上限（元）</label>
                <input id="e-budget" v-model="editForm.budget" type="number" inputmode="numeric" min="1" step="1" placeholder="留空 = 不限预算" />
                <p class="form-hint">按含税估算价比较（票面价 + 机场建设费 + 燃油附加费）。</p>
              </div>
              <div class="field">
                <label for="e-qty">需要几张</label>
                <input id="e-qty" v-model.number="editForm.quantity" type="number" inputmode="numeric" min="1" max="99" step="1" />
              </div>
            </div>
          </div>

          <div class="form-block">
            <div class="form-block-title">偏好（不选 = 不限）</div>
            <div class="form-grid two">
              <div class="field">
                <label for="e-time">起飞时段</label>
                <select id="e-time" v-model="editForm.timePref">
                  <option v-for="o in TIME_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
                </select>
              </div>
              <div class="field">
                <label for="e-cabin">舱等</label>
                <select id="e-cabin" v-model="editForm.cabin">
                  <option v-for="o in CABIN_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
                </select>
              </div>
              <div class="field">
                <label for="e-airline">航司</label>
                <select id="e-airline" v-model="editForm.airline">
                  <option value="">不限航司</option>
                  <option v-for="a in AIRLINE_OPTIONS" :key="a" :value="a">{{ a }}</option>
                  <option v-if="editForm.airline && !AIRLINE_OPTIONS.includes(editForm.airline)" :value="editForm.airline">{{ editForm.airline }}</option>
                </select>
              </div>
              <div class="field">
                <label for="e-flightno">指定航班号（可选）</label>
                <input id="e-flightno" v-model.trim="editForm.flightNo" type="text" maxlength="80" placeholder="留空 = 不限航班" />
              </div>
            </div>
            <label class="check-row">
              <input v-model="editForm.directOnly" type="checkbox" />
              <span>只看直飞（不接受中转）</span>
            </label>
          </div>
        </template>

        <template v-else>
          <div class="form-block">
            <div class="form-block-title">日期、数量与预算</div>
            <div class="form-grid two">
              <div class="field">
                <label for="e-other-date">日期</label>
                <input id="e-other-date" v-model="editForm.date" type="date" :min="todayIso" />
              </div>
              <div class="field">
                <label for="e-other-qty">数量</label>
                <input id="e-other-qty" v-model.number="editForm.quantity" type="number" inputmode="numeric" min="1" max="99" step="1" />
              </div>
            </div>
            <div class="field">
              <label for="e-other-budget">预算（元，可选）</label>
              <input id="e-other-budget" v-model="editForm.budget" type="number" inputmode="numeric" min="1" step="1" placeholder="留空 = 不限预算" />
            </div>
          </div>
        </template>

        <div class="form-block compact">
          <div class="field">
            <label for="e-valid">有效至（到期自动结束）</label>
            <input id="e-valid" v-model="editForm.validUntil" type="date" :min="todayIso" />
          </div>
        </div>
        <p v-if="editError" class="err">{{ editError }}</p>
        <div class="sheet-actions">
          <button class="btn ghost" :disabled="editBusy" @click="closeEdit">取消</button>
          <button class="btn primary grow" :disabled="editBusy" @click="submitEdit">
            {{ editBusy ? '正在保存…' : '保存修改' }}
          </button>
        </div>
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
          「望航」帮你盯着<b>真实飞猪机票价格和余票</b>：<b>所有条件由你自己选择</b>，不靠大模型猜测你的意思，也绝不使用模拟/演示订单；<b>降价才来找你，你不确认，它绝不下单、更不代付。</b>
        </p>

        <div class="manual-list">
          <div class="manual-step">
            <span class="manual-no">1</span>
            <div>
              <b>自己选条件，开始盯真实机票</b>
              <p>点底部「＋ 选条件，盯真实机票」，逐项选择：行程（单程/往返）、出发地与目的地、日期（指定日期 / 灵活日期窗口 / 往返去回程）、预算与张数，以及偏好（起飞时段、只看直飞、舱等、航司、指定航班号）和有效期。</p>
              <p>所有条件由你亲自点选，<b>系统不猜测、不经大模型改写</b>；底部会实时显示条件摘要，确认无误后点「就按这些条件，开始盯」。该委托只绑定真实飞猪数据源：若真实价格源未启用，表单顶部会明确提示；后台会按周期自动巡检，也可在委托下点「立即查真实价」马上查一次。同一目标同时只保留一张进行中的委托，只走官方渠道。</p>
            </div>
          </div>
          <div class="manual-step">
            <span class="manual-no">2</span>
            <div>
              <b>蹲到票了，怎么确认</b>
              <p>命中后手机上会弹出「决策卡」，带<b>含税估算价</b>（票面价 + 机场建设费 + 燃油附加费，附明细）、理由、同航线比价与确认倒计时；预算也按含税估算价比较。点「同意购买，去飞猪下单 →」后，系统锁定意向价并<b>直接跳转到飞猪官方购买页面</b>（优先打开新标签页；若被浏览器拦截则在当前页直接打开）；点「不要了」或超时未确认，会继续帮你蹲守。</p>
              <p>到飞猪官方页面后请自行完成付款（AI 不代付）。付完回到本页点「我已经付好了」，可顺手回填飞猪真实订单号，它会写入回执与导出的日历；没付就点「没付，继续盯」。</p>
            </div>
          </div>
          <div class="manual-step">
            <span class="manual-no">3</span>
            <div>
              <b>改条件、看走势、取消</b>
              <p>委托卡片下方点「改一下」，会用表单回填当前条件：直接调整预算、日期/日期窗口、张数、起飞时段、只看直飞、航司、舱等、航班号或有效期，保存时只提交你真正改动的项，<b>不经大模型改写</b>。如需更换航线或目标，请取消后按新条件重新新建。</p>
              <p>「看价格走势」可看近 7 天同航线最低含税估算价变化；「取消」会终止本次蹲守。</p>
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
              <p>点页面顶部「开启通知」可授权浏览器系统通知（HTTPS 或 localhost 下更完整）；未授权时，页面打开期间仍会弹站内提醒。顶部显示「在线」表示实时连接正常；断线时会自动重连，并每 15 秒轮询兜底。管理员在 backend/.env 配置飞书/企微群机器人 Webhook 后，即使页面关闭，决策卡与出行提醒也会推送到手机。</p>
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
              <p>· <b>为什么没收到决策卡？</b> 超出预算、时段不符等条件不满足时不会打扰你；免打扰时段会先暂存，结束后补发；真实数据源异常时会自动熔断，稍后重试且不会用演示数据冒充。可点「立即查真实价」查看当前结果。</p>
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
          <p class="ins-sub">预算与历史命中均按含税估算价（票面价 + 机场建设费 + 燃油附加费）统计；升级前只含票面价的旧快照不参与分析。</p>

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
.pay-order-input {
  width: 100%;
  margin-top: 9px;
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 9px 10px;
  font-size: 13px;
  outline: none;
}
.pay-order-input:focus { border-color: var(--primary); background: #fff; }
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

/* 结构化条件选择表单 */
.form-sheet { max-height: 90vh; }
.form-head { position: sticky; top: 0; z-index: 2; background: var(--card); padding-bottom: 8px; }
.form-lead {
  font-size: 12.5px;
  color: var(--text-2);
  line-height: 1.55;
  background: var(--primary-soft);
  border-radius: 10px;
  padding: 8px 10px;
  margin-bottom: 6px;
}
.live-status {
  font-size: 12px;
  line-height: 1.55;
  color: var(--green);
  background: var(--green-soft);
  border-radius: 10px;
  padding: 7px 10px;
  margin-bottom: 4px;
}
.live-status.off { color: var(--red); background: var(--red-soft); }
.form-block { margin-top: 10px; }
.form-block.compact { margin-top: 8px; }
.form-block-title { font-size: 12.5px; font-weight: 700; color: var(--text-2); margin-bottom: 6px; }
.form-grid { display: grid; gap: 8px 10px; }
.form-grid.two { grid-template-columns: 1fr 1fr; }
.field { display: flex; flex-direction: column; gap: 4px; min-width: 0; margin-bottom: 2px; }
.field label { font-size: 12px; color: var(--text-3); font-weight: 600; }
.field input,
.field select {
  width: 100%;
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 8px 10px;
  font-size: 14px;
  color: var(--text);
  outline: none;
  min-height: 38px;
}
.field input:focus,
.field select:focus { border-color: var(--primary); background: #fff; }
.field input::placeholder { color: #a3abb8; }
.route-grid { display: grid; grid-template-columns: 1fr auto 1fr; gap: 8px; align-items: end; }
.swap-btn {
  width: 34px;
  height: 38px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--card);
  color: var(--primary);
  font-size: 16px;
}
.swap-btn:hover { border-color: var(--primary); background: var(--primary-soft); }
.seg { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.seg button {
  flex: 1 1 auto;
  min-height: 34px;
  padding: 6px 10px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--bg);
  color: var(--text-2);
  font-size: 12.5px;
  white-space: nowrap;
}
.seg button.active {
  background: var(--primary-soft);
  border-color: var(--primary);
  color: var(--primary-dark);
  font-weight: 700;
}
.seg.three button { font-size: 12px; padding: 6px 4px; }
.quick-chips { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 5px; }
.chip-mini {
  border: 1px solid var(--line);
  background: var(--card);
  color: var(--text-3);
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 11px;
}
.chip-mini.active { border-color: var(--primary); color: var(--primary); background: var(--primary-soft); }
.check-row { display: flex; align-items: center; gap: 7px; margin-top: 9px; font-size: 13px; color: var(--text-2); }
.check-row input { width: 16px; height: 16px; accent-color: var(--primary); }
.form-hint { font-size: 11.5px; color: var(--text-3); line-height: 1.5; margin-top: 5px; }
.route-hint { margin: -2px 0 4px; }
.form-summary {
  margin-top: 10px;
  background: var(--bg);
  border-radius: 10px;
  padding: 9px 11px;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.form-summary span { font-size: 11.5px; color: var(--text-3); }
.form-summary b { font-size: 12.5px; color: var(--text); line-height: 1.55; word-break: break-word; }
.form-sheet .sheet-actions {
  position: sticky;
  bottom: 0;
  background: var(--card);
  padding-top: 8px;
  padding-bottom: 2px;
}
</style>
