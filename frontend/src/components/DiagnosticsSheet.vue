<script setup>
defineProps({
  order: { type: Object, required: true },
  report: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
})
const emit = defineEmits(['close'])
</script>

<template>
  <div class="sheet-mask" @click.self="emit('close')">
    <div class="sheet" role="dialog" aria-modal="true" aria-label="未命中诊断">
      <div class="sheet-head">
        <h2>未命中诊断</h2>
        <button class="x" aria-label="关闭" @click="emit('close')">✕</button>
      </div>
      <p class="diag-tip">
        每次真实巡检都会记录：看到多少报价、被哪些偏好过滤、有几条进入预算、为什么还没通知你。
        只读诊断，不修改委托，也不代表官方最终价格。
      </p>
      <div v-if="loading" class="diag-state">正在读取最近巡检诊断…</div>
      <div v-else-if="error" class="diag-state bad">{{ error }}</div>
      <template v-else-if="report">
        <div class="diag-summary" data-testid="diag-summary">
          <b>{{ report.summary }}</b>
        </div>
        <div v-if="report.latest" class="diag-stats">
          <div class="diag-stat">
            <span>本轮报价</span>
            <b>{{ report.latest.total_quotes }}</b>
          </div>
          <div class="diag-stat">
            <span>符合偏好</span>
            <b>{{ report.latest.eligible }}</b>
          </div>
          <div class="diag-stat">
            <span>进入预算</span>
            <b>{{ report.latest.in_budget }}</b>
          </div>
          <div class="diag-stat">
            <span>最近巡检</span>
            <b>{{ report.latest.created_at_local || '—' }}</b>
          </div>
        </div>
        <div v-if="report.rejected_totals && report.rejected_totals.length" class="diag-block">
          <b>近 {{ report.window }} 轮过滤原因累计</b>
          <div class="diag-reasons">
            <span v-for="item in report.rejected_totals" :key="item.reason" class="diag-reason">
              {{ item.label }} <b>{{ item.count }}</b>
            </span>
          </div>
        </div>
        <div v-if="report.polls && report.polls.length" class="diag-block">
          <b>最近巡检记录</b>
          <div v-for="poll in report.polls.slice(0, 6)" :key="poll.id" class="diag-poll">
            <div class="diag-poll-head">
              <span class="diag-outcome">{{ poll.outcome_label }}</span>
              <span class="diag-ts">{{ poll.created_at_local }}</span>
            </div>
            <div class="diag-poll-summary">{{ poll.summary }}</div>
            <div v-if="poll.rejected_labels && poll.rejected_labels.length" class="diag-poll-reasons">
              <span v-for="r in poll.rejected_labels" :key="r.reason">{{ r.label }} {{ r.count }}</span>
            </div>
          </div>
        </div>
        <div v-else class="diag-state">
          还没有巡检诊断记录；下一轮真实巡检后会生成（需真实盯票开启）。
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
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
  max-width: 520px;
  background: var(--card);
  border-radius: 20px 20px 0 0;
  padding: 18px 18px calc(18px + env(safe-area-inset-bottom, 0px));
  max-height: 86vh;
  overflow: auto;
}
.sheet-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
.sheet-head h2 { font-size: 17px; }
.x { color: var(--text-3); font-size: 16px; padding: 4px 6px; }
.diag-tip { font-size: 12.5px; color: var(--text-3); line-height: 1.6; margin-bottom: 10px; }
.diag-state { font-size: 13px; color: var(--text-3); padding: 14px 0; text-align: center; }
.diag-state.bad { color: var(--red); }
.diag-summary {
  background: var(--primary-soft);
  color: var(--primary-dark);
  border-radius: 12px;
  padding: 10px 12px;
  font-size: 13px;
  line-height: 1.6;
  margin-bottom: 10px;
}
.diag-stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin-bottom: 12px; }
.diag-stat {
  background: var(--bg);
  border-radius: 10px;
  padding: 8px 6px;
  text-align: center;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.diag-stat span { font-size: 11px; color: var(--text-3); }
.diag-stat b { font-size: 15px; font-variant-numeric: tabular-nums; }
.diag-block { background: var(--bg); border-radius: 12px; padding: 10px 12px; margin-bottom: 10px; }
.diag-block > b { font-size: 13px; }
.diag-reasons { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.diag-reason {
  font-size: 11.5px;
  color: var(--text-2);
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 999px;
  padding: 3px 8px;
}
.diag-poll { border-top: 1px solid var(--line); padding: 9px 0 2px; margin-top: 8px; }
.diag-poll:first-of-type { border-top: none; }
.diag-poll-head { display: flex; justify-content: space-between; gap: 8px; font-size: 12px; }
.diag-outcome { font-weight: 600; color: var(--text-2); }
.diag-ts { color: var(--text-3); font-variant-numeric: tabular-nums; }
.diag-poll-summary { font-size: 12px; color: var(--text-3); line-height: 1.55; margin-top: 3px; }
.diag-poll-reasons { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 5px; }
.diag-poll-reasons span { font-size: 11px; color: var(--text-3); background: var(--card); border-radius: 6px; padding: 2px 6px; }
</style>
