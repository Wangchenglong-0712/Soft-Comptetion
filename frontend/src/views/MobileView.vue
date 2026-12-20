<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import { connectWS, onWSMessage, onWSStatus } from '../ws'
import StatusBadge from '../components/StatusBadge.vue'
import DecisionCardItem from '../components/DecisionCardItem.vue'

const wsOk = ref(false)
const orders = ref([])
const cards = ref([])
const toast = ref('')
const bookingLink = ref('')
let offMsg = null
let offStatus = null

// 新建委托弹层
const sheetOpen = ref(false)
const draftText = ref('')
const parsedSpec = ref(null)
const parsing = ref(false)
const submitting = ref(false)
const parseError = ref('')
const createError = ref('')

const EXAMPLES = [
  '帮我盯后天福州到成都的特价机票，800 以内，一张，出现先问我',
  '帮我盯 2 月 14 日 MU5108 福州到成都的晚班机票，预算 800，两张，2 月 10 日前有效',
  '帮我盯 2 月 15 日福州飞成都的机票，预算 900，一张，2 月 12 日前有效',
]

const ACTIVE = ['draft', 'watching', 'triggered']
const pendingCards = computed(() => cards.value.filter((c) => c.status === 'pending'))
const activeOrders = computed(() => orders.value.filter((o) => ACTIVE.includes(o.status)))
const finishedOrders = computed(() => orders.value.filter((o) => !ACTIVE.includes(o.status)))

async function refresh() {
  const [o, c] = await Promise.all([api.listOrders(), api.listCards()])
  orders.value = o.orders
  cards.value = c.cards
}

function showToast(text) {
  toast.value = text
  setTimeout(() => (toast.value = ''), 4500)
}

function notify(title, body) {
  if (window.Notification && Notification.permission === 'granted') {
    new Notification(title, { body })
  }
}

function formatDate(dateStr) {
  if (!dateStr) return ''
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dateStr))
  return m ? `${Number(m[2])}月${Number(m[3])}日` : String(dateStr)
}

function orderMeta(o) {
  const parts = []
  const c = o.conditions || {}
  if (c.date) parts.push(formatDate(c.date))
  if (c.time_pref) parts.push({ 早: '早班', 午: '中午', 晚: '晚班' }[c.time_pref] || c.time_pref)
  if (o.quantity != null) parts.push(`${o.quantity} 张`)
  if (o.budget_max != null) parts.push(`预算 ¥${o.budget_max} 以内`)
  return parts.join(' · ')
}

function specDate(spec) {
  const d = spec.conditions && spec.conditions.date
  return d ? formatDate(d) : '不限'
}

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
  submitting.value = true
  createError.value = ''
  try {
    const spec = { ...parsedSpec.value, user_id: 'u_demo' }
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

async function onConfirm(card) {
  try {
    const { booking } = await api.confirmCard(card.id)
    if (booking.mode === 'booking_link') {
      bookingLink.value = booking.url
      showToast('已帮你锁定，最后去官方页面付款')
      notify('替你等 · 已帮你锁定', '请到飞猪官方页面完成付款')
    } else {
      bookingLink.value = ''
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

async function cancelOrder(id) {
  try {
    await api.cancelOrder(id)
    showToast('已经取消了')
  } catch (e) {
    showToast(e.message)
  }
  await refresh()
}

onMounted(async () => {
  connectWS()
  offMsg = onWSMessage(async (msg) => {
    if (msg.type === 'card') {
      notify('替你等 · 蹲到了', msg.card.title)
      await refresh()
    }
    if (msg.type === 'deadline_warning') {
      showToast(`「${msg.target}」快到期了，还没蹲到`)
      await refresh()
    }
    if (msg.type === 'event' || msg.type === 'card_update') {
      await refresh()
    }
  })
  offStatus = onWSStatus((ok) => (wsOk.value = ok))
  await refresh()
})

onUnmounted(() => {
  offMsg?.()
  offStatus?.()
})
</script>

<template>
  <div class="m-page">
    <header class="m-head">
      <div class="m-brand">
        <span class="logo">等</span>
        <div class="m-brand-text">
          <h1>替你等</h1>
          <p>你说一句，剩下的交给我</p>
        </div>
      </div>
      <span class="conn"><i class="dot" :class="{ on: wsOk }" />{{ wsOk ? '在线' : '连接中' }}</span>
    </header>

    <section v-if="pendingCards.length" class="m-section">
      <DecisionCardItem
        v-for="c in pendingCards"
        :key="c.id"
        :card="c"
        @confirm="onConfirm"
        @reject="onReject"
      />
    </section>

    <section v-if="bookingLink" class="pay-banner">
      <div class="pay-text">
        <strong>已帮你锁定，差最后一步</strong>
        <p>请到飞猪官方页面完成付款</p>
      </div>
      <a class="btn green small" :href="bookingLink" target="_blank" rel="noopener">去付款 →</a>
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
      <div v-for="o in activeOrders" :key="o.id" class="o-card">
        <div class="o-main">
          <div class="o-title">{{ o.target }}</div>
          <div class="o-meta">{{ orderMeta(o) }}</div>
        </div>
        <div class="o-side">
          <StatusBadge :status="o.status" />
          <button class="link-btn" @click="cancelOrder(o.id)">取消</button>
        </div>
      </div>
    </section>

    <section v-if="finishedOrders.length" class="m-section">
      <div class="sec-head"><h2>已经结束的</h2></div>
      <div v-for="o in finishedOrders" :key="o.id" class="o-card done">
        <div class="o-main">
          <div class="o-title">{{ o.target }}</div>
          <div class="o-meta">{{ orderMeta(o) }}</div>
        </div>
        <StatusBadge :status="o.status" />
      </div>
    </section>

    <p class="foot-note">只走官方渠道 · 一人一单 · 每一步都有记录</p>

    <div class="m-bottom">
      <button class="btn primary block" @click="openSheet">＋ 说一句，让它帮我盯</button>
    </div>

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
            <div class="pv-row"><span>哪天</span><b>{{ specDate(parsedSpec) }}</b></div>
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
.m-brand-text p { font-size: 12.5px; color: var(--text-3); margin-top: 2px; }
.conn { font-size: 12px; color: var(--text-3); white-space: nowrap; }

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

.o-card {
  display: flex;
  align-items: center;
  gap: 10px;
  background: var(--card);
  border-radius: var(--radius);
  box-shadow: var(--shadow);
  padding: 14px;
  margin-bottom: 10px;
}
.o-card.done { opacity: 0.72; }
.o-main { flex: 1; min-width: 0; }
.o-title { font-size: 15px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.o-meta { font-size: 12.5px; color: var(--text-3); margin-top: 3px; }
.o-side { display: flex; align-items: center; gap: 8px; flex: none; }
.link-btn { font-size: 13px; color: var(--text-3); padding: 4px 2px; }
.link-btn:hover { color: var(--red); }

.pay-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  background: var(--green-soft);
  border: 1px solid #bfe8d4;
  border-radius: var(--radius);
  padding: 12px 14px;
  margin-bottom: 14px;
}
.pay-text strong { display: block; font-size: 14px; color: #0b6b47; }
.pay-text p { font-size: 12.5px; color: #2f7f5f; margin-top: 2px; }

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
.pv-row span { color: var(--text-3); }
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
</style>
