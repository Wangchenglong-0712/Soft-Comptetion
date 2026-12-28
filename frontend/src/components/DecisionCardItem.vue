<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'

const props = defineProps({
  card: { type: Object, required: true },
  advice: { type: Object, default: null },
  adviceLoading: { type: Boolean, default: false },
})
const emit = defineEmits(['confirm', 'reject'])

function deltaText(delta) {
  const num = Number(delta || 0)
  if (!Number.isFinite(num) || num === 0) return '同价'
  return `${num > 0 ? '+' : '-'}¥${Math.abs(num)}`
}

const adviceSourceLabel = computed(() => {
  const a = props.advice
  if (!a) return ''
  if (a.source === 'cloud_llm') return '云端 AI 叙述 · 事实数字已校验'
  if (a.mode === 'fallback') return '本地统计建议（云端降级）'
  return '本地统计建议 · 零云端调用'
})

const remaining = ref(props.card.remaining_seconds ?? 0)
let timer = null

// 列表刷新后（例如 WS 推送后重新拉取）同步后端重算的剩余秒数
watch(
  () => props.card.remaining_seconds,
  (v) => {
    if (typeof v === 'number') remaining.value = v
  }
)

onMounted(() => {
  timer = setInterval(() => {
    if (remaining.value > 0) remaining.value -= 1
  }, 1000)
})
onUnmounted(() => clearInterval(timer))

const countdown = computed(() => {
  const s = Math.max(0, remaining.value)
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
})

const actionable = computed(
  () => props.card.status === 'pending' && remaining.value > 0
)

const total = computed(() => props.card.price * props.card.quantity)
const passengerBreakdown = computed(() =>
  props.card.passenger_breakdown && props.card.passenger_breakdown.total_price != null
    ? props.card.passenger_breakdown
    : null
)
const passengerLines = computed(() => {
  const lines = (passengerBreakdown.value && passengerBreakdown.value.lines) || []
  return lines.map((l) => `${l.count} ${l.label} ¥${l.subtotal}`).join(' + ')
})

// 真实航班：price 为含税估算价（票面价 + 机场建设费 + 燃油附加费），明细字段可空
const hasFeeBreakdown = computed(() => props.card.ticket_price != null)
const fareSourceLabels = {
  official_page: '官方下单页实测',
  provider_final: '数据源结算价',
  ai_estimate: 'AI 模拟核价',
  local_rule: '本地规则估算',
}
const fareSourceLabel = computed(() => fareSourceLabels[props.card.fare_source] || '')
const fareSourceHint = computed(() => {
  const source = props.card.fare_source
  if (source === 'official_page') return '官方页面读取，最终以你付款时页面为准'
  if (source === 'provider_final') return '数据源结算价，最终以飞猪官方页面为准'
  if (source === 'ai_estimate') return 'AI 结合页面观察/规则估算，最终以飞猪官方页面为准'
  return '含税估算，最终以飞猪官方页面为准'
})
const feeText = computed(() => {
  const c = props.card
  let text = `票面价 ¥${c.ticket_price} + 机场建设费 ¥${c.airport_fee ?? 0} + 燃油附加费 ¥${c.fuel_surcharge ?? 0}/人`
  if (c.tax) text += ` + 境外税费估算 ¥${c.tax}/人`
  return text
})

function diffText(c) {
  if (c.diff > 0) return `贵 ¥${c.diff}`
  if (c.diff < 0) return `便宜 ¥${-c.diff}`
  return '同价'
}
</script>

