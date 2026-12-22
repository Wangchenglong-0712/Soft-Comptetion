<script setup>
const props = defineProps({
  order: { type: Object, required: true },
  result: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
})
const emit = defineEmits(['close', 'retry'])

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
</script>

<template>
<!-- AI 模拟下单核价智能体弹层 -->
<Transition name="sheet">
  <div v-if="order" class="sheet-mask" @click.self="emit('close')">
    <div class="sheet insight-sheet" role="dialog" aria-modal="true" aria-label="AI 模拟下单核价">
      <div class="sheet-head">
        <h2>🧾 AI 模拟下单核价</h2>
        <button class="x" aria-label="关闭 AI 模拟下单核价" @click="emit('close')">✕</button>
      </div>
      <p class="ins-sub">{{ order.target }}</p>

      <div v-if="loading" class="fp-loading">
        <span class="fp-spinner" aria-hidden="true"></span>
        <div>
          <b>正在模拟打开官方下单页核对真实费用…</b>
          <span>读取真实票面价 → 观察官方页面 → AI/规则估算</span>
        </div>
      </div>
      <p v-else-if="error" class="err">{{ error }}</p>
      <template v-else-if="result">
        <div class="fp-hero">
          <div>
            <div class="fp-label">最终费用（每人）</div>
            <div class="fp-price"><span>¥</span>{{ result.price_per_person }}</div>
            <div class="fp-total">
              共 {{ result.quantity }} 张/人份 · 合计约 <b>¥{{ result.total_price }}</b>
              <template v-if="result.flight_no"> · {{ result.flight_no }}</template>
            </div>
          </div>
          <span class="fp-source" :class="result.verified ? 'verified' : 'estimated'">
            {{ result.fare_source_label }}
          </span>
        </div>

        <div class="fp-block">
          <div class="ins-block-title">费用明细（成人/人）</div>
          <div class="fp-breakdown">
            <span>票面价 <b>¥{{ result.ticket_price }}</b></span>
            <span>机场建设费 <b>¥{{ result.airport_fee }}</b></span>
            <span>燃油附加费 <b>¥{{ result.fuel_surcharge }}</b></span>
            <span v-if="result.tax">境外/其他税费 <b>¥{{ result.tax }}</b></span>
          </div>
          <p class="form-hint">
            核价时间 {{ result.checked_at_local }}
            · 置信度 {{ fareProbeConfidenceLabel(result.confidence) }}
            <template v-if="result.ai_model"> · 模型 {{ result.ai_model }}</template>
            <template v-if="result.cached"> · 短时缓存结果</template>
          </p>
        </div>

        <div v-if="result.needs_login" class="fp-note warn">
          官方下单页要求登录后才能查看精准报价/结算费用；智能体未绕过登录，本次由「{{ result.fare_source_label }}」给出参考结果。
        </div>
        <div v-if="!result.verified" class="fp-note">
          这是可解释估算，不是官方结算页实测金额；登录后以下单页为准。
        </div>
        <div
          v-if="result.checkout_observation && result.checkout_observation.note && !result.verified"
          class="fp-page-note"
        >
          页面观察：{{ result.checkout_observation.note }}
          <template v-if="result.checkout_observation.title">（{{ result.checkout_observation.title }}）</template>
        </div>

        <div v-if="result.passenger_breakdown" class="ins-block">
          <div class="ins-block-title">乘客构成合计（整单）</div>
          <div class="ai-kv">
            <span v-for="line in result.passenger_breakdown.lines || []" :key="line.type">
              {{ line.count }} {{ line.label }} ¥{{ line.subtotal }}
            </span>
          </div>
          <p class="form-hint">儿童/婴儿按公开规则比例估算，最终以飞猪官方页面为准。</p>
        </div>

        <div class="ins-block">
          <div class="ins-block-title">智能体核价轨迹</div>
          <div v-for="s in result.steps || []" :key="s.step" class="fp-step">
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

        <p v-if="(result.evidence || []).length" class="fp-evidence">
          页面证据：{{ result.evidence.join(' ｜ ') }}
        </p>
        <p class="ins-tip">{{ result.disclaimer }}</p>
      </template>

      <div class="sheet-actions">
        <button class="btn ghost" @click="emit('close')">关闭</button>
        <button
          class="btn primary grow"
          :disabled="loading"
          @click="emit('retry')"
        >{{ loading ? '核价中…' : '重新核价' }}</button>
      </div>
    </div>
  </div>
</Transition>
</template>
