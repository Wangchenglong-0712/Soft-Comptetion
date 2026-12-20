<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { connectWS, onWSMessage, onWSStatus } from '../ws'
import StatusBadge from '../components/StatusBadge.vue'
import DecisionCardItem from '../components/DecisionCardItem.vue'

const tab = ref('watch') // watch=蹲守列表 new=新建委托
const wsOk = ref(false)
const orders = ref([])
const cards = ref([])

// 新建表单
const draftText = ref('')
const parsedSpec = ref(null)
const parsing = ref(false)
const submitting = ref(false)
const parseError = ref('')
const createError = ref('')

// 操作结果提示
const toast = ref('')
const bookingLink = ref('')  // 真实源：官方渠道支付链接

const EXAMPLES = [
  '帮我蹲2月14日MU5108福州到成都的晚班机票，预算800，两张，2月10日前有效',
  '帮我蹲后天MU5209福州到成都的特价机票，预算800，一张，出现先问我',
  '帮我蹲2月15日福州飞成都的机票，预算900，一张，2月12日前有效',
]

const pendingCards = computed(() => cards.value.filter((c) => c.status === 'pending'))
const historyCards = computed(() => cards.value.filter((c) => c.status !== 'pending'))

async function refresh() {
  const [ordersRes, cardsRes] = await Promise.all([api.listOrders(), api.listCards()])
  orders.value = ordersRes.orders
  cards.value = cardsRes.cards
}

function showToast(text) {
  toast.value = text
  setTimeout(() => (toast.value = ''), 6000)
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
    parsedSpec.value = null
    draftText.value = ''
    tab.value = 'watch'
    await refresh()
    showToast(`已挂机：${order.target} ✓`)
  } catch (e) {
    createError.value = e.message
  } finally {
    submitting.value = false
  }
}

async function onConfirm(card) {
  try {
    const { booking, order } = await api.confirmCard(card.id)
    if (booking.mode === 'booking_link') {
      bookingLink.value = booking.url
      showToast('✅ 已按 ¥' + booking.unit_price + ' 锁定意向，请打开链接完成官方支付')
      if (window.Notification && Notification.permission === 'granted') {
        new Notification('替你等 · 已锁定意向价', { body: '请在飞猪官方链接完成支付' })
      }
    } else {
      bookingLink.value = ''
      showToast(`✅ 成交 ${booking.order_no} · 总价 ¥${booking.total_price}`)
      if (window.Notification && Notification.permission === 'granted') {
        new Notification('替你等 · 已成交', { body: `${booking.order_no} 总价 ¥${booking.total_price}` })
      }
    }
    await refresh()
  } catch (e) {
    showToast(`❌ ${e.message}`)
    await refresh()
  }
}

async function onReject(card) {
  try {
    await api.rejectCard(card.id)
    showToast('已放弃，继续蹲守')
    await refresh()
  } catch (e) {
    showToast(`❌ ${e.message}`)
    await refresh()
  }
}

async function cancelOrder(id) {
  try {
    await api.cancelOrder(id)
  } catch (e) {
    showToast(`❌ ${e.message}`)
  }
  await refresh()
}

function enableNotifications() {
  if (window.Notification) Notification.requestPermission()
}

onMounted(async () => {
  connectWS()
  onWSMessage(async (msg) => {
    if (msg.type === 'card') {
      const c = msg.card
      if (window.Notification && Notification.permission === 'granted') {
        new Notification('替你等：蹲到了！', { body: c.title })
      }
      await refresh()
    }
    if (msg.type === 'blocked') {
      // 黄牛事件不打扰手机端——这里静默即可，看板会显示
    }
    if (msg.type === 'deadline_warning') {
      showToast(`⏰ 「${msg.target}」将在 ${msg.hours_left} 小时后到期，仍未成交`)
      await refresh()
    }
    if (msg.type === 'event' || msg.type === 'card_update') {
      await refresh()
    }
  })
  onWSStatus((ok) => (wsOk.value = ok))
  await refresh()
})
</script>