<template>
  <div class="d-card" :data-card-id="card.id">
    <div class="d-top">
      <span class="d-pill">蹲到了</span>
      <span v-if="actionable" class="d-count">还剩 {{ countdown }}</span>
    </div>

    <h3 class="d-title">{{ card.title }}</h3>

    <div class="d-price-row">
      <div v-if="passengerBreakdown" class="d-price">
        <span class="yen">¥</span>{{ passengerBreakdown.total_price }}<span class="unit">整单估算（{{ passengerBreakdown.passengers.travelers }} 位乘客，占座 {{ passengerBreakdown.passengers.seats }}）</span>
      </div>
      <div v-else class="d-price">
        <span class="yen">¥</span>{{ card.price }}<span class="unit">/张 × {{ card.quantity }} 张，共 ¥{{ total }}</span>
      </div>
      <span class="badge blue">官方渠道</span>
    </div>

    <div v-if="passengerBreakdown" class="d-fee">
      <span class="d-fee-tag">乘客票价估算</span>
      {{ passengerLines }}（儿童免机建、婴儿免机建燃油；最终以飞猪官方页面为准）
    </div>
    <div v-else-if="hasFeeBreakdown" class="d-fee">
      <span class="d-fee-tag">{{ fareSourceLabel || '含税估算价' }}</span>
      {{ feeText }}（{{ fareSourceHint }}）
    </div>

    <div v-if="card.source_note" class="d-src">{{ card.source_note }} · {{ card.order_target }}</div>

    <div v-if="card.weather" class="d-line">
      <span class="k">当地天气</span><span>{{ card.weather }}</span>
    </div>

    <div v-if="card.fare_policy" class="d-block">
      <div class="k">退改签估算（{{ card.fare_policy.tier_label }}）</div>
      <ul>
        <li v-if="card.fare_policy.refund && card.fare_policy.refund.allowed">
          退票：扣 {{ Math.round((card.fare_policy.refund.rate || 0) * 100) }}% 约 ¥{{ card.fare_policy.refund.fee }}，预计退回 ¥{{ card.fare_policy.refund.refund_amount }}
        </li>
        <li v-else>退票：不可退</li>
        <li v-if="card.fare_policy.change && card.fare_policy.change.allowed">
          改签：手续费 {{ Math.round((card.fare_policy.change.rate || 0) * 100) }}% 约 ¥{{ card.fare_policy.change.fee }}<template v-if="card.fare_policy.change.fare_diff_estimated">，差价 ¥{{ card.fare_policy.change.fare_diff }}，合计约 ¥{{ card.fare_policy.change.total_cost }}</template><template v-else>，票价差价按新票价另计</template>
        </li>
        <li v-else>改签：不可改签</li>
        <li style="color:#64748b">按票价档位与时间阶梯估算，最终以航司/飞猪官方退改规则为准</li>
      </ul>
    </div>

    <div v-if="card.comparisons && card.comparisons.length" class="d-block">
      <div class="k">同航线比价{{ hasFeeBreakdown ? '（含税估算）' : '' }}</div>
      <ul>
        <li v-for="c in card.comparisons" :key="c.flight_no + c.depart_time" class="cmp-row">
          <span class="cmp-flight">{{ c.flight_no }}<em v-if="c.airline"> {{ c.airline }}</em></span>
          <span class="cmp-time">{{ c.depart_time }}<template v-if="c.arr_time">-{{ c.arr_time }}</template><template v-if="c.stops > 0"> · {{ c.stops }}次经停/中转</template><template v-else-if="c.journey_type && c.journey_type !== '直达'"> · {{ c.journey_type }}</template></span>
          <span class="cmp-price">¥{{ c.price }}</span>
          <span class="cmp-diff" :class="{ up: c.diff > 0, down: c.diff < 0 }">{{ diffText(c) }}</span>
        </li>
      </ul>
    </div>

    <div v-if="card.reasons && card.reasons.length" class="d-block">
      <div class="k">为什么提醒你</div>
      <ul>
        <li v-for="r in card.reasons" :key="r">{{ r }}</li>
      </ul>
    </div>

    <div v-if="card.alternatives && card.alternatives.length" class="d-block">
      <div class="k">其他选择</div>
      <ul>
        <li v-for="a in card.alternatives" :key="a">{{ a }}</li>
      </ul>
    </div>

    <div v-if="advice || adviceLoading" class="d-advisor" data-testid="purchase-advisor">
      <div class="d-advisor-head">
        <span class="d-advisor-title">✨ AI 购买顾问</span>
        <span v-if="advice" class="d-advisor-rec">{{ advice.recommendation_label }}</span>
      </div>
      <div v-if="adviceLoading && !advice" class="d-advisor-muted">AI 正在结合时机预测与历史备选整理建议…</div>
      <template v-else-if="advice">
        <p class="d-advisor-summary">{{ advice.summary }}</p>
        <ul v-if="advice.alternatives && advice.alternatives.length" class="d-advisor-alts">
          <li v-for="(alt, idx) in advice.alternatives" :key="idx">
            历史备选：{{ alt.date }} · {{ alt.flight_no }} ¥{{ alt.price }}<template v-if="alt.delta_vs_card != null">（较本卡 {{ deltaText(alt.delta_vs_card) }}）</template>
          </li>
        </ul>
        <p v-if="advice.risks && advice.risks.length" class="d-advisor-risk">注意：{{ advice.risks[0] }}</p>
        <p class="d-advisor-meta">{{ adviceSourceLabel }} · 仅作建议，确认与付款由你本人操作</p>
      </template>
    </div>

    <div v-if="actionable" class="d-actions">
      <button class="btn ghost" @click="emit('reject', card)">不要了</button>
      <button class="btn green grow" @click="emit('confirm', card)">同意购买，去飞猪下单 →</button>
    </div>
    <div v-else class="d-over">这张已经失效了</div>
  </div>
