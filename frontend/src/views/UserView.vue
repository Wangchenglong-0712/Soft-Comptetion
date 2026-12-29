<script setup>
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'
import { api, ensureUser, getUserCreds, onUserIdentityChange, transcribeVoice } from '../api'
import { connectWS, onWSMessage, onWSStatus } from '../ws'
import StatusBadge from '../components/StatusBadge.vue'
import DecisionCardItem from '../components/DecisionCardItem.vue'
import UserOrderCard from '../components/UserOrderCard.vue'
import UserManualSheet from '../components/UserManualSheet.vue'
import DiagnosticsSheet from '../components/DiagnosticsSheet.vue'
import UserDataSheet from '../components/UserDataSheet.vue'
import AgentChatSheet from '../components/AgentChatSheet.vue'
import StandupPanel from '../components/StandupPanel.vue'
import StrategySheet from '../components/StrategySheet.vue'
import AIHubSheet from '../components/AIHubSheet.vue'
import NewOrderSheet from '../components/NewOrderSheet.vue'
import AlternativesSheet from '../components/AlternativesSheet.vue'
import ForecastSheet from '../components/ForecastSheet.vue'
import TripPlanSheet from '../components/TripPlanSheet.vue'
import TravelIntelSheet from '../components/TravelIntelSheet.vue'
import InsightSheet from '../components/InsightSheet.vue'
import FareProbeSheet from '../components/FareProbeSheet.vue'
import ShareSheet from '../components/ShareSheet.vue'
import {
  CABIN_LABEL,
  TIME_LABEL,
  formatDate,
  proofAnalysisSummary,
} from '../utils/order'
import { useDataCenter } from '../composables/useDataCenter'
import { useUserOrderActions } from '../composables/useUserOrderActions'
import { buildOfflineDraft } from '../utils/offlineDraft'
import {
  clearOfflineSnapshot,
  formatSnapshotAge,
  isNetworkError,
  loadOfflineSnapshot,
  saveOfflineSnapshot,
} from '../utils/offlineSnapshot'
import {
  AIRLINE_OPTIONS,
  CABIN_OPTIONS,
  CITY_OPTIONS,
  FARE_TIER_OPTIONS,
  QUICK_BUDGETS,
  SOURCE_LABEL,
  TIME_OPTIONS,
} from '../utils/options'
import {
  appendTranscript,
  canRecordAudio,
  createVoiceRecognizer,
  createWavRecorder,
  normalizeTranscript,
  resolveVoiceSupport,
  voiceErrorMessage,
  voiceSupportMessage,
} from '../utils/voice'

const wsOk = ref(false)
const orders = ref([])
const cards = ref([])
const toast = ref('')
const notifyPerm = ref('default') // default | granted | denied | unsupported
let offMsg = null
let offStatus = null
let offIdentity = null
let identitySocketKey = ''
let pollTimer = null
let offVisibility = null
let offOnline = null

// 用户端身份：首次打开自动匿名注册（user_id + user_secret 存 localStorage），
// 只看/只操作自己的委托与决策卡；不需要管理员口令，也不需要登录
const userId = ref('')

// 结构化条件选择 + 可选 AI 帮填草稿（所有字段最终由用户确认提交）
const todayIso = ref('')
const voiceSupported = ref(false)
const voiceListening = ref(false)
const voiceTranscribing = ref(false)
const voiceHint = ref('')
let voiceRecognizer = null
let voiceRecorder = null
let localAsrAvailable = false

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
    // AI 分级授权默认：助手代办可逆小事（不放宽交易边界：改单/确认卡/付款仍需本人）
    aiAutonomy: 'assist',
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
const dailyBrief = ref(null)
const dailyBriefBusy = ref(false)
// AI 主理值守：每日站会 / 购买顾问 / 策略师 / AI 值守室（周复盘+可逆小代办+值守日志）
const standup = ref(null)
const standupReplyBusy = ref(false)
const standupReplyResult = ref(null)
const standupError = ref('')
const adviceByCard = ref({})
const adviceRequested = new Set()
const adviceLoading = ref(null)
const strategyOrder = ref(null)
const strategyPlan = ref(null)
const strategyLoading = ref(false)
const strategyError = ref('')
const strategyBusyId = ref('')
const aiHubOpen = ref(false)
const weeklyReview = ref(null)
const aiActionsList = ref([])
const aiLogs = ref([])
const aiHubLoading = ref(false)
const aiHubBusyId = ref('')
const aiHubError = ref('')
// 离线只读缓存：断网/服务不可达时展示上次成功同步的数据（服务恢复后自动刷新）
const offlineMode = ref(false)
const offlineSnapshot = ref(null)
const offlineAgeText = computed(() =>
  offlineSnapshot.value ? formatSnapshotAge(offlineSnapshot.value.ageMs) : ''
)

function persistOfflineSnapshot() {
  if (!userId.value) return
  saveOfflineSnapshot({
    userId: userId.value,
    orders: orders.value,
    cards: cards.value,
    brief: dailyBrief.value,
  })
}

function restoreOfflineSnapshot() {
  const snapshot = loadOfflineSnapshot(userId.value)
  if (!snapshot) return false
  orders.value = snapshot.orders
  cards.value = snapshot.cards
  if (snapshot.brief) dailyBrief.value = snapshot.brief
  offlineMode.value = true
  offlineSnapshot.value = snapshot
  return true
}

async function loadServiceStatus() {
  try {
    serviceStatus.value = await api.serviceStatus()
  } catch {
    serviceStatus.value = null
  }
}

const liveReady = computed(() => {
  const s = serviceStatus.value
  if (!s) return false
  if (typeof s.real_flight_ready === 'boolean') return s.real_flight_ready
  return Boolean(s.real_flight_enabled && s.real_flight_poller_ready)
})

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

