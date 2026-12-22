<script setup>
import { formatDate } from '../utils/order'

defineProps({
  order: { type: Object, required: true },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
  report: { type: Object, default: null },
  adopting: { type: String, default: '' },
})
const emit = defineEmits(['close', 'adopt'])

function blockedRules(report) {
  if (!report) return []
  return (report.attribution || []).filter((r) => (r.blocked_count || 0) > 0)
}
</script>

<template>
<!-- 等待体检 / What-if 弹层 -->
<div v-if="order" class="sheet-mask" @click.self="emit('close')">
  <div class="sheet insight-sheet" role="dialog" aria-modal="true" aria-label="等待体检与 What-if">
    <div class="sheet-head">
      <h2>🩺 等待体检 · What-if</h2>
      <button class="x" aria-label="关闭" @click="emit('close')">✕</button>
    </div>
    <p class="ins-sub">{{ order.target }}</p>
    <div v-if="loading && !report" class="r-empty">正在基于历史数据做体检…</div>
    <p v-else-if="error" class="err">{{ error }}</p>
    <template v-else-if="report">
      <div class="ins-disclaimer">⚠ {{ report.disclaimer }}</div>
      <div class="ins-summary">{{ report.summary }}</div>
      <p class="ins-sub">预算与历史命中均按含税估算价（票面价 + 机场建设费 + 燃油附加费）统计；升级前只含票面价的旧快照不参与分析。</p>

      <div class="ins-block">
        <div class="ins-block-title">为什么还没蹲到（基于近 {{ report.history.days }} 天 {{ report.history.candidate_count }} 条历史候选）</div>
        <div v-if="!blockedRules(report).length" class="r-empty">当前条件下历史样本均可命中，或暂无足够历史数据</div>
        <div v-for="r in blockedRules(report)" :key="r.key" class="ins-rule">
          <span class="ins-rule-label">{{ r.label }}</span>
          <span class="ins-rule-count">拦下 {{ r.blocked_count }} 次</span>
          <span v-if="r.latest" class="ins-rule-latest">
            最近 ¥{{ r.latest.price }} · {{ formatDate(r.latest.date) }}<template v-if="r.latest.flight_no"> · {{ r.latest.flight_no }}</template>
          </span>
        </div>
      </div>

      <div class="ins-block">
        <div class="ins-block-title">放宽什么更容易蹲到（历史命中估算）</div>
        <div v-if="!(report.what_if || []).length" class="r-empty">暂无可模拟的放宽项</div>
        <div
          v-for="s in report.what_if || []"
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
              :disabled="!!adopting"
              @click="emit('adopt', s)"
            >{{ adopting === s.id ? '正在改单…' : '确认采纳' }}</button>
            <span v-else class="ins-na">当前条件已满足</span>
          </div>
        </div>
      </div>
      <p class="ins-tip">AI 只给出建议，不会自动改单；点「确认采纳」并在系统弹窗确认后，才会通过改单接口更新委托条件。</p>
    </template>
  </div>
</div>
</template>
