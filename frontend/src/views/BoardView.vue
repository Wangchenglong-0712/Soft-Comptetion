<script setup>
import { onMounted, onUnmounted, reactive, ref } from 'vue'
import { api } from '../api'
import { connectWS, onWSMessage, onWSStatus } from '../ws'
import StatusBadge from '../components/StatusBadge.vue'

const orders = ref([])
const receipts = ref([])
const wsOk = ref(false)
const feed = reactive([])
let offMsg = null
let offStatus = null

const SCENARIOS = [
  ['flight_price_drop', '✈️ 主航班降价·含竞品对比'],
  ['flight_one_left', '📉 降价·只剩一张'],
  ['flight_price_up', '📈 突发涨价（不打扰）'],
  ['flight_wrong_time', '🌅 早班时段不符（不打扰）'],
  ['flight_soon', '🛰️ 后天出行·真实天气'],
  ['scalper_flight', '🚫 黄牛低价代抢（拦截）'],
]

async function refreshOrders() {
  orders.value = (await api.listOrders()).orders
}
async function refreshReceipts() {
  receipts.value = (await api.listReceipts(30)).receipts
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
      icon: '🚫',
      title: `拦截黄牛报价：${p.target || '未知'} ¥${p.price ?? '—'}`,
      meta: '非官方来源 · 渠道规则拒绝 · 已留回执',
    }
  }
  const typeText = { refund: '退票出现', vacancy: '空位出现', price_drop: '降价出现' }[event.type] || event.type
  const who = p.route || p.target || p.restaurant || p.flight_no || '未知目标'
  const timeText = p.depart_time ? ` · ${p.depart_time} 起飞` : ''
  return {
    event_id: event.event_id,
    kind: 'event',
    icon: '📣',
    title: `${who}：${typeText}`,
    meta: `官方渠道 · ¥${p.price ?? '—'} · 余 ${p.quantity ?? p.seats ?? '—'}${timeText}`,
  }
}

async function inject(scenario) {
  try {
    const { event } = await api.inject(scenario)
    pushFeed(eventToFeed(event))
  } catch (e) {
    pushFeed({ kind: 'error', icon: '⚠️', title: `注入失败：${e.message}`, meta: '' })
  }
}

async function resetDemo() {
  await api.resetDemo()
  feed.splice(0)
  await Promise.all([refreshOrders(), refreshReceipts()])
}

async function seedDemo() {
  const res = await api.seedDemo()
  feed.splice(0)
  pushFeed({
    kind: 'seed',
    icon: '🌱',
    title: `已预置 ${res.orders.length} 条示例委托单（u_seed）`,
    meta: '看板开场画面就绪；现场演示请用手机端 u_demo 说一句话创建',
  })
  await Promise.all([refreshOrders(), refreshReceipts()])
}

async function pollRealFlights() {
  pushFeed({
    kind: 'seed',
    icon: '🔍',
    title: '真实盯票巡检中（飞猪现价）…',
    meta: '查询蹲守航线的实时票价，预算内出现/降价会推送决策卡',
  })
  try {
    const { stats } = await api.pollRealFlights()
    const failed = stats.failed || 0
    if (failed > 0 && failed >= stats.queries) {
      pushFeed({
        kind: 'error',
        icon: '⚠️',
        title: '真实巡检失败：数据源暂时不可用（已自动重试）',
        meta: '不影响 Mock 演示；稍后再点，或等待后台 5 分钟自动巡检',
      })
    } else {
      pushFeed({
        kind: stats.events > 0 ? 'card' : 'seed',
        icon: stats.events > 0 ? '📲' : '🔍',
        title: `真实巡检完成：查询 ${stats.queries} 条航线 · 直达 ${stats.directs ?? 0} 班 · 命中 ${stats.events} 个预算内价格`,
        meta:
          stats.events > 0
            ? '决策卡已推送手机端（真实价格 + 同航线竞品对比 + 官方预订链接）'
            : '暂无预算内新低价，继续蹲守',
      })
    }
    await Promise.all([refreshOrders(), refreshReceipts()])
  } catch (e) {
    pushFeed({ kind: 'error', icon: '⚠️', title: `真实巡检不可用：${e.message}`, meta: '' })
  }
}

