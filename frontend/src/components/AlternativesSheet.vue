<script setup>
import { formatDate } from '../utils/order'

defineProps({
  order: { type: Object, required: true },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
  data: { type: Object, default: null },
})
const emit = defineEmits(['close'])

function slotName(slot) {
  return String(slot || '').replace('_', '-')
}
function deltaText(delta) {
  if (delta == null) return '—'
  if (delta === 0) return '持平'
  return delta > 0 ? `贵 ¥${delta}` : `便宜 ¥${-delta}`
}
</script>

<template>
  <div class="sheet-mask" @click.self="emit('close')">
    <div class="sheet alt-sheet" role="dialog" aria-modal="true" aria-label="Pareto 组合备选">
      <div class="sheet-head">
        <h2>🧭 Pareto 组合备选</h2>
        <button class="x" aria-label="关闭" @click="emit('close')">✕</button>
      </div>
      <p class="ins-sub">{{ order.target }} · 基于本地历史快照的往返/日期组合优化（不自动下单）</p>

      <div v-if="loading && !data" class="r-empty">正在计算 Pareto 前沿与邻近日期价差…</div>
      <p v-else-if="error" class="err">{{ error }}</p>
      <template v-else-if="data">
        <p class="ins-disclaimer">{{ data.disclaimer }}</p>
        <p v-if="!data.candidates || !data.candidates.length" class="ins-tip">
          暂无足够历史报价快照，等待真实巡检累积后即可生成备选。
        </p>
        <template v-else>
          <div class="ins-block">
            <div class="ins-block-title">Pareto 前沿（价格 × 时长，越省越短）</div>
            <div v-for="c in data.pareto" :key="`p-${c.date}-${c.flight_no}`" class="alt-row">
              <div class="alt-main">
                <b>{{ c.flight_no }} · {{ c.airline }}</b>
                <span>{{ formatDate(c.date) }} {{ c.depart_time }}<template v-if="c.duration_min"> · {{ c.duration_min }} 分钟</template><template v-if="c.arr_time"> 到达 {{ c.arr_time }}</template></span>
              </div>
              <div class="alt-price">¥{{ c.price }}</div>
            </div>
          </div>

          <div v-if="data.by_time_slot && Object.keys(data.by_time_slot).length" class="ins-block">
            <div class="ins-block-title">时段最优备选</div>
            <div v-for="(s, key) in data.by_time_slot" :key="`s-${key}`" class="alt-row">
              <div class="alt-main">
                <b>{{ s.label }}</b>
                <span>{{ s.flight_no }} · {{ formatDate(s.date) }} {{ s.depart_time }}<template v-if="s.duration_min"> · {{ s.duration_min }} 分钟</template></span>
              </div>
              <div class="alt-price">¥{{ s.price }}</div>
            </div>
          </div>

          <div v-if="data.nearby_dates && data.nearby_dates.length" class="ins-block">
            <div class="ins-block-title">邻近日期价差（±2 天）</div>
            <div v-for="d in data.nearby_dates" :key="`d-${d.date}`" class="alt-row">
              <div class="alt-main">
                <b>{{ formatDate(d.date) }} · {{ d.flight_no }}</b>
                <span>{{ d.depart_time }}<template v-if="d.duration_min"> · {{ d.duration_min }} 分钟</template></span>
              </div>
              <div class="alt-price">
                ¥{{ d.min_price }}
                <em :class="{ down: d.delta_vs_base < 0, up: d.delta_vs_base > 0 }">{{ deltaText(d.delta_vs_base) }}</em>
              </div>
            </div>
          </div>

          <p class="ins-tip">共使用 {{ data.snapshots_used }} 条历史快照 · 历史窗口 {{ data.history_days }} 天 · 字段缺失时仅展示可得信息</p>
        </template>
      </template>
      <div class="sheet-actions">
        <button class="btn ghost" @click="emit('close')">关闭</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.alt-sheet { max-height: 90vh; }
.alt-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  margin-bottom: 6px;
  background: #fff;
}
.alt-main { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.alt-main b { font-size: 13px; }
.alt-main span { font-size: 12px; color: var(--text-3); }
.alt-price { font-size: 13.5px; font-weight: 700; white-space: nowrap; text-align: right; }
.alt-price em { display: block; font-style: normal; font-size: 11.5px; font-weight: 600; margin-top: 2px; }
.alt-price em.down { color: var(--green); }
.alt-price em.up { color: var(--red); }
</style>