// 「我的数据」数据主权中心（composable：导出/删除/恢复码/迁移码/仅本地 AI/Web Push/通知自检/日历订阅）
const {
  dataSheetOpen,
  aiPolicy,
  aiPolicyBusy,
  aiInvocations,
  aiStats,
  aiLedgerBusy,
  loadAiInvocations,
  pushStatus,
  pushBusy,
  notifyStatus,
  notifyTestBusy,
  notifyTestResults,
  calendarStatus,
  calendarUrl,
  calendarBusy,
  waitRecap,
  waitRecapBusy,
  loadWaitRecap,
  dataBusy,
  deleteArmed,
  recoveryCodeInput,
  recoveryBusy,
  recoveryCopied,
  transferCode,
  transferCodeBusy,
  transferClaimInput,
  transferClaimBusy,
  openDataSheet,
  closeDataSheet,
  exportMyData,
  copyRecoveryCode,
  restoreIdentity,
  rotateRecoveryCode,
  generateTransferCode,
  claimTransferIdentity,
  toggleAiPolicy,
  enablePushNotify,
  disablePushNotify,
  testNotifications,
  createCalendarSubscription,
  copyCalendarLink,
  revokeCalendarSubscription,
  deleteMyData,
} = useDataCenter({
  showToast: (...args) => showToast(...args),
  refresh: () => refresh(),
  onIdentityChanged: (nextUserId) => resetIdentityViewState(nextUserId),
})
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
const moreMenuOpen = ref(false)
function openMoreAction(fn) {
  moreMenuOpen.value = false
  fn()
}