async function cancelOrder(id) {
  try {
    await api.cancelOrder(id)
  } catch (e) {
    pushFeed({ kind: 'error', icon: '⚠️', title: `终止失败：${e.message}`, meta: '' })
  }
  await refreshOrders()
}

function receiptSummary(r) {
  const d = r.detail || {}
  if (r.action === 'executed') return `订单 ${d.order_no} · 总价 ¥${d.total_price}`
  if (r.action === 'blocked') return (d.violations || []).join('；')
  if (r.action === 'updated') return `数量 ${d.quantity_before} → ${d.quantity_after}（${d.reason}）`
  if (r.action === 'execution_failed') return d.reason
  if (r.action === 'matched') return (d.reasons || []).join('；')
  if (r.action === 'created') {
    const input = String(d.input || '')
    const brief = input.length > 24 ? `${input.slice(0, 24)}…` : input
    return `「${brief}」 ${d.parse_mode === 'llm' ? 'AI 解析' : '规则解析'}`
  }
  return ''
}

onMounted(async () => {
  connectWS()
  offMsg = onWSMessage(async (msg) => {
    if (msg.type === 'event') pushFeed(eventToFeed(msg.event))
    if (msg.type === 'card') {
      pushFeed({
        event_id: `card-${msg.card.id}-${msg.card.status}`,
        kind: 'card',
        icon: '📲',
        title: `决策卡已推送手机：${msg.card.title}`,
        meta: `¥${msg.card.price} × ${msg.card.quantity} · 请在倒计时内确认`,
      })
      refreshOrders()
    }
    if (msg.type === 'blocked') {
      pushFeed({
        kind: 'blocked',
        icon: '🛡️',
        title: `规则拦截：${msg.target}`,
        meta: (msg.violations || []).join('；'),
      })
      refreshReceipts()
    }
    if (msg.type === 'deadline_warning') {
      pushFeed({
        kind: 'warn',
        icon: '⏰',
        title: `临近截止：${msg.target}`,
        meta: `委托单将在 ${msg.hours_left} 小时后到期，仍未成交——要延长还是放弃？`,
      })
    }
    if (msg.type === 'card_update') {
      refreshOrders()
      refreshReceipts()
      refreshCards()
    }
  })
  offStatus = onWSStatus((ok) => (wsOk.value = ok))
  await Promise.all([refreshOrders(), refreshReceipts(), refreshCards()])
})

const cards = ref([])
async function refreshCards() {
  cards.value = (await api.listCards()).cards
}

onUnmounted(() => {
  offMsg?.()
  offStatus?.()
})
</script>