</template>

<style scoped>
.d-card {
  background: #fff;
  border: 1px solid #cdeeda;
  border-radius: 16px;
  padding: 16px;
  margin-bottom: 12px;
  box-shadow: 0 1px 2px rgba(16, 24, 40, 0.04), 0 6px 22px rgba(20, 160, 107, 0.14);
}
.d-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}
.d-pill {
  background: var(--green-soft);
  color: var(--green);
  font-weight: 700;
  font-size: 13px;
  padding: 3px 10px;
  border-radius: 999px;
}
.d-count {
  font-size: 13px;
  color: var(--amber);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.d-title {
  font-size: 17px;
  line-height: 1.4;
  margin-bottom: 10px;
}
.d-price-row {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 6px;
}
.d-price {
  font-size: 26px;
  font-weight: 700;
}
.d-price .yen {
  font-size: 15px;
  font-weight: 600;
  margin-right: 1px;
}
.d-price .unit {
  font-size: 12px;
  font-weight: 400;
  color: var(--text-3);
  margin-left: 6px;
}
.d-line {
  font-size: 13px;
  color: var(--text-2);
  margin-top: 4px;
}
.d-line .k {
  color: var(--text-3);
  margin-right: 8px;
}
.d-fee {
  font-size: 12px;
  line-height: 1.55;
  color: var(--text-2);
  margin: 2px 0 4px;
}
.d-fee-tag {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  color: var(--green);
  background: var(--green-soft);
  border-radius: 6px;
  padding: 1px 6px;
  margin-right: 6px;
}
.d-src {
  font-size: 12px;
  color: var(--text-3);
  margin: 2px 0 4px;
}
.cmp-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--text-2);
  padding: 3px 0;
}
.cmp-flight { flex: 1; min-width: 0; font-weight: 600; color: var(--text); }
.cmp-flight em { font-style: normal; font-weight: 400; color: var(--text-3); }
.cmp-time { color: var(--text-3); font-variant-numeric: tabular-nums; }
.cmp-price { font-weight: 600; font-variant-numeric: tabular-nums; }
.cmp-diff { font-size: 12px; color: var(--text-3); min-width: 48px; text-align: right; }
.cmp-diff.up { color: var(--red); }
.cmp-diff.down { color: var(--green); }
.d-block {
  margin-top: 10px;
  background: var(--bg);
  border-radius: 10px;
  padding: 9px 11px;
}
.d-block .k {
  font-size: 12px;
  color: var(--text-3);
  margin-bottom: 4px;
}
.d-block li {
  font-size: 12.5px;
  color: var(--text-2);
  line-height: 1.55;
  word-break: break-word;
}
.d-advisor {
  margin-top: 10px;
  border: 1px solid #dbe6ff;
  background: linear-gradient(135deg, #f5f8ff, #f7f2ff);
  border-radius: 12px;
  padding: 10px 11px;
}
.d-advisor-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.d-advisor-title { font-size: 12px; font-weight: 700; color: #1e3a8a; }
.d-advisor-rec { font-size: 11px; font-weight: 700; color: #2457c5; background: #fff; border: 1px solid #c7d8ff; border-radius: 999px; padding: 1px 8px; }
.d-advisor-summary { font-size: 12.5px; color: var(--text); line-height: 1.55; margin-top: 6px; }
.d-advisor-muted { font-size: 12px; color: var(--text-3); margin-top: 5px; }
.d-advisor-alts { margin: 5px 0 0; padding-left: 16px; font-size: 11.5px; color: var(--text-2); line-height: 1.5; }
.d-advisor-risk { font-size: 11.5px; color: #b45309; line-height: 1.5; margin-top: 5px; }
.d-advisor-meta { font-size: 10.5px; color: var(--text-3); line-height: 1.45; margin-top: 5px; }
.d-actions {
  display: flex;
  gap: 10px;
  margin-top: 14px;
}
.d-actions .btn { padding: 11px 16px; }
.d-actions .grow { flex: 1; }
.d-over {
  margin-top: 12px;
  font-size: 13px;
  color: var(--text-3);
  text-align: center;
}
</style>
