<script setup>
import { computed } from 'vue'
import StatusBadge from './StatusBadge.vue'
import PriceTrendChart from './PriceTrendChart.vue'
import { orderMeta, receiptSummary } from '../utils/order'

const props = defineProps({
  order: { type: Object, required: true },
  finished: { type: Boolean, default: false },
  expandedReceipts: { type: Boolean, default: false },
  receipts: { type: Array, default: () => [] },
  loadingReceipts: { type: Boolean, default: false },
  audit: { type: Object, default: null },
  expandedTrend: { type: Boolean, default: false },
  trend: { type: Object, default: null },
  loadingTrend: { type: Boolean, default: false },
  refreshing: { type: Boolean, default: false },
  reminderSummary: { type: String, default: '' },
})
const emit = defineEmits([
  'toggle-receipts',
  'refresh-price',
  'insight',
  'diagnostics',
  'forecast',
  'trip-plan',
  'intel',
  'fare-probe',
  'alternatives',
  'share',
  'toggle-trend',
  'edit',
  'cancel',
  'reminders',
  'calendar',
  'strategy',
  'toggle-autonomy',
])

const ACTIVE = ['draft', 'watching', 'triggered', 'awaiting_payment']
const CAN_EDIT = ['draft', 'watching']
const CAN_CANCEL = ['draft', 'watching', 'triggered', 'awaiting_payment']

const isFlight = computed(() => props.order.category === 'flight')
const canRefresh = computed(
  () =>
    isFlight.value &&
    props.order.status === 'watching' &&
    (props.order.conditions || {}).live_only === 'true'
)
const canShare = computed(() => ACTIVE.includes(props.order.status))
const canFareProbe = computed(
  () =>
    isFlight.value &&
    ['watching', 'triggered', 'awaiting_payment', 'executed'].includes(props.order.status)
)
const canEdit = computed(() => CAN_EDIT.includes(props.order.status))
const canCancel = computed(() => CAN_CANCEL.includes(props.order.status))
const legProgressText = computed(() => {
  const c = props.order.conditions || {}
  const p = props.order.leg_progress || {}
  if (Array.isArray(c.legs) && c.legs.length >= 2) {
    return c.legs
      .map((leg, idx) => `第${idx + 1}程已付 ${p[leg.id] || 0}/${leg.quantity || props.order.quantity || 1} 张`)
      .join(' · ')
  }
  if (c.round_trip !== '1') return ''
  return `去程已付 ${p.out || 0} 张 · 回程已付 ${p.back || 0} 张`
})
const hasBookedLegs = computed(() => {
  if (props.order.status === 'executed') return true
  const c = props.order.conditions || {}
  const p = props.order.leg_progress || {}
  if (Array.isArray(c.legs) && c.legs.length >= 2) {
    return Object.values(p).some((v) => Number(v) > 0)
  }
  return c.round_trip === '1' && ((p.out || 0) > 0 || (p.back || 0) > 0)
})
</script>