<template>
  <div class="mobile">
    <header class="m-header">
      <div>
        <div class="m-title">替你等</div>
        <div class="muted m-sub">等待即服务 · 成了才来找你</div>
      </div>
      <div class="m-right">
        <router-link class="m-link" to="/board">🖥 PC 看板</router-link>
        <span class="muted"><i class="ws-dot" :class="{ ok: wsOk }" />{{ wsOk ? '在线' : '离线' }}</span>
        <button class="btn ghost small" @click="enableNotifications">🔔 通知</button>
      </div>
    </header>

    <div v-if="toast" class="toast">{{ toast }}</div>
    <a v-if="bookingLink" :href="bookingLink" target="_blank" rel="noopener" class="pay-link">
      🛒 打开飞猪官方链接完成支付 →
    </a>

    <div v-if="pendingCards.length" class="panel incoming">
      <div class="panel-title">📲 决策卡待确认</div>
      <DecisionCardItem
        v-for="c in pendingCards"
        :key="c.id"
        :card="c"
        @confirm="onConfirm"
        @reject="onReject"
      />
    </div>

    <nav class="tabs">
      <button :class="{ active: tab === 'watch' }" @click="tab = 'watch'">蹲守中（{{ orders.length }}）</button>
      <button :class="{ active: tab === 'new' }" @click="tab = 'new'">＋ 新建委托</button>
    </nav>

    <section v-if="tab === 'watch'">
      <div class="panel">
        <div v-if="!orders.length" class="empty">还没有委托单<br />去「＋ 新建委托」说一句话开始</div>
        <div v-for="o in orders" :key="o.id" class="order-row">
          <div class="order-main">
            <div class="order-target">{{ o.target }}</div>
            <div class="muted order-meta">
              {{ o.quantity }} 张/位<template v-if="o.budget_max != null"> · ≤¥{{ o.budget_max }}</template>
              · 至 {{ o.valid_until_local }}
            </div>
          </div>
          <div class="order-side">
            <StatusBadge :status="o.status" />
            <a
              v-if="o.status === 'executed'"
              class="cal-link"
              :href="`/api/orders/${o.id}/calendar.ics`"
            >📅 日历</a>
            <button
              v-if="['draft', 'watching', 'triggered'].includes(o.status)"
              class="btn danger small"
              @click="cancelOrder(o.id)"
            >
              终止
            </button>
          </div>
        </div>
      </div>

      <div v-if="historyCards.length" class="panel">
        <div class="panel-title">历史决策卡</div>
        <div v-for="c in historyCards" :key="c.id" class="history-card">
          <div class="d-title muted">{{ c.title }}</div>
          <StatusBadge :status="c.status" />
        </div>
      </div>
    </section>

    <section v-else class="panel">
      <div class="panel-title">说出你要蹲什么</div>
      <textarea v-model="draftText" rows="3" placeholder="例：帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效"></textarea>

      <div class="examples">
        <button
          v-for="(e, i) in EXAMPLES"
          :key="i"
          class="btn ghost small"
          @click="draftText = e"
        >
          示例{{ i + 1 }}
        </button>
      </div>

      <button class="btn primary parse-btn" :disabled="parsing || !draftText.trim()" @click="parseDraft">
        {{ parsing ? '解析中…' : '🤖 AI 解析委托' }}
      </button>

      <p v-if="parseError" class="error">{{ parseError }}</p>

      <div v-if="parsedSpec" class="preview panel-inner">
        <div class="preview-title">解析预览 <span class="muted">（{{ parsedSpec.parse_mode === 'llm' ? 'DeepSeek' : '规则模板' }}）</span></div>
        <div class="preview-grid">
          <div><span class="muted">目标</span><b>{{ parsedSpec.target }}</b></div>
          <div><span class="muted">数量</span><b>{{ parsedSpec.quantity ?? '—' }}</b></div>
          <div><span class="muted">单件预算</span><b>{{ parsedSpec.budget_max != null ? '¥' + parsedSpec.budget_max : '不限' }}</b></div>
          <div><span class="muted">类别</span><b>{{ { ticket: '票务', restaurant: '餐厅', flight: '机票', other: '其他' }[parsedSpec.category] }}</b></div>
        </div>
        <ul v-if="parsedSpec.follow_up_questions && parsedSpec.follow_up_questions.length" class="followups">
          <li v-for="q in parsedSpec.follow_up_questions" :key="q">❓ {{ q }}</li>
        </ul>
        <p v-if="createError" class="error">{{ createError }}</p>
        <button class="btn green submit-btn" :disabled="submitting" @click="submitOrder">
          {{ submitting ? '提交中…' : '✓ 确认挂机，开始蹲守' }}
        </button>
      </div>
    </section>

    <footer class="m-footer muted">只走官方渠道 · 一人一单 · 随时可终止</footer>
  </div>
