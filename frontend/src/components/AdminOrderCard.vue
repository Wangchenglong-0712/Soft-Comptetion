<script setup>
import StatusBadge from './StatusBadge.vue'
import {
  CATEGORY_LABEL,
  ORDER_STATUS_LABEL,
  conditionRows,
  orderMeta,
  receiptSummary,
} from '../utils/order'

defineProps({
  order: { type: Object, required: true },
  expanded: { type: Boolean, default: false },
  receipts: { type: Array, default: () => [] },
  loadingReceipts: { type: Boolean, default: false },
})
const emit = defineEmits(['toggle', 'cancel'])

const CAN_CANCEL = ['draft', 'watching', 'triggered', 'awaiting_payment']
</script>

<template>
  <div class="o-item">
    <div class="o-card" :class="{ open: expanded }">
      <div class="o-main">
        <div class="o-title">{{ order.target }}</div>
        <div class="o-meta">{{ orderMeta(order) }}</div>
      </div>
      <div class="o-side">
        <StatusBadge :status="order.status" />
        <div class="o-actions">
          <button class="link-btn" @click="emit('toggle', order)">
            {{ expanded ? '收起' : '详情' }}
          </button>
          <button
            v-if="CAN_CANCEL.includes(order.status)"
            class="link-btn danger"
            @click="emit('cancel', order.id)"
          >取消</button>
        </div>
      </div>
    </div>
    <div v-if="expanded" class="o-detail">
      <div class="detail-head">
        <b>委托 #{{ order.id }}</b>
        <span class="detail-tag">{{ CATEGORY_LABEL[order.category] || order.category }}</span>
        <span class="detail-tag">用户 {{ order.user_id }}</span>
      </div>
      <div class="detail-grid">
        <div><span>蹲守目标</span><b>{{ order.target }}</b></div>
        <div><span>数量</span><b>{{ order.quantity }} 张</b></div>
        <div><span>单张预算</span><b>{{ order.budget_max != null ? `¥${order.budget_max} 以内` : '不限预算' }}</b></div>
        <div><span>有效期至</span><b>{{ order.valid_until_local || '—' }}</b></div>
        <div><span>创建时间</span><b>{{ order.created_at_local || '—' }}</b></div>
        <div><span>状态</span><b>{{ ORDER_STATUS_LABEL[order.status] || order.status }}</b></div>
      </div>
      <div class="detail-sub">蹲守条件</div>
      <div v-if="!conditionRows(order).length" class="detail-empty">未设置附加条件</div>
      <div v-else class="detail-grid">
        <div v-for="[label, value] in conditionRows(order)" :key="label">
          <span>{{ label }}</span><b>{{ value }}</b>
        </div>
      </div>
      <template v-if="order.alternatives && order.alternatives.length">
        <div class="detail-sub">备选方案</div>
        <div class="detail-tags">
          <span v-for="a in order.alternatives" :key="a" class="detail-tag">{{ a }}</span>
        </div>
      </template>
      <template v-if="order.payment">
        <div class="detail-sub">待付款</div>
        <div class="detail-pay">
          <span>已锁价 ¥{{ order.payment.total }} × {{ order.payment.quantity }} 张（AI 不代付）</span>
          <a v-if="order.payment.url" :href="order.payment.url" target="_blank" rel="noopener">打开官方付款链接 ↗</a>
        </div>
      </template>
      <div class="detail-sub">
        执行记录
        <span class="count">{{ receipts.length }}</span>
      </div>
      <div v-if="loadingReceipts && !receipts.length" class="detail-empty">正在加载记录…</div>
      <div v-else-if="!receipts.length" class="detail-empty">还没有执行记录</div>
      <div v-for="r in receipts" :key="r.id" class="detail-receipt">
        <StatusBadge :status="r.action" />
        <div class="r-body">{{ receiptSummary(r, 'admin') || r.action }}</div>
        <span class="ts">{{ r.created_at_local }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.o-item { margin-bottom: 10px; }
.o-card {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 11px 10px;
  border-radius: 12px;
  background: var(--bg);
}
.o-card.open { border-radius: 12px 12px 0 0; background: var(--primary-soft); }
.o-main { flex: 1; min-width: 0; }
.o-title { font-size: 14px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.o-meta { font-size: 12px; color: var(--text-3); margin-top: 2px; word-break: break-word; }
.o-side { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; flex: none; }
.o-actions { display: flex; align-items: center; gap: 8px; }
.link-btn { font-size: 12px; color: var(--text-3); }
.link-btn:hover { color: var(--primary); }
.link-btn.danger:hover { color: var(--red); }
.o-detail {
  border: 1px solid var(--line);
  border-top: none;
  border-radius: 0 0 12px 12px;
  background: #fff;
  padding: 10px 11px 12px;
}
.detail-head { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.detail-head b { font-size: 12.5px; color: var(--text); }
.detail-tag {
  font-size: 11px;
  color: var(--text-2);
  background: var(--bg-soft);
  border-radius: 999px;
  padding: 1px 7px;
  line-height: 1.6;
  word-break: break-all;
}
.detail-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 7px 10px; }
.detail-grid > div { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.detail-grid span { font-size: 11px; color: var(--text-3); }
.detail-grid b { font-size: 12px; font-weight: 600; color: var(--text-2); word-break: break-word; }
.detail-sub {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  font-weight: 700;
  color: var(--text-3);
  margin: 11px 0 6px;
}
.detail-empty { font-size: 12px; color: var(--text-3); padding: 2px 0; }
.detail-tags { display: flex; flex-wrap: wrap; gap: 5px; }
.detail-pay { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--text-2); word-break: break-word; }
.detail-receipt {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  padding: 6px 0;
  border-top: 1px solid var(--line);
}
.detail-sub + .detail-receipt { border-top: none; }
.r-body { flex: 1; font-size: 12.5px; color: var(--text-2); min-width: 0; word-break: break-word; }
.ts { font-size: 12px; color: var(--text-3); flex: none; font-variant-numeric: tabular-nums; }
.count {
  font-size: 12px;
  color: var(--text-3);
  background: var(--bg-soft);
  border-radius: 999px;
  padding: 0 8px;
  line-height: 1.7;
}
</style>
