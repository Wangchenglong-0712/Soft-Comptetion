<script setup>
const props = defineProps({
  order: { type: Object, required: true },
  plan: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
  busyId: { type: String, default: '' },
})
const emit = defineEmits([
  'close',
  'refresh',
  'apply-option',
  'accept-proposal',
  'reject-proposal',
])

function optionHitText(option) {
  const latest = option && option.latest_hit
  const base = `历史预计命中 ${option.hits ?? 0} 次（较当前 +${option.delta_hits ?? 0}）`
  return latest && latest.price != null ? `${base} · 最近 ¥${latest.price}（${latest.date || ''}）` : base
}
function backupText(item) {
  const price = item.price != null ? `¥${item.price}` : '价格未知'
  const delta = item.delta_vs_base != null ? `（较基准 ${item.delta_vs_base > 0 ? '+' : ''}¥${item.delta_vs_base}）` : ''
  return `${item.label || item.type} · ${price}${delta}${item.flight_no ? ' · ' + item.flight_no : ''}`
}
function sourceLabel(plan) {
  if (!plan) return ''
  if (plan.source === 'cloud_llm') return '云端 AI 叙述 · 事实数字已校验'
  if (plan.mode === 'fallback') return '本地策略（云端降级）'
  return '本地策略（等待体检 What-if + 价格预测 + 历史备选）'
}
</script>

<template>
  <div class="sheet-mask" @click.self="emit('close')">
    <div class="sheet" role="dialog" aria-modal="true" aria-label="AI 盯守策略师">
      <div class="sheet-head">
        <h2>🧭 AI 策略师 · #{{ order.id }}</h2>
        <button class="x" aria-label="关闭 AI 策略师" @click="emit('close')">✕</button>
      </div>
      <p class="data-tip">把目标变成「主策略 + 放宽阶梯 + 备选对比」；所有命中次数均为历史估算，不代表未来价格。任何改单必须由你点击确认。</p>
      <div v-if="loading && !plan" class="r-empty">AI 正在整理你的策略…</div>
      <p v-else-if="error" class="err">{{ error }}</p>
      <template v-else-if="plan">
        <div class="strategy-card">
          <div class="strategy-mode">{{ sourceLabel(plan) }} · {{ plan.generated_at_local }}</div>
          <h3>{{ plan.headline }}</h3>
          <p>{{ plan.summary }}</p>
          <div class="strategy-facts">
            <span>航线/日期：{{ plan.primary.route }} · {{ plan.primary.date }}</span>
            <span>预算：{{ plan.primary.budget_max != null ? '¥' + plan.primary.budget_max : '不限' }} · {{ plan.primary.quantity }} 张</span>
            <span v-if="plan.current.candidate_count">历史样本：{{ plan.current.candidate_count }} 条历史候选，当前预计命中 {{ plan.current.hits }} 次</span>
            <span v-else>历史样本不足：暂不编造命中率，继续积累巡检样本</span>
            <span>AI 授权：{{ plan.primary.ai_autonomy === 'assist' ? '助手代办可逆小事（可撤销）' : '只提醒与建议' }}</span>
          </div>
          <p v-if="(plan.attribution_primary || []).length" class="strategy-blocker">
            主要卡在：{{ plan.attribution_primary.map((x) => `${x.label}（${x.count} 次）`).join('、') }}
          </p>
          <p v-if="plan.fallback_reason" class="form-hint">{{ plan.fallback_reason }}</p>
        </div>

        <div class="strategy-section">
          <h3>放宽阶梯（待你确认）</h3>
          <div v-if="!(plan.relaxation_ladder || []).length" class="r-empty">当前没有带历史证据的放宽建议，先继续蹲守积累样本。</div>
          <div v-for="option in plan.relaxation_ladder || []" :key="option.id" class="strategy-item">
            <div class="strategy-item-top">
              <b>{{ option.title }}</b>
              <span class="strategy-tag">历史估算</span>
            </div>
            <div class="strategy-item-desc">{{ option.description }}</div>
            <div class="strategy-item-desc">{{ optionHitText(option) }}</div>
            <div v-if="option.ai_note" class="strategy-item-note">AI 解读：{{ option.ai_note }}</div>
            <button
              class="btn primary small"
              type="button"
              :disabled="busyId === 'option:' + option.id"
              @click="emit('apply-option', option)"
            >{{ busyId === 'option:' + option.id ? '正在应用…' : '采纳这项放宽（会改单）' }}</button>
          </div>
        </div>

        <div v-if="(plan.pending_proposals || []).length" class="strategy-section">
          <h3>AI 值守回合生成的待确认建议</h3>
          <div v-for="p in plan.pending_proposals" :key="p.id" class="strategy-item">
            <b>{{ p.title }}</b>
            <p class="strategy-item-desc">{{ p.summary }}</p>
            <div class="strategy-actions">
              <button class="btn ghost small" type="button" :disabled="busyId === 'proposal:' + p.id" @click="emit('reject-proposal', p)">忽略</button>
              <button class="btn primary small" type="button" :disabled="busyId === 'proposal:' + p.id" @click="emit('accept-proposal', p)">采纳改单</button>
            </div>
          </div>
        </div>

        <div v-if="(plan.backups || []).length" class="strategy-section">
          <h3>历史备选对比（不构成保证）</h3>
          <div v-for="(item, idx) in plan.backups" :key="idx" class="strategy-backup">
            {{ backupText(item) }}
          </div>
        </div>

        <div class="sheet-actions">
          <button class="btn ghost" type="button" :disabled="loading" @click="emit('refresh')">刷新策略</button>
        </div>
        <p class="strategy-disclaimer">{{ plan.disclaimer }}</p>
      </template>
    </div>
  </div>
</template>

<style scoped>
.strategy-card { background: linear-gradient(135deg, #eef4ff, #f7f2ff); border: 1px solid #dbe6ff; border-radius: 14px; padding: 12px; margin-bottom: 10px; }
.strategy-mode { font-size: 11px; color: var(--text-3); }
.strategy-card h3 { font-size: 14px; margin: 5px 0 4px; }
.strategy-card p { font-size: 12.5px; color: var(--text-2); line-height: 1.55; }
.strategy-facts { display: flex; flex-direction: column; gap: 3px; margin-top: 8px; font-size: 12px; color: var(--text-2); }
.strategy-blocker { margin-top: 6px; font-size: 12px; color: #b45309; }
.strategy-section { margin-top: 12px; }
.strategy-section h3 { font-size: 13px; margin-bottom: 6px; }
.strategy-item { background: #fff; border: 1px solid var(--line); border-radius: 12px; padding: 10px; margin-bottom: 8px; font-size: 12.5px; }
.strategy-item-top { display: flex; justify-content: space-between; gap: 8px; align-items: center; }
.strategy-tag { font-size: 10.5px; color: #c2410c; background: #fff7ed; border-radius: 999px; padding: 1px 7px; }
.strategy-item-desc { color: var(--text-2); font-size: 12px; line-height: 1.5; margin-top: 4px; }
.strategy-item-note { color: #1e3a8a; font-size: 12px; line-height: 1.5; margin-top: 4px; }
.strategy-item .btn { margin-top: 8px; }
.strategy-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 8px; }
.strategy-actions .btn { margin-top: 0; }
.strategy-backup { background: #f8fafc; border-radius: 9px; padding: 7px 10px; font-size: 12px; color: var(--text-2); margin-bottom: 5px; }
.strategy-disclaimer { font-size: 11px; color: var(--text-3); line-height: 1.45; margin-top: 8px; }
</style>