</template>

<style scoped>
.mobile { max-width: 430px; margin: 0 auto; min-height: 100vh; padding: 16px 14px 60px; position: relative; }
.m-header { display: flex; justify-content: space-between; align-items: center; }
.m-title { font-size: 20px; font-weight: 700; }
.m-sub { font-size: 12px; margin-top: 2px; }
.m-right { display: flex; gap: 8px; align-items: center; font-size: 12px; }
.m-link { color: var(--accent); text-decoration: none; font-size: 13px; }

.toast {
  position: fixed; top: 14px; left: 50%; transform: translateX(-50%);
  background: var(--green); color: #06281c; font-weight: 600;
  padding: 10px 18px; border-radius: 999px; z-index: 10; font-size: 13px;
  box-shadow: 0 6px 24px rgba(0, 0, 0, 0.4);
  max-width: 92vw; text-align: center;
}

.pay-link {
  display: block; margin: 10px auto 0; text-align: center;
  background: var(--amber); color: #33200a; font-weight: 700;
  padding: 10px 16px; border-radius: 10px; text-decoration: none; font-size: 13px;
}

.incoming { margin-top: 14px; border-color: var(--green); box-shadow: 0 0 24px rgba(47, 208, 140, 0.15); }

.tabs { display: flex; gap: 8px; margin: 14px 0; }
.tabs button {
  flex: 1; background: var(--panel); color: var(--muted);
  border: 1px solid var(--line); padding: 10px 0; border-radius: 10px;
}
.tabs button.active { background: var(--accent); color: #fff; border-color: var(--accent); }

.order-row {
  display: flex; align-items: center; gap: 10px;
  padding: 10px 12px; border: 1px solid var(--line);
  border-radius: 10px; margin-bottom: 8px; background: var(--panel-2);
}
.order-main { flex: 1; min-width: 0; }
.order-target { font-weight: 600; }
.order-meta { font-size: 12px; margin-top: 3px; }
.order-side { display: flex; gap: 6px; align-items: center; }

.history-card {
  display: flex; justify-content: space-between; gap: 8px;
  padding: 8px 10px; border-bottom: 1px dashed var(--line);
}
.d-title { font-size: 12.5px; }

.examples { display: flex; flex-wrap: wrap; gap: 6px; margin: 10px 0; }
.parse-btn { width: 100%; padding: 11px 0; font-size: 14px; margin-top: 4px; }

.panel-inner { margin-top: 12px; background: var(--panel-2); border: 1px solid var(--line); border-radius: 10px; padding: 12px; }
.preview-title { font-weight: 600; margin-bottom: 8px; }
.preview-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; font-size: 13px; }
.preview-grid div { display: flex; justify-content: space-between; background: var(--panel); border-radius: 8px; padding: 6px 10px; }
.preview-grid span { font-size: 12px; }
.followups { margin: 10px 0 0; padding-left: 4px; list-style: none; }
.followups li { color: var(--amber); font-size: 12.5px; margin-bottom: 4px; }
.submit-btn { width: 100%; margin-top: 12px; padding: 11px 0; font-size: 14px; }

.error { color: var(--red); font-size: 12.5px; }
.m-footer { position: fixed; bottom: 12px; left: 50%; transform: translateX(-50%); font-size: 11px; }
.cal-link { font-size: 12px; color: var(--accent); text-decoration: none; }
</style>