<template>
  <div class="board">
    <header class="board-header">
      <div>
        <h1>替你等 <span class="muted">· 等候室看板</span></h1>
        <p class="muted slogan">你只说一次，剩下交给它盯 —— 成了才来找你</p>
      </div>
      <div class="header-right">
        <router-link class="m-link" to="/m">📱 手机端</router-link>
        <span><i class="ws-dot" :class="{ ok: wsOk }" />实时通道</span>
      </div>
    </header>

    <div class="fair-play panel">
      ⚖️ 公平策略已生效：一人一单 · 只走官方渠道 · 限频监控 · 不碰验证码 · 全程回执可审计
    </div>

    <main class="board-main">
      <section class="panel">
        <h2 class="panel-title">蹲守任务（{{ orders.length }}）</h2>
        <div v-if="!orders.length" class="empty">
          暂无委托单——到手机端说一句话开始蹲守<br />
          <span class="muted">（手机端 /m，或在看板上演示时先点「重置演示」）</span>
        </div>
        <div v-for="o in orders" :key="o.id" class="order-row">
          <div class="order-main">
            <div class="order-target">{{ o.target }}</div>
            <div class="muted order-meta">
              {{ o.user_id }} · {{ o.category === 'ticket' ? '票务' : o.category === 'flight' ? '机票' : '餐厅' }}
              · {{ o.quantity }} 张/位
              <template v-if="o.budget_max != null"> · 预算 ≤ ¥{{ o.budget_max }}</template>
              · 有效期至 {{ o.valid_until_local }}
            </div>
          </div>
          <div class="order-side">
            <StatusBadge :status="o.status" />
            <button
              v-if="['draft', 'watching', 'triggered'].includes(o.status)"
              class="btn danger small"
              @click="cancelOrder(o.id)"
            >
              终止
            </button>
          </div>
        </div>
      </section>

      <section class="right-col">
        <div class="panel">
          <h2 class="panel-title">演示控制台（现场注入事件）</h2>
          <div class="console-grid">
            <button v-for="[s, text] in SCENARIOS" :key="s" class="btn primary" @click="inject(s)">
              {{ text }}
            </button>
            <button class="btn green" @click="pollRealFlights">🔍 立即真实巡检（飞猪现价）</button>
            <button class="btn ghost" @click="seedDemo">🌱 一键预置演示数据</button>
            <button class="btn ghost" @click="resetDemo">♻️ 重置演示现场</button>
          </div>
        </div>

        <div class="panel">
          <h2 class="panel-title">实时事件流</h2>
          <div v-if="!feed.length" class="empty">等待事件注入…</div>
          <div v-for="(f, i) in feed" :key="`${f.event_id}-${i}`" class="feed-row" :class="f.kind">
            <span class="feed-icon">{{ f.icon }}</span>
            <div class="feed-body">
              <div class="feed-title">{{ f.title }}</div>
              <div class="muted feed-meta">{{ f.meta }}</div>
            </div>
            <span class="feed-ts muted">{{ f.ts }}</span>
          </div>
        </div>

        <div class="panel">
          <h2 class="panel-title">回执审计（最近 30 条）</h2>
          <div v-if="!receipts.length" class="empty">暂无回执</div>
          <div v-for="r in receipts" :key="r.id" class="receipt-row">
            <StatusBadge :status="r.action" />
            <div class="receipt-body">
              <div class="muted">{{ receiptSummary(r) }}</div>
            </div>
            <span class="muted receipt-ts">{{ r.created_at_local }}</span>
          </div>
        </div>
      </section>
    </main>
  </div>
</template>

<style scoped>
.board { max-width: 1280px; margin: 0 auto; padding: 24px; }
.board-header { display: flex; justify-content: space-between; align-items: flex-end; }
.board-header h1 { margin: 0; font-size: 22px; }
.slogan { margin: 6px 0 0; font-size: 13px; }
.header-right { font-size: 13px; color: var(--muted); }
.fair-play { margin-top: 14px; font-size: 13px; color: var(--accent); background: rgba(79, 140, 255, 0.06); }
.board-main { display: grid; grid-template-columns: 400px 1fr; gap: 14px; margin-top: 14px; }
.right-col { display: flex; flex-direction: column; gap: 14px; }

.order-row, .feed-row, .receipt-row {
  display: flex; align-items: center; gap: 12px;
  padding: 10px 12px; border-radius: 10px;
}
.order-row { border: 1px solid var(--line); margin-bottom: 10px; background: var(--panel-2); }
.order-main { flex: 1; min-width: 0; }
.order-target { font-weight: 600; margin-bottom: 4px; }
.order-meta { font-size: 12px; }
.order-side { display: flex; gap: 8px; align-items: center; }

.console-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.console-grid .btn { padding: 12px 8px; font-size: 13px; }

.feed-row { border-bottom: 1px dashed var(--line); }
.feed-row:last-child { border-bottom: none; }
.feed-row.blocked { background: rgba(255, 92, 108, 0.07); border-radius: 8px; }
.feed-row.card { background: rgba(47, 208, 140, 0.07); border-radius: 8px; }
.feed-row.warn { background: rgba(255, 180, 84, 0.08); border-radius: 8px; }
.feed-row.error { background: rgba(255, 92, 108, 0.07); }
.feed-icon { font-size: 18px; }
.feed-body { flex: 1; min-width: 0; }
.feed-title { font-size: 13.5px; }
.feed-meta { font-size: 12px; }
.feed-ts { font-size: 12px; white-space: nowrap; }

.receipt-row { border-bottom: 1px dashed var(--line); }
.receipt-row:last-child { border-bottom: none; }
.receipt-body { flex: 1; font-size: 12.5px; }
.receipt-ts { font-size: 12px; white-space: nowrap; }

@media (max-width: 900px) {
  .board-main { grid-template-columns: 1fr; }
}
</style>