// 未命中诊断（真实巡检每轮筛选漏斗：报价数 / 偏好过滤原因 / 预算）
const diagOrder = ref(null)
const diagByOrder = ref({})
const diagLoading = ref(false)
const diagError = ref('')
const activeDiag = computed(() =>
  diagOrder.value ? diagByOrder.value[diagOrder.value.id] || null : null
)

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
const explainByOrder = ref({})
const forecastLoading = ref(false)
const forecastError = ref('')
const activeForecast = computed(() =>
  forecastOrder.value ? forecastByOrder.value[forecastOrder.value.id] || null : null
)
const activeExplain = computed(() =>
  forecastOrder.value ? explainByOrder.value[forecastOrder.value.id] || null : null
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

// 免 Key 公开数据源：实时出行情报
const intelOrder = ref(null)
const intelData = ref(null)
const intelLoading = ref(false)
const intelError = ref('')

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
const shareMediation = ref(null)
const shareMediating = ref(false)

// AI 模拟下单核价智能体（只读打开官方下单页观察费用；登录/验证码不绕过）
const fareProbeOrder = ref(null)
const fareProbeLoading = ref(false)
const fareProbeError = ref('')
const fareProbeResult = ref(null)
// P-03 往返/日期组合 Pareto 备选
const altOrder = ref(null)
const altData = ref(null)
const altLoading = ref(false)
const altError = ref('')

// AI 帮填（创建表单内）
const aiDraftText = ref('')
const aiDraftBusy = ref(false)
const aiDraftError = ref('')
const aiDraftResult = ref(null)
const aiDraftImageBase64 = ref('')
const aiDraftImageType = ref('image/png')
const aiDraftImageName = ref('')
const aiStatus = ref(null)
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
    offlineMode.value = false
    offlineSnapshot.value = null
    persistOfflineSnapshot()
    prefetchReminders(o.orders)
    loadDailyBrief()
    loadPendingAdvice(c.cards)
    if (expandedOrder.value) await loadReceipts(expandedOrder.value)
    if (expandedTrend.value) await loadTrend(expandedTrend.value)
  } catch (e) {
    // 仅网络不可达时回退离线快照；服务端 4xx/5xx 仍保留旧数据等待重试
    if (isNetworkError(e) && restoreOfflineSnapshot()) return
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

async function openDiagnostics(order) {
  diagOrder.value = order
  diagLoading.value = true
  diagError.value = ''
  try {
    const report = await api.orderDiagnostics(order.id)
    diagByOrder.value = { ...diagByOrder.value, [order.id]: report }
  } catch (e) {
    diagError.value = e.message || '未命中诊断加载失败'
  } finally {
    diagLoading.value = false
  }
}

function closeDiagnostics() {
  diagOrder.value = null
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

async function openAlternatives(order) {
  altOrder.value = order
  altData.value = null
  altError.value = ''
  altLoading.value = true
  try {
    const res = await api.orderAlternatives(order.id)
    altData.value = res.alternatives || null
  } catch (e) {
    altError.value = e.message || '加载 Pareto 备选失败'
  } finally {
    altLoading.value = false
  }
}

async function refreshVoiceSupport() {
  if (typeof window === 'undefined') return
  try {
    const res = await api.voiceStatus()
    localAsrAvailable = Boolean(res && res.local_asr && res.local_asr.available)
  } catch {
    localAsrAvailable = false
  }
  const info = resolveVoiceSupport(window, localAsrAvailable)
  voiceSupported.value = info.supported
  voiceHint.value = voiceSupportMessage(info)
}

function startLocalVoiceDraft() {
  const recorder = createWavRecorder({
    win: window,
    maxSeconds: 15,
    onStart: () => {
      voiceListening.value = true
    },
    onError: (reason) => {
      voiceListening.value = false
      voiceRecorder = null
      if (reason !== 'aborted') showToast(voiceErrorMessage(reason))
    },
    onComplete: async (wav) => {
      voiceListening.value = false
      voiceTranscribing.value = true
      try {
        const res = await transcribeVoice(wav, 'zh-CN')
        const text = normalizeTranscript(res && res.text)
        if (text) {
          aiDraftText.value = appendTranscript(aiDraftText.value, text, 500)
          showToast('语音已转文字并回填草稿，请核对后再点 AI 帮填 / 提交')
        } else {
          showToast(voiceErrorMessage('no-speech'))
        }
      } catch (e) {
        showToast(e.message || '语音识别失败，请改用文字或截图输入')
      } finally {
        voiceTranscribing.value = false
        voiceRecorder = null
      }
    },
  })
  voiceRecorder = recorder
  voiceListening.value = true
  if (!recorder.start()) {
    voiceListening.value = false
    voiceRecorder = null
  }
}

function toggleVoiceDraft() {
  if (voiceTranscribing.value) return
  if (voiceRecorder) {
    voiceRecorder.stop()
    return
  }
  if (voiceRecognizer) {
    voiceRecognizer.stop()
    voiceRecognizer = null
    voiceListening.value = false
    return
  }
  if (!voiceSupported.value || typeof window === 'undefined') {
    showToast(voiceHint.value || '当前浏览器不支持语音识别，请使用文字或截图输入')
    return
  }
  if (localAsrAvailable && canRecordAudio(window)) {
    startLocalVoiceDraft()
    return
  }
  const rec = createVoiceRecognizer({
    lang: 'zh-CN',
    onResult: (text) => {
      aiDraftText.value = appendTranscript(aiDraftText.value, text, 500)
      showToast('语音已转文字并回填草稿，请核对后再点 AI 帮填 / 提交')
    },
    onError: (err) => {
      voiceListening.value = false
      showToast(voiceErrorMessage(err))
    },
    onEnd: () => {
      voiceListening.value = false
      if (voiceRecognizer === rec) voiceRecognizer = null
    },
  })
  if (!rec.supported) {
    showToast('当前浏览器不支持语音识别，请使用文字或截图输入')
    return
  }
  voiceRecognizer = rec
  const started = rec.start() === true
  voiceListening.value = started
  if (!started) voiceRecognizer = null
}

function onGlobalKeydown(event) {
  if (event.key !== 'Escape') return
  if (moreMenuOpen.value) {
    moreMenuOpen.value = false
  } else if (manualOpen.value) {
    closeManual()
  } else if (sheetOpen.value) {
    closeSheet()
  } else if (editOrder.value) {
    closeEdit()
  } else if (dataSheetOpen.value) {
    closeDataSheet()
  } else if (agentOpen.value) {
    agentOpen.value = false
  } else if (forecastOrder.value) {
    forecastOrder.value = null
  } else if (tripOrder.value) {
    tripOrder.value = null
  } else if (intelOrder.value) {
    intelOrder.value = null
  } else if (fareProbeOrder.value) {
    closeFareProbe()
  } else if (altOrder.value) {
    altOrder.value = null
  } else if (diagOrder.value) {
    closeDiagnostics()
  } else if (insightOrder.value) {
    closeInsight()
  } else if (reminderOrder.value) {
    closeReminders()
  } else if (shareOpen.value) {
    shareOpen.value = false
  } else if (prefOpen.value) {
    prefOpen.value = false
  } else if (bindOpen.value) {
    bindOpen.value = false
  }
}

function resetIdentityViewState(nextUserId) {
  userId.value = nextUserId
  orders.value = []
  cards.value = []
  dailyBrief.value = null
  standup.value = null
  standupReplyResult.value = null
  adviceByCard.value = {}
  adviceRequested.clear()
  adviceLoading.value = null
  strategyOrder.value = null
  strategyPlan.value = null
  aiHubOpen.value = false
  weeklyReview.value = null
  aiActionsList.value = []
  aiLogs.value = []
  receiptsByOrder.value = {}
  auditByOrder.value = {}
  remindersByOrder.value = {}
  trendsByOrder.value = {}
  expandedOrder.value = null
  expandedTrend.value = null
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

function androidNotifyBridge() {
  try {
    return typeof window !== 'undefined' && window.WingWatchAndroid
      ? window.WingWatchAndroid
      : null
  } catch {
    return null
  }
}

function androidNotifyPermission() {
  const bridge = androidNotifyBridge()
  if (!bridge || typeof bridge.getNotificationPermission !== 'function') return ''
  try {
    return String(bridge.getNotificationPermission() || '')
  } catch {
    return ''
  }
}

function requestAndroidNotifyPermission() {
  const bridge = androidNotifyBridge()
  if (!bridge || typeof bridge.requestNotificationPermission !== 'function') {
    return Promise.resolve('unsupported')
  }
  return new Promise((resolve) => {
    let done = false
    const finish = (perm) => {
      if (done) return
      done = true
      clearTimeout(timer)
      if (window.__wingwatchNativeNotifyPermission === handler) {
        try {
          delete window.__wingwatchNativeNotifyPermission
        } catch {
          window.__wingwatchNativeNotifyPermission = null
        }
      }
      resolve(String(perm || 'denied'))
    }
    const handler = (perm) => finish(perm)
    const timer = setTimeout(() => {
      let current = 'denied'
      try {
        current = String(bridge.getNotificationPermission() || 'denied')
      } catch {
        /* ignore */
      }
      finish(current)
    }, 15000)
    window.__wingwatchNativeNotifyPermission = handler
    try {
      bridge.requestNotificationPermission()
    } catch {
      finish('denied')
    }
  })
}

function detectNotifyPerm() {
  const nativePerm = androidNotifyPermission()
  if (nativePerm) return nativePerm
  if (typeof window === 'undefined' || !('Notification' in window)) return 'unsupported'
  return window.Notification.permission || 'default'
}

async function enableNotify() {
  const bridge = androidNotifyBridge()
  if (bridge && typeof bridge.requestNotificationPermission === 'function') {
    try {
      const perm = await requestAndroidNotifyPermission()
      notifyPerm.value = perm
      showToast(
        perm === 'granted' ? '已开启系统通知，蹲到票会弹通知' : '未授权系统通知，仍会在页面内提醒你'
      )
    } catch {
      notifyPerm.value = 'denied'
      showToast('未授权系统通知，仍会在页面内提醒你')
    }
    return
  }
  if (notifyPerm.value === 'unsupported' || !('Notification' in window)) {
    showToast('当前访问方式不支持系统通知（服务器部署请通过 HTTPS 域名访问），页面打开时仍会提醒你')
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
  if (notifyPerm.value !== 'default') return
  const bridge = androidNotifyBridge()
  if (bridge && typeof bridge.requestNotificationPermission === 'function') {
    requestAndroidNotifyPermission().then((perm) => {
      notifyPerm.value = perm
    })
    return
  }
  if (!('Notification' in window)) return
  try {
    window.Notification.requestPermission().then((perm) => (notifyPerm.value = perm))
  } catch {
    /* 忽略：仍可用页面内提醒 */
  }
}

function notify(title, body) {
  const bridge = androidNotifyBridge()
  if (bridge && typeof bridge.notify === 'function') {
    try {
      bridge.notify(String(title || '望航'), String(body || ''))
      return
    } catch {
      /* 原生通知失败时回退浏览器通知/页面内提醒 */
    }
  }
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
  // live_only：真实模式标记——只接受真实飞猪数据源事件，绝不落到模拟订单
  const conditions = { live_only: 'true' }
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
    ai_autonomy: f.aiAutonomy === 'advise' ? 'advise' : 'assist',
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
    const activated = await api.activateOrder(order.id)
    sheetOpen.value = false
    showToast(activated && activated.refresh ? '好，开始帮你盯了，首次查价进行中…' : '好，开始帮你盯了')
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

function isAndroidShell() {
  try {
    return /WingWatchAndroid\//.test((navigator && navigator.userAgent) || '')
  } catch {
    return false
  }
}

// 点击确认时同步预开新窗口（保留用户手势，避免 await 后弹窗被浏览器拦截）
function prepareJumpWindow() {
  // Android WebView 壳不支持弹窗，直接由 jumpToPlatform 当前页跳转，再由原生层交给系统浏览器
  if (isAndroidShell()) return null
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

/* ---------- AI 主动守候简报 ---------- */

async function loadStandup({ generate = false } = {}) {
  try {
    const res = await api.aiStandup(generate)
    standup.value = res || null
    dailyBrief.value = (res && res.brief) || null
    standupError.value = ''
  } catch {
    /* 站会为增强能力：失败保留旧值，不阻塞主流程 */
  }
}

async function loadDailyBrief() {
  // AI 主入口：每天首次打开自动生成/刷新当日站会简报（后端仅在缺失或非今日时触发生成）
  await loadStandup({ generate: true })
  if (!offlineMode.value) persistOfflineSnapshot()
}

async function generateDailyBrief() {
  if (dailyBriefBusy.value) return
  dailyBriefBusy.value = true
  try {
    const res = await api.generateDailyBrief()
    dailyBrief.value = (res && res.brief) || null
    await loadStandup({ generate: false })
    if (res && res.brief) showToast('已生成今日守候简报')
    else showToast((res && res.message) || '当前没有进行中的委托')
  } catch (e) {
    showToast(e.message || '生成守候简报失败')
  } finally {
    dailyBriefBusy.value = false
  }
}

async function loadPendingAdvice(list) {
  const pending = (list || cards.value || []).filter((c) => c.status === 'pending')
  for (const c of pending) {
    const key = String(c.id)
    if (adviceRequested.has(key)) continue
    adviceRequested.add(key)
    adviceLoading.value = c.id
    try {
      const res = await api.orderPurchaseAdvice(c.order_id, c.id)
      if (res && res.advice) {
        adviceByCard.value = { ...adviceByCard.value, [key]: res.advice }
      }
    } catch {
      adviceRequested.delete(key)
    } finally {
      if (adviceLoading.value === c.id) adviceLoading.value = null
    }
  }
}

async function submitStandupReply(text) {
  const clean = String(text || '').trim()
  if (!clean || standupReplyBusy.value) return
  standupReplyBusy.value = true
  standupError.value = ''
  try {
    const res = await api.standupReply(clean)
    standupReplyResult.value = res.result || null
    await loadStandup({ generate: false })
  } catch (e) {
    standupError.value = e.message || '站会回复失败'
  } finally {
    standupReplyBusy.value = false
  }
}

async function confirmAgentProposal({ sessionId, proposalId }) {
  try {
    const res = await api.agentConfirmProposal(sessionId, proposalId)
    showToast(res.summary || '已确认执行')
    await loadStandup({ generate: false })
    await refresh()
  } catch (e) {
    showToast(e.message || '确认方案失败')
  }
}

async function rejectAgentProposal({ sessionId, proposalId }) {
  try {
    const res = await api.agentRejectProposal(sessionId, proposalId)
    showToast(res.summary || '已忽略该方案')
    await loadStandup({ generate: false })
  } catch (e) {
    showToast(e.message || '忽略方案失败')
  }
}

async function acceptStrategyProposalFlow(orderId, proposalId) {
  createError.value = ''
  try {
    const res = await api.acceptStrategyProposal(orderId, proposalId)
    showToast(`已按建议改单（${Object.keys(res.changes || {}).length} 项变更）`)
    await loadStandup({ generate: false })
    if (strategyOrder.value && strategyOrder.value.id === orderId) await loadStrategyPlan()
    await refresh()
  } catch (e) {
    showToast(e.message || '采纳策略建议失败')
  }
}

async function rejectStrategyProposalFlow(orderId, proposalId) {
  try {
    await api.rejectStrategyProposal(orderId, proposalId)
    showToast('已忽略该策略建议，委托条件未改动')
    await loadStandup({ generate: false })
    if (strategyOrder.value && strategyOrder.value.id === orderId) await loadStrategyPlan()
  } catch (e) {
    showToast(e.message || '忽略策略建议失败')
  }
}

function acceptStrategyFromStandup(proposal) {
  if (!proposal) return
  acceptStrategyProposalFlow(proposal.order_id, proposal.id)
}

function rejectStrategyFromStandup(proposal) {
  if (!proposal) return
  rejectStrategyProposalFlow(proposal.order_id, proposal.id)
}

async function loadStrategyPlan() {
  if (!strategyOrder.value) return
  strategyLoading.value = true
  strategyError.value = ''
  try {
    const res = await api.orderStrategyPlan(strategyOrder.value.id)
    strategyPlan.value = res.plan || null
  } catch (e) {
    strategyError.value = e.message || 'AI 策略加载失败'
  } finally {
    strategyLoading.value = false
  }
}

async function openStrategy(order) {
  strategyOrder.value = order
  strategyPlan.value = null
  strategyError.value = ''
  await loadStrategyPlan()
}

async function applyStrategyOption(option) {
  const order = strategyOrder.value
  if (!order || !option || strategyBusyId.value) return
  if (typeof window !== 'undefined' && !window.confirm(`确定采纳「${option.title}」并更新委托条件吗？`)) return
  strategyBusyId.value = `option:${option.id}`
  try {
    const res = await api.applyStrategyOption(order.id, option.id)
    showToast(`已按策略放宽改单（${Object.keys(res.changes || {}).length} 项变更）`)
    await loadStrategyPlan()
    await loadStandup({ generate: false })
    await refresh()
  } catch (e) {
    strategyError.value = e.message || '应用策略放宽失败'
  } finally {
    strategyBusyId.value = ''
  }
}

async function acceptProposalFromSheet(proposal) {
  if (!proposal || !strategyOrder.value) return
  strategyBusyId.value = `proposal:${proposal.id}`
  try {
    await acceptStrategyProposalFlow(strategyOrder.value.id, proposal.id)
  } finally {
    strategyBusyId.value = ''
  }
}

async function rejectProposalFromSheet(proposal) {
  if (!proposal || !strategyOrder.value) return
  strategyBusyId.value = `proposal:${proposal.id}`
  try {
    await rejectStrategyProposalFlow(strategyOrder.value.id, proposal.id)
  } finally {
    strategyBusyId.value = ''
  }
}

async function toggleAutonomy(order) {
  if (!order) return
  const next = order.ai_autonomy === 'assist' ? 'advise' : 'assist'
  if (typeof window !== 'undefined') {
    const tip = next === 'assist'
      ? '开启「助手代办」后，AI 可自动生成值守计划、整理比价摘要、写搭子消息草稿、付款后补充清单项（均可撤销）；改单和付款仍需你确认。确定开启吗？'
      : '关闭后 AI 只提醒与建议，不再自动做可逆小事。确定关闭吗？'
    if (!window.confirm(tip)) return
  }
  try {
    await api.updateOrderAutonomy(order.id, next)
    showToast(next === 'assist' ? '已开启 AI 助手代办（可逆小事，可撤销）' : '已关闭 AI 助手代办，仅提醒与建议')
    await refresh()
  } catch (e) {
    showToast(e.message || '调整 AI 授权失败')
  }
}

async function loadAIHub() {
  aiHubLoading.value = true
  aiHubError.value = ''
  try {
    const [weekly, actionsRes, logsRes] = await Promise.all([
      api.weeklyRecap(),
      api.aiActions({ limit: 30 }),
      api.watchLogs({ limit: 40 }),
    ])
    weeklyReview.value = weekly || null
    aiActionsList.value = (actionsRes && actionsRes.actions) || []
    aiLogs.value = (logsRes && logsRes.logs) || []
  } catch (e) {
    aiHubError.value = e.message || 'AI 值守室加载失败'
  } finally {
    aiHubLoading.value = false
  }
}

async function openAIHub() {
  aiHubOpen.value = true
  await loadAIHub()
}

async function acceptObservation(obs) {
  if (!obs || aiHubBusyId.value) return
  aiHubBusyId.value = `obs:${obs.id}`
  try {
    await api.acceptPreferenceObservation(obs.id)
    showToast('已采纳为默认偏好（可在 AI 记忆中修改或清空）')
    await loadAIHub()
  } catch (e) {
    showToast(e.message || '采纳偏好失败')
  } finally {
    aiHubBusyId.value = ''
  }
}

async function dismissObservation(obs) {
  if (!obs || aiHubBusyId.value) return
  aiHubBusyId.value = `obs:${obs.id}`
  try {
    await api.dismissPreferenceObservation(obs.id)
    showToast('已忽略这条偏好线索')
    await loadAIHub()
  } catch (e) {
    showToast(e.message || '忽略偏好失败')
  } finally {
    aiHubBusyId.value = ''
  }
}

async function undoAiAction(action) {
  if (!action || aiHubBusyId.value) return
  aiHubBusyId.value = `action:${action.id}`
  try {
    const res = await api.undoAiAction(action.id)
    const removed = res && res.removed_items ? `，并移除 ${res.removed_items} 条清单项` : ''
    showToast(`已撤销「${action.title}」${removed}`)
    await loadAIHub()
    await loadStandup({ generate: false })
    await refresh()
  } catch (e) {
    showToast(e.message || '撤销失败')
  } finally {
    aiHubBusyId.value = ''
  }
}

function copyDraft(text) {
  try {
    if (navigator && navigator.clipboard) {
      navigator.clipboard.writeText(String(text || ''))
      showToast('已复制搭子消息草稿（AI 不会自动发送）')
    } else {
      showToast('当前环境不支持自动复制，请手动选择文本复制')
    }
  } catch {
    showToast('复制失败，请手动选择文本复制')
  }
}

/* ---------- payment / order actions (see composables/useUserOrderActions.js) ---------- */

function onProofImageChange(order, event) {
  return orderActions.onProofImageChange(order, event)
}

function confirmPay(order) {
  return orderActions.confirmPay(order)
}

function abandonPay(order) {
  return orderActions.abandonPay(order)
}

function refreshRealPrice(order) {
  return orderActions.refreshRealPrice(order)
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

const orderActions = useUserOrderActions({
  showToast: (...args) => showToast(...args),
  refresh: () => refresh(),
  readImageFile: (...args) => readImageFile(...args),
})
const {
  refreshingOrder,
  payOrderNos,
  payAmounts,
  proofAnalysis,
  proofAnalyzing,
} = orderActions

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
    // 服务端/网络不可用时使用端侧离线规则草稿兜底（零网络，只回填表单，不自动提交）
    const offline = text ? buildOfflineDraft(text) : null
    if (offline && offline.draft && offline.draft.spec && offline.draft.spec.conditions.route) {
      aiDraftResult.value = offline.draft
      applyDraftSpecToForm(offline.draft.spec)
      aiDraftError.value = ''
      showToast('服务暂不可用，已用端侧离线草稿回填，请核对后提交')
    } else {
      aiDraftError.value = e.message || 'AI 草稿生成失败'
    }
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
    const [{ forecast }, explainRes] = await Promise.all([
      api.orderForecast(order.id),
      api.orderExplain(order.id).catch(() => null),
    ])
    forecastByOrder.value = { ...forecastByOrder.value, [order.id]: forecast }
    explainByOrder.value = {
      ...explainByOrder.value,
      [order.id]: (explainRes && explainRes.explain) || null,
    }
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

/* ---------- 免 Key 公开数据源：实时出行情报 ---------- */

async function openIntel(order) {
  intelOrder.value = order
  intelData.value = null
  intelError.value = ''
  intelLoading.value = true
  try {
    const { intel } = await api.getOrderIntel(order.id)
    intelData.value = intel
  } catch (e) {
    intelError.value = e.message || '实时情报获取失败'
  } finally {
    intelLoading.value = false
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
  shareMediation.value = null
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
  shareMediation.value = null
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
  shareMediation.value = null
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

async function mediateShareFlow() {
  if (!shareData.value || shareMediating.value) return
  shareMediating.value = true
  shareError.value = ''
  try {
    const res = await api.mediateShare(shareData.value.code)
    shareMediation.value = (res && res.mediation) || null
    if (shareMediation.value) showToast('AI 搭子协调建议已生成')
  } catch (e) {
    shareError.value = e.message || 'AI 协调分析失败'
  } finally {
    shareMediating.value = false
  }
}

async function applyShareConsensus() {
  if (!shareData.value) return
  if (!window.confirm('确定按当前成员共识更新你的委托条件吗？')) return
  try {
    const res = await api.applyShare(shareData.value.order_id)
    shareData.value = res.share
    shareMediation.value = null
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

function applyIdentity(creds, { announce = false } = {}) {
  if (!creds || !creds.userId) return
  const changed = Boolean(userId.value && userId.value !== creds.userId)
  if (changed) {
    // 切换身份时清除旧身份离线快照，避免共享设备泄露上一身份数据
    clearOfflineSnapshot()
    offlineMode.value = false
    offlineSnapshot.value = null
    resetIdentityViewState(creds.userId)
  }
  userId.value = creds.userId
  const socketKey = `${creds.userId}:${creds.userSecret || ''}`
  if (identitySocketKey !== socketKey) {
    identitySocketKey = socketKey
    connectWS({ userId: creds.userId, userSecret: creds.userSecret })
  }
  if (announce && changed) {
    showToast('会话已更新，已为你同步最新身份与数据')
    refresh()
  }
}

async function focusDeepLink(params) {
  const cardId = Number(params.get('card') || 0)
  const orderId = Number(params.get('order') || 0)
  if (!cardId && !orderId) return
  const findTarget = () => {
    if (cardId) {
      const el = document.querySelector(`[data-card-id="${cardId}"]`)
      if (el) return el
    }
    if (orderId) return document.querySelector(`[data-order-id="${orderId}"]`)
    return null
  }
  let target = findTarget()
  // 历史卡片可能默认折叠：展开历史列表后再找一次
  if (!target && cardId) {
    showAllHistory.value = true
    await nextTick()
    target = findTarget()
  }
  // 订单卡片可展开回执定位
  if (!target && orderId) {
    if (orders.value.some((o) => o.id === orderId)) {
      expandedOrder.value = orderId
      loadReceipts(orderId)
      await nextTick()
      target = findTarget()
    }
  }
  if (target) {
    target.scrollIntoView({ behavior: 'smooth', block: 'center' })
    target.classList.add('deep-link-focus')
    setTimeout(() => target.classList.remove('deep-link-focus'), 2600)
  } else {
    showToast('通知对应的委托或决策卡已处理或不存在')
  }
}

onMounted(async () => {
  document.addEventListener('keydown', onGlobalKeydown)
  refreshVoiceSupport()
  loadServiceStatus()
  notifyPerm.value = detectNotifyPerm()
  offIdentity = onUserIdentityChange((creds) => applyIdentity(creds, { announce: true }))
  try {
    const creds = await ensureUser()
    applyIdentity(creds)
  } catch (e) {
    showToast(e.message || '初始化身份失败，请刷新重试')
    return
  }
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
    if (msg.type === 'daily_brief') {
      dailyBrief.value = msg.brief || dailyBrief.value
      const headline = (msg.brief && msg.brief.headline) || '今日守候简报已生成'
      notify('望航 · 今日守候简报', headline)
      showToast(headline)
      loadStandup({ generate: false })
    }
    if (msg.type === 'watch_log') {
      loadStandup({ generate: false })
      if (aiHubOpen.value) loadAIHub()
    }
    if (msg.type === 'ai_watch') {
      const payload = msg.payload || {}
      notify(payload.title || '望航 · AI 值守提醒', payload.body || '')
      showToast(payload.body || payload.title || 'AI 值守提醒')
      loadStandup({ generate: false })
    }
    if (msg.type === 'strategy_proposal') {
      const proposal = msg.proposal || {}
      showToast(proposal.title ? `AI 策略建议：${proposal.title}` : 'AI 给你一条策略调整建议，可点「AI 策略师」查看')
      loadStandup({ generate: false })
      if (strategyOrder.value && proposal.order_id === strategyOrder.value.id) loadStrategyPlan()
    }
    if (msg.type === 'ai_action') {
      const action = msg.action || {}
      showToast(action.title || 'AI 已自动完成一项可逆小代办')
      loadStandup({ generate: false })
      if (aiHubOpen.value) loadAIHub()
      refresh()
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
  offOnline = () => {
    if (offlineMode.value) refresh()
  }
  window.addEventListener('online', offOnline)

  await refresh()

  // P1-7：PWA 分享目标 / 搭子邀请码 / 系统通知深链（处理完清理 query，避免刷新重复触发）
  const params = new URLSearchParams(window.location.search)
  if (params.get('share') === '1') {
    await handleSharedPayload()
    window.history.replaceState({}, '', window.location.pathname)
  } else if (params.get('order') || params.get('card')) {
    await focusDeepLink(params)
    window.history.replaceState({}, '', window.location.pathname)
  } else if (params.get('join')) {
    shareJoinCode.value = params.get('join').toUpperCase()
    shareOrder.value = null
    shareData.value = null
    shareError.value = ''
    shareOpen.value = true
    window.history.replaceState({}, '', window.location.pathname)
  } else if (params.get('action') === 'new') {
    openSheet()
    window.history.replaceState({}, '', window.location.pathname)
  }
})

onUnmounted(() => {
  document.removeEventListener('keydown', onGlobalKeydown)
  voiceRecorder?.cancel()
  voiceRecorder = null
  voiceRecognizer?.stop()
  voiceRecognizer = null
  offMsg?.()
  offStatus?.()
  offIdentity?.()
  if (pollTimer) clearInterval(pollTimer)
  if (offVisibility) document.removeEventListener('visibilitychange', offVisibility)
  if (offOnline) window.removeEventListener('online', offOnline)
})
</script>

<template>
  <div class="m-page">
    <header class="m-head">
      <div class="m-brand">
        <img class="logo" src="/icon.svg" alt="" width="40" height="40" />
        <div class="m-brand-text">
          <h1>望航 <span class="role-tag">用户端</span></h1>
          <p>真实机票盯守 · 你选条件，剩下的交给我</p>
        </div>
      </div>
      <div class="m-head-right">
        <button
          class="data-link ai-entry"
          :class="{ 'has-hint': !agentEntrySeen }"
          data-testid="open-agent-sheet"
          @click="openAgent"
        ><span class="ai-spark" aria-hidden="true">✨</span> AI 助手<span class="entry-dot" aria-hidden="true"></span></button>
        <button class="data-link" data-testid="open-data-sheet" @click="openDataSheet">我的</button>
        <div class="more-menu-wrap">
          <button
            class="data-link"
            data-testid="open-more-menu"
            :aria-expanded="moreMenuOpen"
            @click="moreMenuOpen = !moreMenuOpen"
          >更多</button>
          <div v-if="moreMenuOpen" class="more-menu" role="menu">
            <button role="menuitem" @click="openMoreAction(openAIHub)">AI 值守室</button>
            <button role="menuitem" @click="openMoreAction(openManual)">使用手册</button>
            <button role="menuitem" @click="openMoreAction(openPrefs)">AI 记忆</button>
            <button role="menuitem" @click="openMoreAction(openBindings)">跨端</button>
            <button role="menuitem" @click="openMoreAction(openShareHub)">搭子</button>
          </div>
        </div>
        <span class="conn"><i class="dot" :class="{ on: wsOk }" />{{ wsOk ? '在线' : '连接中' }}</span>
      </div>
    </header>

    <div v-if="offlineMode" class="offline-bar" role="status" data-testid="offline-bar">
      <span>当前离线 · 正在显示 {{ offlineAgeText }}同步的只读缓存；联网后会自动刷新</span>
      <button class="notify-btn" @click="refresh">重试</button>
    </div>

    <div v-if="notifyPerm !== 'granted'" class="notify-bar" :class="notifyPerm">
      <span v-if="notifyPerm === 'default'">开启系统通知，蹲到票第一时间弹给你</span>
      <span v-else-if="notifyPerm === 'denied'">系统通知未授权：页面打开时仍会提醒你</span>
      <span v-else>当前访问方式不支持系统通知（服务器部署请通过 HTTPS 域名访问）：页面打开时仍会提醒</span>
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

    <StandupPanel
      :standup="standup"
      :loading="dailyBriefBusy"
      :reply-busy="standupReplyBusy"
      :reply-result="standupReplyResult"
      :error="standupError"
      :busy-id="aiHubBusyId"
      @generate-brief="generateDailyBrief"
      @reply="submitStandupReply"
      @confirm-proposal="confirmAgentProposal"
      @reject-proposal="rejectAgentProposal"
      @accept-strategy="acceptStrategyFromStandup"
      @reject-strategy="rejectStrategyFromStandup"
      @undo-action="undoAiAction"
    />

    <section v-if="pendingCards.length" class="m-section">
      <DecisionCardItem
        v-for="c in pendingCards"
        :key="c.id"
        :card="c"
        :advice="adviceByCard[String(c.id)] || null"
        :advice-loading="adviceLoading === c.id"
        @confirm="onConfirm"
        @reject="onReject"
      />
    </section>

    <section v-if="payOrders.length" class="m-section">
      <div v-for="po in payOrders" :key="po.id" class="pay-card" :data-order-id="po.id">
        <div class="pay-top">
          <span class="pay-pill">已帮你锁价</span>
          <span class="pay-amt">¥{{ po.payment.total }}<span class="pay-unit">（{{ po.payment.quantity }} 张）</span></span>
        </div>
        <p class="pay-tip">{{ po.target }} · 请到飞猪官方页面完成下单并付款（在官方页面提交订单后平台通常会短暂保留座位/价格，以页面为准；AI 不会替你付钱）<template v-if="po.payment.leg"> · {{ paymentLegLabel(po) }}</template><template v-if="po.payment.deadline_local"> · 请在 {{ po.payment.deadline_local }} 前完成付款，超时自动释放回蹲守</template></p>
        <p v-if="po.payment.monitor_state && po.payment.monitor_state.notice" class="pay-tip" style="color:#b45309"><b>价格/余票提示：</b>{{ po.payment.monitor_state.notice }}</p>
        <a class="btn green block" :href="po.payment.url" target="_blank" rel="noopener">去飞猪官方付款 →</a>
        <label class="pay-proof-ai">
          <input
            type="file"
            accept="image/png,image/jpeg,image/webp,image/gif"
            :disabled="proofAnalyzing === po.id"
            @change="onProofImageChange(po, $event)"
          />
          {{ proofAnalyzing === po.id ? 'AI 正在核验付款截图…' : '📷 上传付款截图，AI 帮你核对并回填（可选）' }}
        </label>
        <p v-if="proofAnalysis[po.id]" class="pay-proof-result" :class="{ ok: proofAnalysis[po.id].verified }">
          {{ proofAnalysisSummary(proofAnalysis[po.id]) }}
        </p>
        <input
          v-model.trim="payOrderNos[po.id]"
          class="pay-order-input"
          type="text"
          maxlength="64"
          placeholder="付款后回填飞猪订单号（可选，6–32 位字母/数字/短横线，写入可核验支付回执）"
        />
        <input
          v-model.trim="payAmounts[po.id]"
          class="pay-order-input"
          type="number"
          inputmode="numeric"
          min="1"
          :placeholder="`回填实付金额（可选；与锁定价 ¥${po.payment.total} 不同时会记录差额）`"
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
        @diagnostics="openDiagnostics"
        @forecast="openForecast"
        @trip-plan="openTripPlan"
        @intel="openIntel"
        @fare-probe="openFareProbe"
        @alternatives="openAlternatives"
        @strategy="openStrategy"
        @toggle-autonomy="toggleAutonomy"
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
        @intel="openIntel"
        @fare-probe="openFareProbe"
        @alternatives="openAlternatives"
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
      <button class="btn primary block" @click="openSheet">＋ 选条件，盯真实机票</button>
    </div>

    <NewOrderSheet
      v-if="sheetOpen"
      v-model:ai-draft-text="aiDraftText"
      :form="createForm"
      :service-status="serviceStatus"
      :live-ready="liveReady"
      :today-iso="todayIso"
      :submitting="submitting"
      :create-error="createError"
      :create-summary="createSummary"
      :create-passenger-mix="createPassengerMix"
      :ai-draft-busy="aiDraftBusy"
      :ai-draft-error="aiDraftError"
      :ai-draft-result="aiDraftResult"
      :ai-draft-image-name="aiDraftImageName"
      :voice-supported="voiceSupported"
      :voice-listening="voiceListening"
      :voice-transcribing="voiceTranscribing"
      :voice-hint="voiceHint"
      :close-sheet="closeSheet"
      :submit-order="submitOrder"
      :swap-route="swapRoute"
      :on-ai-draft-image-change="onAiDraftImageChange"
      :clear-ai-draft-image="clearAiDraftImage"
      :run-ai-draft="runAiDraft"
      :apply-preference-defaults-to-form="applyPreferenceDefaultsToForm"
      :add-create-leg="addCreateLeg"
      :remove-create-leg="removeCreateLeg"
      :set-quick-budget="setQuickBudget"
      :toggle-voice-draft="toggleVoiceDraft"
    />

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
            <span>允许站外提醒（飞书私聊 / 群通知）</span>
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
      <div class="sheet reminder-sheet" role="dialog" aria-modal="true" aria-label="出行提醒助手">
        <div class="sheet-head">
          <h2>🧳 出行提醒助手</h2>
          <button class="x" aria-label="关闭出行提醒" @click="closeReminders">✕</button>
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

    <DiagnosticsSheet
      v-if="diagOrder"
      :order="diagOrder"
      :report="activeDiag"
      :loading="diagLoading"
      :error="diagError"
      @close="closeDiagnostics"
    />

    <InsightSheet
      v-if="insightOrder"
      :order="insightOrder"
      :loading="insightLoading"
      :error="insightError"
      :report="activeInsight"
      :adopting="insightAdopting"
      @close="closeInsight"
      @adopt="adoptInsight"
    />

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
        :ai-invocations="aiInvocations"
        :ai-stats="aiStats"
        :ai-ledger-busy="aiLedgerBusy"
        :push-status="pushStatus"
        :push-busy="pushBusy"
        :notify-status="notifyStatus"
        :notify-test-busy="notifyTestBusy"
        :notify-test-results="notifyTestResults"
        :calendar-status="calendarStatus"
        :calendar-url="calendarUrl"
        :calendar-busy="calendarBusy"
        :wait-recap="waitRecap"
        :wait-recap-busy="waitRecapBusy"
        @close="closeDataSheet"
        @export="exportMyData"
        @copy-recovery="copyRecoveryCode"
        @restore-recovery="restoreIdentity"
        @rotate-recovery="rotateRecoveryCode"
        @generate-transfer="generateTransferCode"
        @claim-transfer="claimTransferIdentity"
        @toggle-ai-policy="toggleAiPolicy"
        @refresh-ai-ledger="loadAiInvocations"
        @enable-push="enablePushNotify"
        @disable-push="disablePushNotify"
        @test-notifications="testNotifications"
        @create-calendar="createCalendarSubscription"
        @copy-calendar="copyCalendarLink"
        @revoke-calendar="revokeCalendarSubscription"
        @refresh-wait-recap="loadWaitRecap"
        @delete="deleteMyData"
      />
    </Transition>

    <ForecastSheet
      v-if="forecastOrder"
      :order="forecastOrder"
      :loading="forecastLoading"
      :error="forecastError"
      :forecast="activeForecast"
      :explain="activeExplain"
      @close="forecastOrder = null"
    />

    <TripPlanSheet
      v-if="tripOrder"
      v-model:notes="tripNotes"
      :order="tripOrder"
      :plan="tripPlan"
      :loading="tripLoading"
      :error="tripError"
      :image-name="tripImageName"
      @close="tripOrder = null"
      @image-change="onTripImageChange"
      @generate="generateTripPlan"
    />

    <TravelIntelSheet
      v-if="intelOrder"
      :order="intelOrder"
      :intel="intelData"
      :loading="intelLoading"
      :error="intelError"
      @close="intelOrder = null"
    />

    <!-- P1-6 AI 记忆弹层 -->
    <Transition name="sheet">
      <div v-if="prefOpen" class="sheet-mask" @click.self="prefOpen = false">
        <div class="sheet" role="dialog" aria-modal="true" aria-label="AI 记忆与长期偏好">
          <div class="sheet-head">
            <h2>🧠 AI 记忆 · 长期偏好</h2>
            <button class="x" aria-label="关闭 AI 记忆" @click="prefOpen = false">✕</button>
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
        <div class="sheet" role="dialog" aria-modal="true" aria-label="跨端连接">
          <div class="sheet-head">
            <h2>🔗 跨端连接</h2>
            <button class="x" aria-label="关闭跨应用绑定" @click="bindOpen = false">✕</button>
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

    <ShareSheet
      v-if="shareOpen"
      v-model:join-code="shareJoinCode"
      v-model:join-name="shareJoinName"
      :share-order="shareOrder"
      :share-data="shareData"
      :share-list="shareList"
      :share-loading="shareLoading"
      :share-error="shareError"
      :share-joining="shareJoining"
      :share-join-prefs="shareJoinPrefs"
      :share-mediation="shareMediation"
      :share-mediating="shareMediating"
      :join-share-flow="joinShareFlow"
      :load-share-by-code="loadShareByCode"
      :create-share-for-order="createShareForOrder"
      :apply-share-consensus="applyShareConsensus"
      :mediate-share="mediateShareFlow"
      :leave-share="leaveShare"
      :save-share-member-prefs="saveShareMemberPrefs"
      :vote-share-card="voteShareCard"
      :close-share-for-order="closeShareForOrder"
      @close="shareOpen = false"
    />

    <FareProbeSheet
      v-if="fareProbeOrder"
      :order="fareProbeOrder"
      :result="fareProbeResult"
      :loading="fareProbeLoading"
      :error="fareProbeError"
      @close="closeFareProbe"
      @retry="openFareProbe(fareProbeOrder, true)"
    />

    <AlternativesSheet
      v-if="altOrder"
      :order="altOrder"
      :loading="altLoading"
      :error="altError"
      :data="altData"
      @close="altOrder = null"
    />

    <StrategySheet
      v-if="strategyOrder"
      :order="strategyOrder"
      :plan="strategyPlan"
      :loading="strategyLoading"
      :error="strategyError"
      :busy-id="strategyBusyId"
      @close="strategyOrder = null"
      @refresh="loadStrategyPlan"
      @apply-option="applyStrategyOption"
      @accept-proposal="acceptProposalFromSheet"
      @reject-proposal="rejectProposalFromSheet"
    />

    <AIHubSheet
      v-if="aiHubOpen"
      :weekly="weeklyReview"
      :actions="aiActionsList"
      :logs="aiLogs"
      :loading="aiHubLoading"
      :busy-id="aiHubBusyId"
      :error="aiHubError"
      @close="aiHubOpen = false"
      @refresh="loadAIHub"
      @accept-observation="acceptObservation"
      @dismiss-observation="dismissObservation"
      @undo-action="undoAiAction"
      @copy-draft="copyDraft"
    />

    <div v-if="toast" class="toast" role="status" aria-live="polite">{{ toast }}</div>
  </div>
</template>

<style scoped src="./user-view.css"></style>