<template>
  <div class="o-item" :data-order-id="order.id">
    <div class="o-card" :class="{ done: finished }">
      <div class="o-main">
        <div class="o-title">{{ order.target }} <span v-if="order.ai_autonomy === 'assist' && !finished" class="ai-auto-tag">AI 代办可逆小事</span></div>
        <div class="o-meta">{{ orderMeta(order) }}</div>
        <div v-if="legProgressText" class="o-meta">{{ legProgressText }}</div>
      </div>
      <StatusBadge :status="order.status" />
    </div>
    <div class="o-foot">
      <button class="link-btn primary-link" @click="emit('toggle-receipts', order)">
        {{ expandedReceipts ? '收起记录' : `看记录${receipts.length ? `（${receipts.length}）` : ''}` }}
      </button>
      <template v-if="!finished">
        <button v-if="canEdit" class="link-btn" @click="emit('edit', order)">改一下</button>
        <button v-if="canCancel" class="link-btn danger" @click="emit('cancel', order.id)">取消</button>
      </template>
      <template v-else>
        <button
          v-if="hasBookedLegs && isFlight"
          class="link-btn"
          @click="emit('reminders', order)"
        >提醒助手{{ reminderSummary ? ` ${reminderSummary}` : '' }}</button>
        <button v-if="hasBookedLegs" class="link-btn" @click="emit('calendar', order)">加日历</button>
      </template>
      <details class="o-more" data-testid="order-more-tools">
        <summary class="link-btn">更多工具</summary>
        <div class="o-more-grid">
          <template v-if="!finished">
            <button
              v-if="canRefresh"
              class="link-btn"
              :disabled="refreshing"
              @click="emit('refresh-price', order)"
            >{{ refreshing ? '真实查价中…' : '立即查真实价' }}</button>
            <button v-if="canFareProbe" class="link-btn" @click="emit('fare-probe', order)">AI 模拟下单核价</button>
            <button v-if="isFlight" class="link-btn" @click="emit('strategy', order)">AI 策略师</button>
            <button v-if="canEdit" class="link-btn" @click="emit('toggle-autonomy', order)">
              {{ order.ai_autonomy === 'assist' ? 'AI 代办：开' : 'AI 代办：关' }}
            </button>
            <button v-if="isFlight" class="link-btn" @click="emit('alternatives', order)">Pareto 备选</button>
            <button v-if="isFlight" class="link-btn" @click="emit('insight', order)">等待体检</button>
            <button v-if="isFlight" class="link-btn" @click="emit('diagnostics', order)">未命中诊断</button>
            <button v-if="isFlight" class="link-btn" @click="emit('forecast', order)">AI 时机预测</button>
            <button v-if="isFlight" class="link-btn" @click="emit('trip-plan', order)">AI 行程规划</button>
            <button v-if="isFlight" class="link-btn" @click="emit('intel', order)">实时情报</button>
            <button v-if="canShare" class="link-btn" @click="emit('share', order)">搭子共享</button>
            <button v-if="isFlight" class="link-btn" @click="emit('toggle-trend', order)">
              {{ expandedTrend ? '收起走势' : '看价格走势' }}
            </button>
          </template>
          <template v-else>
            <button v-if="canFareProbe" class="link-btn" @click="emit('fare-probe', order)">AI 模拟下单核价</button>
            <button v-if="isFlight" class="link-btn" @click="emit('forecast', order)">AI 时机预测</button>
            <button v-if="isFlight" class="link-btn" @click="emit('alternatives', order)">Pareto 备选</button>
            <button v-if="isFlight" class="link-btn" @click="emit('trip-plan', order)">AI 行程规划</button>
            <button v-if="isFlight" class="link-btn" @click="emit('intel', order)">实时情报</button>
            <button v-if="isFlight" class="link-btn" @click="emit('toggle-trend', order)">
              {{ expandedTrend ? '收起走势' : '看价格走势' }}
            </button>
          </template>
        </div>
      </details>
    </div>
    <div v-if="expandedTrend" class="trend-box">
      <div v-if="loadingTrend && !trend" class="r-empty">正在加载走势…</div>
      <PriceTrendChart v-else :trend="trend" />
    </div>
    <div v-if="expandedReceipts" class="receipts">
      <div v-if="loadingReceipts && !receipts.length" class="r-empty">正在加载记录…</div>
      <div v-else>
        <div v-if="audit" class="audit-chip" :class="{ bad: audit.valid === false }">
          <template v-if="audit.valid">审计链完整 ✓ · 已核验 {{ audit.checked_count }} 条回执</template>
          <template v-else>审计链异常 ⚠ · 第 #{{ audit.broken_at }} 条回执校验失败</template>
        </div>
        <div v-if="!receipts.length" class="r-empty">还没有记录</div>
        <div v-for="r in receipts" :key="r.id" class="r-row">
          <StatusBadge :status="r.action" />
          <div class="r-body">{{ receiptSummary(r) }}</div>
          <span class="r-ts">{{ r.created_at_local }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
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
.ai-auto-tag {
  display: inline-block;
  font-size: 10px;
  font-weight: 600;
  color: #2457c5;
  background: #eef4ff;
  border: 1px solid #c7d8ff;
  border-radius: 999px;
  padding: 1px 6px;
  margin-left: 4px;
  vertical-align: middle;
}
.o-meta { font-size: 12.5px; color: var(--text-3); margin-top: 3px; }
.o-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 14px;
  padding: 4px 10px 0;
}
.link-btn {
  font-size: 13px;
  color: var(--text-3);
  min-height: 40px;
  padding: 6px 4px;
  display: inline-flex;
  align-items: center;
}
.link-btn.primary-link { color: var(--primary); font-weight: 600; }
.link-btn:hover { color: var(--primary); }
.link-btn.danger:hover { color: var(--red); }
.o-more { position: relative; }
.o-more summary { list-style: none; cursor: pointer; }
.o-more summary::-webkit-details-marker { display: none; }
.o-more summary::after { content: ' ▾'; font-size: 10px; }
.o-more[open] summary::after { content: ' ▴'; }
.o-more-grid {
  position: absolute;
  left: 0;
  top: 42px;
  z-index: 15;
  width: min(280px, 78vw);
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 2px 8px;
  padding: 8px;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 12px;
  box-shadow: 0 10px 24px rgba(16, 24, 40, 0.16);
}
.o-more-grid .link-btn { justify-content: flex-start; min-height: 44px; }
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
</style>
