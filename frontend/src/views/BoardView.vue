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
    await Promise.all([refreshOrders(), refreshReceipts()])
  } catch (e) {
    pushFeed({ kind: 'error', title: `真实巡检不可用：${e.message}`, meta: '' })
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
    kind: 'info',
    title: `已预置 ${res.orders.length} 条示例任务`,
    meta: '手机端再说一句，演示你自己的委托',
  })
  await Promise.all([refreshOrders(), refreshReceipts()])
}

async function cancelOrder(id) {
  try {
    await api.cancelOrder(id)
  } catch (e) {
    pushFeed({ kind: 'error', title: `取消失败：${e.message}`, meta: '' })
  }
  await refreshOrders()
}

function receiptSummary(r) {
  const d = r.detail || {}
  if (r.action === 'executed') {
    if (d.mode === 'booking_link') {
      return `¥${d.price} × ${d.quantity} · 已锁定价，等用户到官方页面付款`
    }
    return `订单 ${d.order_no} · 总价 ¥${d.total_price}`
  }
  if (r.action === 'blocked') return (d.violations || []).join('；')
  if (r.action === 'updated') return `数量 ${d.quantity_before} → ${d.quantity_after}（${d.reason}）`
  if (r.action === 'execution_failed') return d.reason
  if (r.action === 'matched') return (d.reasons || []).join('；')
  if (r.action === 'created') {
    const input = String(d.input || '')
    return input.length > 22 ? `「${input.slice(0, 22)}…」` : `「${input}」`
  }
  return ''
}

function orderMeta(o) {
  const parts = [`${o.quantity} 张`]
  if (o.budget_max != null) parts.push(`预算 ¥${o.budget_max}`)
  parts.push(`至 ${o.valid_until_local}`)
  return parts.join(' · ')
}

onMounted(async () => {
  connectWS()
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
    }
    if (msg.type === 'deadline_warning') {
      pushFeed({
        kind: 'warn',
        title: `快到期了：${msg.target}`,
        meta: `还有 ${msg.hours_left} 小时，还没蹲到`,
      })
    }
    if (msg.type === 'card_update') {
      refreshOrders()
      refreshReceipts()
    }
  })
  offStatus = onWSStatus((ok) => (wsOk.value = ok))
  await Promise.all([refreshOrders(), refreshReceipts()])
})

onUnmounted(() => {
  offMsg?.()
  offStatus?.()
})
</script>

<template>
  <div class="b-page">
    <header class="b-head">
      <div class="b-brand">
        <span class="logo">等</span>
        <div class="b-brand-text">
          <h1>替你等 · 等候室</h1>
          <p>所有正在帮你盯的事，都在这里实时显示</p>
        </div>
      </div>
      <div class="b-head-right">
        <a href="/m" target="_blank" rel="noopener">打开手机端 ↗</a>
        <span class="conn"><i class="dot" :class="{ on: wsOk }" />{{ wsOk ? '实时连接中' : '连接中…' }}</span>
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
        <div v-for="o in orders" :key="o.id" class="o-card">
          <div class="o-main">
            <div class="o-title">{{ o.target }}</div>
            <div class="o-meta">{{ orderMeta(o) }}</div>
          </div>
          <div class="o-side">
            <StatusBadge :status="o.status" />
            <button
              v-if="['draft', 'watching', 'triggered'].includes(o.status)"
              class="link-btn"
              @click="cancelOrder(o.id)"
            >取消</button>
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
        <div class="col-head"><h2>操作记录</h2></div>
        <div v-if="!receipts.length" class="empty">暂无记录</div>
        <div v-for="r in receipts" :key="r.id" class="r-row">
          <StatusBadge :status="r.action" />
          <div class="r-body">{{ receiptSummary(r) }}</div>
          <span class="ts">{{ r.created_at_local }}</span>
        </div>
      </section>
    </main>

    <p class="foot-note">只走官方渠道 · 一人一单 · 每一步操作都有记录可查</p>
  </div>
</template>

<style scoped>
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
.count {
  font-size: 12px;
  color: var(--text-3);
  background: var(--bg-soft);
  border-radius: 999px;
  padding: 0 8px;
  line-height: 1.7;
}
.empty { color: var(--text-3); font-size: 13.5px; text-align: center; padding: 26px 8px; }

.o-card {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 11px 10px;
  border-radius: 12px;
  margin-bottom: 8px;
  background: var(--bg);
}
.o-main { flex: 1; min-width: 0; }
.o-title { font-size: 14px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.o-meta { font-size: 12px; color: var(--text-3); margin-top: 2px; }
.o-side { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; flex: none; }
.link-btn { font-size: 12px; color: var(--text-3); }
.link-btn:hover { color: var(--red); }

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

.foot-note { text-align: center; font-size: 12px; color: var(--text-3); margin-top: 18px; }

@media (max-width: 1100px) {
  .b-grid { grid-template-columns: 1fr; }
  .b-col { max-height: none; }
}
</style>
