<script setup>
import { formatDate } from '../utils/order'

defineProps({
  order: { type: Object, required: true },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
  forecast: { type: Object, default: null },
  explain: { type: Object, default: null },
})
const emit = defineEmits(['close'])
</script>

<template>
<!-- P1-5 AI 时机预测弹层 -->
<div v-if="order" class="sheet-mask" @click.self="emit('close')">
  <div class="sheet insight-sheet" role="dialog" aria-modal="true" aria-label="价格时机预测">
    <div class="sheet-head">
      <h2>📈 AI 时机预测</h2>
      <button class="x" aria-label="关闭" @click="emit('close')">✕</button>
    </div>
    <p class="ins-sub">{{ order.target }}</p>
    <div v-if="loading && !forecast" class="r-empty">正在基于本地历史报价计算…</div>
    <p v-else-if="error" class="err">{{ error }}</p>
    <template v-else-if="forecast">
      <div class="ai-score-row">
        <div class="ai-score"><b>{{ forecast.buy_score ?? '—' }}</b><span>/100 时机评分</span></div>
        <div class="ai-rec">{{ forecast.recommendation_label }}</div>
      </div>
      <div class="ins-disclaimer">⚠ {{ forecast.disclaimer }}</div>
      <div
        v-if="forecast.sufficient_data === false || (forecast.days_span != null && forecast.days_span < 3)"
        class="ins-tip"
        data-testid="forecast-cold-start"
      >
        冷启动：已积累 {{ forecast.days_span || 0 }}/3 个自然日报价；至少 3 个自然日后趋势与概率才具参考价值，当前仅展示基础评分。
      </div>
      <div class="ins-summary">{{ forecast.narrative }}</div>
      <div class="ins-block" v-if="explain">
        <div class="ins-block-title">AI 决策解释 · {{ explain.stance_label }}</div>
        <div class="ai-factor"><b>{{ explain.headline }}</b></div>
        <div v-for="(r, idx) in explain.reasons || []" :key="'r' + idx" class="ai-factor">
          <span>依据 {{ idx + 1 }}：{{ r }}</span>
        </div>
        <div v-for="(r, idx) in explain.risks || []" :key="'k' + idx" class="ai-factor">
          <em>风险提示：{{ r }}</em>
        </div>
        <p class="ins-tip">
          来源：{{ explain.source === 'cloud_llm' ? '云端 AI 叙述（数字事实已校验）' : '本地解释模板' }}
          <template v-if="explain.fallback_reason"> · 降级原因：{{ explain.fallback_reason }}</template>
        </p>
      </div>
      <div class="ai-kv">
        <span>当前 ¥{{ forecast.current_price ?? '—' }}</span>
        <span>历史最低 ¥{{ forecast.history_low ?? '—' }}</span>
        <span>历史中位 ¥{{ forecast.history_median ?? '—' }}</span>
        <span v-if="forecast.probability_percent != null && forecast.sufficient_data !== false">启发式买入时机概率约 {{ forecast.probability_percent }}%</span>
        <span>样本 {{ forecast.sample_count }} 条<template v-if="forecast.days_span != null"> · {{ forecast.days_span }} 个自然日</template> · 置信度 {{ forecast.confidence }}</span>
      </div>
      <div class="ins-block">
        <div class="ins-block-title">评分依据（可解释因子）</div>
        <div v-for="f in forecast.factors || []" :key="f.key" class="ai-factor">
          <b>{{ f.label }}</b>
          <span>{{ f.value }}</span>
          <em>{{ f.detail }}</em>
        </div>
      </div>
      <div v-if="forecast.backtest" class="ins-block">
        <div class="ins-block-title">历史回测（滚动一步预测，仅供参考）</div>
        <div v-if="forecast.backtest.evaluated_days" class="ai-kv">
          <span>评估 {{ forecast.backtest.evaluated_days }} 天</span>
          <span>MAE ¥{{ forecast.backtest.mae }}</span>
          <span v-if="forecast.backtest.mape_pct != null">MAPE {{ forecast.backtest.mape_pct }}%</span>
          <span v-if="forecast.backtest.direction_accuracy != null">方向准确率 {{ Math.round(forecast.backtest.direction_accuracy * 100) }}%</span>
          <span v-if="forecast.backtest.brier_score != null">Brier {{ forecast.backtest.brier_score }}</span>
          <span v-if="forecast.backtest.naive_mae != null">naive 基线 MAE ¥{{ forecast.backtest.naive_mae }}</span>
        </div>
        <p class="ins-tip">{{ forecast.backtest.note }}</p>
      </div>
      <div v-if="(forecast.forecast_next_days || []).length" class="ins-block">
        <div class="ins-block-title">未来 5 天趋势外推（线性回归，仅供参考）</div>
        <div class="ai-forecast-days">
          <span v-for="d in forecast.forecast_next_days" :key="d.date">{{ formatDate(d.date) }} · ¥{{ d.predicted_price }}</span>
        </div>
      </div>
      <p class="ins-tip">模型：{{ forecast.model }}（本地统计学习，零网络）；仅提供参考，不会自动改单或下单。</p>
    </template>
  </div>
</div>
</template>
