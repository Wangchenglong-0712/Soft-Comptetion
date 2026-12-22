<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { api, ensureUser, getUserCreds, resetUserIdentity, setDemoMode, setUserCreds, verifyUserCreds } from '../api'
import { connectWS, onWSMessage, onWSStatus } from '../ws'
import StatusBadge from '../components/StatusBadge.vue'
import DecisionCardItem from '../components/DecisionCardItem.vue'
import UserOrderCard from '../components/UserOrderCard.vue'
import UserManualSheet from '../components/UserManualSheet.vue'
import UserDataSheet from '../components/UserDataSheet.vue'
import AgentChatSheet from '../components/AgentChatSheet.vue'
import { CABIN_LABEL, TIME_LABEL, formatDate } from '../utils/order'

const wsOk = ref(false)
const orders = ref([])
const cards = ref([])
const toast = ref('')
const route = useRoute()
const demoMode = ref(route.path === '/demo')
const resettingDemo = ref(false)
const notifyPerm = ref('default') // default | granted | denied | unsupported
let offMsg = null
let offStatus = null
let pollTimer = null
let offVisibility = null

// 用户端身份：首次打开自动匿名注册（user_id + user_secret 存 localStorage），
// 只看/只操作自己的委托与决策卡；不需要管理员口令，也不需要登录
const userId = ref('')

// 结构化条件选择 + 可选 AI 帮填草稿（所有字段最终由用户确认提交）
const CITY_OPTIONS = [
  '福州', '成都', '北京', '上海', '广州', '深圳', '杭州', '重庆', '西安', '厦门',
  '昆明', '南京', '武汉', '长沙', '青岛', '三亚', '海口', '天津', '郑州', '济南',
  '大连', '沈阳', '哈尔滨', '长春', '贵阳', '南宁', '兰州', '太原', '乌鲁木齐',
  '呼和浩特', '银川', '西宁', '南昌', '合肥', '石家庄', '宁波', '温州', '珠海',
  '无锡', '桂林', '丽江', '泉州', '揭阳', '绵阳', '泸州', '宜宾', '南充', '万州',
  '香港', '澳门', '台北', '东京', '大阪', '首尔', '新加坡', '曼谷', '吉隆坡',
  '伦敦', '巴黎', '法兰克福', '纽约', '洛杉矶', '悉尼', '墨尔本', '迪拜',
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
  { value: '红眼', label: '凌晨/红眼（00–05 点）' },
]
const FARE_TIER_OPTIONS = [
  { value: '', label: '不限票价档位' },
  { value: 'economy_full', label: '经济舱全价档' },
  { value: 'economy_standard', label: '经济舱标准/折扣档' },
  { value: 'economy_discount', label: '经济舱特价档' },
  { value: 'business_flex', label: '商务舱（灵活）' },
  { value: 'first_flex', label: '头等舱（灵活）' },
  { value: 'basic', label: '特价基础档（不可退改）' },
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
    roundtripWindow: false,
    backDateStart: addDaysIso(date, 3),
    backDateEnd: addDaysIso(date, 5),
    legs: [
      { origin: '', destination: '', date: addDaysIso(today, 2), budget: '', quantity: '' },
      { origin: '', destination: '', date: addDaysIso(today, 5), budget: '', quantity: '' },
    ],
    budget: '',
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
    roundtripWindow: false,
    backDateStart: '',
    backDateEnd: '',
    budget: '',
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
    validUntil: '',
  }
}

function passengerMixOf(form) {
  const adults = Number(form.adults ?? 1)
  const children = Number(form.children ?? 0)
  const infants = Number(form.infants ?? 0)
  if (!Number.isInteger(adults) || adults < 1 || adults > 99) throw new Error('成人数需为 1–99 的整数')
  if (!Number.isInteger(children) || children < 0 || children > 99) throw new Error('儿童数需为 0–99 的整数')
  if (!Number.isInteger(infants) || infants < 0 || infants > 99) throw new Error('婴儿数需为 0–99 的整数')
  if (infants > adults) throw new Error('婴儿数不能超过成人数（每名成人最多带 1 名不占座婴儿）')
  if (adults + children > 99) throw new Error('占座乘客（成人+儿童）不能超过 99 人')
  const seats = adults + children
  const active = adults !== 1 || children > 0 || infants > 0
  return { adults, children, infants, seats, active }
}

const createPassengerMix = computed(() => {
  try {
    return passengerMixOf(createForm)
  } catch {
    return { adults: 1, children: 0, infants: 0, seats: 1, active: false }
  }
})
const editPassengerMix = computed(() => {
  try {
    return passengerMixOf(editForm)
  } catch {
    return { adults: 1, children: 0, infants: 0, seats: 1, active: false }
  }
})

function addCreateLeg() {
  if (createForm.legs.length >= 4) return
  const lastDate = createForm.legs[createForm.legs.length - 1]?.date || localToday()
  createForm.legs.push({
    origin: '',
    destination: '',
    date: addDaysIso(lastDate, 2),
    budget: '',
    quantity: '',
  })
}

