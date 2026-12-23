<script setup>
import { computed } from 'vue'

const props = defineProps({
  brief: { type: Object, default: null },
  loading: { type: Boolean, default: false },
})
const emit = defineEmits(['generate'])

const sourceLabel = computed(() => {
  const brief = props.brief || {}
  if (brief.source === 'cloud_llm') return '云端 AI 叙述 · 事实数字已校验'
  if (brief.mode === 'fallback') return '本地简报（云端降级）'
  return '本地端侧简报'
})
const orders = computed(() => {
  const list = (props.brief && props.brief.orders) || []
  return list.slice(0, 4)
})
</script>

<template>
  <section class="brief-card" aria-label="AI 守候简报">
    <div class="brief-head">
      <div>
        <div class="brief-title">✨ AI 守候简报</div>
        <div class="brief-sub">{{ brief ? (brief.generated_at_local || '') + ' · ' + sourceLabel : '每天自动汇总你的委托状态与时机建议' }}</div>
      </div>
      <button class="brief-btn" type="button" :disabled="loading" @click="emit('generate')">
        {{ loading ? '生成中…' : (brief ? '刷新' : '生成简报') }}
      </button>
    </div>
    <template v-if="brief">
      <div class="brief-headline">{{ brief.headline }}</div>
      <p class="brief-summary">{{ brief.summary }}</p>
      <ul v-if="orders.length" class="brief-orders">
        <li v-for="item in orders" :key="item.order_id">
          <b>#{{ item.order_id }} {{ item.target }}</b>
          <span class="brief-status">{{ item.status_label }}</span>
          <div class="brief-note">{{ item.ai_note || item.suggestion }}</div>
        </li>
      </ul>
      <ul v-if="(brief.suggestions || []).length" class="brief-suggestions">
        <li v-for="(s, idx) in brief.suggestions" :key="idx">{{ s }}</li>
      </ul>
      <p class="brief-disclaimer">{{ brief.disclaimer || 'AI 只给建议，关键操作需本人确认；不代付、不自动下单' }}</p>
    </template>
    <p v-else class="brief-empty">还没有今日简报：点「生成简报」或等每日定时汇总。</p>
  </section>
</template>

<style scoped>
.brief-card {
  background: linear-gradient(135deg, #eef4ff, #f7f2ff);
  border: 1px solid #dbe6ff;
  border-radius: 16px;
  padding: 13px 14px;
  margin-bottom: 12px;
}
.brief-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; }
.brief-title { font-size: 14px; font-weight: 700; color: #1e3a8a; }
.brief-sub { font-size: 11.5px; color: var(--text-3); margin-top: 2px; }
.brief-btn {
  flex: none;
  font-size: 12px;
  color: #2457c5;
  background: #fff;
  border: 1px solid #c7d8ff;
  border-radius: 999px;
  padding: 4px 10px;
}
.brief-headline { font-size: 13.5px; font-weight: 600; margin-top: 9px; }
.brief-summary { font-size: 12.5px; color: var(--text-2); line-height: 1.55; margin-top: 4px; }
.brief-orders { list-style: none; margin: 8px 0 0; padding: 0; }
.brief-orders li { font-size: 12.5px; padding: 6px 0; border-top: 1px solid rgba(36, 87, 197, 0.12); }
.brief-status { font-size: 11px; color: var(--text-3); margin-left: 6px; }
.brief-note { font-size: 12px; color: var(--text-2); line-height: 1.45; margin-top: 2px; }
.brief-suggestions { margin: 8px 0 0; padding-left: 18px; font-size: 12px; color: var(--text-2); line-height: 1.5; }
.brief-disclaimer { font-size: 11px; color: var(--text-3); margin-top: 7px; line-height: 1.4; }
.brief-empty { font-size: 12.5px; color: var(--text-3); margin-top: 8px; }
</style>