function removeCreateLeg(index) {
  if (createForm.legs.length <= 2) return
  createForm.legs.splice(index, 1)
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
const pendingCards = computed(() => cards.value.filter((c) => c.status === 'pending'))
const pastCards = computed(() => cards.value.filter((c) => c.status !== 'pending'))
const activeOrders = computed(() => orders.value.filter((o) => ACTIVE.includes(o.status)))
const finishedOrders = computed(() => orders.value.filter((o) => !ACTIVE.includes(o.status)))
function paymentLegLabel(po) {
  const leg = po && po.payment && po.payment.leg
  if (!leg) return ''
  const cond = (po && po.conditions) || {}
  if (leg === 'out') return '去程'
  if (leg === 'back') return '回程'
  const idx = Array.isArray(cond.legs) ? cond.legs.findIndex((l) => l.id === leg) : -1
  return idx >= 0 ? `第${idx + 1}程` : String(leg)
}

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

// 「我的数据」：导出 JSON 审计包 / 彻底删除（二次确认）/ 身份恢复码
const dataSheetOpen = ref(false)
const aiPolicy = ref(null)
const aiPolicyBusy = ref(false)
const agentOpen = ref(false)
// 顶部「✨ AI 智能体」首次引导提示：点开一次后消失并记住
const AGENT_ENTRY_SEEN_KEY = 'ww_agent_entry_seen_v1'
let agentEntrySeenInit = false
try {
  agentEntrySeenInit = localStorage.getItem(AGENT_ENTRY_SEEN_KEY) === '1'
} catch {
  /* localStorage 不可用时按未看过处理 */
}
const agentEntrySeen = ref(agentEntrySeenInit)
const dataBusy = ref('')
const deleteArmed = ref(false)
const recoveryCodeInput = ref('')
const recoveryBusy = ref(false)
const recoveryCopied = ref(false)
const transferCode = ref(null)
const transferCodeBusy = ref(false)
const transferClaimInput = ref('')
const transferClaimBusy = ref(false)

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

/* ---------- AI+ 能力状态（P1/P2） ---------- */
// P1-5 价格预测 / 时机评分
const forecastOrder = ref(null)
const forecastByOrder = ref({})
const forecastLoading = ref(false)
const forecastError = ref('')
const activeForecast = computed(() =>
  forecastOrder.value ? forecastByOrder.value[forecastOrder.value.id] || null : null
)

// P1-6 偏好记忆
const prefOpen = ref(false)
const prefLoading = ref(false)
const prefSaving = ref(false)
const prefError = ref('')
const prefProfile = ref(null)
const prefForm = reactive({
  time_pref: '', direct_only: false, cabin: '', airline: '',
  quantity: '', budget_max: '', route: '',
})

// P1-7 跨端连接（飞书机器人 / PWA 分享）
const bindOpen = ref(false)
const bindLoading = ref(false)
const bindCode = ref(null)
const bindings = ref([])
const bindError = ref('')

// P2-2 多模态行程规划
const tripOrder = ref(null)
const tripPlan = ref(null)
const tripLoading = ref(false)
const tripError = ref('')
const tripNotes = ref('')
const tripImageBase64 = ref('')
const tripImageType = ref('image/png')
const tripImageName = ref('')

// P2-3 共享委托 / 搭子
const shareOpen = ref(false)
const shareOrder = ref(null)
const shareData = ref(null)
const shareList = ref([])
const shareLoading = ref(false)
const shareError = ref('')
const shareJoinCode = ref('')
const shareJoinName = ref('')
const shareJoinPrefs = reactive({ budget_max: '', time_pref: '', direct_only: false, airline: '' })
const shareJoining = ref(false)

// AI 模拟下单核价智能体（只读打开官方下单页观察费用；登录/验证码不绕过）
const fareProbeOrder = ref(null)
const fareProbeLoading = ref(false)
const fareProbeError = ref('')
const fareProbeResult = ref(null)

// AI 帮填（创建表单内）
const aiDraftText = ref('')
const aiDraftBusy = ref(false)
const aiDraftError = ref('')
const aiDraftResult = ref(null)
const aiDraftImageBase64 = ref('')
const aiDraftImageType = ref('image/png')
const aiDraftImageName = ref('')
const aiStatus = ref(null)
const SOURCE_LABEL = {
  cloud_llm: '云端大模型',
  cloud_vision: '多模态识别',
  local_model: '本地端侧模型',
  rules: '规则兜底',
  none: '—',
}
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

function openAgent() {
  if (!agentEntrySeen.value) {
    agentEntrySeen.value = true
    try {
      localStorage.setItem(AGENT_ENTRY_SEEN_KEY, '1')
    } catch {
      /* localStorage 不可用时仅本次页面隐藏提示 */
    }
  }
  agentOpen.value = true
}

function onManualKeydown(event) {
  if (event.key === 'Escape' && manualOpen.value) closeManual()
}

async function loadAiPolicy() {
  try {
    const res = await api.getAiPolicy()
    aiPolicy.value = res.ai_policy || null
  } catch {
    aiPolicy.value = null
  }
}

async function toggleAiPolicy() {
  if (aiPolicyBusy.value || !aiPolicy.value) return
  aiPolicyBusy.value = true
  try {
    const nextEnabled = !aiPolicy.value.cloud_ai_enabled
    const res = await api.updateAiPolicy(nextEnabled)
    aiPolicy.value = res.ai_policy || null
    showToast(
      nextEnabled
        ? '已允许云端 AI'
        : '已开启仅本地 AI：文本/截图/工具摘要不再发送到云端大模型'
    )
  } catch (e) {
    showToast(e.message || '更新 AI 数据边界失败')
  } finally {
    aiPolicyBusy.value = false
  }
}

function openDataSheet() {
  deleteArmed.value = false
  dataSheetOpen.value = true
  loadAiPolicy()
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

function encodeRecoveryCode(creds) {
  return 'WW1:' + btoa(JSON.stringify({ u: creds.userId, s: creds.userSecret }))
}

function decodeRecoveryCode(raw) {
  const text = String(raw || '').trim()
  if (!text.startsWith('WW1:')) throw new Error('恢复码格式不正确（应以 WW1: 开头）')
  let data
  try {
    data = JSON.parse(atob(text.slice(4)))
  } catch {
    throw new Error('恢复码内容损坏或不是合法编码')
  }
  const userId = String((data && data.u) || '').trim()
  const userSecret = String((data && data.s) || '').trim()
  if (!userId || !userSecret) throw new Error('恢复码缺少身份信息')
  return { userId, userSecret }
}

async function copyRecoveryCode() {
  const creds = getUserCreds()
  if (!creds) {
    showToast('当前没有可备份的匿名身份')
    return
  }
  const code = encodeRecoveryCode(creds)
  try {
    await navigator.clipboard.writeText(code)
    recoveryCopied.value = true
    setTimeout(() => (recoveryCopied.value = false), 3000)
    showToast('身份恢复码已复制，请妥善保管（等同于登录凭证）')
  } catch {
    window.prompt('复制身份恢复码（等同于登录凭证，请勿泄露）', code)
  }
}

async function restoreIdentity() {
  if (recoveryBusy.value) return
  let creds
  try {
    creds = decodeRecoveryCode(recoveryCodeInput.value)
  } catch (e) {
    showToast(e.message || '恢复码格式不正确')
    return
  }
  recoveryBusy.value = true
  try {
    const me = await verifyUserCreds(creds.userId, creds.userSecret)
    setUserCreds(creds.userId, creds.userSecret)
    userId.value = me.user_id
    receiptsByOrder.value = {}
    auditByOrder.value = {}
    remindersByOrder.value = {}
    trendsByOrder.value = {}
    expandedOrder.value = null
    expandedTrend.value = null
    recoveryCodeInput.value = ''
    deleteArmed.value = false
    dataSheetOpen.value = false
    connectWS({ userId: creds.userId, userSecret: creds.userSecret })
    showToast(`已恢复匿名身份 ${me.user_id}`)
    await refresh()
  } catch (e) {
    showToast(e.status === 401 ? '恢复码无效或身份已不存在' : e.message || '身份恢复失败')
  } finally {
    recoveryBusy.value = false
  }
}

async function generateTransferCode() {
  if (transferCodeBusy.value) return
  transferCodeBusy.value = true
  try {
    const res = await api.createTransferCode()
    transferCode.value = res.transfer_code
    showToast('设备迁移码已生成，10 分钟内有效且仅可使用一次')
  } catch (e) {
    showToast(e.message || '生成迁移码失败')
  } finally {
    transferCodeBusy.value = false
  }
}

async function claimTransferIdentity() {
  if (transferClaimBusy.value) return
  transferClaimBusy.value = true
  try {
    const res = await api.claimTransferCode(transferClaimInput.value, 'new-device')
    setUserCreds(res.user_id, res.user_secret)
    userId.value = res.user_id
    receiptsByOrder.value = {}
    auditByOrder.value = {}
    remindersByOrder.value = {}
    trendsByOrder.value = {}
    expandedOrder.value = null
    expandedTrend.value = null
    transferClaimInput.value = ''
    deleteArmed.value = false
    dataSheetOpen.value = false
    connectWS({ userId: res.user_id, userSecret: res.user_secret })
    showToast(`已迁移到新设备身份 ${res.user_id}`)
    await refresh()
  } catch (e) {
    showToast(e.message || '迁移码无效或已过期')
  } finally {
    transferClaimBusy.value = false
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

/* ---------- 结构化新建委托（可手动选择，也可用 AI 帮填草稿后确认） ---------- */

const createSummary = computed(() => {
  const f = createForm
  const parts = []
  if (f.tripType === 'multicity') {
    for (const [idx, leg] of (f.legs || []).entries()) {
      parts.push(`第${idx + 1}程 ${leg.origin || '出发'}→${leg.destination || '到达'} ${leg.date ? formatDate(leg.date) : '未选'}`)
      const bits = []
      if (leg.budget) bits.push(`¥${leg.budget}`)
      if (leg.quantity) bits.push(`${leg.quantity}张`)
      if (bits.length) parts.push(bits.join('/'))
    }
  } else {
    const origin = f.origin.trim() || '出发地'
    const dest = f.destination.trim() || '目的地'
    parts.push(`${origin} → ${dest}`)
    if (f.tripType === 'roundtrip') {
      parts.push('往返')
      if (f.roundtripWindow) {
        parts.push(`去 ${f.dateStart ? formatDate(f.dateStart) : '未选'}–${f.dateEnd ? formatDate(f.dateEnd) : '未选'} 任一天`)
        parts.push(`回 ${f.backDateStart ? formatDate(f.backDateStart) : '未选'}–${f.backDateEnd ? formatDate(f.backDateEnd) : '未选'} 任一天`)
      } else {
        parts.push(`去 ${f.date ? formatDate(f.date) : '未选'}`)
        parts.push(`回 ${f.backDate ? formatDate(f.backDate) : '未选'}`)
      }
    } else if (f.dateMode === 'window') {
      parts.push(
        `${f.dateStart ? formatDate(f.dateStart) : '未选'} 至 ${f.dateEnd ? formatDate(f.dateEnd) : '未选'} 任一天`
      )
    } else {
      parts.push(f.date ? formatDate(f.date) : '未选日期')
    }
  }
  if (f.timePref) parts.push(TIME_LABEL[f.timePref] || f.timePref)
  if (f.directOnly) parts.push('只看直飞')
  if (f.cabin) parts.push(CABIN_LABEL[f.cabin] || f.cabin)
  if (f.airline) parts.push(f.airline)
  if (String(f.flightNo || '').trim()) parts.push(String(f.flightNo).trim().toUpperCase())
  if (f.arriveBefore) parts.push(`${f.arriveBefore} 前到达`)
  if (f.maxDurationHours) parts.push(`全程≤${f.maxDurationHours}小时`)
  if (f.minBaggageKg !== '' && f.minBaggageKg != null) parts.push(`需托运${f.minBaggageKg}kg`)
  if (f.refundable) parts.push('可退票')
  if (f.changeable) parts.push('可改签')
  if (f.fareTier) parts.push((FARE_TIER_OPTIONS.find((o) => o.value === f.fareTier) || {}).label || f.fareTier)
  if (f.quietStart !== '' && f.quietEnd !== '' && f.quietStart != null && f.quietEnd != null) {
    parts.push(`免打扰 ${f.quietStart}–${f.quietEnd} 点`)
  }
  if (f.notifyExternal === false) parts.push('仅站内提醒')
  if (f.priorityHigh) parts.push('高优先级巡检')
  let mix = { active: false, adults: 1, children: 0, infants: 0, seats: 1 }
  try { mix = passengerMixOf(f) } catch { /* 输入校验时提示 */ }
  if (mix.active) {
    parts.push(`${mix.adults}成人` + (mix.children ? `+${mix.children}儿童` : '') + (mix.infants ? `+${mix.infants}婴儿` : ''))
  }
  if (f.tripType !== 'multicity') {
    parts.push(`${mix.active ? mix.seats : (f.quantity || '—')} 张`)
    parts.push(f.budget !== '' && f.budget != null ? (mix.active ? `总预算 ¥${f.budget}` : `预算 ¥${f.budget}/张`) : (mix.active ? '整单不限预算' : '不限预算'))
  } else {
    parts.push(f.budget !== '' && f.budget != null ? (mix.active ? `每程总预算 ¥${f.budget}` : `默认预算 ¥${f.budget}/张`) : '每程默认不限预算')
  }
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
  const mix = passengerMixOf(f)
  // live_only：真实模式标记——只接受真实飞猪数据源事件，绝不落到 Mock 演示订单
  // 演示沙箱（/demo）由服务端识别 demo_ 身份，不写 live_only，用于 Mock 现场演示
  const conditions = demoMode.value ? {} : { live_only: 'true' }
  let effectiveQuantity = quantity
  if (mix.active) {
    conditions.adults = String(mix.adults)
    conditions.children = String(mix.children)
    conditions.infants = String(mix.infants)
    conditions.budget_scope = 'total'
    effectiveQuantity = mix.seats
  }
  let target = ''
  let route = ''
  if (f.tripType === 'multicity') {
    const rows = Array.isArray(f.legs) ? f.legs : []
    if (rows.length < 2 || rows.length > 4) throw new Error('多程/缺口程需包含 2–4 程')
    const legsPayload = []
    rows.forEach((leg, idx) => {
      const legLabel = `第${idx + 1}程`
      const legOrigin = String(leg.origin || '').trim()
      const legDest = String(leg.destination || '').trim()
      if (!legOrigin || !legDest) throw new Error(`${legLabel}请填写出发地和目的地`)
      if (legOrigin === legDest) throw new Error(`${legLabel}出发地和目的地不能相同`)
      if (!leg.date) throw new Error(`${legLabel}请选择日期`)
      if (leg.date < today) throw new Error(`${legLabel}日期不能早于今天`)
      const item = { id: `leg${idx + 1}`, route: `${legOrigin}-${legDest}`, date: leg.date }
      const legBudget = parseBudget(leg.budget)
      if (legBudget != null) item.budget_max = String(legBudget)
      if (leg.quantity !== '' && leg.quantity != null) {
        const legQty = parseQuantity(leg.quantity)
        item.quantity = String(legQty)
      }
      legsPayload.push(item)
    })
    conditions.legs = legsPayload
    route = legsPayload[0].route
    conditions.route = route
    conditions.date = legsPayload[0].date
    target = `多程 ${legsPayload.map((l) => l.route).join(' / ')}`
  } else {
    const origin = f.origin.trim()
    const destination = f.destination.trim()
    if (!origin || !destination) throw new Error('请选择或填写出发地和目的地')
    if (origin === destination) throw new Error('出发地和目的地不能相同')
    route = `${origin}-${destination}`
    conditions.route = route
    target = route
    if (f.tripType === 'roundtrip') {
      conditions.round_trip = '1'
      conditions.back_route = `${destination}-${origin}`
      if (f.roundtripWindow) {
        if (!f.dateStart || !f.dateEnd) throw new Error('请选择去程日期窗口的最早和最晚出发日')
        if (f.dateStart < today) throw new Error('去程最早日期不能早于今天')
        if (f.dateEnd < f.dateStart) throw new Error('去程最晚日期不能早于最早日期')
        if (diffDaysIso(f.dateStart, f.dateEnd) + 1 > 14) throw new Error('灵活日期窗口最长 14 天')
        if (!f.backDateStart || !f.backDateEnd) throw new Error('请选择回程日期窗口的最早和最晚返程日')
        if (f.backDateStart < f.dateStart) throw new Error('回程日期不能早于去程日期')
        if (f.backDateEnd < f.backDateStart) throw new Error('回程最晚日期不能早于最早日期')
        if (diffDaysIso(f.backDateStart, f.backDateEnd) + 1 > 14) throw new Error('灵活日期窗口最长 14 天')
        conditions.date_start = f.dateStart
        conditions.date_end = f.dateEnd
        conditions.back_date_start = f.backDateStart
        conditions.back_date_end = f.backDateEnd
      } else {
        if (!f.date) throw new Error('请选择去程日期')
        if (!f.backDate) throw new Error('请选择回程日期')
        if (f.date < today) throw new Error('去程日期不能早于今天')
        if (f.backDate < f.date) throw new Error('回程日期不能早于去程日期')
        conditions.date = f.date
        conditions.back_date = f.backDate
      }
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
  }
  const flightNos = parseFlightNos(f.flightNo)
  if (flightNos.length) {
    conditions.flight_no = flightNos.join(',')
    if (f.tripType !== 'roundtrip' && f.tripType !== 'multicity') target = `${flightNos[0]} ${route}`
  }
  if (f.timePref) conditions.time_pref = f.timePref
  if (f.directOnly) conditions.direct_only = 'true'
  if (f.cabin) conditions.cabin = f.cabin
  if (f.airline) conditions.airline = String(f.airline).trim()
  if (f.fareTier) conditions.fare_tier = f.fareTier
  const arriveBefore = String(f.arriveBefore || '').trim()
  if (arriveBefore) {
    if (!/^([01]?\d|2[0-3]):[0-5]\d$/.test(arriveBefore)) throw new Error('最晚到达时间格式应为 HH:MM')
    conditions.arrive_before = arriveBefore.padStart(5, '0')
  }
  if (f.maxDurationHours !== '' && f.maxDurationHours != null) {
    const hours = Number(f.maxDurationHours)
    if (!Number.isInteger(hours) || hours < 1 || hours > 48) throw new Error('最长总时长请输入 1–48 的整数（小时）')
    conditions.max_duration_hours = String(hours)
  }
  if (f.minBaggageKg !== '' && f.minBaggageKg != null) {
    const kg = Number(f.minBaggageKg)
    if (!Number.isInteger(kg) || kg < 0 || kg > 50) throw new Error('免费托运行李额请输入 0–50 的整数（kg）')
    conditions.min_checked_baggage_kg = String(kg)
  }
  if (f.refundable) conditions.refundable = 'true'
  if (f.changeable) conditions.changeable = 'true'
  const qs = String(f.quietStart ?? '').trim()
  const qe = String(f.quietEnd ?? '').trim()
  if ((qs !== '' || qe !== '') && (qs === '' || qe === '')) {
    throw new Error('免打扰开始与结束小时需同时填写（0–23，留空 = 使用全局设置）')
  }
  if (qs !== '' && qe !== '') {
    for (const raw of [qs, qe]) {
      const h = Number(raw)
      if (!Number.isInteger(h) || h < 0 || h > 23) throw new Error('免打扰小时需为 0–23 的整数')
    }
    conditions.quiet_start = qs
    conditions.quiet_end = qe
  }
  if (f.notifyExternal === false) conditions.notify_external = 'false'
  if (f.priorityHigh) conditions.priority = 'high'
  return {
    target,
    category: 'flight',
    conditions,
    quantity: effectiveQuantity,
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
  aiDraftText.value = ''
  aiDraftError.value = ''
  aiDraftResult.value = null
  aiDraftImageBase64.value = ''
  aiDraftImageName.value = ''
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
    if (res.pending || stats.pending) {
      showToast('已开始在后台定向查价，完成后会推送结果')
    } else if (stats.skipped || stats.skipped_locked) {
      showToast(stats.skipped_locked ? '后台正在巡检，稍后会自动重试本单' : '真实价格源暂时熔断，稍后会自动重试')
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

/* ---------- 结构化改委托（表单回填 + 只提交改动 patch，不经大模型改写） ---------- */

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
    editForm.roundtripWindow = isRoundTrip && Boolean(c.back_date_start && c.back_date_end) && !c.date
    editForm.backDateStart = c.back_date_start || ''
    editForm.backDateEnd = c.back_date_end || ''
    editForm.timePref = c.time_pref || ''
    editForm.directOnly = c.direct_only === 'true'
    editForm.cabin = c.cabin || ''
    editForm.airline = c.airline || ''
    editForm.flightNo = c.flight_no || ''
    editForm.fareTier = c.fare_tier || ''
    editForm.arriveBefore = c.arrive_before || ''
    editForm.maxDurationHours = c.max_duration_hours || ''
    editForm.minBaggageKg = c.min_checked_baggage_kg || ''
    editForm.refundable = c.refundable === 'true'
    editForm.changeable = c.changeable === 'true'
    editForm.adults = Number(c.adults || 1)
    editForm.children = Number(c.children || 0)
    editForm.infants = Number(c.infants || 0)
    editForm.quietStart = c.quiet_start || ''
    editForm.quietEnd = c.quiet_end || ''
    editForm.notifyExternal = c.notify_external !== 'false'
    editForm.priorityHigh = c.priority === 'high'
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
    quiet_start: '免打扰开始', quiet_end: '免打扰结束', notify_external: '站外提醒',
    arrive_before: '最晚到达', max_duration_hours: '最长总时长(小时)',
    min_checked_baggage_kg: '免费托运行李额(kg)', refundable: '可退票', changeable: '可改签',
    fare_tier: '票价档位',
    back_date_start: '回程起始日', back_date_end: '回程结束日',
    adults: '成人数', children: '儿童数', infants: '婴儿数', budget_scope: '预算口径',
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
  const isMultiLeg = Array.isArray(c.legs) && c.legs.length >= 2
  let quantityOverride = null
  if (order.category === 'flight') {
    if (isMultiLeg) {
      // 多程行程的航线/日期请在取消后重新新建；此处仅编辑偏好、预算、通知等条件
    } else if (c.round_trip === '1') {
      const origOutWindow = Boolean(!c.date && c.date_start && c.date_end)
      const origBackWindow = Boolean(!c.back_date && c.back_date_start && c.back_date_end)
      if (editForm.roundtripWindow) {
        if (!editForm.dateStart || !editForm.dateEnd) throw new Error('请选择去程日期窗口的最早和最晚出发日')
        if (editForm.dateStart < today) throw new Error('去程最早日期不能早于今天')
        if (editForm.dateEnd < editForm.dateStart) throw new Error('去程最晚日期不能早于最早日期')
        if (diffDaysIso(editForm.dateStart, editForm.dateEnd) + 1 > 14) throw new Error('灵活日期窗口最长 14 天')
        if (!editForm.backDateStart || !editForm.backDateEnd) throw new Error('请选择回程日期窗口的最早和最晚返程日')
        if (editForm.backDateStart < editForm.dateStart) throw new Error('回程日期不能早于去程日期')
        if (editForm.backDateEnd < editForm.backDateStart) throw new Error('回程最晚日期不能早于最早日期')
        if (diffDaysIso(editForm.backDateStart, editForm.backDateEnd) + 1 > 14) throw new Error('灵活日期窗口最长 14 天')
        if (!origOutWindow) {
          patch.date = null
          patch.date_start = editForm.dateStart
          patch.date_end = editForm.dateEnd
        } else {
          if (editForm.dateStart !== c.date_start) patch.date_start = editForm.dateStart
          if (editForm.dateEnd !== c.date_end) patch.date_end = editForm.dateEnd
        }
        if (!origBackWindow) {
          patch.back_date = null
          patch.back_date_start = editForm.backDateStart
          patch.back_date_end = editForm.backDateEnd
        } else {
          if (editForm.backDateStart !== c.back_date_start) patch.back_date_start = editForm.backDateStart
          if (editForm.backDateEnd !== c.back_date_end) patch.back_date_end = editForm.backDateEnd
        }
      } else {
        if (!editForm.date) throw new Error('请选择去程日期')
        if (!editForm.backDate) throw new Error('请选择回程日期')
        if (editForm.date < today) throw new Error('去程日期不能早于今天')
        if (editForm.backDate < editForm.date) throw new Error('回程日期不能早于去程日期')
        if (origOutWindow) {
          patch.date = editForm.date
          patch.date_start = null
          patch.date_end = null
        } else if (editForm.date !== (c.date || '')) patch.date = editForm.date
        if (origBackWindow) {
          patch.back_date = editForm.backDate
          patch.back_date_start = null
          patch.back_date_end = null
        } else if (editForm.backDate !== (c.back_date || '')) patch.back_date = editForm.backDate
      }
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
    if (editForm.fareTier !== (c.fare_tier || '')) patch.fare_tier = editForm.fareTier || null
    const flightNos = parseFlightNos(editForm.flightNo).join(',')
    if (flightNos !== String(c.flight_no || '').toUpperCase()) patch.flight_no = flightNos || null
    const arriveBefore = String(editForm.arriveBefore || '').trim()
    if (arriveBefore && !/^([01]?\d|2[0-3]):[0-5]\d$/.test(arriveBefore)) throw new Error('最晚到达时间格式应为 HH:MM')
    const normalizedArrive = arriveBefore ? arriveBefore.padStart(5, '0') : ''
    if (normalizedArrive !== String(c.arrive_before || '')) patch.arrive_before = normalizedArrive || null
    const maxDurRaw = editForm.maxDurationHours === '' || editForm.maxDurationHours == null ? '' : String(editForm.maxDurationHours).trim()
    if (maxDurRaw) {
      const hours = Number(maxDurRaw)
      if (!Number.isInteger(hours) || hours < 1 || hours > 48) throw new Error('最长总时长请输入 1–48 的整数（小时）')
    }
    if (maxDurRaw !== String(c.max_duration_hours || '')) patch.max_duration_hours = maxDurRaw || null
    const baggageRaw = editForm.minBaggageKg === '' || editForm.minBaggageKg == null ? '' : String(editForm.minBaggageKg).trim()
    if (baggageRaw) {
      const kg = Number(baggageRaw)
      if (!Number.isInteger(kg) || kg < 0 || kg > 50) throw new Error('免费托运行李额请输入 0–50 的整数（kg）')
    }
    if (baggageRaw !== String(c.min_checked_baggage_kg || '')) patch.min_checked_baggage_kg = baggageRaw || null
    const wantRefundable = editForm.refundable ? 'true' : ''
    if (wantRefundable !== String(c.refundable || '')) patch.refundable = wantRefundable || null
    const wantChangeable = editForm.changeable ? 'true' : ''
    if (wantChangeable !== String(c.changeable || '')) patch.changeable = wantChangeable || null
    const editMix = passengerMixOf(editForm)
    const hadPassengerMix = c.adults != null || c.children != null || c.infants != null
    if (editMix.active) {
      if (String(editMix.adults) !== String(c.adults ?? '')) patch.adults = String(editMix.adults)
      if (String(editMix.children) !== String(c.children ?? '')) patch.children = String(editMix.children)
      if (String(editMix.infants) !== String(c.infants ?? '')) patch.infants = String(editMix.infants)
      if (c.budget_scope !== 'total') patch.budget_scope = 'total'
      quantityOverride = editMix.seats
    } else if (hadPassengerMix) {
      patch.adults = null
      patch.children = null
      patch.infants = null
      if (c.budget_scope) patch.budget_scope = null
    }
    const qs = String(editForm.quietStart ?? '').trim()
    const qe = String(editForm.quietEnd ?? '').trim()
    if ((qs !== '' || qe !== '') && (qs === '' || qe === '')) {
      throw new Error('免打扰开始与结束小时需同时填写（0–23，留空 = 使用全局设置）')
    }
    if (qs !== '' && qe !== '') {
      for (const raw of [qs, qe]) {
        const h = Number(raw)
        if (!Number.isInteger(h) || h < 0 || h > 23) throw new Error('免打扰小时需为 0–23 的整数')
      }
    }
    if (qs !== String(c.quiet_start || '')) patch.quiet_start = qs || null
    if (qe !== String(c.quiet_end || '')) patch.quiet_end = qe || null
    const externalAllowed = editForm.notifyExternal !== false
    const origExternal = c.notify_external !== 'false'
    if (externalAllowed !== origExternal) patch.notify_external = externalAllowed ? null : 'false'
    const highPriority = editForm.priorityHigh === true
    const origHigh = c.priority === 'high'
    if (highPriority !== origHigh) patch.priority = highPriority ? 'high' : null
  } else {
    if (!editForm.date) throw new Error('请选择日期')
    if (editForm.date < today) throw new Error('日期不能早于今天')
    if (editForm.date !== (c.date || '')) patch.date = editForm.date
  }
  const budget = parseBudget(editForm.budget)
  if ((order.budget_max ?? null) !== budget) patch.budget_max = budget
  const quantity = quantityOverride != null ? quantityOverride : parseQuantity(editForm.quantity)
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

/* ---------- AI 帮填（一句话 / 截图 → 结构化草稿，只回填不提交） ---------- */

function applyDraftSpecToForm(spec) {
  if (!spec) return
  const c = spec.conditions || {}
  const route = String(c.route || '')
  if (route.includes('-')) {
    const [origin, dest] = route.split('-')
    if (origin.trim()) createForm.origin = origin.trim()
    if (dest.trim()) createForm.destination = dest.trim()
  }
  if (c.flight_no) createForm.flightNo = String(c.flight_no)
  if (c.round_trip === '1' && c.back_date) {
    createForm.tripType = 'roundtrip'
    if (c.date) createForm.date = String(c.date)
    createForm.backDate = String(c.back_date)
  } else if (c.date_start && c.date_end) {
    createForm.tripType = 'oneway'
    createForm.dateMode = 'window'
    createForm.dateStart = String(c.date_start)
    createForm.dateEnd = String(c.date_end)
  } else if (c.date) {
    createForm.tripType = 'oneway'
    createForm.dateMode = 'single'
    createForm.date = String(c.date)
  }
  if (c.time_pref) createForm.timePref = String(c.time_pref)
  if (c.direct_only === 'true') createForm.directOnly = true
  if (c.cabin) createForm.cabin = String(c.cabin)
  if (c.airline) createForm.airline = String(c.airline)
  if (c.fare_tier) createForm.fareTier = String(c.fare_tier)
  if (c.arrive_before) createForm.arriveBefore = String(c.arrive_before)
  if (c.max_duration_hours) createForm.maxDurationHours = String(c.max_duration_hours)
  if (c.min_checked_baggage_kg) createForm.minBaggageKg = String(c.min_checked_baggage_kg)
  if (c.refundable === 'true') createForm.refundable = true
  if (c.changeable === 'true') createForm.changeable = true
  if (c.quiet_start && c.quiet_end) {
    createForm.quietStart = String(c.quiet_start)
    createForm.quietEnd = String(c.quiet_end)
  }
  if (c.notify_external === 'false') createForm.notifyExternal = false
  if (c.priority === 'high') createForm.priorityHigh = true
  if (c.adults) createForm.adults = Number(c.adults)
  if (c.children) createForm.children = Number(c.children)
  if (c.infants) createForm.infants = Number(c.infants)
  if (spec.budget_max != null) createForm.budget = String(spec.budget_max)
  if (spec.quantity != null) createForm.quantity = Number(spec.quantity)
  const validDate = localDateFromUtcIso(spec.valid_until)
  if (validDate) createForm.validUntil = validDate
}

function readImageFile(file, onDone) {
  if (!file) return
  if (!/^image\/(png|jpeg|jpg|webp|gif)$/i.test(file.type || '')) {
    showToast('仅支持 PNG/JPEG/WEBP/GIF 图片')
    return
  }
  if (file.size > 2_000_000) {
    showToast('图片请控制在 2MB 以内')
    return
  }
  const reader = new FileReader()
  reader.onload = () => {
    const result = String(reader.result || '')
    const idx = result.indexOf(',')
    onDone({
      base64: idx >= 0 ? result.slice(idx + 1) : result,
      type: file.type || 'image/png',
      name: file.name || '图片',
    })
  }
  reader.readAsDataURL(file)
}

function onAiDraftImageChange(event) {
  const file = event.target.files && event.target.files[0]
  readImageFile(file, (img) => {
    aiDraftImageBase64.value = img.base64
    aiDraftImageType.value = img.type
    aiDraftImageName.value = img.name
  })
}

function clearAiDraftImage() {
  aiDraftImageBase64.value = ''
  aiDraftImageName.value = ''
}

async function runAiDraft() {
  if (aiDraftBusy.value) return
  const text = aiDraftText.value.trim()
  if (!text && !aiDraftImageBase64.value) {
    aiDraftError.value = '先输入一句话，或上传一张航班/行程截图'
    return
  }
  aiDraftError.value = ''
  aiDraftBusy.value = true
  try {
    const payload = { text, use_preferences: true }
    if (aiDraftImageBase64.value) {
      payload.image_base64 = aiDraftImageBase64.value
      payload.image_media_type = aiDraftImageType.value
    }
    const res = await api.aiDraft(payload)
    const draft = res.draft
    aiDraftResult.value = draft
    if (draft.spec) applyDraftSpecToForm(draft.spec)
    showToast(draft.source === 'local_model' ? '本地端侧模型已生成草稿，请核对' : 'AI 已生成草稿，请核对后提交')
  } catch (e) {
    aiDraftError.value = e.message || 'AI 草稿生成失败'
  } finally {
    aiDraftBusy.value = false
  }
}

async function applyPreferenceDefaultsToForm() {
  try {
    const { preferences } = await api.getPreferences()
    const entries = preferences.entries || {}
    let count = 0
    if (entries.route && !createForm.origin && !createForm.destination) {
      const [o, d] = String(entries.route.value).split('-')
      if (o && d) { createForm.origin = o; createForm.destination = d; count += 1 }
    }
    if (entries.time_pref && !createForm.timePref) { createForm.timePref = entries.time_pref.value; count += 1 }
    if (entries.direct_only && entries.direct_only.value === true && !createForm.directOnly) { createForm.directOnly = true; count += 1 }
    if (entries.cabin && !createForm.cabin) { createForm.cabin = entries.cabin.value; count += 1 }
    if (entries.airline && !createForm.airline) { createForm.airline = entries.airline.value; count += 1 }
    if (entries.budget_max && !createForm.budget) { createForm.budget = String(entries.budget_max.value); count += 1 }
    if (entries.quantity) { createForm.quantity = Number(entries.quantity.value); count += 1 }
    showToast(count ? `已按 AI 记忆预填 ${count} 项，可继续修改` : '还没有可用的偏好记忆')
  } catch (e) {
    showToast(e.message || '读取偏好记忆失败')
  }
}

/* ---------- P1-5 AI 时机预测 ---------- */

async function openForecast(order) {
  forecastOrder.value = order
  forecastError.value = ''
  forecastLoading.value = true
  try {
    const { forecast } = await api.orderForecast(order.id)
    forecastByOrder.value = { ...forecastByOrder.value, [order.id]: forecast }
  } catch (e) {
    forecastError.value = e.message || '时机预测加载失败'
  } finally {
    forecastLoading.value = false
  }
}

/* ---------- AI 模拟下单核价智能体 ---------- */

const FARE_PROBE_STEP_LABELS = {
  plan: '规划核价步骤',
  'resolve_quote': '定位真实报价',
  '读取最近真实报价': '读取最近真实报价',
  '查询真实报价': '查询真实报价',
  inspect_quote: '读取票面价',
  probe_checkout: '打开官方下单页',
  estimate_fees: '费用核验/估算',
  provider_final: '数据源结算价',
  final: '核价结论',
}

function fareProbeStepLabel(name) {
  return FARE_PROBE_STEP_LABELS[name] || name || '核价步骤'
}

function fareProbeConfidenceLabel(value) {
  return { high: '高', medium: '中', low: '低' }[value] || value || '低'
}

async function openFareProbe(order, refresh = false) {
  if (!order) return
  const orderId = order.id
  fareProbeOrder.value = order
  fareProbeError.value = ''
  fareProbeResult.value = null
  fareProbeLoading.value = true
  try {
    const data = await api.fareProbeOrder(orderId, refresh)
    if (!fareProbeOrder.value || fareProbeOrder.value.id !== orderId) return
    fareProbeResult.value = (data && data.probe) || null
    if (!fareProbeResult.value) fareProbeError.value = '核价服务未返回结果'
  } catch (e) {
    if (!fareProbeOrder.value || fareProbeOrder.value.id !== orderId) return
    fareProbeError.value = e.message || 'AI 模拟下单核价失败'
  } finally {
    if (fareProbeOrder.value && fareProbeOrder.value.id === orderId) {
      fareProbeLoading.value = false
    }
  }
}

function closeFareProbe() {
  fareProbeOrder.value = null
  fareProbeResult.value = null
  fareProbeError.value = ''
  fareProbeLoading.value = false
}

/* ---------- P1-6 偏好记忆 ---------- */

function syncPrefForm(profile) {
  const entries = (profile && profile.entries) || {}
  prefForm.time_pref = entries.time_pref ? entries.time_pref.value : ''
  prefForm.direct_only = entries.direct_only ? entries.direct_only.value === true : false
  prefForm.cabin = entries.cabin ? entries.cabin.value : ''
  prefForm.airline = entries.airline ? entries.airline.value : ''
  prefForm.quantity = entries.quantity ? entries.quantity.value : ''
  prefForm.budget_max = entries.budget_max ? entries.budget_max.value : ''
  prefForm.route = entries.route ? entries.route.value : ''
}

async function openPrefs() {
  prefOpen.value = true
  prefError.value = ''
  prefLoading.value = true
  try {
    const { preferences } = await api.getPreferences()
    prefProfile.value = preferences
    syncPrefForm(preferences)
  } catch (e) {
    prefError.value = e.message || '偏好记忆加载失败'
  } finally {
    prefLoading.value = false
  }
}

async function savePrefs() {
  if (prefSaving.value) return
  prefSaving.value = true
  prefError.value = ''
  try {
    const entries = {}
    if (prefForm.time_pref) entries.time_pref = prefForm.time_pref
    if (prefForm.direct_only) entries.direct_only = true
    if (prefForm.cabin) entries.cabin = prefForm.cabin
    if (prefForm.airline.trim()) entries.airline = prefForm.airline.trim()
    if (prefForm.quantity !== '' && prefForm.quantity != null) entries.quantity = Number(prefForm.quantity)
    if (prefForm.budget_max !== '' && prefForm.budget_max != null) entries.budget_max = Number(prefForm.budget_max)
    if (prefForm.route.trim()) entries.route = prefForm.route.trim()
    if (!Object.keys(entries).length) {
      prefError.value = '至少填写一项偏好，或使用「清空全部记忆」'
      return
    }
    const { preferences } = await api.updatePreferences(entries)
    prefProfile.value = preferences
    syncPrefForm(preferences)
    showToast('偏好记忆已更新（手工设置优先于自动学习）')
  } catch (e) {
    prefError.value = e.message || '保存失败'
  } finally {
    prefSaving.value = false
  }
}

async function clearPrefs() {
  if (!window.confirm('确定清空全部偏好记忆吗？清空后默认暂停自动学习，可随时点「重新学习」。')) return
  try {
    const { preferences } = await api.clearPreferences()
    prefProfile.value = preferences
    syncPrefForm(preferences)
    showToast('偏好记忆已清空')
  } catch (e) {
    prefError.value = e.message || '清空失败'
  }
}

async function refreshPrefs() {
  try {
    const { preferences } = await api.refreshPreferences()
    prefProfile.value = preferences
    syncPrefForm(preferences)
    showToast('已重新开启自动学习并更新偏好记忆')
  } catch (e) {
    prefError.value = e.message || '重新学习失败'
  }
}

/* ---------- P1-7 跨端连接 ---------- */

async function openBindings() {
  bindOpen.value = true
  bindError.value = ''
  bindCode.value = null
  bindLoading.value = true
  try {
    const res = await api.listBindings()
    bindings.value = res.bindings || []
  } catch (e) {
    bindError.value = e.message || '加载失败'
  } finally {
    bindLoading.value = false
  }
}

async function generateBindCode() {
  bindError.value = ''
  try {
    const res = await api.createBindCode('feishu')
    bindCode.value = res.binding_code
  } catch (e) {
    bindError.value = e.message || '生成绑定码失败'
  }
}

async function unbindChannel(id) {
  if (!window.confirm('确定解除该渠道绑定吗？')) return
  try {
    await api.deleteBinding(id)
    const res = await api.listBindings()
    bindings.value = res.bindings || []
    showToast('已解除绑定')
  } catch (e) {
    bindError.value = e.message || '解绑失败'
  }
}

/* ---------- P2-2 多模态 AI 行程规划 ---------- */

async function openTripPlan(order) {
  tripOrder.value = order
  tripError.value = ''
  tripPlan.value = null
  tripNotes.value = ''
  tripImageBase64.value = ''
  tripImageName.value = ''
  tripLoading.value = true
  try {
    const { trip_plan } = await api.getTripPlan(order.id)
    if (trip_plan) tripPlan.value = trip_plan
  } catch {
    /* 还没有行程规划时保持空态 */
  } finally {
    tripLoading.value = false
  }
}

function onTripImageChange(event) {
  const file = event.target.files && event.target.files[0]
  readImageFile(file, (img) => {
    tripImageBase64.value = img.base64
    tripImageType.value = img.type
    tripImageName.value = img.name
  })
}

async function generateTripPlan() {
  if (!tripOrder.value || tripLoading.value) return
  tripLoading.value = true
  tripError.value = ''
  try {
    const payload = { notes: tripNotes.value.trim() }
    if (tripImageBase64.value) {
      payload.image_base64 = tripImageBase64.value
      payload.image_media_type = tripImageType.value
    }
    const { trip_plan } = await api.createTripPlan(tripOrder.value.id, payload)
    tripPlan.value = trip_plan
    showToast('AI 行程规划已生成')
  } catch (e) {
    tripError.value = e.message || '行程规划生成失败'
  } finally {
    tripLoading.value = false
  }
}

/* ---------- P2-3 共享委托 / 搭子 ---------- */

function resetShareJoinPrefs() {
  shareJoinPrefs.budget_max = ''
  shareJoinPrefs.time_pref = ''
  shareJoinPrefs.direct_only = false
  shareJoinPrefs.airline = ''
}

async function openShareHub() {
  shareOrder.value = null
  shareData.value = null
  shareError.value = ''
  shareOpen.value = true
  shareLoading.value = true
  try {
    const res = await api.listShares()
    shareList.value = res.shares || []
  } catch (e) {
    shareError.value = e.message || '加载共享列表失败'
  } finally {
    shareLoading.value = false
  }
}

async function openShare(order) {
  shareOrder.value = order
  shareData.value = null
  shareError.value = ''
  shareOpen.value = true
  shareLoading.value = true
  try {
    const { share } = await api.getShare(order.id)
    shareData.value = share
  } catch (e) {
    if (e.status === 404) {
      shareData.value = null
    } else {
      shareError.value = e.message || '加载共享失败'
    }
  } finally {
    shareLoading.value = false
  }
}

async function loadShareByCode(code) {
  const clean = String(code || '').trim().toUpperCase()
  if (!clean) return
  shareOrder.value = null
  shareData.value = null
  shareError.value = ''
  shareOpen.value = true
  shareLoading.value = true
  try {
    const { share } = await api.getShareByCode(clean)
    shareData.value = share
    shareJoinCode.value = ''
    const mine = (share.members || []).find((m) => m.user_id === userId.value)
    if (mine) {
      shareJoinPrefs.budget_max = mine.budget_max ?? ''
      shareJoinPrefs.time_pref = mine.time_pref || ''
      shareJoinPrefs.direct_only = mine.direct_only === true
      shareJoinPrefs.airline = mine.airline || ''
    }
  } catch (e) {
    shareError.value = e.message || '加载共享失败'
  } finally {
    shareLoading.value = false
  }
}

async function createShareForOrder() {
  if (!shareOrder.value) return
  shareError.value = ''
  try {
    const { share } = await api.createShare(shareOrder.value.id)
    shareData.value = share
    showToast(`共享已开启，邀请码 ${share.code}`)
  } catch (e) {
    shareError.value = e.message || '开启共享失败'
  }
}

async function applyShareConsensus() {
  if (!shareData.value) return
  if (!window.confirm('确定按当前成员共识更新你的委托条件吗？')) return
  try {
    const res = await api.applyShare(shareData.value.order_id)
    shareData.value = res.share
    showToast('已按共识更新委托条件')
    await refresh()
  } catch (e) {
    shareError.value = e.message || '应用共识失败'
  }
}

async function closeShareForOrder() {
  if (!shareData.value) return
  if (!window.confirm('确定关闭共享吗？成员将无法继续查看或投票。')) return
  try {
    await api.closeShare(shareData.value.order_id)
    shareData.value = null
    showToast('共享已关闭')
  } catch (e) {
    shareError.value = e.message || '关闭共享失败'
  }
}

async function joinShareFlow(codeOverride) {
  if (shareJoining.value) return
  const code = String(codeOverride || shareJoinCode.value || '').trim().toUpperCase()
  if (!code) {
    shareError.value = '请输入邀请码'
    return
  }
  const name = shareJoinName.value.trim()
  if (!name) {
    shareError.value = '请填写你的昵称（方便同伴识别）'
    return
  }
  shareJoining.value = true
  shareError.value = ''
  try {
    const prefs = {}
    if (shareJoinPrefs.budget_max !== '' && shareJoinPrefs.budget_max != null) prefs.budget_max = Number(shareJoinPrefs.budget_max)
    if (shareJoinPrefs.time_pref) prefs.time_pref = shareJoinPrefs.time_pref
    if (shareJoinPrefs.direct_only) prefs.direct_only = true
    if (shareJoinPrefs.airline.trim()) prefs.airline = shareJoinPrefs.airline.trim()
    await api.joinShare(code, name, prefs)
    resetShareJoinPrefs()
    shareJoinName.value = ''
    await loadShareByCode(code)
    showToast('已加入共享委托')
  } catch (e) {
    shareError.value = e.message || '加入失败'
  } finally {
    shareJoining.value = false
  }
}

async function saveShareMemberPrefs() {
  if (!shareData.value) return
  try {
    const prefs = {
      budget_max: shareJoinPrefs.budget_max === '' ? null : Number(shareJoinPrefs.budget_max),
      time_pref: shareJoinPrefs.time_pref || null,
      direct_only: shareJoinPrefs.direct_only ? true : null,
      airline: shareJoinPrefs.airline.trim() || null,
    }
    const { share } = await api.updateShareMember(shareData.value.code, { preferences: prefs })
    shareData.value = share
    showToast('你的偏好已更新')
  } catch (e) {
    shareError.value = e.message || '更新偏好失败'
  }
}

async function voteShareCard(cardId, vote) {
  if (!shareData.value) return
  try {
    await api.voteShareCard(shareData.value.code, cardId, vote)
    await loadShareByCode(shareData.value.code)
    showToast(vote === 'agree' ? '已投票：同意' : '已投票：再等等')
  } catch (e) {
    shareError.value = e.message || '投票失败'
  }
}

async function leaveShare() {
  if (!shareData.value) return
  if (!window.confirm('确定退出该共享委托吗？')) return
  try {
    await api.leaveShare(shareData.value.code)
    shareData.value = null
    shareOpen.value = false
    showToast('已退出共享')
  } catch (e) {
    shareError.value = e.message || '退出失败'
  }
}

/* ---------- PWA 分享目标（POST /share-target → /u?share=1） ---------- */

async function handleSharedPayload() {
  try {
    if (typeof caches === 'undefined') return false
    const cache = await caches.open('ww-share-v1')
    const res = await cache.match('/ww-share-payload')
    if (!res) return false
    const payload = await res.json()
    await cache.delete('/ww-share-payload')
    openSheet()
    aiDraftText.value = [payload.title, payload.text, payload.url].filter(Boolean).join(' ').trim()
    if (payload.image_base64) {
      aiDraftImageBase64.value = payload.image_base64
      aiDraftImageType.value = payload.image_media_type || 'image/png'
      aiDraftImageName.value = '分享图片'
    }
    if (aiDraftText.value || aiDraftImageBase64.value) await runAiDraft()
    return true
  } catch {
    return false
  }
}

async function resetDemoSandbox() {
  if (resettingDemo.value) return
  resettingDemo.value = true
  try {
    await api.resetSandbox()
    expandedOrder.value = null
    receiptsByOrder.value = {}
    showToast('演示数据已重置')
    await refresh()
  } catch (e) {
    showToast(e.message || '重置演示数据失败')
  } finally {
    resettingDemo.value = false
  }
}

onMounted(async () => {
  document.addEventListener('keydown', onManualKeydown)
  setDemoMode(demoMode.value)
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
      const mine = orders.value.some((o) => o.id === msg.card.order_id)
      notify('望航 · 蹲到了', msg.card.title)
      if (!mine) showToast('搭子共享委托有新决策卡，请打开「搭子」查看详情与投票')
      await refresh()
      if (shareData.value && shareData.value.order_id === msg.card.order_id) {
        await loadShareByCode(shareData.value.code)
      }
    }
    if (msg.type === 'deadline_warning') {
      showToast(`「${msg.target}」快到期了，还没蹲到`)
      await refresh()
    }
    if (msg.type === 'payment_change') {
      const text = (msg.info && msg.info.message) || '待付款报价状态有变化，请查看'
      notify('望航 · 待付款提醒', text)
      showToast(text)
      await refresh()
      if (shareData.value && shareData.value.order_id === msg.order_id) {
        await loadShareByCode(shareData.value.code)
      }
    }
    if (msg.type === 'payment_warning') {
      const mins = msg.minutes_left != null ? `约 ${Math.max(1, Math.round(msg.minutes_left))} 分钟后` : ''
      const text = `「${msg.target || '你的委托'}」待付款${mins}到期，请尽快到官方页面完成付款`
      notify('望航 · 待付款催办', text)
      showToast(text)
      await refresh()
      if (shareData.value && shareData.value.order_id === msg.order_id) {
        await loadShareByCode(shareData.value.code)
      }
    }
    if (msg.type === 'refresh_result') {
      const stats = msg.stats || {}
      if (!stats.pending) {
        if (stats.skipped || stats.skipped_locked) {
          showToast('后台巡检繁忙，稍后会自动重试本单')
        } else if (stats.events > 0) {
          showToast(`真实查价完成：命中 ${stats.events} 个符合条件价格，已生成提醒`)
        } else if ((stats.failed || 0) > 0 && (stats.failed || 0) >= (stats.queries || 1)) {
          showToast('真实价格源暂时不可用，已记录健康状态，稍后自动重试')
        } else {
          showToast(`真实查价完成：查询 ${stats.queries || 0} 条日期，暂无符合条件的新低价`)
        }
      }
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
      if (
        shareData.value &&
        (msg.order_id === shareData.value.order_id || msg.order_id === undefined)
      ) {
        await loadShareByCode(shareData.value.code)
      }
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

  // P1-7：PWA 分享目标 / 搭子邀请码链接（处理完清理 query，避免刷新重复触发）
  const params = new URLSearchParams(window.location.search)
  if (params.get('share') === '1') {
    await handleSharedPayload()
    window.history.replaceState({}, '', window.location.pathname)
  } else if (params.get('join')) {
    shareJoinCode.value = params.get('join').toUpperCase()
    shareOrder.value = null
    shareData.value = null
    shareError.value = ''
    shareOpen.value = true
    window.history.replaceState({}, '', window.location.pathname)
  }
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
          <h1>望航 <span class="role-tag">{{ demoMode ? '演示沙箱' : '用户端' }}</span></h1>
          <p>{{ demoMode ? 'Mock 演示数据 · 与真实委托完全隔离' : '真实机票盯守 · 你选条件，剩下的交给我' }}</p>
        </div>
      </div>
      <div class="m-head-right">
        <button class="data-link" @click="openManual">使用手册</button>
        <button
          class="data-link ai-entry"
          :class="{ 'has-hint': !agentEntrySeen }"
          data-testid="open-agent-sheet"
          @click="openAgent"
        ><span class="ai-spark" aria-hidden="true">✨</span> AI 智能体<span class="entry-dot" aria-hidden="true"></span></button>
        <button class="data-link" @click="openPrefs">AI 记忆</button>
        <button class="data-link" @click="openBindings">跨端</button>
        <button class="data-link" @click="openShareHub">搭子</button>
        <button class="data-link" data-testid="open-data-sheet" @click="openDataSheet">我的数据</button>
        <span class="conn"><i class="dot" :class="{ on: wsOk }" />{{ wsOk ? '在线' : '连接中' }}</span>
      </div>
    </header>

    <div v-if="demoMode" class="demo-banner" data-testid="demo-banner">
      <div>
        <b>演示沙箱</b> · 当前为 Mock 演示数据，不影响真实委托
      </div>
      <div class="demo-banner-actions">
        <button :disabled="resettingDemo" data-testid="reset-demo-sandbox" @click="resetDemoSandbox">
          {{ resettingDemo ? '重置中…' : '重置演示数据' }}
        </button>
        <a href="/u">进入真实模式</a>
      </div>
    </div>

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
        <p class="pay-tip">{{ po.target }} · 请到飞猪官方页面完成下单并付款（在官方页面提交订单后平台通常会短暂保留座位/价格，以页面为准；AI 不会替你付钱）<template v-if="po.payment.leg"> · {{ paymentLegLabel(po) }}</template><template v-if="po.payment.deadline_local"> · 请在 {{ po.payment.deadline_local }} 前完成付款，超时自动释放回蹲守</template></p>
        <p v-if="po.payment.monitor_state && po.payment.monitor_state.notice" class="pay-tip" style="color:#b45309"><b>价格/余票提示：</b>{{ po.payment.monitor_state.notice }}</p>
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
      <UserOrderCard
        v-for="o in activeOrders"
        :key="o.id"
        :order="o"
        :expanded-receipts="expandedOrder === o.id"
        :receipts="receiptsByOrder[o.id] || []"
        :loading-receipts="loadingReceipts === o.id"
        :audit="auditByOrder[o.id] || null"
        :expanded-trend="expandedTrend === o.id"
        :trend="trendsByOrder[o.id] || null"
        :loading-trend="loadingTrend === o.id"
        :refreshing="refreshingOrder === o.id"
        @toggle-receipts="toggleReceipts"
        @refresh-price="refreshRealPrice"
        @insight="openInsight"
        @forecast="openForecast"
        @trip-plan="openTripPlan"
        @fare-probe="openFareProbe"
        @share="openShare"
        @toggle-trend="toggleTrend"
        @edit="openEdit"
        @cancel="cancelOrder"
      />
    </section>

    <section v-if="finishedOrders.length" class="m-section">
      <div class="sec-head"><h2>已经结束的</h2></div>
      <UserOrderCard
        v-for="o in finishedOrders"
        :key="o.id"
        :order="o"
        finished
        :expanded-receipts="expandedOrder === o.id"
        :receipts="receiptsByOrder[o.id] || []"
        :loading-receipts="loadingReceipts === o.id"
        :audit="auditByOrder[o.id] || null"
        :expanded-trend="expandedTrend === o.id"
        :trend="trendsByOrder[o.id] || null"
        :loading-trend="loadingTrend === o.id"
        :reminder-summary="remindersByOrder[o.id] ? remindersByOrder[o.id].done + '/' + remindersByOrder[o.id].total : ''"
        @toggle-receipts="toggleReceipts"
        @forecast="openForecast"
        @trip-plan="openTripPlan"
        @fare-probe="openFareProbe"
        @calendar="addToCalendar"
        @reminders="openReminders"
        @toggle-trend="toggleTrend"
      />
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
      <button class="btn primary block" @click="openSheet">{{ demoMode ? '＋ 新建演示委托（Mock 数据）' : '＋ 选条件，盯真实机票' }}</button>
    </div>

    <!-- 新建委托弹层：结构化条件选择 + 可选 AI 帮填草稿 -->
    <div v-if="sheetOpen" class="sheet-mask" @click.self="closeSheet">
      <div class="sheet form-sheet" role="dialog" aria-modal="true" aria-label="新建蹲守条件">
        <div class="sheet-head form-head">
          <h2>新建蹲守 · 自己选条件</h2>
          <button class="x" aria-label="关闭新建弹层" @click="closeSheet">✕</button>
        </div>
        <p class="form-lead">只盯<b>真实飞猪机票价格</b>：可以自己逐项选条件，也可以让 AI 先帮你填好草稿；<b>最终条件必须由你确认后才会提交</b>，绝不会用模拟订单代替真实结果。</p>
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

        <div class="ai-draft-box">
          <div class="ai-draft-head">
            <b>✨ AI 帮填</b>
            <span class="ai-mode">{{ serviceStatus && serviceStatus.ai_cloud_available ? ('云端大模型' + (serviceStatus.ai_vision_available ? ' + 多模态 ' + (serviceStatus.ai_vision_model || 'deepseek-flash') : '') + (serviceStatus.weather_available ? ' + 高德天气' : '') + '已启用 · 失败自动降级本地端侧模型') : ('云端未配置 · 使用本地端侧模型（离线可用）' + (serviceStatus && serviceStatus.weather_available ? ' · 高德天气已启用' : '')) }}</span>
          </div>
          <textarea
            v-model="aiDraftText"
            class="ai-draft-input"
            rows="2"
            maxlength="500"
            placeholder="一句话，例如：明天福州飞成都，预算 800 两张，晚班直飞"
          ></textarea>
          <div class="ai-draft-row">
            <label class="ai-file-btn">
              📷 截图/图片
              <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" @change="onAiDraftImageChange" />
            </label>
            <span v-if="aiDraftImageName" class="ai-file-name">{{ aiDraftImageName }} <button type="button" @click="clearAiDraftImage">移除</button></span>
            <button type="button" class="btn primary small" :disabled="aiDraftBusy" @click="runAiDraft">{{ aiDraftBusy ? 'AI 思考中…' : 'AI 帮填表单' }}</button>
            <button type="button" class="btn ghost small" @click="applyPreferenceDefaultsToForm">按 AI 记忆预填</button>
          </div>
          <p v-if="aiDraftError" class="err">{{ aiDraftError }}</p>
          <div v-if="aiDraftResult" class="ai-draft-result">
            <div><b>{{ SOURCE_LABEL[aiDraftResult.source] || aiDraftResult.source }}</b> · {{ aiDraftResult.reply }}</div>
            <div v-if="(aiDraftResult.preference_applied || []).length" class="ai-draft-meta">
              AI 记忆补全：{{ aiDraftResult.preference_applied.map((p) => p.label).join('、') }}
            </div>
            <div v-if="(aiDraftResult.follow_up_questions || []).length" class="ai-draft-meta warn">
              待确认：{{ aiDraftResult.follow_up_questions.join('；') }}
            </div>
            <div v-if="aiDraftResult.image_note" class="ai-draft-meta warn">{{ aiDraftResult.image_note }}</div>
            <div class="ai-draft-disclaimer">{{ aiDraftResult.disclaimer }}</div>
          </div>
        </div>

        <div class="form-block">
            <div class="form-block-title">行程</div>
            <div class="seg">
              <button type="button" :class="{ active: createForm.tripType === 'oneway' }" @click="createForm.tripType = 'oneway'">单程</button>
              <button type="button" :class="{ active: createForm.tripType === 'roundtrip' }" @click="createForm.tripType = 'roundtrip'">往返</button>
              <button type="button" :class="{ active: createForm.tripType === 'multicity' }" @click="createForm.tripType = 'multicity'">多程/缺口程</button>
            </div>
            <div v-if="createForm.tripType !== 'multicity'" class="route-grid">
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
            <div v-else class="form-block" style="padding:0;box-shadow:none">
              <div v-for="(leg, idx) in createForm.legs" :key="idx" class="leg-row" style="border:1px solid #e5e7eb;border-radius:10px;padding:8px;margin-bottom:8px">
                <div class="form-block-title">第{{ idx + 1 }}程
                  <button v-if="createForm.legs.length > 2" type="button" class="link-btn danger" @click="removeCreateLeg(idx)">移除</button>
                </div>
                <div class="form-grid two">
                  <div class="field">
                    <label :for="`f-leg-origin-${idx}`">出发地</label>
                    <input :id="`f-leg-origin-${idx}`" v-model.trim="leg.origin" list="city-options" type="text" maxlength="20" placeholder="城市" />
                  </div>
                  <div class="field">
                    <label :for="`f-leg-dest-${idx}`">目的地</label>
                    <input :id="`f-leg-dest-${idx}`" v-model.trim="leg.destination" list="city-options" type="text" maxlength="20" placeholder="城市" />
                  </div>
                  <div class="field">
                    <label :for="`f-leg-date-${idx}`">日期</label>
                    <input :id="`f-leg-date-${idx}`" v-model="leg.date" type="date" :min="todayIso" />
                  </div>
                  <div class="field">
                    <label :for="`f-leg-budget-${idx}`">本程单张预算（可选）</label>
                    <input :id="`f-leg-budget-${idx}`" v-model="leg.budget" type="number" inputmode="numeric" min="1" step="1" placeholder="留空=用默认预算" />
                  </div>
                  <div class="field">
                    <label :for="`f-leg-qty-${idx}`">本程张数（可选）</label>
                    <input :id="`f-leg-qty-${idx}`" v-model="leg.quantity" type="number" inputmode="numeric" min="1" max="99" step="1" placeholder="留空=用默认数量" />
                  </div>
                </div>
              </div>
              <button v-if="createForm.legs.length < 4" type="button" class="btn ghost small" @click="addCreateLeg">＋ 添加一程（最多 4 程）</button>
              <p class="form-hint">缺口程示例：第1程 福州→成都，第2程 西安→福州（不走回头路）。每程可单独设置预算/张数。</p>
            </div>
          </div>

          <div v-if="createForm.tripType !== 'multicity'" class="form-block">
            <div class="form-block-title">日期</div>
            <template v-if="createForm.tripType === 'roundtrip'">
              <label class="check-row">
                <input v-model="createForm.roundtripWindow" type="checkbox" />
                <span>去程/回程都支持灵活日期窗口（各自最长 14 天，哪天便宜哪天走）</span>
              </label>
              <template v-if="createForm.roundtripWindow">
                <div class="form-grid two">
                  <div class="field">
                    <label for="f-start">去程最早日期</label>
                    <input id="f-start" v-model="createForm.dateStart" type="date" :min="todayIso" />
                  </div>
                  <div class="field">
                    <label for="f-end">去程最晚日期</label>
                    <input id="f-end" v-model="createForm.dateEnd" type="date" :min="createForm.dateStart || todayIso" />
                  </div>
                  <div class="field">
                    <label for="f-back-start">回程最早日期</label>
                    <input id="f-back-start" v-model="createForm.backDateStart" type="date" :min="createForm.dateStart || todayIso" />
                  </div>
                  <div class="field">
                    <label for="f-back-end">回程最晚日期</label>
                    <input id="f-back-end" v-model="createForm.backDateEnd" type="date" :min="createForm.backDateStart || todayIso" />
                  </div>
                </div>
              </template>
              <div v-else class="form-grid two">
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
            <div class="form-block-title">乘客构成与预算</div>
            <div class="form-grid three" style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px">
              <div class="field">
                <label for="f-adults">成人（≥1）</label>
                <input id="f-adults" v-model.number="createForm.adults" type="number" inputmode="numeric" min="1" max="99" step="1" />
              </div>
              <div class="field">
                <label for="f-children">儿童（2–12 岁）</label>
                <input id="f-children" v-model.number="createForm.children" type="number" inputmode="numeric" min="0" max="99" step="1" />
              </div>
              <div class="field">
                <label for="f-infants">婴儿（<2 岁不占座）</label>
                <input id="f-infants" v-model.number="createForm.infants" type="number" inputmode="numeric" min="0" max="99" step="1" />
              </div>
            </div>
            <p v-if="createPassengerMix.active" class="form-hint">
              共 {{ createPassengerMix.adults }} 成人 + {{ createPassengerMix.children }} 儿童 + {{ createPassengerMix.infants }} 婴儿（占座 {{ createPassengerMix.seats }} 人）；预算按<b>整单估算总价</b>比较：成人全价 + 儿童 50% + 婴儿 10%，儿童免机建、婴儿免机建燃油（实际以官方页面为准）。
            </p>
            <div class="form-grid two">
              <div class="field">
                <label for="f-budget">{{ createPassengerMix.active ? '整单总预算上限（元）' : '每张预算上限（元）' }}</label>
                <input id="f-budget" v-model="createForm.budget" type="number" inputmode="numeric" min="1" step="1" :placeholder="createPassengerMix.active ? '留空 = 整单不限预算' : '留空 = 不限预算'" />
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
                <label for="f-qty">需要几张{{ createPassengerMix.active ? '（由乘客构成自动计算）' : '' }}</label>
                <input id="f-qty" v-model.number="createForm.quantity" type="number" inputmode="numeric" min="1" max="99" step="1" :disabled="createPassengerMix.active" :value="createPassengerMix.active ? createPassengerMix.seats : createForm.quantity" />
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
              <div class="field">
                <label for="f-faretier">票价档位（可选）</label>
                <select id="f-faretier" v-model="createForm.fareTier">
                  <option v-for="o in FARE_TIER_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
                </select>
              </div>
              <div class="field">
                <label for="f-arrive">最晚到达时间（可选）</label>
                <input id="f-arrive" v-model="createForm.arriveBefore" type="time" />
              </div>
              <div class="field">
                <label for="f-duration">最长总时长（小时，可选）</label>
                <input id="f-duration" v-model="createForm.maxDurationHours" type="number" inputmode="numeric" min="1" max="48" step="1" placeholder="留空 = 不限" />
              </div>
              <div class="field">
                <label for="f-baggage">免费托运行李额至少（kg，可选）</label>
                <input id="f-baggage" v-model="createForm.minBaggageKg" type="number" inputmode="numeric" min="0" max="50" step="1" placeholder="如 20；0 = 需可带手提" />
              </div>
            </div>
            <div class="check-row" style="gap:16px;flex-wrap:wrap">
              <label class="check-row" style="margin:0"><input v-model="createForm.refundable" type="checkbox" /><span>要求可退票</span></label>
              <label class="check-row" style="margin:0"><input v-model="createForm.changeable" type="checkbox" /><span>要求可改签</span></label>
            </div>
            <p class="form-hint">支持成人/儿童/婴儿、港澳台与国际航线（国际/地区航线按跨境税费估算并附带护照/签证/时区提示，实际以官方页面为准）；行李额/退改签按数据源返回字段过滤，源未返回时设置该条件可能不命中。</p>
            <label class="check-row">
              <input v-model="createForm.directOnly" type="checkbox" />
              <span>只看直飞（不接受中转）</span>
            </label>
          </div>

        <div class="form-block compact">
          <div class="form-block-title">有效至</div>
          <div class="field">
            <label for="f-valid">有效至（到期自动结束）</label>
            <input id="f-valid" v-model="createForm.validUntil" type="date" :min="todayIso" />
          </div>
        </div>

        <div class="form-block compact">
          <div class="form-block-title">通知设置（可选，留空沿用全局）</div>
          <div class="form-grid two">
            <div class="field">
              <label for="f-quiet-start">免打扰开始（0–23 点）</label>
              <input id="f-quiet-start" v-model="createForm.quietStart" type="number" inputmode="numeric" min="0" max="23" step="1" placeholder="如 23" />
            </div>
            <div class="field">
              <label for="f-quiet-end">免打扰结束（0–23 点）</label>
              <input id="f-quiet-end" v-model="createForm.quietEnd" type="number" inputmode="numeric" min="0" max="23" step="1" placeholder="如 7" />
            </div>
          </div>
          <label class="check-row">
            <input v-model="createForm.notifyExternal" type="checkbox" />
            <span>允许站外提醒（Webhook / 飞书私聊；关闭后仅站内 WS 与页面提醒）</span>
          </label>
          <label class="check-row">
            <input v-model="createForm.priorityHigh" type="checkbox" />
            <span>高优先级巡检（更短轮询间隔，适合限时/稀缺票；临近出发会自动加快）</span>
          </label>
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
          航线：{{ (editOrder.conditions || {}).route }}<template v-if="Array.isArray((editOrder.conditions || {}).legs)">（多程/缺口程行程：日期与各程路线请在取消后重新新建）</template>（如需更换航线或目标，请取消后重新新建）
        </p>

        <template v-if="editOrder.category === 'flight'">
          <div v-if="!Array.isArray((editOrder.conditions || {}).legs)" class="form-block">
            <div class="form-block-title">日期</div>
            <template v-if="(editOrder.conditions || {}).round_trip === '1'">
              <label class="check-row">
                <input v-model="editForm.roundtripWindow" type="checkbox" />
                <span>去程/回程都支持灵活日期窗口（各自最长 14 天）</span>
              </label>
              <template v-if="editForm.roundtripWindow">
                <div class="form-grid two">
                  <div class="field">
                    <label for="e-start">去程最早</label>
                    <input id="e-start" v-model="editForm.dateStart" type="date" :min="todayIso" />
                  </div>
                  <div class="field">
                    <label for="e-end">去程最晚</label>
                    <input id="e-end" v-model="editForm.dateEnd" type="date" :min="editForm.dateStart || todayIso" />
                  </div>
                  <div class="field">
                    <label for="e-back-start">回程最早</label>
                    <input id="e-back-start" v-model="editForm.backDateStart" type="date" :min="editForm.dateStart || todayIso" />
                  </div>
                  <div class="field">
                    <label for="e-back-end">回程最晚</label>
                    <input id="e-back-end" v-model="editForm.backDateEnd" type="date" :min="editForm.backDateStart || todayIso" />
                  </div>
                </div>
              </template>
              <div v-else class="form-grid two">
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
            <div class="form-block-title">乘客构成与预算</div>
            <div class="form-grid three" style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px">
              <div class="field">
                <label for="e-adults">成人（≥1）</label>
                <input id="e-adults" v-model.number="editForm.adults" type="number" inputmode="numeric" min="1" max="99" step="1" />
              </div>
              <div class="field">
                <label for="e-children">儿童（2–12 岁）</label>
                <input id="e-children" v-model.number="editForm.children" type="number" inputmode="numeric" min="0" max="99" step="1" />
              </div>
              <div class="field">
                <label for="e-infants">婴儿（<2 岁不占座）</label>
                <input id="e-infants" v-model.number="editForm.infants" type="number" inputmode="numeric" min="0" max="99" step="1" />
              </div>
            </div>
            <p v-if="editPassengerMix.active" class="form-hint">
              共 {{ editPassengerMix.adults }} 成人 + {{ editPassengerMix.children }} 儿童 + {{ editPassengerMix.infants }} 婴儿（占座 {{ editPassengerMix.seats }} 人）；预算按整单估算总价比较。
            </p>
            <div class="form-grid two">
              <div class="field">
                <label for="e-budget">{{ editPassengerMix.active ? '整单总预算上限（元）' : '每张预算上限（元）' }}</label>
                <input id="e-budget" v-model="editForm.budget" type="number" inputmode="numeric" min="1" step="1" :placeholder="editPassengerMix.active ? '留空 = 整单不限预算' : '留空 = 不限预算'" />
                <p class="form-hint">按含税估算价比较（票面价 + 机场建设费 + 燃油附加费）。</p>
              </div>
              <div class="field">
                <label for="e-qty">需要几张{{ editPassengerMix.active ? '（由乘客构成自动计算）' : '' }}</label>
                <input id="e-qty" v-model.number="editForm.quantity" type="number" inputmode="numeric" min="1" max="99" step="1" :disabled="editPassengerMix.active" :value="editPassengerMix.active ? editPassengerMix.seats : editForm.quantity" />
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
              <div class="field">
                <label for="e-faretier">票价档位（可选）</label>
                <select id="e-faretier" v-model="editForm.fareTier">
                  <option v-for="o in FARE_TIER_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
                </select>
              </div>
              <div class="field">
                <label for="e-arrive">最晚到达时间（可选）</label>
                <input id="e-arrive" v-model="editForm.arriveBefore" type="time" />
              </div>
              <div class="field">
                <label for="e-duration">最长总时长（小时，可选）</label>
                <input id="e-duration" v-model="editForm.maxDurationHours" type="number" inputmode="numeric" min="1" max="48" step="1" placeholder="留空 = 不限" />
              </div>
              <div class="field">
                <label for="e-baggage">免费托运行李额至少（kg，可选）</label>
                <input id="e-baggage" v-model="editForm.minBaggageKg" type="number" inputmode="numeric" min="0" max="50" step="1" placeholder="留空 = 不限" />
              </div>
            </div>
            <div class="check-row" style="gap:16px;flex-wrap:wrap">
              <label class="check-row" style="margin:0"><input v-model="editForm.refundable" type="checkbox" /><span>要求可退票</span></label>
              <label class="check-row" style="margin:0"><input v-model="editForm.changeable" type="checkbox" /><span>要求可改签</span></label>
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
          <div class="form-block-title">有效至</div>
          <div class="field">
            <label for="e-valid">有效至（到期自动结束）</label>
            <input id="e-valid" v-model="editForm.validUntil" type="date" :min="todayIso" />
          </div>
        </div>

        <div v-if="editOrder.category === 'flight'" class="form-block compact">
          <div class="form-block-title">通知设置（可选，留空沿用全局）</div>
          <div class="form-grid two">
            <div class="field">
              <label for="e-quiet-start">免打扰开始（0–23 点）</label>
              <input id="e-quiet-start" v-model="editForm.quietStart" type="number" inputmode="numeric" min="0" max="23" step="1" placeholder="留空 = 全局" />
            </div>
            <div class="field">
              <label for="e-quiet-end">免打扰结束（0–23 点）</label>
              <input id="e-quiet-end" v-model="editForm.quietEnd" type="number" inputmode="numeric" min="0" max="23" step="1" placeholder="留空 = 全局" />
            </div>
          </div>
          <label class="check-row">
            <input v-model="editForm.notifyExternal" type="checkbox" />
            <span>允许站外提醒（Webhook / 飞书私聊）</span>
          </label>
          <label class="check-row">
            <input v-model="editForm.priorityHigh" type="checkbox" />
            <span>高优先级巡检（更短轮询间隔）</span>
          </label>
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
    <Transition name="sheet">
      <UserManualSheet v-if="manualOpen" @close="closeManual" />
    </Transition>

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

    <!-- AI 智能体：自主规划、工具调用、多轮记忆与待确认方案（修改需人工确认） -->
    <Transition name="sheet">
      <AgentChatSheet v-if="agentOpen" @close="agentOpen = false" @changed="refresh" />
    </Transition>

    <!-- 我的数据：导出 JSON 审计包 / 身份迁移 / 彻底删除 -->
    <Transition name="sheet">
      <UserDataSheet
        v-if="dataSheetOpen"
        v-model:delete-armed="deleteArmed"
        v-model:recovery-code-input="recoveryCodeInput"
        v-model:transfer-claim-input="transferClaimInput"
        :data-busy="dataBusy"
        :recovery-copied="recoveryCopied"
        :recovery-busy="recoveryBusy"
        :transfer-code="transferCode"
        :transfer-code-busy="transferCodeBusy"
        :transfer-claim-busy="transferClaimBusy"
        :ai-policy="aiPolicy"
        :ai-policy-busy="aiPolicyBusy"
        @close="closeDataSheet"
        @export="exportMyData"
        @copy-recovery="copyRecoveryCode"
        @restore-recovery="restoreIdentity"
        @generate-transfer="generateTransferCode"
        @claim-transfer="claimTransferIdentity"
        @toggle-ai-policy="toggleAiPolicy"
        @delete="deleteMyData"
      />
    </Transition>

    <!-- P1-5 AI 时机预测弹层 -->
    <div v-if="forecastOrder" class="sheet-mask" @click.self="forecastOrder = null">
      <div class="sheet insight-sheet">
        <div class="sheet-head">
          <h2>📈 AI 时机预测</h2>
          <button class="x" @click="forecastOrder = null">✕</button>
        </div>
        <p class="ins-sub">{{ forecastOrder.target }}</p>
        <div v-if="forecastLoading && !activeForecast" class="r-empty">正在基于本地历史报价计算…</div>
        <p v-else-if="forecastError" class="err">{{ forecastError }}</p>
        <template v-else-if="activeForecast">
          <div class="ai-score-row">
            <div class="ai-score"><b>{{ activeForecast.buy_score ?? '—' }}</b><span>/100 时机评分</span></div>
            <div class="ai-rec">{{ activeForecast.recommendation_label }}</div>
          </div>
          <div class="ins-disclaimer">⚠ {{ activeForecast.disclaimer }}</div>
          <div class="ins-summary">{{ activeForecast.narrative }}</div>
          <div class="ai-kv">
            <span>当前 ¥{{ activeForecast.current_price ?? '—' }}</span>
            <span>历史最低 ¥{{ activeForecast.history_low ?? '—' }}</span>
            <span>历史中位 ¥{{ activeForecast.history_median ?? '—' }}</span>
            <span>样本 {{ activeForecast.sample_count }} 条 · 置信度 {{ activeForecast.confidence }}</span>
          </div>
          <div class="ins-block">
            <div class="ins-block-title">评分依据（可解释因子）</div>
            <div v-for="f in activeForecast.factors || []" :key="f.key" class="ai-factor">
              <b>{{ f.label }}</b>
              <span>{{ f.value }}</span>
              <em>{{ f.detail }}</em>
            </div>
          </div>
          <div v-if="activeForecast.backtest" class="ins-block">
            <div class="ins-block-title">历史回测（滚动一步预测，仅供参考）</div>
            <div v-if="activeForecast.backtest.evaluated_days" class="ai-kv">
              <span>评估 {{ activeForecast.backtest.evaluated_days }} 天</span>
              <span>MAE ¥{{ activeForecast.backtest.mae }}</span>
              <span v-if="activeForecast.backtest.mape_pct != null">MAPE {{ activeForecast.backtest.mape_pct }}%</span>
              <span v-if="activeForecast.backtest.direction_accuracy != null">方向准确率 {{ Math.round(activeForecast.backtest.direction_accuracy * 100) }}%</span>
            </div>
            <p class="ins-tip">{{ activeForecast.backtest.note }}</p>
          </div>
          <div v-if="(activeForecast.forecast_next_days || []).length" class="ins-block">
            <div class="ins-block-title">未来 5 天趋势外推（线性回归，仅供参考）</div>
            <div class="ai-forecast-days">
              <span v-for="d in activeForecast.forecast_next_days" :key="d.date">{{ formatDate(d.date) }} · ¥{{ d.predicted_price }}</span>
            </div>
          </div>
          <p class="ins-tip">模型：{{ activeForecast.model }}（本地统计学习，零网络）；仅提供参考，不会自动改单或下单。</p>
        </template>
      </div>
    </div>

    <!-- P2-2 多模态 AI 行程规划弹层 -->
    <div v-if="tripOrder" class="sheet-mask" @click.self="tripOrder = null">
      <div class="sheet insight-sheet">
        <div class="sheet-head">
          <h2>🧭 AI 行程规划</h2>
          <button class="x" @click="tripOrder = null">✕</button>
        </div>
        <p class="ins-sub">{{ tripOrder.target }}</p>
        <div class="form-block compact">
          <textarea
            v-model="tripNotes"
            class="ai-draft-input"
            rows="2"
            maxlength="500"
            placeholder="补充备注：住哪里、和谁去、想吃什么…（可选）"
          ></textarea>
          <div class="ai-draft-row">
            <label class="ai-file-btn">
              📷 上传截图
              <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" @change="onTripImageChange" />
            </label>
            <span v-if="tripImageName" class="ai-file-name">{{ tripImageName }}</span>
            <button class="btn primary small" :disabled="tripLoading" @click="generateTripPlan">
              {{ tripLoading ? 'AI 规划中…' : '生成 AI 行程规划' }}
            </button>
          </div>
        </div>
        <p v-if="tripError" class="err">{{ tripError }}</p>
        <div v-if="tripLoading && !tripPlan" class="r-empty">正在规划…</div>
        <template v-else-if="tripPlan">
          <div class="ai-source-chip">
            {{ SOURCE_LABEL[tripPlan.plan.source] || tripPlan.plan.source }} · {{ tripPlan.plan.model }}
            <template v-if="tripPlan.image_used"> · 已识别图片</template>
          </div>
          <div class="ins-summary">{{ tripPlan.plan.summary }}</div>
          <div class="ai-kv">
            <span v-if="tripPlan.facts.flight_no">航班 {{ tripPlan.facts.flight_no }}</span>
            <span v-if="tripPlan.facts.depart_time">起飞 {{ tripPlan.facts.depart_time }}</span>
            <span v-if="tripPlan.facts.weather">天气 {{ tripPlan.facts.weather }}</span>
            <span v-if="tripPlan.facts.distance_km">直线距离约 {{ tripPlan.facts.distance_km }} km</span>
          </div>
          <p v-if="tripPlan.facts.map_note" class="form-hint">{{ tripPlan.facts.map_note }}</p>
          <p v-if="tripPlan.image_note" class="ai-draft-meta warn">{{ tripPlan.image_note }}</p>
          <div class="ins-block">
            <div class="ins-block-title">行程时间线</div>
            <div v-for="(item, idx) in tripPlan.plan.timeline || []" :key="idx" class="trip-item">
              <span class="trip-time">{{ item.time }}</span>
              <div>
                <b>{{ item.title }}</b>
                <p>{{ item.detail }}</p>
              </div>
            </div>
          </div>
          <div v-if="(tripPlan.plan.tips || []).length" class="ins-block">
            <div class="ins-block-title">AI 建议</div>
            <ul class="ai-tips">
              <li v-for="(t, i) in tripPlan.plan.tips" :key="i">{{ t }}</li>
            </ul>
          </div>
          <div v-if="(tripPlan.plan.checklist_additions || []).length" class="ins-block">
            <div class="ins-block-title">建议加入出行清单</div>
            <div class="ai-kv">
              <span v-for="(c, i) in tripPlan.plan.checklist_additions" :key="i">＋ {{ c }}</span>
            </div>
          </div>
          <p class="ins-tip">{{ tripPlan.disclaimer }}</p>
        </template>
        <p v-else class="r-empty">还没有行程规划，填写备注或上传截图后点「生成 AI 行程规划」</p>
      </div>
    </div>

    <!-- P1-6 AI 记忆弹层 -->
    <Transition name="sheet">
      <div v-if="prefOpen" class="sheet-mask" @click.self="prefOpen = false">
        <div class="sheet">
          <div class="sheet-head">
            <h2>🧠 AI 记忆 · 长期偏好</h2>
            <button class="x" @click="prefOpen = false">✕</button>
          </div>
          <p class="data-tip">从你的委托里学习长期偏好（至少 2 条证据），全部显式可见、可改、可清空；只在字段缺失时作为默认建议，不覆盖你明确选择。</p>
          <div v-if="prefLoading" class="r-empty">正在读取偏好记忆…</div>
          <p v-else-if="prefError" class="err">{{ prefError }}</p>
          <template v-else>
            <div v-if="prefProfile" class="pref-status">
              <span>自动学习：{{ prefProfile.learning_enabled ? '开启' : '已暂停（手工设置或清空后）' }}</span>
              <span v-if="prefProfile.list && prefProfile.list.length">共 {{ prefProfile.list.length }} 项</span>
            </div>
            <div v-if="prefProfile && prefProfile.list && prefProfile.list.length" class="pref-list">
              <div v-for="e in prefProfile.list" :key="e.key" class="pref-row">
                <span class="pref-key">{{ { time_pref: '起飞时段', direct_only: '直飞', cabin: '舱等', airline: '偏好航司', quantity: '常用张数', budget_max: '常见预算', route: '常蹲航线' }[e.key] || e.key }}</span>
                <b>{{ e.label }}</b>
                <span class="pref-src" :class="e.source">{{ e.source === 'manual' ? '手工' : `学习 ${e.evidence}/${e.total} · 置信 ${Math.round((e.confidence || 0) * 100)}%` }}</span>
              </div>
            </div>
            <div v-else class="r-empty">还没有学习到偏好：多创建几条相似委托后会自动总结</div>
            <div class="form-block">
              <div class="form-block-title">手工设置（保存后优先于自动学习）</div>
              <div class="form-grid two">
                <div class="field">
                  <label>起飞时段</label>
                  <select v-model="prefForm.time_pref">
                    <option value="">不设置</option><option value="早">早班</option><option value="午">午间</option><option value="晚">晚班</option><option value="红眼">凌晨/红眼</option>
                  </select>
                </div>
                <div class="field">
                  <label>舱等</label>
                  <select v-model="prefForm.cabin">
                    <option value="">不设置</option><option value="economy">经济舱</option><option value="business">商务舱</option><option value="first">头等舱</option>
                  </select>
                </div>
                <div class="field">
                  <label>偏好航司</label>
                  <input v-model.trim="prefForm.airline" maxlength="32" placeholder="如 川航" />
                </div>
                <div class="field">
                  <label>常蹲航线</label>
                  <input v-model.trim="prefForm.route" maxlength="64" placeholder="如 福州-成都" />
                </div>
                <div class="field">
                  <label>常见预算（元）</label>
                  <input v-model="prefForm.budget_max" type="number" min="1" />
                </div>
                <div class="field">
                  <label>常用张数</label>
                  <input v-model="prefForm.quantity" type="number" min="1" max="99" />
                </div>
              </div>
              <label class="check-row">
                <input v-model="prefForm.direct_only" type="checkbox" />
                <span>只看直飞</span>
              </label>
            </div>
            <div class="sheet-actions">
              <button class="btn ghost" @click="clearPrefs">清空记忆</button>
              <button class="btn ghost" @click="refreshPrefs">重新学习</button>
              <button class="btn primary grow" :disabled="prefSaving" @click="savePrefs">{{ prefSaving ? '保存中…' : '保存偏好' }}</button>
            </div>
          </template>
        </div>
      </div>
    </Transition>

    <!-- P1-7 跨端连接弹层 -->
    <Transition name="sheet">
      <div v-if="bindOpen" class="sheet-mask" @click.self="bindOpen = false">
        <div class="sheet">
          <div class="sheet-head">
            <h2>🔗 跨端连接</h2>
            <button class="x" @click="bindOpen = false">✕</button>
          </div>
          <p class="data-tip">把望航连接到手机系统分享和飞书机器人：在手机上把文本/截图「分享到望航」会自动生成 AI 草稿；在飞书绑定后可用对话查委托、建草稿、确认。</p>
          <div class="data-block">
            <b>📱 手机系统分享到望航</b>
            <p>安装/添加到主屏幕后，在浏览器或聊天 App 点分享 → 选择「望航」；页面会打开并自动用 AI 解析分享的文字或截图（只生成草稿，不直接提交）。</p>
          </div>
          <div class="data-block">
            <b>🤖 飞书应用机器人</b>
            <p>在望航用户端生成一次性绑定码，然后在飞书机器人对话里发送「绑定 绑定码」。</p>
            <button class="btn ghost block" @click="generateBindCode">生成飞书绑定码</button>
            <div v-if="bindCode" class="bind-code-box">
              <div class="bind-code">{{ bindCode.code }}</div>
              <p>{{ bindCode.instructions }}</p>
              <p class="form-hint">可用命令：我的委托 / 帮我蹲 明天福州飞成都 预算800 两张 / 确认 单号 / 取消 单号 / 帮助</p>
            </div>
          </div>
          <div class="data-block">
            <b>已绑定渠道</b>
            <div v-if="bindLoading" class="r-empty">加载中…</div>
            <div v-else-if="!bindings.length" class="r-empty">还没有绑定任何渠道</div>
            <div v-for="b in bindings" :key="b.id" class="pref-row">
              <span>{{ b.channel }} · {{ b.external_id_masked }}</span>
              <button class="btn danger-outline small" @click="unbindChannel(b.id)">解绑</button>
            </div>
          </div>
          <p v-if="bindError" class="err">{{ bindError }}</p>
        </div>
      </div>
    </Transition>

    <!-- P2-3 搭子共享委托弹层 -->
    <Transition name="sheet">
      <div v-if="shareOpen" class="sheet-mask" @click.self="shareOpen = false">
        <div class="sheet insight-sheet">
          <div class="sheet-head">
            <h2>👥 搭子共享委托</h2>
            <button class="x" @click="shareOpen = false">✕</button>
          </div>
          <p v-if="shareError" class="err">{{ shareError }}</p>
          <template v-if="!shareOrder && !shareData">
            <div class="form-block">
              <div class="form-block-title">有邀请码？加入搭子的共享委托</div>
              <div class="form-grid two">
                <div class="field">
                  <label>邀请码</label>
                  <input v-model.trim="shareJoinCode" maxlength="16" placeholder="8 位邀请码" />
                </div>
                <div class="field">
                  <label>你的昵称</label>
                  <input v-model.trim="shareJoinName" maxlength="20" placeholder="如 小王" />
                </div>
                <div class="field">
                  <label>你的预算（元，可选）</label>
                  <input v-model="shareJoinPrefs.budget_max" type="number" min="1" />
                </div>
                <div class="field">
                  <label>你的时段偏好</label>
                  <select v-model="shareJoinPrefs.time_pref">
                    <option value="">不限</option><option value="早">早班</option><option value="午">午间</option><option value="晚">晚班</option><option value="红眼">凌晨/红眼</option>
                  </select>
                </div>
                <div class="field">
                  <label>偏好航司（可选）</label>
                  <input v-model.trim="shareJoinPrefs.airline" maxlength="32" />
                </div>
              </div>
              <label class="check-row">
                <input v-model="shareJoinPrefs.direct_only" type="checkbox" />
                <span>必须直飞</span>
              </label>
              <button class="btn primary block" :disabled="shareJoining" @click="joinShareFlow()">
                {{ shareJoining ? '加入中…' : '加入共享委托' }}
              </button>
            </div>
            <div class="ins-block">
              <div class="ins-block-title">我参与的共享</div>
              <div v-if="!shareList.length" class="r-empty">还没有共享委托。在「正在帮你盯」的委托下点「搭子共享」即可开启。</div>
              <div v-for="s in shareList" :key="s.code" class="share-list-row">
                <div>
                  <b>#{{ s.order_id }} {{ s.order_target }}</b>
                  <span>{{ s.role === 'owner' ? '我是发起人' : '我是成员' }} · 邀请码 {{ s.code }}</span>
                </div>
                <button class="btn ghost small" @click="loadShareByCode(s.code)">打开</button>
              </div>
            </div>
          </template>
          <template v-else-if="shareOrder && !shareData && !shareLoading">
            <p class="ins-sub">{{ shareOrder.target }}</p>
            <p class="data-tip">开启后生成邀请码，搭子可以加入并填写各自预算/时段/直飞偏好；系统自动汇总最严格共识与冲突提示，只有你确认后才会更新委托条件。</p>
            <button class="btn primary block" @click="createShareForOrder">开启共享并生成邀请码</button>
          </template>
          <div v-else-if="shareLoading && !shareData" class="r-empty">正在加载共享信息…</div>
          <template v-else-if="shareData">
            <div class="share-head">
              <div>
                <b>#{{ shareData.order_id }} {{ shareData.order_target }}</b>
                <span class="share-role">{{ shareData.viewer_role === 'owner' ? '发起人' : shareData.viewer_role === 'member' ? '成员' : '管理员' }}</span>
              </div>
              <div class="share-code">邀请码 <b>{{ shareData.code }}</b><span v-if="shareData.expires_at_local"> · {{ shareData.expires_at_local }} 前有效</span></div>
            </div>
            <p class="ins-sub">把邀请码或链接 {{ shareData.code }} 发给搭子（用户端「搭子」入口输入邀请码即可加入）。</p>
            <div class="ins-block">
              <div class="ins-block-title">成员（{{ (shareData.members || []).length }}）</div>
              <div v-for="m in shareData.members" :key="m.id" class="share-member">
                <b>{{ m.display_name }}</b>
                <span>{{ m.role === 'owner' ? '发起人' : '成员' }}</span>
                <em>
                  {{ m.budget_max != null ? `预算¥${m.budget_max}` : '预算不限' }}
                  {{ m.time_pref ? ' · ' + ({ 早: '早班', 午: '午间', 晚: '晚班', 红眼: '凌晨/红眼' }[m.time_pref] || m.time_pref) : '' }}
                  {{ m.direct_only ? ' · 必须直飞' : '' }}
                  {{ m.airline ? ' · ' + m.airline : '' }}
                </em>
              </div>
            </div>
            <div class="ins-block">
              <div class="ins-block-title">多人偏好共识（最严格约束聚合）</div>
              <div class="ai-kv">
                <span>预算 ¥{{ shareData.consensus.budget_max ?? '不限' }}</span>
                <span>时段 {{ shareData.consensus.time_pref || '不限/冲突' }}</span>
                <span>直飞 {{ shareData.consensus.direct_only ? '必须' : '不限' }}</span>
                <span v-if="shareData.consensus.cabin">舱等 {{ ({ economy: '经济舱', business: '商务舱', first: '头等舱' }[shareData.consensus.cabin] || shareData.consensus.cabin) }}</span>
                <span v-if="shareData.consensus.airline">航司 {{ shareData.consensus.airline }}</span>
              </div>
              <p v-if="(shareData.consensus.conflicts || []).length" class="ai-draft-meta warn">冲突：{{ shareData.consensus.conflicts.join('；') }}</p>
              <p class="ins-summary">{{ shareData.consensus.advice }}</p>
              <button v-if="shareData.can_apply" class="btn primary small" @click="applyShareConsensus">按共识更新我的委托</button>
              <p v-if="!shareData.consensus.needs_update" class="form-hint">当前委托条件已符合共识，无需更新。</p>
            </div>
            <div v-if="shareData.viewer_role === 'member'" class="ins-block">
              <div class="ins-block-title">我的偏好</div>
              <div class="form-grid two">
                <div class="field">
                  <label>预算（元）</label>
                  <input v-model="shareJoinPrefs.budget_max" type="number" min="1" />
                </div>
                <div class="field">
                  <label>时段</label>
                  <select v-model="shareJoinPrefs.time_pref">
                    <option value="">不限</option><option value="早">早班</option><option value="午">午间</option><option value="晚">晚班</option><option value="红眼">凌晨/红眼</option>
                  </select>
                </div>
                <div class="field">
                  <label>航司</label>
                  <input v-model.trim="shareJoinPrefs.airline" maxlength="32" />
                </div>
              </div>
              <label class="check-row">
                <input v-model="shareJoinPrefs.direct_only" type="checkbox" />
                <span>必须直飞</span>
              </label>
              <div class="sheet-actions">
                <button class="btn ghost" @click="leaveShare">退出共享</button>
                <button class="btn primary grow" @click="saveShareMemberPrefs">保存我的偏好</button>
              </div>
            </div>
            <div v-if="(shareData.cards || []).length" class="ins-block">
              <div class="ins-block-title">决策卡投票（仅参考，不自动下单）</div>
              <div v-for="c in shareData.cards" :key="c.id" class="share-card">
                <div>
                  <b>{{ c.title }}</b>
                  <span>¥{{ c.price }} × {{ c.quantity }} · {{ c.status }}</span>
                </div>
                <div class="share-votes">
                  同意 {{ c.votes.agree }} · 再等等 {{ c.votes.wait }}
                  <template v-if="shareData.viewer_role !== 'admin'">
                    <button class="btn ghost small" :class="{ active: c.votes.viewer_vote === 'agree' }" @click="voteShareCard(c.id, 'agree')">同意</button>
                    <button class="btn ghost small" :class="{ active: c.votes.viewer_vote === 'wait' }" @click="voteShareCard(c.id, 'wait')">再等等</button>
                  </template>
                </div>
              </div>
            </div>
            <div v-if="shareData.viewer_role === 'owner'" class="sheet-actions">
              <button class="btn ghost" @click="closeShareForOrder">关闭共享</button>
              <button class="btn primary grow" @click="loadShareByCode(shareData.code)">刷新共享信息</button>
            </div>
            <p class="ins-tip">{{ shareData.disclaimer }}</p>
          </template>
        </div>
      </div>
    </Transition>

    <!-- AI 模拟下单核价智能体弹层 -->
    <Transition name="sheet">
      <div v-if="fareProbeOrder" class="sheet-mask" @click.self="closeFareProbe">
        <div class="sheet insight-sheet" role="dialog" aria-modal="true" aria-label="AI 模拟下单核价">
          <div class="sheet-head">
            <h2>🧾 AI 模拟下单核价</h2>
            <button class="x" aria-label="关闭 AI 模拟下单核价" @click="closeFareProbe">✕</button>
          </div>
          <p class="ins-sub">{{ fareProbeOrder.target }}</p>

          <div v-if="fareProbeLoading" class="fp-loading">
            <span class="fp-spinner" aria-hidden="true"></span>
            <div>
              <b>正在模拟打开官方下单页核对真实费用…</b>
              <span>读取真实票面价 → 观察官方页面 → AI/规则估算</span>
            </div>
          </div>
          <p v-else-if="fareProbeError" class="err">{{ fareProbeError }}</p>
          <template v-else-if="fareProbeResult">
            <div class="fp-hero">
              <div>
                <div class="fp-label">最终费用（每人）</div>
                <div class="fp-price"><span>¥</span>{{ fareProbeResult.price_per_person }}</div>
                <div class="fp-total">
                  共 {{ fareProbeResult.quantity }} 张/人份 · 合计约 <b>¥{{ fareProbeResult.total_price }}</b>
                  <template v-if="fareProbeResult.flight_no"> · {{ fareProbeResult.flight_no }}</template>
                </div>
              </div>
              <span class="fp-source" :class="fareProbeResult.verified ? 'verified' : 'estimated'">
                {{ fareProbeResult.fare_source_label }}
              </span>
            </div>

            <div class="fp-block">
              <div class="ins-block-title">费用明细（成人/人）</div>
              <div class="fp-breakdown">
                <span>票面价 <b>¥{{ fareProbeResult.ticket_price }}</b></span>
                <span>机场建设费 <b>¥{{ fareProbeResult.airport_fee }}</b></span>
                <span>燃油附加费 <b>¥{{ fareProbeResult.fuel_surcharge }}</b></span>
                <span v-if="fareProbeResult.tax">境外/其他税费 <b>¥{{ fareProbeResult.tax }}</b></span>
              </div>
              <p class="form-hint">
                核价时间 {{ fareProbeResult.checked_at_local }}
                · 置信度 {{ fareProbeConfidenceLabel(fareProbeResult.confidence) }}
                <template v-if="fareProbeResult.ai_model"> · 模型 {{ fareProbeResult.ai_model }}</template>
                <template v-if="fareProbeResult.cached"> · 短时缓存结果</template>
              </p>
            </div>

            <div v-if="fareProbeResult.needs_login" class="fp-note warn">
              官方下单页要求登录后才能查看精准报价/结算费用；智能体未绕过登录，本次由「{{ fareProbeResult.fare_source_label }}」给出参考结果。
            </div>
            <div v-if="!fareProbeResult.verified" class="fp-note">
              这是可解释估算，不是官方结算页实测金额；登录后以下单页为准。
            </div>
            <div
              v-if="fareProbeResult.checkout_observation && fareProbeResult.checkout_observation.note && !fareProbeResult.verified"
              class="fp-page-note"
            >
              页面观察：{{ fareProbeResult.checkout_observation.note }}
              <template v-if="fareProbeResult.checkout_observation.title">（{{ fareProbeResult.checkout_observation.title }}）</template>
            </div>

            <div v-if="fareProbeResult.passenger_breakdown" class="ins-block">
              <div class="ins-block-title">乘客构成合计（整单）</div>
              <div class="ai-kv">
                <span v-for="line in fareProbeResult.passenger_breakdown.lines || []" :key="line.type">
                  {{ line.count }} {{ line.label }} ¥{{ line.subtotal }}
                </span>
              </div>
              <p class="form-hint">儿童/婴儿按公开规则比例估算，最终以飞猪官方页面为准。</p>
            </div>

            <div class="ins-block">
              <div class="ins-block-title">智能体核价轨迹</div>
              <div v-for="s in fareProbeResult.steps || []" :key="s.step" class="fp-step">
                <span
                  class="fp-step-no"
                  :class="{ blocked: s.status === 'blocked', error: s.status === 'error' }"
                >{{ s.step }}</span>
                <div class="fp-step-body">
                  <b>{{ fareProbeStepLabel(s.name) }}</b>
                  <span>{{ s.summary }}</span>
                </div>
              </div>
            </div>

            <p v-if="(fareProbeResult.evidence || []).length" class="fp-evidence">
              页面证据：{{ fareProbeResult.evidence.join(' ｜ ') }}
            </p>
            <p class="ins-tip">{{ fareProbeResult.disclaimer }}</p>
          </template>

          <div class="sheet-actions">
            <button class="btn ghost" @click="closeFareProbe">关闭</button>
            <button
              class="btn primary grow"
              :disabled="fareProbeLoading"
              @click="openFareProbe(fareProbeOrder, true)"
            >{{ fareProbeLoading ? '核价中…' : '重新核价' }}</button>
          </div>
        </div>
      </div>
    </Transition>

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

.demo-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  background: #fff7e6;
  border: 1px solid #ffd591;
  color: #ad4e00;
  border-radius: 12px;
  padding: 9px 12px;
  margin-bottom: 12px;
  font-size: 12.5px;
  line-height: 1.45;
}
.demo-banner-actions { display: flex; align-items: center; gap: 8px; flex: none; }
.demo-banner-actions button,
.demo-banner-actions a {
  font-size: 12px;
  font-weight: 600;
  color: #ad4e00;
  background: #fff;
  border: 1px solid #ffd591;
  border-radius: 999px;
  padding: 4px 9px;
  text-decoration: none;
}
.demo-banner-actions button:disabled { opacity: 0.6; }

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

.r-empty { font-size: 12.5px; color: var(--text-3); padding: 8px 0; text-align: center; }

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
  position: relative;
  font-size: 12px;
  color: var(--text-2);
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 999px;
  padding: 4px 8px;
  white-space: nowrap;
  -webkit-tap-highlight-color: transparent;
  transition: color 0.18s ease, border-color 0.18s ease, background-color 0.18s ease,
    box-shadow 0.18s ease, transform 0.16s ease;
  animation: ww-chip-in 0.36s cubic-bezier(0.22, 1, 0.36, 1) backwards;
}
.m-head-right .data-link:nth-of-type(1) { animation-delay: 0.02s; }
.m-head-right .data-link:nth-of-type(2) { animation-delay: 0.055s; }
.m-head-right .data-link:nth-of-type(3) { animation-delay: 0.09s; }
.m-head-right .data-link:nth-of-type(4) { animation-delay: 0.125s; }
.m-head-right .data-link:nth-of-type(5) { animation-delay: 0.16s; }
.m-head-right .data-link:nth-of-type(6) { animation-delay: 0.195s; }
@media (hover: hover) and (pointer: fine) {
  .data-link:hover {
    color: var(--primary);
    border-color: rgba(47, 109, 246, 0.55);
    background: #f8fbff;
    box-shadow: 0 4px 12px rgba(47, 109, 246, 0.16);
    transform: translateY(-1px);
  }
}
.data-link:active {
  color: var(--primary);
  border-color: var(--primary);
  background: var(--primary-soft);
  box-shadow: none;
  transform: scale(0.96);
}
.data-link:focus-visible {
  outline: none;
  color: var(--primary);
  border-color: var(--primary);
  box-shadow: 0 0 0 3px rgba(47, 109, 246, 0.22);
}

.ai-entry .ai-spark { display: inline-block; transform-origin: center; }
.data-link.has-hint .ai-spark { animation: ww-spark 3.4s ease-in-out infinite; }
.entry-dot {
  position: absolute;
  top: -2px;
  right: -2px;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--primary);
  box-shadow: 0 0 0 2px var(--card);
  opacity: 0;
  transform: scale(0.5);
  transition: opacity 0.2s ease, transform 0.2s ease;
  pointer-events: none;
}
.data-link.has-hint .entry-dot {
  opacity: 1;
  transform: scale(1);
  animation: ww-dot-breathe 2.4s ease-in-out infinite;
}

@keyframes ww-chip-in {
  from { opacity: 0; transform: translateY(6px) scale(0.97); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}
@keyframes ww-spark {
  0%, 82%, 100% { transform: rotate(0deg) scale(1); }
  88% { transform: rotate(-10deg) scale(1.14); }
  94% { transform: rotate(8deg) scale(1.06); }
}
@keyframes ww-dot-breathe {
  0%, 100% { box-shadow: 0 0 0 2px var(--card), 0 0 0 0 rgba(47, 109, 246, 0.34); }
  50% { box-shadow: 0 0 0 2px var(--card), 0 0 0 5px rgba(47, 109, 246, 0); opacity: 0.72; }
}
@media (prefers-reduced-motion: reduce) {
  .data-link,
  .data-link.has-hint .ai-spark,
  .data-link.has-hint .entry-dot {
    animation: none !important;
    transition: none !important;
  }
  .data-link:hover,
  .data-link:active { transform: none; }
}
.data-tip { font-size: 13px; color: var(--text-2); line-height: 1.6; margin-bottom: 12px; }
.data-block {
  background: var(--bg);
  border-radius: 12px;
  padding: 12px;
  margin-bottom: 10px;
}
.data-block b { font-size: 14px; }
.data-block p { font-size: 12.5px; color: var(--text-3); line-height: 1.55; margin: 5px 0 10px; }
.btn.danger { background: var(--red); color: #fff; }
.btn.danger:hover:not(:disabled) { background: #b91c1c; }
.btn.danger-outline { background: #fff; color: var(--red); border: 1px solid #f3b5b5; }
.btn.danger-outline:hover:not(:disabled) { background: var(--red-soft); }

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

/* ---------- AI+ 能力样式（P1/P2） ---------- */
.ai-draft-box {
  border: 1px solid #c7d8ff;
  background: linear-gradient(135deg, #f2f6ff 0%, #ffffff 80%);
  border-radius: 14px;
  padding: 10px 11px;
  margin-bottom: 12px;
}
.ai-draft-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 6px; flex-wrap: wrap; }
.ai-draft-head b { font-size: 13px; color: var(--primary-dark); }
.ai-mode { font-size: 11px; color: var(--text-3); }
.ai-draft-input {
  width: 100%;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 8px 9px;
  font-size: 13px;
  line-height: 1.5;
  background: #fff;
  resize: vertical;
  outline: none;
  font-family: inherit;
}
.ai-draft-input:focus { border-color: var(--primary); }
.ai-draft-row { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-top: 7px; }
.ai-file-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 12px;
  color: var(--primary-dark);
  background: var(--primary-soft);
  border-radius: 999px;
  padding: 5px 10px;
  cursor: pointer;
  font-weight: 600;
}
.ai-file-btn input { display: none; }
.ai-file-name { font-size: 11.5px; color: var(--text-3); }
.ai-file-name button { color: var(--red); font-size: 11.5px; margin-left: 3px; }
.ai-draft-result { margin-top: 8px; font-size: 12.5px; color: var(--text-2); line-height: 1.5; }
.ai-draft-meta { font-size: 11.5px; color: var(--text-3); margin-top: 2px; }
.ai-draft-meta.warn { color: var(--amber); }
.ai-draft-disclaimer { font-size: 11px; color: var(--text-3); margin-top: 3px; }

.ai-score-row { display: flex; align-items: center; gap: 12px; background: var(--bg); border-radius: 12px; padding: 10px 12px; margin-bottom: 8px; }
.ai-score { display: flex; align-items: baseline; gap: 4px; }
.ai-score b { font-size: 30px; line-height: 1; color: var(--primary); font-variant-numeric: tabular-nums; }
.ai-score span { font-size: 11.5px; color: var(--text-3); }
.ai-rec { font-size: 13px; font-weight: 700; color: var(--text); }
.ai-kv { display: flex; flex-wrap: wrap; gap: 5px 6px; margin: 7px 0; }
.ai-kv span { font-size: 11.5px; color: var(--text-2); background: var(--bg); border-radius: 999px; padding: 3px 9px; }
.ai-factor { display: flex; flex-wrap: wrap; gap: 3px 8px; padding: 6px 0; border-bottom: 1px solid var(--line); font-size: 12px; }
.ai-factor:last-child { border-bottom: none; }
.ai-factor b { color: var(--text); }
.ai-factor span { color: var(--text-2); }
.ai-factor em { flex-basis: 100%; font-style: normal; color: var(--text-3); font-size: 11px; }
.ai-forecast-days { display: flex; flex-wrap: wrap; gap: 6px; }
.ai-forecast-days span { font-size: 11.5px; background: var(--bg); border-radius: 999px; padding: 3px 9px; color: var(--text-2); }
.ai-source-chip { display: inline-block; font-size: 11.5px; font-weight: 600; color: var(--primary-dark); background: var(--primary-soft); border-radius: 999px; padding: 3px 10px; margin-bottom: 6px; }
.trip-item { display: flex; gap: 9px; padding: 7px 0; border-bottom: 1px solid var(--line); font-size: 12.5px; }
.trip-item:last-child { border-bottom: none; }
.trip-time { flex: none; width: 96px; color: var(--primary-dark); font-size: 11.5px; font-weight: 600; line-height: 1.5; }
.trip-item b { display: block; color: var(--text); font-size: 12.5px; }
.trip-item p { color: var(--text-2); line-height: 1.5; margin-top: 1px; }
.ai-tips { padding-left: 18px; color: var(--text-2); font-size: 12.5px; line-height: 1.65; }

.pref-status { display: flex; justify-content: space-between; font-size: 12px; color: var(--text-3); margin: 4px 0 8px; }
.pref-list { border: 1px solid var(--line); border-radius: 12px; padding: 2px 10px; margin-bottom: 10px; }
.pref-row { display: flex; align-items: center; gap: 8px; padding: 8px 0; border-bottom: 1px solid var(--line); font-size: 12.5px; }
.pref-row:last-child { border-bottom: none; }
.pref-key { flex: none; width: 68px; color: var(--text-3); font-size: 11.5px; }
.pref-row b { flex: 1; color: var(--text); }
.pref-src { font-size: 11px; color: var(--text-3); }
.pref-src.manual { color: var(--primary-dark); }
.bind-code-box { margin-top: 8px; background: var(--bg); border-radius: 12px; padding: 10px 12px; text-align: center; }
.bind-code { font-size: 26px; font-weight: 800; letter-spacing: 5px; color: var(--primary); font-variant-numeric: tabular-nums; }
.bind-code-box p { font-size: 12px; color: var(--text-2); margin-top: 4px; line-height: 1.5; }

.share-head { display: flex; flex-direction: column; gap: 3px; background: var(--bg); border-radius: 12px; padding: 9px 11px; margin-bottom: 6px; font-size: 13px; }
.share-role { font-size: 11px; font-weight: 600; color: var(--primary-dark); background: var(--primary-soft); border-radius: 999px; padding: 1px 7px; margin-left: 6px; }
.share-code { font-size: 12px; color: var(--text-2); }
.share-code b { letter-spacing: 1px; color: var(--primary); font-size: 14px; }
.share-list-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 8px 0; border-bottom: 1px solid var(--line); font-size: 12.5px; }
.share-list-row:last-child { border-bottom: none; }
.share-list-row div { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.share-list-row span { font-size: 11.5px; color: var(--text-3); }
.share-member { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; padding: 7px 0; border-bottom: 1px solid var(--line); font-size: 12.5px; }
.share-member:last-child { border-bottom: none; }
.share-member span { font-size: 11px; color: var(--primary-dark); background: var(--primary-soft); border-radius: 999px; padding: 1px 7px; }
.share-member em { flex-basis: 100%; font-style: normal; font-size: 11.5px; color: var(--text-3); }
.share-card { padding: 8px 0; border-bottom: 1px solid var(--line); font-size: 12.5px; }
.share-card:last-child { border-bottom: none; }
.share-card > div:first-child { display: flex; flex-direction: column; gap: 2px; }
.share-card > div:first-child span { font-size: 11.5px; color: var(--text-3); }
.share-votes { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-top: 6px; font-size: 11.5px; color: var(--text-2); }
.share-votes .btn.active { border-color: var(--primary); color: var(--primary); background: var(--primary-soft); }

/* ---------- AI 模拟下单核价智能体 ---------- */
.fp-loading {
  display: flex;
  align-items: center;
  gap: 12px;
  background: var(--primary-soft);
  border-radius: 12px;
  padding: 14px 12px;
  margin: 4px 0 10px;
  color: var(--primary-dark);
}
.fp-loading b { display: block; font-size: 13.5px; }
.fp-loading span { display: block; font-size: 11.5px; color: var(--text-3); margin-top: 2px; }
.fp-spinner {
  flex: none;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  border: 2.5px solid rgba(47, 109, 246, 0.22);
  border-top-color: var(--primary);
  animation: fp-spin 0.8s linear infinite;
}
@keyframes fp-spin { to { transform: rotate(360deg); } }

.fp-hero {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  background: linear-gradient(135deg, #eef4ff 0%, #ffffff 80%);
  border: 1px solid #d6e4ff;
  border-radius: 14px;
  padding: 12px 13px;
  margin-bottom: 10px;
}
.fp-label { font-size: 12px; color: var(--text-3); }
.fp-price {
  font-size: 34px;
  font-weight: 800;
  line-height: 1.15;
  color: var(--primary-dark);
  font-variant-numeric: tabular-nums;
}
.fp-price span { font-size: 18px; margin-right: 2px; }
.fp-total { font-size: 12px; color: var(--text-2); margin-top: 2px; }
.fp-total b { color: var(--text); }
.fp-source {
  flex: none;
  font-size: 11.5px;
  font-weight: 700;
  border-radius: 999px;
  padding: 4px 9px;
  line-height: 1.4;
  white-space: nowrap;
}
.fp-source.verified { color: var(--green); background: var(--green-soft); }
.fp-source.estimated { color: var(--amber); background: var(--amber-soft); }
.fp-block {
  background: var(--bg);
  border-radius: 12px;
  padding: 10px 12px;
  margin-bottom: 10px;
}
.fp-breakdown { display: flex; flex-wrap: wrap; gap: 6px; margin: 4px 0 6px; }
.fp-breakdown span {
  font-size: 12px;
  color: var(--text-2);
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 999px;
  padding: 3px 9px;
}
.fp-breakdown b { color: var(--text); font-variant-numeric: tabular-nums; }
.fp-note {
  font-size: 12px;
  color: var(--text-2);
  background: var(--bg);
  border-radius: 10px;
  padding: 8px 10px;
  margin-bottom: 8px;
  line-height: 1.55;
}
.fp-note.warn { color: var(--amber); background: var(--amber-soft); }
.fp-page-note { font-size: 11.5px; color: var(--text-3); line-height: 1.55; margin-bottom: 8px; }
.fp-step { display: flex; align-items: flex-start; gap: 8px; padding: 6px 0; border-bottom: 1px solid var(--line); }
.fp-step:last-child { border-bottom: none; }
.fp-step-no {
  flex: none;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--primary-soft);
  color: var(--primary-dark);
  font-size: 11px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin-top: 1px;
}
.fp-step-no.blocked { background: var(--amber-soft); color: var(--amber); }
.fp-step-no.error { background: var(--red-soft); color: var(--red); }
.fp-step-body { flex: 1; min-width: 0; }
.fp-step-body b { display: block; font-size: 12px; color: var(--text); }
.fp-step-body span { display: block; font-size: 11.5px; color: var(--text-2); line-height: 1.55; margin-top: 1px; word-break: break-word; }
.fp-evidence {
  font-size: 11px;
  color: var(--text-3);
  line-height: 1.55;
  background: var(--bg);
  border-radius: 9px;
  padding: 7px 9px;
  margin-bottom: 8px;
  word-break: break-word;
}
@media (prefers-reduced-motion: reduce) {
  .fp-spinner { animation: none; }
}
</style>
